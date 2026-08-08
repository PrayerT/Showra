"""Fail-closed SMTP corporate-email ChannelProvider.

This adapter deliberately owns no Campaign or policy decision.  The caller must
cross the existing delivery linearization fence before calling ``send``.  The
adapter then enforces only its provider boundary: one verified corporate
endpoint, one frozen audited message, an explicit SANDBOX allowlist or LIVE
switch, TLS, a real sender identity, and an at-most-once send claim supplied by
an injected ledger.

SMTP has no portable delivery-status lookup or provider idempotency API.  A
network exception after the send claim is therefore recorded as UNKNOWN and is
never retried by this adapter.  LIVE construction additionally requires a
ledger that declares process-durable claims; the in-memory implementation in
this module is intentionally suitable only for SANDBOX and tests.
"""

from __future__ import annotations

import base64
import hashlib
import os
import smtplib
import ssl
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    Field,
    SecretStr,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from .contracts import (
    ChannelCapabilities,
    ChannelEndpoint,
    ChannelEvent,
    ChannelValidationResult,
    ChannelWebhookEnvelope,
    ChannelWebhookEnvelopeV2,
    ContentHash,
    DataAuthorizationBasis,
    DeliveryCapability,
    DeliveryContent,
    DeliveryResult,
    DeliveryStatusCode,
    DeliveryStatusResult,
    EndpointStatus,
    EndpointType,
    ExecutionMode,
    Identifier,
    JourneyDeliveryContext,
    PreparedDelivery,
    ProviderDescriptor,
    ProviderKind,
    ReasonCode,
    StrictProviderDTO,
    TargetAccount,
    canonical_sha256,
)
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error

SMTP_CHANNEL_PROVIDER_ID = "showra-corporate-smtp-v1"
SMTP_CHANNEL_PROVIDER_VERSION = "adapter-v1"
SMTP_CONFIG_SCHEMA_VERSION = "smtp-channel-config-v1"
SMTP_MESSAGE_SCHEMA_VERSION = "smtp-audited-message-v1"
_RECEIPT_PREFIX = "smtp-message-id-b64-"
_MAX_MESSAGE_BODY_BYTES = 256_000
_DEFAULT_FREE_MAIL_DOMAINS = frozenset(
    {
        "126.com",
        "163.com",
        "gmail.com",
        "hotmail.com",
        "icloud.com",
        "outlook.com",
        "qq.com",
        "sina.com",
        "sohu.com",
        "yahoo.com",
    }
)

EmailValue = Annotated[
    StrictStr,
    Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]
HttpsUrl = Annotated[StrictStr, Field(min_length=9, max_length=2048)]


class SmtpTlsMode(StrEnum):
    STARTTLS = "STARTTLS"
    IMPLICIT_TLS = "IMPLICIT_TLS"


def _canonical_email(value: str) -> str:
    local, separator, domain = value.strip().partition("@")
    if not separator or not local or not domain:
        raise ValueError("email address must contain one local part and domain")
    if any(character in value for character in "\r\n\x00"):
        raise ValueError("email address cannot contain control characters")
    return f"{local}@{domain.lower()}"


def _email_domain(value: str) -> str:
    return value.rsplit("@", 1)[1].lower()


def _require_corporate_email(value: str, *, field_name: str) -> str:
    canonical = _canonical_email(value)
    domain = _email_domain(canonical)
    if domain in _DEFAULT_FREE_MAIL_DOMAINS or domain.endswith(
        (".example", ".invalid", ".localhost", ".local", ".test")
    ):
        raise ValueError(f"{field_name} must use a verified corporate domain")
    return canonical


def _require_https_url(value: str, *, field_name: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError(f"{field_name} must be an HTTPS URL without credentials or fragment")
    return value


class SmtpChannelConfig(StrictProviderDTO):
    """Immutable deployment binding; no field has an enabling default."""

    schema_version: Literal["smtp-channel-config-v1"] = SMTP_CONFIG_SCHEMA_VERSION
    execution_mode: Literal[ExecutionMode.SANDBOX, ExecutionMode.LIVE]
    host: Annotated[StrictStr, Field(min_length=1, max_length=253)]
    port: StrictInt = Field(ge=1, le=65535)
    tls_mode: SmtpTlsMode
    username: Annotated[StrictStr, Field(min_length=1, max_length=320)]
    password: SecretStr
    sender_address: EmailValue
    sender_display_name: Annotated[StrictStr, Field(min_length=1, max_length=120)]
    sender_identity_ref: Identifier
    reply_to_address: EmailValue
    regions: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    daily_limit: StrictInt = Field(ge=1, le=100_000)
    timeout_seconds: StrictInt = Field(default=30, ge=1, le=120)
    sandbox_allowlist: tuple[EmailValue, ...] = Field(default=(), max_length=100)
    live_send_enabled: StrictBool = False

    @field_validator("host")
    @classmethod
    def valid_host(cls, value: str) -> str:
        if (
            value != value.strip()
            or "://" in value
            or any(character in value for character in "/\\@\r\n\x00")
        ):
            raise ValueError("SMTP host must be a bare canonical hostname")
        return value.lower()

    @field_validator("username", "sender_display_name")
    @classmethod
    def no_control_characters(cls, value: str, info) -> str:
        if value != value.strip() or any(character in value for character in "\r\n\x00"):
            raise ValueError(f"{info.field_name} cannot contain control characters")
        return value

    @field_validator("sender_address", "reply_to_address")
    @classmethod
    def corporate_sender_addresses(cls, value: str, info) -> str:
        return _require_corporate_email(value, field_name=info.field_name)

    @field_validator("sandbox_allowlist")
    @classmethod
    def canonical_allowlist(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        canonical = tuple(_canonical_email(item) for item in values)
        if len(canonical) != len(set(canonical)):
            raise ValueError("sandbox_allowlist cannot contain duplicates")
        return canonical

    @field_validator("regions")
    @classmethod
    def unique_regions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("regions cannot contain duplicates")
        return values

    @model_validator(mode="after")
    def mode_is_explicitly_enabled(self) -> SmtpChannelConfig:
        if self.sender_address != self.reply_to_address and (
            _email_domain(self.sender_address) != _email_domain(self.reply_to_address)
        ):
            raise ValueError("sender and reply-to identities must use the same corporate domain")
        if not self.password.get_secret_value():
            raise ValueError("SMTP password cannot be empty")
        if self.execution_mode is ExecutionMode.SANDBOX:
            if not self.sandbox_allowlist:
                raise ValueError("SANDBOX SMTP requires a non-empty recipient allowlist")
            if self.live_send_enabled:
                raise ValueError("SANDBOX SMTP cannot enable LIVE sending")
        else:
            if self.sandbox_allowlist:
                raise ValueError("LIVE SMTP cannot carry a SANDBOX recipient allowlist")
            if not self.live_send_enabled:
                raise ValueError("LIVE SMTP requires the explicit live_send_enabled switch")
        return self


def _parse_bool(value: str, *, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes"}:
        return True
    if normalized in {"0", "false", "no", ""}:
        return False
    raise ValueError(f"{name} must be a strict boolean")


def load_smtp_channel_config(
    environment: Mapping[str, str] | None = None,
) -> SmtpChannelConfig | None:
    """Load the adapter binding, returning ``None`` only when explicitly disabled.

    Enabling with a missing or malformed value raises; there is no console,
    no-op, or simulated-success fallback.
    """

    values = os.environ if environment is None else environment
    if not _parse_bool(values.get("GROWTH_SMTP_ENABLED", "false"), name="GROWTH_SMTP_ENABLED"):
        return None

    required = (
        "GROWTH_SMTP_EXECUTION_MODE",
        "GROWTH_SMTP_HOST",
        "GROWTH_SMTP_PORT",
        "GROWTH_SMTP_TLS_MODE",
        "GROWTH_SMTP_USERNAME",
        "GROWTH_SMTP_PASSWORD",
        "GROWTH_SMTP_SENDER_ADDRESS",
        "GROWTH_SMTP_SENDER_DISPLAY_NAME",
        "GROWTH_SMTP_SENDER_IDENTITY_REF",
        "GROWTH_SMTP_REPLY_TO_ADDRESS",
        "GROWTH_SMTP_REGIONS",
        "GROWTH_SMTP_DAILY_LIMIT",
    )
    missing = tuple(name for name in required if not values.get(name, "").strip())
    if missing:
        raise ValueError(f"enabled SMTP configuration is incomplete: {', '.join(missing)}")

    try:
        port = int(values["GROWTH_SMTP_PORT"])
        daily_limit = int(values["GROWTH_SMTP_DAILY_LIMIT"])
        timeout_seconds = int(values.get("GROWTH_SMTP_TIMEOUT_SECONDS", "30"))
    except ValueError as exc:
        raise ValueError("SMTP port, daily limit, and timeout must be integers") from exc
    regions = tuple(
        item.strip() for item in values["GROWTH_SMTP_REGIONS"].split(",") if item.strip()
    )
    allowlist = tuple(
        item.strip()
        for item in values.get("GROWTH_SMTP_SANDBOX_ALLOWLIST", "").split(",")
        if item.strip()
    )
    return SmtpChannelConfig(
        execution_mode=ExecutionMode(values["GROWTH_SMTP_EXECUTION_MODE"].strip().upper()),
        host=values["GROWTH_SMTP_HOST"],
        port=port,
        tls_mode=SmtpTlsMode(values["GROWTH_SMTP_TLS_MODE"].strip().upper()),
        username=values["GROWTH_SMTP_USERNAME"],
        password=values["GROWTH_SMTP_PASSWORD"],
        sender_address=values["GROWTH_SMTP_SENDER_ADDRESS"],
        sender_display_name=values["GROWTH_SMTP_SENDER_DISPLAY_NAME"],
        sender_identity_ref=values["GROWTH_SMTP_SENDER_IDENTITY_REF"],
        reply_to_address=values["GROWTH_SMTP_REPLY_TO_ADDRESS"],
        regions=regions,
        daily_limit=daily_limit,
        timeout_seconds=timeout_seconds,
        sandbox_allowlist=allowlist,
        live_send_enabled=_parse_bool(
            values.get("GROWTH_SMTP_LIVE_SEND_ENABLED", "false"),
            name="GROWTH_SMTP_LIVE_SEND_ENABLED",
        ),
    )


class VerifiedCorporateEmailRecord(StrictProviderDTO):
    endpoint: ChannelEndpoint
    corporate_domain_verified: Literal[True] = True
    evidence_content_hash: ContentHash
    verified_at: AwareDatetime
    valid_until: AwareDatetime

    @model_validator(mode="after")
    def valid_record(self) -> VerifiedCorporateEmailRecord:
        if self.endpoint.endpoint_type is not EndpointType.CORPORATE_EMAIL:
            raise ValueError("SMTP directory records require a corporate email endpoint")
        if self.endpoint.authorization_basis not in {
            DataAuthorizationBasis.PUBLIC_CORPORATE,
            DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        }:
            raise ValueError("SMTP directory records require a corporate/authorized source")
        if self.endpoint.status not in {EndpointStatus.DISCOVERED, EndpointStatus.VALID}:
            raise ValueError("SMTP directory records cannot contain a blocked endpoint status")
        _require_corporate_email(
            self.endpoint.normalized_endpoint,
            field_name="normalized_endpoint",
        )
        expected_hash = canonical_sha256(
            self.endpoint.model_dump(mode="python", exclude={"content_hash"})
        )
        if self.endpoint.content_hash != expected_hash:
            raise ValueError("SMTP endpoint content hash does not match its frozen projection")
        if self.valid_until <= self.verified_at:
            raise ValueError("SMTP corporate-domain verification must have a future expiry")
        return self


@runtime_checkable
class CorporateEmailDirectory(Protocol):
    def discover(self, account: TargetAccount) -> tuple[VerifiedCorporateEmailRecord, ...]: ...

    def get(self, endpoint_id: str) -> VerifiedCorporateEmailRecord | None: ...


class StaticCorporateEmailDirectory:
    """Immutable directory useful for an admitted SANDBOX or injected fixture.

    LIVE callers should bind the same protocol to their durable verified-channel
    read model instead of constructing this process-local directory.
    """

    def __init__(self, records: tuple[VerifiedCorporateEmailRecord, ...]) -> None:
        by_endpoint: dict[str, VerifiedCorporateEmailRecord] = {}
        by_account: dict[str, list[VerifiedCorporateEmailRecord]] = {}
        for raw_record in records:
            record = VerifiedCorporateEmailRecord.model_validate(
                raw_record.model_dump(mode="python")
            )
            endpoint_id = record.endpoint.endpoint_id
            if endpoint_id in by_endpoint:
                raise ValueError("corporate email endpoint IDs must be unique")
            by_endpoint[endpoint_id] = record
            by_account.setdefault(record.endpoint.account_key, []).append(record)
        self._by_endpoint = MappingProxyType(by_endpoint)
        self._by_account = MappingProxyType(
            {key: tuple(items) for key, items in by_account.items()}
        )

    def discover(self, account: TargetAccount) -> tuple[VerifiedCorporateEmailRecord, ...]:
        return self._by_account.get(account.account_key, ())

    def get(self, endpoint_id: str) -> VerifiedCorporateEmailRecord | None:
        return self._by_endpoint.get(endpoint_id)


class AuditedSmtpMessage(StrictProviderDTO):
    """Resolved immutable payload; the resolver is the content/read-model boundary."""

    schema_version: Literal["smtp-audited-message-v1"] = SMTP_MESSAGE_SCHEMA_VERSION
    recipient_endpoint_id: Identifier
    page_version_id: Identifier
    page_content_hash: ContentHash
    page_url: HttpsUrl
    message_version_id: Identifier
    message_content_hash: ContentHash
    subject: Annotated[StrictStr, Field(min_length=1, max_length=255)]
    text_body: Annotated[StrictStr, Field(min_length=1, max_length=_MAX_MESSAGE_BODY_BYTES)]
    approved_claim_refs: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    sender_identity_ref: Identifier
    content_audit_passed: Literal[True] = True
    content_audit_receipt_ref: Identifier
    content_audit_receipt_hash: ContentHash
    unsubscribe_url: HttpsUrl
    consent_receipt_ref: Identifier | None = None
    consent_receipt_hash: ContentHash | None = None

    @field_validator("subject")
    @classmethod
    def subject_has_no_header_injection(cls, value: str) -> str:
        if "\r" in value or "\n" in value:
            raise ValueError("SMTP subject cannot contain newline characters")
        return value

    @field_validator("page_url", "unsubscribe_url")
    @classmethod
    def secure_urls(cls, value: str, info) -> str:
        return _require_https_url(value, field_name=info.field_name)

    @field_validator("approved_claim_refs")
    @classmethod
    def unique_claims(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("approved_claim_refs cannot contain duplicates")
        return values

    @model_validator(mode="after")
    def content_contains_required_links(self) -> AuditedSmtpMessage:
        if self.page_url not in self.text_body:
            raise ValueError("audited SMTP body must contain the frozen Showra page URL")
        if self.unsubscribe_url not in self.text_body:
            raise ValueError("audited SMTP body must contain the unsubscribe URL")
        if (self.consent_receipt_ref is None) != (self.consent_receipt_hash is None):
            raise ValueError("consent receipt reference and hash must be supplied together")
        return self


@runtime_checkable
class AuditedMessageResolver(Protocol):
    def resolve(
        self,
        *,
        journey: JourneyDeliveryContext,
        content: DeliveryContent,
        endpoint: ChannelEndpoint,
    ) -> AuditedSmtpMessage: ...


@runtime_checkable
class ConsentReceiptVerifier(Protocol):
    """Verify a receipt against the exact Journey, Campaign, and endpoint."""

    def verify(
        self,
        *,
        journey: JourneyDeliveryContext,
        endpoint: ChannelEndpoint,
        message: AuditedSmtpMessage,
    ) -> bool: ...


class SmtpPreparedEnvelope(StrictProviderDTO):
    prepared: PreparedDelivery
    endpoint: ChannelEndpoint
    message: AuditedSmtpMessage
    sender_address: EmailValue
    sender_display_name: StrictStr
    reply_to_address: EmailValue
    message_id: Annotated[StrictStr, Field(min_length=5, max_length=255)]
    request_hash: ContentHash


class SmtpSendState(StrEnum):
    PREPARED = "PREPARED"
    SENDING = "SENDING"
    ACCEPTED = "ACCEPTED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


@runtime_checkable
class SmtpDeliveryStore(Protocol):
    """Atomic storage contract required by SMTP's at-most-once boundary."""

    durable_across_processes: bool

    def prepare_once(self, envelope: SmtpPreparedEnvelope) -> SmtpPreparedEnvelope: ...

    def get_prepared(self, prepared_delivery_id: str) -> SmtpPreparedEnvelope | None: ...

    def claim_send(self, prepared_delivery_id: str) -> bool: ...

    def get_result(self, prepared_delivery_id: str) -> DeliveryResult | None: ...

    def get_result_by_delivery_id(self, delivery_id: str) -> DeliveryResult | None: ...

    def record_result(self, result: DeliveryResult) -> None: ...

    def mark_unknown(self, prepared_delivery_id: str) -> None: ...


class InMemorySmtpDeliveryStore:
    """Process-local conformance store; deliberately rejected for LIVE."""

    durable_across_processes = False

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prepared: dict[str, SmtpPreparedEnvelope] = {}
        self._idempotency: dict[tuple[str, str], tuple[str, str]] = {}
        self._state: dict[str, SmtpSendState] = {}
        self._results: dict[str, DeliveryResult] = {}
        self._delivery_results: dict[str, DeliveryResult] = {}

    def prepare_once(self, envelope: SmtpPreparedEnvelope) -> SmtpPreparedEnvelope:
        prepared = envelope.prepared
        scope = (prepared.organization_id, prepared.idempotency_key)
        with self._lock:
            existing = self._idempotency.get(scope)
            if existing is not None:
                request_hash, prepared_id = existing
                if request_hash != envelope.request_hash:
                    raise safety_error(
                        "SMTP_PREPARE_IDEMPOTENCY_CONFLICT",
                        "SMTP idempotency key was reused with different immutable input",
                    )
                return self._prepared[prepared_id]
            self._prepared[prepared.prepared_delivery_id] = envelope
            self._idempotency[scope] = (envelope.request_hash, prepared.prepared_delivery_id)
            self._state[prepared.prepared_delivery_id] = SmtpSendState.PREPARED
            return envelope

    def get_prepared(self, prepared_delivery_id: str) -> SmtpPreparedEnvelope | None:
        with self._lock:
            return self._prepared.get(prepared_delivery_id)

    def claim_send(self, prepared_delivery_id: str) -> bool:
        with self._lock:
            state = self._state.get(prepared_delivery_id)
            if state is SmtpSendState.PREPARED:
                self._state[prepared_delivery_id] = SmtpSendState.SENDING
                return True
            if state is None:
                raise input_error(
                    "SMTP_PREPARED_DELIVERY_UNKNOWN",
                    "SMTP prepared delivery was not found",
                )
            return False

    def get_result(self, prepared_delivery_id: str) -> DeliveryResult | None:
        with self._lock:
            return self._results.get(prepared_delivery_id)

    def get_result_by_delivery_id(self, delivery_id: str) -> DeliveryResult | None:
        with self._lock:
            return self._delivery_results.get(delivery_id)

    def record_result(self, result: DeliveryResult) -> None:
        with self._lock:
            current = self._results.get(result.prepared_delivery_id)
            if current is not None and current != result:
                raise safety_error(
                    "SMTP_RECEIPT_CONFLICT",
                    "SMTP receipt changed for one prepared delivery",
                )
            self._results[result.prepared_delivery_id] = result
            self._delivery_results[result.delivery_id] = result
            self._state[result.prepared_delivery_id] = (
                SmtpSendState.ACCEPTED
                if result.status is DeliveryStatusCode.SENT
                else SmtpSendState.FAILED
            )

    def mark_unknown(self, prepared_delivery_id: str) -> None:
        with self._lock:
            if prepared_delivery_id in self._state:
                self._state[prepared_delivery_id] = SmtpSendState.UNKNOWN


class SmtpTransportResult(StrictProviderDTO):
    accepted: StrictBool
    refusal_code: StrictInt | None = Field(default=None, ge=400, le=599)

    @model_validator(mode="after")
    def refusal_matches_acceptance(self) -> SmtpTransportResult:
        if self.accepted == (self.refusal_code is not None):
            raise ValueError("accepted transport results cannot carry a refusal code")
        return self


@runtime_checkable
class SmtpTransport(Protocol):
    def send(self, *, config: SmtpChannelConfig, message: EmailMessage) -> SmtpTransportResult: ...


class StdlibSmtpTransport:
    """One-attempt SMTP/TLS transport using Python's verified TLS context."""

    def send(self, *, config: SmtpChannelConfig, message: EmailMessage) -> SmtpTransportResult:
        context = ssl.create_default_context()
        if config.tls_mode is SmtpTlsMode.IMPLICIT_TLS:
            client_factory = smtplib.SMTP_SSL
            client_kwargs = {"context": context}
        else:
            client_factory = smtplib.SMTP
            client_kwargs = {}
        with client_factory(
            config.host,
            config.port,
            timeout=config.timeout_seconds,
            **client_kwargs,
        ) as client:
            client.ehlo()
            if config.tls_mode is SmtpTlsMode.STARTTLS:
                client.starttls(context=context)
                client.ehlo()
            client.login(config.username, config.password.get_secret_value())
            refused = client.send_message(
                message,
                from_addr=config.sender_address,
                to_addrs=(str(message["To"]),),
            )
        if not refused:
            return SmtpTransportResult(accepted=True)
        response = next(iter(refused.values()))
        raw_code = response[0] if isinstance(response, tuple) and response else 550
        code = raw_code if isinstance(raw_code, int) and 400 <= raw_code <= 599 else 550
        return SmtpTransportResult(accepted=False, refusal_code=code)


class SmtpCorporateEmailChannelProvider:
    """Corporate-email ChannelProvider with explicit mode admission."""

    def __init__(
        self,
        *,
        config: SmtpChannelConfig,
        directory: CorporateEmailDirectory,
        message_resolver: AuditedMessageResolver,
        delivery_store: SmtpDeliveryStore,
        consent_receipt_verifier: ConsentReceiptVerifier | None = None,
        transport: SmtpTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        try:
            validated_config = SmtpChannelConfig.model_validate(config.model_dump(mode="python"))
        except (AttributeError, ValidationError) as exc:
            raise ValueError("SMTP configuration failed its frozen contract") from exc
        if not isinstance(directory, CorporateEmailDirectory):
            raise TypeError("directory must implement CorporateEmailDirectory")
        if not isinstance(message_resolver, AuditedMessageResolver):
            raise TypeError("message_resolver must implement AuditedMessageResolver")
        if not isinstance(delivery_store, SmtpDeliveryStore):
            raise TypeError("delivery_store must implement SmtpDeliveryStore")
        if type(delivery_store.durable_across_processes) is not bool:
            raise TypeError("delivery_store durability declaration must be a strict boolean")
        if (
            validated_config.execution_mode is ExecutionMode.LIVE
            and not delivery_store.durable_across_processes
        ):
            raise ValueError("LIVE SMTP requires process-durable send claims and receipts")
        if validated_config.execution_mode is ExecutionMode.LIVE and not isinstance(
            consent_receipt_verifier,
            ConsentReceiptVerifier,
        ):
            raise ValueError("LIVE SMTP requires a channel-bound ConsentReceipt verifier")
        self._config = validated_config
        self._directory = directory
        self._message_resolver = message_resolver
        self._store = delivery_store
        self._consent_receipt_verifier = consent_receipt_verifier
        self._transport = transport or StdlibSmtpTransport()
        if not isinstance(self._transport, SmtpTransport):
            raise TypeError("transport must implement SmtpTransport")
        if now is not None and not callable(now):
            raise TypeError("SMTP clock must be callable")
        self._now = now or (lambda: datetime.now(UTC))

    @property
    def sender_identity_ref(self) -> str:
        """Return the immutable sender identity pinned by this deployment binding."""

        return self._config.sender_identity_ref

    def capabilities(self) -> ChannelCapabilities:
        mode = self._config.execution_mode
        return ChannelCapabilities(
            descriptor=ProviderDescriptor(
                provider_id=SMTP_CHANNEL_PROVIDER_ID,
                provider_version=SMTP_CHANNEL_PROVIDER_VERSION,
                provider_kind=ProviderKind.CHANNEL,
                supported_modes=(mode,),
                simulation=False,
                network_access=True,
                customer_side_effects=True,
            ),
            delivery_capability=(
                DeliveryCapability.LIVE_SEND
                if mode is ExecutionMode.LIVE
                else DeliveryCapability.SANDBOX_ALLOWLIST
            ),
            official_or_authorized_interface=True,
            requires_human_login=False,
            requires_captcha=False,
            supports_delivery_status=False,
            supports_reply=False,
            supports_unsubscribe=True,
            daily_limit=self._config.daily_limit,
            regions=self._config.regions,
            fee_micros_per_send=0,
        )

    def discover(self, account: TargetAccount) -> tuple[ChannelEndpoint, ...]:
        self._assert_mode(account.execution_mode, account.scenario_id)
        if account.geographic_region not in self._config.regions:
            return ()
        records = self._directory.discover(account)
        if len(records) > 1:
            raise safety_error(
                "SMTP_MULTIPLE_ENDPOINTS_FORBIDDEN",
                "SMTP v1 admits exactly one preferred corporate endpoint per account",
            )
        if not records:
            return ()
        record = self._validated_directory_record(records[0])
        if record.endpoint.account_key != account.account_key:
            raise safety_error(
                "SMTP_ENDPOINT_ACCOUNT_MISMATCH",
                "corporate endpoint belongs to a different target account",
            )
        self._assert_endpoint(record)
        return (record.endpoint,)

    def validate(self, endpoint: ChannelEndpoint) -> ChannelValidationResult:
        record = self._record_for(endpoint)
        now = self._aware_now()
        if record.valid_until <= now:
            status = EndpointStatus.EXPIRED
            reasons: tuple[ReasonCode, ...] = ("CORPORATE_DOMAIN_VERIFICATION_EXPIRED",)
            valid_until = record.valid_until
        else:
            status = EndpointStatus.VALID
            reasons = (
                "CORPORATE_EMAIL_SOURCE_VERIFIED",
                "CORPORATE_EMAIL_DOMAIN_VERIFIED",
            )
            valid_until = record.valid_until
        if record.verified_at > now:
            status = EndpointStatus.INVALID
            reasons = ("CORPORATE_DOMAIN_VERIFICATION_NOT_YET_VALID",)
            valid_until = record.valid_until
        values = {
            "endpoint_id": endpoint.endpoint_id,
            "provider_id": SMTP_CHANNEL_PROVIDER_ID,
            "status": status,
            "reason_codes": reasons,
            "validated_at": now,
            "valid_until": valid_until,
        }
        return ChannelValidationResult(**values, content_hash=canonical_sha256(values))

    def prepare(
        self,
        journey: JourneyDeliveryContext,
        content: DeliveryContent,
    ) -> PreparedDelivery:
        self._assert_mode(journey.execution_mode, journey.scenario_id)
        raw_record = self._directory.get(journey.channel_endpoint_id)
        if raw_record is None:
            raise input_error(
                "SMTP_ENDPOINT_NOT_FOUND",
                "selected corporate endpoint was not found",
            )
        record = self._validated_directory_record(raw_record)
        self._assert_endpoint(record)
        now = self._aware_now()
        if record.verified_at > now:
            raise safety_error(
                "SMTP_ENDPOINT_VERIFICATION_NOT_YET_VALID",
                "corporate endpoint verification is not effective yet",
            )
        if record.valid_until <= now:
            raise safety_error(
                "SMTP_ENDPOINT_VERIFICATION_EXPIRED",
                "corporate endpoint verification expired before preparation",
            )
        endpoint = record.endpoint
        if endpoint.account_key == "" or endpoint.endpoint_id != journey.channel_endpoint_id:
            raise safety_error("SMTP_ENDPOINT_SCOPE_MISMATCH", "SMTP endpoint scope does not match")
        recipient = _canonical_email(endpoint.normalized_endpoint)
        if self._config.execution_mode is ExecutionMode.SANDBOX and (
            recipient not in self._config.sandbox_allowlist
        ):
            raise safety_error(
                "SMTP_SANDBOX_RECIPIENT_NOT_ALLOWLISTED",
                "SANDBOX recipient is outside the explicit allowlist",
            )

        try:
            message = AuditedSmtpMessage.model_validate(
                self._message_resolver.resolve(
                    journey=journey,
                    content=content,
                    endpoint=endpoint,
                ).model_dump(mode="python")
            )
        except (AttributeError, ValidationError) as exc:
            raise safety_error(
                "SMTP_AUDITED_CONTENT_INVALID",
                "resolved SMTP content failed its frozen audited-message contract",
            ) from exc
        self._validate_resolved_message(content=content, endpoint=endpoint, message=message)
        if (
            self._config.execution_mode is ExecutionMode.LIVE
            and message.consent_receipt_ref is None
        ):
            raise safety_error(
                "SMTP_LIVE_CONSENT_RECEIPT_REQUIRED",
                "LIVE SMTP requires a channel-bound consent or active procurement receipt",
            )
        if self._config.execution_mode is ExecutionMode.LIVE:
            verifier = self._consent_receipt_verifier
            if verifier is None or not verifier.verify(
                journey=journey,
                endpoint=endpoint,
                message=message,
            ):
                raise safety_error(
                    "SMTP_LIVE_CONSENT_RECEIPT_INVALID",
                    "LIVE consent receipt did not verify for this Campaign and endpoint",
                )

        request_projection = {
            "journey": journey.model_dump(mode="json"),
            "content": content.model_dump(mode="json"),
            "endpoint_hash": endpoint.content_hash,
            "message": message.model_dump(mode="json"),
            "provider_version": SMTP_CHANNEL_PROVIDER_VERSION,
        }
        request_hash = canonical_sha256(request_projection)
        stable_digest = hashlib.sha256(
            f"{journey.organization_id}\0{journey.idempotency_key}\0{request_hash}".encode()
        ).hexdigest()
        prepared_id = f"smtp-prepared-{stable_digest[:32]}"
        message_id = f"<showra-{stable_digest[:40]}@{_email_domain(self._config.sender_address)}>"
        prepared_values = {
            "prepared_delivery_id": prepared_id,
            "provider_id": SMTP_CHANNEL_PROVIDER_ID,
            "execution_mode": journey.execution_mode,
            "scenario_id": journey.scenario_id,
            "organization_id": journey.organization_id,
            "journey_id": journey.journey_id,
            "endpoint_id": endpoint.endpoint_id,
            "logical_operation_id": journey.logical_operation_id,
            "action_version": journey.action_version,
            "idempotency_key": journey.idempotency_key,
            "business_offset_seconds": journey.business_offset_seconds,
            "authorization_fence": canonical_sha256(
                {
                    "runtime_binding_id": journey.runtime_binding_id,
                    "activation_epoch": journey.activation_epoch,
                    "binding_generation": journey.binding_generation,
                    "campaign_id": journey.campaign_id,
                    "endpoint_hash": endpoint.content_hash,
                    "message_content_hash": content.message_content_hash,
                }
            ),
            "content_hash": request_hash,
            # SANDBOX is a real network provider inside a scenario-scoped test
            # lineage.  LIVE never admits such a simulation-marked endpoint.
            "simulation": endpoint.simulation,
        }
        prepared = PreparedDelivery(**prepared_values)
        envelope = SmtpPreparedEnvelope(
            prepared=prepared,
            endpoint=endpoint,
            message=message,
            sender_address=self._config.sender_address,
            sender_display_name=self._config.sender_display_name,
            reply_to_address=self._config.reply_to_address,
            message_id=message_id,
            request_hash=request_hash,
        )
        stored = self._store.prepare_once(envelope)
        if stored.request_hash != request_hash or stored.prepared.content_hash != request_hash:
            raise safety_error(
                "SMTP_PREPARED_LEDGER_CONFLICT",
                "SMTP prepared ledger returned a different immutable request",
            )
        return stored.prepared

    def send(self, prepared: PreparedDelivery) -> DeliveryResult:
        envelope = self._store.get_prepared(prepared.prepared_delivery_id)
        if envelope is None or envelope.prepared != prepared:
            raise input_error(
                "SMTP_PREPARED_DELIVERY_UNKNOWN",
                "prepared SMTP delivery is missing or differs from the durable ledger",
            )
        self._assert_mode(prepared.execution_mode, prepared.scenario_id)
        existing = self._store.get_result(prepared.prepared_delivery_id)
        if existing is not None:
            return existing
        claimed = self._store.claim_send(prepared.prepared_delivery_id)
        if not claimed:
            existing = self._store.get_result(prepared.prepared_delivery_id)
            if existing is not None:
                return existing
            raise safety_error(
                "SMTP_SEND_OUTCOME_UNKNOWN",
                "SMTP send was already claimed and has no terminal receipt; do not retry",
            )

        email_message = self._build_message(envelope)
        try:
            raw_transport_result = self._transport.send(
                config=self._config,
                message=email_message,
            )
            transport_result = SmtpTransportResult.model_validate(
                raw_transport_result.model_dump(mode="python")
            )
        except smtplib.SMTPAuthenticationError as exc:
            self._store.mark_unknown(prepared.prepared_delivery_id)
            raise LiveProviderError(
                "SMTP_AUTHENTICATION_FAILED",
                "SMTP authentication failed; delivery outcome is not replayed",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
            ) from exc
        except (TimeoutError, OSError, smtplib.SMTPException) as exc:
            self._store.mark_unknown(prepared.prepared_delivery_id)
            raise LiveProviderError(
                "SMTP_SEND_OUTCOME_UNKNOWN",
                "SMTP transport ended without a trustworthy acceptance receipt; do not retry",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=False,
            ) from exc
        except Exception as exc:
            self._store.mark_unknown(prepared.prepared_delivery_id)
            raise LiveProviderError(
                "SMTP_TRANSPORT_CONTRACT_FAILED",
                "SMTP transport failed outside its declared error contract; do not retry",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from exc

        accepted_at = self._aware_now()
        message_id_digest = hashlib.sha256(envelope.message_id.encode()).hexdigest()
        delivery_id = f"smtp-delivery-{message_id_digest[:32]}"
        receipt_ref = _encode_message_id_receipt(envelope.message_id)
        result_values = {
            "delivery_id": delivery_id,
            "provider_id": SMTP_CHANNEL_PROVIDER_ID,
            "prepared_delivery_id": prepared.prepared_delivery_id,
            "provider_receipt_ref": receipt_ref,
            "status": (
                DeliveryStatusCode.SENT if transport_result.accepted else DeliveryStatusCode.FAILED
            ),
            "accepted_at": accepted_at,
            "simulation": prepared.simulation,
            "customer_side_effect_count": 1 if transport_result.accepted else 0,
        }
        result = DeliveryResult(**result_values, content_hash=canonical_sha256(result_values))
        self._store.record_result(result)
        return result

    def poll(self, delivery_id: str) -> DeliveryStatusResult:
        result = self._store.get_result_by_delivery_id(delivery_id)
        if result is None:
            raise input_error("SMTP_DELIVERY_NOT_FOUND", "SMTP delivery receipt was not found")
        values = {
            "delivery_id": result.delivery_id,
            "provider_id": SMTP_CHANNEL_PROVIDER_ID,
            "status": DeliveryStatusCode.UNKNOWN,
            "checked_at": self._aware_now(),
            "simulation": result.simulation,
        }
        return DeliveryStatusResult(**values, content_hash=canonical_sha256(values))

    def handle_webhook(
        self,
        payload: ChannelWebhookEnvelope | ChannelWebhookEnvelopeV2,
    ) -> ChannelEvent:
        del payload
        raise input_error(
            "SMTP_WEBHOOK_UNSUPPORTED",
            "plain SMTP has no authenticated delivery/reply webhook capability",
        )

    def _assert_mode(self, mode: ExecutionMode, scenario_id: str | None) -> None:
        if mode is not self._config.execution_mode:
            raise safety_error("SMTP_EXECUTION_MODE_MISMATCH", "SMTP execution mode mismatches")
        if mode is ExecutionMode.LIVE and scenario_id is not None:
            raise safety_error("SMTP_LIVE_SCENARIO_FORBIDDEN", "LIVE SMTP cannot carry a scenario")
        if mode is ExecutionMode.SANDBOX and scenario_id is None:
            raise safety_error("SMTP_SANDBOX_SCENARIO_REQUIRED", "SANDBOX SMTP requires a scenario")

    def _record_for(self, endpoint: ChannelEndpoint) -> VerifiedCorporateEmailRecord:
        raw_record = self._directory.get(endpoint.endpoint_id)
        if raw_record is None:
            raise safety_error(
                "SMTP_ENDPOINT_DIRECTORY_MISMATCH",
                "endpoint is absent from the verified corporate directory",
            )
        record = self._validated_directory_record(raw_record)
        if record.endpoint != endpoint:
            raise safety_error(
                "SMTP_ENDPOINT_DIRECTORY_MISMATCH",
                "endpoint is absent from or differs from the verified corporate directory",
            )
        self._assert_endpoint(record)
        return record

    def _assert_endpoint(self, record: VerifiedCorporateEmailRecord) -> None:
        endpoint = record.endpoint
        if endpoint.provider_id != SMTP_CHANNEL_PROVIDER_ID:
            raise safety_error(
                "SMTP_ENDPOINT_PROVIDER_MISMATCH",
                "endpoint belongs to a different channel provider",
            )
        if self._config.execution_mode is ExecutionMode.LIVE and endpoint.simulation:
            raise safety_error(
                "SMTP_LIVE_SIMULATION_ENDPOINT_FORBIDDEN",
                "LIVE SMTP cannot use a simulation-lineage endpoint",
            )
        _require_corporate_email(endpoint.normalized_endpoint, field_name="normalized_endpoint")

    @staticmethod
    def _validated_directory_record(
        record: VerifiedCorporateEmailRecord,
    ) -> VerifiedCorporateEmailRecord:
        try:
            return VerifiedCorporateEmailRecord.model_validate(record.model_dump(mode="python"))
        except (AttributeError, ValidationError) as exc:
            raise safety_error(
                "SMTP_ENDPOINT_DIRECTORY_RECORD_INVALID",
                "corporate endpoint directory returned an invalid frozen record",
            ) from exc

    def _validate_resolved_message(
        self,
        *,
        content: DeliveryContent,
        endpoint: ChannelEndpoint,
        message: AuditedSmtpMessage,
    ) -> None:
        expected = {
            "recipient_endpoint_id": endpoint.endpoint_id,
            "page_version_id": content.page_version_id,
            "page_content_hash": content.page_content_hash,
            "message_version_id": content.message_version_id,
            "message_content_hash": content.message_content_hash,
            "sender_identity_ref": content.sender_identity_ref,
        }
        for field_name, value in expected.items():
            if getattr(message, field_name) != value:
                raise safety_error(
                    "SMTP_AUDITED_CONTENT_MISMATCH",
                    f"audited SMTP content mismatches {field_name}",
                )
        if message.sender_identity_ref != self._config.sender_identity_ref:
            raise safety_error(
                "SMTP_SENDER_IDENTITY_MISMATCH",
                "audited sender identity differs from the SMTP binding",
            )
        if set(message.approved_claim_refs) != set(content.approved_claim_refs):
            raise safety_error(
                "SMTP_APPROVED_CLAIM_SET_MISMATCH",
                "audited SMTP Claim set differs from the delivery intent",
            )
        if not content.unsubscribe_supported:
            raise safety_error(
                "SMTP_UNSUBSCRIBE_REQUIRED",
                "SMTP preparation requires an audited unsubscribe route",
            )
        if len(message.text_body.encode("utf-8")) > _MAX_MESSAGE_BODY_BYTES:
            raise safety_error("SMTP_MESSAGE_TOO_LARGE", "SMTP message exceeds the byte limit")

    def _build_message(self, envelope: SmtpPreparedEnvelope) -> EmailMessage:
        recipient = envelope.endpoint.normalized_endpoint
        if self._config.execution_mode is ExecutionMode.SANDBOX and (
            _canonical_email(recipient) not in self._config.sandbox_allowlist
        ):
            raise safety_error(
                "SMTP_SANDBOX_RECIPIENT_NOT_ALLOWLISTED",
                "SANDBOX recipient left the allowlist after preparation",
            )
        message = EmailMessage()
        message["From"] = formataddr((envelope.sender_display_name, envelope.sender_address))
        message["To"] = recipient
        message["Reply-To"] = envelope.reply_to_address
        message["Subject"] = envelope.message.subject
        message["Message-ID"] = envelope.message_id
        message["Date"] = self._aware_now()
        message["List-Unsubscribe"] = f"<{envelope.message.unsubscribe_url}>"
        message.set_content(envelope.message.text_body)
        return message

    def _aware_now(self) -> datetime:
        value = self._now()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise safety_error("SMTP_CLOCK_INVALID", "SMTP adapter requires an aware clock")
        return value.astimezone(UTC)


def _encode_message_id_receipt(message_id: str) -> str:
    encoded = base64.urlsafe_b64encode(message_id.encode()).decode().rstrip("=")
    return f"{_RECEIPT_PREFIX}{encoded}"


def decode_smtp_message_id_receipt(receipt_ref: str) -> str:
    if not receipt_ref.startswith(_RECEIPT_PREFIX):
        raise ValueError("receipt is not an SMTP Message-ID reference")
    encoded = receipt_ref[len(_RECEIPT_PREFIX) :]
    padding = "=" * (-len(encoded) % 4)
    try:
        decoded = base64.b64decode(
            f"{encoded}{padding}",
            altchars=b"-_",
            validate=True,
        ).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("SMTP Message-ID receipt is malformed") from exc
    if not decoded.startswith("<showra-") or not decoded.endswith(">") or "@" not in decoded:
        raise ValueError("SMTP Message-ID receipt has an invalid shape")
    return decoded
