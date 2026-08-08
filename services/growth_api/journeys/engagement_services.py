"""Deterministic engagement ingestion and one-followup policy services.

Provider events are untrusted inputs.  This module validates their immutable
scope and content hash before applying any Journey state.  Stop-class events
write the per-account latch (and, where required, suppression) in the same
database transaction as the durable event so an old follow-up cannot race a
customer response.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from django.utils import timezone

from providers.contracts import (
    CHANNEL_WEBHOOK_SCHEMA_VERSION_V2,
    PROVIDER_EVENT_SCHEMA_VERSION_V1,
    PROVIDER_EVENT_SCHEMA_VERSION_V2,
    ExecutionMode,
    ProviderEvent,
    ProviderEventType,
    canonical_sha256,
)

from .account_locking import acquire_account_transaction_lock
from .models import (
    AutomationStopLatch,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    ProspectJourney,
    StopReason,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from .services import JourneyApplicationError, _apply_transition_locked, _assert_campaign_fence


class EngagementApplicationError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class FollowupDecision(StrEnum):
    SEND_FOLLOWUP = "SEND_FOLLOWUP"
    WAIT = "WAIT"
    CANCEL = "CANCEL"
    CLOSE = "CLOSE"


class FollowupFinalizeOutcome(StrEnum):
    EXECUTED = "EXECUTED"
    RETRYABLE = "RETRYABLE"
    CANCELLED = "CANCELLED"
    CLOSED = "CLOSED"
    ALREADY_EXECUTED = "ALREADY_EXECUTED"


@dataclass(frozen=True, slots=True)
class EngagementIngestionResult:
    engagement_event_id: UUID
    created: bool
    event_type: str
    journey_status: str
    stop_latch_id: UUID | None
    suppression_id: UUID | None
    handoff_id: UUID | None
    followup_cancelled: bool


@dataclass(frozen=True, slots=True)
class FollowupScheduleResult:
    schedule_id: UUID
    created: bool
    due_at: datetime
    status: str


@dataclass(frozen=True, slots=True)
class FollowupDecisionResult:
    schedule_id: UUID
    decision: FollowupDecision
    status: str
    completed_followups: int
    reason_codes: tuple[str, ...]
    logical_operation_id: str | None = None
    action_version: int | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class FollowupFinalizeResult:
    schedule_id: UUID
    outcome: FollowupFinalizeOutcome
    status: str
    completed_followups: int
    finalized: bool
    retryable: bool
    reason_codes: tuple[str, ...]


_PROVIDER_EVENT_MAP_V1: dict[ProviderEventType, EngagementEventType] = {
    ProviderEventType.PAGE_OPENED: EngagementEventType.PAGE_OPENED,
    ProviderEventType.PRODUCT_VIEWED: EngagementEventType.PRODUCT_VIEWED,
    ProviderEventType.SPEC_VIEWED: EngagementEventType.SPEC_VIEWED,
    ProviderEventType.EVIDENCE_VIEWED: EngagementEventType.EVIDENCE_VIEWED,
    ProviderEventType.CTA_CLICKED: EngagementEventType.CTA_CLICKED,
    ProviderEventType.SAMPLE_REQUESTED: EngagementEventType.SAMPLE_REQUESTED,
    ProviderEventType.INQUIRY_SUBMITTED: EngagementEventType.INQUIRY_SUBMITTED,
    ProviderEventType.PAGE_EXPIRED: EngagementEventType.PAGE_EXPIRED,
    ProviderEventType.DELIVERY_CONFIRMED: EngagementEventType.DELIVERY_DELIVERED,
    ProviderEventType.REPLY_RECEIVED: EngagementEventType.REPLY_RECEIVED,
    ProviderEventType.REJECTION_RECEIVED: EngagementEventType.REJECTED,
    # Provider and persistence vocabularies intentionally differ here.
    ProviderEventType.UNSUBSCRIBE_RECEIVED: EngagementEventType.UNSUBSCRIBED,
    ProviderEventType.COMPLAINT_RECEIVED: EngagementEventType.COMPLAINT_RECEIVED,
}
_PROVIDER_EVENT_MAP_V2: dict[ProviderEventType, EngagementEventType] = {
    **_PROVIDER_EVENT_MAP_V1,
    ProviderEventType.DELIVERY_BOUNCED: EngagementEventType.DELIVERY_BOUNCED,
}
_PROVIDER_EVENT_V2_SCHEMAS = frozenset(
    {
        PROVIDER_EVENT_SCHEMA_VERSION_V2,
        CHANNEL_WEBHOOK_SCHEMA_VERSION_V2,
    }
)

_ENGAGEMENT_EVENTS = frozenset(
    {
        EngagementEventType.PAGE_OPENED,
        EngagementEventType.PRODUCT_VIEWED,
        EngagementEventType.SPEC_VIEWED,
        EngagementEventType.EVIDENCE_VIEWED,
        EngagementEventType.CTA_CLICKED,
    }
)

_STOP_EVENT_RULES: dict[EngagementEventType, tuple[StopReason, HandoffType | None]] = {
    EngagementEventType.REPLY_RECEIVED: (StopReason.REPLY, HandoffType.REPLY),
    EngagementEventType.INQUIRY_SUBMITTED: (StopReason.INQUIRY, HandoffType.INQUIRY),
    EngagementEventType.SAMPLE_REQUESTED: (
        StopReason.SAMPLE_REQUEST,
        HandoffType.SAMPLE_REQUEST,
    ),
    EngagementEventType.REJECTED: (StopReason.REJECTION, None),
    EngagementEventType.UNSUBSCRIBED: (StopReason.UNSUBSCRIBE, None),
    EngagementEventType.COMPLAINT_RECEIVED: (StopReason.COMPLAINT, None),
}

_SUPPRESSION_EVENTS = frozenset(
    {
        EngagementEventType.REJECTED,
        EngagementEventType.UNSUBSCRIBED,
        EngagementEventType.COMPLAINT_RECEIVED,
    }
)

_TERMINAL_OR_MANUAL_STATUSES = frozenset(
    {
        JourneyStatus.HANDOFF,
        JourneyStatus.CONVERTED,
        JourneyStatus.REVIEW,
        JourneyStatus.EXCLUDED,
        JourneyStatus.SUPPRESSED,
        JourneyStatus.DELIVERY_FAILED,
        JourneyStatus.CLOSED_NO_RESPONSE,
        JourneyStatus.CLOSED_NOT_CONVERTED,
        JourneyStatus.DO_NOT_CONTACT,
    }
)


def _fail(reason_code: str, message: str) -> None:
    raise EngagementApplicationError(reason_code, message)


def _provider_event_uuid(
    *, organization_id: UUID, provider_binding_version: str, provider_event_id: str
) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        (
            "showra-growth-provider-event:"
            f"{organization_id}:{provider_binding_version}:{provider_event_id}"
        ),
    )


def _assert_aware(value: datetime, *, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        _fail("DATETIME_MUST_BE_AWARE", f"{field_name} must be timezone-aware")


def _expected_scenario_ref(journey: ProspectJourney) -> str | None:
    return str(journey.scenario_id) if journey.scenario_id else None


def _validate_provider_event_scope(
    *,
    journey: ProspectJourney,
    event: ProviderEvent,
    expected_provider_journey_ref: str | None,
    expected_provider_scenario_ref: str | None,
) -> None:
    expected_mode = ExecutionMode(journey.execution_mode)
    expected_journey_ref = expected_provider_journey_ref or str(journey.id)
    expected_scenario_ref = (
        expected_provider_scenario_ref
        if expected_provider_scenario_ref is not None
        else _expected_scenario_ref(journey)
    )
    if event.execution_mode is not expected_mode or event.simulation != journey.simulation:
        _fail("PROVIDER_EVENT_MODE_MISMATCH", "event mode/simulation does not match Journey")
    if event.scenario_id != expected_scenario_ref:
        _fail("PROVIDER_EVENT_SCENARIO_MISMATCH", "event scenario does not match binding")
    if event.account_key != journey.normalized_account_key:
        _fail("PROVIDER_EVENT_ACCOUNT_MISMATCH", "event account does not match Journey")
    if event.journey_ref != expected_journey_ref:
        _fail("PROVIDER_EVENT_JOURNEY_MISMATCH", "event Journey ref does not match binding")

    expected_hash = canonical_sha256(event.model_dump(mode="json", exclude={"content_hash"}))
    if event.content_hash != expected_hash:
        _fail("PROVIDER_EVENT_HASH_MISMATCH", "event content hash is invalid")


def _active_account_suppression_locked(journey: ProspectJourney) -> SuppressionEntry | None:
    queryset = SuppressionEntry.objects.select_for_update().filter(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        normalized_account_key=journey.normalized_account_key,
        status=SuppressionStatus.ACTIVE,
    )
    if journey.simulation:
        queryset = queryset.filter(scenario_id=journey.scenario_id)
    else:
        queryset = queryset.filter(scenario__isnull=True)
    return queryset.order_by("created_at", "id").first()


def _event_related_records(
    *, journey: ProspectJourney, source_event_id: UUID
) -> tuple[AutomationStopLatch | None, SuppressionEntry | None, Handoff | None]:
    latch = AutomationStopLatch.objects.filter(journey=journey).first()
    suppression = _active_account_suppression_locked(journey)
    handoff = (
        Handoff.objects.filter(
            journey=journey,
            source_event_id=source_event_id,
        )
        .order_by("opened_at", "id")
        .first()
    )
    return latch, suppression, handoff


def _existing_event_result(
    *,
    existing: EngagementEvent,
    journey: ProspectJourney,
    event_type: EngagementEventType,
    event: ProviderEvent,
    payload_schema_version: str,
    payload_ref: str,
    source_event_id: UUID,
) -> EngagementIngestionResult:
    if (
        existing.organization_id != journey.organization_id
        or existing.journey_id != journey.id
        or existing.execution_mode != journey.execution_mode
        or existing.scenario_id != journey.scenario_id
        or existing.simulation != journey.simulation
        or existing.event_type != event_type
        or existing.occurred_at != event.occurred_at
        or existing.payload_schema_version != payload_schema_version
        or existing.payload_ref != payload_ref
        or existing.content_hash != event.content_hash
    ):
        _fail(
            "PROVIDER_EVENT_ID_REUSED",
            "provider event ID already exists with different immutable inputs",
        )
    latch, suppression, handoff = _event_related_records(
        journey=journey,
        source_event_id=source_event_id,
    )
    cancelled_followups = FollowupSchedule.objects.filter(
        journey=journey,
        status=FollowupStatus.CANCELLED,
    )
    followup_cancelled = (
        cancelled_followups.filter(stop_reason__endswith="DELIVERY_BOUNCED").exists()
        if event_type == EngagementEventType.DELIVERY_BOUNCED
        else cancelled_followups.filter(stop_reason=f"CUSTOMER_{event_type}").exists()
    )
    return EngagementIngestionResult(
        engagement_event_id=existing.id,
        created=False,
        event_type=existing.event_type,
        journey_status=journey.status,
        stop_latch_id=latch.id if latch else None,
        suppression_id=suppression.id if suppression else None,
        handoff_id=handoff.id if handoff else journey.handoff_id,
        followup_cancelled=followup_cancelled,
    )


def _create_stop_latch_locked(
    *,
    journey: ProspectJourney,
    source_event_id: UUID,
    stop_reason: StopReason,
    latched_at: datetime,
) -> AutomationStopLatch:
    existing = AutomationStopLatch.objects.filter(journey=journey).first()
    if existing is not None:
        return existing
    return AutomationStopLatch.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        normalized_account_key=journey.normalized_account_key,
        source_event_id=source_event_id,
        reason=stop_reason,
        latched_at=latched_at,
    )


def _create_suppression_locked(
    *,
    journey: ProspectJourney,
    source_event_id: UUID,
    event_type: EngagementEventType,
    channel_scope: str,
) -> SuppressionEntry:
    existing = _active_account_suppression_locked(journey)
    if existing is not None:
        return existing
    return SuppressionEntry.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        normalized_account_key=journey.normalized_account_key,
        channel_scope=channel_scope,
        source_event_id=source_event_id,
        reason_code=f"CUSTOMER_{event_type}",
        permanence=SuppressionPermanence.PERMANENT,
        suppressed_until=None,
        status=SuppressionStatus.ACTIVE,
    )


def _account_journeys_locked(journey: ProspectJourney) -> tuple[ProspectJourney, ...]:
    """Lock every existing Journey for the same account after its advisory lock."""

    queryset = ProspectJourney.objects.select_for_update(of=("self",)).filter(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        simulation=journey.simulation,
        normalized_account_key=journey.normalized_account_key,
    )
    if journey.simulation:
        queryset = queryset.filter(scenario_id=journey.scenario_id)
    else:
        queryset = queryset.filter(scenario__isnull=True)
    return tuple(queryset.order_by("id"))


def _cancel_open_followups_locked(
    *, journeys: tuple[ProspectJourney, ...], stop_reason: str
) -> bool:
    schedules = list(
        FollowupSchedule.objects.select_for_update().filter(
            journey__in=journeys,
            status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE],
        )
    )
    if not schedules:
        return False
    for schedule in schedules:
        in_flight = schedule.status == FollowupStatus.DUE and schedule.stop_reason.startswith(
            "FOLLOWUP_DELIVERY_PENDING"
        )
        schedule.status = FollowupStatus.CANCELLED
        schedule.stop_reason = (
            f"FOLLOWUP_INFLIGHT_CANCELLED:{stop_reason}"[:128] if in_flight else stop_reason
        )
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])
    return True


def _open_sales_handoff_locked(
    *,
    journey: ProspectJourney,
    handoff_type: HandoffType,
    source_event_id: UUID,
    opened_at: datetime,
    evidence: dict,
) -> Handoff:
    sales_types = [
        HandoffType.REPLY,
        HandoffType.INQUIRY,
        HandoffType.SAMPLE_REQUEST,
        HandoffType.SALES_OPPORTUNITY,
    ]
    existing = (
        Handoff.objects.select_for_update()
        .filter(
            journey=journey,
            handoff_type__in=sales_types,
            status__in=[HandoffStatus.OPEN, HandoffStatus.ACCEPTED],
        )
        .order_by("opened_at", "id")
        .first()
    )
    if existing is not None:
        return existing
    priority = 100 if handoff_type in {HandoffType.INQUIRY, HandoffType.SAMPLE_REQUEST} else 90
    return Handoff.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        subject_type="PROSPECT_JOURNEY",
        subject_id=journey.id,
        journey=journey,
        handoff_type=handoff_type,
        reason_codes=[f"CUSTOMER_{handoff_type}"],
        source_event_id=source_event_id,
        priority=priority,
        evidence=evidence,
        recommended_action="HUMAN_FOLLOWUP",
        recommended_action_reason=(
            f"CUSTOMER_{handoff_type}: high-value event requires human takeover"
        ),
        status=HandoffStatus.OPEN,
        opened_at=opened_at,
    )


def _apply_event_state_locked(
    *,
    journey: ProspectJourney,
    event_type: EngagementEventType,
    source_event_id: UUID,
    occurred_at: datetime,
    evidence: dict,
    request_id: str,
) -> Handoff | None:
    current = JourneyStatus(journey.status)
    if event_type == EngagementEventType.DELIVERY_BOUNCED:
        if current == JourneyStatus.SENT:
            _apply_transition_locked(
                journey,
                JourneyStatus.DELIVERY_FAILED,
                reason_code="PROVIDER_DELIVERY_BOUNCED",
                request_id=request_id,
            )
        return None
    if event_type in _ENGAGEMENT_EVENTS:
        if current == JourneyStatus.SENT:
            _apply_transition_locked(
                journey,
                JourneyStatus.ENGAGED,
                reason_code=f"CUSTOMER_{event_type}",
                request_id=request_id,
            )
        return None

    stop_rule = _STOP_EVENT_RULES.get(event_type)
    if stop_rule is None:
        return None
    _stop_reason, handoff_type = stop_rule
    if handoff_type is None:
        # The central state machine permits this from SENT/ENGAGED.  If a late
        # safety event arrives after a terminal/manual state, the latch and
        # suppression still win; no invalid state transition is attempted.
        if current in {JourneyStatus.SENT, JourneyStatus.ENGAGED}:
            _apply_transition_locked(
                journey,
                JourneyStatus.DO_NOT_CONTACT,
                reason_code=f"CUSTOMER_{event_type}",
                request_id=request_id,
            )
        return None

    if current in {JourneyStatus.SENT, JourneyStatus.ENGAGED}:
        handoff = _open_sales_handoff_locked(
            journey=journey,
            handoff_type=handoff_type,
            source_event_id=source_event_id,
            opened_at=occurred_at,
            evidence=evidence,
        )
        _apply_transition_locked(
            journey,
            JourneyStatus.HANDOFF,
            reason_code=f"CUSTOMER_{event_type}",
            request_id=request_id,
        )
        return handoff
    if current == JourneyStatus.HANDOFF:
        return _open_sales_handoff_locked(
            journey=journey,
            handoff_type=handoff_type,
            source_event_id=source_event_id,
            opened_at=occurred_at,
            evidence=evidence,
        )
    return None


@transaction.atomic
def ingest_provider_event(
    *,
    organization_id: UUID,
    journey_id: UUID,
    provider_binding_version: str,
    event: ProviderEvent,
    expected_provider_journey_ref: str | None = None,
    expected_provider_scenario_ref: str | None = None,
    payload_schema_version: str = PROVIDER_EVENT_SCHEMA_VERSION_V1,
    payload_ref: str | None = None,
    channel_scope: str = "ACCOUNT",
    received_at: datetime | None = None,
    request_id: str = "",
    apply_non_stop_state: bool = True,
) -> EngagementIngestionResult:
    """Validate and idempotently apply one ProviderEvent.

    ``expected_provider_*_ref`` are the immutable refs held by the Provider
    binding.  They allow a provider's stable scenario/Journey identifiers to
    differ from Growth's internal UUIDs without weakening scope validation.
    Webhook ingress sets ``apply_non_stop_state=False`` so ordinary events are
    durable inputs only; stop-class safety effects are always applied inline.
    """

    if not provider_binding_version.strip():
        _fail("PROVIDER_BINDING_VERSION_REQUIRED", "provider binding version is required")
    if len(provider_binding_version) > 128:
        _fail("PROVIDER_BINDING_VERSION_INVALID", "provider binding version is too long")
    if not payload_schema_version.strip():
        _fail("PAYLOAD_SCHEMA_VERSION_REQUIRED", "payload schema version is required")
    if len(payload_schema_version) > 64:
        _fail("PAYLOAD_SCHEMA_VERSION_INVALID", "payload schema version is too long")
    if not channel_scope.strip():
        _fail("CHANNEL_SCOPE_REQUIRED", "channel scope is required")
    if len(channel_scope) > 64:
        _fail("CHANNEL_SCOPE_INVALID", "channel scope is too long")
    received = received_at or timezone.now()
    _assert_aware(received, field_name="received_at")

    try:
        seed = ProspectJourney.objects.only(
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "normalized_account_key",
        ).get(id=journey_id, organization_id=organization_id)
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")
    acquire_account_transaction_lock(
        organization_id=seed.organization_id,
        execution_mode=seed.execution_mode,
        simulation=seed.simulation,
        scenario_id=seed.scenario_id,
        normalized_account_key=seed.normalized_account_key,
    )
    journey = (
        ProspectJourney.objects.select_for_update(of=("self",))
        .select_related("scenario")
        .get(id=journey_id, organization_id=organization_id)
    )

    _validate_provider_event_scope(
        journey=journey,
        event=event,
        expected_provider_journey_ref=expected_provider_journey_ref,
        expected_provider_scenario_ref=expected_provider_scenario_ref,
    )
    event_map = (
        _PROVIDER_EVENT_MAP_V2
        if payload_schema_version in _PROVIDER_EVENT_V2_SCHEMAS
        else _PROVIDER_EVENT_MAP_V1
    )
    try:
        event_type = event_map[event.event_type]
    except KeyError:
        _fail("PROVIDER_EVENT_TYPE_UNSUPPORTED", f"unsupported event {event.event_type}")

    durable_payload_ref = payload_ref or (
        f"provider-event://{provider_binding_version}/{event.event_id}/payload"
    )
    if len(durable_payload_ref) > 1024:
        _fail("PAYLOAD_REF_INVALID", "payload ref is too long")
    source_event_id = _provider_event_uuid(
        organization_id=organization_id,
        provider_binding_version=provider_binding_version,
        provider_event_id=event.event_id,
    )
    # Provider events are immutable, and the parent Journey lock above is the
    # serialization point for event application.  Do not request an UPDATE
    # lock that the least-privilege Worker neither needs nor owns.
    existing = EngagementEvent.objects.filter(
        organization_id=organization_id,
        provider_binding_version=provider_binding_version,
        provider_event_id=event.event_id,
    ).first()
    if existing is not None:
        return _existing_event_result(
            existing=existing,
            journey=journey,
            event_type=event_type,
            event=event,
            payload_schema_version=payload_schema_version,
            payload_ref=durable_payload_ref,
            source_event_id=source_event_id,
        )

    stop_rule = _STOP_EVENT_RULES.get(event_type)
    latch = None
    suppression = None
    followup_cancelled = False
    if stop_rule is not None:
        stop_reason, _handoff_type = stop_rule
        latch = _create_stop_latch_locked(
            journey=journey,
            source_event_id=source_event_id,
            stop_reason=stop_reason,
            latched_at=received,
        )
        if event_type in _SUPPRESSION_EVENTS:
            suppression = _create_suppression_locked(
                journey=journey,
                source_event_id=source_event_id,
                event_type=event_type,
                channel_scope=channel_scope,
            )
            stopped_journeys = _account_journeys_locked(journey)
        else:
            stopped_journeys = (journey,)
        followup_cancelled = _cancel_open_followups_locked(
            journeys=stopped_journeys,
            stop_reason=f"CUSTOMER_{event_type}",
        )
    elif event_type == EngagementEventType.DELIVERY_BOUNCED:
        followup_cancelled = _cancel_open_followups_locked(
            journeys=(journey,),
            stop_reason="DELIVERY_BOUNCED",
        )

    engagement = EngagementEvent.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        provider_binding_version=provider_binding_version,
        provider_event_id=event.event_id,
        event_type=event_type,
        occurred_at=event.occurred_at,
        received_at=received,
        payload_schema_version=payload_schema_version,
        payload_ref=durable_payload_ref,
        content_hash=event.content_hash,
    )
    evidence = {
        "event_id": str(event.event_id),
        "event_type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        "received_at": received.isoformat(),
        "payload": event.payload,
        "payload_ref": durable_payload_ref,
        "payload_schema_version": payload_schema_version,
        "content_hash": event.content_hash,
        "provider_binding_version": provider_binding_version,
    }
    handoff = None
    if (
        stop_rule is not None
        or event_type == EngagementEventType.DELIVERY_BOUNCED
        or apply_non_stop_state
    ):
        handoff = _apply_event_state_locked(
            journey=journey,
            event_type=event_type,
            source_event_id=source_event_id,
            occurred_at=event.occurred_at,
            evidence=evidence,
            request_id=request_id,
        )

    current_latest = journey.latest_engagement_event
    if current_latest is None or engagement.occurred_at >= current_latest.occurred_at:
        journey.latest_engagement_event = engagement
    if handoff is not None:
        journey.handoff = handoff
    journey.version += 1
    update_fields = ["latest_engagement_event", "version", "updated_at"]
    if handoff is not None:
        update_fields.append("handoff")
    journey.save(update_fields=update_fields)
    from experiments.clock_services import record_event_clock_checkpoint

    record_event_clock_checkpoint(engagement)

    return EngagementIngestionResult(
        engagement_event_id=engagement.id,
        created=True,
        event_type=event_type,
        journey_status=journey.status,
        stop_latch_id=latch.id if latch else None,
        suppression_id=suppression.id if suppression else None,
        handoff_id=handoff.id if handoff else journey.handoff_id,
        followup_cancelled=followup_cancelled,
    )


@transaction.atomic
def schedule_initial_followup(
    *,
    organization_id: UUID,
    journey_id: UUID,
    due_at: datetime,
    policy_version: str,
    max_followups: int = 1,
    trigger_event_id: UUID | None = None,
) -> FollowupScheduleResult:
    """Schedule the single Slice-3 follow-up after a delivered first message."""

    _assert_aware(due_at, field_name="due_at")
    if not policy_version.strip():
        _fail("FOLLOWUP_POLICY_VERSION_REQUIRED", "policy version is required")
    if max_followups != 1:
        _fail("FOLLOWUP_LIMIT_UNSUPPORTED", "Slice 3 permits exactly one follow-up")
    try:
        seed = ProspectJourney.objects.only(
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "normalized_account_key",
        ).get(id=journey_id, organization_id=organization_id)
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")
    acquire_account_transaction_lock(
        organization_id=seed.organization_id,
        execution_mode=seed.execution_mode,
        simulation=seed.simulation,
        scenario_id=seed.scenario_id,
        normalized_account_key=seed.normalized_account_key,
    )
    try:
        journey = (
            ProspectJourney.objects.select_for_update(of=("self",))
            .select_related(
                "campaign__team",
                "campaign__mandate",
                "campaign__hypothesis",
                "campaign__runtime_binding",
                "campaign__experiment",
                "campaign__growth_program",
                "mandate",
            )
            .get(id=journey_id, organization_id=organization_id)
        )
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")
    if JourneyStatus(journey.status) != JourneyStatus.SENT:
        _fail("FOLLOWUP_JOURNEY_STATE_INVALID", "only a SENT Journey can schedule follow-up")
    if journey.mandate.max_followups < max_followups:
        _fail("FOLLOWUP_NOT_AUTHORIZED", "Mandate does not authorize the follow-up")
    try:
        _assert_campaign_fence(journey.campaign)
    except JourneyApplicationError as exc:
        _fail(exc.reason_code, "campaign fence blocks follow-up scheduling")
    if AutomationStopLatch.objects.filter(journey=journey).exists():
        _fail("JOURNEY_AUTOMATION_STOPPED", "Journey has an active automation stop latch")
    if _active_account_suppression_locked(journey) is not None:
        _fail("ACCOUNT_SUPPRESSED", "account is actively suppressed")
    if (
        trigger_event_id is not None
        and not EngagementEvent.objects.filter(
            id=trigger_event_id,
            journey=journey,
        ).exists()
    ):
        _fail("FOLLOWUP_TRIGGER_EVENT_MISMATCH", "trigger event does not belong to Journey")

    existing = (
        FollowupSchedule.objects.select_for_update()
        .filter(journey=journey)
        .order_by("created_at", "id")
        .first()
    )
    if existing is not None:
        if (
            existing.policy_version != policy_version
            or existing.due_at != due_at
            or existing.max_followups != max_followups
            or existing.trigger_event_id != trigger_event_id
        ):
            _fail(
                "FOLLOWUP_SCHEDULE_REUSED",
                "Journey already has a follow-up schedule with different inputs",
            )
        return FollowupScheduleResult(
            schedule_id=existing.id,
            created=False,
            due_at=existing.due_at,
            status=existing.status,
        )

    schedule = FollowupSchedule.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        policy_version=policy_version,
        due_at=due_at,
        max_followups=max_followups,
        completed_followups=0,
        trigger_event_id=trigger_event_id,
        status=FollowupStatus.SCHEDULED,
    )
    journey.followup_schedule = schedule
    journey.version += 1
    journey.save(update_fields=["followup_schedule", "version", "updated_at"])
    return FollowupScheduleResult(
        schedule_id=schedule.id,
        created=True,
        due_at=schedule.due_at,
        status=schedule.status,
    )


def _followup_result(
    schedule: FollowupSchedule,
    decision: FollowupDecision,
    *reason_codes: str,
    include_delivery_ref: bool = False,
) -> FollowupDecisionResult:
    action_version = schedule.completed_followups + 1 if include_delivery_ref else None
    logical_operation_id = (
        str(uuid5(NAMESPACE_URL, f"showra-growth-followup:{schedule.id}"))
        if include_delivery_ref
        else None
    )
    idempotency_key = (
        f"followup:{schedule.journey_id}:v{action_version}" if include_delivery_ref else None
    )
    return FollowupDecisionResult(
        schedule_id=schedule.id,
        decision=decision,
        status=schedule.status,
        completed_followups=schedule.completed_followups,
        reason_codes=tuple(reason_codes),
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
    )


def _cancel_followup(schedule: FollowupSchedule, *, reason_code: str) -> FollowupDecisionResult:
    if schedule.status in {FollowupStatus.SCHEDULED, FollowupStatus.DUE}:
        in_flight = schedule.status == FollowupStatus.DUE and schedule.stop_reason.startswith(
            "FOLLOWUP_DELIVERY_PENDING"
        )
        schedule.status = FollowupStatus.CANCELLED
        schedule.stop_reason = (
            f"FOLLOWUP_INFLIGHT_CANCELLED:{reason_code}"[:128] if in_flight else reason_code
        )
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])
    return _followup_result(schedule, FollowupDecision.CANCEL, reason_code)


def _get_journey_then_schedule_locked(
    *, organization_id: UUID, schedule_id: UUID
) -> tuple[ProspectJourney, FollowupSchedule]:
    """Use the same Journey→Schedule lock order as stop-event ingestion."""

    try:
        schedule_ref = FollowupSchedule.objects.only("journey_id").get(
            id=schedule_id,
            organization_id=organization_id,
        )
    except FollowupSchedule.DoesNotExist:
        _fail("FOLLOWUP_SCHEDULE_NOT_FOUND", "follow-up schedule was not found")
    try:
        journey_seed = ProspectJourney.objects.only(
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "normalized_account_key",
        ).get(id=schedule_ref.journey_id, organization_id=organization_id)
    except ProspectJourney.DoesNotExist:
        _fail("FOLLOWUP_SCHEDULE_SCOPE_MISMATCH", "follow-up Journey is missing")
    acquire_account_transaction_lock(
        organization_id=journey_seed.organization_id,
        execution_mode=journey_seed.execution_mode,
        simulation=journey_seed.simulation,
        scenario_id=journey_seed.scenario_id,
        normalized_account_key=journey_seed.normalized_account_key,
    )
    journey = (
        ProspectJourney.objects.select_for_update(of=("self",))
        .select_related(
            "campaign__team",
            "campaign__mandate",
            "campaign__hypothesis",
            "campaign__runtime_binding",
            "campaign__experiment",
            "campaign__growth_program",
        )
        .get(id=schedule_ref.journey_id, organization_id=organization_id)
    )
    try:
        schedule = FollowupSchedule.objects.select_for_update().get(
            id=schedule_id,
            journey=journey,
            organization_id=organization_id,
        )
    except FollowupSchedule.DoesNotExist:
        _fail("FOLLOWUP_SCHEDULE_SCOPE_MISMATCH", "follow-up schedule scope changed")
    return journey, schedule


@transaction.atomic
def execute_due_followup_decision(
    *,
    organization_id: UUID,
    schedule_id: UUID,
    decision_at: datetime,
) -> FollowupDecisionResult:
    """Claim at most one follow-up decision; this function never sends.

    ``SEND_FOLLOWUP`` returns a stable logical operation/idempotency tuple for
    the delivery service.  Provider I/O remains outside this service.
    """

    _assert_aware(decision_at, field_name="decision_at")
    journey, schedule = _get_journey_then_schedule_locked(
        organization_id=organization_id,
        schedule_id=schedule_id,
    )

    if schedule.status == FollowupStatus.EXECUTED:
        return _followup_result(
            schedule,
            FollowupDecision.CLOSE,
            "FOLLOWUP_ALREADY_EXECUTED",
        )
    if schedule.status == FollowupStatus.EXPIRED:
        return _followup_result(schedule, FollowupDecision.CLOSE, "FOLLOWUP_EXPIRED")
    if schedule.status == FollowupStatus.CANCELLED:
        return _followup_result(schedule, FollowupDecision.CANCEL, "FOLLOWUP_CANCELLED")
    if schedule.completed_followups >= schedule.max_followups:
        schedule.status = FollowupStatus.EXPIRED
        schedule.stop_reason = "FOLLOWUP_LIMIT_REACHED"
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])
        return _followup_result(
            schedule,
            FollowupDecision.CLOSE,
            "FOLLOWUP_LIMIT_REACHED",
        )

    if AutomationStopLatch.objects.filter(journey=journey).exists():
        return _cancel_followup(schedule, reason_code="AUTOMATION_STOP_LATCH_ACTIVE")
    if _active_account_suppression_locked(journey) is not None:
        return _cancel_followup(schedule, reason_code="ACCOUNT_SUPPRESSED")
    if JourneyStatus(journey.status) in _TERMINAL_OR_MANUAL_STATUSES:
        return _cancel_followup(schedule, reason_code="JOURNEY_NOT_AUTOMATABLE")
    try:
        _assert_campaign_fence(journey.campaign)
    except JourneyApplicationError:
        return _cancel_followup(schedule, reason_code="CAMPAIGN_FENCE_BLOCKED")

    if decision_at < schedule.due_at:
        return _followup_result(schedule, FollowupDecision.WAIT, "FOLLOWUP_NOT_DUE")
    if schedule.status == FollowupStatus.SCHEDULED:
        schedule.status = FollowupStatus.DUE
        schedule.save(update_fields=["status", "updated_at"])

    observed_types = set(
        EngagementEvent.objects.filter(
            journey=journey,
            occurred_at__lte=decision_at,
        ).values_list("event_type", flat=True)
    )
    if EngagementEventType.DELIVERY_BOUNCED in observed_types:
        if JourneyStatus(journey.status) == JourneyStatus.SENT:
            _apply_transition_locked(
                journey,
                JourneyStatus.DELIVERY_FAILED,
                reason_code="PROVIDER_DELIVERY_BOUNCED",
                request_id="",
            )
        return _cancel_followup(schedule, reason_code="DELIVERY_BOUNCED")
    if EngagementEventType.PAGE_EXPIRED in observed_types:
        schedule.status = FollowupStatus.EXPIRED
        schedule.stop_reason = "PAGE_EXPIRED"
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])
        if JourneyStatus(journey.status) in {JourneyStatus.SENT, JourneyStatus.ENGAGED}:
            _apply_transition_locked(
                journey,
                JourneyStatus.CLOSED_NO_RESPONSE,
                reason_code="PAGE_EXPIRED_NO_RESPONSE",
                request_id="",
            )
        return _followup_result(schedule, FollowupDecision.CLOSE, "PAGE_EXPIRED")
    if observed_types.intersection(_ENGAGEMENT_EVENTS):
        # A shallow/deep visit is not permission to increase contact pressure.
        # Keep the due schedule visible so a later, explicitly versioned policy
        # can decide; Slice 3 itself returns WAIT and never auto-sends it.
        return _followup_result(
            schedule,
            FollowupDecision.WAIT,
            "CUSTOMER_ENGAGEMENT_OBSERVED",
        )
    if observed_types.intersection(_STOP_EVENT_RULES):
        # Defense in depth for repaired/imported histories where the latch may
        # not yet have been reconstructed.
        return _cancel_followup(schedule, reason_code="CUSTOMER_STOP_EVENT_OBSERVED")

    schedule.stop_reason = "FOLLOWUP_DELIVERY_PENDING"
    schedule.save(update_fields=["stop_reason", "updated_at"])
    return _followup_result(
        schedule,
        FollowupDecision.SEND_FOLLOWUP,
        "DELIVERED_72H_NO_ENGAGEMENT",
        include_delivery_ref=True,
    )


def _expected_followup_delivery_refs(
    schedule: FollowupSchedule, *, action_version: int
) -> tuple[str, str]:
    logical_operation_id = str(uuid5(NAMESPACE_URL, f"showra-growth-followup:{schedule.id}"))
    idempotency_key = f"followup:{schedule.journey_id}:v{action_version}"
    return logical_operation_id, idempotency_key


def _finalize_result(
    schedule: FollowupSchedule,
    outcome: FollowupFinalizeOutcome,
    *,
    finalized: bool,
    retryable: bool,
    reason_code: str,
) -> FollowupFinalizeResult:
    return FollowupFinalizeResult(
        schedule_id=schedule.id,
        outcome=outcome,
        status=schedule.status,
        completed_followups=schedule.completed_followups,
        finalized=finalized,
        retryable=retryable,
        reason_codes=(reason_code,),
    )


@transaction.atomic
def finalize_followup_delivery(
    *,
    organization_id: UUID,
    schedule_id: UUID,
    logical_operation_id: str,
    action_version: int,
    idempotency_key: str,
    delivered: bool,
    failure_reason: str = "FOLLOWUP_DELIVERY_FAILED_RETRYABLE",
) -> FollowupFinalizeResult:
    """Apply a persisted delivery outcome to a previously claimed follow-up.

    The caller must invoke this only after the delivery application service has
    persisted its idempotent Attempt outcome.  A retryable failure leaves the
    schedule ``DUE`` so replay returns the exact same operation and key.  A
    successful receipt is idempotent and is the only path that increments the
    completed count.
    """

    if not isinstance(delivered, bool):
        _fail("FOLLOWUP_DELIVERY_RESULT_INVALID", "delivered must be boolean")
    if action_version < 1:
        _fail("FOLLOWUP_ACTION_VERSION_INVALID", "action version must be positive")
    if not failure_reason.strip() or len(failure_reason) > 128:
        _fail("FOLLOWUP_FAILURE_REASON_INVALID", "failure reason is invalid")

    _journey, schedule = _get_journey_then_schedule_locked(
        organization_id=organization_id,
        schedule_id=schedule_id,
    )
    expected_operation_id, expected_idempotency_key = _expected_followup_delivery_refs(
        schedule,
        action_version=action_version,
    )
    if logical_operation_id != expected_operation_id or idempotency_key != expected_idempotency_key:
        _fail(
            "FOLLOWUP_DELIVERY_FENCE_MISMATCH",
            "delivery outcome does not match the claimed follow-up operation",
        )

    if schedule.status == FollowupStatus.EXECUTED:
        if schedule.completed_followups != action_version:
            _fail(
                "FOLLOWUP_ACTION_VERSION_CONFLICT",
                "executed follow-up has a different action version",
            )
        return _finalize_result(
            schedule,
            FollowupFinalizeOutcome.ALREADY_EXECUTED,
            finalized=False,
            retryable=False,
            reason_code="FOLLOWUP_ALREADY_EXECUTED",
        )
    if action_version != schedule.completed_followups + 1:
        _fail(
            "FOLLOWUP_ACTION_VERSION_CONFLICT",
            "delivery outcome is not the next follow-up action",
        )
    if schedule.status == FollowupStatus.SCHEDULED:
        _fail("FOLLOWUP_NOT_CLAIMED", "follow-up must be DUE before finalization")
    if schedule.status == FollowupStatus.DUE and not schedule.stop_reason.startswith(
        "FOLLOWUP_DELIVERY_PENDING"
    ):
        _fail(
            "FOLLOWUP_NOT_CLAIMED",
            "DUE schedule has no persisted delivery-decision claim",
        )

    if delivered:
        if schedule.status == FollowupStatus.EXPIRED:
            _fail("FOLLOWUP_EXPIRED", "an expired unclaimed follow-up cannot be delivered")
        if schedule.status == FollowupStatus.CANCELLED and not schedule.stop_reason.startswith(
            "FOLLOWUP_INFLIGHT_CANCELLED"
        ):
            _fail(
                "FOLLOWUP_NOT_CLAIMED",
                "cancelled schedule had no in-flight delivery claim",
            )
        receipt = (
            DeliveryAttempt.objects.select_for_update()
            .filter(
                journey=schedule.journey,
                logical_operation_id=logical_operation_id,
                action_version=action_version,
                status=DeliveryAttemptStatus.DELIVERED,
            )
            .first()
        )
        if (
            receipt is None
            or receipt.completed_at is None
            or not receipt.provider_delivery_ref
            or not receipt.provider_receipt_ref
            or not receipt.provider_receipt_hash
        ):
            _fail(
                "FOLLOWUP_DELIVERY_RECEIPT_MISSING",
                "successful follow-up finalization requires a persisted signed delivery receipt",
            )
        # A stop event may cancel the schedule while a previously SUBMITTED
        # DeliveryAttempt is in flight.  Its eventual success remains factual;
        # the stop latch still prevents every later action.
        schedule.completed_followups = action_version
        schedule.status = FollowupStatus.EXECUTED
        schedule.stop_reason = "FOLLOWUP_DELIVERED"
        schedule.save(
            update_fields=[
                "completed_followups",
                "status",
                "stop_reason",
                "updated_at",
            ]
        )
        from experiments.clock_services import record_followup_clock_checkpoint

        record_followup_clock_checkpoint(schedule)
        return _finalize_result(
            schedule,
            FollowupFinalizeOutcome.EXECUTED,
            finalized=True,
            retryable=False,
            reason_code="FOLLOWUP_DELIVERY_CONFIRMED",
        )

    if schedule.status == FollowupStatus.DUE:
        schedule.stop_reason = f"FOLLOWUP_DELIVERY_PENDING:{failure_reason}"[:128]
        schedule.save(update_fields=["stop_reason", "updated_at"])
        return _finalize_result(
            schedule,
            FollowupFinalizeOutcome.RETRYABLE,
            finalized=False,
            retryable=True,
            reason_code=failure_reason,
        )
    if schedule.status == FollowupStatus.CANCELLED:
        return _finalize_result(
            schedule,
            FollowupFinalizeOutcome.CANCELLED,
            finalized=False,
            retryable=False,
            reason_code="FOLLOWUP_CANCELLED",
        )
    return _finalize_result(
        schedule,
        FollowupFinalizeOutcome.CLOSED,
        finalized=False,
        retryable=False,
        reason_code="FOLLOWUP_CLOSED",
    )
