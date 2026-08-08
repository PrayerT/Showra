"""Authoritative PostgreSQL assertions for the Slice 4 DRY_RUN ledger."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID

from experiments.graduation_policy import (
    GraduationDecisionKind,
    GraduationPolicyInputV1,
    QualifiedOutcomeV1,
    ValidationState,
    evaluate_graduation_policy,
)
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from experiments.program_activation_policy import ProgramActivationDecision
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from team_runtime.models import (
    MemoryRecord,
    MemoryRecordStatus,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
)
from team_runtime.program_memory_services import (
    PROGRAM_MEMORY_SCOPE_TYPE,
    PROGRAM_PLAYBOOK_MEMORY_TYPE,
    verified_program_memory_hash,
)
from teams.models import ExecutionMode


class Slice4AcceptanceAssertionError(AssertionError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class GraduationBranchEvidence:
    decision: str
    reason_codes: tuple[str, ...]
    input_hash: str


@dataclass(frozen=True, slots=True)
class Slice4LedgerEvidence:
    organization_id: UUID
    growth_program_id: UUID
    source_experiment_id: UUID
    source_campaign_id: UUID
    program_campaign_id: UUID
    team_run_id: UUID
    program_status: str
    activation_decision: str
    program_campaign_count: int
    source_account_count: int
    program_account_count: int
    distinct_account_count: int
    initial_delivery_count: int
    followup_delivery_count: int
    provider_receipt_count: int
    program_memory_version: int
    program_memory_ref: str
    program_memory_content_hash: str
    external_side_effect_count: int

    def as_dict(self) -> dict[str, object]:
        result = asdict(self)
        for key in (
            "organization_id",
            "growth_program_id",
            "source_experiment_id",
            "source_campaign_id",
            "program_campaign_id",
            "team_run_id",
        ):
            result[key] = str(result[key])
        return result


def _require(condition: bool, reason_code: str, message: str) -> None:
    if not condition:
        raise Slice4AcceptanceAssertionError(reason_code, message)


def _branch_input(**overrides: object) -> GraduationPolicyInputV1:
    values: dict[str, object] = {
        "schema_version": "1.0",
        "execution_mode": ExecutionMode.DRY_RUN,
        "simulation": True,
        "evaluation_window_closed": True,
        "followup_window_closed": True,
        "distinct_delivered_account_keys": tuple(
            f"fixed-branch-account-{index}" for index in range(1, 6)
        ),
        "qualified_business_outcomes": (
            QualifiedOutcomeV1(
                outcome_ref="fixed-branch-event:inquiry-1",
                account_key="fixed-branch-account-1",
                outcome_type="INQUIRY_SUBMITTED",
                simulation=True,
            ),
        ),
        "deep_engagement_account_keys": (),
        "product_market_validity": ValidationState.PASS,
        "technical_gate_validity": ValidationState.PASS,
        "capacity_validity": ValidationState.PASS,
        "moq_validity": ValidationState.PASS,
        "certification_validity": ValidationState.PASS,
        "region_validity": ValidationState.PASS,
        "channel_validity": ValidationState.PASS,
        "provider_policy_versions_valid": ValidationState.PASS,
        "unit_economics_valid": ValidationState.PASS,
        "cumulative_spend_within_mandate": True,
        "program_capacity_available": True,
        "iteration_budget_available": True,
        "allow_auto_promote": True,
        "input_refs": (
            "fixed-fixture:graduation-branch-matrix-v1",
            "policy:graduation-policy-v1",
        ),
    }
    values.update(overrides)
    return GraduationPolicyInputV1.model_validate(values)


def assert_graduation_branch_matrix() -> tuple[GraduationBranchEvidence, ...]:
    """Execute the five frozen policy branches without inventing DB outcomes."""

    cases = (
        (GraduationDecisionKind.PROMOTE, _branch_input()),
        (
            GraduationDecisionKind.ITERATE,
            _branch_input(
                qualified_business_outcomes=(),
                deep_engagement_account_keys=(
                    "fixed-branch-account-1",
                    "fixed-branch-account-2",
                ),
            ),
        ),
        (GraduationDecisionKind.STOP, _branch_input(complaint_count=1)),
        (
            GraduationDecisionKind.INCONCLUSIVE,
            _branch_input(
                distinct_delivered_account_keys=("fixed-branch-account-1",),
                qualified_business_outcomes=(),
            ),
        ),
        (
            GraduationDecisionKind.REVIEW,
            _branch_input(certification_validity=ValidationState.UNKNOWN),
        ),
    )
    evidence: list[GraduationBranchEvidence] = []
    for expected, inputs in cases:
        result = evaluate_graduation_policy(inputs)
        _require(
            result.decision is expected,
            "SLICE4_GRADUATION_BRANCH_MISMATCH",
            f"fixed {expected.value} input returned {result.decision.value}",
        )
        replay = evaluate_graduation_policy(inputs)
        _require(
            replay == result,
            "SLICE4_GRADUATION_BRANCH_NONDETERMINISTIC",
            f"fixed {expected.value} result changed on replay",
        )
        evidence.append(
            GraduationBranchEvidence(
                decision=result.decision.value,
                reason_codes=tuple(result.reason_codes),
                input_hash=result.input_hash,
            )
        )
    _require(
        {item.decision for item in evidence} == {item.value for item in GraduationDecisionKind},
        "SLICE4_GRADUATION_BRANCH_SET_INCOMPLETE",
        "the fixed policy matrix did not cover all five decisions",
    )
    return tuple(evidence)


def assert_slice4_program_ledger(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    campaign_id: UUID,
    team_run_id: UUID,
    command_summary: dict[str, object],
) -> Slice4LedgerEvidence:
    """Verify the second Campaign, evaluation, memory, and zero-side-effect chain."""

    try:
        program = GrowthProgram.objects.select_related(
            "source_experiment",
        ).get(id=growth_program_id, organization_id=organization_id)
        campaign = AutopilotCampaign.objects.get(
            id=campaign_id,
            organization_id=organization_id,
            growth_program=program,
        )
        team_run = TeamRun.objects.get(
            id=team_run_id,
            organization_id=organization_id,
            team_id=program.team_id,
        )
        source_campaign = AutopilotCampaign.objects.get(
            experiment=program.source_experiment,
            organization_id=organization_id,
        )
        GraduationDecision.objects.get(
            experiment=program.source_experiment,
            organization_id=organization_id,
            decision=GraduationDecisionKind.PROMOTE,
        )
    except (
        GrowthProgram.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        AutopilotCampaign.MultipleObjectsReturned,
        TeamRun.DoesNotExist,
        GraduationDecision.DoesNotExist,
        GraduationDecision.MultipleObjectsReturned,
    ) as exc:
        raise Slice4AcceptanceAssertionError(
            "SLICE4_PROGRAM_LINEAGE_MISSING",
            "Program, Campaign, TeamRun, or PROMOTE decision is missing",
        ) from exc

    evaluation = campaign.statistics.get("completion_evaluation")
    activation_history = program.statistics.get("activation_history")
    _require(
        program.execution_mode == ExecutionMode.DRY_RUN
        and program.simulation
        and program.status == GrowthProgramStatus.RAMPING,
        "SLICE4_PROGRAM_STATE_INVALID",
        "accepted Program must remain simulated DRY_RUN RAMPING after one batch",
    )
    _require(
        program.source_experiment.status == MarketExperimentStatus.PROMOTED
        and source_campaign.status == AutopilotCampaignStatus.COMPLETED
        and campaign.status == AutopilotCampaignStatus.COMPLETED,
        "SLICE4_CAMPAIGN_TRANSITION_INCOMPLETE",
        "PROMOTE and both Campaign completion transitions are required",
    )
    _require(
        team_run.status == TeamRunStatus.COMPLETED
        and team_run.outcome == TeamRunOutcome.PROGRESSED
        and team_run.usage.get("campaign_id") == str(campaign.id),
        "SLICE4_TEAM_RUN_NOT_COMPLETED",
        "Program TeamRun did not durably complete for this Campaign",
    )
    _require(
        isinstance(evaluation, dict)
        and evaluation.get("external_side_effect_count") == 0
        and evaluation.get("policy_result", {}).get("decision")
        == ProgramActivationDecision.KEEP_RAMPING.value,
        "SLICE4_PROGRAM_EVALUATION_INVALID",
        "Campaign lacks the canonical KEEP_RAMPING zero-side-effect evaluation",
    )
    _require(
        isinstance(activation_history, dict) and len(activation_history.get("entries", [])) == 1,
        "SLICE4_PROGRAM_ACTIVATION_HISTORY_INVALID",
        "one completed Program Campaign must create exactly one history entry",
    )

    program_campaign_count = AutopilotCampaign.objects.filter(growth_program=program).count()
    _require(
        program_campaign_count == 1
        and AutopilotCampaign.objects.filter(team=program.team).count() == 2,
        "SLICE4_SECOND_CAMPAIGN_CARDINALITY_INVALID",
        "the golden path requires one source Campaign and one Program Campaign",
    )
    source_keys = set(
        ProspectJourney.objects.filter(campaign=source_campaign).values_list(
            "normalized_account_key",
            flat=True,
        )
    )
    program_keys = set(
        ProspectJourney.objects.filter(campaign=campaign).values_list(
            "normalized_account_key",
            flat=True,
        )
    )
    _require(
        len(source_keys) == 8 and len(program_keys) == 8 and source_keys.isdisjoint(program_keys),
        "SLICE4_CROSS_BATCH_ACCOUNT_REUSE",
        "both eight-account batches must be complete and disjoint",
    )
    program_attempts = list(
        DeliveryAttempt.objects.filter(journey__campaign=campaign).select_related("message_version")
    )
    initial_delivery_count = sum(
        attempt.message_version.message_type.startswith("INITIAL") for attempt in program_attempts
    )
    followup_delivery_count = sum(
        attempt.message_version.message_type.startswith("FOLLOWUP") for attempt in program_attempts
    )
    _require(
        len(program_attempts) == 7
        and initial_delivery_count == 6
        and followup_delivery_count == 1
        and all(
            attempt.status == DeliveryAttemptStatus.DELIVERED
            and bool(attempt.provider_receipt_ref)
            and bool(attempt.provider_receipt_hash)
            for attempt in program_attempts
        ),
        "SLICE4_PROGRAM_DELIVERY_LEDGER_INVALID",
        "Program Campaign must retain six initial and one follow-up simulated receipts",
    )
    _require(
        not DeliveryAttempt.objects.filter(
            journey__campaign=campaign,
            journey__normalized_account_key__in=source_keys,
        ).exists(),
        "SLICE4_CROSS_BATCH_DUPLICATE_DELIVERY",
        "a source Campaign account was delivered again in the Program Campaign",
    )
    _require(
        SuppressionEntry.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.DRY_RUN,
            status=SuppressionStatus.ACTIVE,
        ).count()
        >= 2,
        "SLICE4_SUPPRESSION_INHERITANCE_MISSING",
        "source and Program suppression facts must remain globally active",
    )

    memories = list(
        MemoryRecord.objects.filter(
            organization_id=organization_id,
            team_id=program.team_id,
            execution_mode=ExecutionMode.DRY_RUN,
            scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
            scope_id=program.id,
            memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        ).order_by("version")
    )
    _require(
        len(memories) == 2
        and memories[0].version == 1
        and memories[0].status == MemoryRecordStatus.SUPERSEDED
        and memories[1].version == 2
        and memories[1].status == MemoryRecordStatus.ACTIVE
        and memories[1].supersedes_id == memories[0].id,
        "SLICE4_PROGRAM_MEMORY_LINEAGE_INVALID",
        "Program memory must advance from superseded v1 to active v2",
    )
    memory = memories[1]
    memory_hash = verified_program_memory_hash(memory)
    cumulative = memory.structured_value.get("cumulative_results", {})
    _require(
        cumulative.get("completed_campaign_count") == 1
        and cumulative.get("processed_account_count") == 8
        and cumulative.get("initial_delivered_count") == 6
        and cumulative.get("followup_delivered_count") == 1
        and cumulative.get("provider_receipt_count") == 7
        and cumulative.get("simulated_high_value_event_count") == 2,
        "SLICE4_PROGRAM_MEMORY_RESULT_INVALID",
        "active Program memory does not match the completed structured ledger",
    )

    summary_external = command_summary.get("external_side_effect_count")
    _require(
        summary_external == 0 and team_run.usage.get("external_side_effect_count") == 0,
        "SLICE4_EXTERNAL_SIDE_EFFECT_DETECTED",
        "DRY_RUN Program reported a customer-side external effect",
    )
    _require(
        str(command_summary.get("growth_program_id")) == str(program.id)
        and str(command_summary.get("campaign_id")) == str(campaign.id)
        and str(command_summary.get("team_run_id")) == str(team_run.id),
        "SLICE4_COMMAND_SUMMARY_SCOPE_MISMATCH",
        "management command summary crossed its persisted lineage",
    )

    return Slice4LedgerEvidence(
        organization_id=organization_id,
        growth_program_id=program.id,
        source_experiment_id=program.source_experiment_id,
        source_campaign_id=source_campaign.id,
        program_campaign_id=campaign.id,
        team_run_id=team_run.id,
        program_status=program.status,
        activation_decision=ProgramActivationDecision.KEEP_RAMPING.value,
        program_campaign_count=program_campaign_count,
        source_account_count=len(source_keys),
        program_account_count=len(program_keys),
        distinct_account_count=len(source_keys | program_keys),
        initial_delivery_count=initial_delivery_count,
        followup_delivery_count=followup_delivery_count,
        provider_receipt_count=len(program_attempts),
        program_memory_version=memory.version,
        program_memory_ref=f"memory-record:{memory.id}:v{memory.version}",
        program_memory_content_hash=memory_hash,
        external_side_effect_count=0,
    )
