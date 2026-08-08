from __future__ import annotations

import smtplib
import threading
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest

from providers.contracts import (
    ChannelEndpoint,
    ChannelProvider,
    DataAuthorizationBasis,
    DeliveryCapability,
    DeliveryContent,
    DeliveryStatusCode,
    EndpointStatus,
    EndpointType,
    ExecutionMode,
    JourneyDeliveryContext,
    TargetAccount,
    canonical_sha256,
)
from providers.errors import LiveProviderError, LiveProviderErrorCategory
from providers.registry import ProviderRegistry
from providers.smtp_channel import (
    SMTP_CHANNEL_PROVIDER_ID,
    AuditedSmtpMessage,
    InMemorySmtpDeliveryStore,
    SmtpChannelConfig,
    SmtpCorporateEmailChannelProvider,
    SmtpTlsMode,
    SmtpTransportResult,
    StaticCorporateEmailDirectory,
    StdlibSmtpTransport,
    VerifiedCorporateEmailRecord,
    decode_smtp_message_id_receipt,
    load_smtp_channel_config,
)

NOW = datetime(2026, 8, 8, 8, 0, tzinfo=UTC)
HASH_A = "sha256:" + "a" * 64
HASH_B = "sha256:" + "b" * 64


class StaticAuditedMessageResolver:
    def __init__(self, message: AuditedSmtpMessage) -> None:
        self.message = message

    def resolve(self, *, journey, content, endpoint) -> AuditedSmtpMessage:
        del journey, content, endpoint
        return self.message


class RecordingTransport:
    def __init__(self, *, result: SmtpTransportResult | None = None, error=None) -> None:
        self.result = result or SmtpTransportResult(accepted=True)
        self.error = error
        self.messages: list[EmailMessage] = []

    def send(self, *, config, message) -> SmtpTransportResult:
        del config
        self.messages.append(message)
        if self.error is not None:
            raise self.error
        return self.result


class DurableTestStore(InMemorySmtpDeliveryStore):
    durable_across_processes = True


class AllowConsentReceiptVerifier:
    def verify(self, *, journey, endpoint, message) -> bool:
        return bool(
            journey.campaign_id
            and endpoint.endpoint_id == message.recipient_endpoint_id
            and message.consent_receipt_ref
        )


def _config(
    mode: ExecutionMode = ExecutionMode.SANDBOX,
    *,
    allowlist: tuple[str, ...] = ("procurement@buyer-corp.cn",),
    live_send_enabled: bool = False,
) -> SmtpChannelConfig:
    return SmtpChannelConfig(
        execution_mode=mode,
        host="smtp.supplier-corp.cn",
        port=465,
        tls_mode=SmtpTlsMode.IMPLICIT_TLS,
        username="growth@supplier-corp.cn",
        password="not-a-real-password",
        sender_address="growth@supplier-corp.cn",
        sender_display_name="供应商业务团队",
        sender_identity_ref="sender-supplier-growth-v1",
        reply_to_address="growth@supplier-corp.cn",
        regions=("CN-JS",),
        daily_limit=10,
        sandbox_allowlist=allowlist,
        live_send_enabled=live_send_enabled,
    )


def _endpoint(address: str = "procurement@buyer-corp.cn") -> ChannelEndpoint:
    values = {
        "endpoint_id": "smtp-endpoint-buyer-1",
        "provider_id": SMTP_CHANNEL_PROVIDER_ID,
        "account_key": "buyer-corp-1",
        "endpoint_type": EndpointType.CORPORATE_EMAIL,
        "normalized_endpoint": address,
        "source_ref": "verified-source-buyer-1",
        "authorization_basis": DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        "status": EndpointStatus.DISCOVERED,
        "simulation": False,
    }
    return ChannelEndpoint(**values, content_hash=canonical_sha256(values))


def _directory(address: str = "procurement@buyer-corp.cn") -> StaticCorporateEmailDirectory:
    return StaticCorporateEmailDirectory(
        (
            VerifiedCorporateEmailRecord(
                endpoint=_endpoint(address),
                corporate_domain_verified=True,
                evidence_content_hash=HASH_A,
                verified_at=NOW - timedelta(days=1),
                valid_until=NOW + timedelta(days=30),
            ),
        )
    )


def _message(
    *,
    message_content_hash: str = HASH_A,
    consent: bool = False,
) -> AuditedSmtpMessage:
    page_url = "https://showra.example.cn/s/opaque-page-token"
    unsubscribe_url = "https://showra.example.cn/u/opaque-unsubscribe-token"
    return AuditedSmtpMessage(
        recipient_endpoint_id="smtp-endpoint-buyer-1",
        page_version_id="page-version-1",
        page_content_hash=HASH_A,
        page_url=page_url,
        message_version_id="message-version-1",
        message_content_hash=message_content_hash,
        subject="粉末冶金齿轮 DFM 验证资料",
        text_body=(
            "您好，以下资料用于贵司供应商验证，具体适配仍需图纸确认。\n"
            f"查看专属页面：{page_url}\n"
            f"如不希望继续接收，请退订：{unsubscribe_url}"
        ),
        approved_claim_refs=("claim-density-v1",),
        sender_identity_ref="sender-supplier-growth-v1",
        content_audit_passed=True,
        content_audit_receipt_ref="content-audit-receipt-1",
        content_audit_receipt_hash=HASH_B,
        unsubscribe_url=unsubscribe_url,
        consent_receipt_ref="consent-receipt-1" if consent else None,
        consent_receipt_hash=HASH_A if consent else None,
    )


def _account(mode: ExecutionMode = ExecutionMode.SANDBOX) -> TargetAccount:
    return TargetAccount(
        execution_mode=mode,
        scenario_id="sandbox-canary-1" if mode is ExecutionMode.SANDBOX else None,
        account_key="buyer-corp-1",
        legal_name="买方工业有限公司",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        evidence_refs=("verified-source-buyer-1",),
    )


def _context(mode: ExecutionMode = ExecutionMode.SANDBOX) -> JourneyDeliveryContext:
    return JourneyDeliveryContext(
        execution_mode=mode,
        scenario_id="sandbox-canary-1" if mode is ExecutionMode.SANDBOX else None,
        organization_id="supplier-org-1",
        journey_id="journey-1",
        campaign_id="campaign-1",
        channel_endpoint_id="smtp-endpoint-buyer-1",
        runtime_binding_id="binding-1",
        activation_epoch=1,
        binding_generation=1,
        logical_operation_id="delivery-operation-1",
        action_version=1,
        idempotency_key="delivery-idempotency-1",
    )


def _content(message_content_hash: str = HASH_A) -> DeliveryContent:
    return DeliveryContent(
        page_version_id="page-version-1",
        page_content_hash=HASH_A,
        message_version_id="message-version-1",
        message_content_hash=message_content_hash,
        approved_claim_refs=("claim-density-v1",),
        sender_identity_ref="sender-supplier-growth-v1",
        unsubscribe_supported=True,
    )


def _provider(
    *,
    config: SmtpChannelConfig | None = None,
    directory: StaticCorporateEmailDirectory | None = None,
    message: AuditedSmtpMessage | None = None,
    store: InMemorySmtpDeliveryStore | None = None,
    transport: RecordingTransport | None = None,
) -> tuple[SmtpCorporateEmailChannelProvider, RecordingTransport]:
    selected_transport = transport or RecordingTransport()
    provider = SmtpCorporateEmailChannelProvider(
        config=config or _config(),
        directory=directory or _directory(),
        message_resolver=StaticAuditedMessageResolver(message or _message()),
        delivery_store=store or InMemorySmtpDeliveryStore(),
        consent_receipt_verifier=(
            AllowConsentReceiptVerifier()
            if config is not None and config.execution_mode is ExecutionMode.LIVE
            else None
        ),
        transport=selected_transport,
        now=lambda: NOW,
    )
    return provider, selected_transport


def test_capabilities_are_explicit_and_channel_protocol_conformant() -> None:
    provider, _ = _provider()

    assert isinstance(provider, ChannelProvider)
    capabilities = provider.capabilities()
    assert capabilities.descriptor.supported_modes == (ExecutionMode.SANDBOX,)
    assert capabilities.descriptor.simulation is False
    assert capabilities.descriptor.network_access is True
    assert capabilities.descriptor.customer_side_effects is True
    assert capabilities.delivery_capability is DeliveryCapability.SANDBOX_ALLOWLIST
    assert capabilities.supports_delivery_status is False
    assert capabilities.supports_reply is False
    assert capabilities.supports_unsubscribe is True

    registry = ProviderRegistry(execution_mode=ExecutionMode.SANDBOX)
    registry.register_channel(provider)
    assert (
        registry.channel(
            SMTP_CHANNEL_PROVIDER_ID,
            required_delivery_capability=DeliveryCapability.SANDBOX_ALLOWLIST,
        )
        is provider
    )


def test_configuration_is_disabled_by_default_and_never_falls_back() -> None:
    assert load_smtp_channel_config({}) is None

    with pytest.raises(ValueError, match="incomplete"):
        load_smtp_channel_config({"GROWTH_SMTP_ENABLED": "true"})

    with pytest.raises(ValueError, match="explicit live_send_enabled"):
        _config(ExecutionMode.LIVE, allowlist=(), live_send_enabled=False)

    with pytest.raises(ValueError, match="recipient allowlist"):
        _config(ExecutionMode.SANDBOX, allowlist=())


def test_environment_loader_builds_only_an_explicit_complete_sandbox_binding() -> None:
    config = load_smtp_channel_config(
        {
            "GROWTH_SMTP_ENABLED": "true",
            "GROWTH_SMTP_EXECUTION_MODE": "SANDBOX",
            "GROWTH_SMTP_HOST": "smtp.supplier-corp.cn",
            "GROWTH_SMTP_PORT": "587",
            "GROWTH_SMTP_TLS_MODE": "STARTTLS",
            "GROWTH_SMTP_USERNAME": "growth@supplier-corp.cn",
            "GROWTH_SMTP_PASSWORD": "injected-secret",
            "GROWTH_SMTP_SENDER_ADDRESS": "growth@supplier-corp.cn",
            "GROWTH_SMTP_SENDER_DISPLAY_NAME": "供应商业务团队",
            "GROWTH_SMTP_SENDER_IDENTITY_REF": "sender-supplier-growth-v1",
            "GROWTH_SMTP_REPLY_TO_ADDRESS": "growth@supplier-corp.cn",
            "GROWTH_SMTP_REGIONS": "CN-JS,CN-ZJ",
            "GROWTH_SMTP_DAILY_LIMIT": "10",
            "GROWTH_SMTP_SANDBOX_ALLOWLIST": "controlled@supplier-corp.cn",
            "GROWTH_SMTP_LIVE_SEND_ENABLED": "false",
        }
    )

    assert config is not None
    assert config.execution_mode is ExecutionMode.SANDBOX
    assert config.tls_mode is SmtpTlsMode.STARTTLS
    assert config.sandbox_allowlist == ("controlled@supplier-corp.cn",)
    assert "injected-secret" not in repr(config)


def test_sandbox_send_uses_one_recipient_audited_body_unsubscribe_and_message_id() -> None:
    provider, transport = _provider()
    endpoint = provider.discover(_account())[0]
    validation = provider.validate(endpoint)
    assert validation.status is EndpointStatus.VALID

    prepared = provider.prepare(_context(), _content())
    repeated_prepared = provider.prepare(_context(), _content())
    assert repeated_prepared == prepared

    result = provider.send(prepared)
    repeated_result = provider.send(prepared)
    assert repeated_result == result
    assert result.status is DeliveryStatusCode.SENT
    assert result.simulation is False
    assert result.customer_side_effect_count == 1
    assert len(transport.messages) == 1

    sent = transport.messages[0]
    assert str(sent["To"]) == "procurement@buyer-corp.cn"
    assert sent["Cc"] is None
    assert sent["Bcc"] is None
    assert str(sent["Reply-To"]) == "growth@supplier-corp.cn"
    assert "opaque-page-token" in sent.get_content()
    assert "opaque-unsubscribe-token" in sent.get_content()
    assert str(sent["List-Unsubscribe"]).startswith("<https://")
    assert decode_smtp_message_id_receipt(result.provider_receipt_ref) == str(sent["Message-ID"])


def test_sandbox_rejects_non_allowlisted_recipient_before_transport() -> None:
    provider, transport = _provider(
        config=_config(allowlist=("controlled-inbox@supplier-corp.cn",))
    )

    with pytest.raises(LiveProviderError) as caught:
        provider.prepare(_context(), _content())
    assert caught.value.code == "SMTP_SANDBOX_RECIPIENT_NOT_ALLOWLISTED"
    assert caught.value.category is LiveProviderErrorCategory.SAFETY
    assert transport.messages == []


def test_audited_message_hash_mismatch_fails_before_transport() -> None:
    provider, transport = _provider(message=_message(message_content_hash=HASH_B))

    with pytest.raises(LiveProviderError) as caught:
        provider.prepare(_context(), _content(message_content_hash=HASH_A))
    assert caught.value.code == "SMTP_AUDITED_CONTENT_MISMATCH"
    assert transport.messages == []


def test_network_ambiguity_is_unknown_and_never_implicitly_retried() -> None:
    transport = RecordingTransport(error=TimeoutError("redacted timeout"))
    provider, _ = _provider(transport=transport)
    prepared = provider.prepare(_context(), _content())

    with pytest.raises(LiveProviderError) as first:
        provider.send(prepared)
    assert first.value.code == "SMTP_SEND_OUTCOME_UNKNOWN"
    assert first.value.retryable is False

    with pytest.raises(LiveProviderError) as second:
        provider.send(prepared)
    assert second.value.code == "SMTP_SEND_OUTCOME_UNKNOWN"
    assert len(transport.messages) == 1


def test_concurrent_send_claim_allows_only_one_smtp_call() -> None:
    entered = threading.Event()
    release = threading.Event()

    class BlockingTransport(RecordingTransport):
        def send(self, *, config, message) -> SmtpTransportResult:
            self.messages.append(message)
            entered.set()
            assert release.wait(timeout=2)
            return SmtpTransportResult(accepted=True)

    transport = BlockingTransport()
    provider, _ = _provider(transport=transport)
    prepared = provider.prepare(_context(), _content())
    results = []

    thread = threading.Thread(target=lambda: results.append(provider.send(prepared)))
    thread.start()
    assert entered.wait(timeout=2)
    with pytest.raises(LiveProviderError) as caught:
        provider.send(prepared)
    assert caught.value.code == "SMTP_SEND_OUTCOME_UNKNOWN"
    release.set()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert len(results) == 1
    assert len(transport.messages) == 1


def test_plain_smtp_poll_is_explicitly_unknown_and_webhook_is_unsupported() -> None:
    provider, _ = _provider()
    result = provider.send(provider.prepare(_context(), _content()))

    status = provider.poll(result.delivery_id)
    assert status.status is DeliveryStatusCode.UNKNOWN
    assert status.simulation is False

    with pytest.raises(LiveProviderError) as caught:
        provider.handle_webhook(
            # The adapter rejects before inspecting an envelope; a wrong object cannot
            # accidentally be treated as a trustworthy SMTP webhook.
            object()  # type: ignore[arg-type]
        )
    assert caught.value.code == "SMTP_WEBHOOK_UNSUPPORTED"


def test_live_requires_durable_claims_and_channel_bound_consent() -> None:
    config = _config(ExecutionMode.LIVE, allowlist=(), live_send_enabled=True)
    with pytest.raises(ValueError, match="process-durable"):
        _provider(config=config, store=InMemorySmtpDeliveryStore())

    provider, transport = _provider(config=config, store=DurableTestStore())
    with pytest.raises(LiveProviderError) as missing:
        provider.prepare(_context(ExecutionMode.LIVE), _content())
    assert missing.value.code == "SMTP_LIVE_CONSENT_RECEIPT_REQUIRED"
    assert transport.messages == []

    admitted, admitted_transport = _provider(
        config=config,
        store=DurableTestStore(),
        message=_message(consent=True),
    )
    result = admitted.send(admitted.prepare(_context(ExecutionMode.LIVE), _content()))
    assert result.status is DeliveryStatusCode.SENT
    assert len(admitted_transport.messages) == 1


def test_free_mail_endpoint_is_rejected_as_non_corporate() -> None:
    with pytest.raises(ValueError, match="verified corporate domain"):
        _directory("buyer-personal@qq.com")


def test_stdlib_transport_uses_starttls_auth_and_a_single_send(monkeypatch) -> None:
    calls: list[str] = []

    class FakeClient:
        def __init__(self, host, port, *, timeout):
            assert (host, port, timeout) == ("smtp.supplier-corp.cn", 587, 30)

        def __enter__(self):
            calls.append("enter")
            return self

        def __exit__(self, exc_type, exc, traceback):
            calls.append("exit")

        def ehlo(self):
            calls.append("ehlo")

        def starttls(self, *, context):
            assert isinstance(context, type(__import__("ssl").create_default_context()))
            calls.append("starttls")

        def login(self, username, password):
            assert username == "growth@supplier-corp.cn"
            assert password == "not-a-real-password"
            calls.append("login")

        def send_message(self, message, *, from_addr, to_addrs):
            assert isinstance(message, EmailMessage)
            assert from_addr == "growth@supplier-corp.cn"
            assert to_addrs == ("procurement@buyer-corp.cn",)
            calls.append("send")
            return {}

    monkeypatch.setattr(smtplib, "SMTP", FakeClient)
    config = _config().model_copy(update={"port": 587, "tls_mode": SmtpTlsMode.STARTTLS})
    message = EmailMessage()
    message["To"] = "procurement@buyer-corp.cn"
    message.set_content("audited")

    result = StdlibSmtpTransport().send(config=config, message=message)

    assert result.accepted is True
    assert calls == ["enter", "ehlo", "starttls", "ehlo", "login", "send", "exit"]
