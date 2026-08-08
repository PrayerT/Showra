"""Transactional, idempotent delivery claim and recovery services.

``DeliveryAttempt(PREPARED)`` is the durable intent.  The only point at which a
new outbound operation becomes eligible for a provider call is the atomic
``PREPARED -> SUBMITTED`` claim below.  Provider I/O is deliberately outside
the database transaction; retries reuse the same prepared object and
idempotency key, while a known provider delivery is reconciled by polling only.

DRY_RUN admits only a no-network ``SIMULATION_LEDGER`` provider.  LIVE admits
a shadow-allowed real provider, but the client's in-product Campaign
authorization is re-verified inside the claim transaction; without an ACTIVE
authorization LIVE submission fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import IntegrityError, connection, transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.models import (
    ProductMarketHypothesisStatus,
    ProductSnapshot,
    SimulationScenarioStatus,
)
from portfolio.services import (
    CurrentProductSnapshotUnavailable,
    require_current_product_snapshot,
)
from providers.contracts import (
    DeliveryCapability,
    DeliveryContent,
    DeliveryResult,
    DeliveryStatusCode,
    DeliveryStatusResult,
    JourneyDeliveryContext,
    PreparedDelivery,
    TargetAccount,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.registry import ProviderRegistry, ProviderRegistryError
from team_runtime.models import (
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

from .account_locking import acquire_account_transaction_lock
from .campaign_authorization_services import (
    AUTHORIZATION_SCHEMA_VERSION as CAMPAIGN_AUTHORIZATION_SCHEMA_VERSION,
)
from .models import (
    AutomationStopLatch,
    BudgetReservation,
    CampaignAuthorizationStatus,
    CampaignDeliveryAuthorization,
    ChannelEndpoint,
    ChannelEndpointStatus,
    ContactKind,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    DeliveryReadiness,
    FollowupSchedule,
    FollowupStatus,
    FrequencyReservation,
    GateOutcome,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PageStatus,
    PersonalizedPageVersion,
    PolicyDecision,
    PolicyDecisionRecord,
    PolicyRecordStatus,
    ProspectJourney,
    ReservationStatus,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from .preparation_services import CLAIM_AUDIT_PASS_REASON_CODES, CLAIM_AUDIT_VERSION
from .services import _apply_transition_locked


class DeliveryApplicationError(ValueError):
    """A deterministic delivery gate rejected an operation."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class DeliveryAttemptResult:
    attempt_id: UUID
    logical_operation_id: UUID
    status: str
    created: bool
    attempt_count: int
    authorization_fence: str
    prepared_delivery_ref: str
    provider_delivery_ref: str
    provider_receipt_ref: str


@dataclass(frozen=True, slots=True)
class _PreparedInputs:
    provider_id: str
    prepared: PreparedDelivery


@dataclass(frozen=True, slots=True)
class _LockedGraph:
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    campaign: AutopilotCampaign
    parent: MarketExperiment | GrowthProgram
    journey: ProspectJourney
    attempt: DeliveryAttempt
    endpoint: ChannelEndpoint
    page: PersonalizedPageVersion
    message: MessageVersion
    policy: PolicyDecisionRecord


ACTIVE_RESERVATION_STATUSES = (
    ReservationStatus.RESERVED,
    ReservationStatus.COMMITTED,
)
RUNNABLE_PROGRAM_STATUSES = (
    GrowthProgramStatus.RAMPING,
    GrowthProgramStatus.ACTIVE,
    GrowthProgramStatus.THROTTLED,
)
AUTHORIZATION_FENCE_VERSION = 2
AUTHORIZATION_FENCE_SCHEMA = "showra.growth.delivery-authorization-fence.v2"


def _fail(reason_code: str, message: str) -> None:
    raise DeliveryApplicationError(reason_code, message)


def _result(attempt: DeliveryAttempt, *, created: bool) -> DeliveryAttemptResult:
    return DeliveryAttemptResult(
        attempt_id=attempt.id,
        logical_operation_id=attempt.logical_operation_id,
        status=attempt.status,
        created=created,
        attempt_count=attempt.attempt_count,
        authorization_fence=attempt.authorization_fence,
        prepared_delivery_ref=attempt.prepared_delivery_ref,
        provider_delivery_ref=attempt.provider_delivery_ref,
        provider_receipt_ref=attempt.provider_receipt_ref,
    )


def _provider_error(exc: Exception, fallback: str) -> DeliveryApplicationError:
    code = getattr(exc, "code", fallback)
    return DeliveryApplicationError(str(code), "channel provider rejected the operation")


def _require_current_snapshot_for_delivery(
    journey: ProspectJourney,
    *,
    lock: bool,
):
    try:
        return require_current_product_snapshot(journey.product_snapshot, lock=lock)
    except CurrentProductSnapshotUnavailable as exc:
        _fail(exc.reason_code, "the Journey product snapshot is not current for delivery")


def _lock_current_snapshot_before_delivery_graph(
    *,
    organization_id: UUID,
    attempt_id: UUID,
):
    """Acquire the global Catalog locks before any runtime or Journey row lock."""

    try:
        seed = DeliveryAttempt.objects.select_related(
            "journey__product_snapshot__portfolio_snapshot"
        ).get(id=attempt_id, organization_id=organization_id)
    except DeliveryAttempt.DoesNotExist:
        _fail("DELIVERY_ATTEMPT_NOT_FOUND", "delivery attempt was not found")
    product_snapshot = seed.journey.product_snapshot
    if not isinstance(product_snapshot, ProductSnapshot) or product_snapshot.pk is None:
        _fail(
            "DELIVERY_PRODUCT_SNAPSHOT_NOT_PERSISTED",
            "delivery requires one persisted ProductSnapshot",
        )
    return _require_current_snapshot_for_delivery(seed.journey, lock=True)


def _database_clock_now() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def _assert_live_capacity_valid_until(
    product_snapshot: ProductSnapshot,
    *,
    database_now: datetime,
) -> None:
    capacity = product_snapshot.capacity_snapshot
    if not isinstance(capacity, dict) or capacity.get("status") != "AVAILABLE":
        _fail(
            "LIVE_CAPACITY_NOT_AVAILABLE",
            "LIVE submission requires an AVAILABLE frozen capacity snapshot",
        )
    raw_valid_until = capacity.get("valid_until")
    valid_until = parse_datetime(raw_valid_until) if isinstance(raw_valid_until, str) else None
    if valid_until is None or not timezone.is_aware(valid_until):
        _fail(
            "LIVE_CAPACITY_VALID_UNTIL_INVALID",
            "LIVE capacity must carry an aware valid_until timestamp",
        )
    if valid_until <= database_now:
        _fail(
            "LIVE_CAPACITY_VALIDITY_EXPIRED",
            "LIVE capacity expired before the delivery linearization point",
        )


def _assert_live_currentness_lease_at_submission(
    current_snapshot_fence,
    *,
    database_now: datetime,
) -> None:
    last_polled_at = parse_datetime(current_snapshot_fence.last_polled_at)
    if last_polled_at is None or not timezone.is_aware(last_polled_at):
        _fail(
            "CATALOG_EVENT_POLL_LEASE_MISSING",
            "LIVE submission has no valid Catalog poll lease timestamp",
        )
    if (
        current_snapshot_fence.observed_high_water_cursor
        != current_snapshot_fence.last_event_cursor
    ):
        _fail(
            "CATALOG_EVENT_HIGH_WATER_NOT_CURRENT",
            "LIVE submission did not freeze a fully drained Catalog event cursor",
        )
    if last_polled_at > database_now or last_polled_at < database_now - timedelta(minutes=5):
        _fail(
            "CATALOG_EVENT_POLL_LEASE_EXPIRED",
            "Catalog event currentness lease expired before submission",
        )


def _resolve_submission_provider(
    registry: ProviderRegistry,
    *,
    journey_mode: str,
    provider_id: str,
):
    """Resolve the registered channel for one PREPARED -> SUBMITTED claim.

    DRY_RUN journeys keep the simulation-ledger contract (no network, zero
    side effects).  LIVE journeys require a shadow-allowed real provider whose
    descriptor truthfully declares network access and customer side effects;
    the campaign authorization fence re-verifies the client grant at the same
    linearization point, so capability alone is never a send permit.
    """
    if journey_mode not in {ExecutionMode.DRY_RUN, ExecutionMode.LIVE}:
        _fail("DELIVERY_MODE_NOT_SUPPORTED", "delivery does not support this execution mode")
    if journey_mode == ExecutionMode.LIVE:
        if registry.execution_mode is not ProviderExecutionMode.LIVE:
            _fail(
                "DELIVERY_PROVIDER_MODE_MISMATCH",
                "provider registry mode does not match Journey",
            )
        try:
            provider = registry.channel(
                provider_id,
                required_delivery_capability=DeliveryCapability.SANDBOX_ALLOWLIST,
            )
        except ProviderRegistryError as exc:
            raise _provider_error(exc, "DELIVERY_PROVIDER_NOT_ADMITTED") from exc
        capabilities = provider.capabilities()
        descriptor = capabilities.descriptor
        if (
            descriptor.simulation
            or not descriptor.network_access
            or not descriptor.customer_side_effects
            or capabilities.delivery_capability is not DeliveryCapability.SANDBOX_ALLOWLIST
        ):
            _fail(
                "LIVE_PROVIDER_CAPABILITY_INVALID",
                "LIVE submission requires a real-egress, side-effect-capable provider",
            )
        return provider, capabilities
    if registry.execution_mode is not ProviderExecutionMode.DRY_RUN:
        _fail("DELIVERY_PROVIDER_MODE_MISMATCH", "provider registry mode does not match Journey")
    try:
        provider = registry.channel(
            provider_id,
            required_delivery_capability=DeliveryCapability.SIMULATION_LEDGER,
        )
    except ProviderRegistryError as exc:
        raise _provider_error(exc, "DELIVERY_PROVIDER_NOT_ADMITTED") from exc
    capabilities = provider.capabilities()
    descriptor = capabilities.descriptor
    if (
        not descriptor.simulation
        or descriptor.network_access
        or descriptor.customer_side_effects
        or capabilities.delivery_capability is not DeliveryCapability.SIMULATION_LEDGER
    ):
        _fail(
            "DRY_RUN_PROVIDER_CAPABILITY_INVALID",
            "DRY_RUN requires a no-network, zero-side-effect simulation ledger",
        )
    return provider, capabilities


def _scenario_ref(journey: ProspectJourney, endpoint: ChannelEndpoint) -> str:
    if journey.execution_mode != ExecutionMode.DRY_RUN:
        return ""
    if not journey.simulation or journey.scenario_id is None:
        _fail("DELIVERY_SIMULATION_CONTEXT_REQUIRED", "DRY_RUN delivery requires a scenario")
    if not endpoint.provider_scenario_ref:
        _fail(
            "PROVIDER_SCENARIO_REF_MISSING",
            "channel endpoint must pin the provider-facing scenario reference",
        )
    return endpoint.provider_scenario_ref


def _content_for(
    *,
    page: PersonalizedPageVersion,
    message: MessageVersion,
    sender_identity_ref: str,
) -> DeliveryContent:
    return DeliveryContent(
        page_version_id=page.provider_page_version_ref,
        page_content_hash=page.content_hash,
        message_version_id=str(message.id),
        message_content_hash=message.content_hash,
        approved_claim_refs=tuple(str(item) for item in message.approved_claim_refs),
        sender_identity_ref=sender_identity_ref,
        unsubscribe_supported=True,
    )


def _context_for(
    *,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    business_offset_seconds: int,
) -> JourneyDeliveryContext:
    return JourneyDeliveryContext(
        execution_mode=ProviderExecutionMode(journey.execution_mode),
        scenario_id=(
            _scenario_ref(journey, endpoint)
            if journey.execution_mode == ExecutionMode.DRY_RUN
            else None
        ),
        organization_id=str(journey.organization_id),
        journey_id=str(journey.id),
        campaign_id=str(journey.campaign_id),
        channel_endpoint_id=endpoint.provider_endpoint_ref,
        runtime_binding_id=str(journey.runtime_binding_id),
        activation_epoch=journey.activation_epoch,
        binding_generation=journey.binding_generation,
        logical_operation_id=str(logical_operation_id),
        action_version=action_version,
        idempotency_key=idempotency_key,
        business_offset_seconds=business_offset_seconds,
    )


def _scenario_business_offset(*, journey: ProspectJourney, business_at: datetime) -> int:
    if journey.execution_mode != ExecutionMode.DRY_RUN:
        return 0
    if journey.scenario_id is None:
        _fail("SIMULATION_CLOCK_SCENARIO_MISSING", "delivery has no Scenario clock")
    delta = business_at - journey.scenario.clock_origin
    if delta.total_seconds() < 0 or delta.microseconds:
        _fail(
            "SIMULATION_CLOCK_OFFSET_INVALID",
            "delivery time must be a non-negative whole-second Scenario instant",
        )
    return int(delta.total_seconds())


def _assert_preparation_records(
    *,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    page: PersonalizedPageVersion,
    message: MessageVersion,
    policy: PolicyDecisionRecord,
    provider_binding_version: str,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    now: datetime,
) -> None:
    if journey.execution_mode == ExecutionMode.DRY_RUN:
        if not journey.simulation or journey.scenario_id is None:
            _fail(
                "DELIVERY_SIMULATION_CONTEXT_REQUIRED",
                "DRY_RUN delivery requires a simulation scenario",
            )
        if journey.scenario.status != SimulationScenarioStatus.ACTIVE:
            _fail("SIMULATION_SCENARIO_NOT_ACTIVE", "Journey scenario must remain ACTIVE")
    elif journey.execution_mode != ExecutionMode.LIVE:
        _fail("DELIVERY_MODE_NOT_SUPPORTED", "delivery does not support this execution mode")
    initial_delivery = journey.status == JourneyStatus.DELIVERY_READY
    followup_delivery = False
    if journey.status == JourneyStatus.SENT:
        schedule = (
            FollowupSchedule.objects.filter(
                id=journey.followup_schedule_id,
                journey=journey,
            ).first()
            if journey.followup_schedule_id is not None
            else None
        )
        if schedule is not None:
            expected_operation_id = uuid5(
                NAMESPACE_URL,
                f"showra-growth-followup:{schedule.id}",
            )
            expected_action_version = schedule.completed_followups + 1
            expected_idempotency_key = f"followup:{journey.id}:v{expected_action_version}"
            followup_delivery = (
                schedule.status == FollowupStatus.DUE
                and schedule.stop_reason == "FOLLOWUP_DELIVERY_PENDING"
                and schedule.completed_followups < schedule.max_followups
                and logical_operation_id == expected_operation_id
                and action_version == expected_action_version
                and idempotency_key == expected_idempotency_key
            )
    if not initial_delivery and not followup_delivery:
        _fail(
            "JOURNEY_NOT_DELIVERY_READY",
            "Journey must be DELIVERY_READY or own a fenced DUE follow-up",
        )
    if journey.delivery_readiness != DeliveryReadiness.READY:
        _fail("DELIVERY_READINESS_NOT_READY", "deterministic readiness must be READY")
    if journey.account_gate_status != GateOutcome.PASS or journey.priority_band not in {"A", "B"}:
        _fail("ACCOUNT_NOT_SEND_ELIGIBLE", "account gate and priority do not permit delivery")
    if endpoint.journey_id != journey.id or endpoint.status != ChannelEndpointStatus.VALID:
        _fail("CHANNEL_NOT_VALID", "selected endpoint must be VALID for this Journey")
    if journey.execution_mode == ExecutionMode.DRY_RUN and not endpoint.provider_scenario_ref:
        _fail("PROVIDER_SCENARIO_REF_MISSING", "endpoint provider scenario is not pinned")
    if endpoint.valid_until is not None and endpoint.valid_until <= now:
        _fail("CHANNEL_VALIDATION_EXPIRED", "selected endpoint validation has expired")
    if endpoint.provider_binding_version != provider_binding_version:
        _fail("PROVIDER_BINDING_VERSION_MISMATCH", "endpoint provider binding is stale")
    if (
        page.journey_id != journey.id
        or journey.personalized_page_version_id != page.id
        or page.product_snapshot_id != journey.product_snapshot_id
        or page.status != PageStatus.READY
        or page.expires_at <= now
        or page.public_access
    ):
        _fail("PAGE_NOT_READY", "current DRY_RUN page must be READY, private, and unexpired")
    if (
        message.journey_id != journey.id
        or message.page_version_id != page.id
        or message.status != MessageStatus.READY
    ):
        _fail("MESSAGE_NOT_READY", "message must be READY for the current page")
    if message.claim_audit_version != CLAIM_AUDIT_VERSION or message.audit_reason_codes != list(
        CLAIM_AUDIT_PASS_REASON_CODES
    ):
        _fail(
            "CLAIM_AUDIT_NOT_CURRENT",
            "message must pass the current deterministic outbound Claim audit",
        )
    message_claims = {str(item) for item in message.approved_claim_refs}
    page_claims = {str(item) for item in page.approved_claim_refs}
    snapshot_claims = {
        str(item.get("claim_id"))
        for item in journey.product_snapshot.approved_claims
        if isinstance(item, dict)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
    }
    if not message_claims or message_claims != page_claims:
        _fail("CLAIM_SET_MISMATCH", "page and message must use one non-empty approved Claim set")
    if not message_claims.issubset(snapshot_claims):
        _fail("UNAPPROVED_CLAIM", "message references a Claim outside ProductSnapshot approval")
    if (
        policy.journey_id != journey.id
        or journey.latest_policy_decision_id != policy.id
        or policy.decision != PolicyDecision.ALLOW
        or policy.status != PolicyRecordStatus.ACTIVE
        or policy.valid_until <= now
    ):
        _fail("POLICY_ALLOW_NOT_ACTIVE", "latest policy decision must be active ALLOW")


def _assert_prepared_matches(
    prepared: PreparedDelivery,
    *,
    provider_id: str,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    business_offset_seconds: int,
) -> None:
    live = journey.execution_mode == ExecutionMode.LIVE
    expected = {
        "provider_id": provider_id,
        "execution_mode": (ProviderExecutionMode.LIVE if live else ProviderExecutionMode.DRY_RUN),
        "scenario_id": None if live else _scenario_ref(journey, endpoint),
        "organization_id": str(journey.organization_id),
        "journey_id": str(journey.id),
        "endpoint_id": endpoint.provider_endpoint_ref,
        "logical_operation_id": str(logical_operation_id),
        "action_version": action_version,
        "idempotency_key": idempotency_key,
        "business_offset_seconds": business_offset_seconds,
        "simulation": not live,
    }
    for field, value in expected.items():
        if getattr(prepared, field) != value:
            _fail("PREPARED_DELIVERY_SCOPE_MISMATCH", f"prepared delivery {field} mismatch")


def _call_prepare(
    *,
    registry: ProviderRegistry,
    provider_id: str,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    page: PersonalizedPageVersion,
    message: MessageVersion,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    sender_identity_ref: str,
    business_offset_seconds: int,
) -> _PreparedInputs:
    provider, _capabilities = _resolve_submission_provider(
        registry,
        journey_mode=journey.execution_mode,
        provider_id=provider_id,
    )
    context = _context_for(
        journey=journey,
        endpoint=endpoint,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        business_offset_seconds=business_offset_seconds,
    )
    content = _content_for(
        page=page,
        message=message,
        sender_identity_ref=sender_identity_ref,
    )
    try:
        prepared = provider.prepare(context, content)
    except Exception as exc:
        raise _provider_error(exc, "PROVIDER_PREPARE_FAILED") from exc
    _assert_prepared_matches(
        prepared,
        provider_id=provider_id,
        journey=journey,
        endpoint=endpoint,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        business_offset_seconds=business_offset_seconds,
    )
    return _PreparedInputs(provider_id=provider_id, prepared=prepared)


def _load_preparation_graph(
    *,
    organization_id: UUID,
    journey_id: UUID,
    channel_endpoint_id: UUID,
    message_version_id: UUID,
    policy_decision_id: UUID | None,
):
    try:
        journey = ProspectJourney.objects.select_related(
            "scenario",
            "campaign",
            "product_snapshot__portfolio_snapshot",
            "personalized_page_version",
            "latest_policy_decision",
        ).get(id=journey_id, organization_id=organization_id)
        endpoint = ChannelEndpoint.objects.get(
            id=channel_endpoint_id,
            organization_id=organization_id,
            journey_id=journey_id,
        )
        message = MessageVersion.objects.select_related("page_version").get(
            id=message_version_id,
            organization_id=organization_id,
            journey_id=journey_id,
        )
    except (
        ProspectJourney.DoesNotExist,
        ChannelEndpoint.DoesNotExist,
        MessageVersion.DoesNotExist,
    ):
        _fail("DELIVERY_PREPARATION_RECORD_NOT_FOUND", "Journey delivery inputs were not found")
    page = message.page_version
    wanted_policy_id = policy_decision_id or journey.latest_policy_decision_id
    try:
        policy = PolicyDecisionRecord.objects.get(
            id=wanted_policy_id,
            organization_id=organization_id,
            journey_id=journey_id,
        )
    except PolicyDecisionRecord.DoesNotExist:
        _fail("POLICY_DECISION_NOT_FOUND", "policy decision was not found for Journey")
    return journey, endpoint, page, message, policy


def prepare_delivery_attempt(
    *,
    organization_id: UUID,
    journey_id: UUID,
    channel_endpoint_id: UUID,
    message_version_id: UUID,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    provider_id: str,
    provider_binding_version: str,
    sender_identity_ref: str,
    provider_registry: ProviderRegistry,
    policy_decision_id: UUID | None = None,
    prepared_at: datetime | None = None,
) -> DeliveryAttemptResult:
    """Call provider preparation and persist one immutable PREPARED intent."""

    now = prepared_at or timezone.now()
    journey, endpoint, page, message, policy = _load_preparation_graph(
        organization_id=organization_id,
        journey_id=journey_id,
        channel_endpoint_id=channel_endpoint_id,
        message_version_id=message_version_id,
        policy_decision_id=policy_decision_id,
    )
    existing_operation = DeliveryAttempt.objects.filter(
        journey=journey,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
    ).first()
    if existing_operation is not None:
        if (
            existing_operation.idempotency_key != idempotency_key
            or existing_operation.channel_endpoint_id != endpoint.id
            or existing_operation.message_version_id != message.id
            or existing_operation.policy_decision_id != policy.id
            or existing_operation.provider_binding_version != provider_binding_version
        ):
            _fail(
                "DELIVERY_OPERATION_KEY_REUSED",
                "logical operation/action was reused with different immutable inputs",
            )
        return _result(existing_operation, created=False)
    existing_key = DeliveryAttempt.objects.filter(
        organization_id=organization_id,
        execution_mode=journey.execution_mode,
        scenario_id=journey.scenario_id,
        idempotency_key=idempotency_key,
    ).first()
    if existing_key is not None:
        _fail("DELIVERY_IDEMPOTENCY_KEY_REUSED", "idempotency key belongs to another operation")

    # This is an early, unlocked rejection before any Provider preparation.  The
    # PREPARED -> SUBMITTED linearization transaction repeats it under row locks.
    _require_current_snapshot_for_delivery(journey, lock=False)
    _assert_preparation_records(
        journey=journey,
        endpoint=endpoint,
        page=page,
        message=message,
        policy=policy,
        provider_binding_version=provider_binding_version,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        now=now,
    )
    _resolve_submission_provider(
        provider_registry,
        journey_mode=journey.execution_mode,
        provider_id=provider_id,
    )

    prepared_inputs = _call_prepare(
        registry=provider_registry,
        provider_id=provider_id,
        journey=journey,
        endpoint=endpoint,
        page=page,
        message=message,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        sender_identity_ref=sender_identity_ref,
        business_offset_seconds=_scenario_business_offset(
            journey=journey,
            business_at=now,
        ),
    )
    try:
        with transaction.atomic():
            locked_journey = ProspectJourney.objects.select_for_update().get(
                id=journey.id,
                organization_id=organization_id,
            )
            existing_operation = DeliveryAttempt.objects.filter(
                journey=locked_journey,
                logical_operation_id=logical_operation_id,
                action_version=action_version,
            ).first()
            if existing_operation is not None:
                if existing_operation.idempotency_key != idempotency_key:
                    _fail(
                        "DELIVERY_OPERATION_KEY_REUSED",
                        "concurrent preparation used a different idempotency key",
                    )
                return _result(existing_operation, created=False)
            attempt = DeliveryAttempt.objects.create(
                organization_id=journey.organization_id,
                execution_mode=journey.execution_mode,
                correlation_id=journey.correlation_id,
                simulation=journey.simulation,
                scenario_id=journey.scenario_id,
                journey=locked_journey,
                runtime_binding_id=journey.runtime_binding_id,
                activation_epoch=journey.activation_epoch,
                binding_generation=journey.binding_generation,
                channel_endpoint=endpoint,
                message_version=message,
                policy_decision=policy,
                provider_binding_version=provider_binding_version,
                logical_operation_id=logical_operation_id,
                action_version=action_version,
                idempotency_key=idempotency_key,
                authorization_fence="",
                prepared_delivery_ref=prepared_inputs.prepared.prepared_delivery_id,
                status=DeliveryAttemptStatus.PREPARED,
                attempt_count=0,
                prepared_at=now,
            )
    except IntegrityError as exc:
        existing = DeliveryAttempt.objects.filter(
            organization_id=organization_id,
            execution_mode=journey.execution_mode,
            scenario_id=journey.scenario_id,
            idempotency_key=idempotency_key,
        ).first()
        if existing is not None:
            _fail("DELIVERY_IDEMPOTENCY_KEY_REUSED", "concurrent idempotency key conflict")
        raise DeliveryApplicationError(
            "DELIVERY_PREPARE_CONFLICT",
            "concurrent delivery preparation conflict",
        ) from exc
    return _result(attempt, created=True)


def _lock_delivery_graph(*, organization_id: UUID, attempt_id: UUID) -> _LockedGraph:
    try:
        seed = DeliveryAttempt.objects.select_related("journey__campaign").get(
            id=attempt_id, organization_id=organization_id
        )
    except DeliveryAttempt.DoesNotExist:
        _fail("DELIVERY_ATTEMPT_NOT_FOUND", "delivery attempt was not found")
    acquire_account_transaction_lock(
        organization_id=seed.journey.organization_id,
        execution_mode=seed.journey.execution_mode,
        simulation=seed.journey.simulation,
        scenario_id=seed.journey.scenario_id,
        normalized_account_key=seed.journey.normalized_account_key,
    )
    campaign_seed = seed.journey.campaign
    team = CompanyGrowthTeam.objects.get(id=campaign_seed.team_id)
    binding = TeamRuntimeBinding.objects.select_for_update().get(id=seed.runtime_binding_id)
    mandate = GrowthMandate.objects.get(id=seed.journey.mandate_id)
    if campaign_seed.experiment_id:
        parent: MarketExperiment | GrowthProgram = MarketExperiment.objects.select_for_update().get(
            id=campaign_seed.experiment_id
        )
    else:
        parent = GrowthProgram.objects.select_for_update().get(id=campaign_seed.growth_program_id)
    campaign = (
        AutopilotCampaign.objects.select_for_update(of=("self",))
        .select_related("hypothesis", "product_snapshot", "experiment", "growth_program")
        .get(id=campaign_seed.id)
    )
    journey = (
        ProspectJourney.objects.select_for_update(of=("self",))
        .select_related("scenario", "product_snapshot__portfolio_snapshot")
        .get(id=seed.journey_id, organization_id=organization_id)
    )
    attempt = DeliveryAttempt.objects.select_for_update().get(id=attempt_id, journey=journey)
    endpoint = ChannelEndpoint.objects.select_for_update().get(id=attempt.channel_endpoint_id)
    message = (
        MessageVersion.objects.select_for_update(of=("self",))
        .select_related("page_version")
        .get(id=attempt.message_version_id)
    )
    page = PersonalizedPageVersion.objects.select_for_update().get(id=message.page_version_id)
    policy = PolicyDecisionRecord.objects.select_for_update().get(id=attempt.policy_decision_id)
    return _LockedGraph(
        team=team,
        binding=binding,
        mandate=mandate,
        campaign=campaign,
        parent=parent,
        journey=journey,
        attempt=attempt,
        endpoint=endpoint,
        page=page,
        message=message,
        policy=policy,
    )


def _assert_runtime_fences(
    graph: _LockedGraph,
    *,
    provider_binding_version: str,
    now: datetime,
    current_snapshot_fence,
):
    team = graph.team
    binding = graph.binding
    mandate = graph.mandate
    campaign = graph.campaign
    parent = graph.parent
    journey = graph.journey
    attempt = graph.attempt
    if team.organization_id != journey.organization_id or campaign.team_id != team.id:
        _fail("DELIVERY_ORGANIZATION_FENCE_MISMATCH", "team/campaign ownership changed")
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("TEAM_RUNTIME_INACTIVE", "team does not own the active runtime binding")
    if (
        binding.organization_id != journey.organization_id
        or binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != attempt.activation_epoch
        or binding.generation != attempt.binding_generation
        or journey.runtime_binding_id != binding.id
        or journey.activation_epoch != binding.activation_epoch
        or journey.binding_generation != binding.generation
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "delivery attempt runtime fence is stale")
    if (
        mandate.organization_id != journey.organization_id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != journey.execution_mode
        or mandate.id != journey.mandate_id
        or mandate.id != campaign.mandate_id
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != journey.mandate_version
        or mandate.version != campaign.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "delivery Mandate is not current and ACTIVE")
    if campaign.status != AutopilotCampaignStatus.RUNNING or campaign.id != journey.campaign_id:
        _fail("CAMPAIGN_NOT_RUNNABLE", "delivery Campaign is not RUNNING")
    if isinstance(parent, MarketExperiment):
        parent_running = (
            campaign.experiment_id == parent.id and parent.status == MarketExperimentStatus.RUNNING
        )
    else:
        parent_running = (
            campaign.growth_program_id == parent.id and parent.status in RUNNABLE_PROGRAM_STATUSES
        )
    if not parent_running:
        _fail("CAMPAIGN_PARENT_NOT_RUNNABLE", "Campaign parent is not runnable")
    if campaign.hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail("HYPOTHESIS_NOT_TESTABLE", "campaign hypothesis is no longer testable")
    if (
        campaign.product_snapshot_id != journey.product_snapshot_id
        or parent.product_snapshot_id != journey.product_snapshot_id
        or campaign.hypothesis_id != journey.hypothesis_id
        or campaign.hypothesis.product_snapshot_id != journey.product_snapshot_id
    ):
        _fail(
            "PRODUCT_SNAPSHOT_LINEAGE_MISMATCH",
            "Journey, Campaign, parent, and hypothesis must retain one frozen product snapshot",
        )
    if journey.execution_mode == ExecutionMode.LIVE:
        _assert_live_currentness_lease_at_submission(
            current_snapshot_fence,
            database_now=now,
        )
        _assert_live_capacity_valid_until(
            journey.product_snapshot,
            database_now=now,
        )
    if (
        attempt.runtime_binding_id != binding.id
        or attempt.journey_id != journey.id
        or attempt.provider_binding_version != provider_binding_version
    ):
        _fail("DELIVERY_ATTEMPT_FENCE_MISMATCH", "attempt lineage is stale")
    if graph.endpoint.endpoint_type not in set(mandate.allowed_channels):
        _fail("CHANNEL_OUTSIDE_MANDATE", "channel is outside the active Mandate")
    _assert_preparation_records(
        journey=journey,
        endpoint=graph.endpoint,
        page=graph.page,
        message=graph.message,
        policy=graph.policy,
        provider_binding_version=provider_binding_version,
        logical_operation_id=attempt.logical_operation_id,
        action_version=attempt.action_version,
        idempotency_key=attempt.idempotency_key,
        now=now,
    )
    return current_snapshot_fence


def _assert_campaign_delivery_authorization(
    graph: _LockedGraph,
    *,
    amount: Decimal,
    now: datetime,
) -> CampaignDeliveryAuthorization | None:
    """Re-verify the in-product Campaign authorization inside the send lock.

    DRY_RUN/SANDBOX and simulated journeys keep the simulation ledger path
    and are not gated.  A LIVE journey may only be submitted while an ACTIVE
    client authorization exists and its frozen snapshot still matches the
    current Campaign/Mandate/binding/product; any drift fails closed and
    requires a fresh authorization.  The frozen budget cap also bounds this
    attempt's amount.
    """
    journey = graph.journey
    if journey.execution_mode != ExecutionMode.LIVE or journey.simulation:
        return None
    authorization = (
        CampaignDeliveryAuthorization.objects.select_for_update()
        .filter(
            organization_id=journey.organization_id,
            campaign_id=graph.campaign.id,
            status=CampaignAuthorizationStatus.ACTIVE,
        )
        .order_by("-version")
        .first()
    )
    if authorization is None:
        _fail(
            "CAMPAIGN_DELIVERY_AUTHORIZATION_REQUIRED",
            "LIVE delivery requires an in-product Campaign authorization",
        )
    document = authorization.authorization_document
    try:
        authorized_budget = Decimal(str(document.get("budget_cap", "")))
        authorized_daily_limit = int(document.get("daily_delivery_limit", -1))
        authorized_target_count = int(document.get("target_count", -1))
    except (TypeError, ValueError, ArithmeticError):
        authorized_budget = Decimal("-1")
        authorized_daily_limit = -1
        authorized_target_count = -1
    if (
        document.get("schema_version") != CAMPAIGN_AUTHORIZATION_SCHEMA_VERSION
        or document.get("organization_id") != str(journey.organization_id)
        or document.get("campaign_id") != str(graph.campaign.id)
        or document.get("campaign_version") != graph.campaign.version
        or document.get("mandate_id") != str(graph.mandate.id)
        or document.get("mandate_version") != graph.mandate.version
        or document.get("runtime_binding_id") != str(graph.binding.id)
        or document.get("activation_epoch") != graph.binding.activation_epoch
        or document.get("binding_generation") != graph.binding.generation
        or document.get("product_snapshot_id") != str(journey.product_snapshot_id)
        or document.get("product_snapshot_hash") != journey.product_snapshot.content_hash
        or graph.endpoint.endpoint_type not in document.get("allowed_channels", ())
        or authorized_daily_limit < graph.mandate.daily_delivery_limit
        or authorized_budget < graph.campaign.budget_cap
        or authorized_budget < 0
        or authorized_target_count < 0
    ):
        _fail(
            "CAMPAIGN_AUTHORIZATION_STALE",
            "Campaign authorization no longer matches the current Campaign/Mandate",
        )
    submitted = DeliveryAttempt.objects.filter(
        journey__campaign_id=graph.campaign.id,
        status__in=[
            DeliveryAttemptStatus.SUBMITTED,
            DeliveryAttemptStatus.SENT,
            DeliveryAttemptStatus.DELIVERED,
        ],
    ).count()
    if submitted >= authorized_target_count:
        _fail(
            "CAMPAIGN_AUTHORIZATION_TARGET_EXCEEDED",
            "Campaign delivery would exceed the authorized target count",
        )
    if amount > authorized_budget:
        _fail(
            "CAMPAIGN_AUTHORIZATION_BUDGET_EXCEEDED",
            "delivery amount exceeds the authorized Campaign budget",
        )
    return authorization


def _active_suppression_exists(graph: _LockedGraph, *, now: datetime) -> bool:
    scopes = {
        "*",
        "ALL",
        graph.endpoint.endpoint_type,
        graph.endpoint.normalized_endpoint,
    }
    return (
        SuppressionEntry.objects.select_for_update()
        .filter(
            organization_id=graph.journey.organization_id,
            execution_mode=graph.journey.execution_mode,
            scenario_id=graph.journey.scenario_id,
            normalized_account_key=graph.journey.normalized_account_key,
            channel_scope__in=scopes,
            status=SuppressionStatus.ACTIVE,
        )
        .filter(
            Q(permanence=SuppressionPermanence.PERMANENT)
            | Q(permanence=SuppressionPermanence.UNTIL, suppressed_until__gt=now)
        )
        .exists()
    )


def _fee_amount(fee_micros: int) -> Decimal:
    return (Decimal(fee_micros) / Decimal(1_000_000)).quantize(
        Decimal("0.01"),
        rounding=ROUND_CEILING,
    )


def _reserved_budget(queryset) -> Decimal:
    value = queryset.filter(status__in=ACTIVE_RESERVATION_STATUSES).aggregate(total=Sum("amount"))[
        "total"
    ]
    return value or Decimal("0")


def _reserve_budget_and_frequency(
    graph: _LockedGraph,
    *,
    amount: Decimal,
    currency: str,
    provider_daily_limit: int,
    now: datetime,
) -> tuple[BudgetReservation, FrequencyReservation]:
    attempt = graph.attempt
    journey = graph.journey
    campaign = graph.campaign
    mandate = graph.mandate
    existing_budget = (
        BudgetReservation.objects.select_for_update().filter(delivery_attempt=attempt).first()
    )
    existing_frequency = (
        FrequencyReservation.objects.select_for_update().filter(delivery_attempt=attempt).first()
    )
    if existing_budget is not None or existing_frequency is not None:
        if (
            existing_budget is None
            or existing_frequency is None
            or existing_budget.delivery_attempt_id != attempt.id
            or existing_frequency.delivery_attempt_id != attempt.id
            or existing_budget.journey_id != journey.id
            or existing_frequency.journey_id != journey.id
            or existing_budget.campaign_id != campaign.id
            or existing_frequency.campaign_id != campaign.id
            or existing_budget.logical_operation_id != attempt.logical_operation_id
            or existing_frequency.logical_operation_id != attempt.logical_operation_id
            or existing_budget.amount != amount
            or existing_budget.currency != currency
        ):
            _fail("DELIVERY_RESERVATION_CONFLICT", "operation reservations are inconsistent")
        return existing_budget, existing_frequency

    mandate_spent = _reserved_budget(
        BudgetReservation.objects.filter(
            mandate=mandate,
            execution_mode=journey.execution_mode,
            scenario_id=journey.scenario_id,
        )
    )
    campaign_spent = _reserved_budget(BudgetReservation.objects.filter(campaign=campaign))
    if isinstance(graph.parent, MarketExperiment):
        parent_spent = _reserved_budget(
            BudgetReservation.objects.filter(campaign__experiment=graph.parent)
        )
        parent_cap = graph.parent.experiment_budget
        parent_daily_limit = graph.parent.daily_delivery_limit
    else:
        parent_spent = _reserved_budget(
            BudgetReservation.objects.filter(campaign__growth_program=graph.parent)
        )
        parent_cap = graph.parent.program_budget_cap
        parent_daily_limit = graph.parent.daily_delivery_limit
    if mandate_spent + amount > mandate.total_budget:
        _fail("MANDATE_BUDGET_EXHAUSTED", "Mandate budget cannot reserve this delivery")
    if campaign_spent + amount > campaign.budget_cap:
        _fail("CAMPAIGN_BUDGET_EXHAUSTED", "Campaign budget cannot reserve this delivery")
    if parent_spent + amount > parent_cap:
        _fail("PARENT_BUDGET_EXHAUSTED", "Experiment/Program budget cannot reserve delivery")

    bucket_date = timezone.localtime(now).date()
    contact_kind = (
        ContactKind.FOLLOWUP
        if graph.message.message_type.startswith("FOLLOWUP")
        else ContactKind.INITIAL
    )
    if (
        contact_kind == ContactKind.INITIAL
        and FrequencyReservation.objects.filter(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            normalized_account_key=journey.normalized_account_key,
            contact_kind=ContactKind.INITIAL,
        ).exists()
    ):
        _fail(
            "ACCOUNT_ALREADY_CONTACTED",
            "account already owns an initial-contact claim in this execution scope",
        )
    active_frequency = FrequencyReservation.objects.select_for_update().filter(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        scenario_id=journey.scenario_id,
        bucket_date=bucket_date,
        status__in=ACTIVE_RESERVATION_STATUSES,
    )
    if active_frequency.filter(
        normalized_account_key=journey.normalized_account_key,
        channel_scope=graph.endpoint.endpoint_type,
    ).exists():
        _fail(
            "ACCOUNT_CHANNEL_FREQUENCY_REACHED",
            "account/channel already has a delivery reservation in this daily bucket",
        )
    mandate_count = active_frequency.filter(campaign__mandate=mandate).count()
    parent_filter = (
        {"campaign__experiment": graph.parent}
        if isinstance(graph.parent, MarketExperiment)
        else {"campaign__growth_program": graph.parent}
    )
    parent_count = active_frequency.filter(**parent_filter).count()
    provider_count = active_frequency.filter(
        channel_scope=graph.endpoint.endpoint_type,
    ).count()
    effective_provider_limit = provider_daily_limit
    if (
        mandate_count >= mandate.daily_delivery_limit
        or parent_count >= parent_daily_limit
        or provider_count >= effective_provider_limit
    ):
        _fail("DAILY_FREQUENCY_LIMIT_REACHED", "daily delivery frequency is exhausted")

    budget = BudgetReservation.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        delivery_attempt=attempt,
        mandate=mandate,
        campaign=campaign,
        journey=journey,
        logical_operation_id=attempt.logical_operation_id,
        amount=amount,
        currency=currency,
        status=ReservationStatus.RESERVED,
        reserved_at=now,
    )
    try:
        with transaction.atomic():
            frequency = FrequencyReservation.objects.create(
                organization_id=journey.organization_id,
                execution_mode=journey.execution_mode,
                correlation_id=journey.correlation_id,
                simulation=journey.simulation,
                scenario_id=journey.scenario_id,
                delivery_attempt=attempt,
                campaign=campaign,
                journey=journey,
                logical_operation_id=attempt.logical_operation_id,
                normalized_account_key=journey.normalized_account_key,
                channel_scope=graph.endpoint.endpoint_type,
                contact_kind=contact_kind,
                bucket_date=bucket_date,
                status=ReservationStatus.RESERVED,
                reserved_at=now,
            )
    except IntegrityError as exc:
        if (
            contact_kind == ContactKind.INITIAL
            and FrequencyReservation.objects.filter(
                organization_id=journey.organization_id,
                execution_mode=journey.execution_mode,
                simulation=journey.simulation,
                scenario_id=journey.scenario_id,
                normalized_account_key=journey.normalized_account_key,
                contact_kind=ContactKind.INITIAL,
            ).exists()
        ):
            _fail(
                "ACCOUNT_ALREADY_CONTACTED",
                "a concurrent Campaign already claimed this account",
            )
        raise exc
    return budget, frequency


def _authorization_fence_document(
    graph: _LockedGraph,
    *,
    prepared: PreparedDelivery,
    provider_capabilities,
    budget: BudgetReservation,
    frequency: FrequencyReservation,
    current_snapshot_fence,
    campaign_authorization: CampaignDeliveryAuthorization | None = None,
) -> dict[str, object]:
    parent = graph.parent
    return {
        "schema_version": AUTHORIZATION_FENCE_SCHEMA,
        "attempt_id": str(graph.attempt.id),
        "organization_id": str(graph.journey.organization_id),
        "execution_mode": graph.journey.execution_mode,
        "scenario_id": (
            str(graph.journey.scenario_id) if graph.journey.scenario_id is not None else None
        ),
        "team_id": str(graph.team.id),
        "team_version": graph.team.version,
        "runtime_binding_id": str(graph.binding.id),
        "activation_epoch": graph.binding.activation_epoch,
        "binding_generation": graph.binding.generation,
        "domain_revision": graph.binding.last_domain_revision,
        "mandate_id": str(graph.mandate.id),
        "mandate_version": graph.mandate.version,
        "campaign_id": str(graph.campaign.id),
        "campaign_version": graph.campaign.version,
        "parent_type": type(parent).__name__,
        "parent_id": str(parent.id),
        "parent_status": parent.status,
        "product_snapshot_id": str(graph.journey.product_snapshot_id),
        "product_snapshot_hash": graph.journey.product_snapshot.content_hash,
        "current_product_snapshot": current_snapshot_fence.as_fence_payload(),
        "journey_id": str(graph.journey.id),
        "journey_version": graph.journey.version,
        "endpoint_id": str(graph.endpoint.id),
        "endpoint_hash": graph.endpoint.content_hash,
        "provider_scenario_ref": graph.endpoint.provider_scenario_ref,
        "page_id": str(graph.page.id),
        "page_hash": graph.page.content_hash,
        "message_id": str(graph.message.id),
        "message_hash": graph.message.content_hash,
        "claim_audit_version": graph.message.claim_audit_version,
        "policy_id": str(graph.policy.id),
        "policy_input_hash": graph.policy.input_hash,
        "policy_bundle_version": graph.policy.rule_bundle_version,
        "prepared_delivery_id": prepared.prepared_delivery_id,
        "provider_preparation_fence": prepared.authorization_fence,
        "provider_capabilities_hash": canonical_sha256(provider_capabilities),
        "budget_reservation_id": str(budget.id),
        "frequency_reservation_id": str(frequency.id),
        "campaign_authorization_id": (
            str(campaign_authorization.id) if campaign_authorization is not None else None
        ),
        "campaign_authorization_version": (
            campaign_authorization.version if campaign_authorization is not None else None
        ),
        "campaign_authorization_hash": (
            campaign_authorization.content_hash if campaign_authorization is not None else None
        ),
    }


def _validate_resend_authorization_fence(attempt: DeliveryAttempt) -> None:
    if (
        attempt.authorization_fence_version != AUTHORIZATION_FENCE_VERSION
        or not isinstance(attempt.authorization_fence_document, dict)
        or not attempt.authorization_fence_document
    ):
        _fail(
            "DELIVERY_AUTHORIZATION_FENCE_LEGACY_NOT_RESENDABLE",
            "legacy submitted attempts may be polled but cannot be re-sent",
        )
    document = attempt.authorization_fence_document
    if (
        document.get("schema_version") != AUTHORIZATION_FENCE_SCHEMA
        or document.get("attempt_id") != str(attempt.id)
        or document.get("organization_id") != str(attempt.organization_id)
        or document.get("execution_mode") != attempt.execution_mode
        or canonical_sha256(document) != attempt.authorization_fence
    ):
        _fail(
            "DELIVERY_AUTHORIZATION_FENCE_INVALID",
            "persisted authorization evidence cannot be reproduced for recovery",
        )


def _prepare_from_attempt(
    *,
    registry: ProviderRegistry,
    provider_id: str,
    attempt: DeliveryAttempt,
    sender_identity_ref: str,
) -> _PreparedInputs:
    journey = ProspectJourney.objects.select_related("scenario").get(id=attempt.journey_id)
    endpoint = ChannelEndpoint.objects.get(id=attempt.channel_endpoint_id)
    message = MessageVersion.objects.select_related("page_version").get(
        id=attempt.message_version_id
    )
    provider, _capabilities = _resolve_submission_provider(
        registry,
        journey_mode=journey.execution_mode,
        provider_id=provider_id,
    )
    profile = journey.account_profile
    live = journey.execution_mode == ExecutionMode.LIVE
    try:
        target = TargetAccount(
            execution_mode=(ProviderExecutionMode.LIVE if live else ProviderExecutionMode.DRY_RUN),
            scenario_id=None if live else _scenario_ref(journey, endpoint),
            account_key=journey.normalized_account_key,
            legal_name=profile["legal_name"],
            geographic_region=profile["geographic_region"],
            account_type=journey.account_type,
            evidence_refs=tuple(
                sorted(journey.evidence_objects.values_list("evidence_ref", flat=True))
            )[:8],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliveryApplicationError(
            "PROVIDER_ENDPOINT_REDISCOVERY_CONTEXT_INVALID",
            "persisted Journey cannot reconstruct the provider discovery request",
        ) from exc
    try:
        candidates = tuple(provider.discover(target))
        matches = tuple(
            candidate
            for candidate in candidates
            if candidate.endpoint_id == endpoint.provider_endpoint_ref
        )
        if len(matches) != 1:
            _fail(
                "PROVIDER_ENDPOINT_REDISCOVERY_MISMATCH",
                "fresh Worker did not rediscover exactly one persisted endpoint",
            )
        provider_endpoint = matches[0]
        if (
            provider_endpoint.provider_id != provider_id
            or provider_endpoint.account_key != journey.normalized_account_key
            or provider_endpoint.endpoint_type.value != endpoint.endpoint_type
            or provider_endpoint.normalized_endpoint != endpoint.normalized_endpoint
            or provider_endpoint.source_ref != endpoint.source_ref
            or provider_endpoint.authorization_basis.value != endpoint.authorization_basis
            or provider_endpoint.content_hash != endpoint.content_hash
            or provider_endpoint.simulation != journey.simulation
        ):
            _fail(
                "PROVIDER_ENDPOINT_REDISCOVERY_MISMATCH",
                "rediscovered provider endpoint differs from the persisted immutable fence",
            )
        validation = provider.validate(provider_endpoint)
    except Exception as exc:
        if isinstance(exc, DeliveryApplicationError):
            raise
        raise _provider_error(exc, "PROVIDER_ENDPOINT_REVALIDATION_FAILED") from exc
    if (
        validation.endpoint_id != endpoint.provider_endpoint_ref
        or validation.provider_id != provider_id
        or validation.status.value != endpoint.status
        or tuple(validation.reason_codes) != tuple(endpoint.reason_codes)
        or validation.validated_at != endpoint.validated_at
        or validation.valid_until != endpoint.valid_until
        or validation.content_hash
        != canonical_sha256(validation.model_dump(mode="python", exclude={"content_hash"}))
    ):
        _fail(
            "PROVIDER_ENDPOINT_REVALIDATION_MISMATCH",
            "fresh Worker validation differs from the persisted endpoint fence",
        )
    prepared = _call_prepare(
        registry=registry,
        provider_id=provider_id,
        journey=journey,
        endpoint=endpoint,
        page=message.page_version,
        message=message,
        logical_operation_id=attempt.logical_operation_id,
        action_version=attempt.action_version,
        idempotency_key=attempt.idempotency_key,
        sender_identity_ref=sender_identity_ref,
        business_offset_seconds=_scenario_business_offset(
            journey=journey,
            business_at=attempt.prepared_at,
        ),
    )
    if prepared.prepared.prepared_delivery_id != attempt.prepared_delivery_ref:
        _fail(
            "PREPARED_DELIVERY_REF_MISMATCH",
            "provider preparation no longer matches persisted intent",
        )
    return prepared


def _claim_attempt(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    prepared: PreparedDelivery,
    provider_binding_version: str,
    provider_capabilities,
    currency: str,
    now: datetime,
) -> DeliveryAttempt:
    current_snapshot_fence = _lock_current_snapshot_before_delivery_graph(
        organization_id=organization_id,
        attempt_id=attempt_id,
    )
    graph = _lock_delivery_graph(organization_id=organization_id, attempt_id=attempt_id)
    attempt = graph.attempt
    if attempt.status != DeliveryAttemptStatus.PREPARED:
        return attempt
    effective_now = (
        _database_clock_now() if graph.journey.execution_mode == ExecutionMode.LIVE else now
    )
    _assert_runtime_fences(
        graph,
        provider_binding_version=provider_binding_version,
        now=effective_now,
        current_snapshot_fence=current_snapshot_fence,
    )
    # The parent Journey is already locked and the latch is immutable.  A
    # SELECT FOR UPDATE here would require an unnecessary UPDATE grant for the
    # least-privilege Worker role.
    if AutomationStopLatch.objects.filter(journey=graph.journey).exists():
        _fail("AUTOMATION_STOP_LATCH_ACTIVE", "Journey has an active automation stop latch")
    if _active_suppression_exists(graph, now=effective_now):
        _fail("SUPPRESSION_ACTIVE", "account/channel is actively suppressed")
    if (
        DeliveryAttempt.objects.select_for_update()
        .filter(
            journey=graph.journey,
            logical_operation_id=attempt.logical_operation_id,
            action_version=attempt.action_version,
            status__in=[
                DeliveryAttemptStatus.SUBMITTED,
                DeliveryAttemptStatus.SENT,
                DeliveryAttemptStatus.DELIVERED,
                DeliveryAttemptStatus.UNKNOWN,
            ],
        )
        .exclude(id=attempt.id)
        .exists()
    ):
        _fail("DUPLICATE_DELIVERY", "another attempt already owns this logical action")
    amount = _fee_amount(provider_capabilities.fee_micros_per_send)
    budget, frequency = _reserve_budget_and_frequency(
        graph,
        amount=amount,
        currency=currency,
        provider_daily_limit=provider_capabilities.daily_limit,
        now=effective_now,
    )
    campaign_authorization = _assert_campaign_delivery_authorization(
        graph,
        amount=amount,
        now=effective_now,
    )
    graph.journey.latest_delivery_attempt = attempt
    graph.journey.version += 1
    graph.journey.save(update_fields=["latest_delivery_attempt", "version", "updated_at"])
    fence_document = _authorization_fence_document(
        graph,
        prepared=prepared,
        provider_capabilities=provider_capabilities,
        budget=budget,
        frequency=frequency,
        current_snapshot_fence=current_snapshot_fence,
        campaign_authorization=campaign_authorization,
    )
    attempt.authorization_fence_document = fence_document
    attempt.authorization_fence_version = AUTHORIZATION_FENCE_VERSION
    attempt.authorization_fence = canonical_sha256(fence_document)
    attempt.status = DeliveryAttemptStatus.SUBMITTED
    attempt.attempt_count += 1
    attempt.submitted_at = effective_now
    attempt.error_code = ""
    attempt.save(
        update_fields=[
            "authorization_fence",
            "authorization_fence_version",
            "authorization_fence_document",
            "status",
            "attempt_count",
            "submitted_at",
            "error_code",
            "updated_at",
        ]
    )
    return attempt


def _set_unknown_after_provider_error(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    error_code: str,
) -> DeliveryAttempt:
    with transaction.atomic():
        attempt = DeliveryAttempt.objects.select_for_update().get(
            id=attempt_id,
            organization_id=organization_id,
        )
        if attempt.status in {DeliveryAttemptStatus.SENT, DeliveryAttemptStatus.DELIVERED}:
            return attempt
        attempt.status = DeliveryAttemptStatus.UNKNOWN
        attempt.error_code = error_code[:128]
        attempt.save(update_fields=["status", "error_code", "updated_at"])
        from experiments.clock_services import record_delivery_clock_checkpoint

        record_delivery_clock_checkpoint(attempt)
        return attempt


def _finalize_reservations(
    *,
    attempt: DeliveryAttempt,
    status: str,
    now: datetime,
) -> None:
    if status in {DeliveryAttemptStatus.SENT, DeliveryAttemptStatus.DELIVERED}:
        reservation_status = ReservationStatus.COMMITTED
        timestamp_field = "committed_at"
    elif status == DeliveryAttemptStatus.FAILED:
        reservation_status = ReservationStatus.RELEASED
        timestamp_field = "released_at"
    else:
        return
    for model in (BudgetReservation, FrequencyReservation):
        reservation = model.objects.select_for_update().get(
            delivery_attempt=attempt,
        )
        if reservation.status == reservation_status:
            continue
        reservation.status = reservation_status
        setattr(reservation, timestamp_field, now)
        reservation.save(update_fields=["status", timestamp_field, "updated_at"])


def _apply_provider_status(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    provider_id: str,
    status: DeliveryStatusCode,
    provider_delivery_ref: str,
    provider_receipt_ref: str,
    provider_receipt_hash: str,
    now: datetime,
    request_id: str,
) -> DeliveryAttempt:
    mapped_status = DeliveryAttemptStatus(status.value)
    with transaction.atomic():
        attempt = (
            DeliveryAttempt.objects.select_for_update()
            .select_related("journey")
            .get(id=attempt_id, organization_id=organization_id)
        )
        if attempt.provider_delivery_ref and attempt.provider_delivery_ref != provider_delivery_ref:
            _fail("PROVIDER_DELIVERY_REF_CONFLICT", "provider delivery reference changed")
        attempt.provider_delivery_ref = provider_delivery_ref
        if provider_receipt_ref:
            if (
                attempt.provider_receipt_ref
                and attempt.provider_receipt_ref != provider_receipt_ref
            ):
                _fail("PROVIDER_RECEIPT_REF_CONFLICT", "provider receipt reference changed")
            attempt.provider_receipt_ref = provider_receipt_ref
        if mapped_status in {
            DeliveryAttemptStatus.SENT,
            DeliveryAttemptStatus.DELIVERED,
            DeliveryAttemptStatus.FAILED,
        }:
            if not provider_receipt_hash:
                _fail("PROVIDER_RECEIPT_HASH_MISSING", "terminal provider receipt has no hash")
            if (
                attempt.provider_receipt_hash
                and attempt.provider_receipt_hash != provider_receipt_hash
            ):
                _fail("PROVIDER_RECEIPT_HASH_CONFLICT", "provider receipt hash changed")
            attempt.provider_receipt_hash = provider_receipt_hash
        attempt.status = mapped_status
        attempt.error_code = (
            "" if mapped_status != DeliveryAttemptStatus.FAILED else "PROVIDER_FAILED"
        )
        if mapped_status in {DeliveryAttemptStatus.DELIVERED, DeliveryAttemptStatus.FAILED}:
            attempt.completed_at = now
        attempt.save(
            update_fields=[
                "provider_delivery_ref",
                "provider_receipt_ref",
                "provider_receipt_hash",
                "status",
                "error_code",
                "completed_at",
                "updated_at",
            ]
        )
        _finalize_reservations(attempt=attempt, status=mapped_status, now=now)
        journey = ProspectJourney.objects.select_for_update().get(id=attempt.journey_id)
        if mapped_status in {DeliveryAttemptStatus.SENT, DeliveryAttemptStatus.DELIVERED}:
            if journey.status == JourneyStatus.DELIVERY_READY:
                _apply_transition_locked(
                    journey,
                    JourneyStatus.SENT,
                    reason_code=f"{provider_id}:DELIVERY_ACCEPTED",
                    request_id=request_id,
                )
        elif mapped_status == DeliveryAttemptStatus.FAILED and journey.status in {
            JourneyStatus.DELIVERY_READY,
            JourneyStatus.SENT,
        }:
            _apply_transition_locked(
                journey,
                JourneyStatus.DELIVERY_FAILED,
                reason_code=f"{provider_id}:DELIVERY_FAILED",
                request_id=request_id,
            )
        if mapped_status == DeliveryAttemptStatus.DELIVERED:
            from experiments.clock_services import record_delivery_clock_checkpoint

            record_delivery_clock_checkpoint(attempt)
        return attempt


def _validate_delivery_result(
    result: DeliveryResult,
    *,
    provider_id: str,
    prepared: PreparedDelivery,
) -> None:
    # The result's simulation flag must match the prepared delivery it claims:
    # DRY_RUN prepares expect a simulation receipt, LIVE prepares expect a real
    # one (the client's Campaign authorization has already been re-verified).
    if (
        result.provider_id != provider_id
        or result.prepared_delivery_id != prepared.prepared_delivery_id
        or result.simulation != prepared.simulation
    ):
        _fail("PROVIDER_DELIVERY_RESULT_SCOPE_MISMATCH", "provider result scope is invalid")
    # A simulation provider must never claim a customer-side effect; a real
    # provider may report one (the send itself), so only DRY_RUN is bounded.
    if prepared.simulation and result.customer_side_effect_count != 0:
        _fail(
            "DRY_RUN_EXTERNAL_SIDE_EFFECT_DETECTED",
            "simulation provider reported a customer-side effect",
        )
    expected_hash = canonical_sha256(result.model_dump(mode="python", exclude={"content_hash"}))
    if result.content_hash != expected_hash:
        _fail("PROVIDER_DELIVERY_RESULT_HASH_MISMATCH", "provider result hash is invalid")


def submit_delivery_attempt(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    provider_id: str,
    provider_binding_version: str,
    sender_identity_ref: str,
    provider_registry: ProviderRegistry,
    currency: str = "CNY",
    submitted_at: datetime | None = None,
    request_id: str = "",
) -> DeliveryAttemptResult:
    """Claim a PREPARED attempt, call the provider, and persist its receipt."""

    now = submitted_at or timezone.now()
    currency = currency.upper()
    if len(currency) != 3 or not currency.isalpha():
        _fail("DELIVERY_CURRENCY_INVALID", "currency must be a three-letter code")
    try:
        seed = DeliveryAttempt.objects.get(id=attempt_id, organization_id=organization_id)
    except DeliveryAttempt.DoesNotExist:
        _fail("DELIVERY_ATTEMPT_NOT_FOUND", "delivery attempt was not found")
    if seed.status in {
        DeliveryAttemptStatus.SENT,
        DeliveryAttemptStatus.DELIVERED,
        DeliveryAttemptStatus.FAILED,
    }:
        return _result(seed, created=False)
    if seed.status == DeliveryAttemptStatus.UNKNOWN:
        _fail("DELIVERY_RECOVERY_REQUIRED", "UNKNOWN attempts must use recovery")
    if seed.status == DeliveryAttemptStatus.SUBMITTED and seed.provider_delivery_ref:
        return recover_delivery_attempt(
            organization_id=organization_id,
            attempt_id=attempt_id,
            provider_id=provider_id,
            provider_binding_version=provider_binding_version,
            sender_identity_ref=sender_identity_ref,
            provider_registry=provider_registry,
            recovered_at=now,
            request_id=request_id,
        )
    prepared_inputs = _prepare_from_attempt(
        registry=provider_registry,
        provider_id=provider_id,
        attempt=seed,
        sender_identity_ref=sender_identity_ref,
    )
    provider, capabilities = _resolve_submission_provider(
        provider_registry,
        journey_mode=seed.execution_mode,
        provider_id=provider_id,
    )
    with transaction.atomic():
        claimed = _claim_attempt(
            organization_id=organization_id,
            attempt_id=attempt_id,
            prepared=prepared_inputs.prepared,
            provider_binding_version=provider_binding_version,
            provider_capabilities=capabilities,
            currency=currency,
            now=now,
        )
    if claimed.status in {
        DeliveryAttemptStatus.SENT,
        DeliveryAttemptStatus.DELIVERED,
        DeliveryAttemptStatus.FAILED,
    }:
        return _result(claimed, created=False)
    if claimed.status != DeliveryAttemptStatus.SUBMITTED:
        _fail("DELIVERY_CLAIM_STATE_INVALID", "attempt did not reach SUBMITTED")
    try:
        delivery = provider.send(prepared_inputs.prepared)
        _validate_delivery_result(
            delivery,
            provider_id=provider_id,
            prepared=prepared_inputs.prepared,
        )
    except DeliveryApplicationError:
        _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code="DRY_RUN_PROVIDER_RESULT_INVALID",
        )
        raise
    except Exception as exc:
        unknown = _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code=f"PROVIDER_SEND_EXCEPTION:{type(exc).__name__}",
        )
        return _result(unknown, created=False)
    applied = _apply_provider_status(
        organization_id=organization_id,
        attempt_id=attempt_id,
        provider_id=provider_id,
        status=delivery.status,
        provider_delivery_ref=delivery.delivery_id,
        provider_receipt_ref=delivery.provider_receipt_ref,
        provider_receipt_hash=delivery.content_hash,
        now=delivery.accepted_at,
        request_id=request_id,
    )
    return _result(applied, created=False)


def _apply_poll_status(
    *,
    organization_id: UUID,
    attempt: DeliveryAttempt,
    provider_id: str,
    result: DeliveryStatusResult,
    now: datetime,
    request_id: str,
) -> DeliveryAttempt:
    if (
        result.provider_id != provider_id
        or result.delivery_id != attempt.provider_delivery_ref
        or result.simulation != attempt.journey.simulation
    ):
        _fail("PROVIDER_POLL_RESULT_SCOPE_MISMATCH", "provider poll result scope is invalid")
    expected_hash = canonical_sha256(result.model_dump(mode="python", exclude={"content_hash"}))
    if result.content_hash != expected_hash:
        _fail("PROVIDER_POLL_RESULT_HASH_MISMATCH", "provider poll result hash is invalid")
    return _apply_provider_status(
        organization_id=organization_id,
        attempt_id=attempt.id,
        provider_id=provider_id,
        status=result.status,
        provider_delivery_ref=result.delivery_id,
        provider_receipt_ref=attempt.provider_receipt_ref,
        provider_receipt_hash=result.content_hash,
        now=result.checked_at,
        request_id=request_id,
    )


def recover_delivery_attempt(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    provider_id: str,
    provider_binding_version: str,
    sender_identity_ref: str,
    provider_registry: ProviderRegistry,
    recovered_at: datetime | None = None,
    request_id: str = "",
) -> DeliveryAttemptResult:
    """Reconcile a crash window without creating a second outbound intent.

    A known provider delivery is *always* polled.  Without a provider reference,
    recovery may reissue only the exact persisted prepared object and exact
    idempotency key; no replacement key or logical operation is accepted.
    """

    now = recovered_at or timezone.now()
    try:
        attempt = DeliveryAttempt.objects.get(id=attempt_id, organization_id=organization_id)
    except DeliveryAttempt.DoesNotExist:
        _fail("DELIVERY_ATTEMPT_NOT_FOUND", "delivery attempt was not found")
    if attempt.status in {
        DeliveryAttemptStatus.SENT,
        DeliveryAttemptStatus.DELIVERED,
        DeliveryAttemptStatus.FAILED,
    }:
        return _result(attempt, created=False)
    if attempt.status not in {DeliveryAttemptStatus.SUBMITTED, DeliveryAttemptStatus.UNKNOWN}:
        _fail("DELIVERY_NOT_RECOVERABLE", "only SUBMITTED or UNKNOWN attempts can recover")
    if not attempt.authorization_fence:
        _fail("DELIVERY_AUTHORIZATION_FENCE_MISSING", "submitted attempt has no claim fence")
    provider, _capabilities = _resolve_submission_provider(
        provider_registry,
        journey_mode=attempt.execution_mode,
        provider_id=provider_id,
    )
    if attempt.provider_delivery_ref:
        try:
            polled = provider.poll(attempt.provider_delivery_ref)
            applied = _apply_poll_status(
                organization_id=organization_id,
                attempt=attempt,
                provider_id=provider_id,
                result=polled,
                now=now,
                request_id=request_id,
            )
        except DeliveryApplicationError:
            raise
        except Exception as exc:
            unknown = _set_unknown_after_provider_error(
                organization_id=organization_id,
                attempt_id=attempt_id,
                error_code=f"PROVIDER_POLL_EXCEPTION:{type(exc).__name__}",
            )
            return _result(unknown, created=False)
        return _result(applied, created=False)

    _validate_resend_authorization_fence(attempt)
    if attempt.provider_binding_version != provider_binding_version:
        _fail("PROVIDER_BINDING_VERSION_MISMATCH", "recovery cannot switch provider binding")
    prepared_inputs = _prepare_from_attempt(
        registry=provider_registry,
        provider_id=provider_id,
        attempt=attempt,
        sender_identity_ref=sender_identity_ref,
    )
    with transaction.atomic():
        locked = DeliveryAttempt.objects.select_for_update().get(id=attempt.id)
        if locked.provider_delivery_ref:
            _fail("DELIVERY_RECOVERY_RACE", "provider reference appeared; retry recovery to poll")
        if locked.status not in {DeliveryAttemptStatus.SUBMITTED, DeliveryAttemptStatus.UNKNOWN}:
            return _result(locked, created=False)
        locked.attempt_count += 1
        locked.error_code = ""
        locked.save(update_fields=["attempt_count", "error_code", "updated_at"])
    try:
        delivery = provider.send(prepared_inputs.prepared)
        _validate_delivery_result(
            delivery,
            provider_id=provider_id,
            prepared=prepared_inputs.prepared,
        )
    except DeliveryApplicationError:
        _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code="DRY_RUN_PROVIDER_RESULT_INVALID",
        )
        raise
    except Exception as exc:
        unknown = _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code=f"PROVIDER_SEND_EXCEPTION:{type(exc).__name__}",
        )
        return _result(unknown, created=False)
    applied = _apply_provider_status(
        organization_id=organization_id,
        attempt_id=attempt_id,
        provider_id=provider_id,
        status=delivery.status,
        provider_delivery_ref=delivery.delivery_id,
        provider_receipt_ref=delivery.provider_receipt_ref,
        provider_receipt_hash=delivery.content_hash,
        now=delivery.accepted_at,
        request_id=request_id,
    )
    return _result(applied, created=False)
