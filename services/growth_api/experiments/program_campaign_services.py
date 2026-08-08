from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from journeys.models import BudgetReservation, ReservationStatus
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    ProductMarketHypothesisStatus,
    ScenarioExecutionProfile,
    SimulationScenarioStatus,
)
from providers.program_fixture_contract import (
    PROGRAM_ACCOUNT_BATCH_HASH_V1,
    PROGRAM_ACCOUNT_BATCH_REF_V1,
    PROGRAM_PROVIDER_SCENARIO_REF_V1,
    assert_program_account_batch_frozen,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from team_runtime.program_memory_services import (
    ProgramMemoryError,
    ProgramMemoryProjection,
    ensure_graduated_program_memory,
    resolve_active_program_memory,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperimentStatus,
    SimulationClockCheckpoint,
)
from .program_campaign_fingerprints import (
    GrowthProgramParentFingerprintInput,
    ProgramCampaignRequestFingerprintInput,
)

PROGRAM_CAMPAIGN_SAFE_STRATEGY_FIELDS = frozenset({"provider_profile", "channel"})
PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION = "program-campaign-evaluation.v1"
PROGRAM_CAMPAIGN_EVALUATION_FIELDS = frozenset(
    {
        "schema_version",
        "organization_id",
        "execution_mode",
        "simulation",
        "scenario_id",
        "correlation_id",
        "growth_program_ref",
        "campaign_ref",
        "team_run_ref",
        "parent_fingerprint",
        "campaign_fingerprint",
        "admission_hash",
        "artifact_receipts",
        "application_refs",
        "stage_receipts",
        "delivery_receipts",
        "followup_closure_refs",
        "metrics",
        "policy_input",
        "policy_result",
        "program_status_before",
        "program_status_after",
        "completed_at",
        "external_side_effect_count",
        "evidence_refs",
        "content_hash",
    }
)
PROGRAM_CAMPAIGN_OPEN_STATUSES = frozenset(
    {
        AutopilotCampaignStatus.QUEUED,
        AutopilotCampaignStatus.RUNNING,
        AutopilotCampaignStatus.PAUSED,
    }
)
PROGRAM_CAMPAIGN_ALLOWED_PROGRAM_STATUSES = frozenset(
    {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }
)
ACTIVE_RESERVATION_STATUSES = (
    ReservationStatus.RESERVED,
    ReservationStatus.COMMITTED,
)
DEMO_MAX_TARGET_COUNT = 10
DEMO_MAX_DAILY_DELIVERY_LIMIT = 10


class ProgramCampaignCreationError(ValueError):
    """Fail-closed deterministic Program Campaign admission error."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ProgramCampaignCreationResult:
    growth_program_id: UUID
    campaign_id: UUID
    operation_key: str
    batch_ordinal: int
    parent_fingerprint: str
    request_fingerprint: str
    created: bool


@dataclass(frozen=True, slots=True)
class _LockedProgramScope:
    binding: TeamRuntimeBinding
    program: GrowthProgram
    mandate: GrowthMandate
    decision: GraduationDecision


def _fail(reason_code: str, message: str) -> None:
    raise ProgramCampaignCreationError(reason_code, message)


def _decimal(value: Decimal, *, field: str) -> Decimal:
    try:
        normalized = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", f"{field} must be a finite decimal")
    if not normalized.is_finite():
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", f"{field} must be a finite decimal")
    try:
        quantized = normalized.quantize(Decimal("0.01"))
    except InvalidOperation:
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", f"{field} exceeds supported precision")
    if normalized != quantized:
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", f"{field} supports at most two decimals")
    return quantized


def _strict_strategy_plan(value: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(value, Mapping):
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", "execution_plan must be a JSON object")
    normalized = dict(value)
    if set(normalized) != PROGRAM_CAMPAIGN_SAFE_STRATEGY_FIELDS:
        _fail(
            "PROGRAM_CAMPAIGN_PLAN_OUTSIDE_PLAYBOOK",
            "execution_plan must contain only provider_profile and channel",
        )
    for field, item in normalized.items():
        if not isinstance(item, str) or not item or item != item.strip():
            _fail(
                "PROGRAM_CAMPAIGN_INPUT_INVALID",
                f"execution_plan.{field} must be canonical non-empty text",
            )
    try:
        json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", f"execution_plan is not JSON: {exc}")
    return normalized


def _verified_hash_document(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        _fail("PROGRAM_CAMPAIGN_LINEAGE_INVALID", f"{field} must be a non-empty object")
    document = dict(value)
    declared_hash = document.pop("content_hash", None)
    if not isinstance(declared_hash, str) or declared_hash != canonical_sha256(document):
        _fail("PROGRAM_CAMPAIGN_LINEAGE_INVALID", f"{field} content_hash is invalid")
    return dict(value)


def _matches_persisted_campaign_statistics(
    *,
    campaign: AutopilotCampaign,
    program: GrowthProgram,
    expected_base: Mapping[str, Any],
) -> bool:
    """Verify immutable admission facts plus the one allowed settlement receipt.

    Program Campaign evaluation appends ``completion_evaluation`` after the
    creation operation has committed.  That append is a versioned settlement
    receipt, not a change to the operation inputs.  All creation-time fields
    remain byte-for-byte equivalent and no other post-admission key is allowed.
    """

    persisted = campaign.statistics
    if not isinstance(persisted, dict) or any(
        persisted.get(key) != value for key, value in expected_base.items()
    ):
        return False

    extra_keys = set(persisted) - set(expected_base)
    if not extra_keys:
        return campaign.status != AutopilotCampaignStatus.COMPLETED
    if extra_keys != {"completion_evaluation"}:
        return False
    if campaign.status != AutopilotCampaignStatus.COMPLETED or campaign.completed_at is None:
        return False

    receipt = persisted.get("completion_evaluation")
    if not isinstance(receipt, dict) or set(receipt) != PROGRAM_CAMPAIGN_EVALUATION_FIELDS:
        return False
    unsigned = dict(receipt)
    declared_hash = unsigned.pop("content_hash", None)
    if not isinstance(declared_hash, str) or declared_hash != canonical_sha256(unsigned):
        return False
    try:
        completed_at = datetime.fromisoformat(
            str(receipt.get("completed_at")).replace("Z", "+00:00")
        )
        team_run_id = UUID(str(receipt.get("team_run_ref")).removeprefix("team-run:"))
    except (TypeError, ValueError):
        return False

    return (
        receipt.get("schema_version") == PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION
        and receipt.get("organization_id") == str(campaign.organization_id)
        and receipt.get("execution_mode") == campaign.execution_mode
        and receipt.get("simulation") is campaign.simulation
        and receipt.get("scenario_id") == str(campaign.scenario_id)
        and receipt.get("correlation_id") == str(campaign.correlation_id)
        and receipt.get("growth_program_ref") == f"growth-program:{program.id}:v{program.version}"
        and receipt.get("campaign_ref") == f"autopilot-campaign:{campaign.id}:v{campaign.version}"
        and receipt.get("team_run_ref") == f"team-run:{team_run_id}"
        and receipt.get("parent_fingerprint") == expected_base["parent_fingerprint"]
        and receipt.get("campaign_fingerprint") == campaign.request_fingerprint
        and receipt.get("external_side_effect_count") == 0
        and completed_at == campaign.completed_at
    )


def _decision_ref_id(value: Any) -> UUID:
    prefix = "graduation-decision:"
    if not isinstance(value, str) or not value.startswith(prefix):
        _fail(
            "PROGRAM_CAMPAIGN_LINEAGE_INVALID",
            "validated playbook has no canonical GraduationDecision reference",
        )
    try:
        return UUID(value.removeprefix(prefix))
    except ValueError:
        _fail(
            "PROGRAM_CAMPAIGN_LINEAGE_INVALID",
            "validated playbook GraduationDecision reference is malformed",
        )


def _lock_scope(
    *,
    organization_id: UUID,
    team_id: UUID,
    runtime_binding_id: UUID,
    growth_program_id: UUID,
) -> _LockedProgramScope:
    # This order is shared with delivery linearization: binding first, parent second.
    try:
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=runtime_binding_id,
            organization_id=organization_id,
            team_id=team_id,
        )
    except TeamRuntimeBinding.DoesNotExist:
        _fail("PROGRAM_CAMPAIGN_SCOPE_NOT_FOUND", "runtime binding was not found")
    try:
        program = (
            GrowthProgram.objects.select_for_update(of=("self",))
            .select_related(
                "team",
                "scenario",
                "source_experiment",
                "hypothesis",
                "product_snapshot",
            )
            .get(
                id=growth_program_id,
                organization_id=organization_id,
                team_id=team_id,
                runtime_binding_id=binding.id,
            )
        )
    except GrowthProgram.DoesNotExist:
        _fail("PROGRAM_CAMPAIGN_SCOPE_NOT_FOUND", "GrowthProgram was not found")
    try:
        # Binding is already held as the pause/stop/program linearization
        # fence.  Active Mandates are control-plane rows and remain read-only
        # to the mode Worker role.
        mandate = GrowthMandate.objects.get(
            id=program.mandate_id,
            organization_id=organization_id,
            company_growth_team_id=team_id,
        )
    except GrowthMandate.DoesNotExist:
        _fail("PROGRAM_CAMPAIGN_SCOPE_NOT_FOUND", "GrowthMandate was not found")
    decision_id = _decision_ref_id(program.validated_playbook.get("graduation_decision_ref"))
    try:
        decision = GraduationDecision.objects.get(
            id=decision_id,
            organization_id=organization_id,
            experiment_id=program.source_experiment_id,
        )
    except GraduationDecision.DoesNotExist:
        _fail("PROGRAM_CAMPAIGN_LINEAGE_INVALID", "PROMOTE decision was not found")
    return _LockedProgramScope(
        binding=binding,
        program=program,
        mandate=mandate,
        decision=decision,
    )


def _assert_immutable_lineage(scope: _LockedProgramScope) -> tuple[dict[str, Any], dict[str, Any]]:
    binding = scope.binding
    program = scope.program
    mandate = scope.mandate
    decision = scope.decision
    source = program.source_experiment
    hypothesis = program.hypothesis
    scenario = program.scenario
    playbook = _verified_hash_document(program.validated_playbook, field="validated_playbook")
    rules = _verified_hash_document(program.revalidation_rules, field="revalidation_rules")

    if (
        program.execution_mode != ExecutionMode.DRY_RUN
        or not program.simulation
        or program.scenario_id is None
        or scenario is None
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
        or binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
    ):
        _fail("PROGRAM_CAMPAIGN_CONTEXT_MISMATCH", "Program is outside frozen OFFLINE_REPLAY")
    if (
        program.correlation_id != binding.correlation_id
        or program.organization_id != binding.organization_id
        or program.team_id != binding.team_id
        or program.runtime_binding_id != binding.id
        or program.activation_epoch != binding.activation_epoch
        or program.binding_generation != binding.generation
    ):
        _fail("PROGRAM_CAMPAIGN_RUNTIME_FENCE_MISMATCH", "Program runtime lineage drifted")
    if (
        mandate.id != program.mandate_id
        or mandate.version != program.mandate_version
        or mandate.execution_mode != program.execution_mode
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
    ):
        _fail("PROGRAM_CAMPAIGN_MANDATE_FENCE_MISMATCH", "Mandate lineage drifted")
    if (
        source.organization_id != program.organization_id
        or source.execution_mode != program.execution_mode
        or source.simulation != program.simulation
        or source.scenario_id != program.scenario_id
        or source.correlation_id != program.correlation_id
        or source.team_id != program.team_id
        or source.mandate_id != program.mandate_id
        or source.mandate_version != program.mandate_version
        or source.hypothesis_id != program.hypothesis_id
        or source.product_snapshot_id != program.product_snapshot_id
        or source.runtime_binding_id != program.runtime_binding_id
        or source.activation_epoch != program.activation_epoch
        or source.binding_generation != program.binding_generation
    ):
        _fail("PROGRAM_CAMPAIGN_SOURCE_INVALID", "source Experiment is not the promoted lineage")
    if (
        decision.decision != GraduationDecisionType.PROMOTE
        or decision.experiment_id != source.id
        or decision.mandate_id != mandate.id
        or decision.mandate_version != mandate.version
        or decision.hypothesis_id != hypothesis.id
        or decision.organization_id != program.organization_id
        or decision.execution_mode != program.execution_mode
        or decision.simulation != program.simulation
        or decision.scenario_id != program.scenario_id
        or decision.correlation_id != program.correlation_id
    ):
        _fail("PROGRAM_CAMPAIGN_DECISION_INVALID", "source decision is not PROMOTE")
    if (
        hypothesis.organization_id != program.organization_id
        or hypothesis.execution_mode != program.execution_mode
        or hypothesis.simulation != program.simulation
        or hypothesis.scenario_id != program.scenario_id
        or hypothesis.correlation_id != program.correlation_id
        or hypothesis.team_id != program.team_id
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate.version
        or hypothesis.product_snapshot_id != program.product_snapshot_id
    ):
        _fail("PROGRAM_CAMPAIGN_HYPOTHESIS_INVALID", "hypothesis is not VALIDATED lineage")

    expected_playbook_values = {
        "graduation_decision_ref": f"graduation-decision:{decision.id}",
        "graduation_decision_version": decision.decision_version,
        "graduation_policy_input_hash": decision.policy_input_hash,
        "graduation_policy_output_hash": decision.policy_output_hash,
        "mandate_ref": f"growth-mandate:{mandate.id}:v{mandate.version}",
        "product_snapshot_ref": f"product-snapshot:{program.product_snapshot_id}",
        "product_snapshot_content_hash": program.product_snapshot.content_hash,
        "hypothesis_ref": f"product-market-hypothesis:{hypothesis.id}:v{hypothesis.version}",
        "application_scenario": hypothesis.application_scenario,
        "downstream_industry": hypothesis.downstream_industry,
        "target_account_type": hypothesis.target_account_type,
        "geographic_region": hypothesis.geographic_region,
        "preferred_channel": hypothesis.preferred_channel,
        "value_proposition": hypothesis.value_proposition,
        "conversion_action": hypothesis.conversion_action,
    }
    clock_fields = (
        "logical_clock_timeline_ref",
        "logical_clock_timeline_hash",
        "logical_clock_checkpoint_refs",
        "logical_clock_checkpoint_hashes",
    )
    if any(decision.input_versions.get(field) != playbook.get(field) for field in clock_fields):
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_LINEAGE_DRIFT",
            "playbook clock lineage does not match the immutable GraduationDecision",
        )
    timeline_ref = decision.input_versions.get("logical_clock_timeline_ref")
    timeline_hash = decision.input_versions.get("logical_clock_timeline_hash")
    checkpoint_refs = decision.input_versions.get("logical_clock_checkpoint_refs")
    checkpoint_hashes = decision.input_versions.get("logical_clock_checkpoint_hashes")
    if (
        not isinstance(timeline_ref, str)
        or not timeline_ref
        or not isinstance(timeline_hash, str)
        or not timeline_hash.startswith("sha256:")
        or not isinstance(checkpoint_refs, list)
        or not checkpoint_refs
        or not isinstance(checkpoint_hashes, list)
        or not checkpoint_hashes
        or len(checkpoint_refs) != len(set(checkpoint_refs))
        or len(checkpoint_hashes) != len(set(checkpoint_hashes))
    ):
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_LINEAGE_INVALID",
            "GraduationDecision clock references are incomplete or ambiguous",
        )
    checkpoint_prefix = "simulation-clock-checkpoint:"
    try:
        checkpoint_ids = [
            UUID(value.removeprefix(checkpoint_prefix))
            for value in checkpoint_refs
            if isinstance(value, str) and value.startswith(checkpoint_prefix)
        ]
    except ValueError:
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_LINEAGE_INVALID",
            "GraduationDecision contains a malformed clock checkpoint reference",
        )
    if len(checkpoint_ids) != len(checkpoint_refs):
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_LINEAGE_INVALID",
            "GraduationDecision contains a non-canonical clock checkpoint reference",
        )
    # Checkpoints are immutable graduation receipts.  Binding, Program and
    # source Experiment are already locked as the campaign creation fence.
    checkpoints = tuple(
        SimulationClockCheckpoint.objects.filter(experiment=source, id__in=checkpoint_ids).order_by(
            "checkpoint_at", "source_ref", "id"
        )
    )
    if (
        len(checkpoints) != len(checkpoint_refs)
        or {f"{checkpoint_prefix}{checkpoint.id}" for checkpoint in checkpoints}
        != set(checkpoint_refs)
        or {checkpoint.content_hash for checkpoint in checkpoints} != set(checkpoint_hashes)
        or any(
            checkpoint.content_hash != canonical_sha256(checkpoint.canonical_document())
            or checkpoint.timeline_ref != timeline_ref
            or checkpoint.timeline_content_hash != timeline_hash
            or checkpoint.scenario_version != scenario.version
            or checkpoint.scenario_content_hash != scenario.content_hash
            for checkpoint in checkpoints
        )
        or max(checkpoint.checkpoint_at for checkpoint in checkpoints) != decision.decision_at
        or decision.decision_at != program.started_at
    ):
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_RECEIPT_INVALID",
            "clock receipts do not prove the frozen graduation instant",
        )
    if any(playbook.get(key) != value for key, value in expected_playbook_values.items()):
        _fail("PROGRAM_CAMPAIGN_PLAYBOOK_DRIFT", "validated playbook lineage drifted")
    if (
        rules.get("runtime_binding_ref") != f"team-runtime-binding:{binding.id}"
        or rules.get("activation_epoch") != binding.activation_epoch
        or rules.get("binding_generation") != binding.generation
    ):
        _fail("PROGRAM_CAMPAIGN_REVALIDATION_DRIFT", "revalidation runtime fence drifted")
    return playbook, rules


def _assert_dynamic_admission(
    scope: _LockedProgramScope,
    *,
    decision_at: datetime,
    target_count: int,
    campaign_budget_cap: Decimal,
    execution_plan: Mapping[str, str],
) -> None:
    binding = scope.binding
    program = scope.program
    mandate = scope.mandate
    team = program.team
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("PROGRAM_CAMPAIGN_TEAM_INACTIVE", "team does not own the active binding")
    if (
        binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
    ):
        _fail("PROGRAM_CAMPAIGN_RUNTIME_NOT_RUNNING", "runtime binding is not RUNNING")
    if program.status not in PROGRAM_CAMPAIGN_ALLOWED_PROGRAM_STATUSES:
        _fail("PROGRAM_CAMPAIGN_PROGRAM_NOT_RUNNABLE", "Program is not accepting a Campaign")
    if (
        program.scenario is None
        or program.scenario.status != SimulationScenarioStatus.ACTIVE
        or program.source_experiment.status != MarketExperimentStatus.PROMOTED
        or program.hypothesis.status != ProductMarketHypothesisStatus.VALIDATED
    ):
        _fail(
            "PROGRAM_CAMPAIGN_PARENT_NOT_VALIDATED",
            "Scenario, source Experiment, or hypothesis is no longer admissible",
        )
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > decision_at
        or (mandate.expires_at is not None and mandate.expires_at <= decision_at)
    ):
        _fail("PROGRAM_CAMPAIGN_MANDATE_INACTIVE", "Mandate is not effective and ACTIVE")
    if execution_plan["channel"] not in set(
        mandate.allowed_channels
    ) or program.hypothesis.geographic_region not in set(mandate.allowed_regions):
        _fail(
            "PROGRAM_CAMPAIGN_PLAN_OUTSIDE_MANDATE",
            "validated channel or region is no longer inside the current Mandate",
        )
    if program.daily_delivery_limit > DEMO_MAX_DAILY_DELIVERY_LIMIT:
        _fail("PROGRAM_CAMPAIGN_DAILY_LIMIT_EXCEEDED", "Program daily limit exceeds Demo cap")
    if (
        program.daily_delivery_limit > mandate.daily_delivery_limit
        or target_count > DEMO_MAX_TARGET_COUNT
    ):
        _fail("PROGRAM_CAMPAIGN_LIMIT_EXCEEDED", "daily or target count exceeds allowed limits")
    active_campaign_count = AutopilotCampaign.objects.filter(
        growth_program=program,
        status__in=PROGRAM_CAMPAIGN_OPEN_STATUSES,
    ).count()
    if active_campaign_count >= program.max_active_campaigns:
        _fail("PROGRAM_CAMPAIGN_CAPACITY_EXHAUSTED", "max_active_campaigns is exhausted")

    mandate_spend = BudgetReservation.objects.filter(
        mandate=mandate,
        execution_mode=program.execution_mode,
        scenario_id=program.scenario_id,
        status__in=ACTIVE_RESERVATION_STATUSES,
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    program_spend = BudgetReservation.objects.filter(
        campaign__growth_program=program,
        status__in=ACTIVE_RESERVATION_STATUSES,
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    if program_spend + campaign_budget_cap > program.program_budget_cap:
        _fail("PROGRAM_CAMPAIGN_PROGRAM_BUDGET_EXCEEDED", "Program budget is insufficient")
    if mandate_spend + campaign_budget_cap > mandate.total_budget:
        _fail("PROGRAM_CAMPAIGN_MANDATE_BUDGET_EXCEEDED", "Mandate budget is insufficient")


def _parent_fingerprint(
    scope: _LockedProgramScope,
    *,
    playbook: Mapping[str, Any],
    rules: Mapping[str, Any],
) -> str:
    program = scope.program
    source = program.source_experiment
    hypothesis = program.hypothesis
    scenario = program.scenario
    assert scenario is not None
    return GrowthProgramParentFingerprintInput(
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        execution_mode=program.execution_mode,
        simulation=program.simulation,
        scenario_id=str(program.scenario_id),
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        correlation_id=str(program.correlation_id),
        growth_program_id=str(program.id),
        growth_program_version=program.version,
        mandate_id=str(program.mandate_id),
        mandate_version=program.mandate_version,
        source_experiment_id=str(source.id),
        source_experiment_version=source.version,
        source_experiment_request_fingerprint=source.request_fingerprint,
        graduation_decision_id=str(scope.decision.id),
        graduation_decision_version=scope.decision.decision_version,
        graduation_policy_input_hash=scope.decision.policy_input_hash,
        graduation_policy_output_hash=scope.decision.policy_output_hash,
        hypothesis_id=str(hypothesis.id),
        hypothesis_version=hypothesis.version,
        hypothesis_content_hash=hypothesis.content_hash,
        product_snapshot_id=str(program.product_snapshot_id),
        product_snapshot_content_hash=program.product_snapshot.content_hash,
        runtime_binding_id=str(program.runtime_binding_id),
        activation_epoch=program.activation_epoch,
        binding_generation=program.binding_generation,
        validated_playbook_content_hash=str(playbook["content_hash"]),
        revalidation_rules_content_hash=str(rules["content_hash"]),
        program_budget_cap=program.program_budget_cap,
        daily_delivery_limit=program.daily_delivery_limit,
        max_active_campaigns=program.max_active_campaigns,
        started_at=program.started_at,
    ).fingerprint()


def _request_fingerprint(
    scope: _LockedProgramScope,
    *,
    parent_fingerprint: str,
    operation_key: str,
    campaign_version: int,
    batch_ordinal: int,
    execution_plan: Mapping[str, Any],
    target_count: int,
    campaign_budget_cap: Decimal,
    decision_at: datetime,
    program_memory: ProgramMemoryProjection,
) -> str:
    program = scope.program
    scenario = program.scenario
    assert scenario is not None
    return ProgramCampaignRequestFingerprintInput(
        parent_fingerprint=parent_fingerprint,
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        runtime_binding_id=str(program.runtime_binding_id),
        activation_epoch=program.activation_epoch,
        binding_generation=program.binding_generation,
        scenario_id=str(program.scenario_id),
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        mandate_id=str(program.mandate_id),
        mandate_version=program.mandate_version,
        growth_program_id=str(program.id),
        hypothesis_id=str(program.hypothesis_id),
        product_snapshot_id=str(program.product_snapshot_id),
        program_memory_ref=program_memory.memory_ref,
        program_memory_content_hash=program_memory.content_hash,
        program_memory_version=program_memory.version,
        program_memory_expires_at=program_memory.expires_at,
        provider_scenario_ref=PROGRAM_PROVIDER_SCENARIO_REF_V1,
        account_batch_ref=PROGRAM_ACCOUNT_BATCH_REF_V1,
        account_batch_hash=PROGRAM_ACCOUNT_BATCH_HASH_V1,
        operation_key=operation_key,
        campaign_version=campaign_version,
        batch_ordinal=batch_ordinal,
        execution_plan=execution_plan,
        target_count=target_count,
        campaign_budget_cap=campaign_budget_cap,
        decision_at=decision_at,
    ).fingerprint()


@transaction.atomic
def create_dry_run_growth_program_campaign(
    *,
    organization_id: UUID,
    team_id: UUID,
    runtime_binding_id: UUID,
    growth_program_id: UUID,
    operation_key: str,
    execution_plan: Mapping[str, Any],
    target_count: int,
    campaign_budget_cap: Decimal,
    decision_at: datetime,
    campaign_version: int = 1,
) -> ProgramCampaignCreationResult:
    """Create the first finite DRY_RUN Campaign of a promoted GrowthProgram.

    This command creates no Journey or Provider side effect.  Later batches need a
    persisted Timer receipt; this Slice 4 unit therefore owns only batch ordinal 1.
    """

    if (
        not isinstance(operation_key, str)
        or not operation_key
        or operation_key != operation_key.strip()
        or len(operation_key) > 128
    ):
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", "operation_key must be canonical text")
    if not isinstance(target_count, int) or isinstance(target_count, bool) or target_count < 1:
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", "target_count must be a positive integer")
    if (
        not isinstance(campaign_version, int)
        or isinstance(campaign_version, bool)
        or campaign_version < 1
    ):
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", "campaign_version must be positive")
    if not isinstance(decision_at, datetime) or timezone.is_naive(decision_at):
        _fail("PROGRAM_CAMPAIGN_CLOCK_INVALID", "decision_at must be timezone-aware")
    normalized_budget = _decimal(campaign_budget_cap, field="campaign_budget_cap")
    if normalized_budget <= 0:
        _fail("PROGRAM_CAMPAIGN_INPUT_INVALID", "campaign_budget_cap must be positive")
    normalized_plan = _strict_strategy_plan(execution_plan)
    try:
        assert_program_account_batch_frozen()
    except RuntimeError as exc:
        _fail("PROGRAM_CAMPAIGN_PROVIDER_FIXTURE_DRIFT", str(exc))

    scope = _lock_scope(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=runtime_binding_id,
        growth_program_id=growth_program_id,
    )
    program = scope.program
    if decision_at != program.started_at:
        _fail(
            "PROGRAM_CAMPAIGN_CLOCK_MISMATCH",
            "first Program Campaign must reuse the graduation logical checkpoint",
        )
    playbook, rules = _assert_immutable_lineage(scope)
    approved_plans = playbook.get("campaign_strategy_plans")
    if (
        not isinstance(approved_plans, list)
        or normalized_plan not in approved_plans
        or normalized_plan["provider_profile"] != ExecutionProfile.OFFLINE_REPLAY
        or normalized_plan["channel"] != program.hypothesis.preferred_channel
    ):
        _fail(
            "PROGRAM_CAMPAIGN_PLAN_OUTSIDE_PLAYBOOK",
            "execution plan expands the validated region, channel, or Provider profile",
        )

    batch_ordinal = 1
    existing_operation = AutopilotCampaign.objects.filter(
        team_id=team_id,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=program.scenario_id,
        operation_key=operation_key,
    ).first()
    if existing_operation is not None and (
        existing_operation.growth_program_id != program.id
        or existing_operation.experiment_id is not None
        or existing_operation.batch_ordinal != batch_ordinal
    ):
        _fail(
            "PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
            "operation key was committed for a different Program lineage",
        )

    if existing_operation is None:
        _assert_dynamic_admission(
            scope,
            decision_at=decision_at,
            target_count=target_count,
            campaign_budget_cap=normalized_budget,
            execution_plan=normalized_plan,
        )
        if AutopilotCampaign.objects.filter(growth_program=program).exists():
            _fail(
                "PROGRAM_INITIAL_CAMPAIGN_ALREADY_EXISTS",
                "later batches require a persisted Timer receipt",
            )
        try:
            seeded_memory = ensure_graduated_program_memory(
                organization_id=organization_id,
                growth_program_id=program.id,
                request_id=operation_key,
            )
            program_memory = resolve_active_program_memory(
                organization_id=organization_id,
                growth_program_id=program.id,
                as_of=decision_at,
            )
        except ProgramMemoryError as exc:
            _fail("PROGRAM_CAMPAIGN_MEMORY_INVALID", str(exc))
        if (
            seeded_memory.memory_ref != program_memory.memory_ref
            or seeded_memory.content_hash != program_memory.content_hash
            or seeded_memory.version != program_memory.version
            or seeded_memory.expires_at != program_memory.expires_at
        ):
            _fail(
                "PROGRAM_CAMPAIGN_MEMORY_INVALID",
                "seeded and active Program memory projections differ",
            )
    else:
        try:
            program_memory = resolve_active_program_memory(
                organization_id=organization_id,
                growth_program_id=program.id,
                as_of=decision_at,
            )
        except ProgramMemoryError as exc:
            _fail("PROGRAM_CAMPAIGN_MEMORY_INVALID", str(exc))

    parent_fingerprint = _parent_fingerprint(scope, playbook=playbook, rules=rules)
    request_fingerprint = _request_fingerprint(
        scope,
        parent_fingerprint=parent_fingerprint,
        operation_key=operation_key,
        campaign_version=campaign_version,
        batch_ordinal=batch_ordinal,
        execution_plan=normalized_plan,
        target_count=target_count,
        campaign_budget_cap=normalized_budget,
        decision_at=decision_at,
        program_memory=program_memory,
    )
    campaign_statistics = {
        "schema_version": "growth-program-campaign-statistics.v1",
        "parent_ref": f"growth-program:{program.id}:v{program.version}",
        "parent_fingerprint": parent_fingerprint,
        "program_memory_ref": program_memory.memory_ref,
        "program_memory_content_hash": program_memory.content_hash,
        "program_memory_version": program_memory.version,
        "program_memory_expires_at": program_memory.expires_at.isoformat(),
        "program_memory_authority": "CONTEXT_ONLY",
        "provider_scenario_ref": PROGRAM_PROVIDER_SCENARIO_REF_V1,
        "account_batch_ref": PROGRAM_ACCOUNT_BATCH_REF_V1,
        "account_batch_hash": PROGRAM_ACCOUNT_BATCH_HASH_V1,
    }
    if existing_operation is not None:
        if (
            existing_operation.organization_id != program.organization_id
            or existing_operation.execution_mode != program.execution_mode
            or existing_operation.correlation_id != program.correlation_id
            or existing_operation.simulation is not program.simulation
            or existing_operation.scenario_id != program.scenario_id
            or existing_operation.team_id != program.team_id
            or existing_operation.mandate_id != program.mandate_id
            or existing_operation.mandate_version != program.mandate_version
            or existing_operation.hypothesis_id != program.hypothesis_id
            or existing_operation.product_snapshot_id != program.product_snapshot_id
            or existing_operation.runtime_binding_id != program.runtime_binding_id
            or existing_operation.activation_epoch != program.activation_epoch
            or existing_operation.binding_generation != program.binding_generation
            or existing_operation.growth_program_id != program.id
            or existing_operation.experiment_id is not None
            or existing_operation.batch_ordinal != batch_ordinal
            or existing_operation.request_fingerprint != request_fingerprint
            or existing_operation.version != campaign_version
            or existing_operation.execution_plan != normalized_plan
            or existing_operation.target_count != target_count
            or existing_operation.budget_cap != normalized_budget
            or existing_operation.started_at != decision_at
            or not _matches_persisted_campaign_statistics(
                campaign=existing_operation,
                program=program,
                expected_base=campaign_statistics,
            )
        ):
            _fail(
                "PROGRAM_CAMPAIGN_OPERATION_KEY_REUSED",
                "operation key was committed with different inputs or incomplete lineage",
            )
        return ProgramCampaignCreationResult(
            growth_program_id=program.id,
            campaign_id=existing_operation.id,
            operation_key=operation_key,
            batch_ordinal=batch_ordinal,
            parent_fingerprint=parent_fingerprint,
            request_fingerprint=request_fingerprint,
            created=False,
        )

    campaign = AutopilotCampaign.objects.create(
        organization_id=program.organization_id,
        execution_mode=program.execution_mode,
        correlation_id=program.correlation_id,
        simulation=program.simulation,
        scenario_id=program.scenario_id,
        team_id=program.team_id,
        mandate_id=program.mandate_id,
        mandate_version=program.mandate_version,
        hypothesis_id=program.hypothesis_id,
        experiment=None,
        growth_program=program,
        product_snapshot_id=program.product_snapshot_id,
        runtime_binding_id=program.runtime_binding_id,
        activation_epoch=program.activation_epoch,
        binding_generation=program.binding_generation,
        operation_key=operation_key,
        request_fingerprint=request_fingerprint,
        version=campaign_version,
        batch_ordinal=batch_ordinal,
        execution_plan=normalized_plan,
        target_count=target_count,
        budget_cap=normalized_budget,
        status=AutopilotCampaignStatus.RUNNING,
        started_at=decision_at,
        statistics=campaign_statistics,
    )
    return ProgramCampaignCreationResult(
        growth_program_id=program.id,
        campaign_id=campaign.id,
        operation_key=operation_key,
        batch_ordinal=batch_ordinal,
        parent_fingerprint=parent_fingerprint,
        request_fingerprint=request_fingerprint,
        created=True,
    )
