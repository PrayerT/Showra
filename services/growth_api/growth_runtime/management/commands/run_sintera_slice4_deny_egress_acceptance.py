"""Run the Slice 4 OFFLINE_REPLAY path inside an OS deny-egress container.

This is deliberately a complementary gate.  Its file-backed SQLite database
lets the Temporal server, Worker, and application service path share one
networkless container, but it does not replace the authoritative PostgreSQL
acceptance for locking, isolation, or transaction semantics.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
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
    AutopilotCampaign,
    GrowthProgram,
    GrowthProgramStatus,
    SimulationClockCheckpoint,
)
from experiments.program_campaign_services import (
    ProgramCampaignCreationError,
    create_dry_run_growth_program_campaign,
)
from experiments.program_evaluation_services import ProgramCampaignEvaluationError
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.config import RuntimeConfigurationError
from growth_runtime.deny_egress import (
    DenyEgressAssertionError,
    assert_deny_egress_runtime,
)
from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
from growth_runtime.management.commands.bootstrap_sintera_slice3_context import (
    bootstrap_sintera_slice3_context,
)
from growth_runtime.management.commands.run_growth_portfolio_worker import (
    unsafe_worker_environment_names,
)
from growth_runtime.management.commands.run_sintera_slice2_team_run import (
    run_sintera_slice2_team_run,
)
from growth_runtime.management.commands.run_sintera_slice3_acceptance import (
    _create_or_reuse_experiment,
)
from growth_runtime.management.commands.run_sintera_slice3_deny_egress_acceptance import (
    _project_frozen_catalog,
)
from growth_runtime.management.commands.run_sintera_slice3_team_run import (
    run_sintera_slice3_team_run,
)
from growth_runtime.management.commands.run_sintera_slice4_program_team_run import (
    run_sintera_slice4_program_team_run,
)
from growth_runtime.slice3_acceptance import (
    assert_slice3_ledger,
)
from growth_runtime.slice4_acceptance import (
    Slice4AcceptanceAssertionError,
    assert_graduation_branch_matrix,
    assert_slice4_program_ledger,
)
from journeys.slice3_scenario import build_sintera_slice3_provider_bundle
from organizations.models import Organization
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    DEFAULT_ORGANIZATION_NAME,
    run_sintera_slice2_acceptance,
)
from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    SimulationScenario,
)
from team_runtime.models import TeamRun, TeamRuntimeBinding
from team_runtime.program_journey_services import ProgramJourneyTeamRunError
from team_runtime.program_memory_services import ProgramMemoryError
from teams.models import ExecutionMode, GrowthMandate, MandateStatus

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.slice4-deny-egress-acceptance.v1"
ACCEPTANCE_RESULT = "SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED"
DEFAULT_ORGANIZATION_SLUG = "sintera-slice4-deny-egress"
GRADUATION_OPERATION_KEY = "slice4-deny-egress:graduation:v1"
PROGRAM_CAMPAIGN_OPERATION_KEY = "slice4-deny-egress:program-campaign:batch-1:v1"
PROGRAM_CAMPAIGN_EXECUTION_PLAN = {
    "provider_profile": "OFFLINE_REPLAY",
    "channel": "CORPORATE_EMAIL",
}


@dataclass(frozen=True, slots=True)
class DenyEgressSlice4Context:
    organization_id: UUID
    experiment_id: UUID
    source_campaign_id: UUID
    runtime_binding_id: UUID
    evaluation_at: datetime


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise CommandError(f"{code}: {message}")


def _load_source_context(
    *,
    organization_slug: str,
    slice3_summary: dict[str, object],
) -> DenyEgressSlice4Context:
    try:
        organization = Organization.objects.get(slug=organization_slug)
        journey = slice3_summary["journey"]
        if not isinstance(journey, dict):
            raise TypeError("journey summary is not an object")
        source_campaign_id = UUID(str(journey["campaign_id"]))
        source_campaign = AutopilotCampaign.objects.select_related(
            "experiment",
            "runtime_binding",
        ).get(
            id=source_campaign_id,
            organization=organization,
        )
    except (
        Organization.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        raise CommandError(
            "SLICE4_DENY_EGRESS_SOURCE_CONTEXT_INVALID: "
            "Slice 3 did not leave a resolvable Experiment Campaign"
        ) from exc
    _require(
        source_campaign.experiment_id is not None,
        "SLICE4_DENY_EGRESS_SOURCE_EXPERIMENT_MISSING",
        "source Campaign must belong to the completed MarketExperiment path",
    )
    evaluation_at = (
        SimulationClockCheckpoint.objects.filter(
            experiment_id=source_campaign.experiment_id,
        )
        .order_by("-checkpoint_at", "-checkpoint_version")
        .values_list("checkpoint_at", flat=True)
        .first()
    )
    _require(
        evaluation_at is not None,
        "SLICE4_DENY_EGRESS_EVALUATION_CHECKPOINT_MISSING",
        "the source Experiment has no frozen simulation clock checkpoint",
    )
    return DenyEgressSlice4Context(
        organization_id=organization.id,
        experiment_id=source_campaign.experiment_id,
        source_campaign_id=source_campaign.id,
        runtime_binding_id=source_campaign.runtime_binding_id,
        evaluation_at=evaluation_at,
    )


def _run_slice3_prerequisite(
    *,
    organization_slug: str,
    timeout_seconds: int,
) -> dict[str, object]:
    """Build the same versioned Slice 3 context used by the formal gate."""

    try:
        network = assert_deny_egress_runtime()
    except DenyEgressAssertionError as exc:
        raise CommandError(str(exc)) from exc
    unsafe_environment_names = unsafe_worker_environment_names()
    _require(
        not unsafe_environment_names,
        "SLICE4_DENY_EGRESS_CREDENTIAL_ENVIRONMENT",
        "credential-bearing environment variables are forbidden: "
        + ", ".join(unsafe_environment_names),
    )

    fixture_dir = Path(settings.BASE_DIR) / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
    scenario_origin = build_sintera_slice3_provider_bundle().fixture.origin
    _project_frozen_catalog(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
    )
    legacy_scan = run_sintera_slice2_acceptance(
        organization_slug=organization_slug,
        organization_name=DEFAULT_ORGANIZATION_NAME,
        fixture_dir=fixture_dir,
        mandate_effective_from=scenario_origin - timedelta(days=1),
    )
    _require(
        legacy_scan.get("product_count") == 50
        and legacy_scan.get("external_side_effect_count") == 0,
        "SLICE4_DENY_EGRESS_LEGACY_CONTEXT_INVALID",
        "the frozen Slice 2 bootstrap must classify 50 products with zero effects",
    )
    legacy_portfolio = run_sintera_slice2_team_run(
        organization_slug=organization_slug,
        timeout_seconds=timeout_seconds,
    )
    _require(
        legacy_portfolio.get("product_count") == 50
        and legacy_portfolio.get("external_side_effect_count") == 0,
        "SLICE4_DENY_EGRESS_LEGACY_TEAM_RUN_INVALID",
        "the legacy Portfolio TeamRun must drain before versioned context upgrade",
    )

    context = bootstrap_sintera_slice3_context(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )
    portfolio = context["portfolio"]
    _require(
        isinstance(portfolio, dict)
        and portfolio.get("product_count") == 50
        and portfolio.get("hypothesis_count") == 6
        and bool(portfolio.get("selected_hypothesis_id"))
        and portfolio.get("external_side_effect_count") == 0,
        "SLICE4_DENY_EGRESS_PORTFOLIO_INVALID",
        "the upgraded Portfolio Workflow must select one of six frozen hypotheses",
    )

    organization_id = UUID(str(context["organization_id"]))
    team_id = UUID(str(context["team_id"]))
    binding = TeamRuntimeBinding.objects.get(id=context["runtime_binding_id"])
    scenario = SimulationScenario.objects.get(
        id=binding.scenario_id,
        organization_id=organization_id,
    )
    mandate = GrowthMandate.objects.get(id=context["mandate_id"])
    hypothesis = ProductMarketHypothesis.objects.get(
        id=context["selected_hypothesis_id"],
        organization_id=organization_id,
        team_id=team_id,
        mandate=mandate,
        portfolio_snapshot_id=context["portfolio_snapshot_id"],
    )
    _require(
        binding.task_queue == COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
        and mandate.status == MandateStatus.ACTIVE
        and mandate.allow_auto_promote
        and hypothesis.status
        in {
            ProductMarketHypothesisStatus.SELECTED,
            ProductMarketHypothesisStatus.TESTING,
        },
        "SLICE4_DENY_EGRESS_UPGRADED_CONTEXT_INVALID",
        "the versioned Slice 3 context must pin an auto-promotable DRY_RUN lineage",
    )

    created = _create_or_reuse_experiment(
        organization_id=organization_id,
        team_id=team_id,
        binding=binding,
        mandate=mandate,
        hypothesis=hypothesis,
        scenario_clock_origin=scenario.clock_origin,
    )
    experiment_replay = _create_or_reuse_experiment(
        organization_id=organization_id,
        team_id=team_id,
        binding=binding,
        mandate=mandate,
        hypothesis=hypothesis,
        scenario_clock_origin=scenario.clock_origin,
    )
    _require(
        experiment_replay.created is False
        and experiment_replay.experiment_id == created.experiment_id
        and experiment_replay.campaign_id == created.campaign_id,
        "SLICE4_DENY_EGRESS_EXPERIMENT_REPLAY_MISMATCH",
        "stable Experiment command did not reuse the source Experiment and Campaign",
    )

    first_journey = run_sintera_slice3_team_run(
        organization_id=organization_id,
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    first_ledger = assert_slice3_ledger(
        campaign_id=created.campaign_id,
        journey_summary=first_journey,
    )
    replayed_journey = run_sintera_slice3_team_run(
        organization_id=organization_id,
        campaign_id=created.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    replayed_ledger = assert_slice3_ledger(
        campaign_id=created.campaign_id,
        journey_summary=replayed_journey,
    )
    _require(
        replayed_journey.get("temporal_workflow_reused") is True
        and replayed_ledger == first_ledger
        and first_ledger.external_side_effect_count == 0,
        "SLICE4_DENY_EGRESS_SOURCE_JOURNEY_REPLAY_MISMATCH",
        "source Journey replay changed its zero-side-effect ledger",
    )
    return {
        "accepted": True,
        "organization_id": str(organization_id),
        "runtime_binding_id": str(binding.id),
        "experiment_id": str(created.experiment_id),
        "campaign_id": str(created.campaign_id),
        "journey": first_ledger.as_dict(),
        "network": network.as_dict(),
        "external_side_effect_count": 0,
    }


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
            "SLICE4_DENY_EGRESS_PROGRAM_MISSING: PROMOTE did not persist a GrowthProgram"
        ) from exc
    _require(
        program.execution_mode == ExecutionMode.DRY_RUN
        and program.simulation
        and program.status == GrowthProgramStatus.RAMPING,
        "SLICE4_DENY_EGRESS_PROGRAM_STATE_INVALID",
        "graduation must create a simulated DRY_RUN RAMPING GrowthProgram",
    )
    return program


def _program_temporal_receipt(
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
            "SLICE4_DENY_EGRESS_PROGRAM_HISTORY_UNRECEIPTED: Program TeamRun is missing"
        ) from exc
    _require(
        team_run.child_workflow_id.startswith("showra-growth-program-journey:")
        and team_run.child_workflow_id.endswith(":v2")
        and bool(team_run.child_workflow_run_id),
        "SLICE4_DENY_EGRESS_PROGRAM_HISTORY_UNRECEIPTED",
        "Program Journey v2 must retain its Temporal workflow and run receipt",
    )
    return {
        "workflow_id": team_run.child_workflow_id,
        "run_id": team_run.child_workflow_run_id,
    }


def _replay_binding_histories(*, binding_id: UUID) -> dict[str, object]:
    stdout = StringIO()
    call_command(
        "replay_growth_runtime_history",
        binding_id=str(binding_id),
        history_retention_hours=24,
        stdout=stdout,
    )
    result = stdout.getvalue().strip()
    history_match = re.search(r"histories=(\d+)", result)
    history_count = int(history_match.group(1)) if history_match is not None else 0
    _require(
        result.startswith("Growth runtime replay passed:") and history_count >= 3,
        "SLICE4_DENY_EGRESS_REPLAY_INCOMPLETE",
        "replay must cover Portfolio, source Journey, and Program Journey v2 histories",
    )
    return {
        "passed": True,
        "history_count": history_count,
        "program_journey_v2_required": True,
        "result": result,
    }


def run_slice4_deny_egress_acceptance(
    *,
    organization_slug: str,
    timeout_seconds: int,
) -> dict[str, object]:
    """Execute the complete Slice 4 golden path with customer egress denied."""

    _require(
        connection.vendor == "sqlite" and str(connection.settings_dict["NAME"]) != ":memory:",
        "SLICE4_DENY_EGRESS_DATABASE_INVALID",
        "the complementary gate requires a file-backed ephemeral SQLite database",
    )
    slice3 = _run_slice3_prerequisite(
        organization_slug=organization_slug,
        timeout_seconds=timeout_seconds,
    )
    _require(
        slice3.get("accepted") is True and slice3.get("external_side_effect_count") == 0,
        "SLICE4_DENY_EGRESS_SOURCE_ACCEPTANCE_INVALID",
        "the Slice 3 deny-egress prerequisite must pass with zero external effects",
    )
    context = _load_source_context(
        organization_slug=organization_slug,
        slice3_summary=slice3,
    )

    graduation = graduate_dry_run_experiment(
        organization_id=context.organization_id,
        experiment_id=context.experiment_id,
        operation_key=GRADUATION_OPERATION_KEY,
        evaluation_at=context.evaluation_at,
    )
    graduation_replay = graduate_dry_run_experiment(
        organization_id=context.organization_id,
        experiment_id=context.experiment_id,
        operation_key=GRADUATION_OPERATION_KEY,
        evaluation_at=context.evaluation_at,
    )
    _require(
        graduation.decision is GraduationDecisionKind.PROMOTE
        and graduation.growth_program_id is not None,
        "SLICE4_DENY_EGRESS_GRADUATION_NOT_PROMOTED",
        "the fixed positive Scenario must persist PROMOTE and a GrowthProgram",
    )
    _require(
        graduation_replay.created is False
        and graduation_replay == replace(graduation, created=False),
        "SLICE4_DENY_EGRESS_GRADUATION_REPLAY_MISMATCH",
        "graduation replay changed the immutable decision or Program",
    )

    program = _load_promoted_program(
        organization_id=context.organization_id,
        growth_program_id=graduation.growth_program_id,
    )
    campaign = create_dry_run_growth_program_campaign(
        organization_id=context.organization_id,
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
        organization_id=context.organization_id,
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
        "SLICE4_DENY_EGRESS_PROGRAM_CAMPAIGN_REPLAY_MISMATCH",
        "stable Program Campaign command did not reuse the second Campaign",
    )

    first_program_run = run_sintera_slice4_program_team_run(
        organization_id=context.organization_id,
        campaign_id=campaign.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    first_ledger = assert_slice4_program_ledger(
        organization_id=context.organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.campaign_id,
        team_run_id=UUID(str(first_program_run["team_run_id"])),
        command_summary=first_program_run,
    )
    replayed_program_run = run_sintera_slice4_program_team_run(
        organization_id=context.organization_id,
        campaign_id=campaign.campaign_id,
        timeout_seconds=timeout_seconds,
    )
    replayed_ledger = assert_slice4_program_ledger(
        organization_id=context.organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.campaign_id,
        team_run_id=UUID(str(replayed_program_run["team_run_id"])),
        command_summary=replayed_program_run,
    )
    _require(
        replayed_program_run.get("temporal_workflow_reused") is True
        and replayed_ledger == first_ledger,
        "SLICE4_DENY_EGRESS_PROGRAM_REPLAY_MISMATCH",
        "Program TeamRun replay changed Campaign, delivery, evaluation, or Memory ledgers",
    )

    temporal_receipt = _program_temporal_receipt(
        organization_id=context.organization_id,
        team_run_id=first_ledger.team_run_id,
    )
    branches = assert_graduation_branch_matrix()
    replay = _replay_binding_histories(binding_id=context.runtime_binding_id)
    _require(
        first_ledger.external_side_effect_count == 0
        and first_program_run.get("external_side_effect_count") == 0,
        "SLICE4_DENY_EGRESS_EXTERNAL_SIDE_EFFECT_DETECTED",
        "the Program path must report zero customer-side external effects",
    )

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "acceptance_result": ACCEPTANCE_RESULT,
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": "OFFLINE_REPLAY",
        "database": {
            "backend": "sqlite",
            "ephemeral": True,
            "complementary_only": True,
            "does_not_replace_postgresql_acceptance": True,
        },
        "network": slice3["network"],
        "organization_id": str(context.organization_id),
        "runtime_binding_id": str(context.runtime_binding_id),
        "source_experiment_id": str(context.experiment_id),
        "source_campaign_id": str(context.source_campaign_id),
        "graduation": {
            "decision_id": str(graduation.graduation_decision_id),
            "decision": GraduationDecisionKind.PROMOTE.value,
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
            "source_campaign_id": str(context.source_campaign_id),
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
        "graduation_branches": [
            {
                "decision": branch.decision,
                "reason_codes": list(branch.reason_codes),
                "input_hash": branch.input_hash,
            }
            for branch in branches
        ],
        "idempotency": {
            "graduation_reused": True,
            "program_campaign_reused": True,
            "program_team_run_workflow_reused": True,
            "ledger_unchanged": True,
        },
        "replay": replay
        | {
            "program_journey_v2_workflow_id": temporal_receipt["workflow_id"],
            "program_journey_v2_run_id": temporal_receipt["run_id"],
        },
        "external_side_effect_count": 0,
        "evidence_scope": {
            "proves": [
                "OS_LEVEL_DENY_EGRESS",
                "OFFLINE_REPLAY_TEMPORAL_WORKER_PATH",
                "SAME_MODE_EXPERIMENT_GRADUATION",
                "SECOND_OVERALL_CAMPAIGN",
                "PROGRAM_MEMORY_V2",
                "ZERO_CUSTOMER_SIDE_EXTERNAL_EFFECTS",
            ],
            "does_not_prove": [
                "POSTGRESQL_LOCKING_OR_TRANSACTION_SEMANTICS",
                "REAL_BUYER_DISCOVERY",
                "REAL_EMAIL_OR_CHANNEL_DELIVERY",
                "LIVE_MARKET_DEMAND",
                "LIVE_COMPLIANCE_OR_ADMISSION",
            ],
        },
    }


class Command(BaseCommand):
    help = (
        "Run the complete SINTERA Slice 4 OFFLINE_REPLAY path inside the "
        "complementary OS deny-egress container."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", default=DEFAULT_ORGANIZATION_SLUG)
        parser.add_argument("--timeout", type=int, default=300)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 600:
            raise CommandError("--timeout must be between 30 and 600 seconds")
        try:
            result = run_slice4_deny_egress_acceptance(
                organization_slug=options["organization_slug"],
                timeout_seconds=timeout_seconds,
            )
        except (
            GraduationServiceError,
            JourneyRuntimePersistenceConflict,
            ProgramCampaignCreationError,
            ProgramCampaignEvaluationError,
            ProgramJourneyTeamRunError,
            ProgramMemoryError,
            PydanticValidationError,
            RPCError,
            RuntimeConfigurationError,
            Slice4AcceptanceAssertionError,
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
