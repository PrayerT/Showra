from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError as PydanticValidationError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import TemporalError, WorkflowAlreadyStartedError
from temporalio.service import RPCError

from growth_runtime.company_runtime import connect_company_runtime_client
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.journey_contracts import JourneyRunInputV1, JourneyRunResultV1
from growth_runtime.journey_django_port import (
    JourneyRuntimePersistenceConflict,
    build_journey_run_input,
)
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from team_runtime.journey_services import (
    JourneyTeamRunExecutionError,
    PreparedJourneyTeamRun,
    apply_and_finalize_journey_team_run,
    journey_team_run_summary,
    prepare_journey_team_run,
    record_journey_temporal_run_id,
)
from team_runtime.models import TeamRun


@dataclass(frozen=True, slots=True)
class TemporalJourneyExecution:
    result: JourneyRunResultV1
    run_id: str
    reused: bool


async def execute_journey_temporal_workflow(
    *,
    prepared: PreparedJourneyTeamRun,
    run_input: JourneyRunInputV1,
    timeout_seconds: int,
    configured: RuntimeConnectionSettings | None = None,
) -> TemporalJourneyExecution:
    configured = configured or RuntimeConnectionSettings.from_environment()
    if configured.namespace != prepared.temporal_namespace:
        raise JourneyTeamRunExecutionError(
            "TEMPORAL_NAMESPACE_MISMATCH",
            "configured Temporal namespace differs from the pinned binding",
        )
    if configured.task_queue != prepared.task_queue:
        raise JourneyTeamRunExecutionError(
            "TEMPORAL_TASK_QUEUE_MISMATCH",
            "configured Temporal task queue differs from the pinned binding",
        )
    client = await connect_company_runtime_client(
        address=configured.address,
        namespace=prepared.temporal_namespace,
    )
    reused = False
    try:
        handle = await client.start_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=prepared.workflow_id,
            task_queue=prepared.task_queue,
            result_type=JourneyRunResultV1,
            execution_timeout=timedelta(seconds=run_input.limits.deadline_seconds + 30),
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        reused = True
        handle = client.get_workflow_handle(
            prepared.workflow_id,
            result_type=JourneyRunResultV1,
        )
    value = await asyncio.wait_for(handle.result(), timeout=timeout_seconds)
    result = (
        value if isinstance(value, JourneyRunResultV1) else JourneyRunResultV1.model_validate(value)
    )
    run_id = (
        getattr(handle, "result_run_id", None)
        or getattr(handle, "run_id", None)
        or getattr(handle, "first_execution_run_id", None)
        or ""
    )
    if not run_id:
        description = await handle.describe()
        run_id = description.run_id
    if not run_id:
        raise JourneyTeamRunExecutionError(
            "TEMPORAL_RUN_ID_MISSING",
            "Temporal completed without an execution run id",
        )
    return TemporalJourneyExecution(result=result, run_id=run_id, reused=reused)


def _summary_payload(
    *,
    prepared: PreparedJourneyTeamRun,
    temporal_workflow_reused: bool,
    temporal_run_id: str,
) -> dict[str, object]:
    summary = journey_team_run_summary(team_run_id=prepared.team_run_id)
    usage = TeamRun.objects.values_list("usage", flat=True).get(id=prepared.team_run_id)
    return {
        "schema_version": "showra.growth.sintera-slice3-team-run-result.v1",
        "organization_id": str(prepared.organization_id),
        "team_id": str(prepared.team_id),
        "runtime_binding_id": str(prepared.binding_id),
        "team_run_id": str(prepared.team_run_id),
        "campaign_id": str(prepared.campaign_id),
        "status": summary.status,
        "outcome": summary.outcome,
        "work_item_count": summary.work_item_count,
        "artifact_count": summary.artifact_count,
        "artifact_application_count": summary.application_count,
        "journey_count": int(usage.get("journey_count", 0)),
        "initial_delivery_count": int(usage.get("initial_delivery_count", 0)),
        "followup_count": int(usage.get("followup_count", 0)),
        "handoff_count": int(usage.get("handoff_count", 0)),
        "suppression_count": int(usage.get("suppression_count", 0)),
        "external_side_effect_count": int(usage.get("external_side_effect_count", 0)),
        "result_refs": list(summary.result_refs),
        "temporal_workflow_id": prepared.workflow_id,
        "temporal_run_id": temporal_run_id,
        "temporal_workflow_reused": temporal_workflow_reused,
    }


def run_sintera_slice3_team_run(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    timeout_seconds: int,
) -> dict[str, object]:
    configured = RuntimeConnectionSettings.from_environment()
    prepared = prepare_journey_team_run(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    if prepared.completed:
        return _summary_payload(
            prepared=prepared,
            temporal_workflow_reused=True,
            temporal_run_id=prepared.temporal_run_id,
        )

    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
    execution = asyncio.run(
        execute_journey_temporal_workflow(
            prepared=prepared,
            run_input=run_input,
            timeout_seconds=timeout_seconds,
            configured=configured,
        )
    )
    record_journey_temporal_run_id(
        team_run_id=prepared.team_run_id,
        temporal_run_id=execution.run_id,
    )
    apply_and_finalize_journey_team_run(temporal_result=execution.result)
    return _summary_payload(
        prepared=prepared,
        temporal_workflow_reused=execution.reused,
        temporal_run_id=execution.run_id,
    )


class Command(BaseCommand):
    help = (
        "Run or reuse the real Slice 3 OFFLINE_REPLAY Temporal Journey TeamRun "
        "for one already-authorized DRY_RUN campaign."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--campaign-id", required=True)
        parser.add_argument("--timeout", type=int, default=180)

    def handle(self, *args, **options) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 10 or timeout_seconds > 300:
            raise CommandError("--timeout must be between 10 and 300 seconds")
        try:
            organization_id = UUID(options["organization_id"])
            campaign_id = UUID(options["campaign_id"])
        except ValueError as exc:
            raise CommandError("organization-id and campaign-id must be UUIDs") from exc
        try:
            result = run_sintera_slice3_team_run(
                organization_id=organization_id,
                campaign_id=campaign_id,
                timeout_seconds=timeout_seconds,
            )
        except (
            JourneyRuntimePersistenceConflict,
            JourneyTeamRunExecutionError,
            PydanticValidationError,
            RPCError,
            RuntimeConfigurationError,
            TemporalError,
            TimeoutError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
