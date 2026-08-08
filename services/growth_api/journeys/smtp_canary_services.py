"""Controlled SANDBOX SMTP canary materialization and submission boundary.

This module is intentionally separate from the zero-side-effect DRY_RUN delivery
path.  It accepts only a complete, standard SANDBOX Journey lineage, freezes the
already-audited payload, persists a PREPARED ``DeliveryAttempt``, and permits a
provider call only after the attempt has crossed the transactional
``PREPARED -> SUBMITTED`` authorization fence.

The deployment binding is disabled by default.  LIVE and DRY_RUN are never
admitted here, and the SMTP adapter independently enforces an explicit recipient
allowlist plus its durable at-most-once send ledger.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn
from uuid import NAMESPACE_URL, UUID, uuid5

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaignStatus,
    GrowthProgram,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.models import (
    ProductMarketHypothesisStatus,
    ScenarioExecutionProfile,
    SimulationScenarioStatus,
)
from providers.contracts import (
    DeliveryCapability,
    DeliveryContent,
    DeliveryResult,
    DeliveryStatusCode,
    JourneyDeliveryContext,
    PreparedDelivery,
    canonical_sha256,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.errors import LiveProviderError
from providers.smtp_channel import (
    SMTP_CHANNEL_PROVIDER_ID,
    SMTP_CHANNEL_PROVIDER_VERSION,
    SmtpChannelConfig,
    SmtpCorporateEmailChannelProvider,
    SmtpTlsMode,
    SmtpTransport,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .delivery_services import (
    AUTHORIZATION_FENCE_SCHEMA,
    AUTHORIZATION_FENCE_VERSION,
    RUNNABLE_PROGRAM_STATUSES,
    _active_suppression_exists,
    _apply_provider_status,
    _fee_amount,
    _lock_delivery_graph,
    _reserve_budget_and_frequency,
    _set_unknown_after_provider_error,
)
from .models import (
    AutomationStopLatch,
    ChannelEndpoint,
    ChannelEndpointStatus,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    DeliveryReadiness,
    GateOutcome,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PageStatus,
    PolicyDecision,
    PolicyDecisionRecord,
    PolicyRecordStatus,
    ProspectJourney,
)
from .preparation_services import CLAIM_AUDIT_PASS_REASON_CODES, CLAIM_AUDIT_VERSION
from .smtp_services import (
    SMTP_PROVIDER_BINDING_VERSION,
    DjangoAuditedMessageResolver,
    DjangoCorporateEmailDirectory,
    DjangoPostgresSmtpDeliveryStore,
    SmtpPersistenceError,
    freeze_smtp_audited_message_payload,
)

SMTP_CANARY_OPERATION_VERSION = 1
SMTP_CANARY_FENCE_PURPOSE = "SANDBOX_ALLOWLIST_CANARY"


class SmtpCanaryApplicationError(ValueError):
    def __init__(self, reason_code: str, message: str, *, unavailable: bool = False) -> None:
        self.reason_code = reason_code
        self.message = message
        self.unavailable = unavailable
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class SmtpCanaryResult:
    attempt_id: UUID
    status: str
    created: bool
    replayed: bool


def _fail(reason_code: str, message: str, *, unavailable: bool = False) -> None:
    raise SmtpCanaryApplicationError(reason_code, message, unavailable=unavailable)


def _provider_failure(exc: Exception, fallback: str) -> NoReturn:
    reason_code = getattr(exc, "code", None) or getattr(exc, "reason_code", None) or fallback
    _fail(str(reason_code), "SMTP provider rejected the controlled canary operation")


def _setting(name: str):
    return getattr(settings, name, None)


def build_configured_sandbox_smtp_provider(
    *,
    organization_id: UUID,
    journey_id: UUID,
    transport: SmtpTransport | None = None,
    clock=None,
) -> SmtpCorporateEmailChannelProvider:
    """Build the sole admitted deployment SMTP binding, failing closed."""

    if _setting("GROWTH_SMTP_ENABLED") is not True:
        _fail("SMTP_PROVIDER_DISABLED", "SMTP is disabled by deployment policy", unavailable=True)
    if str(_setting("GROWTH_SMTP_EXECUTION_MODE") or "").upper() != ExecutionMode.SANDBOX:
        _fail(
            "SMTP_SANDBOX_BINDING_REQUIRED",
            "the controlled canary requires an explicit SANDBOX SMTP binding",
            unavailable=True,
        )
    if _setting("GROWTH_SMTP_LIVE_SEND_ENABLED") is True:
        _fail(
            "SMTP_LIVE_SWITCH_FORBIDDEN",
            "the SANDBOX canary cannot load a LIVE-enabled SMTP binding",
            unavailable=True,
        )
    allowlist = tuple(_setting("GROWTH_SMTP_SANDBOX_ALLOWLIST") or ())
    if not allowlist:
        _fail(
            "SMTP_SANDBOX_ALLOWLIST_REQUIRED",
            "the SANDBOX canary requires an explicit non-empty recipient allowlist",
            unavailable=True,
        )
    try:
        config = SmtpChannelConfig(
            execution_mode=ProviderExecutionMode.SANDBOX,
            host=_setting("GROWTH_SMTP_HOST") or "",
            port=_setting("GROWTH_SMTP_PORT"),
            tls_mode=SmtpTlsMode(str(_setting("GROWTH_SMTP_TLS_MODE") or "").upper()),
            username=_setting("GROWTH_SMTP_USERNAME") or "",
            password=_setting("GROWTH_SMTP_PASSWORD") or "",
            sender_address=_setting("GROWTH_SMTP_SENDER_ADDRESS") or "",
            sender_display_name=_setting("GROWTH_SMTP_SENDER_DISPLAY_NAME") or "",
            sender_identity_ref=_setting("GROWTH_SMTP_SENDER_IDENTITY_REF") or "",
            reply_to_address=_setting("GROWTH_SMTP_REPLY_TO_ADDRESS") or "",
            regions=tuple(_setting("GROWTH_SMTP_REGIONS") or ()),
            daily_limit=_setting("GROWTH_SMTP_DAILY_LIMIT"),
            timeout_seconds=_setting("GROWTH_SMTP_TIMEOUT_SECONDS"),
            sandbox_allowlist=allowlist,
            live_send_enabled=False,
        )
    except (TypeError, ValueError) as exc:
        raise SmtpCanaryApplicationError(
            "SMTP_CONFIGURATION_INVALID",
            "enabled SANDBOX SMTP configuration is incomplete or invalid",
            unavailable=True,
        ) from exc
    return SmtpCorporateEmailChannelProvider(
        config=config,
        directory=DjangoCorporateEmailDirectory(
            organization_id=organization_id,
            journey_id=journey_id,
            clock=clock,
        ),
        message_resolver=DjangoAuditedMessageResolver(
            organization_id=organization_id,
            clock=clock,
        ),
        delivery_store=DjangoPostgresSmtpDeliveryStore(
            organization_id=organization_id,
            clock=clock,
        ),
        transport=transport,
        now=clock,
    )


def _assert_provider_admitted(provider: SmtpCorporateEmailChannelProvider):
    try:
        capabilities = provider.capabilities()
    except Exception as exc:
        _provider_failure(exc, "SMTP_CAPABILITIES_UNAVAILABLE")
    descriptor = capabilities.descriptor
    if (
        descriptor.provider_id != SMTP_CHANNEL_PROVIDER_ID
        or descriptor.provider_version != SMTP_CHANNEL_PROVIDER_VERSION
        or descriptor.supported_modes != (ProviderExecutionMode.SANDBOX,)
        or descriptor.simulation
        or not descriptor.network_access
        or not descriptor.customer_side_effects
        or capabilities.delivery_capability is not DeliveryCapability.SANDBOX_ALLOWLIST
        or not capabilities.official_or_authorized_interface
        or capabilities.requires_captcha
        or not capabilities.supports_unsubscribe
        or capabilities.daily_limit < 1
    ):
        _fail("SMTP_PROVIDER_CAPABILITY_NOT_ADMITTED", "SMTP capability fence is not SANDBOX")
    return capabilities


def _load_inputs(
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
            "campaign__team",
            "campaign__mandate",
            "campaign__hypothesis",
            "campaign__product_snapshot",
            "campaign__runtime_binding",
            "campaign__experiment",
            "campaign__growth_program",
            "product_snapshot",
            "runtime_binding",
            "mandate",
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
        wanted_policy_id = policy_decision_id or journey.latest_policy_decision_id
        policy = PolicyDecisionRecord.objects.get(
            id=wanted_policy_id,
            organization_id=organization_id,
            journey_id=journey_id,
        )
    except (
        ProspectJourney.DoesNotExist,
        ChannelEndpoint.DoesNotExist,
        MessageVersion.DoesNotExist,
        PolicyDecisionRecord.DoesNotExist,
    ) as exc:
        raise SmtpCanaryApplicationError(
            "SMTP_CANARY_INPUT_NOT_FOUND",
            "the organization-scoped SANDBOX delivery inputs were not found",
        ) from exc
    return journey, endpoint, message.page_version, message, policy


def _same_scope(subject, journey: ProspectJourney) -> bool:
    return (
        subject.organization_id == journey.organization_id
        and subject.execution_mode == journey.execution_mode
        and subject.simulation == journey.simulation
        and subject.scenario_id == journey.scenario_id
        and subject.correlation_id == journey.correlation_id
    )


def _assert_sandbox_ready(
    *,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    page,
    message: MessageVersion,
    policy: PolicyDecisionRecord,
    now: datetime,
) -> None:
    campaign = journey.campaign
    binding = journey.runtime_binding
    mandate = journey.mandate
    team = campaign.team
    parent = campaign.experiment or campaign.growth_program
    if (
        journey.execution_mode != ExecutionMode.SANDBOX
        or not journey.simulation
        or journey.scenario_id is None
    ):
        _fail("SMTP_SANDBOX_SCOPE_REQUIRED", "only SANDBOX simulation lineage is admitted")
    if (
        journey.scenario.execution_mode != ExecutionMode.SANDBOX
        or journey.scenario.execution_profile != ScenarioExecutionProfile.SANDBOX_CONTROLLED
        or journey.scenario.status != SimulationScenarioStatus.ACTIVE
    ):
        _fail("SMTP_SANDBOX_SCENARIO_INACTIVE", "SANDBOX_CONTROLLED Scenario must be ACTIVE")
    scoped = (
        campaign,
        campaign.hypothesis,
        campaign.product_snapshot,
        binding,
        endpoint,
        page,
        message,
        policy,
    )
    if parent is None or not all(_same_scope(subject, journey) for subject in scoped + (parent,)):
        _fail("SMTP_CANARY_LINEAGE_SCOPE_MISMATCH", "SANDBOX lineage scope is inconsistent")
    if (
        team.organization_id != journey.organization_id
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.execution_profile != ExecutionProfile.SANDBOX_CONTROLLED
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.activation_epoch != journey.activation_epoch
        or binding.generation != journey.binding_generation
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
    ):
        _fail("SMTP_CANARY_RUNTIME_FENCE_MISMATCH", "runtime binding is not active and current")
    if (
        mandate.execution_mode != ExecutionMode.SANDBOX
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != journey.mandate_version
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or endpoint.endpoint_type not in set(mandate.allowed_channels)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail("SMTP_CANARY_MANDATE_FENCE_MISMATCH", "active Mandate does not authorize delivery")
    if campaign.status != AutopilotCampaignStatus.RUNNING or campaign.id != journey.campaign_id:
        _fail("SMTP_CANARY_CAMPAIGN_NOT_RUNNABLE", "Campaign is not RUNNING")
    parent_running = (
        isinstance(parent, MarketExperiment)
        and campaign.experiment_id == parent.id
        and parent.status == MarketExperimentStatus.RUNNING
    ) or (
        isinstance(parent, GrowthProgram)
        and campaign.growth_program_id == parent.id
        and parent.status in RUNNABLE_PROGRAM_STATUSES
    )
    if not parent_running:
        _fail("SMTP_CANARY_PARENT_NOT_RUNNABLE", "Campaign parent is not runnable")
    if campaign.hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail("SMTP_CANARY_HYPOTHESIS_NOT_TESTABLE", "product-market hypothesis is not testable")
    if (
        campaign.hypothesis_id != journey.hypothesis_id
        or campaign.product_snapshot_id != journey.product_snapshot_id
        or parent.product_snapshot_id != journey.product_snapshot_id
    ):
        _fail("SMTP_CANARY_PRODUCT_LINEAGE_MISMATCH", "product lineage is inconsistent")
    if (
        journey.status != JourneyStatus.DELIVERY_READY
        or journey.delivery_readiness != DeliveryReadiness.READY
        or journey.account_gate_status != GateOutcome.PASS
        or journey.priority_band not in {"A", "B"}
    ):
        _fail("SMTP_CANARY_JOURNEY_NOT_READY", "Journey is not deterministically send-ready")
    if (
        endpoint.provider_binding_version != SMTP_PROVIDER_BINDING_VERSION
        or endpoint.provider_scenario_ref != str(journey.scenario_id)
        or endpoint.status != ChannelEndpointStatus.VALID
        or endpoint.validated_at is None
        or endpoint.validated_at > now
        or endpoint.valid_until is None
        or endpoint.valid_until <= now
    ):
        _fail("SMTP_CANARY_ENDPOINT_NOT_READY", "corporate email endpoint is not current")
    if (
        journey.personalized_page_version_id != page.id
        or page.journey_id != journey.id
        or page.campaign_id != campaign.id
        or page.product_snapshot_id != journey.product_snapshot_id
        or page.status != PageStatus.READY
        or page.ready_at is None
        or page.ready_at > now
        or page.expires_at <= now
        or page.public_access
        or not page.content_ref.startswith("https://")
    ):
        _fail(
            "SMTP_CANARY_PAGE_NOT_READY", "current Showra page is not READY, private, and current"
        )
    if (
        message.journey_id != journey.id
        or message.page_version_id != page.id
        or message.status != MessageStatus.READY
        or message.audited_at is None
        or message.audited_at > now
        or message.claim_audit_version != CLAIM_AUDIT_VERSION
        or tuple(message.audit_reason_codes) != CLAIM_AUDIT_PASS_REASON_CODES
    ):
        _fail("SMTP_CANARY_MESSAGE_NOT_READY", "message is not READY with the current Claim audit")
    message_claims = {str(item) for item in message.approved_claim_refs}
    page_claims = {str(item) for item in page.approved_claim_refs}
    snapshot_claims = {
        str(item.get("claim_id"))
        for item in journey.product_snapshot.approved_claims
        if isinstance(item, dict)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
    }
    if (
        not message_claims
        or message_claims != page_claims
        or not message_claims.issubset(snapshot_claims)
    ):
        _fail("SMTP_CANARY_CLAIM_SET_INVALID", "message/page Claims are not approved by snapshot")
    if (
        journey.latest_policy_decision_id != policy.id
        or policy.decision != PolicyDecision.ALLOW
        or policy.status != PolicyRecordStatus.ACTIVE
        or policy.valid_until <= now
    ):
        _fail("SMTP_CANARY_POLICY_NOT_ALLOW", "latest policy decision is not active ALLOW")
    if AutomationStopLatch.objects.filter(journey=journey).exists():
        _fail("SMTP_CANARY_STOP_LATCH_ACTIVE", "Journey automation stop latch is active")


def _context(
    *, journey: ProspectJourney, endpoint: ChannelEndpoint, operation_id: UUID, idempotency_key: str
) -> JourneyDeliveryContext:
    return JourneyDeliveryContext(
        execution_mode=ProviderExecutionMode.SANDBOX,
        scenario_id=str(journey.scenario_id),
        organization_id=str(journey.organization_id),
        journey_id=str(journey.id),
        campaign_id=str(journey.campaign_id),
        channel_endpoint_id=endpoint.provider_endpoint_ref,
        runtime_binding_id=str(journey.runtime_binding_id),
        activation_epoch=journey.activation_epoch,
        binding_generation=journey.binding_generation,
        logical_operation_id=str(operation_id),
        action_version=SMTP_CANARY_OPERATION_VERSION,
        idempotency_key=idempotency_key,
        business_offset_seconds=0,
    )


def _content(*, page, message: MessageVersion, sender_identity_ref: str) -> DeliveryContent:
    return DeliveryContent(
        page_version_id=page.provider_page_version_ref,
        page_content_hash=page.content_hash,
        message_version_id=str(message.id),
        message_content_hash=message.content_hash,
        approved_claim_refs=tuple(str(item) for item in message.approved_claim_refs),
        sender_identity_ref=sender_identity_ref,
        unsubscribe_supported=True,
    )


def _assert_prepared(
    prepared: PreparedDelivery,
    *,
    journey: ProspectJourney,
    endpoint: ChannelEndpoint,
    operation_id: UUID,
    idempotency_key: str,
) -> None:
    expected = {
        "provider_id": SMTP_CHANNEL_PROVIDER_ID,
        "execution_mode": ProviderExecutionMode.SANDBOX,
        "scenario_id": str(journey.scenario_id),
        "organization_id": str(journey.organization_id),
        "journey_id": str(journey.id),
        "endpoint_id": endpoint.provider_endpoint_ref,
        "logical_operation_id": str(operation_id),
        "action_version": SMTP_CANARY_OPERATION_VERSION,
        "idempotency_key": idempotency_key,
        "business_offset_seconds": 0,
        "simulation": True,
    }
    if any(getattr(prepared, field) != value for field, value in expected.items()):
        _fail("SMTP_CANARY_PREPARED_SCOPE_MISMATCH", "prepared SMTP envelope changed scope")


def _operation_id(*, organization_id: UUID, journey_id: UUID, idempotency_key: str) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"showra-growth:sandbox-smtp-canary:{organization_id}:{journey_id}:{idempotency_key}",
    )


def materialize_sandbox_smtp_canary(
    *,
    organization_id: UUID,
    journey_id: UUID,
    channel_endpoint_id: UUID,
    message_version_id: UUID,
    message_document: Mapping[str, object],
    unsubscribe_url: str,
    idempotency_key: str,
    policy_decision_id: UUID | None = None,
    provider: SmtpCorporateEmailChannelProvider | None = None,
    materialized_at: datetime | None = None,
    actor=None,
    request_id: str = "",
) -> SmtpCanaryResult:
    """Freeze audited content and materialize exactly one PREPARED intent."""

    now = materialized_at or timezone.now()
    journey, endpoint, page, message, policy = _load_inputs(
        organization_id=organization_id,
        journey_id=journey_id,
        channel_endpoint_id=channel_endpoint_id,
        message_version_id=message_version_id,
        policy_decision_id=policy_decision_id,
    )
    _assert_sandbox_ready(
        journey=journey,
        endpoint=endpoint,
        page=page,
        message=message,
        policy=policy,
        now=now,
    )
    effective_provider = provider or build_configured_sandbox_smtp_provider(
        organization_id=organization_id,
        journey_id=journey_id,
    )
    _assert_provider_admitted(effective_provider)
    sender_identity_ref = effective_provider.sender_identity_ref
    try:
        freeze_smtp_audited_message_payload(
            organization_id=organization_id,
            message_version_id=message.id,
            channel_endpoint_id=endpoint.id,
            message_document=message_document,
            page_url=page.content_ref,
            unsubscribe_url=unsubscribe_url,
            sender_identity_ref=sender_identity_ref,
            frozen_at=now,
        )
    except SmtpPersistenceError as exc:
        _provider_failure(exc, "SMTP_CANARY_PAYLOAD_FREEZE_FAILED")
    operation_id = _operation_id(
        organization_id=organization_id,
        journey_id=journey_id,
        idempotency_key=idempotency_key,
    )
    existing = DeliveryAttempt.objects.filter(
        organization_id=organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        scenario_id=journey.scenario_id,
        idempotency_key=idempotency_key,
    ).first()
    if existing is not None:
        if (
            existing.journey_id != journey.id
            or existing.logical_operation_id != operation_id
            or existing.channel_endpoint_id != endpoint.id
            or existing.message_version_id != message.id
            or existing.policy_decision_id != policy.id
            or existing.provider_binding_version != SMTP_PROVIDER_BINDING_VERSION
        ):
            _fail("SMTP_CANARY_IDEMPOTENCY_KEY_REUSED", "Idempotency-Key has different inputs")
        return SmtpCanaryResult(existing.id, existing.status, False, True)
    context = _context(
        journey=journey,
        endpoint=endpoint,
        operation_id=operation_id,
        idempotency_key=idempotency_key,
    )
    content = _content(page=page, message=message, sender_identity_ref=sender_identity_ref)
    try:
        prepared = effective_provider.prepare(context, content)
    except Exception as exc:
        _provider_failure(exc, "SMTP_CANARY_PREPARE_FAILED")
    _assert_prepared(
        prepared,
        journey=journey,
        endpoint=endpoint,
        operation_id=operation_id,
        idempotency_key=idempotency_key,
    )
    try:
        with transaction.atomic():
            locked_journey = ProspectJourney.objects.select_for_update().get(
                id=journey.id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.SANDBOX,
                simulation=True,
                scenario_id=journey.scenario_id,
            )
            existing = DeliveryAttempt.objects.filter(
                organization_id=organization_id,
                execution_mode=ExecutionMode.SANDBOX,
                scenario_id=journey.scenario_id,
                idempotency_key=idempotency_key,
            ).first()
            if existing is not None:
                if (
                    existing.journey_id != locked_journey.id
                    or existing.logical_operation_id != operation_id
                ):
                    _fail("SMTP_CANARY_IDEMPOTENCY_KEY_REUSED", "concurrent key has other inputs")
                return SmtpCanaryResult(existing.id, existing.status, False, True)
            attempt = DeliveryAttempt.objects.create(
                organization_id=organization_id,
                execution_mode=ExecutionMode.SANDBOX,
                correlation_id=journey.correlation_id,
                simulation=True,
                scenario_id=journey.scenario_id,
                journey=locked_journey,
                runtime_binding_id=journey.runtime_binding_id,
                activation_epoch=journey.activation_epoch,
                binding_generation=journey.binding_generation,
                channel_endpoint=endpoint,
                message_version=message,
                policy_decision=policy,
                provider_binding_version=SMTP_PROVIDER_BINDING_VERSION,
                logical_operation_id=operation_id,
                action_version=SMTP_CANARY_OPERATION_VERSION,
                idempotency_key=idempotency_key,
                authorization_fence="",
                authorization_fence_version=0,
                authorization_fence_document={},
                prepared_delivery_ref=prepared.prepared_delivery_id,
                status=DeliveryAttemptStatus.PREPARED,
                attempt_count=0,
                prepared_at=now,
            )
            AuditEvent.objects.create(
                organization_id=organization_id,
                execution_mode=ExecutionMode.SANDBOX,
                actor_type=ActorType.USER if getattr(actor, "pk", None) else ActorType.SYSTEM,
                actor_id=str(getattr(actor, "pk", "") or ""),
                action="sandbox_smtp_canary.materialized",
                entity_type="DeliveryAttempt",
                entity_id=attempt.id,
                before=None,
                after={
                    "status": DeliveryAttemptStatus.PREPARED,
                    "idempotency_key": idempotency_key,
                },
                request_id=request_id,
            )
    except IntegrityError as exc:
        existing = DeliveryAttempt.objects.filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.SANDBOX,
            scenario_id=journey.scenario_id,
            idempotency_key=idempotency_key,
        ).first()
        if existing is not None and existing.journey_id == journey.id:
            return SmtpCanaryResult(existing.id, existing.status, False, True)
        raise SmtpCanaryApplicationError(
            "SMTP_CANARY_MATERIALIZATION_CONFLICT",
            "concurrent canary materialization conflicted",
        ) from exc
    return SmtpCanaryResult(attempt.id, attempt.status, True, False)


def _prepare_from_attempt(
    *,
    attempt: DeliveryAttempt,
    provider: SmtpCorporateEmailChannelProvider,
) -> PreparedDelivery:
    journey = ProspectJourney.objects.select_related("personalized_page_version").get(
        id=attempt.journey_id
    )
    endpoint = ChannelEndpoint.objects.get(id=attempt.channel_endpoint_id)
    message = MessageVersion.objects.select_related("page_version").get(
        id=attempt.message_version_id
    )
    context = _context(
        journey=journey,
        endpoint=endpoint,
        operation_id=attempt.logical_operation_id,
        idempotency_key=attempt.idempotency_key,
    )
    content = _content(
        page=message.page_version,
        message=message,
        sender_identity_ref=provider.sender_identity_ref,
    )
    try:
        prepared = provider.prepare(context, content)
    except Exception as exc:
        _provider_failure(exc, "SMTP_CANARY_PREPARED_RELOAD_FAILED")
    _assert_prepared(
        prepared,
        journey=journey,
        endpoint=endpoint,
        operation_id=attempt.logical_operation_id,
        idempotency_key=attempt.idempotency_key,
    )
    if prepared.prepared_delivery_id != attempt.prepared_delivery_ref:
        _fail("SMTP_CANARY_PREPARED_REF_MISMATCH", "durable SMTP prepared ref changed")
    return prepared


def _claim(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    prepared: PreparedDelivery,
    capabilities,
    now: datetime,
    actor,
    request_id: str,
) -> tuple[DeliveryAttempt, bool]:
    graph = _lock_delivery_graph(organization_id=organization_id, attempt_id=attempt_id)
    attempt = graph.attempt
    if attempt.status != DeliveryAttemptStatus.PREPARED:
        return attempt, False
    _assert_sandbox_ready(
        journey=graph.journey,
        endpoint=graph.endpoint,
        page=graph.page,
        message=graph.message,
        policy=graph.policy,
        now=now,
    )
    if attempt.provider_binding_version != SMTP_PROVIDER_BINDING_VERSION:
        _fail("SMTP_CANARY_PROVIDER_BINDING_STALE", "DeliveryAttempt provider binding is stale")
    _assert_prepared(
        prepared,
        journey=graph.journey,
        endpoint=graph.endpoint,
        operation_id=attempt.logical_operation_id,
        idempotency_key=attempt.idempotency_key,
    )
    if AutomationStopLatch.objects.filter(journey=graph.journey).exists():
        _fail("SMTP_CANARY_STOP_LATCH_ACTIVE", "Journey automation stop latch is active")
    if _active_suppression_exists(graph, now=now):
        _fail("SMTP_CANARY_SUPPRESSION_ACTIVE", "account or channel is suppressed")
    amount = _fee_amount(capabilities.fee_micros_per_send)
    budget, frequency = _reserve_budget_and_frequency(
        graph,
        amount=amount,
        currency="CNY",
        provider_daily_limit=capabilities.daily_limit,
        now=now,
    )
    fence = {
        "schema_version": AUTHORIZATION_FENCE_SCHEMA,
        "purpose": SMTP_CANARY_FENCE_PURPOSE,
        "attempt_id": str(attempt.id),
        "organization_id": str(graph.journey.organization_id),
        "execution_mode": ExecutionMode.SANDBOX,
        "scenario_id": str(graph.journey.scenario_id),
        "team_id": str(graph.team.id),
        "team_version": graph.team.version,
        "runtime_binding_id": str(graph.binding.id),
        "activation_epoch": graph.binding.activation_epoch,
        "binding_generation": graph.binding.generation,
        "mandate_id": str(graph.mandate.id),
        "mandate_version": graph.mandate.version,
        "campaign_id": str(graph.campaign.id),
        "campaign_version": graph.campaign.version,
        "parent_type": type(graph.parent).__name__,
        "parent_id": str(graph.parent.id),
        "parent_status": graph.parent.status,
        "product_snapshot_id": str(graph.journey.product_snapshot_id),
        "product_snapshot_hash": graph.journey.product_snapshot.content_hash,
        "journey_id": str(graph.journey.id),
        "journey_version": graph.journey.version,
        "endpoint_id": str(graph.endpoint.id),
        "endpoint_hash": graph.endpoint.content_hash,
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
        "provider_capabilities_hash": canonical_sha256(capabilities.model_dump(mode="json")),
        "budget_reservation_id": str(budget.id),
        "frequency_reservation_id": str(frequency.id),
    }
    graph.journey.latest_delivery_attempt = attempt
    graph.journey.version += 1
    graph.journey.save(update_fields=["latest_delivery_attempt", "version", "updated_at"])
    attempt.authorization_fence_document = fence
    attempt.authorization_fence_version = AUTHORIZATION_FENCE_VERSION
    attempt.authorization_fence = canonical_sha256(fence)
    attempt.status = DeliveryAttemptStatus.SUBMITTED
    attempt.attempt_count += 1
    attempt.submitted_at = now
    attempt.error_code = ""
    attempt.save(
        update_fields=[
            "authorization_fence_document",
            "authorization_fence_version",
            "authorization_fence",
            "status",
            "attempt_count",
            "submitted_at",
            "error_code",
            "updated_at",
        ]
    )
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        actor_type=ActorType.USER if getattr(actor, "pk", None) else ActorType.SYSTEM,
        actor_id=str(getattr(actor, "pk", "") or ""),
        action="sandbox_smtp_canary.authorized",
        entity_type="DeliveryAttempt",
        entity_id=attempt.id,
        before={"status": DeliveryAttemptStatus.PREPARED},
        after={
            "status": DeliveryAttemptStatus.SUBMITTED,
            "authorization_fence": attempt.authorization_fence,
        },
        request_id=request_id,
    )
    return attempt, True


def _validate_result(result: DeliveryResult, *, prepared: PreparedDelivery) -> None:
    expected_side_effects = 1 if result.status is DeliveryStatusCode.SENT else 0
    if (
        result.provider_id != SMTP_CHANNEL_PROVIDER_ID
        or result.prepared_delivery_id != prepared.prepared_delivery_id
        or result.simulation is not True
        or result.status not in {DeliveryStatusCode.SENT, DeliveryStatusCode.FAILED}
        or result.customer_side_effect_count != expected_side_effects
        or result.content_hash
        != canonical_sha256(result.model_dump(mode="python", exclude={"content_hash"}))
    ):
        _fail("SMTP_CANARY_RESULT_INVALID", "SMTP result failed its SANDBOX receipt contract")


def submit_sandbox_smtp_canary(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    idempotency_key: str,
    provider: SmtpCorporateEmailChannelProvider | None = None,
    submitted_at: datetime | None = None,
    actor=None,
    request_id: str = "",
) -> SmtpCanaryResult:
    """Authorize atomically, then and only then call the admitted SMTP adapter."""

    now = submitted_at or timezone.now()
    try:
        seed = DeliveryAttempt.objects.select_related("journey").get(
            id=attempt_id,
            organization_id=organization_id,
        )
    except DeliveryAttempt.DoesNotExist as exc:
        raise SmtpCanaryApplicationError(
            "SMTP_CANARY_ATTEMPT_NOT_FOUND", "DeliveryAttempt was not found in organization"
        ) from exc
    if (
        seed.execution_mode != ExecutionMode.SANDBOX
        or not seed.simulation
        or seed.scenario_id is None
    ):
        _fail("SMTP_SANDBOX_SCOPE_REQUIRED", "only SANDBOX DeliveryAttempts are admitted")
    if seed.idempotency_key != idempotency_key:
        _fail("SMTP_CANARY_IDEMPOTENCY_KEY_REUSED", "submit key differs from materialization key")
    if seed.status in {
        DeliveryAttemptStatus.SENT,
        DeliveryAttemptStatus.DELIVERED,
        DeliveryAttemptStatus.FAILED,
    }:
        return SmtpCanaryResult(seed.id, seed.status, False, True)
    if seed.status == DeliveryAttemptStatus.UNKNOWN:
        _fail("SMTP_CANARY_RECOVERY_REQUIRED", "UNKNOWN SMTP outcome cannot be retried")
    effective_provider = provider or build_configured_sandbox_smtp_provider(
        organization_id=organization_id,
        journey_id=seed.journey_id,
    )
    capabilities = _assert_provider_admitted(effective_provider)
    prepared = _prepare_from_attempt(attempt=seed, provider=effective_provider)
    with transaction.atomic():
        claimed, newly_claimed = _claim(
            organization_id=organization_id,
            attempt_id=attempt_id,
            prepared=prepared,
            capabilities=capabilities,
            now=now,
            actor=actor,
            request_id=request_id,
        )
    if claimed.status in {
        DeliveryAttemptStatus.SENT,
        DeliveryAttemptStatus.DELIVERED,
        DeliveryAttemptStatus.FAILED,
    }:
        return SmtpCanaryResult(claimed.id, claimed.status, False, True)
    if claimed.status != DeliveryAttemptStatus.SUBMITTED:
        _fail("SMTP_CANARY_LINEARIZATION_FAILED", "attempt did not reach SUBMITTED")
    try:
        result = effective_provider.send(prepared)
        _validate_result(result, prepared=prepared)
    except LiveProviderError as exc:
        if exc.code == "SMTP_SEND_OUTCOME_UNKNOWN" and not newly_claimed:
            current = DeliveryAttempt.objects.get(id=attempt_id, organization_id=organization_id)
            return SmtpCanaryResult(current.id, current.status, False, True)
        unknown = _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code=exc.code,
        )
        return SmtpCanaryResult(unknown.id, unknown.status, False, not newly_claimed)
    except SmtpCanaryApplicationError:
        _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code="SMTP_CANARY_RESULT_INVALID",
        )
        raise
    except Exception as exc:
        unknown = _set_unknown_after_provider_error(
            organization_id=organization_id,
            attempt_id=attempt_id,
            error_code=f"SMTP_CANARY_PROVIDER_EXCEPTION:{type(exc).__name__}",
        )
        return SmtpCanaryResult(unknown.id, unknown.status, False, not newly_claimed)
    applied = _apply_provider_status(
        organization_id=organization_id,
        attempt_id=attempt_id,
        provider_id=SMTP_CHANNEL_PROVIDER_ID,
        status=result.status,
        provider_delivery_ref=result.delivery_id,
        provider_receipt_ref=result.provider_receipt_ref,
        provider_receipt_hash=result.content_hash,
        now=result.accepted_at,
        request_id=request_id,
    )
    return SmtpCanaryResult(applied.id, applied.status, False, not newly_claimed)
