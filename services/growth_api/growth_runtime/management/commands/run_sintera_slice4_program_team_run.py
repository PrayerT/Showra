"""Run or reuse one GrowthProgram-owned OFFLINE_REPLAY TeamRun v2."""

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

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
)
from experiments.program_activation_policy import ProgramActivationDecision
from experiments.program_evaluation_services import (
    ProgramCampaignEvaluationError,
    ProgramCampaignEvaluationResult,
    complete_and_evaluate_program_campaign,
)
from growth_runtime.company_runtime import connect_company_runtime_client
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.journey_contracts_v2 import (
    ProgramJourneyRunInputV2,
    ProgramJourneyRunResultV2,
)
from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
from growth_runtime.journey_django_port_v2 import build_program_journey_run_input
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from team_runtime.models import MemoryRecord, MemoryRecordStatus, TeamRun, TeamRunStatus
from team_runtime.program_journey_services import (
    PreparedProgramJourneyTeamRun,
    ProgramJourneyTeamRunError,
    apply_and_finalize_program_journey_team_run,
    prepare_program_journey_team_run,
    program_journey_team_run_summary,
    record_program_journey_temporal_run_id,
)
from team_runtime.program_memory_services import (
    PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION,
    ProgramMemoryError,
    ProgramMemoryProjection,
    record_completed_program_campaign_memory,
)


@dataclass(frozen=True, slots=True)
class TemporalProgramJourneyExecution:
    result: ProgramJourneyRunResultV2
    run_id: str
    reused: bool


async def execute_program_journey_temporal_workflow(
    *,
    prepared: PreparedProgramJourneyTeamRun,
    run_input: ProgramJourneyRunInputV2,
    timeout_seconds: int,
    configured: RuntimeConnectionSettings | None = None,
) -> TemporalProgramJourneyExecution:
    """Execute the pinned v2 child without inventing another workflow identity."""

    configured = configured or RuntimeConnectionSettings.from_environment()
    if configured.namespace != prepared.temporal_namespace:
        raise ProgramJourneyTeamRunError(
            "TEMPORAL_NAMESPACE_MISMATCH",
            "configured Temporal namespace differs from the pinned binding",
        )
    if configured.task_queue != prepared.task_queue:
        raise ProgramJourneyTeamRunError(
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
            ProgramJourneyOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=prepared.workflow_id,
            task_queue=prepared.task_queue,
            result_type=ProgramJourneyRunResultV2,
            execution_timeout=timedelta(seconds=run_input.limits.deadline_seconds + 30),
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        reused = True
        # Deliberately omit run_id.  A stable handle follows the authoritative
        # execution and cannot be pinned to a stale retry/continuation run.
        handle = client.get_workflow_handle(
            prepared.workflow_id,
            result_type=ProgramJourneyRunResultV2,
        )
    value = await asyncio.wait_for(handle.result(), timeout=timeout_seconds)
    result = (
        value
        if isinstance(value, ProgramJourneyRunResultV2)
        else ProgramJourneyRunResultV2.model_validate(value)
    )
    run_id = (
        getattr(handle, "result_run_id", None)
        or getattr(handle, "run_id", None)
        or getattr(handle, "first_execution_run_id", None)
        or ""
    )
    if not run_id:
        run_id = (await handle.describe()).run_id
    if not run_id:
        raise ProgramJourneyTeamRunError(
            "PROGRAM_JOURNEY_TEMPORAL_RUN_ID_MISSING",
            "Temporal completed without an execution run ID",
        )
    return TemporalProgramJourneyExecution(result=result, run_id=run_id, reused=reused)


def _summary_payload(
    *,
    prepared: PreparedProgramJourneyTeamRun,
    temporal_workflow_reused: bool,
    temporal_run_id: str,
    evaluation: ProgramCampaignEvaluationResult,
    memory: ProgramMemoryProjection,
) -> dict[str, object]:
    summary = program_journey_team_run_summary(team_run_id=prepared.team_run_id)
    usage = TeamRun.objects.values_list("usage", flat=True).get(id=prepared.team_run_id)
    try:
        campaign = AutopilotCampaign.objects.select_related("growth_program").get(
            id=prepared.campaign_id, organization_id=prepared.organization_id
        )
        memory_record = MemoryRecord.objects.get(
            id=memory.memory_id,
            organization_id=prepared.organization_id,
            team_id=prepared.team_id,
            scope_type="GROWTH_PROGRAM",
            scope_id=prepared.growth_program_id,
        )
    except (AutopilotCampaign.DoesNotExist, MemoryRecord.DoesNotExist) as exc:
        raise ProgramJourneyTeamRunError(
            "PROGRAM_JOURNEY_SETTLEMENT_NOT_FOUND",
            "settled Campaign or learned MemoryRecord was not found",
        ) from exc
    structured_value = memory_record.structured_value
    lineage = structured_value.get("learning_lineage")
    completion_evaluation = campaign.statistics.get("completion_evaluation")
    expected_campaign_ref = f"autopilot-campaign:{campaign.id}:v{campaign.version}"
    expected_team_run_ref = f"team-run:{prepared.team_run_id}"
    if (
        summary.status != TeamRunStatus.COMPLETED
        or summary.outcome != "PROGRESSED"
        or int(usage.get("external_side_effect_count", -1)) != 0
        or evaluation.organization_id != prepared.organization_id
        or evaluation.growth_program_id != prepared.growth_program_id
        or evaluation.campaign_id != prepared.campaign_id
        or evaluation.team_run_id != prepared.team_run_id
        or evaluation.policy_decision != ProgramActivationDecision.KEEP_RAMPING
        or evaluation.program_status != GrowthProgramStatus.RAMPING
        or campaign.status != AutopilotCampaignStatus.COMPLETED
        or campaign.completed_at != evaluation.completed_at
        or campaign.growth_program.status != GrowthProgramStatus.RAMPING
        or not isinstance(completion_evaluation, dict)
        or completion_evaluation.get("content_hash") != evaluation.evaluation_hash
        or completion_evaluation.get("external_side_effect_count") != 0
        or memory.version != 2
        or memory_record.version != memory.version
        or memory_record.status != MemoryRecordStatus.ACTIVE
        or memory_record.structured_value.get("content_hash") != memory.content_hash
        or memory_record.expires_at != memory.expires_at
        or structured_value.get("schema_version") != PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION
        or not isinstance(lineage, dict)
        or lineage.get("previous_memory_ref") != campaign.statistics.get("program_memory_ref")
        or lineage.get("latest_campaign_ref") != expected_campaign_ref
        or lineage.get("latest_team_run_ref") != expected_team_run_ref
        or structured_value.get("authority_boundary", {}).get("can_authorize_delivery") is not False
        or structured_value.get("learning_evidence_boundary", {}).get("real_market_evidence")
        is not False
    ):
        raise ProgramJourneyTeamRunError(
            "PROGRAM_JOURNEY_SETTLEMENT_MISMATCH",
            "Campaign, activation decision, or Memory v2 lineage drifted",
        )
    return {
        "schema_version": "showra.growth.sintera-slice4-program-team-run-result.v2",
        "organization_id": str(prepared.organization_id),
        "team_id": str(prepared.team_id),
        "runtime_binding_id": str(prepared.binding_id),
        "team_run_id": str(prepared.team_run_id),
        "growth_program_id": str(prepared.growth_program_id),
        "campaign_id": str(prepared.campaign_id),
        "status": summary.status,
        "team_run_status": summary.status,
        "outcome": summary.outcome,
        "campaign_status": campaign.status,
        "program_status": campaign.growth_program.status,
        "activation_decision": evaluation.policy_decision.value,
        "activation_reason_codes": list(evaluation.reason_codes),
        "evaluation_hash": evaluation.evaluation_hash,
        "evaluation_created": evaluation.created,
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
        "program_memory": {
            "schema_version": structured_value["schema_version"],
            "memory_ref": memory.memory_ref,
            "content_hash": memory.content_hash,
            "version": memory.version,
            "created": memory.created,
            "valid_from": memory.valid_from.isoformat(),
            "expires_at": memory.expires_at.isoformat(),
            "authority": "CONTEXT_ONLY",
            "real_market_evidence": False,
            "lineage": {
                "previous_memory_ref": lineage["previous_memory_ref"],
                "latest_campaign_ref": lineage["latest_campaign_ref"],
                "latest_team_run_ref": lineage["latest_team_run_ref"],
                "latest_result_content_hash": lineage["latest_result_content_hash"],
            },
        },
    }


def run_sintera_slice4_program_team_run(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    timeout_seconds: int,
) -> dict[str, object]:
    """Run the frozen 009-016 Program batch and persist its TeamRun result."""

    prepared = prepare_program_journey_team_run(
        organization_id=organization_id,
        campaign_id=campaign_id,
    )
    temporal_workflow_reused = True
    temporal_run_id = prepared.temporal_run_id
    if not prepared.completed:
        configured = RuntimeConnectionSettings.from_environment()
        providers = build_sintera_slice4_program_provider_bundle()
        run_input = build_program_journey_run_input(
            team_run_id=prepared.team_run_id,
            providers=providers,
        )
        execution = asyncio.run(
            execute_program_journey_temporal_workflow(
                prepared=prepared,
                run_input=run_input,
                timeout_seconds=timeout_seconds,
                configured=configured,
            )
        )
        record_program_journey_temporal_run_id(
            team_run_id=prepared.team_run_id,
            temporal_run_id=execution.run_id,
        )
        apply_and_finalize_program_journey_team_run(temporal_result=execution.result)
        if providers.external_side_effect_count != 0:
            raise ProgramJourneyTeamRunError(
                "PROGRAM_JOURNEY_EXTERNAL_SIDE_EFFECT_DETECTED",
                "DRY_RUN provider reported a customer-side external effect",
            )
        temporal_workflow_reused = execution.reused
        temporal_run_id = execution.run_id

    # These are deliberately separate idempotent PostgreSQL transactions.
    # A process crash after TeamRun completion or Campaign evaluation is healed
    # by the next command invocation without starting Temporal again.
    evaluation = complete_and_evaluate_program_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
        team_run_id=prepared.team_run_id,
    )
    memory = record_completed_program_campaign_memory(
        organization_id=organization_id,
        growth_program_id=prepared.growth_program_id,
        campaign_id=campaign_id,
        team_run_id=prepared.team_run_id,
        request_id=f"slice4-program-memory:{campaign_id}",
    )
    return _summary_payload(
        prepared=prepared,
        temporal_workflow_reused=temporal_workflow_reused,
        temporal_run_id=temporal_run_id,
        evaluation=evaluation,
        memory=memory,
    )


class Command(BaseCommand):
    help = (
        "Run or reuse the real Slice 4 GrowthProgram OFFLINE_REPLAY Temporal TeamRun "
        "for one already-created DRY_RUN Program Campaign."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--campaign-id", required=True)
        parser.add_argument("--timeout", type=int, default=180)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 10 or timeout_seconds > 300:
            raise CommandError("--timeout must be between 10 and 300 seconds")
        try:
            organization_id = UUID(options["organization_id"])
            campaign_id = UUID(options["campaign_id"])
        except ValueError as exc:
            raise CommandError("organization-id and campaign-id must be UUIDs") from exc
        try:
            result = run_sintera_slice4_program_team_run(
                organization_id=organization_id,
                campaign_id=campaign_id,
                timeout_seconds=timeout_seconds,
            )
        except (
            JourneyRuntimePersistenceConflict,
            ProgramCampaignEvaluationError,
            ProgramJourneyTeamRunError,
            ProgramMemoryError,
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
