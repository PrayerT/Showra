"""HMAC-authenticated, mode-bound Provider webhook ingress.

The signed body is still an untrusted event claim.  Organization, execution
mode, Scenario, Journey and Provider binding are resolved from the configured
signing context plus immutable page/delivery records; none are accepted from
the JSON body.  The durable inbox and engagement application are committed in
one transaction, so replay never repeats a stop latch, suppression or Handoff.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import NAMESPACE_URL, UUID, uuid5

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from audit.models import ActorType, AuditEvent
from journeys.engagement_services import (
    EngagementApplicationError,
    EngagementIngestionResult,
    ingest_provider_event,
)
from journeys.models import DeliveryAttempt, PersonalizedPageVersion, ProspectJourney
from journeys.tasks import propose_outcome_recommendation_task
from organizations.models import Organization
from providers.contracts import (
    CHANNEL_WEBHOOK_SCHEMA_VERSION_V1,
    CHANNEL_WEBHOOK_SCHEMA_VERSION_V2,
    ChannelWebhookEnvelope,
    ChannelWebhookEnvelopeV2,
    PageWebhookEnvelope,
    ProviderEvent,
    ProviderKind,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from team_runtime.models import InboxStatus, RuntimeInboxMessage
from teams.models import ExecutionMode

logger = logging.getLogger(__name__)

WEBHOOK_KEY_ID_HEADER = "X-Showra-Webhook-Key-Id"
WEBHOOK_TIMESTAMP_HEADER = "X-Showra-Webhook-Timestamp"
WEBHOOK_SIGNATURE_HEADER = "X-Showra-Webhook-Signature"
WEBHOOK_SCHEMA_VERSION = {
    "SHOWRA": "showra-page-webhook-v1",
    "CHANNEL": CHANNEL_WEBHOOK_SCHEMA_VERSION_V1,
}
_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SIGNATURE_PATTERN = re.compile(r"^sha256=([a-f0-9]{64})$")
_STOP_PROVIDER_EVENT_TYPES = frozenset(
    {
        "REPLY_RECEIVED",
        "INQUIRY_SUBMITTED",
        "SAMPLE_REQUESTED",
        "REJECTION_RECEIVED",
        "UNSUBSCRIBE_RECEIVED",
        "COMPLAINT_RECEIVED",
    }
)


class WebhookKind(StrEnum):
    SHOWRA = "SHOWRA"
    CHANNEL = "CHANNEL"


class WebhookApplicationError(ValueError):
    def __init__(self, reason_code: str, message: str, *, http_status: int) -> None:
        self.reason_code = reason_code
        self.message = message
        self.http_status = http_status
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class TrustedWebhookContext:
    key_id: str
    organization_id: UUID
    execution_mode: str
    scenario_id: UUID | None
    provider_kind: str
    provider_id: str
    provider_binding_version: str
    secret: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class TrustedWebhookSubject:
    journey: ProspectJourney
    provider_binding_version: str
    provider_scenario_ref: str


@dataclass(frozen=True, slots=True)
class WebhookIngestionResult:
    inbox_id: UUID
    engagement_event_id: UUID
    provider_event_id: str
    event_type: str
    journey_id: UUID
    journey_status: str
    created: bool
    replayed: bool
    stop_event: bool
    stop_latch_id: UUID | None
    suppression_id: UUID | None
    handoff_id: UUID | None
    followup_cancelled: bool


def _fail(reason_code: str, message: str, *, http_status: int) -> None:
    raise WebhookApplicationError(reason_code, message, http_status=http_status)


def _header(headers, name: str) -> str:
    normalized = {str(key).lower(): value for key, value in headers.items()}
    value = normalized.get(name.lower(), "")
    if not isinstance(value, str) or not value.strip():
        _fail(
            "WEBHOOK_AUTHENTICATION_REQUIRED",
            "required webhook authentication headers are missing",
            http_status=401,
        )
    return value.strip()


def _bounded_int_setting(name: str, *, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(getattr(settings, name, default))
    except (TypeError, ValueError) as exc:
        raise WebhookApplicationError(
            "WEBHOOK_CONFIGURATION_INVALID",
            f"{name} configuration is invalid",
            http_status=503,
        ) from exc
    if value < minimum or value > maximum:
        _fail(
            "WEBHOOK_CONFIGURATION_INVALID",
            f"{name} configuration is invalid",
            http_status=503,
        )
    return value


def _trusted_context(*, key_id: str, expected_kind: WebhookKind) -> TrustedWebhookContext:
    if not _KEY_ID_PATTERN.fullmatch(key_id):
        _fail("WEBHOOK_KEY_UNKNOWN", "webhook signing key is not recognized", http_status=401)
    dry_run_keys = getattr(settings, "GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS", {})
    live_keys = getattr(settings, "GROWTH_LIVE_WEBHOOK_SIGNING_KEYS", {})
    if not isinstance(dry_run_keys, dict) or not isinstance(live_keys, dict):
        _fail(
            "WEBHOOK_KEY_CONFIGURATION_INVALID",
            "webhook signing key configuration is invalid",
            http_status=503,
        )
    raw = dry_run_keys.get(key_id)
    if raw is None:
        raw = live_keys.get(key_id)
    if not isinstance(raw, dict):
        _fail("WEBHOOK_KEY_UNKNOWN", "webhook signing key is not recognized", http_status=401)
    try:
        organization_id = UUID(str(raw["organization_id"]))
        execution_mode = str(raw["execution_mode"])
        provider_kind = str(raw["provider_kind"])
        provider_id = str(raw["provider_id"])
        provider_binding_version = str(raw["provider_binding_version"])
        secret_value = raw["secret"]
    except (KeyError, TypeError, ValueError) as exc:
        raise WebhookApplicationError(
            "WEBHOOK_KEY_CONFIGURATION_INVALID",
            "webhook signing key configuration is invalid",
            http_status=503,
        ) from exc
    if execution_mode not in (ExecutionMode.DRY_RUN, ExecutionMode.LIVE):
        _fail(
            "WEBHOOK_MODE_NOT_ADMITTED",
            "only DRY_RUN and LIVE webhook bindings are admitted",
            http_status=503,
        )
    if execution_mode == ExecutionMode.LIVE:
        if "scenario_id" in raw:
            _fail(
                "WEBHOOK_KEY_CONFIGURATION_INVALID",
                "LIVE webhook signing keys must not carry a Scenario",
                http_status=503,
            )
        scenario_id = None
    else:
        try:
            scenario_id = UUID(str(raw["scenario_id"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise WebhookApplicationError(
                "WEBHOOK_KEY_CONFIGURATION_INVALID",
                "DRY_RUN webhook signing keys require a Scenario",
                http_status=503,
            ) from exc
    if not isinstance(secret_value, str) or len(secret_value.encode()) < 32:
        _fail(
            "WEBHOOK_KEY_CONFIGURATION_INVALID",
            "webhook signing secret must contain at least 32 bytes",
            http_status=503,
        )
    expected_provider_kind = (
        ProviderKind.SHOWRA_PAGE.value
        if expected_kind is WebhookKind.SHOWRA
        else ProviderKind.CHANNEL.value
    )
    if provider_kind != expected_provider_kind:
        _fail(
            "WEBHOOK_PROVIDER_KIND_MISMATCH",
            "signing key is not valid for this webhook endpoint",
            http_status=401,
        )
    if not provider_id.strip() or len(provider_id) > 160:
        _fail(
            "WEBHOOK_KEY_CONFIGURATION_INVALID",
            "configured provider ID is invalid",
            http_status=503,
        )
    if not provider_binding_version.strip() or len(provider_binding_version) > 128:
        _fail(
            "WEBHOOK_KEY_CONFIGURATION_INVALID",
            "configured Provider binding version is invalid",
            http_status=503,
        )
    return TrustedWebhookContext(
        key_id=key_id,
        organization_id=organization_id,
        execution_mode=execution_mode,
        scenario_id=scenario_id,
        provider_kind=provider_kind,
        provider_id=provider_id,
        provider_binding_version=provider_binding_version,
        secret=secret_value.encode(),
    )


def _verify_hmac(
    *,
    context: TrustedWebhookContext,
    raw_body: bytes,
    timestamp_value: str,
    signature_value: str,
    received_at: datetime,
) -> None:
    if received_at.tzinfo is None or received_at.utcoffset() is None:
        _fail("WEBHOOK_RECEIVED_AT_INVALID", "received_at must be aware", http_status=500)
    if not re.fullmatch(r"[0-9]{1,12}", timestamp_value):
        _fail(
            "WEBHOOK_TIMESTAMP_INVALID",
            "webhook timestamp must be Unix seconds",
            http_status=401,
        )
    try:
        timestamp = int(timestamp_value)
    except ValueError as exc:
        raise WebhookApplicationError(
            "WEBHOOK_TIMESTAMP_INVALID",
            "webhook timestamp must be Unix seconds",
            http_status=401,
        ) from exc
    max_age = _bounded_int_setting(
        "GROWTH_WEBHOOK_MAX_AGE_SECONDS",
        default=300,
        minimum=1,
        maximum=3600,
    )
    if abs(received_at.timestamp() - timestamp) > max_age:
        _fail(
            "WEBHOOK_TIMESTAMP_OUTSIDE_WINDOW",
            "webhook timestamp is outside the accepted time window",
            http_status=401,
        )
    match = _SIGNATURE_PATTERN.fullmatch(signature_value)
    if match is None:
        _fail(
            "WEBHOOK_SIGNATURE_INVALID",
            "webhook signature is invalid",
            http_status=401,
        )
    signed_payload = timestamp_value.encode() + b"." + context.key_id.encode() + b"." + raw_body
    expected = hmac.new(context.secret, signed_payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(match.group(1), expected):
        _fail(
            "WEBHOOK_SIGNATURE_INVALID",
            "webhook signature is invalid",
            http_status=401,
        )


def _parse_envelope(*, kind: WebhookKind, raw_body: bytes):
    try:
        if kind is WebhookKind.SHOWRA:
            envelope = PageWebhookEnvelope.model_validate_json(raw_body)
        else:
            try:
                envelope = ChannelWebhookEnvelope.model_validate_json(raw_body)
            except PydanticValidationError:
                envelope = ChannelWebhookEnvelopeV2.model_validate_json(raw_body)
    except PydanticValidationError as exc:
        raise WebhookApplicationError(
            "WEBHOOK_PAYLOAD_INVALID",
            "webhook payload does not match the Provider contract",
            http_status=400,
        ) from exc
    try:
        expected_payload_hash = canonical_sha256(envelope.payload)
    except (TypeError, ValueError) as exc:  # pragma: no cover - Pydantic normally guards
        raise WebhookApplicationError(
            "WEBHOOK_PAYLOAD_INVALID",
            "webhook payload cannot be canonicalized",
            http_status=400,
        ) from exc
    if expected_payload_hash != envelope.payload_hash:
        _fail(
            "WEBHOOK_PAYLOAD_HASH_MISMATCH",
            "webhook payload hash is invalid",
            http_status=409,
        )
    return envelope


def _envelope_schema_version(*, kind: WebhookKind, envelope) -> str:
    if kind is WebhookKind.CHANNEL and isinstance(envelope, ChannelWebhookEnvelopeV2):
        return CHANNEL_WEBHOOK_SCHEMA_VERSION_V2
    return WEBHOOK_SCHEMA_VERSION[kind.value]


def _lock_organization(context: TrustedWebhookContext) -> None:
    if not Organization.objects.select_for_update().filter(id=context.organization_id).exists():
        _fail(
            "WEBHOOK_BINDING_NOT_FOUND",
            "trusted webhook binding was not found",
            http_status=404,
        )


def _mode_scope_kwargs(*, context: TrustedWebhookContext) -> dict[str, object]:
    if context.execution_mode == ExecutionMode.LIVE:
        return {"simulation": False, "scenario_id__isnull": True}
    return {"simulation": True, "scenario_id": context.scenario_id}


def _lock_journey(*, context: TrustedWebhookContext, journey_id: UUID) -> ProspectJourney:
    try:
        return (
            ProspectJourney.objects.select_for_update()
            .select_related("runtime_binding__team")
            .get(
                id=journey_id,
                organization_id=context.organization_id,
                execution_mode=context.execution_mode,
                **_mode_scope_kwargs(context=context),
            )
        )
    except ProspectJourney.DoesNotExist:
        _fail(
            "WEBHOOK_BINDING_SCOPE_MISMATCH",
            "trusted webhook subject is outside its configured scope",
            http_status=409,
        )


def _lock_showra_subject(
    *, context: TrustedWebhookContext, envelope: PageWebhookEnvelope
) -> TrustedWebhookSubject:
    rows = list(
        PersonalizedPageVersion.objects.select_for_update()
        .filter(
            organization_id=context.organization_id,
            execution_mode=context.execution_mode,
            provider_binding_version=context.provider_binding_version,
            provider_page_version_ref=envelope.page_version_id,
            **_mode_scope_kwargs(context=context),
        )
        .values("journey_id")[:2]
    )
    if not rows:
        _fail(
            "WEBHOOK_SUBJECT_NOT_FOUND",
            "webhook subject was not found in the trusted binding",
            http_status=404,
        )
    if len(rows) != 1:
        _fail(
            "WEBHOOK_BINDING_AMBIGUOUS",
            "webhook subject is ambiguous in the trusted binding",
            http_status=409,
        )
    journey = _lock_journey(context=context, journey_id=rows[0]["journey_id"])
    return TrustedWebhookSubject(
        journey=journey,
        provider_binding_version=context.provider_binding_version,
        provider_scenario_ref=str(journey.scenario_id) if journey.scenario_id else "",
    )


def _lock_channel_subject(
    *,
    context: TrustedWebhookContext,
    envelope: ChannelWebhookEnvelope | ChannelWebhookEnvelopeV2,
) -> TrustedWebhookSubject:
    rows = list(
        DeliveryAttempt.objects.select_for_update()
        .filter(
            organization_id=context.organization_id,
            execution_mode=context.execution_mode,
            provider_binding_version=context.provider_binding_version,
            provider_delivery_ref=envelope.delivery_id,
            **_mode_scope_kwargs(context=context),
        )
        .values("journey_id", "channel_endpoint__provider_scenario_ref")[:2]
    )
    if not rows:
        _fail(
            "WEBHOOK_SUBJECT_NOT_FOUND",
            "webhook subject was not found in the trusted binding",
            http_status=404,
        )
    if len(rows) != 1:
        _fail(
            "WEBHOOK_BINDING_AMBIGUOUS",
            "webhook subject is ambiguous in the trusted binding",
            http_status=409,
        )
    journey = _lock_journey(context=context, journey_id=rows[0]["journey_id"])
    provider_scenario_ref = rows[0]["channel_endpoint__provider_scenario_ref"]
    if context.execution_mode == ExecutionMode.LIVE:
        # LIVE bindings carry no Scenario; the empty ref is the LIVE marker.
        provider_scenario_ref = provider_scenario_ref or ""
    elif not provider_scenario_ref:
        _fail(
            "WEBHOOK_BINDING_SCOPE_MISMATCH",
            "channel binding is missing its immutable Provider scenario ref",
            http_status=409,
        )
    return TrustedWebhookSubject(
        journey=journey,
        provider_binding_version=context.provider_binding_version,
        provider_scenario_ref=provider_scenario_ref,
    )


def _provider_event(*, subject: TrustedWebhookSubject, envelope) -> ProviderEvent:
    journey = subject.journey
    values = {
        "event_id": envelope.event_id,
        "sequence": 1,
        "execution_mode": ProviderExecutionMode(journey.execution_mode),
        "scenario_id": (
            None if journey.execution_mode == ExecutionMode.LIVE else subject.provider_scenario_ref
        ),
        "account_key": journey.normalized_account_key,
        "journey_ref": str(journey.id),
        "event_type": envelope.event_type,
        "business_offset_seconds": 0,
        "occurred_at": envelope.occurred_at,
        "payload": envelope.payload,
        "simulation": journey.simulation,
    }
    try:
        return ProviderEvent(**values, content_hash=canonical_sha256(values))
    except (PydanticValidationError, TypeError, ValueError) as exc:
        raise WebhookApplicationError(
            "WEBHOOK_BINDING_EVENT_INVALID",
            "trusted binding cannot produce a valid Provider event",
            http_status=409,
        ) from exc


def _inbox_source_system(*, kind: WebhookKind, provider_binding_version: str) -> str:
    digest = hashlib.sha256(provider_binding_version.encode()).hexdigest()[:32]
    return f"WEBHOOK_{kind.value}:{digest}"


def _lock_or_create_inbox(
    *,
    kind: WebhookKind,
    subject: TrustedWebhookSubject,
    envelope,
    envelope_hash: str,
    schema_version: str,
    received_at: datetime,
) -> tuple[RuntimeInboxMessage, bool]:
    journey = subject.journey
    source_system = _inbox_source_system(
        kind=kind,
        provider_binding_version=subject.provider_binding_version,
    )
    payload_ref = (
        f"webhook://{kind.value.lower()}/"
        f"{hashlib.sha256(subject.provider_binding_version.encode()).hexdigest()}/"
        f"{envelope.event_id}"
    )
    message_type = f"{kind.value}.{envelope.event_type.value}"
    existing = (
        RuntimeInboxMessage.objects.select_for_update()
        .filter(
            organization_id=journey.organization_id,
            source_system=source_system,
            source_message_id=envelope.event_id,
        )
        .first()
    )
    if existing is not None:
        if (
            existing.execution_mode != journey.execution_mode
            or existing.simulation != journey.simulation
            or existing.scenario_id != journey.scenario_id
            or existing.team_id != journey.runtime_binding.team_id
            or existing.runtime_binding_id != journey.runtime_binding_id
            or existing.target_generation != journey.binding_generation
            or existing.message_type != message_type
            or existing.schema_version != schema_version
            or existing.payload_ref != payload_ref
            or existing.payload_hash != envelope_hash
        ):
            _fail(
                "WEBHOOK_EVENT_ID_REUSED",
                "Provider event ID was already used with different immutable input",
                http_status=409,
            )
        return existing, False
    return (
        RuntimeInboxMessage.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            team_id=journey.runtime_binding.team_id,
            runtime_binding_id=journey.runtime_binding_id,
            target_generation=journey.binding_generation,
            source_system=source_system,
            source_message_id=envelope.event_id,
            message_type=message_type,
            schema_version=schema_version,
            payload_ref=payload_ref,
            payload_hash=envelope_hash,
            status=InboxStatus.RECEIVED,
            available_at=received_at,
        ),
        True,
    )


def _audit_success(
    *,
    context: TrustedWebhookContext,
    kind: WebhookKind,
    inbox: RuntimeInboxMessage,
    engagement: EngagementIngestionResult,
    provider_event_id: str,
    event_type: str,
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization_id=context.organization_id,
        actor_type=ActorType.SYSTEM,
        actor_id=f"webhook:{context.key_id}",
        action="webhook.event_ingested",
        entity_type="EngagementEvent",
        entity_id=engagement.engagement_event_id,
        before=None,
        after={
            "webhook_kind": kind.value,
            "provider_id": context.provider_id,
            "provider_binding_version": context.provider_binding_version,
            "provider_event_id": provider_event_id,
            "event_type": event_type,
            "inbox_id": str(inbox.id),
            "execution_mode": context.execution_mode,
            "scenario_id": str(context.scenario_id) if context.scenario_id else None,
            "stop_event": event_type in _STOP_PROVIDER_EVENT_TYPES,
        },
        request_id=request_id,
    )


def _audit_rejection(
    *,
    context: TrustedWebhookContext | None,
    kind: WebhookKind,
    reason_code: str,
    provider_event_id: str,
    request_id: str,
) -> None:
    if context is None or not Organization.objects.filter(id=context.organization_id).exists():
        logger.warning(
            "webhook ingress rejected before trusted organization resolution kind=%s reason=%s",
            kind.value,
            reason_code,
        )
        return
    entity_id = uuid5(
        NAMESPACE_URL,
        (
            "showra-growth-webhook-rejection:"
            f"{context.organization_id}:{kind.value}:{context.key_id}:"
            f"{provider_event_id or request_id}"
        ),
    )
    AuditEvent.objects.create(
        organization_id=context.organization_id,
        actor_type=ActorType.SYSTEM,
        actor_id=f"webhook:{context.key_id}",
        action="webhook.event_rejected",
        entity_type="WebhookIngress",
        entity_id=entity_id,
        before=None,
        after={
            "webhook_kind": kind.value,
            "provider_id": context.provider_id,
            "provider_binding_version": context.provider_binding_version,
            "provider_event_id": provider_event_id,
            "reason_code": reason_code,
            "execution_mode": context.execution_mode,
            "scenario_id": str(context.scenario_id) if context.scenario_id else None,
        },
        request_id=request_id,
    )


@transaction.atomic
def _ingest_atomic(
    *,
    context: TrustedWebhookContext,
    kind: WebhookKind,
    envelope,
    received_at: datetime,
    request_id: str,
) -> WebhookIngestionResult:
    _lock_organization(context)
    if envelope.provider_id != context.provider_id:
        _fail(
            "WEBHOOK_PROVIDER_MISMATCH",
            "signed event provider does not match its trusted binding",
            http_status=409,
        )
    subject = (
        _lock_showra_subject(context=context, envelope=envelope)
        if kind is WebhookKind.SHOWRA
        else _lock_channel_subject(context=context, envelope=envelope)
    )
    event = _provider_event(subject=subject, envelope=envelope)
    envelope_hash = canonical_sha256(envelope)
    schema_version = _envelope_schema_version(kind=kind, envelope=envelope)
    inbox, inbox_created = _lock_or_create_inbox(
        kind=kind,
        subject=subject,
        envelope=envelope,
        envelope_hash=envelope_hash,
        schema_version=schema_version,
        received_at=received_at,
    )
    try:
        engagement = ingest_provider_event(
            organization_id=context.organization_id,
            journey_id=subject.journey.id,
            provider_binding_version=subject.provider_binding_version,
            event=event,
            expected_provider_journey_ref=str(subject.journey.id),
            expected_provider_scenario_ref=(
                None
                if subject.journey.execution_mode == ExecutionMode.LIVE
                else subject.provider_scenario_ref
            ),
            payload_schema_version=schema_version,
            payload_ref=inbox.payload_ref,
            channel_scope="ACCOUNT",
            received_at=received_at,
            request_id=request_id,
            apply_non_stop_state=False,
        )
    except EngagementApplicationError as exc:
        raise WebhookApplicationError(
            exc.reason_code,
            "engagement application rejected the Provider event",
            http_status=409,
        ) from exc
    created = inbox_created or engagement.created
    if created:
        _audit_success(
            context=context,
            kind=kind,
            inbox=inbox,
            engagement=engagement,
            provider_event_id=envelope.event_id,
            event_type=envelope.event_type.value,
            request_id=request_id,
        )
        transaction.on_commit(
            lambda: propose_outcome_recommendation_task.delay(
                str(context.organization_id),
                str(subject.journey.id),
                request_id=request_id,
            )
        )
    return WebhookIngestionResult(
        inbox_id=inbox.id,
        engagement_event_id=engagement.engagement_event_id,
        provider_event_id=envelope.event_id,
        event_type=envelope.event_type.value,
        journey_id=subject.journey.id,
        journey_status=engagement.journey_status,
        created=created,
        replayed=not created,
        stop_event=envelope.event_type.value in _STOP_PROVIDER_EVENT_TYPES,
        stop_latch_id=engagement.stop_latch_id,
        suppression_id=engagement.suppression_id,
        handoff_id=engagement.handoff_id,
        followup_cancelled=engagement.followup_cancelled,
    )


def ingest_signed_webhook(
    *,
    kind: WebhookKind | str,
    raw_body: bytes,
    headers,
    received_at: datetime | None = None,
    request_id: str = "",
) -> WebhookIngestionResult:
    try:
        normalized_kind = WebhookKind(kind)
    except ValueError as exc:  # pragma: no cover - views use constants
        raise WebhookApplicationError(
            "WEBHOOK_KIND_INVALID",
            "webhook kind is not supported",
            http_status=400,
        ) from exc
    context = None
    provider_event_id = ""
    received = received_at or timezone.now()
    try:
        max_body_bytes = _bounded_int_setting(
            "GROWTH_WEBHOOK_MAX_BODY_BYTES",
            default=65_536,
            minimum=1,
            maximum=1_048_576,
        )
        if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > max_body_bytes:
            _fail(
                "WEBHOOK_BODY_INVALID",
                "webhook body is empty or exceeds the accepted size",
                http_status=400,
            )
        key_id = _header(headers, WEBHOOK_KEY_ID_HEADER)
        context = _trusted_context(key_id=key_id, expected_kind=normalized_kind)
        timestamp_value = _header(headers, WEBHOOK_TIMESTAMP_HEADER)
        signature_value = _header(headers, WEBHOOK_SIGNATURE_HEADER)
        _verify_hmac(
            context=context,
            raw_body=raw_body,
            timestamp_value=timestamp_value,
            signature_value=signature_value,
            received_at=received,
        )
        envelope = _parse_envelope(kind=normalized_kind, raw_body=raw_body)
        provider_event_id = envelope.event_id
        return _ingest_atomic(
            context=context,
            kind=normalized_kind,
            envelope=envelope,
            received_at=received,
            request_id=request_id,
        )
    except WebhookApplicationError as exc:
        _audit_rejection(
            context=context,
            kind=normalized_kind,
            reason_code=exc.reason_code,
            provider_event_id=provider_event_id,
            request_id=request_id,
        )
        raise
