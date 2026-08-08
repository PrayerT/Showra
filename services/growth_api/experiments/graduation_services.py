from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from journeys.account_decisions import ACCOUNT_GATE_RULE_VERSION, AccountGateCode
from journeys.models import (
    AutomationStopLatch,
    BudgetReservation,
    ChannelEndpointStatus,
    ContactKind,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EngagementEventType,
    EvidenceObject,
    FollowupSchedule,
    FollowupStatus,
    FrequencyReservation,
    GateResult,
    Handoff,
    HandoffStatus,
    HandoffType,
    PolicyDecision,
    ProspectJourney,
    ReservationStatus,
    StopReason,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from journeys.preparation_services import CLAIM_AUDIT_PASS_REASON_CODES, CLAIM_AUDIT_VERSION
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionGateResult,
    ProductPromotionStatus,
    ScenarioExecutionProfile,
    SimulationScenarioStatus,
)
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
    SIMULATION_SEARCH_PROVIDER_ID,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .clock_services import (
    SimulationClockError,
    project_deadline_checkpoint,
    project_delivery_checkpoint,
    project_event_checkpoint,
    project_followup_checkpoint,
    timeline_contract_for_experiment,
)
from .graduation_policy import (
    GRADUATION_POLICY_VERSION,
    GraduationDecisionKind,
    GraduationPolicyInputV1,
    QualifiedOutcomeV1,
    ValidationState,
    evaluate_graduation_policy,
)
from .models import (
    PROGRAM_TERMINAL_STATUSES,
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionActor,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
    SimulationClockCheckpoint,
)

EVALUATION_SNAPSHOT_SCHEMA_VERSION = "experiment-evaluation.v1"
VALIDATED_PLAYBOOK_SCHEMA_VERSION = "validated-playbook.v1"
REVALIDATION_RULES_SCHEMA_VERSION = "program-revalidation.v1"
GRADUATION_COMMAND_SCHEMA_VERSION = "experiment-graduation-command.v1"

QUALIFIED_OUTCOME_TYPES = {
    EngagementEventType.INQUIRY_SUBMITTED,
    EngagementEventType.SAMPLE_REQUESTED,
}
DEEP_ENGAGEMENT_TYPES = {
    EngagementEventType.SPEC_VIEWED,
    EngagementEventType.EVIDENCE_VIEWED,
    EngagementEventType.CTA_CLICKED,
}
OPEN_FOLLOWUP_STATUSES = {FollowupStatus.SCHEDULED, FollowupStatus.DUE}
REQUIRED_ACCOUNT_GATE_CODES = frozenset(code.value for code in AccountGateCode)
SAFE_CAMPAIGN_STRATEGY_FIELDS = frozenset({"provider_profile", "channel"})


class GraduationServiceError(ValueError):
    """Fail-closed graduation error carrying a stable machine reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ExperimentEvaluationPreparationResult:
    experiment_id: UUID
    campaign_ids: tuple[UUID, ...]
    operation_key: str
    evaluation_at: datetime
    evaluation_snapshot_hash: str
    prepared: bool


@dataclass(frozen=True, slots=True)
class ExperimentGraduationResult:
    experiment_id: UUID
    graduation_decision_id: UUID
    decision: GraduationDecisionKind
    reason_codes: tuple[str, ...]
    growth_program_id: UUID | None
    review_handoff_id: UUID | None
    successor_hypothesis_id: UUID | None
    policy_input_hash: str
    policy_output_hash: str
    operation_key: str
    created: bool


@dataclass(frozen=True, slots=True)
class _LockedGraduationScope:
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    experiment: MarketExperiment
    hypothesis: ProductMarketHypothesis
    campaigns: tuple[AutopilotCampaign, ...]
    attempts: tuple[DeliveryAttempt, ...]
    budget_reservations: tuple[BudgetReservation, ...]
    frequency_reservations: tuple[FrequencyReservation, ...]
    journeys: tuple[ProspectJourney, ...]
    followups: tuple[FollowupSchedule, ...]


@dataclass(frozen=True, slots=True)
class _PolicyProjection:
    inputs: GraduationPolicyInputV1
    evidence_summary: dict[str, Any]
    business_outcomes: list[dict[str, Any]]
    risk_metrics: dict[str, Any]
    unit_economics: dict[str, Any]
    input_versions: dict[str, Any]
    evidence_refs: list[str]


def _fail(reason_code: str, message: str) -> None:
    raise GraduationServiceError(reason_code, message)


def _canonical_operation_key(operation_key: str) -> str:
    if (
        not isinstance(operation_key, str)
        or not operation_key
        or operation_key != operation_key.strip()
        or len(operation_key) > 128
    ):
        _fail("GRADUATION_INPUT_INVALID", "operation_key must be 1-128 canonical characters")
    return operation_key


def _aware_time(value: datetime | None, *, field: str) -> datetime:
    if value is None:
        _fail(
            "GRADUATION_EVALUATION_CLOCK_REQUIRED",
            f"{field} is required for a fresh DRY_RUN evaluation",
        )
    if timezone.is_naive(value):
        _fail("GRADUATION_INPUT_INVALID", f"{field} must be timezone-aware")
    return value


def _canonical_json(value: Any) -> Any:
    """Return a deterministic JSON value and fail before any domain mutation."""

    try:
        return json.loads(
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
    except (TypeError, ValueError) as exc:
        _fail("GRADUATION_LEDGER_INVALID", f"non-canonical persisted JSON: {exc}")


def _state_from_outcomes(
    outcomes: Iterable[str],
    *,
    empty: ValidationState = ValidationState.UNKNOWN,
) -> ValidationState:
    normalized = tuple(outcomes)
    if not normalized:
        return empty
    if any(item == "FAIL" for item in normalized):
        return ValidationState.FAIL
    if any(item not in {"PASS", "FAIL", "UNKNOWN"} for item in normalized):
        return ValidationState.UNKNOWN
    if any(item == "UNKNOWN" for item in normalized):
        return ValidationState.UNKNOWN
    return ValidationState.PASS


def _json_gate_state(value: Any) -> ValidationState:
    if not isinstance(value, list):
        return ValidationState.UNKNOWN
    outcomes: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            return ValidationState.UNKNOWN
        outcome = item.get("outcome")
        if not isinstance(outcome, str):
            return ValidationState.UNKNOWN
        outcomes.append(outcome)
    return _state_from_outcomes(outcomes)


def _minimum_deliveries(experiment: MarketExperiment) -> int:
    value = experiment.success_criteria.get("minimum_deliveries", 5)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _fail(
            "GRADUATION_LEDGER_INVALID",
            "success_criteria.minimum_deliveries must be a positive integer",
        )
    return value


def _lock_scope(
    *,
    organization_id: UUID,
    experiment_id: UUID,
) -> _LockedGraduationScope:
    try:
        identity = MarketExperiment.objects.only(
            "team_id",
            "runtime_binding_id",
            "mandate_id",
        ).get(
            id=experiment_id,
            organization_id=organization_id,
        )
    except MarketExperiment.DoesNotExist:
        _fail("GRADUATION_SCOPE_NOT_FOUND", "experiment was not found in the organization")

    try:
        # Binding is the pause/send/graduation linearization fence.  Do not lock
        # Team or Mandate here: their control services lock in a different order
        # and then wait on this binding.
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=identity.runtime_binding_id,
            organization_id=organization_id,
            team_id=identity.team_id,
        )
        experiment = (
            # PostgreSQL rejects FOR UPDATE on the nullable side of the
            # select_related("scenario") outer join.  The experiment row is
            # the aggregate fence; related immutable snapshots are validated
            # below and do not need to be locked by this query.
            MarketExperiment.objects.select_for_update(of=("self",))
            .select_related("scenario", "product_snapshot", "product_snapshot__portfolio_snapshot")
            .get(
                id=experiment_id,
                organization_id=organization_id,
                team_id=identity.team_id,
                runtime_binding=binding,
            )
        )
        team = CompanyGrowthTeam.objects.get(
            id=identity.team_id,
            organization_id=organization_id,
        )
        mandate = GrowthMandate.objects.get(
            id=experiment.mandate_id,
            organization_id=organization_id,
            company_growth_team=team,
        )
        hypothesis = (
            # Only the mutable Hypothesis aggregate is locked.  Its related
            # assessment and Portfolio snapshot are immutable Worker inputs.
            ProductMarketHypothesis.objects.select_for_update(of=("self",))
            .select_related("product_promotion_assessment", "portfolio_snapshot")
            .get(
                id=experiment.hypothesis_id,
                organization_id=organization_id,
                team=team,
            )
        )
    except (
        CompanyGrowthTeam.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        GrowthMandate.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
    ):
        _fail("GRADUATION_SCOPE_NOT_FOUND", "pinned graduation lineage is incomplete")

    campaigns = tuple(
        AutopilotCampaign.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            experiment=experiment,
            growth_program__isnull=True,
        )
        .order_by("id")
    )
    if not campaigns:
        _fail("GRADUATION_CAMPAIGN_MISSING", "experiment has no campaign ledger")
    attempts = tuple(
        DeliveryAttempt.objects.select_for_update()
        .select_related(
            "journey",
            "channel_endpoint",
            "message_version",
            "message_version__page_version",
            "policy_decision",
        )
        .filter(journey__campaign__in=campaigns)
        .order_by("id")
    )
    budget_reservations = tuple(
        BudgetReservation.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            mandate=mandate,
            execution_mode=experiment.execution_mode,
        )
        .order_by("id")
    )
    frequency_reservations = tuple(
        FrequencyReservation.objects.select_for_update()
        .filter(campaign__in=campaigns)
        .order_by("id")
    )
    journeys = tuple(
        ProspectJourney.objects.select_for_update()
        .filter(campaign__in=campaigns)
        .order_by("campaign_id", "normalized_account_key", "id")
    )
    # prepare_delivery_attempt linearizes on Journey before inserting PREPARED.
    # A preparation that began before this transaction acquired the Journey lock
    # may therefore have committed after the first Attempt scan.  Sweep once more
    # after every Journey is locked; no further insert can now pass until commit.
    known_attempt_ids = {attempt.id for attempt in attempts}
    late_attempts = tuple(
        DeliveryAttempt.objects.select_for_update()
        .select_related(
            "journey",
            "channel_endpoint",
            "message_version",
            "message_version__page_version",
            "policy_decision",
        )
        .filter(journey__in=journeys)
        .exclude(id__in=known_attempt_ids)
        .order_by("id")
    )
    if late_attempts:
        attempts = tuple(sorted((*attempts, *late_attempts), key=lambda item: str(item.id)))
    followups = tuple(
        FollowupSchedule.objects.select_for_update().filter(journey__in=journeys).order_by("id")
    )
    return _LockedGraduationScope(
        team=team,
        binding=binding,
        mandate=mandate,
        experiment=experiment,
        hypothesis=hypothesis,
        campaigns=campaigns,
        attempts=attempts,
        budget_reservations=budget_reservations,
        frequency_reservations=frequency_reservations,
        journeys=journeys,
        followups=followups,
    )


def _assert_scope_fences(scope: _LockedGraduationScope, *, at: datetime) -> None:
    team = scope.team
    binding = scope.binding
    mandate = scope.mandate
    experiment = scope.experiment
    hypothesis = scope.hypothesis
    scenario = experiment.scenario

    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("GRADUATION_TEAM_INACTIVE", "team no longer owns the pinned active binding")
    if (
        binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id is None
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
    ):
        _fail(
            "GRADUATION_RUNTIME_FENCE_MISMATCH",
            "graduation requires the active DRY_RUN OFFLINE_REPLAY binding",
        )
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.execution_mode != ExecutionMode.DRY_RUN
        or mandate.version != experiment.mandate_version
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.effective_from > at
        or (mandate.expires_at is not None and mandate.expires_at <= at)
    ):
        _fail("GRADUATION_MANDATE_FENCE_MISMATCH", "pinned mandate is not effective and ACTIVE")
    if (
        scenario is None
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or experiment.execution_mode != ExecutionMode.DRY_RUN
        or not experiment.simulation
        or experiment.scenario_id != binding.scenario_id
        or experiment.correlation_id != binding.correlation_id
        or experiment.activation_epoch != binding.activation_epoch
        or experiment.binding_generation != binding.generation
    ):
        _fail("GRADUATION_EXPERIMENT_FENCE_MISMATCH", "experiment runtime lineage drifted")
    if (
        hypothesis.execution_mode != experiment.execution_mode
        or hypothesis.simulation != experiment.simulation
        or hypothesis.scenario_id != experiment.scenario_id
        or hypothesis.correlation_id != experiment.correlation_id
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate.version
        or hypothesis.product_snapshot_id != experiment.product_snapshot_id
    ):
        _fail("GRADUATION_HYPOTHESIS_FENCE_MISMATCH", "hypothesis lineage drifted")
    for campaign in scope.campaigns:
        if (
            campaign.execution_mode != experiment.execution_mode
            or campaign.simulation != experiment.simulation
            or campaign.scenario_id != experiment.scenario_id
            or campaign.correlation_id != experiment.correlation_id
            or campaign.team_id != team.id
            or campaign.mandate_id != mandate.id
            or campaign.mandate_version != mandate.version
            or campaign.hypothesis_id != hypothesis.id
            or campaign.product_snapshot_id != experiment.product_snapshot_id
            or campaign.runtime_binding_id != binding.id
            or campaign.activation_epoch != binding.activation_epoch
            or campaign.binding_generation != binding.generation
        ):
            _fail("GRADUATION_CAMPAIGN_FENCE_MISMATCH", "campaign lineage drifted")


def _attempts_for_scope(scope: _LockedGraduationScope) -> tuple[DeliveryAttempt, ...]:
    return scope.attempts


def _events_for_scope(
    scope: _LockedGraduationScope, *, through: datetime
) -> tuple[EngagementEvent, ...]:
    # Journey rows are already held by _lock_scope. EngagementEvent receipts
    # are append-only and must stay readable by the least-privilege Worker.
    return tuple(
        EngagementEvent.objects.select_related("journey")
        .filter(
            journey__in=scope.journeys,
            occurred_at__lte=through,
            received_at__lte=through,
        )
        .order_by("received_at", "id")
    )


def _campaign_statistics(
    campaign: AutopilotCampaign,
    *,
    attempts: tuple[DeliveryAttempt, ...],
    events: tuple[EngagementEvent, ...],
) -> dict[str, Any]:
    campaign_attempts = [item for item in attempts if item.journey.campaign_id == campaign.id]
    campaign_events = [item for item in events if item.journey.campaign_id == campaign.id]
    delivered_accounts = sorted(
        {
            item.journey.normalized_account_key
            for item in campaign_attempts
            if item.status == DeliveryAttemptStatus.DELIVERED
        }
    )
    return {
        "schema_version": "campaign-result.v1",
        "journey_count": sum(item.campaign_id == campaign.id for item in scope_journeys(campaign)),
        "delivered_attempt_count": sum(
            item.status == DeliveryAttemptStatus.DELIVERED for item in campaign_attempts
        ),
        "distinct_delivered_account_count": len(delivered_accounts),
        "qualified_business_outcome_count": sum(
            item.event_type in QUALIFIED_OUTCOME_TYPES for item in campaign_events
        ),
        "engagement_event_count": len(campaign_events),
    }


def scope_journeys(campaign: AutopilotCampaign):
    """Small query helper kept separate so statistics never trust cached counts."""

    return ProspectJourney.objects.filter(campaign=campaign).only("id", "campaign_id")


def _logical_clock_checkpoint(
    *,
    scope: _LockedGraduationScope,
    evaluation_at: datetime,
) -> dict[str, Any]:
    """Resolve evaluation time only from immutable persisted clock receipts."""

    scenario = scope.experiment.scenario
    if scenario is None:
        _fail("GRADUATION_SCENARIO_CLOCK_MISMATCH", "simulation Scenario is missing")
    if (
        scope.binding.scenario_version != scenario.version
        or scope.binding.scenario_content_hash != scenario.content_hash
    ):
        _fail(
            "GRADUATION_SCENARIO_CLOCK_MISMATCH",
            "runtime binding does not pin the current Scenario version and hash",
        )

    delta = evaluation_at - scenario.clock_origin
    if delta.total_seconds() < 0 or delta.microseconds:
        _fail(
            "GRADUATION_EVALUATION_OFFSET_MISMATCH",
            "evaluation time must be a non-negative whole-second Scenario offset",
        )

    all_events = tuple(
        EngagementEvent.objects.select_related("journey")
        .filter(journey__in=scope.journeys)
        .order_by("received_at", "id")
    )
    try:
        timeline = timeline_contract_for_experiment(scope.experiment)
        required_projections = [
            *(
                project_delivery_checkpoint(
                    attempt,
                    expected_provider_scenario_ref=timeline["provider_scenario_ref"],
                )
                for attempt in scope.attempts
                if attempt.status
                in {
                    DeliveryAttemptStatus.SUBMITTED,
                    DeliveryAttemptStatus.UNKNOWN,
                    DeliveryAttemptStatus.SENT,
                    DeliveryAttemptStatus.DELIVERED,
                }
            ),
            *(project_event_checkpoint(event) for event in all_events),
            *(
                project_followup_checkpoint(
                    schedule,
                    expected_provider_scenario_ref=timeline["provider_scenario_ref"],
                )
                for schedule in scope.followups
                if schedule.status == FollowupStatus.EXECUTED
            ),
        ]
        if evaluation_at >= scope.experiment.evaluation_due_at:
            required_projections.append(project_deadline_checkpoint(scope.experiment))
    except SimulationClockError as exc:
        _fail(exc.reason_code, str(exc))

    # Clock checkpoints are immutable receipts.  The locked Experiment and
    # Journey aggregates serialize graduation without requiring UPDATE on the
    # append-only ledger.
    receipts = tuple(
        SimulationClockCheckpoint.objects.filter(experiment=scope.experiment).order_by(
            "checkpoint_at", "source_ref", "checkpoint_version"
        )
    )
    receipts_by_source_hash = {
        (receipt.source_ref, receipt.source_hash): receipt for receipt in receipts
    }
    required_receipts: list[SimulationClockCheckpoint] = []
    for projection in required_projections:
        receipt = receipts_by_source_hash.get((projection.source_ref, projection.source_hash))
        if receipt is None:
            _fail(
                "GRADUATION_CLOCK_RECEIPT_MISSING",
                f"current clock-bearing source has no immutable receipt: {projection.source_ref}",
            )
        if (
            receipt.checkpoint_kind != projection.checkpoint_kind
            or receipt.checkpoint_at != projection.checkpoint_at
            or receipt.source_state != projection.source_state
            or receipt.source_receipt_ref != projection.source_receipt_ref
            or receipt.timeline_ref != timeline["timeline_ref"]
            or receipt.timeline_content_hash != timeline["content_hash"]
            or receipt.scenario_version != scenario.version
            or receipt.scenario_content_hash != scenario.content_hash
            or receipt.provider_fixture_versions != scenario.provider_fixture_versions
            or receipt.content_hash != canonical_sha256(receipt.canonical_document())
        ):
            _fail(
                "GRADUATION_CLOCK_RECEIPT_CORRUPT",
                f"clock receipt drifted from its source/timeline: {projection.source_ref}",
            )
        required_receipts.append(receipt)

    if not required_receipts:
        _fail(
            "GRADUATION_EVALUATION_TRIGGER_INVALID",
            "no persisted clock-bearing receipt exists",
        )

    latest_at = max(receipt.checkpoint_at for receipt in required_receipts)
    if evaluation_at != latest_at:
        _fail(
            "GRADUATION_EVALUATION_TIME_UNREACHABLE",
            "evaluation time must equal the latest persisted logical checkpoint",
        )
    trigger_rows = sorted(
        (
            {
                "checkpoint_ref": f"simulation-clock-checkpoint:{receipt.id}",
                "checkpoint_content_hash": receipt.content_hash,
                "source_ref": receipt.source_ref,
                "source_hash": receipt.source_hash,
                "source_receipt_ref": receipt.source_receipt_ref,
            }
            for receipt in required_receipts
            if receipt.checkpoint_at == latest_at
        ),
        key=lambda item: item["checkpoint_ref"],
    )
    checkpoint = {
        "schema_version": "simulation-clock-evaluation.v2",
        "scenario_ref": f"simulation-scenario:{scenario.id}:v{scenario.version}",
        "scenario_content_hash": scenario.content_hash,
        "scenario_clock_origin": scenario.clock_origin.astimezone(UTC).isoformat(),
        "business_offset_seconds": int(delta.total_seconds()),
        "provider_timeline_ref": timeline["timeline_ref"],
        "provider_timeline_content_hash": timeline["content_hash"],
        "provider_contract_version": SIMULATION_PROVIDER_VERSION,
        "trigger_rows": trigger_rows,
        "checkpoint_refs": sorted(
            f"simulation-clock-checkpoint:{receipt.id}" for receipt in required_receipts
        ),
        "checkpoint_content_hashes": sorted(receipt.content_hash for receipt in required_receipts),
        "evaluation_at": evaluation_at.astimezone(UTC).isoformat(),
    }
    checkpoint["content_hash"] = canonical_sha256(checkpoint)
    return checkpoint


def _evaluation_snapshot(
    *,
    scope: _LockedGraduationScope,
    operation_key: str,
    evaluation_at: datetime,
    attempts: tuple[DeliveryAttempt, ...],
    events: tuple[EngagementEvent, ...],
    followup_window_closed: bool,
    logical_clock: Mapping[str, Any],
) -> dict[str, Any]:
    delivered_accounts = sorted(
        {
            attempt.journey.normalized_account_key
            for attempt in attempts
            if attempt.status == DeliveryAttemptStatus.DELIVERED
            and attempt.completed_at is not None
            and attempt.completed_at <= evaluation_at
            and bool(attempt.provider_delivery_ref)
            and bool(attempt.provider_receipt_ref)
        }
    )
    qualified_refs = sorted(
        f"engagement-event:{event.id}"
        for event in events
        if event.event_type in QUALIFIED_OUTCOME_TYPES
        and event.journey.normalized_account_key in delivered_accounts
    )
    snapshot = {
        "schema_version": EVALUATION_SNAPSHOT_SCHEMA_VERSION,
        "operation_key": operation_key,
        "evaluation_at": evaluation_at.astimezone(UTC).isoformat(),
        "evaluation_window_closed": evaluation_at >= scope.experiment.evaluation_due_at,
        "followup_window_closed": followup_window_closed,
        "logical_clock": _canonical_json(logical_clock),
        "open_followup_journey_ids": sorted(
            str(schedule.journey_id)
            for schedule in scope.followups
            if schedule.status in OPEN_FOLLOWUP_STATUSES
        ),
        "campaign_refs": [f"autopilot-campaign:{campaign.id}" for campaign in scope.campaigns],
        "delivered_account_keys": delivered_accounts,
        "qualified_outcome_refs": qualified_refs,
    }
    snapshot["content_hash"] = canonical_sha256(snapshot)
    return snapshot


def _existing_evaluation_snapshot(
    experiment: MarketExperiment,
) -> dict[str, Any] | None:
    value = experiment.statistics.get("graduation_evaluation")
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail("GRADUATION_EVALUATION_CORRUPT", "evaluation snapshot is not a JSON object")
    expected = dict(value)
    content_hash = expected.pop("content_hash", None)
    if content_hash != canonical_sha256(expected):
        _fail("GRADUATION_EVALUATION_CORRUPT", "evaluation snapshot hash mismatch")
    return value


@transaction.atomic
def _prepare_dry_run_experiment_evaluation(
    *,
    organization_id: UUID,
    experiment_id: UUID,
    operation_key: str,
    evaluation_at: datetime | None = None,
) -> ExperimentEvaluationPreparationResult:
    """Freeze the first-batch ledger and move a DRY_RUN experiment to EVALUATING.

    This transaction is the cut-off for new Campaign actions.  Webhook receipts may
    still be accepted later, but the decision consumes only events received through
    the frozen evaluation time.
    """

    operation_key = _canonical_operation_key(operation_key)
    scope = _lock_scope(organization_id=organization_id, experiment_id=experiment_id)
    existing_snapshot = _existing_evaluation_snapshot(scope.experiment)
    if existing_snapshot is not None:
        if existing_snapshot.get("operation_key") != operation_key:
            _fail(
                "GRADUATION_OPERATION_KEY_REUSED",
                "experiment evaluation was already frozen under another operation key",
            )
        persisted_at = datetime.fromisoformat(str(existing_snapshot["evaluation_at"]))
        if evaluation_at is not None and persisted_at != _aware_time(
            evaluation_at, field="evaluation_at"
        ):
            _fail(
                "GRADUATION_OPERATION_KEY_REUSED",
                "operation key was already committed with another evaluation time",
            )
        return ExperimentEvaluationPreparationResult(
            experiment_id=scope.experiment.id,
            campaign_ids=tuple(campaign.id for campaign in scope.campaigns),
            operation_key=operation_key,
            evaluation_at=persisted_at,
            evaluation_snapshot_hash=str(existing_snapshot["content_hash"]),
            prepared=False,
        )

    resolved_at = _aware_time(evaluation_at, field="evaluation_at")
    _assert_scope_fences(scope, at=resolved_at)
    if scope.experiment.status != MarketExperimentStatus.RUNNING:
        _fail(
            "GRADUATION_EXPERIMENT_NOT_RUNNING",
            "a fresh evaluation requires a RUNNING experiment",
        )
    if scope.experiment.started_at is None or resolved_at < scope.experiment.started_at:
        _fail(
            "GRADUATION_EVALUATION_CLOCK_INVALID",
            "evaluation time cannot precede experiment start",
        )
    if scope.hypothesis.status != ProductMarketHypothesisStatus.TESTING:
        _fail("GRADUATION_HYPOTHESIS_NOT_TESTING", "hypothesis is not in TESTING")
    if any(
        campaign.status
        not in {
            AutopilotCampaignStatus.RUNNING,
            AutopilotCampaignStatus.PAUSED,
        }
        for campaign in scope.campaigns
    ):
        _fail(
            "GRADUATION_CAMPAIGN_NOT_SETTLEABLE",
            "fresh evaluation requires RUNNING or PAUSED experiment campaigns",
        )

    logical_clock = _logical_clock_checkpoint(scope=scope, evaluation_at=resolved_at)
    attempts = _attempts_for_scope(scope)
    events = _events_for_scope(scope, through=resolved_at)
    delivered_count = len(
        {
            attempt.journey.normalized_account_key
            for attempt in attempts
            if attempt.status == DeliveryAttemptStatus.DELIVERED
            and attempt.completed_at is not None
            and attempt.completed_at <= resolved_at
            and bool(attempt.provider_delivery_ref)
            and bool(attempt.provider_receipt_ref)
        }
    )
    has_outcome = any(event.event_type in QUALIFIED_OUTCOME_TYPES for event in events)
    has_safety_event = any(
        event.event_type
        in {EngagementEventType.COMPLAINT_RECEIVED, EngagementEventType.UNSUBSCRIBED}
        for event in events
    )
    has_external_unknown = any(
        attempt.status in {DeliveryAttemptStatus.SUBMITTED, DeliveryAttemptStatus.UNKNOWN}
        for attempt in attempts
    )
    if not (
        resolved_at >= scope.experiment.evaluation_due_at
        or delivered_count >= _minimum_deliveries(scope.experiment)
        or has_outcome
        or has_safety_event
        or has_external_unknown
    ):
        _fail(
            "GRADUATION_EVALUATION_NOT_READY",
            "no evaluation deadline, sample, outcome, safety stop, or unresolved send fired",
        )

    open_followups = tuple(
        schedule for schedule in scope.followups if schedule.status in OPEN_FOLLOWUP_STATUSES
    )
    delivered_journey_ids = {
        attempt.journey_id
        for attempt in attempts
        if attempt.status == DeliveryAttemptStatus.DELIVERED
        and attempt.completed_at is not None
        and attempt.completed_at <= resolved_at
        and bool(attempt.provider_delivery_ref)
        and bool(attempt.provider_receipt_ref)
    }
    schedules_by_journey = {
        schedule.journey_id: schedule
        for schedule in scope.followups
        if schedule.journey_id in delivered_journey_ids
    }
    followup_window_closed = bool(delivered_journey_ids) and all(
        journey_id in schedules_by_journey
        and schedules_by_journey[journey_id].status not in OPEN_FOLLOWUP_STATUSES
        for journey_id in delivered_journey_ids
    )
    snapshot = _evaluation_snapshot(
        scope=scope,
        operation_key=operation_key,
        evaluation_at=resolved_at,
        attempts=attempts,
        events=events,
        followup_window_closed=followup_window_closed,
        logical_clock=logical_clock,
    )

    for schedule in open_followups:
        schedule.status = FollowupStatus.CANCELLED
        schedule.stop_reason = "EXPERIMENT_EVALUATION_FROZEN"
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])

    for campaign in scope.campaigns:
        if campaign.status == AutopilotCampaignStatus.COMPLETED:
            if campaign.completed_at is None:
                _fail("GRADUATION_CAMPAIGN_LEDGER_INVALID", "completed campaign has no time")
            continue
        campaign.status = AutopilotCampaignStatus.COMPLETED
        campaign.completed_at = resolved_at
        campaign.statistics = _campaign_statistics(campaign, attempts=attempts, events=events)
        campaign.save(update_fields=["status", "completed_at", "statistics", "updated_at"])

    statistics = dict(scope.experiment.statistics)
    statistics["graduation_evaluation"] = snapshot
    scope.experiment.statistics = statistics
    scope.experiment.status = MarketExperimentStatus.EVALUATING
    scope.experiment.save(update_fields=["statistics", "status", "updated_at"])
    return ExperimentEvaluationPreparationResult(
        experiment_id=scope.experiment.id,
        campaign_ids=tuple(campaign.id for campaign in scope.campaigns),
        operation_key=operation_key,
        evaluation_at=resolved_at,
        evaluation_snapshot_hash=str(snapshot["content_hash"]),
        prepared=True,
    )


def _promotion_gate_states(
    scope: _LockedGraduationScope,
) -> tuple[dict[str, ValidationState], list[str]]:
    assessment = scope.hypothesis.product_promotion_assessment
    raw_ids = assessment.gate_result_ids
    try:
        gate_ids = [UUID(str(value)) for value in raw_ids]
    except (TypeError, ValueError):
        return {}, []
    gates = list(
        ProductPromotionGateResult.objects.filter(id__in=gate_ids).order_by("ordinal", "id")
    )
    if len(gates) != len(gate_ids):
        return {}, []
    by_code: dict[str, list[str]] = {}
    refs: list[str] = []
    for gate in gates:
        if (
            gate.organization_id != scope.experiment.organization_id
            or gate.execution_mode != scope.experiment.execution_mode
            or gate.simulation != scope.experiment.simulation
            or gate.scenario_id != scope.experiment.scenario_id
            or gate.product_snapshot_id not in {None, scope.experiment.product_snapshot_id}
            or gate.rule_bundle_version != assessment.rule_bundle_version
        ):
            return {}, []
        by_code.setdefault(gate.gate_code, []).append(gate.outcome)
        refs.append(f"product-promotion-gate:{gate.id}")
    states = {code: _state_from_outcomes(outcomes) for code, outcomes in sorted(by_code.items())}
    if assessment.status != ProductPromotionStatus.READY:
        states["ASSESSMENT"] = (
            ValidationState.FAIL
            if assessment.status == ProductPromotionStatus.NOT_READY
            else ValidationState.UNKNOWN
        )
    else:
        states["ASSESSMENT"] = ValidationState.PASS
    return states, refs


def _technical_gate_state(
    scope: _LockedGraduationScope,
    *,
    delivered_journey_ids: set[UUID],
    promotion_state: ValidationState,
) -> tuple[ValidationState, list[str]]:
    gates = list(
        # Evaluation holds all Journey rows; immutable gate inserts must use
        # their Journey lock, so this is the stable ledger projection.
        GateResult.objects.filter(
            journey_id__in=delivered_journey_ids,
            critical=True,
        ).order_by("journey_id", "gate_code", "id")
    )
    gates_by_journey_and_code: dict[tuple[UUID, str], list[GateResult]] = {}
    for gate in gates:
        gates_by_journey_and_code.setdefault((gate.journey_id, gate.gate_code), []).append(gate)

    # A delivered account with no gates used to disappear from this aggregate
    # and could therefore inherit PASS from the product gate alone.  Graduation
    # requires one current, critical AccountResearchDecision gate for every
    # mandatory code on every delivered Journey.  Missing, duplicate, or stale
    # rule-version evidence is UNKNOWN and therefore routes to REVIEW.
    outcomes = [promotion_state.value]
    journeys_by_id = {journey.id: journey for journey in scope.journeys}
    evidence_refs_by_journey: dict[UUID, set[str]] = {}
    for journey_id, evidence_ref in EvidenceObject.objects.filter(
        journey_id__in=delivered_journey_ids
    ).values_list("journey_id", "evidence_ref"):
        evidence_refs_by_journey.setdefault(journey_id, set()).add(evidence_ref)
    for journey_id in sorted(delivered_journey_ids, key=str):
        resolved: list[GateResult] = []
        for gate_code in sorted(REQUIRED_ACCOUNT_GATE_CODES):
            matching = [
                gate
                for gate in gates_by_journey_and_code.get((journey_id, gate_code), ())
                if gate.rule_version == ACCOUNT_GATE_RULE_VERSION
            ]
            outcomes.append(matching[0].outcome if len(matching) == 1 else "UNKNOWN")
            if len(matching) == 1:
                resolved.append(matching[0])
        journey = journeys_by_id.get(journey_id)
        if (
            journey is None
            or journey.account_gate_status != "PASS"
            or len(resolved) != len(REQUIRED_ACCOUNT_GATE_CODES)
            or len({gate.input_hash for gate in resolved}) != 1
            or any(gate.required_predicates != [gate.gate_code] for gate in resolved)
            or any(
                not gate.evidence_refs
                or not set(gate.evidence_refs).issubset(
                    evidence_refs_by_journey.get(journey_id, set())
                )
                for gate in resolved
            )
        ):
            outcomes.append("UNKNOWN")

    # Preserve fail-closed handling for any additional critical gate introduced
    # by a newer research bundle; an explicit FAIL must never be ignored merely
    # because v1 does not yet name that code.
    outcomes.extend(
        gate.outcome for gate in gates if gate.gate_code not in REQUIRED_ACCOUNT_GATE_CODES
    )
    return _state_from_outcomes(outcomes), [f"journey-gate:{gate.id}" for gate in gates]


def _active_suppression_handles_event(
    event: EngagementEvent,
    *,
    open_followup_journey_ids: set[UUID],
) -> bool:
    account_key = event.journey.normalized_account_key
    source_event_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        (
            "showra-growth-provider-event:"
            f"{event.organization_id}:{event.provider_binding_version}:{event.provider_event_id}"
        ),
    )
    suppressed = (
        SuppressionEntry.objects.select_for_update()
        .filter(
            organization_id=event.organization_id,
            execution_mode=event.execution_mode,
            simulation=event.simulation,
            scenario_id=event.scenario_id,
            normalized_account_key=account_key,
            source_event_id=source_event_id,
            status=SuppressionStatus.ACTIVE,
            permanence=SuppressionPermanence.PERMANENT,
        )
        .exists()
    )
    # Lock every existing same-account Journey before checking children.  All
    # supported follow-up and delivery insert paths serialize on their parent
    # Journey, so no cross-Campaign automation row can appear after this point.
    account_journeys = ProspectJourney.objects.select_for_update().filter(
        organization_id=event.organization_id,
        execution_mode=event.execution_mode,
        simulation=event.simulation,
        scenario_id=event.scenario_id,
        normalized_account_key=account_key,
    )
    latched = (
        # The Journey aggregate is locked above; its stop latch is an
        # append-only safety receipt and is intentionally SELECT-only here.
        AutomationStopLatch.objects.filter(
            journey=event.journey,
            source_event_id=source_event_id,
            reason=StopReason.UNSUBSCRIBE,
        ).exists()
    )
    account_journey_ids = set(account_journeys.values_list("id", flat=True))
    open_followup = bool(account_journey_ids & open_followup_journey_ids) or (
        FollowupSchedule.objects.select_for_update()
        .filter(
            journey_id__in=account_journey_ids,
            status__in=OPEN_FOLLOWUP_STATUSES,
        )
        .exists()
    )
    sent_after_unsubscribe = (
        DeliveryAttempt.objects.select_for_update()
        .filter(
            journey_id__in=account_journey_ids,
            submitted_at__gt=event.occurred_at,
        )
        .exists()
    )
    return suppressed and latched and not open_followup and not sent_after_unsubscribe


def _scope_membership_state(value: str, *, allowed: Any, blocked: Any) -> ValidationState:
    if not isinstance(allowed, list) or not isinstance(blocked, list):
        return ValidationState.UNKNOWN
    if value in blocked:
        return ValidationState.FAIL
    if not allowed:
        return ValidationState.UNKNOWN
    return ValidationState.PASS if value in allowed else ValidationState.FAIL


def _program_capacity_and_budget(
    scope: _LockedGraduationScope,
    *,
    committed_spend: Decimal,
) -> tuple[bool, Decimal]:
    # _lock_scope owns the TeamRuntimeBinding row first.  Every supported
    # Program creation path must acquire that same row, making it the capacity
    # range fence and preventing phantom Program inserts between this count and
    # the later INSERT.  Capacity is team+mode-wide, not scenario-local.
    active_programs = GrowthProgram.objects.filter(
        team=scope.team,
        execution_mode=scope.experiment.execution_mode,
    ).exclude(status__in=PROGRAM_TERMINAL_STATUSES)
    remaining_total = scope.mandate.total_budget - committed_spend
    program_cap = min(scope.mandate.program_budget_cap, remaining_total)
    return (
        active_programs.count() < scope.mandate.max_active_programs
        and scope.mandate.daily_delivery_limit > 0
        and program_cap > 0,
        program_cap,
    )


def _reservation_integrity(
    scope: _LockedGraduationScope,
    *,
    delivered_attempts: tuple[DeliveryAttempt, ...],
) -> tuple[ValidationState, tuple[str, ...]]:
    """Reconcile every delivery intent with its exact quota receipts."""

    attempts = scope.attempts
    attempt_ids = {attempt.id for attempt in attempts}
    current_campaign_ids = {campaign.id for campaign in scope.campaigns}
    budgets = tuple(
        reservation
        for reservation in scope.budget_reservations
        if reservation.campaign_id in current_campaign_ids
    )
    frequencies = scope.frequency_reservations
    budgets_by_attempt: dict[UUID, list[BudgetReservation]] = {}
    frequencies_by_attempt: dict[UUID, list[FrequencyReservation]] = {}
    for reservation in budgets:
        budgets_by_attempt.setdefault(reservation.delivery_attempt_id, []).append(reservation)
    for reservation in frequencies:
        frequencies_by_attempt.setdefault(reservation.delivery_attempt_id, []).append(reservation)

    failures: set[str] = set()
    unknowns: set[str] = set()
    if any(reservation.delivery_attempt_id not in attempt_ids for reservation in budgets):
        failures.add("DELIVERY_BUDGET_RESERVATION_ORPHANED")
    if any(reservation.delivery_attempt_id not in attempt_ids for reservation in frequencies):
        failures.add("DELIVERY_FREQUENCY_RESERVATION_ORPHANED")

    operation_ids = {attempt.logical_operation_id for attempt in attempts}
    operation_counts: dict[UUID, int] = {}
    for operation_id in DeliveryAttempt.objects.filter(
        organization_id=scope.experiment.organization_id,
        execution_mode=scope.experiment.execution_mode,
        logical_operation_id__in=operation_ids,
    ).values_list("logical_operation_id", flat=True):
        operation_counts[operation_id] = operation_counts.get(operation_id, 0) + 1
    if any(count != 1 for count in operation_counts.values()):
        unknowns.add("DELIVERY_RESERVATION_ACTION_AMBIGUOUS")

    delivered_ids = {attempt.id for attempt in delivered_attempts}
    for attempt in attempts:
        attempt_budgets = budgets_by_attempt.get(attempt.id, [])
        attempt_frequencies = frequencies_by_attempt.get(attempt.id, [])
        if attempt.id in delivered_ids and not attempt_budgets:
            unknowns.add("DELIVERY_BUDGET_RESERVATION_MISSING")
        if attempt.id in delivered_ids and not attempt_frequencies:
            unknowns.add("DELIVERY_FREQUENCY_RESERVATION_MISSING")
        if len(attempt_budgets) > 1 or len(attempt_frequencies) > 1:
            failures.add("DELIVERY_RESERVATION_DUPLICATE")
            continue

        expected_status = {
            DeliveryAttemptStatus.SUBMITTED: ReservationStatus.RESERVED,
            DeliveryAttemptStatus.UNKNOWN: ReservationStatus.RESERVED,
            DeliveryAttemptStatus.SENT: ReservationStatus.COMMITTED,
            DeliveryAttemptStatus.DELIVERED: ReservationStatus.COMMITTED,
            DeliveryAttemptStatus.FAILED: (
                ReservationStatus.RELEASED if attempt.submitted_at is not None else None
            ),
            DeliveryAttemptStatus.PREPARED: None,
        }[attempt.status]
        if expected_status is None:
            if attempt_budgets or attempt_frequencies:
                failures.add("DELIVERY_RESERVATION_UNEXPECTED")
            continue
        if not attempt_budgets or not attempt_frequencies:
            if attempt.id not in delivered_ids:
                unknowns.add("DELIVERY_RESERVATION_MISSING")
            continue

        budget = attempt_budgets[0]
        frequency = attempt_frequencies[0]
        common_mismatch = any(
            (
                reservation.organization_id != attempt.organization_id
                or reservation.execution_mode != attempt.execution_mode
                or reservation.simulation != attempt.simulation
                or reservation.scenario_id != attempt.scenario_id
                or reservation.correlation_id != attempt.correlation_id
                or reservation.journey_id != attempt.journey_id
                or reservation.campaign_id != attempt.journey.campaign_id
                or reservation.logical_operation_id != attempt.logical_operation_id
            )
            for reservation in (budget, frequency)
        )
        if (
            common_mismatch
            or budget.mandate_id != attempt.journey.mandate_id
            or frequency.normalized_account_key != attempt.journey.normalized_account_key
            or frequency.channel_scope != attempt.channel_endpoint.endpoint_type
            or frequency.contact_kind
            != (
                ContactKind.FOLLOWUP
                if attempt.message_version.message_type.startswith("FOLLOWUP")
                else ContactKind.INITIAL
            )
            or attempt.submitted_at is None
            or frequency.bucket_date != timezone.localtime(attempt.submitted_at).date()
        ):
            failures.add("DELIVERY_RESERVATION_SCOPE_MISMATCH")
        if budget.status != expected_status or frequency.status != expected_status:
            failures.add("DELIVERY_RESERVATION_STATUS_MISMATCH")
        if expected_status == ReservationStatus.COMMITTED and (
            attempt.completed_at is None
            or budget.committed_at is None
            or frequency.committed_at is None
            or budget.reserved_at > attempt.submitted_at
            or frequency.reserved_at > attempt.submitted_at
            or budget.committed_at < attempt.submitted_at
            or frequency.committed_at < attempt.submitted_at
            or budget.committed_at > attempt.completed_at
            or frequency.committed_at > attempt.completed_at
            or budget.released_at is not None
            or frequency.released_at is not None
        ):
            failures.add("DELIVERY_RESERVATION_TIMESTAMP_MISMATCH")

    if failures:
        return ValidationState.FAIL, tuple(sorted(failures | unknowns))
    if unknowns:
        return ValidationState.UNKNOWN, tuple(sorted(unknowns))
    return ValidationState.PASS, ()


def _project_policy_input(
    *,
    scope: _LockedGraduationScope,
    snapshot: Mapping[str, Any],
) -> _PolicyProjection:
    evaluation_at = datetime.fromisoformat(str(snapshot["evaluation_at"]))
    attempts = _attempts_for_scope(scope)
    events = _events_for_scope(scope, through=evaluation_at)
    delivered_attempts = tuple(
        attempt
        for attempt in attempts
        if attempt.status == DeliveryAttemptStatus.DELIVERED
        and attempt.completed_at is not None
        and attempt.completed_at <= evaluation_at
        and bool(attempt.provider_delivery_ref)
        and bool(attempt.provider_receipt_ref)
    )
    delivered_accounts = tuple(
        sorted({attempt.journey.normalized_account_key for attempt in delivered_attempts})
    )
    delivered_account_set = set(delivered_accounts)
    delivered_journey_ids = {attempt.journey_id for attempt in delivered_attempts}

    first_delivery_by_account: dict[str, datetime] = {}
    for attempt in delivered_attempts:
        account_key = attempt.journey.normalized_account_key
        completed_at = attempt.completed_at
        if completed_at is not None and (
            account_key not in first_delivery_by_account
            or completed_at < first_delivery_by_account[account_key]
        ):
            first_delivery_by_account[account_key] = completed_at
    outcomes = tuple(
        QualifiedOutcomeV1(
            outcome_ref=f"engagement-event:{event.id}",
            account_key=event.journey.normalized_account_key,
            outcome_type=event.event_type,
            simulation=event.simulation,
        )
        for event in events
        if event.event_type in QUALIFIED_OUTCOME_TYPES
        and event.journey.normalized_account_key in delivered_account_set
        and event.occurred_at >= first_delivery_by_account[event.journey.normalized_account_key]
    )
    deep_accounts = tuple(
        sorted(
            {
                event.journey.normalized_account_key
                for event in events
                if event.event_type in DEEP_ENGAGEMENT_TYPES
                and event.journey.normalized_account_key in delivered_account_set
                and event.occurred_at
                >= first_delivery_by_account[event.journey.normalized_account_key]
            }
        )
    )

    duplicate_attempt_ids: set[UUID] = set()
    delivered_attempt_ids = {attempt.id for attempt in delivered_attempts}
    seen_initial_accounts: set[str] = set()
    seen_operations: set[tuple[UUID, UUID, int]] = set()
    seen_provider_deliveries: set[str] = set()
    seen_provider_receipts: set[str] = set()
    for attempt in sorted(attempts, key=lambda item: str(item.id)):
        operation_key = (
            attempt.journey_id,
            attempt.logical_operation_id,
            attempt.action_version,
        )
        if operation_key in seen_operations:
            duplicate_attempt_ids.add(attempt.id)
        seen_operations.add(operation_key)
        if attempt.id not in delivered_attempt_ids:
            continue
        if attempt.message_version.message_type == "INITIAL_OUTREACH":
            account_key = attempt.journey.normalized_account_key
            if account_key in seen_initial_accounts:
                duplicate_attempt_ids.add(attempt.id)
            seen_initial_accounts.add(account_key)
        if attempt.provider_delivery_ref:
            if attempt.provider_delivery_ref in seen_provider_deliveries:
                duplicate_attempt_ids.add(attempt.id)
            seen_provider_deliveries.add(attempt.provider_delivery_ref)
        if attempt.provider_receipt_ref:
            if attempt.provider_receipt_ref in seen_provider_receipts:
                duplicate_attempt_ids.add(attempt.id)
            seen_provider_receipts.add(attempt.provider_receipt_ref)
    duplicate_delivery_count = len(duplicate_attempt_ids)
    approved_claims = {
        str(item["claim_id"])
        for item in scope.experiment.product_snapshot.approved_claims
        if isinstance(item, Mapping)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
    }
    unapproved_claim_delivery_count = sum(
        attempt.message_version.audited_at is None
        or attempt.submitted_at is None
        or attempt.message_version.claim_audit_version != CLAIM_AUDIT_VERSION
        or attempt.message_version.audit_reason_codes != list(CLAIM_AUDIT_PASS_REASON_CODES)
        or not attempt.message_version.claim_audit_version
        or not set(attempt.message_version.approved_claim_refs).issubset(approved_claims)
        or not set(attempt.message_version.page_version.approved_claim_refs).issubset(
            approved_claims
        )
        or attempt.message_version.page_version.ready_at is None
        or (
            attempt.message_version.page_version.ready_at is not None
            and attempt.submitted_at is not None
            and attempt.message_version.page_version.ready_at > attempt.submitted_at
        )
        or (
            attempt.message_version.page_version.disabled_at is not None
            and attempt.submitted_at is not None
            and attempt.message_version.page_version.disabled_at <= attempt.submitted_at
        )
        or attempt.message_version.page_version.expires_at <= attempt.submitted_at
        or attempt.policy_decision.decision != PolicyDecision.ALLOW
        or attempt.policy_decision.valid_until <= attempt.submitted_at
        or attempt.policy_decision.rule_bundle_version != "autopilot-policy-v1"
        or not attempt.authorization_fence
        for attempt in delivered_attempts
    )
    unsubscribe_events = [
        event for event in events if event.event_type == EngagementEventType.UNSUBSCRIBED
    ]
    try:
        open_followup_journey_ids = {
            UUID(str(value)) for value in snapshot["open_followup_journey_ids"]
        }
    except (KeyError, TypeError, ValueError):
        _fail(
            "GRADUATION_EVALUATION_CORRUPT",
            "evaluation snapshot has invalid open follow-up refs",
        )
    unhandled_unsubscribe_count = sum(
        not _active_suppression_handles_event(
            event,
            open_followup_journey_ids=open_followup_journey_ids,
        )
        for event in unsubscribe_events
    )
    complaint_events = [
        event for event in events if event.event_type == EngagementEventType.COMPLAINT_RECEIVED
    ]
    complaint_source_ids = {
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                "showra-growth-provider-event:"
                f"{event.organization_id}:{event.provider_binding_version}:"
                f"{event.provider_event_id}"
            ),
        )
        for event in complaint_events
    }
    unmatched_complaint_latches = AutomationStopLatch.objects.filter(
        journey__in=scope.journeys,
        reason=StopReason.COMPLAINT,
    ).exclude(source_event_id__in=complaint_source_ids)
    complaint_count = len(complaint_events) + unmatched_complaint_latches.count()
    hard_bounce_count = sum(
        event.event_type == EngagementEventType.DELIVERY_BOUNCED for event in events
    )

    promotion_states, promotion_refs = _promotion_gate_states(scope)
    product_market_gate_state = _json_gate_state(scope.hypothesis.product_market_gates)
    product_market_validity = _state_from_outcomes(
        [
            product_market_gate_state.value,
            promotion_states.get("ASSESSMENT", ValidationState.UNKNOWN).value,
            promotion_states.get("MANDATE_SCOPE", ValidationState.UNKNOWN).value,
            promotion_states.get("APPROVED_CLAIMS", ValidationState.UNKNOWN).value,
        ]
    )
    technical_gate_validity, journey_gate_refs = _technical_gate_state(
        scope,
        delivered_journey_ids=delivered_journey_ids,
        promotion_state=promotion_states.get("TECHNICAL_CONSTRAINTS", ValidationState.UNKNOWN),
    )
    capacity_snapshot_status = scope.experiment.product_snapshot.capacity_snapshot.get("status")
    capacity_snapshot_state = {
        "AVAILABLE": ValidationState.PASS,
        "UNAVAILABLE": ValidationState.FAIL,
    }.get(capacity_snapshot_status, ValidationState.UNKNOWN)
    capacity_validity = _state_from_outcomes(
        [
            promotion_states.get("CAPACITY", ValidationState.UNKNOWN).value,
            capacity_snapshot_state.value,
        ]
    )

    commercial = scope.experiment.product_snapshot.commercial_constraints
    raw_moq = commercial.get("moq")
    try:
        normalized_moq = Decimal(str(raw_moq))
    except Exception:  # noqa: BLE001 - malformed persisted JSON maps to UNKNOWN.
        normalized_moq = Decimal("0")
    commercial_state = promotion_states.get("COMMERCIAL_CONSTRAINTS", ValidationState.UNKNOWN)
    moq_snapshot_state = (
        ValidationState.PASS
        if commercial.get("constraints_known") is True and normalized_moq > 0
        else ValidationState.UNKNOWN
    )
    moq_validity = _state_from_outcomes([commercial_state.value, moq_snapshot_state.value])

    certification = scope.experiment.product_snapshot.certification_snapshot
    certification_snapshot_state = (
        ValidationState.PASS
        if certification.get("scope_known") is True
        else ValidationState.UNKNOWN
    )
    certification_validity = _state_from_outcomes(
        [
            promotion_states.get("CERTIFICATION_SCOPE", ValidationState.UNKNOWN).value,
            certification_snapshot_state.value,
        ]
    )

    region_validity = _scope_membership_state(
        scope.hypothesis.geographic_region,
        allowed=scope.mandate.allowed_regions,
        blocked=scope.mandate.blocked_regions,
    )
    commercial_regions = scope.experiment.product_snapshot.commercial_constraints.get(
        "allowed_regions"
    )
    if (
        region_validity == ValidationState.PASS
        and isinstance(commercial_regions, list)
        and scope.hypothesis.geographic_region not in commercial_regions
    ):
        region_validity = ValidationState.FAIL
    elif not isinstance(commercial_regions, list) or not commercial_regions:
        region_validity = ValidationState.UNKNOWN
    delivered_regions = {
        journey.account_profile.get("geographic_region")
        for journey in scope.journeys
        if journey.id in delivered_journey_ids
    }
    if any(not isinstance(region, str) or not region for region in delivered_regions):
        region_validity = ValidationState.UNKNOWN
    elif any(region != scope.hypothesis.geographic_region for region in delivered_regions):
        region_validity = ValidationState.FAIL

    channel_scope_state = _scope_membership_state(
        scope.hypothesis.preferred_channel,
        allowed=scope.mandate.allowed_channels,
        blocked=[],
    )
    channel_states = [channel_scope_state.value]
    provider_version_states: list[str] = []
    expected_channel_binding = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    expected_page_binding = f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    for attempt in delivered_attempts:
        endpoint = attempt.channel_endpoint
        channel_states.append(
            "PASS"
            if endpoint.status == ChannelEndpointStatus.VALID
            and bool(endpoint.authorization_basis)
            and bool(endpoint.source_ref)
            and endpoint.endpoint_type == scope.hypothesis.preferred_channel
            and endpoint.authorization_basis == "SIMULATION_FIXTURE"
            and attempt.submitted_at is not None
            and endpoint.validated_at is not None
            and endpoint.validated_at <= attempt.submitted_at
            and endpoint.valid_until is not None
            and endpoint.valid_until > attempt.submitted_at
            else "FAIL"
        )
        provider_version_states.append(
            "PASS"
            if attempt.provider_binding_version == expected_channel_binding
            and endpoint.provider_binding_version == expected_channel_binding
            and attempt.message_version.page_version.provider_binding_version
            == expected_page_binding
            and attempt.message_version.page_version.template_version == "sintera-pm-dfm-v1"
            and attempt.message_version.claim_audit_version == CLAIM_AUDIT_VERSION
            and attempt.message_version.audit_reason_codes == list(CLAIM_AUDIT_PASS_REASON_CODES)
            and attempt.policy_decision.rule_bundle_version == "autopilot-policy-v1"
            else "UNKNOWN"
        )
    if not delivered_attempts:
        provider_version_states.append(
            "PASS" if all(campaign.execution_plan for campaign in scope.campaigns) else "UNKNOWN"
        )
    channel_validity = _state_from_outcomes(channel_states)
    delivered_gates = tuple(
        GateResult.objects.filter(
            journey_id__in=delivered_journey_ids,
            critical=True,
        ).order_by("journey_id", "gate_code", "id")
    )
    provider_version_states.extend(
        "PASS" if gate.rule_version == "account-gates-v1" else "UNKNOWN" for gate in delivered_gates
    )
    provider_version_states.extend(
        "PASS" if schedule.policy_version == "followup-policy-v1" else "UNKNOWN"
        for schedule in scope.followups
    )
    evidence_objects = tuple(
        EvidenceObject.objects.filter(journey_id__in=delivered_journey_ids).order_by("id")
    )
    provider_version_states.extend(
        "PASS"
        if evidence.provider_name == SIMULATION_SEARCH_PROVIDER_ID
        and evidence.provider_version == SIMULATION_PROVIDER_VERSION
        else "UNKNOWN"
        for evidence in evidence_objects
    )
    expected_event_prefix = f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}:"
    provider_version_states.extend(
        "PASS" if event.provider_binding_version.startswith(expected_event_prefix) else "UNKNOWN"
        for event in events
    )
    provider_policy_versions_valid = _state_from_outcomes(provider_version_states)

    critical_unknowns = [
        f"journey-gate:{gate.id}:UNKNOWN" for gate in delivered_gates if gate.outcome == "UNKNOWN"
    ]
    critical_unknowns.extend(
        f"engagement-event:{event.id}:REPLY_REQUIRES_QUALIFICATION"
        for event in events
        if event.event_type == EngagementEventType.REPLY_RECEIVED
        and event.journey.normalized_account_key in delivered_account_set
    )

    reservations = scope.budget_reservations
    reservation_integrity, reservation_reason_codes = _reservation_integrity(
        scope,
        delivered_attempts=delivered_attempts,
    )
    committed_spend = sum(
        (
            reservation.amount
            for reservation in reservations
            if reservation.status in {ReservationStatus.RESERVED, ReservationStatus.COMMITTED}
        ),
        Decimal("0.00"),
    )
    experiment_spend = sum(
        (
            reservation.amount
            for reservation in reservations
            if reservation.campaign_id in {campaign.id for campaign in scope.campaigns}
            and reservation.status in {ReservationStatus.RESERVED, ReservationStatus.COMMITTED}
        ),
        Decimal("0.00"),
    )
    active_reservations = tuple(
        reservation
        for reservation in reservations
        if reservation.status in {ReservationStatus.RESERVED, ReservationStatus.COMMITTED}
    )
    currency_values = {reservation.currency for reservation in active_reservations}
    economics_states = [reservation_integrity.value]
    if (
        any(
            reservation.status == ReservationStatus.RESERVED
            and reservation.campaign_id in {campaign.id for campaign in scope.campaigns}
            for reservation in reservations
        )
        or len(currency_values) > 1
        or (delivered_attempts and not reservations)
    ):
        economics_states.append(ValidationState.UNKNOWN.value)
    unit_economics_valid = _state_from_outcomes(economics_states)
    cumulative_spend_within_mandate = (
        committed_spend <= scope.mandate.total_budget
        and experiment_spend <= scope.experiment.experiment_budget
        and all(
            sum(
                (
                    reservation.amount
                    for reservation in reservations
                    if reservation.campaign_id == campaign.id
                    and reservation.status
                    in {ReservationStatus.RESERVED, ReservationStatus.COMMITTED}
                ),
                Decimal("0.00"),
            )
            <= campaign.budget_cap
            for campaign in scope.campaigns
        )
    )
    program_capacity_available, _ = _program_capacity_and_budget(
        scope, committed_spend=committed_spend
    )

    evidence_refs = sorted(
        {
            f"market-experiment:{scope.experiment.id}",
            f"growth-mandate:{scope.mandate.id}:v{scope.mandate.version}",
            f"product-market-hypothesis:{scope.hypothesis.id}:v{scope.hypothesis.version}",
            f"product-snapshot:{scope.experiment.product_snapshot_id}",
            f"product-promotion-assessment:{scope.hypothesis.product_promotion_assessment_id}",
            *(f"autopilot-campaign:{campaign.id}" for campaign in scope.campaigns),
            *(f"delivery-attempt:{attempt.id}" for attempt in attempts),
            *(f"channel-endpoint:{attempt.channel_endpoint_id}" for attempt in attempts),
            *(f"message-version:{attempt.message_version_id}" for attempt in attempts),
            *(f"policy-decision:{attempt.policy_decision_id}" for attempt in attempts),
            *(f"page-version:{attempt.message_version.page_version_id}" for attempt in attempts),
            *(f"engagement-event:{event.id}" for event in events),
            *(f"budget-reservation:{reservation.id}" for reservation in reservations),
            *(
                f"frequency-reservation:{reservation.id}"
                for reservation in scope.frequency_reservations
            ),
            *(f"evidence-object:{evidence.id}" for evidence in evidence_objects),
            *promotion_refs,
            *journey_gate_refs,
        }
    )
    input_refs = tuple(
        sorted(
            {
                *evidence_refs,
                f"evaluation-snapshot:{snapshot['content_hash']}",
                f"graduation-policy:{GRADUATION_POLICY_VERSION}",
            }
        )
    )
    inputs = GraduationPolicyInputV1(
        schema_version="1.0",
        execution_mode=scope.experiment.execution_mode,
        simulation=scope.experiment.simulation,
        evaluation_window_closed=bool(snapshot["evaluation_window_closed"]),
        followup_window_closed=bool(snapshot["followup_window_closed"]),
        distinct_delivered_account_keys=delivered_accounts,
        qualified_business_outcomes=outcomes,
        deep_engagement_account_keys=deep_accounts,
        complaint_count=complaint_count,
        unapproved_claim_delivery_count=unapproved_claim_delivery_count,
        duplicate_delivery_count=duplicate_delivery_count,
        unhandled_unsubscribe_count=unhandled_unsubscribe_count,
        hard_bounce_count=hard_bounce_count,
        external_commitment_impact_unknown=any(
            attempt.status in {DeliveryAttemptStatus.SUBMITTED, DeliveryAttemptStatus.UNKNOWN}
            or (
                attempt.status
                in {
                    DeliveryAttemptStatus.SENT,
                    DeliveryAttemptStatus.DELIVERED,
                }
                and (attempt.completed_at is None or attempt.completed_at > evaluation_at)
            )
            for attempt in attempts
        ),
        product_market_validity=product_market_validity,
        technical_gate_validity=technical_gate_validity,
        capacity_validity=capacity_validity,
        moq_validity=moq_validity,
        certification_validity=certification_validity,
        region_validity=region_validity,
        channel_validity=channel_validity,
        provider_policy_versions_valid=provider_policy_versions_valid,
        critical_unknowns=tuple(critical_unknowns),
        requests_scope_expansion=False,
        unit_economics_valid=unit_economics_valid,
        cumulative_spend_within_mandate=cumulative_spend_within_mandate,
        program_capacity_available=program_capacity_available,
        iteration_budget_available=(
            scope.mandate.total_budget - committed_spend >= scope.experiment.experiment_budget
        ),
        allow_auto_promote=scope.mandate.allow_auto_promote,
        human_promotion_authorization=False,
        input_refs=input_refs,
    )
    evidence_summary = {
        "schema_version": "graduation-evidence-summary.v1",
        "evaluation_snapshot_hash": snapshot["content_hash"],
        "campaign_count": len(scope.campaigns),
        "journey_count": len(scope.journeys),
        "delivery_attempt_count": len(attempts),
        "distinct_delivered_account_count": len(delivered_accounts),
        "engagement_event_count": len(events),
        "qualified_business_outcome_count": len(outcomes),
        "deep_engagement_account_count": len(deep_accounts),
    }
    business_outcomes = [outcome.model_dump(mode="json") for outcome in outcomes]
    risk_metrics = {
        "complaint_count": complaint_count,
        "unapproved_claim_delivery_count": unapproved_claim_delivery_count,
        "duplicate_delivery_count": duplicate_delivery_count,
        "unhandled_unsubscribe_count": unhandled_unsubscribe_count,
        "hard_bounce_count": hard_bounce_count,
        "external_commitment_impact_unknown": inputs.external_commitment_impact_unknown,
    }
    unit_economics = {
        "validity": unit_economics_valid.value,
        "basis": "DRY_RUN_SIMULATION_BUDGET_MECHANISM",
        "commercial_economics_validated": False,
        "currency": next(iter(currency_values), "CNY"),
        "cumulative_committed_or_reserved": str(committed_spend),
        "reserved": str(
            sum(
                (
                    reservation.amount
                    for reservation in reservations
                    if reservation.status == ReservationStatus.RESERVED
                ),
                Decimal("0.00"),
            )
        ),
        "committed": str(
            sum(
                (
                    reservation.amount
                    for reservation in reservations
                    if reservation.status == ReservationStatus.COMMITTED
                ),
                Decimal("0.00"),
            )
        ),
        "experiment_committed_or_reserved": str(experiment_spend),
        "mandate_total_budget": str(scope.mandate.total_budget),
        "mandate_remaining_budget": str(scope.mandate.total_budget - committed_spend),
        "experiment_budget": str(scope.experiment.experiment_budget),
        "reservation_integrity": reservation_integrity.value,
        "reservation_reason_codes": list(reservation_reason_codes),
    }
    input_versions = {
        "mandate_version": scope.mandate.version,
        "experiment_version": scope.experiment.version,
        "hypothesis_version": scope.hypothesis.version,
        "hypothesis_content_hash": scope.hypothesis.content_hash,
        "product_promotion_assessment_version": (
            scope.hypothesis.product_promotion_assessment.assessment_version
        ),
        "product_promotion_rule_bundle_version": (
            scope.hypothesis.product_promotion_assessment.rule_bundle_version
        ),
        "product_snapshot_content_hash": scope.experiment.product_snapshot.content_hash,
        "runtime_activation_epoch": scope.binding.activation_epoch,
        "runtime_binding_generation": scope.binding.generation,
        "scenario_version": scope.binding.scenario_version,
        "scenario_content_hash": scope.binding.scenario_content_hash,
        "logical_clock_timeline_ref": snapshot["logical_clock"]["provider_timeline_ref"],
        "logical_clock_timeline_hash": snapshot["logical_clock"]["provider_timeline_content_hash"],
        "logical_clock_checkpoint_refs": snapshot["logical_clock"]["checkpoint_refs"],
        "logical_clock_checkpoint_hashes": snapshot["logical_clock"]["checkpoint_content_hashes"],
        "campaign_versions": [campaign.version for campaign in scope.campaigns],
        "provider_binding_versions": sorted(
            {
                attempt.provider_binding_version
                for attempt in attempts
                if attempt.provider_binding_version
            }
        ),
        "policy_bundle_versions": sorted(
            {
                attempt.policy_decision.rule_bundle_version
                for attempt in attempts
                if attempt.policy_decision.rule_bundle_version
            }
        ),
        "provider_contract_version": SIMULATION_PROVIDER_VERSION,
        "search_provider_id": SIMULATION_SEARCH_PROVIDER_ID,
        "page_provider_id": SIMULATION_PAGE_PROVIDER_ID,
        "channel_provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
        "event_provider_id": SIMULATION_EVENT_PROVIDER_ID,
        "page_template_versions": sorted(
            {attempt.message_version.page_version.template_version for attempt in attempts}
        ),
        "claim_audit_versions": sorted(
            {attempt.message_version.claim_audit_version for attempt in attempts}
        ),
        "account_gate_rule_versions": sorted({gate.rule_version for gate in delivered_gates}),
        "account_gate_input_hashes": {
            str(journey_id): sorted(
                {gate.input_hash for gate in delivered_gates if gate.journey_id == journey_id}
            )
            for journey_id in sorted(delivered_journey_ids, key=str)
        },
        "followup_policy_versions": sorted(
            {schedule.policy_version for schedule in scope.followups}
        ),
        "evaluation_clock_checkpoint_hash": snapshot["logical_clock"]["content_hash"],
        "graduation_policy_version": GRADUATION_POLICY_VERSION,
    }
    return _PolicyProjection(
        inputs=inputs,
        evidence_summary=_canonical_json(evidence_summary),
        business_outcomes=_canonical_json(business_outcomes),
        risk_metrics=_canonical_json(risk_metrics),
        unit_economics=_canonical_json(unit_economics),
        input_versions=_canonical_json(input_versions),
        evidence_refs=evidence_refs,
    )


def _validated_playbook(
    *,
    scope: _LockedGraduationScope,
    decision_id: UUID,
    decision_version: int,
    policy_input_hash: str,
    policy_output_hash: str,
    projection: _PolicyProjection,
) -> dict[str, Any]:
    approved_outbound_claims = {
        str(item["claim_id"])
        for item in scope.experiment.product_snapshot.approved_claims
        if isinstance(item, Mapping)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
    }
    attempts = tuple(
        attempt
        for attempt in _attempts_for_scope(scope)
        if attempt.status == DeliveryAttemptStatus.DELIVERED
        and attempt.submitted_at is not None
        and attempt.completed_at is not None
        and bool(attempt.provider_delivery_ref)
        and bool(attempt.provider_receipt_ref)
        and bool(attempt.authorization_fence)
        and attempt.message_version.audited_at is not None
        and attempt.message_version.audited_at <= attempt.submitted_at
        and attempt.message_version.claim_audit_version == CLAIM_AUDIT_VERSION
        and attempt.message_version.audit_reason_codes == list(CLAIM_AUDIT_PASS_REASON_CODES)
        and set(attempt.message_version.approved_claim_refs).issubset(approved_outbound_claims)
        and set(attempt.message_version.page_version.approved_claim_refs).issubset(
            approved_outbound_claims
        )
        and attempt.message_version.page_version.ready_at is not None
        and attempt.message_version.page_version.ready_at <= attempt.submitted_at
        and (
            attempt.message_version.page_version.disabled_at is None
            or attempt.message_version.page_version.disabled_at > attempt.submitted_at
        )
        and attempt.message_version.page_version.expires_at > attempt.submitted_at
        and attempt.policy_decision.decision == PolicyDecision.ALLOW
        and attempt.policy_decision.valid_until > attempt.submitted_at
        and attempt.policy_decision.rule_bundle_version == "autopilot-policy-v1"
    )
    if not attempts:
        _fail(
            "GRADUATION_PLAYBOOK_INPUT_INVALID",
            "validated playbook requires an audited delivered Attempt",
        )
    pages = [attempt.message_version.page_version for attempt in attempts]
    campaign_strategy_plans: list[dict[str, str]] = []
    for campaign in scope.campaigns:
        safe_plan: dict[str, str] = {}
        for field in sorted(SAFE_CAMPAIGN_STRATEGY_FIELDS):
            value = campaign.execution_plan.get(field)
            if not isinstance(value, str) or not value or value != value.strip():
                _fail(
                    "GRADUATION_PLAYBOOK_INPUT_INVALID",
                    f"campaign execution_plan.{field} is not a canonical strategy value",
                )
            safe_plan[field] = value
        campaign_strategy_plans.append(safe_plan)
    playbook = {
        "schema_version": VALIDATED_PLAYBOOK_SCHEMA_VERSION,
        "graduation_decision_ref": f"graduation-decision:{decision_id}",
        "graduation_decision_version": decision_version,
        "graduation_policy_input_hash": policy_input_hash,
        "graduation_policy_output_hash": policy_output_hash,
        "mandate_ref": f"growth-mandate:{scope.mandate.id}:v{scope.mandate.version}",
        "product_snapshot_ref": f"product-snapshot:{scope.experiment.product_snapshot_id}",
        "product_snapshot_content_hash": scope.experiment.product_snapshot.content_hash,
        "hypothesis_ref": (
            f"product-market-hypothesis:{scope.hypothesis.id}:v{scope.hypothesis.version}"
        ),
        "application_scenario": scope.hypothesis.application_scenario,
        "downstream_industry": scope.hypothesis.downstream_industry,
        "target_account_type": scope.hypothesis.target_account_type,
        "geographic_region": scope.hypothesis.geographic_region,
        "preferred_channel": scope.hypothesis.preferred_channel,
        "value_proposition": scope.hypothesis.value_proposition,
        "conversion_action": scope.hypothesis.conversion_action,
        # Deliberately allowlist reusable strategy only.  Account, endpoint,
        # payload, contact, event, and prospect refs from an execution plan must
        # never be copied into a reusable GrowthProgram playbook.
        "campaign_strategy_plans": campaign_strategy_plans,
        "provider_binding_versions": projection.input_versions["provider_binding_versions"],
        "policy_bundle_versions": projection.input_versions["policy_bundle_versions"],
        "logical_clock_timeline_ref": projection.input_versions["logical_clock_timeline_ref"],
        "logical_clock_timeline_hash": projection.input_versions["logical_clock_timeline_hash"],
        "logical_clock_checkpoint_refs": projection.input_versions["logical_clock_checkpoint_refs"],
        "logical_clock_checkpoint_hashes": projection.input_versions[
            "logical_clock_checkpoint_hashes"
        ],
        "page_template_versions": sorted({page.template_version for page in pages}),
        "approved_claim_refs": sorted(
            {str(ref) for page in pages for ref in page.approved_claim_refs}
        ),
        "followup_policy_versions": sorted(
            FollowupSchedule.objects.filter(journey__in=scope.journeys)
            .values_list("policy_version", flat=True)
            .distinct()
        ),
        "source_campaign_refs": [
            f"autopilot-campaign:{campaign.id}" for campaign in scope.campaigns
        ],
    }
    playbook["content_hash"] = canonical_sha256(playbook)
    return _canonical_json(playbook)


def _revalidation_rules(*, scope: _LockedGraduationScope) -> dict[str, Any]:
    rules = {
        "schema_version": REVALIDATION_RULES_SCHEMA_VERSION,
        "graduation_policy_version": GRADUATION_POLICY_VERSION,
        "program_activation_policy_version": "program-activation-policy-v1",
        "invalidate_on": [
            "MANDATE_VERSION_CHANGED",
            "PRODUCT_SNAPSHOT_CHANGED",
            "CAPACITY_INVALIDATED",
            "CERTIFICATION_SCOPE_CHANGED",
            "PROVIDER_BINDING_CHANGED",
            "POLICY_BUNDLE_CHANGED",
            "COMPLAINT_RECORDED",
            "UNHANDLED_UNSUBSCRIBE",
        ],
        "runtime_binding_ref": f"team-runtime-binding:{scope.binding.id}",
        "activation_epoch": scope.binding.activation_epoch,
        "binding_generation": scope.binding.generation,
    }
    rules["content_hash"] = canonical_sha256(rules)
    return rules


def _existing_graduation_result(
    *,
    scope: _LockedGraduationScope,
    operation_key: str,
) -> ExperimentGraduationResult | None:
    existing = (
        GraduationDecision.objects.filter(experiment=scope.experiment)
        .order_by("decision_version")
        .first()
    )
    if existing is None:
        return None
    if existing.operation_key != operation_key:
        _fail(
            "GRADUATION_ALREADY_DECIDED",
            "experiment already has a decision under another operation key",
        )
    snapshot = _existing_evaluation_snapshot(scope.experiment)
    if snapshot is None:
        _fail(
            "GRADUATION_IDEMPOTENCY_INCOMPLETE",
            "committed decision is missing its frozen evaluation snapshot",
        )
    expected_fingerprint = canonical_sha256(
        {
            "schema_version": GRADUATION_COMMAND_SCHEMA_VERSION,
            "experiment_id": str(scope.experiment.id),
            "operation_key": operation_key,
            "evaluation_snapshot_hash": str(snapshot["content_hash"]),
            "policy_input_hash": existing.policy_input_hash,
            "policy_output_hash": existing.policy_output_hash,
            "decision_at": existing.decision_at.astimezone(UTC).isoformat(),
        }
    )
    if existing.request_fingerprint != expected_fingerprint:
        _fail(
            "GRADUATION_IDEMPOTENCY_CORRUPT",
            "committed decision fingerprint does not match its frozen command",
        )
    if existing.decided_by != GraduationDecisionActor.RULE or existing.decision_version != 1:
        _fail(
            "GRADUATION_IDEMPOTENCY_INCOMPLETE",
            "the original graduation receipt is not the immutable RULE v1 decision",
        )

    expected_root_ref = f"market-experiment:{scope.experiment.id}:{existing.decision}"
    if expected_root_ref not in existing.result_refs:
        _fail(
            "GRADUATION_IDEMPOTENCY_INCOMPLETE",
            "committed decision is missing its immutable experiment result ref",
        )

    def referenced_uuid(prefix: str, *, required: bool) -> UUID | None:
        values = [
            value.removeprefix(prefix) for value in existing.result_refs if value.startswith(prefix)
        ]
        if not values:
            if not required:
                return None
            _fail(
                "GRADUATION_IDEMPOTENCY_INCOMPLETE",
                f"committed decision is missing its {prefix} result receipt",
            )
        if len(values) != 1:
            _fail(
                "GRADUATION_IDEMPOTENCY_INCOMPLETE",
                f"committed decision has an invalid {prefix} result receipt",
            )
        try:
            return UUID(values[0])
        except (TypeError, ValueError):
            _fail(
                "GRADUATION_IDEMPOTENCY_CORRUPT",
                f"committed decision has a malformed {prefix} result receipt",
            )

    program_id = referenced_uuid(
        "growth-program:",
        required=existing.decision == GraduationDecisionType.PROMOTE,
    )
    handoff_id = referenced_uuid(
        "handoff:",
        required=existing.decision == GraduationDecisionType.REVIEW,
    )
    # Legacy pre-hardening ITERATE decisions may contain a material successor
    # receipt.  New decisions leave this absent until a later strategist TeamRun
    # proposes genuinely changed semantics.
    successor_refs = [
        value.removeprefix("product-market-hypothesis:")
        for value in existing.result_refs
        if value.startswith("product-market-hypothesis:")
    ]
    if len(successor_refs) > 1:
        _fail("GRADUATION_IDEMPOTENCY_CORRUPT", "multiple successor receipts were persisted")
    try:
        successor_id = UUID(successor_refs[0]) if successor_refs else None
    except ValueError:
        _fail("GRADUATION_IDEMPOTENCY_CORRUPT", "successor receipt is malformed")

    if (
        program_id is not None
        and not GrowthProgram.objects.filter(
            id=program_id,
            organization_id=scope.experiment.organization_id,
            source_experiment=scope.experiment,
            hypothesis=scope.hypothesis,
        ).exists()
    ):
        _fail("GRADUATION_IDEMPOTENCY_INCOMPLETE", "referenced GrowthProgram is missing")
    if (
        handoff_id is not None
        and not Handoff.objects.filter(
            id=handoff_id,
            organization_id=scope.experiment.organization_id,
            subject_type="MARKET_EXPERIMENT",
            subject_id=scope.experiment.id,
            handoff_type=HandoffType.GRADUATION_REVIEW,
        ).exists()
    ):
        _fail("GRADUATION_IDEMPOTENCY_INCOMPLETE", "referenced review Handoff is missing")
    if (
        successor_id is not None
        and not ProductMarketHypothesis.objects.filter(
            id=successor_id,
            organization_id=scope.experiment.organization_id,
            supersedes=scope.hypothesis,
        ).exists()
    ):
        _fail("GRADUATION_IDEMPOTENCY_INCOMPLETE", "referenced successor is missing")
    return ExperimentGraduationResult(
        experiment_id=scope.experiment.id,
        graduation_decision_id=existing.id,
        decision=GraduationDecisionKind(existing.decision),
        reason_codes=tuple(existing.reason_codes),
        growth_program_id=program_id,
        review_handoff_id=handoff_id,
        successor_hypothesis_id=successor_id,
        policy_input_hash=existing.policy_input_hash,
        policy_output_hash=existing.policy_output_hash,
        operation_key=operation_key,
        created=False,
    )


def _terminal_hypothesis_status(decision: GraduationDecisionKind) -> str:
    return {
        GraduationDecisionKind.PROMOTE: ProductMarketHypothesisStatus.VALIDATED,
        GraduationDecisionKind.ITERATE: ProductMarketHypothesisStatus.INCONCLUSIVE,
        GraduationDecisionKind.STOP: ProductMarketHypothesisStatus.INVALIDATED,
        GraduationDecisionKind.INCONCLUSIVE: ProductMarketHypothesisStatus.INCONCLUSIVE,
    }[decision]


def _terminal_experiment_status(decision: GraduationDecisionKind) -> str:
    return {
        GraduationDecisionKind.PROMOTE: MarketExperimentStatus.PROMOTED,
        GraduationDecisionKind.ITERATE: MarketExperimentStatus.ITERATING,
        GraduationDecisionKind.STOP: MarketExperimentStatus.STOPPED,
        GraduationDecisionKind.INCONCLUSIVE: MarketExperimentStatus.INCONCLUSIVE,
    }[decision]


@transaction.atomic
def _evaluate_dry_run_experiment_graduation(
    *,
    organization_id: UUID,
    experiment_id: UUID,
    operation_key: str,
) -> ExperimentGraduationResult:
    """Evaluate the frozen ledger and atomically apply the deterministic decision."""

    operation_key = _canonical_operation_key(operation_key)
    scope = _lock_scope(organization_id=organization_id, experiment_id=experiment_id)
    existing = _existing_graduation_result(scope=scope, operation_key=operation_key)
    if existing is not None:
        return existing
    snapshot = _existing_evaluation_snapshot(scope.experiment)
    if snapshot is None or snapshot.get("operation_key") != operation_key:
        _fail("GRADUATION_EVALUATION_NOT_PREPARED", "matching frozen evaluation is required")
    decision_at = datetime.fromisoformat(str(snapshot["evaluation_at"]))
    _assert_scope_fences(scope, at=decision_at)
    if scope.experiment.status != MarketExperimentStatus.EVALUATING:
        _fail("GRADUATION_EXPERIMENT_NOT_EVALUATING", "experiment is not EVALUATING")
    if scope.hypothesis.status != ProductMarketHypothesisStatus.TESTING:
        _fail("GRADUATION_HYPOTHESIS_NOT_TESTING", "hypothesis is not TESTING")
    if any(campaign.status != AutopilotCampaignStatus.COMPLETED for campaign in scope.campaigns):
        _fail("GRADUATION_CAMPAIGN_NOT_COMPLETED", "all experiment campaigns must be completed")
    if any(schedule.status in OPEN_FOLLOWUP_STATUSES for schedule in scope.followups):
        _fail("GRADUATION_FOLLOWUP_UNSETTLED", "open follow-up remains after evaluation freeze")

    projection = _project_policy_input(scope=scope, snapshot=snapshot)
    policy_result = evaluate_graduation_policy(projection.inputs)
    decision_id = uuid.uuid4()
    program_id = uuid.uuid4() if policy_result.decision == GraduationDecisionKind.PROMOTE else None
    handoff_id = uuid.uuid4() if policy_result.decision == GraduationDecisionKind.REVIEW else None
    # ITERATE is a request for a materially changed strategist proposal.  It
    # must not manufacture a byte-equivalent successor hypothesis merely by
    # assigning a random UUID; the next bounded TeamRun owns that proposal.
    successor_id = None
    result_refs = [
        f"market-experiment:{scope.experiment.id}:{policy_result.decision.value}",
    ]
    if program_id is not None:
        result_refs.append(f"growth-program:{program_id}")
    if handoff_id is not None:
        result_refs.append(f"handoff:{handoff_id}")
    if successor_id is not None:
        result_refs.append(f"product-market-hypothesis:{successor_id}")
    output_hash = canonical_sha256(policy_result)
    request_fingerprint = canonical_sha256(
        {
            "schema_version": GRADUATION_COMMAND_SCHEMA_VERSION,
            "experiment_id": str(scope.experiment.id),
            "operation_key": operation_key,
            "evaluation_snapshot_hash": str(snapshot["content_hash"]),
            "policy_input_hash": policy_result.input_hash,
            "policy_output_hash": output_hash,
            "decision_at": decision_at.astimezone(UTC).isoformat(),
        }
    )
    decision = GraduationDecision(
        id=decision_id,
        organization=scope.experiment.organization,
        execution_mode=scope.experiment.execution_mode,
        correlation_id=scope.experiment.correlation_id,
        simulation=scope.experiment.simulation,
        scenario=scope.experiment.scenario,
        experiment=scope.experiment,
        mandate=scope.mandate,
        mandate_version=scope.mandate.version,
        hypothesis=scope.hypothesis,
        decision=GraduationDecisionType(policy_result.decision.value),
        reason_codes=list(policy_result.reason_codes),
        evidence_summary=projection.evidence_summary,
        business_outcomes=projection.business_outcomes,
        risk_metrics=projection.risk_metrics,
        unit_economics=projection.unit_economics,
        input_versions=projection.input_versions,
        evidence_refs=projection.evidence_refs,
        result_refs=result_refs,
        recommendation_artifact=None,
        decided_by=GraduationDecisionActor.RULE,
        policy_version=policy_result.policy_version,
        policy_input_hash=policy_result.input_hash,
        policy_output_hash=output_hash,
        operation_key=operation_key,
        request_fingerprint=request_fingerprint,
        decision_version=1,
        supersedes=None,
        decision_at=decision_at,
    )
    decision.save(force_insert=True)

    if policy_result.decision == GraduationDecisionKind.REVIEW:
        for campaign in scope.campaigns:
            campaign.status = AutopilotCampaignStatus.PAUSED
            campaign.completed_at = None
            campaign.save(update_fields=["status", "completed_at", "updated_at"])
        scope.experiment.status = MarketExperimentStatus.REVIEW
        statistics = dict(scope.experiment.statistics)
        statistics["graduation_decision"] = {
            "decision_ref": f"graduation-decision:{decision.id}",
            "decision": policy_result.decision.value,
            "policy_output_hash": output_hash,
        }
        scope.experiment.statistics = statistics
        scope.experiment.save(update_fields=["status", "statistics", "updated_at"])
        handoff = Handoff(
            id=handoff_id,
            organization=scope.experiment.organization,
            execution_mode=scope.experiment.execution_mode,
            correlation_id=scope.experiment.correlation_id,
            simulation=scope.experiment.simulation,
            scenario=scope.experiment.scenario,
            subject_type="MARKET_EXPERIMENT",
            subject_id=scope.experiment.id,
            journey=None,
            handoff_type=HandoffType.GRADUATION_REVIEW,
            reason_codes=list(policy_result.reason_codes),
            source_event_id=None,
            priority=100,
            status=HandoffStatus.OPEN,
            opened_at=decision_at,
        )
        handoff.full_clean()
        handoff.save(force_insert=True)
    else:
        scope.hypothesis.status = _terminal_hypothesis_status(policy_result.decision)
        scope.hypothesis.save(update_fields=["status", "updated_at"])
        scope.experiment.status = _terminal_experiment_status(policy_result.decision)
        scope.experiment.completed_at = decision_at
        statistics = dict(scope.experiment.statistics)
        statistics["graduation_decision"] = {
            "decision_ref": f"graduation-decision:{decision.id}",
            "decision": policy_result.decision.value,
            "policy_output_hash": output_hash,
        }
        scope.experiment.statistics = statistics
        scope.experiment.save(update_fields=["status", "completed_at", "statistics", "updated_at"])

        if policy_result.decision == GraduationDecisionKind.PROMOTE:
            capacity_available, program_cap = _program_capacity_and_budget(
                scope,
                committed_spend=Decimal(
                    projection.unit_economics["cumulative_committed_or_reserved"]
                ),
            )
            if not capacity_available:
                _fail(
                    "GRADUATION_PROGRAM_CAPACITY_CHANGED",
                    "Program capacity or budget changed before the atomic insert",
                )
            program = GrowthProgram(
                id=program_id,
                organization=scope.experiment.organization,
                execution_mode=scope.experiment.execution_mode,
                correlation_id=scope.experiment.correlation_id,
                simulation=scope.experiment.simulation,
                scenario=scope.experiment.scenario,
                team=scope.team,
                mandate=scope.mandate,
                mandate_version=scope.mandate.version,
                source_experiment=scope.experiment,
                hypothesis=scope.hypothesis,
                product_snapshot=scope.experiment.product_snapshot,
                runtime_binding=scope.binding,
                activation_epoch=scope.binding.activation_epoch,
                binding_generation=scope.binding.generation,
                version=1,
                validated_playbook=_validated_playbook(
                    scope=scope,
                    decision_id=decision.id,
                    decision_version=decision.decision_version,
                    policy_input_hash=decision.policy_input_hash,
                    policy_output_hash=decision.policy_output_hash,
                    projection=projection,
                ),
                program_budget_cap=program_cap,
                daily_delivery_limit=min(
                    scope.experiment.daily_delivery_limit,
                    scope.mandate.daily_delivery_limit,
                ),
                max_active_campaigns=1,
                revalidation_rules=_revalidation_rules(scope=scope),
                status=GrowthProgramStatus.RAMPING,
                started_at=decision_at,
                last_validated_at=decision_at,
                statistics={
                    "schema_version": "growth-program-statistics.v1",
                    "graduation_decision_ref": f"graduation-decision:{decision.id}",
                    "completed_campaign_count": len(scope.campaigns),
                    "distinct_delivered_account_count": policy_result.delivered_account_count,
                    "qualified_business_outcome_count": policy_result.qualified_outcome_count,
                },
            )
            program.save(force_insert=True)
        elif policy_result.decision == GraduationDecisionKind.ITERATE:
            OpportunityBacklogItem.objects.filter(hypothesis=scope.hypothesis).update(
                priority_reason_codes=["GRADUATION_ITERATION_REQUESTED"],
                blocked_reason_codes=list(policy_result.reason_codes),
                next_review_at=decision_at,
                updated_at=timezone.now(),
            )
        elif policy_result.decision == GraduationDecisionKind.INCONCLUSIVE:
            OpportunityBacklogItem.objects.filter(hypothesis=scope.hypothesis).update(
                blocked_reason_codes=list(policy_result.reason_codes),
                next_review_at=decision_at + timedelta(days=7),
                updated_at=timezone.now(),
            )
        elif policy_result.decision == GraduationDecisionKind.STOP:
            OpportunityBacklogItem.objects.filter(hypothesis=scope.hypothesis).update(
                blocked_reason_codes=list(policy_result.reason_codes),
                next_review_at=None,
                updated_at=timezone.now(),
            )

    return ExperimentGraduationResult(
        experiment_id=scope.experiment.id,
        graduation_decision_id=decision.id,
        decision=policy_result.decision,
        reason_codes=tuple(policy_result.reason_codes),
        growth_program_id=program_id,
        review_handoff_id=handoff_id,
        successor_hypothesis_id=successor_id,
        policy_input_hash=policy_result.input_hash,
        policy_output_hash=output_hash,
        operation_key=operation_key,
        created=True,
    )


@transaction.atomic
def graduate_dry_run_experiment(
    *,
    organization_id: UUID,
    experiment_id: UUID,
    operation_key: str,
    evaluation_at: datetime | None = None,
) -> ExperimentGraduationResult:
    """Freeze and decide as one atomic DRY_RUN application command.

    The two internal savepoint-scoped functions remain independently replayable for
    workflow recovery, while this public entry point never commits an intermediate
    EVALUATING state.
    """

    _prepare_dry_run_experiment_evaluation(
        organization_id=organization_id,
        experiment_id=experiment_id,
        operation_key=operation_key,
        evaluation_at=evaluation_at,
    )
    return _evaluate_dry_run_experiment_graduation(
        organization_id=organization_id,
        experiment_id=experiment_id,
        operation_key=operation_key,
    )
