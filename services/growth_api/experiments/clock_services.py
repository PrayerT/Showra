"""Immutable OFFLINE_REPLAY logical-clock receipts.

Business time advances only when a deterministic source transition persists one
of these receipts in the same transaction.  Host wall time is never consulted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction

from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    FollowupSchedule,
    FollowupStatus,
)
from portfolio.contracts import canonical_sha256
from portfolio.models import ScenarioExecutionProfile, SimulationScenarioStatus
from portfolio.scan_services import (
    SCENARIO_MANIFEST_REF,
    SINTERA_BASE_MANIFEST_HASH,
    SINTERA_JOURNEY_TIMELINE_REF,
)
from providers.contracts import (
    DeliveryResult,
    DeliveryStatusCode,
)
from providers.contracts import (
    canonical_sha256 as provider_canonical_sha256,
)
from providers.simulation import (
    DEFAULT_SIMULATION_SCENARIO_ID,
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
    build_default_simulation_fixture,
)
from teams.models import ExecutionMode

from .models import (
    MarketExperiment,
    SimulationClockCheckpoint,
    SimulationClockCheckpointKind,
)

CLOCK_CHECKPOINT_SCHEMA_VERSION = "simulation-clock-checkpoint-receipt.v1"
CLOCK_CONTRACT_VERSION = "simulation-clock-contract.v1"
LEGACY_PORTFOLIO_FIXTURE_VERSION = "sintera_slice2_v1"
LEGACY_PORTFOLIO_MANIFEST_HASH = SINTERA_BASE_MANIFEST_HASH
LEGACY_TIMELINE_REF = SINTERA_JOURNEY_TIMELINE_REF


class SimulationClockError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ClockSourceProjection:
    checkpoint_kind: str
    checkpoint_at: datetime
    source_ref: str
    source_state: str
    source_receipt_ref: str
    source_hash: str


@dataclass(frozen=True, slots=True)
class ClockReceiptResult:
    checkpoint_id: UUID
    content_hash: str
    checkpoint_at: datetime
    created: bool


@dataclass(frozen=True, slots=True)
class ClockReconciliationResult:
    experiment_id: UUID
    receipt_count: int
    backfilled_delivery_hash_count: int
    latest_checkpoint_at: datetime


def _fail(reason_code: str, message: str) -> None:
    raise SimulationClockError(reason_code, message)


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        _fail("SIMULATION_CLOCK_TIME_INVALID", "clock source time must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def reconstruct_legacy_simulation_delivery_receipt_hash(
    attempt: DeliveryAttempt,
) -> str:
    """Recover only the exact deterministic v1 Simulation Provider receipt.

    Slice 3 histories created before ``provider_receipt_hash`` existed retained
    every field of the zero-side-effect ``DeliveryResult`` except its canonical
    hash.  This function refuses LIVE, arbitrary providers, incomplete refs, or
    any receipt whose delivery/receipt suffixes do not prove the same result.
    """

    expected_binding = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    delivery_prefix = "sim-delivery-"
    receipt_prefix = "sim-receipt-"
    if (
        attempt.execution_mode != ExecutionMode.DRY_RUN
        or not attempt.simulation
        or attempt.status != DeliveryAttemptStatus.DELIVERED
        or attempt.provider_binding_version != expected_binding
        or not attempt.prepared_delivery_ref.startswith("sim-prepared-")
        or not attempt.provider_delivery_ref.startswith(delivery_prefix)
        or not attempt.provider_receipt_ref.startswith(receipt_prefix)
        or attempt.provider_delivery_ref.removeprefix(delivery_prefix)
        != attempt.provider_receipt_ref.removeprefix(receipt_prefix)
        or attempt.completed_at is None
    ):
        _fail(
            "SIMULATION_CLOCK_LEGACY_DELIVERY_UNVERIFIABLE",
            "legacy delivery cannot be reconstructed from the exact Simulation receipt",
        )
    experiment = attempt.journey.campaign.experiment
    timeline_contract = _timeline_contract(experiment)
    if timeline_contract["legacy_compatibility_profile"] is None:
        _fail(
            "SIMULATION_CLOCK_LEGACY_DELIVERY_UNVERIFIABLE",
            "delivery is not part of the frozen Slice 3 compatibility profile",
        )
    # PostgreSQL normalizes the provider timestamp to UTC, while the frozen
    # Slice 3 provider hashed its equivalent +08:00 representation.  Restore
    # that representation from the immutable fixture before hashing; never
    # infer an offset from host settings.
    fixture_timezone = build_default_simulation_fixture().origin.tzinfo
    if fixture_timezone is None:  # pragma: no cover - immutable fixture invariant
        _fail(
            "SIMULATION_CLOCK_LEGACY_DELIVERY_UNVERIFIABLE",
            "frozen Simulation fixture has no timezone",
        )
    values = {
        "delivery_id": attempt.provider_delivery_ref,
        "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
        "prepared_delivery_id": attempt.prepared_delivery_ref,
        "provider_receipt_ref": attempt.provider_receipt_ref,
        "status": DeliveryStatusCode.DELIVERED,
        "accepted_at": attempt.completed_at.astimezone(fixture_timezone),
        "simulation": True,
        "customer_side_effect_count": 0,
    }
    content_hash = provider_canonical_sha256(values)
    DeliveryResult(**values, content_hash=content_hash)
    return content_hash


def _timeline_contract(experiment: MarketExperiment) -> dict[str, Any]:
    scenario = experiment.scenario
    if scenario is None:
        _fail("SIMULATION_CLOCK_SCENARIO_MISSING", "experiment has no Scenario")
    if (
        experiment.execution_mode != ExecutionMode.DRY_RUN
        or not experiment.simulation
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
    ):
        _fail(
            "SIMULATION_CLOCK_SCOPE_INVALID",
            "clock receipts require an ACTIVE DRY_RUN OFFLINE_REPLAY Scenario",
        )
    versions = scenario.provider_fixture_versions
    if not isinstance(versions, dict) or not versions:
        _fail("SIMULATION_CLOCK_TIMELINE_UNPINNED", "Scenario fixture versions are missing")

    # Slice 2's immutable Scenario predates the Journey provider timeline fields.
    # Preserve only that exact frozen profile; every other empty timeline fails.
    legacy = (
        scenario.version == 1
        and scenario.portfolio_manifest_ref == SCENARIO_MANIFEST_REF
        and scenario.portfolio_manifest_hash == LEGACY_PORTFOLIO_MANIFEST_HASH
        and scenario.event_timeline_ref == ""
        and versions == {"catalog": LEGACY_PORTFOLIO_FIXTURE_VERSION}
    )
    if legacy:
        timeline_ref = LEGACY_TIMELINE_REF
        provider_scenario_ref = DEFAULT_SIMULATION_SCENARIO_ID
        compatibility_profile = {
            "clock": CLOCK_CONTRACT_VERSION,
            "channel": f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
            "event": f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
            "page": f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
            "provider_scenario_ref": provider_scenario_ref,
        }
    else:
        expected_clock = versions.get("clock")
        expected_event = versions.get("event")
        expected_channel = versions.get("channel")
        expected_page = versions.get("page")
        provider_scenario_ref = versions.get("provider_scenario_ref")
        if (
            not scenario.event_timeline_ref
            or expected_clock != CLOCK_CONTRACT_VERSION
            or expected_event != f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
            or expected_channel != f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
            or expected_page != f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
            or not isinstance(provider_scenario_ref, str)
            or not provider_scenario_ref.strip()
        ):
            _fail(
                "SIMULATION_CLOCK_TIMELINE_UNPINNED",
                "Scenario does not pin the supported clock/event/channel timeline",
            )
        timeline_ref = scenario.event_timeline_ref
        compatibility_profile = None

    document = {
        "schema_version": CLOCK_CONTRACT_VERSION,
        "scenario_ref": f"simulation-scenario:{scenario.id}:v{scenario.version}",
        "scenario_content_hash": scenario.content_hash,
        "scenario_clock_origin": _iso(scenario.clock_origin),
        "event_timeline_ref": scenario.event_timeline_ref,
        "timeline_ref": timeline_ref,
        "provider_fixture_versions": versions,
        "provider_scenario_ref": provider_scenario_ref,
        "legacy_compatibility_profile": compatibility_profile,
    }
    document["content_hash"] = canonical_sha256(document)
    return document


def _offset_seconds(experiment: MarketExperiment, checkpoint_at: datetime) -> int:
    scenario = experiment.scenario
    if scenario is None:
        _fail("SIMULATION_CLOCK_SCENARIO_MISSING", "experiment has no Scenario")
    delta = checkpoint_at - scenario.clock_origin
    if delta.total_seconds() < 0 or delta.microseconds:
        _fail(
            "SIMULATION_CLOCK_OFFSET_INVALID",
            "checkpoint must be a non-negative whole-second Scenario instant",
        )
    return int(delta.total_seconds())


def project_delivery_checkpoint(
    attempt: DeliveryAttempt,
    *,
    expected_provider_scenario_ref: str,
) -> ClockSourceProjection:
    if attempt.status in {DeliveryAttemptStatus.DELIVERED, DeliveryAttemptStatus.SENT}:
        checkpoint_at = attempt.completed_at
    elif attempt.status in {DeliveryAttemptStatus.SUBMITTED, DeliveryAttemptStatus.UNKNOWN}:
        checkpoint_at = attempt.submitted_at
    else:
        _fail("SIMULATION_CLOCK_DELIVERY_STATE_INVALID", "delivery has no clock-bearing state")
    if checkpoint_at is None:
        _fail("SIMULATION_CLOCK_DELIVERY_TIME_MISSING", "delivery checkpoint time is missing")
    if not attempt.authorization_fence:
        _fail("SIMULATION_CLOCK_DELIVERY_FENCE_MISSING", "delivery authorization fence is missing")
    if attempt.status in {DeliveryAttemptStatus.DELIVERED, DeliveryAttemptStatus.SENT} and (
        not attempt.provider_delivery_ref
        or not attempt.provider_receipt_ref
        or not attempt.provider_receipt_hash
    ):
        _fail("SIMULATION_CLOCK_DELIVERY_RECEIPT_MISSING", "provider delivery receipt is missing")
    endpoint = attempt.channel_endpoint
    expected_binding = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    if (
        attempt.provider_binding_version != expected_binding
        or endpoint.provider_binding_version != expected_binding
        or endpoint.provider_scenario_ref != expected_provider_scenario_ref
    ):
        _fail("SIMULATION_CLOCK_PROVIDER_MISMATCH", "delivery provider timeline is not pinned")
    document = {
        "schema_version": "simulation-clock-delivery-source.v1",
        "attempt_id": str(attempt.id),
        "journey_id": str(attempt.journey_id),
        "campaign_id": str(attempt.journey.campaign_id),
        "logical_operation_id": str(attempt.logical_operation_id),
        "action_version": attempt.action_version,
        "status": attempt.status,
        "prepared_at": _iso(attempt.prepared_at),
        "submitted_at": _iso(attempt.submitted_at) if attempt.submitted_at else None,
        "completed_at": _iso(attempt.completed_at) if attempt.completed_at else None,
        "authorization_fence": attempt.authorization_fence,
        "prepared_delivery_ref": attempt.prepared_delivery_ref,
        "provider_binding_version": attempt.provider_binding_version,
        "provider_delivery_ref": attempt.provider_delivery_ref,
        "provider_receipt_ref": attempt.provider_receipt_ref,
        "provider_receipt_hash": attempt.provider_receipt_hash,
        "endpoint_content_hash": endpoint.content_hash,
        "provider_scenario_ref": endpoint.provider_scenario_ref,
    }
    return ClockSourceProjection(
        checkpoint_kind=SimulationClockCheckpointKind.DELIVERY,
        checkpoint_at=checkpoint_at,
        source_ref=f"delivery-attempt:{attempt.id}",
        source_state=attempt.status,
        source_receipt_ref=attempt.provider_receipt_ref or attempt.authorization_fence,
        source_hash=canonical_sha256(document),
    )


def project_event_checkpoint(event: EngagementEvent) -> ClockSourceProjection:
    # Provider events can enter the same logical timeline in two ways:
    # polling the frozen EventProvider, or a signed webhook from the frozen
    # Showra-page/channel provider.  Admit only those exact built-in bindings;
    # an arbitrary value that merely claims to be a simulation provider must
    # never be able to advance OFFLINE_REPLAY business time.
    event_provider_prefix = f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}:"
    webhook_provider_bindings = {
        f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
        f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
    }
    if (
        event.provider_binding_version not in webhook_provider_bindings
        and not event.provider_binding_version.startswith(event_provider_prefix)
    ):
        _fail("SIMULATION_CLOCK_PROVIDER_MISMATCH", "event provider timeline is not pinned")
    # received_at is audit/ingress time only.  It is covered by the source hash,
    # but can never advance OFFLINE_REPLAY business time.
    document = {
        "schema_version": "simulation-clock-event-source.v1",
        "event_id": str(event.id),
        "journey_id": str(event.journey_id),
        "campaign_id": str(event.journey.campaign_id),
        "provider_binding_version": event.provider_binding_version,
        "provider_event_id": event.provider_event_id,
        "event_type": event.event_type,
        "occurred_at": _iso(event.occurred_at),
        "received_at": _iso(event.received_at),
        "payload_schema_version": event.payload_schema_version,
        "payload_ref": event.payload_ref,
        "provider_content_hash": event.content_hash,
    }
    return ClockSourceProjection(
        checkpoint_kind=SimulationClockCheckpointKind.ENGAGEMENT_EVENT,
        checkpoint_at=event.occurred_at,
        source_ref=f"engagement-event:{event.id}",
        source_state=event.event_type,
        source_receipt_ref=(
            f"provider-event:{event.provider_binding_version}:{event.provider_event_id}"
        ),
        source_hash=canonical_sha256(document),
    )


def project_followup_checkpoint(
    schedule: FollowupSchedule,
    *,
    expected_provider_scenario_ref: str,
) -> ClockSourceProjection:
    if schedule.status != FollowupStatus.EXECUTED or schedule.completed_followups < 1:
        _fail("SIMULATION_CLOCK_FOLLOWUP_STATE_INVALID", "follow-up is not executed")
    operation_id = uuid5(NAMESPACE_URL, f"showra-growth-followup:{schedule.id}")
    try:
        attempt = DeliveryAttempt.objects.select_related("journey", "channel_endpoint").get(
            journey=schedule.journey,
            logical_operation_id=operation_id,
            action_version=schedule.completed_followups,
            status=DeliveryAttemptStatus.DELIVERED,
        )
    except DeliveryAttempt.DoesNotExist:
        _fail(
            "SIMULATION_CLOCK_FOLLOWUP_RECEIPT_MISSING",
            "executed follow-up has no matching delivered Attempt",
        )
    delivery = project_delivery_checkpoint(
        attempt,
        expected_provider_scenario_ref=expected_provider_scenario_ref,
    )
    document = {
        "schema_version": "simulation-clock-followup-source.v1",
        "schedule_id": str(schedule.id),
        "journey_id": str(schedule.journey_id),
        "policy_version": schedule.policy_version,
        "due_at": _iso(schedule.due_at),
        "status": schedule.status,
        "completed_followups": schedule.completed_followups,
        "stop_reason": schedule.stop_reason,
        "delivery_source_hash": delivery.source_hash,
        "provider_receipt_ref": delivery.source_receipt_ref,
    }
    return ClockSourceProjection(
        checkpoint_kind=SimulationClockCheckpointKind.FOLLOWUP_TIMER,
        checkpoint_at=schedule.due_at,
        source_ref=f"followup-schedule:{schedule.id}",
        source_state=schedule.status,
        source_receipt_ref=delivery.source_receipt_ref,
        source_hash=canonical_sha256(document),
    )


def project_deadline_checkpoint(experiment: MarketExperiment) -> ClockSourceProjection:
    document = {
        "schema_version": "simulation-clock-deadline-source.v1",
        "experiment_id": str(experiment.id),
        "experiment_version": experiment.version,
        "evaluation_due_at": _iso(experiment.evaluation_due_at),
        "request_fingerprint": experiment.request_fingerprint,
        "scenario_id": str(experiment.scenario_id),
        "scenario_content_hash": experiment.scenario.content_hash,
    }
    return ClockSourceProjection(
        checkpoint_kind=SimulationClockCheckpointKind.EVALUATION_DEADLINE,
        checkpoint_at=experiment.evaluation_due_at,
        source_ref=f"market-experiment:{experiment.id}:evaluation-deadline",
        source_state="FIRED",
        source_receipt_ref=f"simulation-clock-advance:{experiment.id}:evaluation-deadline:v1",
        source_hash=canonical_sha256(document),
    )


def _experiment_for_campaign(campaign_id: UUID) -> MarketExperiment | None:
    return (
        MarketExperiment.objects.select_related("scenario")
        .filter(campaigns__id=campaign_id)
        .first()
    )


@transaction.atomic
def persist_clock_checkpoint(
    *,
    experiment: MarketExperiment,
    projection: ClockSourceProjection,
) -> ClockReceiptResult:
    # Source services already own their Attempt/Journey/Schedule serialization
    # row.  Do not reverse graduation's binding→experiment→source lock order by
    # taking an Experiment UPDATE lock here.
    locked = MarketExperiment.objects.select_related("scenario").get(id=experiment.id)
    timeline = _timeline_contract(locked)
    offset = _offset_seconds(locked, projection.checkpoint_at)
    existing = (
        SimulationClockCheckpoint.objects.filter(
            experiment=locked,
            source_ref=projection.source_ref,
            source_hash=projection.source_hash,
        )
        .order_by("checkpoint_version")
        .first()
    )
    if existing is not None:
        return ClockReceiptResult(
            checkpoint_id=existing.id,
            content_hash=existing.content_hash,
            checkpoint_at=existing.checkpoint_at,
            created=False,
        )
    version = (
        SimulationClockCheckpoint.objects.filter(
            experiment=locked,
            source_ref=projection.source_ref,
        ).count()
        + 1
    )
    checkpoint = SimulationClockCheckpoint(
        organization=locked.organization,
        execution_mode=locked.execution_mode,
        correlation_id=locked.correlation_id,
        simulation=locked.simulation,
        scenario=locked.scenario,
        experiment=locked,
        checkpoint_kind=projection.checkpoint_kind,
        checkpoint_at=projection.checkpoint_at,
        business_offset_seconds=offset,
        source_ref=projection.source_ref,
        source_state=projection.source_state,
        source_receipt_ref=projection.source_receipt_ref,
        source_hash=projection.source_hash,
        timeline_ref=timeline["timeline_ref"],
        timeline_content_hash=timeline["content_hash"],
        scenario_version=locked.scenario.version,
        scenario_content_hash=locked.scenario.content_hash,
        provider_fixture_versions=locked.scenario.provider_fixture_versions,
        checkpoint_version=version,
        content_hash="",
    )
    checkpoint.save(force_insert=True)
    return ClockReceiptResult(
        checkpoint_id=checkpoint.id,
        content_hash=checkpoint.content_hash,
        checkpoint_at=checkpoint.checkpoint_at,
        created=True,
    )


def record_delivery_clock_checkpoint(attempt: DeliveryAttempt) -> ClockReceiptResult | None:
    experiment = _experiment_for_campaign(attempt.journey.campaign_id)
    if experiment is None or experiment.execution_mode != ExecutionMode.DRY_RUN:
        # LIVE/SANDBOX deliveries carry their own real or frozen timestamps;
        # the simulation clock is a DRY_RUN offline-replay ledger only.
        return None
    timeline = _timeline_contract(experiment)
    return persist_clock_checkpoint(
        experiment=experiment,
        projection=project_delivery_checkpoint(
            attempt,
            expected_provider_scenario_ref=timeline["provider_scenario_ref"],
        ),
    )


def record_event_clock_checkpoint(event: EngagementEvent) -> ClockReceiptResult | None:
    experiment = _experiment_for_campaign(event.journey.campaign_id)
    if experiment is None or experiment.execution_mode != ExecutionMode.DRY_RUN:
        return None
    return persist_clock_checkpoint(
        experiment=experiment,
        projection=project_event_checkpoint(event),
    )


def record_followup_clock_checkpoint(schedule: FollowupSchedule) -> ClockReceiptResult | None:
    experiment = _experiment_for_campaign(schedule.journey.campaign_id)
    if experiment is None or experiment.execution_mode != ExecutionMode.DRY_RUN:
        return None
    timeline = _timeline_contract(experiment)
    return persist_clock_checkpoint(
        experiment=experiment,
        projection=project_followup_checkpoint(
            schedule,
            expected_provider_scenario_ref=timeline["provider_scenario_ref"],
        ),
    )


@transaction.atomic
def record_evaluation_deadline_clock_checkpoint(
    *, organization_id: UUID, experiment_id: UUID
) -> ClockReceiptResult:
    try:
        experiment = (
            MarketExperiment.objects.select_for_update(of=("self",))
            .select_related("scenario")
            .get(id=experiment_id, organization_id=organization_id)
        )
    except MarketExperiment.DoesNotExist:
        _fail("SIMULATION_CLOCK_EXPERIMENT_NOT_FOUND", "experiment was not found")
    return persist_clock_checkpoint(
        experiment=experiment,
        projection=project_deadline_checkpoint(experiment),
    )


@transaction.atomic
def reconcile_legacy_dry_run_clock_checkpoints(
    *,
    organization_id: UUID,
    experiment_id: UUID,
) -> ClockReconciliationResult:
    """Materialize missing clock receipts from an already-persisted v1 ledger.

    This is a narrow DRY_RUN/OFFLINE_REPLAY upgrade path.  It never invents a
    business time: every checkpoint is projected from an immutable delivery,
    event, or executed follow-up row.  The one legacy hash backfill is accepted
    only when the complete deterministic Simulation ``DeliveryResult`` can be
    reconstructed byte-for-byte from persisted refs and timestamps.
    """

    try:
        experiment = (
            MarketExperiment.objects.select_for_update(of=("self",))
            .select_related("scenario")
            .get(id=experiment_id, organization_id=organization_id)
        )
    except MarketExperiment.DoesNotExist:
        _fail("SIMULATION_CLOCK_EXPERIMENT_NOT_FOUND", "experiment was not found")
    if (
        experiment.execution_mode != ExecutionMode.DRY_RUN
        or not experiment.simulation
        or experiment.scenario is None
        or experiment.scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
    ):
        _fail(
            "SIMULATION_CLOCK_RECONCILIATION_SCOPE_INVALID",
            "legacy clock reconciliation is limited to DRY_RUN/OFFLINE_REPLAY",
        )

    receipts: list[ClockReceiptResult] = []
    backfilled = 0
    attempts = tuple(
        DeliveryAttempt.objects.select_for_update()
        .select_related("journey", "channel_endpoint")
        .filter(journey__campaign__experiment=experiment)
        .order_by("id")
    )
    for attempt in attempts:
        if attempt.status not in {
            DeliveryAttemptStatus.SUBMITTED,
            DeliveryAttemptStatus.UNKNOWN,
            DeliveryAttemptStatus.SENT,
            DeliveryAttemptStatus.DELIVERED,
        }:
            continue
        if not attempt.provider_receipt_hash:
            attempt.provider_receipt_hash = reconstruct_legacy_simulation_delivery_receipt_hash(
                attempt
            )
            attempt.save(update_fields=["provider_receipt_hash", "updated_at"])
            backfilled += 1
        receipt = record_delivery_clock_checkpoint(attempt)
        if receipt is not None:
            receipts.append(receipt)

    # EngagementEvent is append-only and the mode Worker intentionally has no
    # UPDATE grant for it.  A row lock cannot prevent a new event phantom in
    # any case; the Experiment aggregate lock above is the reconciliation
    # fence, while each projected event is verified by its immutable hash.
    events = tuple(
        EngagementEvent.objects.select_related("journey")
        .filter(journey__campaign__experiment=experiment)
        .order_by("id")
    )
    for event in events:
        receipt = record_event_clock_checkpoint(event)
        if receipt is not None:
            receipts.append(receipt)

    schedules = tuple(
        FollowupSchedule.objects.select_for_update()
        .select_related("journey")
        .filter(
            journey__campaign__experiment=experiment,
            status=FollowupStatus.EXECUTED,
        )
        .order_by("id")
    )
    for schedule in schedules:
        receipt = record_followup_clock_checkpoint(schedule)
        if receipt is not None:
            receipts.append(receipt)

    if not receipts:
        _fail(
            "SIMULATION_CLOCK_RECONCILIATION_EMPTY",
            "persisted Experiment has no verifiable clock-bearing source",
        )
    return ClockReconciliationResult(
        experiment_id=experiment.id,
        receipt_count=len(receipts),
        backfilled_delivery_hash_count=backfilled,
        latest_checkpoint_at=max(receipt.checkpoint_at for receipt in receipts),
    )


def timeline_contract_for_experiment(experiment: MarketExperiment) -> dict[str, Any]:
    """Expose the exact canonical contract used by graduation reconciliation."""

    return _timeline_contract(experiment)
