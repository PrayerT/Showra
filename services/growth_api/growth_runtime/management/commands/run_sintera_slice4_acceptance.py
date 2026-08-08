"""Run the formal PostgreSQL + Temporal Slice 4 DRY_RUN acceptance path."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, replace
from decimal import Decimal
from io import StringIO
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from pydantic import ValidationError as PydanticValidationError
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import (
    GraduationServiceError,
    graduate_dry_run_experiment,
)
from experiments.models import (
    GrowthProgram,
    GrowthProgramStatus,
    SimulationClockCheckpoint,
)
from experiments.program_campaign_services import (
    ProgramCampaignCreationError,
    create_dry_run_growth_program_campaign,
)
from experiments.program_evaluation_services import ProgramCampaignEvaluationError
from experiments.services import ExperimentCreationError
from growth_runtime.company_runtime import connect_company_runtime_client
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
from growth_runtime.management.commands.run_sintera_slice3_acceptance import (
    run_postgresql_slice3_acceptance,
)
from growth_runtime.management.commands.run_sintera_slice4_program_team_run import (
    run_sintera_slice4_program_team_run,
)
from growth_runtime.program_supervisor_django_port import (
    ProgramSupervisorPersistenceConflict,
    build_program_supervisor_input_v2,
)
from growth_runtime.program_supervisor_execution import (
    ProgramSupervisorExecutionV2,
    execute_program_supervisor_v2,
)
from growth_runtime.sintera_bootstrap import (
    SinteraBootstrapError,
    ensure_sintera_slice2_temporal_prerequisite,
)
from growth_runtime.slice3_acceptance import Slice3AcceptanceAssertionError
from growth_runtime.slice4_acceptance import (
    Slice4AcceptanceAssertionError,
    assert_graduation_branch_matrix,
    assert_slice4_program_ledger,
)
from team_runtime.models import TeamRun
from team_runtime.program_journey_services import ProgramJourneyTeamRunError
from team_runtime.program_memory_services import ProgramMemoryError
from teams.models import ExecutionMode

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.sintera-slice4-postgresql-acceptance.v1"
ACCEPTANCE_RESULT = "DRY_RUN_E2E_ACCEPTED"
GRADUATION_OPERATION_KEY = "sintera-slice4-acceptance:graduation:v1"
PROGRAM_CAMPAIGN_OPERATION_KEY = "sintera-slice4-acceptance:program-campaign:batch-1:v1"
PROGRAM_CAMPAIGN_EXECUTION_PLAN = {
    "provider_profile": "OFFLINE_REPLAY",
    "channel": "CORPORATE_EMAIL",
}


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise CommandError(f"{code}: {message}")


def _summary_uuid(summary: dict[str, object], field: str) -> UUID:
    try:
        return UUID(str(summary[field]))
    except (KeyError, TypeError, ValueError) as exc:
        raise CommandError(f"SLICE4_SOURCE_SUMMARY_INVALID: {field} is not a UUID") from exc


def _latest_evaluation_checkpoint(experiment_id: UUID):
    evaluation_at = (
        SimulationClockCheckpoint.objects.filter(experiment_id=experiment_id)
        .order_by("-checkpoint_at", "-checkpoint_version")
        .values_list("checkpoint_at", flat=True)
        .first()
    )
    _require(
        evaluation_at is not None,
        "SLICE4_EVALUATION_CHECKPOINT_MISSING",
        "the completed source Experiment has no persisted simulation clock checkpoint",
    )
    return evaluation_at


def _load_promoted_program(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
) -> GrowthProgram:
    try:
        program = GrowthProgram.objects.get(
            id=growth_program_id,
            organization_id=organization_id,
        )
    except GrowthProgram.DoesNotExist as exc:
        raise CommandError(
            "SLICE4_GROWTH_PROGRAM_MISSING: PROMOTE did not persist its GrowthProgram"
        ) from exc
    _require(
        program.execution_mode == ExecutionMode.DRY_RUN
        and program.simulation
        and program.status == GrowthProgramStatus.RAMPING,
        "SLICE4_GROWTH_PROGRAM_STATE_INVALID",
        "automatic graduation must create a simulated DRY_RUN RAMPING GrowthProgram",
    )
    return program


async def _execute_program_supervisor(
    *,
    prepared,
    configured: RuntimeConnectionSettings,
    timeout_seconds: int,
) -> ProgramSupervisorExecutionV2:
    client = await connect_company_runtime_client(
        address=configured.address,
        namespace=prepared.temporal_namespace,
    )
    return await execute_program_supervisor_v2(
        client,
        prepared=prepared,
        completed_campaign_runs=1,
        minimum_continuation_count=1,
        timeout_seconds=timeout_seconds,
    )


def _run_program_supervisor_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    timeout_seconds: int,
) -> ProgramSupervisorExecutionV2:
    prepared = build_program_supervisor_input_v2(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
        initial_timer_delay_seconds=1,
        # Force one real Continue-As-New in formal acceptance.  The stable
        # Workflow ID must survive it and the helper waits for that proof
        # before issuing the persisted STOP command.
        continue_as_new_every=2,
    )
    configured = RuntimeConnectionSettings.from_environment()
    _require(
        configured.namespace == prepared.temporal_namespace
        and configured.task_queue == prepared.task_queue,
        "SLICE4_PROGRAM_SUPERVISOR_RUNTIME_MISMATCH",
        "configured Temporal namespace/task queue differs from the Program binding",
    )
    return asyncio.run(
        _execute_program_supervisor(
            prepared=prepared,
            configured=configured,
            timeout_seconds=timeout_seconds,
        )
    )


def _program_v2_temporal_receipt(
    *,
    organization_id: UUID,
    team_run_id: UUID,
) -> dict[str, str]:
    try:
        team_run = TeamRun.objects.get(
            id=team_run_id,
            organization_id=organization_id,
        )
    except TeamRun.DoesNotExist as exc:
        raise CommandError(
            "SLICE4_PROGRAM_V2_HISTORY_UNRECEIPTED: Program TeamRun is missing"
        ) from exc
    expected_prefix = "showra-growth-program-journey:"
    _require(
        team_run.started_at is not None
        and team_run.completed_at is not None
        and team_run.child_workflow_id.startswith(expected_prefix)
        and team_run.child_workflow_id.endswith(":v2")
        and bool(team_run.child_workflow_run_id),
        "SLICE4_PROGRAM_V2_HISTORY_UNRECEIPTED",
        "Program Journey v2 must have a durable workflow ID and Temporal run receipt",
    )
    return {
        "workflow_id": team_run.child_workflow_id,
        "run_id": team_run.child_workflow_run_id,
    }


def _replay_binding_histories(*, binding_id: UUID) -> dict[str, object]:
    replay_stdout = StringIO()
    call_command(
        "replay_growth_runtime_history",
        binding_id=str(binding_id),
        no_color=True,
        stdout=replay_stdout,
    )
    replay_result = replay_stdout.getvalue().strip()
    history_match = re.search(r"histories=(\d+)", replay_result)
    history_count = int(history_match.group(1)) if history_match is not None else 0
    _require(
        replay_result.startswith("Growth runtime replay passed:") and history_count >= 5,
        "SLICE4_TEMPORAL_REPLAY_INCOMPLETE",
        (
            "binding replay must include Portfolio, source Journey, Program Supervisor "
            "Continue-As-New, and Program Journey v2 histories"
        ),
    )
    return {
        "passed": True,
        "history_count": history_count,
        "program_journey_v2_required": True,
        "program_supervisor_v2_required": True,
        "result": replay_result,
    }


def run_postgresql_slice4_acceptance(
    *,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> dict[str, object]:
    """Execute and replay the complete Slice 4 golden DRY_RUN ledger."""

    if connection.vendor != "postgresql":
        raise CommandError(
            "POSTGRESQL_REQUIRED: formal Slice 4 acceptance refuses non-PostgreSQL databases"
        )

    ensure_sintera_slice2_temporal_prerequisite(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )

    slice3 = run_postgresql_slice3_acceptance(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )
    _require(
        slice3.get("accepted") is True and slice3.get("external_side_effect_count") == 0,
        "SLICE4_SOURCE_ACCEPTANCE_INVALID",
        "Slice 3 must be authoritatively accepted with zero customer-side effects",
    )
    organization_id = _summary_uuid(slice3, "organization_id")
    experiment_id = _summary_uuid(slice3, "experiment_id")
    source_campaign_id = _summary_uuid(slice3, "campaign_id")
    binding_id = _summary_uuid(slice3, "runtime_binding_id")
    evaluation_at = _latest_evaluation_checkpoint(experiment_id)

    graduation = graduate_dry_run_experiment(
        organization_id=organization_id,
        experiment_id=experiment_id,
        operation_key=GRADUATION_OPERATION_KEY,
        evaluation_at=evaluation_at,
    )
    graduation_replay = graduate_dry_run_experiment(
        organization_id=organization_id,
        experiment_id=experiment_id,
        operation_key=GRADUATION_OPERATION_KEY,
        evaluation_at=evaluation_at,
    )
    _require(
        graduation.decision is GraduationDecisionKind.PROMOTE
        and graduation.growth_program_id is not None,
        "SLICE4_GOLDEN_GRADUATION_NOT_PROMOTED",
        "the fixed positive Scenario must persist PROMOTE and a GrowthProgram",
    )
    _require(
        graduation_replay.created is False
        and graduation_replay == replace(graduation, created=False),
        "SLICE4_GRADUATION_IDEMPOTENCY_MISMATCH",
        "graduation command replay changed the immutable decision or Program",
    )

    program = _load_promoted_program(
        organization_id=organization_id,
        growth_program_id=graduation.growth_program_id,
    )
    campaign = create_dry_run_growth_program_campaign(
        organization_id=organization_id,
        team_id=program.team_id,
        runtime_binding_id=program.runtime_binding_id,
        growth_program_id=program.id,
        operation_key=PROGRAM_CAMPAIGN_OPERATION_KEY,
        execution_plan=PROGRAM_CAMPAIGN_EXECUTION_PLAN,
        target_count=10,
        campaign_budget_cap=Decimal("20.00"),
        decision_at=program.started_at,
    )
    campaign_replay = create_dry_run_growth_program_campaign(
        organization_id=organization_id,
        team_id=program.team_id,
        runtime_binding_id=program.runtime_binding_id,
        growth_program_id=program.id,
        operation_key=PROGRAM_CAMPAIGN_OPERATION_KEY,
        execution_plan=PROGRAM_CAMPAIGN_EXECUTION_PLAN,
        target_count=10,
        campaign_budget_cap=Decimal("20.00"),
        decision_at=program.started_at,
    )
    _require(
        campaign_replay.created is False
        and campaign_replay.campaign_id == campaign.campaign_id
        and campaign_replay.request_fingerprint == campaign.request_fingerprint
        and campaign_replay.parent_fingerprint == campaign.parent_fingerprint,
        "SLICE4_PROGRAM_CAMPAIGN_IDEMPOTENCY_MISMATCH",
        "stable Program Campaign command did not reuse the second overall Campaign",
    )

    supervisor = _run_program_supervisor_v2(
        organization_id=organization_id,
        growth_program_id=program.id,
        timeout_seconds=timeout_seconds,
    )
    _require(
        supervisor.result.final_status == "STOPPED"
        and supervisor.result.completed_campaign_runs == 1
        and supervisor.continuation_count >= 1
        and supervisor.completed_snapshot.continuation_count >= 1
        and supervisor.completed_snapshot.reconciliation_pending is False
        and supervisor.completed_snapshot.active_child_workflow_id is None
        and supervisor.campaign_ref.startswith(f"autopilot-campaign:{campaign.campaign_id}:v")
        and bool(supervisor.start_receipt_hash)
        and bool(supervisor.completion_receipt_hash)
        and supervisor.external_side_effect_count == 0,
        "SLICE4_PROGRAM_SUPERVISOR_INCOMPLETE",
        (
            "Timer-driven Program Supervisor must complete and reconcile the second "
            "Campaign across a real Continue-As-New with durable PostgreSQL receipts"
        ),
    )

    first_program_run = run_sintera_slice4_program_team_run(
        organization_id=organization_id,
        campaign_id=campaign.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    first_ledger = assert_slice4_program_ledger(
        organization_id=organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.campaign_id,
        team_run_id=_summary_uuid(first_program_run, "team_run_id"),
        command_summary=first_program_run,
    )
    replayed_program_run = run_sintera_slice4_program_team_run(
        organization_id=organization_id,
        campaign_id=campaign.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    replayed_ledger = assert_slice4_program_ledger(
        organization_id=organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.campaign_id,
        team_run_id=_summary_uuid(replayed_program_run, "team_run_id"),
        command_summary=replayed_program_run,
    )
    _require(
        first_program_run.get("temporal_workflow_reused") is True
        and replayed_program_run.get("temporal_workflow_reused") is True
        and first_program_run.get("team_run_id") == supervisor.child_team_run_id
        and replayed_ledger == first_ledger,
        "SLICE4_PROGRAM_COMMAND_REPLAY_MISMATCH",
        "Program TeamRun replay changed Campaign, delivery, evaluation, or Memory ledgers",
    )

    program_temporal_receipt = _program_v2_temporal_receipt(
        organization_id=organization_id,
        team_run_id=first_ledger.team_run_id,
    )
    _require(
        program_temporal_receipt["workflow_id"] == supervisor.child_workflow_id
        and program_temporal_receipt["run_id"] == supervisor.child_workflow_run_id,
        "SLICE4_PROGRAM_SUPERVISOR_CHILD_RECEIPT_MISMATCH",
        "Supervisor completion receipt does not match the durable child TeamRun receipt",
    )
    branches = assert_graduation_branch_matrix()
    replay = _replay_binding_histories(binding_id=binding_id)

    _require(
        first_ledger.external_side_effect_count == 0
        and slice3.get("external_side_effect_count") == 0,
        "SLICE4_EXTERNAL_SIDE_EFFECT_DETECTED",
        "formal DRY_RUN acceptance requires zero customer-side external effects",
    )

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "acceptance_result": ACCEPTANCE_RESULT,
        "database": {"backend": "postgresql", "authoritative": True},
        "organization_id": str(organization_id),
        "team_id": str(program.team_id),
        "runtime_binding_id": str(binding_id),
        "source_experiment_id": str(experiment_id),
        "source_campaign_id": str(source_campaign_id),
        "graduation": {
            "decision_id": str(graduation.graduation_decision_id),
            "decision": GraduationDecisionKind.PROMOTE.value,
            "reason_codes": list(graduation.reason_codes),
            "growth_program_id": str(program.id),
            "idempotent_replay": True,
        },
        "growth_program": {
            "id": str(program.id),
            "status": first_ledger.program_status,
            "activation_decision": first_ledger.activation_decision,
            "program_campaign_count": first_ledger.program_campaign_count,
        },
        "campaigns": {
            "overall_count": 2,
            "source_campaign_id": str(source_campaign_id),
            "program_campaign_id": str(first_ledger.program_campaign_id),
            "program_batch_ordinal": campaign.batch_ordinal,
            "second_overall_campaign_completed": True,
        },
        "program_ledger": first_ledger.as_dict(),
        "program_memory": {
            "version": first_ledger.program_memory_version,
            "ref": first_ledger.program_memory_ref,
            "content_hash": first_ledger.program_memory_content_hash,
            "active_version": "v2",
        },
        "program_supervisor": {
            "workflow_id": supervisor.workflow_id,
            "first_execution_run_id": supervisor.first_execution_run_id,
            "result_run_id": supervisor.result_run_id,
            "continuation_count": supervisor.continuation_count,
            "completed_campaign_runs": supervisor.result.completed_campaign_runs,
            "child_workflow_id": supervisor.child_workflow_id,
            "child_workflow_run_id": supervisor.child_workflow_run_id,
            "start_receipt_hash": supervisor.start_receipt_hash,
            "completion_receipt_hash": supervisor.completion_receipt_hash,
            "stopped": True,
        },
        "graduation_branches": [asdict(item) for item in branches],
        "idempotency": {
            "graduation_reused": True,
            "program_campaign_reused": True,
            "program_team_run_workflow_reused": True,
            "program_supervisor_receipted": True,
            "ledger_unchanged": True,
        },
        "replay": replay
        | {
            "program_journey_v2_workflow_id": program_temporal_receipt["workflow_id"],
            "program_journey_v2_run_id": program_temporal_receipt["run_id"],
        },
        "external_side_effect_count": 0,
        "evidence_scope": {
            "proves": [
                "DRY_RUN_ORCHESTRATION",
                "SAME_MODE_EXPERIMENT_GRADUATION",
                "SECOND_OVERALL_CAMPAIGN",
                "PROGRAM_MEMORY_V2",
                "TIMER_DRIVEN_PROGRAM_SUPERVISOR_V2",
                "PROGRAM_SUPERVISOR_CONTINUE_AS_NEW",
                "PROGRAM_SUPERVISOR_POSTGRESQL_RECEIPTS",
                "TEMPORAL_PROGRAM_JOURNEY_V2_REPLAY",
                "ZERO_CUSTOMER_SIDE_EXTERNAL_EFFECTS",
            ],
            "does_not_prove": [
                "REAL_BUYER_DISCOVERY",
                "REAL_EMAIL_OR_CHANNEL_DELIVERY",
                "LIVE_MARKET_DEMAND",
                "LIVE_COMPLIANCE_OR_ADMISSION",
            ],
        },
    }


class Command(BaseCommand):
    help = (
        "Run or reuse formal SINTERA Slice 4 on an already running PostgreSQL/Temporal "
        "stack. Customer-side external effects remain zero."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument(
            "--fixture-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )
        parser.add_argument("--timeout", type=int, default=300)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 600:
            raise CommandError("--timeout must be between 30 and 600 seconds")
        try:
            result = run_postgresql_slice4_acceptance(
                organization_slug=options["organization_slug"],
                fixture_dir=Path(options["fixture_dir"]),
                timeout_seconds=timeout_seconds,
            )
        except (
            ExperimentCreationError,
            GraduationServiceError,
            JourneyRuntimePersistenceConflict,
            ProgramCampaignCreationError,
            ProgramCampaignEvaluationError,
            ProgramJourneyTeamRunError,
            ProgramMemoryError,
            ProgramSupervisorPersistenceConflict,
            PydanticValidationError,
            RPCError,
            RuntimeConfigurationError,
            SinteraBootstrapError,
            Slice3AcceptanceAssertionError,
            Slice4AcceptanceAssertionError,
            TemporalError,
            TimeoutError,
            RuntimeError,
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
