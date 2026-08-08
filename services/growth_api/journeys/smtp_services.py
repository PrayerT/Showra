"""Django/PostgreSQL persistence adapters for controlled SANDBOX SMTP.

The provider remains SDK/ORM-neutral.  This module resolves frozen Journey
content and implements the durable prepare/send claim ledger using the Growth
database.  It intentionally admits SANDBOX scenario lineage only; LIVE
delivery authorization and inbound email are separate slices.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from providers.contracts import (
    ChannelEndpoint as ProviderChannelEndpoint,
)
from providers.contracts import (
    DataAuthorizationBasis,
    DeliveryResult,
    DeliveryStatusCode,
    EndpointStatus,
    EndpointType,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.smtp_channel import (
    SMTP_CHANNEL_PROVIDER_ID,
    SMTP_CHANNEL_PROVIDER_VERSION,
    AuditedSmtpMessage,
    SmtpPreparedEnvelope,
    VerifiedCorporateEmailRecord,
    decode_smtp_message_id_receipt,
)
from teams.models import ExecutionMode

from .models import (
    ChannelEndpoint,
    ChannelEndpointStatus,
    EvidenceObject,
    MessageStatus,
    MessageVersion,
    PageStatus,
    SmtpAuditedMessagePayload,
    SmtpDeliveryLedgerEntry,
    SmtpDeliveryLedgerState,
)
from .preparation_services import CLAIM_AUDIT_PASS_REASON_CODES, CLAIM_AUDIT_VERSION

SMTP_AUDITED_PAYLOAD_SCHEMA_VERSION = "smtp-audited-payload-v1"
SMTP_CONTENT_AUDIT_RECEIPT_VERSION = "smtp-content-audit-receipt-v1"
SMTP_PROVIDER_BINDING_VERSION = f"{SMTP_CHANNEL_PROVIDER_ID}@{SMTP_CHANNEL_PROVIDER_VERSION}"
SMTP_ENDPOINT_REASON_CODES = frozenset(
    {
        "CORPORATE_EMAIL_SOURCE_VERIFIED",
        "CORPORATE_EMAIL_DOMAIN_VERIFIED",
    }
)


class SmtpPersistenceError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise SmtpPersistenceError(reason_code, message)


def _aware_now(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _fail("SMTP_PERSISTENCE_CLOCK_INVALID", "SMTP persistence requires an aware clock")
    return value.astimezone(UTC)


def _strict_uuid(value: str, *, field_name: str) -> UUID:
    try:
        parsed = UUID(value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise SmtpPersistenceError(
            "SMTP_REFERENCE_INVALID",
            f"{field_name} must be a canonical UUID",
        ) from exc
    if str(parsed) != value:
        _fail("SMTP_REFERENCE_INVALID", f"{field_name} must be a canonical UUID")
    return parsed


def _strict_json_model(model_type, document: Mapping[str, Any], *, reason_code: str):
    try:
        encoded = json.dumps(
            document,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return model_type.model_validate_json(encoded)
    except (TypeError, ValueError, PydanticValidationError) as exc:
        raise SmtpPersistenceError(
            reason_code,
            "persisted SMTP document failed its frozen contract",
        ) from exc


def _audit_receipt_document(message: MessageVersion) -> dict[str, Any]:
    if message.audited_at is None:
        _fail("SMTP_MESSAGE_NOT_AUDITED", "MessageVersion has no audit timestamp")
    return {
        "schema_version": SMTP_CONTENT_AUDIT_RECEIPT_VERSION,
        "message_version_id": str(message.id),
        "message_content_hash": message.content_hash,
        "claim_audit_version": message.claim_audit_version,
        "audit_reason_codes": list(message.audit_reason_codes),
        "audited_at": message.audited_at.astimezone(UTC).isoformat(),
        "decision": "PASS",
    }


def _payload_projection(
    *,
    message: MessageVersion,
    endpoint: ChannelEndpoint,
    message_document: Mapping[str, Any],
    page_url: str,
    unsubscribe_url: str,
    sender_identity_ref: str,
    audit_receipt_ref: str,
    audit_receipt_hash: str,
    frozen_at: datetime,
) -> dict[str, Any]:
    return {
        "schema_version": SMTP_AUDITED_PAYLOAD_SCHEMA_VERSION,
        "organization_id": str(message.organization_id),
        "execution_mode": message.execution_mode,
        "scenario_id": str(message.scenario_id),
        "journey_id": str(message.journey_id),
        "message_version_id": str(message.id),
        "channel_endpoint_id": str(endpoint.id),
        "message_document": dict(message_document),
        "message_document_hash": message.content_hash,
        "page_url": page_url,
        "unsubscribe_url": unsubscribe_url,
        "sender_identity_ref": sender_identity_ref,
        "content_audit_receipt_ref": audit_receipt_ref,
        "content_audit_receipt_hash": audit_receipt_hash,
        "frozen_at": frozen_at.astimezone(UTC).isoformat(),
    }


def _message_document_value(document: Mapping[str, Any], field_name: str) -> Any:
    if field_name not in document:
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", f"message document is missing {field_name}")
    return document[field_name]


def _assert_message_document(
    *,
    message: MessageVersion,
    endpoint: ChannelEndpoint,
    document: Mapping[str, Any],
    page_url: str,
    unsubscribe_url: str,
    sender_identity_ref: str,
    now: datetime,
) -> None:
    if not isinstance(document, Mapping):
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", "message document must be a JSON object")
    try:
        document_hash = canonical_sha256(dict(document))
    except (TypeError, ValueError) as exc:
        raise SmtpPersistenceError(
            "SMTP_MESSAGE_DOCUMENT_INVALID",
            "message document must be canonical JSON",
        ) from exc
    if document_hash != message.content_hash:
        _fail(
            "SMTP_MESSAGE_DOCUMENT_HASH_MISMATCH",
            "message document does not reproduce MessageVersion.content_hash",
        )
    expected = {
        "journey_id": str(message.journey_id),
        "page_version_id": str(message.page_version_id),
        "message_type": message.message_type,
        "content_ref": message.content_ref,
        "sender_identity_ref": sender_identity_ref,
    }
    for field_name, expected_value in expected.items():
        if _message_document_value(document, field_name) != expected_value:
            _fail(
                "SMTP_MESSAGE_DOCUMENT_SCOPE_MISMATCH",
                f"message document {field_name} differs from its frozen row",
            )
    subject = _message_document_value(document, "subject")
    body = _message_document_value(document, "body")
    document_claims = _message_document_value(document, "approved_claim_refs")
    if not isinstance(subject, str) or not subject.strip() or subject != subject.strip():
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", "message subject must be canonical and non-empty")
    if not isinstance(body, str) or not body.strip() or body != body.strip():
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", "message body must be canonical and non-empty")
    if not isinstance(document_claims, (list, tuple)):
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", "message Claim refs must be a JSON array")
    claims = tuple(str(item) for item in document_claims)
    if not claims or len(claims) != len(set(claims)):
        _fail("SMTP_MESSAGE_DOCUMENT_INVALID", "message Claim refs must be unique and non-empty")
    if set(claims) != {str(item) for item in message.approved_claim_refs}:
        _fail("SMTP_MESSAGE_CLAIM_SET_MISMATCH", "message document Claim set differs from row")
    if set(claims) != {str(item) for item in message.page_version.approved_claim_refs}:
        _fail("SMTP_MESSAGE_CLAIM_SET_MISMATCH", "message Claim set differs from page")
    if message.status != MessageStatus.READY:
        _fail("SMTP_MESSAGE_NOT_READY", "only a READY MessageVersion can be frozen")
    if (
        message.claim_audit_version != CLAIM_AUDIT_VERSION
        or tuple(message.audit_reason_codes) != CLAIM_AUDIT_PASS_REASON_CODES
    ):
        _fail("SMTP_CLAIM_AUDIT_NOT_CURRENT", "message does not carry the current PASS audit")
    page = message.page_version
    if (
        page.status != PageStatus.READY
        or page.expires_at <= now
        or page.public_access
        or page.content_ref != page_url
    ):
        _fail("SMTP_PAGE_NOT_READY", "SMTP payload requires the current controlled Showra page")
    if page_url not in body or unsubscribe_url not in body:
        _fail("SMTP_REQUIRED_LINK_MISSING", "audited body must include page and unsubscribe URLs")
    if (
        endpoint.status != ChannelEndpointStatus.VALID
        or endpoint.validated_at is None
        or endpoint.validated_at > now
        or endpoint.valid_until is None
        or endpoint.valid_until <= now
        or endpoint.provider_binding_version != SMTP_PROVIDER_BINDING_VERSION
        or endpoint.endpoint_type != EndpointType.CORPORATE_EMAIL.value
        or not SMTP_ENDPOINT_REASON_CODES.issubset(set(endpoint.reason_codes))
    ):
        _fail("SMTP_ENDPOINT_NOT_READY", "SMTP payload requires a verified corporate endpoint")
    if endpoint.journey_id != message.journey_id:
        _fail("SMTP_ENDPOINT_SCOPE_MISMATCH", "SMTP endpoint belongs to a different Journey")


@dataclass(frozen=True, slots=True)
class FrozenSmtpPayloadResult:
    payload_id: UUID
    payload_hash: str
    created: bool


@transaction.atomic
def freeze_smtp_audited_message_payload(
    *,
    organization_id: UUID,
    message_version_id: UUID,
    channel_endpoint_id: UUID,
    message_document: Mapping[str, Any],
    page_url: str,
    unsubscribe_url: str,
    sender_identity_ref: str,
    frozen_at: datetime | None = None,
) -> FrozenSmtpPayloadResult:
    """Freeze one exact, already-audited SANDBOX message for SMTP preparation."""

    now = timezone.now()
    requested_frozen_at = frozen_at or now
    if requested_frozen_at.tzinfo is None or requested_frozen_at.utcoffset() is None:
        _fail("SMTP_PERSISTENCE_CLOCK_INVALID", "frozen_at must be timezone-aware")
    try:
        message = (
            MessageVersion.objects.select_for_update()
            .select_related("journey", "page_version")
            .get(id=message_version_id, organization_id=organization_id)
        )
        endpoint = ChannelEndpoint.objects.select_for_update().get(
            id=channel_endpoint_id,
            organization_id=organization_id,
            journey_id=message.journey_id,
        )
    except (MessageVersion.DoesNotExist, ChannelEndpoint.DoesNotExist) as exc:
        raise SmtpPersistenceError(
            "SMTP_PAYLOAD_SCOPE_NOT_FOUND",
            "SMTP MessageVersion or endpoint was not found in the organization",
        ) from exc
    if (
        message.execution_mode != ExecutionMode.SANDBOX
        or not message.simulation
        or message.scenario_id is None
    ):
        _fail("SMTP_SANDBOX_SCOPE_REQUIRED", "durable SMTP v1 admits SANDBOX lineage only")
    if not isinstance(sender_identity_ref, str) or not sender_identity_ref.strip():
        _fail("SMTP_SENDER_IDENTITY_INVALID", "sender identity must be non-empty")

    _assert_message_document(
        message=message,
        endpoint=endpoint,
        document=message_document,
        page_url=page_url,
        unsubscribe_url=unsubscribe_url,
        sender_identity_ref=sender_identity_ref,
        now=now,
    )
    audit_document = _audit_receipt_document(message)
    audit_receipt_hash = canonical_sha256(audit_document)
    audit_receipt_ref = f"smtp-content-audit-{message.id}-v1"
    existing = SmtpAuditedMessagePayload.objects.filter(message_version=message).first()
    effective_frozen_at = existing.frozen_at if existing is not None else requested_frozen_at
    projection = _payload_projection(
        message=message,
        endpoint=endpoint,
        message_document=message_document,
        page_url=page_url,
        unsubscribe_url=unsubscribe_url,
        sender_identity_ref=sender_identity_ref,
        audit_receipt_ref=audit_receipt_ref,
        audit_receipt_hash=audit_receipt_hash,
        frozen_at=effective_frozen_at,
    )
    payload_hash = canonical_sha256(projection)
    if existing is not None:
        if existing.payload_hash != payload_hash:
            _fail(
                "SMTP_AUDITED_PAYLOAD_CONFLICT",
                "MessageVersion already has a different frozen SMTP payload",
            )
        return FrozenSmtpPayloadResult(existing.id, existing.payload_hash, False)
    payload = SmtpAuditedMessagePayload.objects.create(
        organization_id=message.organization_id,
        execution_mode=message.execution_mode,
        correlation_id=message.correlation_id,
        simulation=message.simulation,
        scenario_id=message.scenario_id,
        journey_id=message.journey_id,
        message_version=message,
        channel_endpoint=endpoint,
        schema_version=SMTP_AUDITED_PAYLOAD_SCHEMA_VERSION,
        message_document=dict(message_document),
        message_document_hash=message.content_hash,
        page_url=page_url,
        unsubscribe_url=unsubscribe_url,
        sender_identity_ref=sender_identity_ref,
        content_audit_receipt_ref=audit_receipt_ref,
        content_audit_receipt_hash=audit_receipt_hash,
        payload_hash=payload_hash,
        frozen_at=effective_frozen_at,
    )
    return FrozenSmtpPayloadResult(payload.id, payload.payload_hash, True)


def _provider_endpoint(row: ChannelEndpoint) -> ProviderChannelEndpoint:
    try:
        authorization_basis = DataAuthorizationBasis(row.authorization_basis)
        status = EndpointStatus(row.status)
    except ValueError as exc:
        raise SmtpPersistenceError(
            "SMTP_ENDPOINT_CONTRACT_INVALID",
            "persisted SMTP endpoint has unsupported enum values",
        ) from exc
    values = {
        "endpoint_id": row.provider_endpoint_ref,
        "provider_id": SMTP_CHANNEL_PROVIDER_ID,
        "account_key": row.journey.normalized_account_key,
        "endpoint_type": EndpointType.CORPORATE_EMAIL,
        "normalized_endpoint": row.normalized_endpoint,
        "source_ref": row.source_ref,
        "authorization_basis": authorization_basis,
        "status": status,
        "simulation": row.simulation,
    }
    endpoint = ProviderChannelEndpoint(**values, content_hash=canonical_sha256(values))
    if endpoint.content_hash != row.content_hash:
        _fail(
            "SMTP_ENDPOINT_CONTENT_HASH_MISMATCH",
            "persisted endpoint does not reproduce its Provider content hash",
        )
    return endpoint


def _verified_record(row: ChannelEndpoint) -> VerifiedCorporateEmailRecord:
    if row.validated_at is None or row.valid_until is None:
        _fail("SMTP_ENDPOINT_NOT_VERIFIED", "SMTP endpoint lacks a verification window")
    if not SMTP_ENDPOINT_REASON_CODES.issubset(set(row.reason_codes)):
        _fail("SMTP_ENDPOINT_NOT_VERIFIED", "SMTP endpoint lacks corporate verification reasons")
    evidence = EvidenceObject.objects.filter(
        organization_id=row.organization_id,
        journey_id=row.journey_id,
        evidence_ref=row.source_ref,
    ).first()
    if evidence is None:
        _fail("SMTP_ENDPOINT_EVIDENCE_MISSING", "SMTP endpoint source evidence was not found")
    return VerifiedCorporateEmailRecord(
        endpoint=_provider_endpoint(row),
        corporate_domain_verified=True,
        evidence_content_hash=evidence.content_hash,
        verified_at=row.validated_at,
        valid_until=row.valid_until,
    )


def _validate_payload_row(payload: SmtpAuditedMessagePayload) -> AuditedSmtpMessage:
    message = payload.message_version
    endpoint = payload.channel_endpoint
    document = payload.message_document
    if payload.schema_version != SMTP_AUDITED_PAYLOAD_SCHEMA_VERSION:
        _fail("SMTP_AUDITED_PAYLOAD_VERSION_INVALID", "stored SMTP payload version is unsupported")
    if canonical_sha256(document) != payload.message_document_hash:
        _fail("SMTP_MESSAGE_DOCUMENT_HASH_MISMATCH", "stored SMTP message document drifted")
    audit_document = _audit_receipt_document(message)
    if payload.content_audit_receipt_ref != f"smtp-content-audit-{message.id}-v1":
        _fail("SMTP_AUDIT_RECEIPT_REF_MISMATCH", "stored SMTP audit receipt ref drifted")
    if canonical_sha256(audit_document) != payload.content_audit_receipt_hash:
        _fail("SMTP_AUDIT_RECEIPT_HASH_MISMATCH", "stored SMTP audit receipt drifted")
    projection = _payload_projection(
        message=message,
        endpoint=endpoint,
        message_document=document,
        page_url=payload.page_url,
        unsubscribe_url=payload.unsubscribe_url,
        sender_identity_ref=payload.sender_identity_ref,
        audit_receipt_ref=payload.content_audit_receipt_ref,
        audit_receipt_hash=payload.content_audit_receipt_hash,
        frozen_at=payload.frozen_at,
    )
    if canonical_sha256(projection) != payload.payload_hash:
        _fail("SMTP_AUDITED_PAYLOAD_HASH_MISMATCH", "stored SMTP audited payload drifted")
    try:
        return AuditedSmtpMessage(
            recipient_endpoint_id=endpoint.provider_endpoint_ref,
            page_version_id=message.page_version.provider_page_version_ref,
            page_content_hash=message.page_version.content_hash,
            page_url=payload.page_url,
            message_version_id=str(message.id),
            message_content_hash=message.content_hash,
            subject=str(document["subject"]),
            text_body=str(document["body"]),
            approved_claim_refs=tuple(str(item) for item in message.approved_claim_refs),
            sender_identity_ref=payload.sender_identity_ref,
            content_audit_passed=True,
            content_audit_receipt_ref=payload.content_audit_receipt_ref,
            content_audit_receipt_hash=payload.content_audit_receipt_hash,
            unsubscribe_url=payload.unsubscribe_url,
        )
    except (KeyError, PydanticValidationError) as exc:
        raise SmtpPersistenceError(
            "SMTP_AUDITED_PAYLOAD_INVALID",
            "stored SMTP payload cannot produce a valid Provider message",
        ) from exc


class DjangoCorporateEmailDirectory:
    """Organization/Journey-bound view of verified ChannelEndpoint rows."""

    def __init__(
        self,
        *,
        organization_id: UUID,
        journey_id: UUID,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._organization_id = organization_id
        self._journey_id = journey_id
        self._clock = clock or timezone.now

    def _query(self):
        return ChannelEndpoint.objects.select_related("journey").filter(
            organization_id=self._organization_id,
            journey_id=self._journey_id,
            execution_mode=ExecutionMode.SANDBOX,
            simulation=True,
            provider_binding_version=SMTP_PROVIDER_BINDING_VERSION,
            status=ChannelEndpointStatus.VALID,
        )

    def discover(self, account) -> tuple[VerifiedCorporateEmailRecord, ...]:
        if account.execution_mode is not ProviderExecutionMode.SANDBOX:
            _fail("SMTP_SANDBOX_SCOPE_REQUIRED", "SMTP directory admits SANDBOX only")
        now = _aware_now(self._clock)
        rows = tuple(
            self._query()
            .filter(
                journey__normalized_account_key=account.account_key,
                provider_scenario_ref=account.scenario_id,
                validated_at__isnull=False,
                validated_at__lte=now,
                valid_until__gt=now,
            )
            .order_by("id")
        )
        return tuple(_verified_record(row) for row in rows)

    def get(self, endpoint_id: str) -> VerifiedCorporateEmailRecord | None:
        now = _aware_now(self._clock)
        row = (
            self._query()
            .filter(
                provider_endpoint_ref=endpoint_id,
                validated_at__isnull=False,
                validated_at__lte=now,
                valid_until__gt=now,
            )
            .first()
        )
        return _verified_record(row) if row is not None else None


class DjangoAuditedMessageResolver:
    """Resolve exact MessageVersion/Page/Endpoint content without trusting caller text."""

    def __init__(
        self,
        *,
        organization_id: UUID,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._organization_id = organization_id
        self._clock = clock or timezone.now

    def resolve(self, *, journey, content, endpoint) -> AuditedSmtpMessage:
        now = _aware_now(self._clock)
        if journey.execution_mode is not ProviderExecutionMode.SANDBOX:
            _fail("SMTP_SANDBOX_SCOPE_REQUIRED", "SMTP resolver admits SANDBOX only")
        journey_id = _strict_uuid(journey.journey_id, field_name="journey_id")
        message_id = _strict_uuid(content.message_version_id, field_name="message_version_id")
        try:
            payload = SmtpAuditedMessagePayload.objects.select_related(
                "journey",
                "channel_endpoint__journey",
                "message_version__page_version",
            ).get(
                organization_id=self._organization_id,
                message_version_id=message_id,
                journey_id=journey_id,
                execution_mode=ExecutionMode.SANDBOX,
                simulation=True,
            )
        except SmtpAuditedMessagePayload.DoesNotExist as exc:
            raise SmtpPersistenceError(
                "SMTP_AUDITED_PAYLOAD_NOT_FOUND",
                "frozen audited SMTP payload was not found in the organization",
            ) from exc
        row = payload.channel_endpoint
        if (
            row.provider_endpoint_ref != journey.channel_endpoint_id
            or row.provider_endpoint_ref != endpoint.endpoint_id
            or row.provider_scenario_ref != journey.scenario_id
            or row.valid_until is None
            or row.valid_until <= now
            or payload.message_version.status != MessageStatus.READY
            or payload.message_version.page_version.status != PageStatus.READY
            or payload.message_version.page_version.expires_at <= now
        ):
            _fail("SMTP_AUDITED_PAYLOAD_STALE", "SMTP payload lineage is stale or out of scope")
        stored_endpoint = _provider_endpoint(row)
        if stored_endpoint != endpoint:
            _fail("SMTP_ENDPOINT_CONTRACT_MISMATCH", "provider endpoint differs from Growth row")
        resolved = _validate_payload_row(payload)
        expected = {
            "page_version_id": content.page_version_id,
            "page_content_hash": content.page_content_hash,
            "message_version_id": content.message_version_id,
            "message_content_hash": content.message_content_hash,
            "sender_identity_ref": content.sender_identity_ref,
        }
        for field_name, value in expected.items():
            if getattr(resolved, field_name) != value:
                _fail(
                    "SMTP_DELIVERY_CONTENT_MISMATCH",
                    f"DeliveryContent differs from persisted {field_name}",
                )
        if set(resolved.approved_claim_refs) != set(content.approved_claim_refs):
            _fail("SMTP_MESSAGE_CLAIM_SET_MISMATCH", "DeliveryContent Claim set differs")
        return resolved


class DjangoPostgresSmtpDeliveryStore:
    """Process-durable SMTP store with database row-lock/CAS semantics."""

    durable_across_processes = True

    def __init__(
        self,
        *,
        organization_id: UUID,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._organization_id = organization_id
        self._clock = clock or timezone.now

    def _ledger(self):
        return SmtpDeliveryLedgerEntry.objects.filter(organization_id=self._organization_id)

    def _envelope_from_row(self, row: SmtpDeliveryLedgerEntry) -> SmtpPreparedEnvelope:
        if canonical_sha256(row.envelope_document) != row.envelope_hash:
            _fail("SMTP_ENVELOPE_HASH_MISMATCH", "stored SMTP envelope drifted")
        envelope = _strict_json_model(
            SmtpPreparedEnvelope,
            row.envelope_document,
            reason_code="SMTP_ENVELOPE_DOCUMENT_INVALID",
        )
        if (
            envelope.prepared.prepared_delivery_id != row.prepared_delivery_id
            or envelope.prepared.idempotency_key != row.idempotency_key
            or envelope.request_hash != row.request_hash
            or envelope.prepared.content_hash != row.request_hash
        ):
            _fail("SMTP_ENVELOPE_SCOPE_MISMATCH", "stored SMTP envelope differs from ledger")
        return envelope

    def _result_from_row(self, row: SmtpDeliveryLedgerEntry) -> DeliveryResult | None:
        if row.state not in {
            SmtpDeliveryLedgerState.ACCEPTED,
            SmtpDeliveryLedgerState.FAILED,
        }:
            return None
        result = _strict_json_model(
            DeliveryResult,
            row.result_document,
            reason_code="SMTP_RESULT_DOCUMENT_INVALID",
        )
        expected_hash = canonical_sha256(result.model_dump(mode="python", exclude={"content_hash"}))
        if (
            result.prepared_delivery_id != row.prepared_delivery_id
            or result.delivery_id != row.delivery_id
            or result.provider_receipt_ref != row.provider_receipt_ref
            or result.content_hash != row.result_hash
            or result.content_hash != expected_hash
        ):
            _fail("SMTP_RESULT_SCOPE_MISMATCH", "stored SMTP result differs from ledger")
        return result

    def _payload_for_envelope(
        self,
        envelope: SmtpPreparedEnvelope,
    ) -> SmtpAuditedMessagePayload:
        prepared = envelope.prepared
        if (
            prepared.provider_id != SMTP_CHANNEL_PROVIDER_ID
            or prepared.execution_mode is not ProviderExecutionMode.SANDBOX
            or not prepared.simulation
            or prepared.organization_id != str(self._organization_id)
            or prepared.scenario_id is None
        ):
            _fail("SMTP_LEDGER_SCOPE_MISMATCH", "SMTP envelope is outside SANDBOX store scope")
        message_id = _strict_uuid(
            envelope.message.message_version_id,
            field_name="message_version_id",
        )
        journey_id = _strict_uuid(prepared.journey_id, field_name="journey_id")
        try:
            payload = SmtpAuditedMessagePayload.objects.select_related(
                "journey",
                "channel_endpoint__journey",
                "message_version__page_version",
            ).get(
                organization_id=self._organization_id,
                message_version_id=message_id,
                journey_id=journey_id,
                execution_mode=ExecutionMode.SANDBOX,
                simulation=True,
            )
        except SmtpAuditedMessagePayload.DoesNotExist as exc:
            raise SmtpPersistenceError(
                "SMTP_AUDITED_PAYLOAD_NOT_FOUND",
                "SMTP envelope has no durable audited payload",
            ) from exc
        if payload.channel_endpoint.provider_endpoint_ref != prepared.endpoint_id:
            _fail("SMTP_LEDGER_SCOPE_MISMATCH", "SMTP envelope endpoint differs from payload")
        if prepared.scenario_id != str(payload.scenario_id):
            _fail("SMTP_LEDGER_SCOPE_MISMATCH", "SMTP envelope scenario differs from payload")
        if _validate_payload_row(payload) != envelope.message:
            _fail("SMTP_LEDGER_PAYLOAD_MISMATCH", "SMTP envelope message differs from payload")
        if _provider_endpoint(payload.channel_endpoint) != envelope.endpoint:
            _fail("SMTP_LEDGER_ENDPOINT_MISMATCH", "SMTP envelope endpoint differs from row")
        return payload

    def prepare_once(self, envelope: SmtpPreparedEnvelope) -> SmtpPreparedEnvelope:
        validated = _strict_json_model(
            SmtpPreparedEnvelope,
            envelope.model_dump(mode="json"),
            reason_code="SMTP_ENVELOPE_DOCUMENT_INVALID",
        )
        payload = self._payload_for_envelope(validated)
        envelope_document = validated.model_dump(mode="json")
        envelope_hash = canonical_sha256(envelope_document)
        prepared = validated.prepared
        with transaction.atomic():
            existing = (
                self._ledger()
                .select_for_update()
                .filter(
                    execution_mode=ExecutionMode.SANDBOX,
                    scenario_id=payload.scenario_id,
                    idempotency_key=prepared.idempotency_key,
                )
                .first()
            )
            if existing is not None:
                if (
                    existing.request_hash != validated.request_hash
                    or existing.envelope_hash != envelope_hash
                ):
                    _fail(
                        "SMTP_PREPARE_IDEMPOTENCY_CONFLICT",
                        "SMTP idempotency key belongs to different immutable input",
                    )
                return self._envelope_from_row(existing)
            try:
                with transaction.atomic():
                    SmtpDeliveryLedgerEntry.objects.create(
                        organization_id=self._organization_id,
                        execution_mode=ExecutionMode.SANDBOX,
                        correlation_id=payload.correlation_id,
                        simulation=True,
                        scenario_id=payload.scenario_id,
                        journey_id=payload.journey_id,
                        message_payload=payload,
                        channel_endpoint_id=payload.channel_endpoint_id,
                        provider_id=SMTP_CHANNEL_PROVIDER_ID,
                        provider_version=SMTP_CHANNEL_PROVIDER_VERSION,
                        prepared_delivery_id=prepared.prepared_delivery_id,
                        idempotency_key=prepared.idempotency_key,
                        request_hash=validated.request_hash,
                        envelope_document=envelope_document,
                        envelope_hash=envelope_hash,
                        state=SmtpDeliveryLedgerState.PREPARED,
                    )
            except IntegrityError:
                existing = (
                    self._ledger()
                    .select_for_update()
                    .filter(
                        execution_mode=ExecutionMode.SANDBOX,
                        scenario_id=payload.scenario_id,
                        idempotency_key=prepared.idempotency_key,
                    )
                    .first()
                )
                if existing is None:
                    raise
                if (
                    existing.request_hash != validated.request_hash
                    or existing.envelope_hash != envelope_hash
                ):
                    _fail(
                        "SMTP_PREPARE_IDEMPOTENCY_CONFLICT",
                        "concurrent SMTP preparation used different immutable input",
                    )
                return self._envelope_from_row(existing)
        stored = self._ledger().get(
            execution_mode=ExecutionMode.SANDBOX,
            scenario_id=payload.scenario_id,
            idempotency_key=prepared.idempotency_key,
        )
        return self._envelope_from_row(stored)

    def get_prepared(self, prepared_delivery_id: str) -> SmtpPreparedEnvelope | None:
        row = self._ledger().filter(prepared_delivery_id=prepared_delivery_id).first()
        return self._envelope_from_row(row) if row is not None else None

    def claim_send(self, prepared_delivery_id: str) -> bool:
        with transaction.atomic():
            row = (
                self._ledger()
                .select_for_update()
                .filter(prepared_delivery_id=prepared_delivery_id)
                .first()
            )
            if row is None:
                _fail("SMTP_PREPARED_DELIVERY_UNKNOWN", "SMTP prepared delivery was not found")
            if row.state != SmtpDeliveryLedgerState.PREPARED:
                return False
            row.state = SmtpDeliveryLedgerState.SENDING
            row.send_claimed_at = _aware_now(self._clock)
            row.save(update_fields=["state", "send_claimed_at", "updated_at"])
            return True

    def get_result(self, prepared_delivery_id: str) -> DeliveryResult | None:
        row = self._ledger().filter(prepared_delivery_id=prepared_delivery_id).first()
        return self._result_from_row(row) if row is not None else None

    def get_result_by_delivery_id(self, delivery_id: str) -> DeliveryResult | None:
        row = self._ledger().filter(delivery_id=delivery_id).first()
        return self._result_from_row(row) if row is not None else None

    def record_result(self, result: DeliveryResult) -> None:
        validated = _strict_json_model(
            DeliveryResult,
            result.model_dump(mode="json"),
            reason_code="SMTP_RESULT_DOCUMENT_INVALID",
        )
        expected_hash = canonical_sha256(
            validated.model_dump(mode="python", exclude={"content_hash"})
        )
        if validated.content_hash != expected_hash:
            _fail("SMTP_RESULT_HASH_MISMATCH", "SMTP result content hash is invalid")
        if (
            validated.provider_id != SMTP_CHANNEL_PROVIDER_ID
            or validated.simulation is not True
            or validated.status not in {DeliveryStatusCode.SENT, DeliveryStatusCode.FAILED}
        ):
            _fail("SMTP_RESULT_SCOPE_MISMATCH", "SMTP result is outside SANDBOX ledger scope")
        with transaction.atomic():
            row = (
                self._ledger()
                .select_for_update()
                .filter(prepared_delivery_id=validated.prepared_delivery_id)
                .first()
            )
            if row is None:
                _fail("SMTP_PREPARED_DELIVERY_UNKNOWN", "SMTP prepared delivery was not found")
            existing = self._result_from_row(row)
            if existing is not None:
                if existing != validated:
                    _fail("SMTP_RECEIPT_CONFLICT", "SMTP terminal receipt changed")
                return
            if row.state != SmtpDeliveryLedgerState.SENDING:
                _fail("SMTP_SEND_NOT_CLAIMED", "SMTP result requires an active send claim")
            envelope = self._envelope_from_row(row)
            try:
                receipt_message_id = decode_smtp_message_id_receipt(validated.provider_receipt_ref)
            except ValueError as exc:
                raise SmtpPersistenceError(
                    "SMTP_RECEIPT_INVALID",
                    "SMTP receipt cannot reproduce the frozen Message-ID",
                ) from exc
            expected_delivery_id = (
                "smtp-delivery-" + hashlib.sha256(envelope.message_id.encode()).hexdigest()[:32]
            )
            if (
                receipt_message_id != envelope.message_id
                or validated.delivery_id != expected_delivery_id
                or validated.accepted_at < row.send_claimed_at
                or (
                    validated.status is DeliveryStatusCode.SENT
                    and validated.customer_side_effect_count != 1
                )
                or (
                    validated.status is DeliveryStatusCode.FAILED
                    and validated.customer_side_effect_count != 0
                )
            ):
                _fail("SMTP_RECEIPT_SCOPE_MISMATCH", "SMTP receipt differs from frozen send intent")
            result_document = validated.model_dump(mode="json")
            row.state = (
                SmtpDeliveryLedgerState.ACCEPTED
                if validated.status is DeliveryStatusCode.SENT
                else SmtpDeliveryLedgerState.FAILED
            )
            row.delivery_id = validated.delivery_id
            row.provider_receipt_ref = validated.provider_receipt_ref
            row.result_document = result_document
            row.result_hash = validated.content_hash
            row.terminal_at = validated.accepted_at
            row.save(
                update_fields=[
                    "state",
                    "delivery_id",
                    "provider_receipt_ref",
                    "result_document",
                    "result_hash",
                    "terminal_at",
                    "updated_at",
                ]
            )

    def mark_unknown(self, prepared_delivery_id: str) -> None:
        with transaction.atomic():
            row = (
                self._ledger()
                .select_for_update()
                .filter(prepared_delivery_id=prepared_delivery_id)
                .first()
            )
            if row is None:
                _fail("SMTP_PREPARED_DELIVERY_UNKNOWN", "SMTP prepared delivery was not found")
            if row.state == SmtpDeliveryLedgerState.SENDING:
                row.state = SmtpDeliveryLedgerState.UNKNOWN
                row.terminal_at = _aware_now(self._clock)
                row.save(update_fields=["state", "terminal_at", "updated_at"])
