from __future__ import annotations

import copy
import threading
from datetime import timedelta
from email.message import EmailMessage
from uuid import uuid4

import pytest
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.utils import timezone

from journeys.models import (
    ChannelEndpoint,
    ChannelEndpointStatus,
    EvidenceObject,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PageStatus,
    PersonalizedPageVersion,
    ProspectJourney,
    SmtpAuditedMessagePayload,
    SmtpDeliveryLedgerEntry,
    SmtpDeliveryLedgerState,
)
from journeys.preparation_services import (
    CLAIM_AUDIT_PASS_REASON_CODES,
    CLAIM_AUDIT_VERSION,
    prepare_journey_for_delivery,
)
from journeys.smtp_services import (
    SMTP_PROVIDER_BINDING_VERSION,
    DjangoAuditedMessageResolver,
    DjangoCorporateEmailDirectory,
    DjangoPostgresSmtpDeliveryStore,
    SmtpPersistenceError,
    freeze_smtp_audited_message_payload,
)
from portfolio.models import ScenarioExecutionProfile, SimulationScenario
from providers.contracts import (
    ChannelEndpoint as ProviderChannelEndpoint,
)
from providers.contracts import (
    DataAuthorizationBasis,
    DeliveryContent,
    DeliveryStatusCode,
    EndpointStatus,
    EndpointType,
    JourneyDeliveryContext,
    TargetAccount,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.errors import LiveProviderError
from providers.smtp_channel import (
    SMTP_CHANNEL_PROVIDER_ID,
    SmtpChannelConfig,
    SmtpCorporateEmailChannelProvider,
    SmtpTlsMode,
    SmtpTransportResult,
)
from teams.models import ExecutionMode
from tests.test_journey_preparation_services import (
    _arguments as dry_run_preparation_arguments,
)
from tests.test_journey_preparation_services import _prepared_subject

pytestmark = pytest.mark.django_db(transaction=True)

SENDER_ADDRESS = "growth@supplier-corp.cn"
SENDER_IDENTITY_REF = "sender-supplier-growth-v1"
RECIPIENT_ADDRESS = "controlled-inbox@buyer-corp.cn"


class RecordingTransport:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.messages: list[EmailMessage] = []

    def send(self, *, config, message) -> SmtpTransportResult:
        del config
        self.messages.append(message)
        if self.error is not None:
            raise self.error
        return SmtpTransportResult(accepted=True)


def _sandbox_subject(slug: str) -> dict[str, object]:
    """Materialize the narrow SANDBOX adapter scope missing from the DRY_RUN root.

    The production Root/Journey materializer currently creates DRY_RUN rows only.
    This test fixture clones the minimum already-prepared aggregate with triggers
    temporarily disabled, solely to test this SANDBOX adapter.  It is not a
    business-path acceptance fixture and never authorizes DRY_RUN delivery.
    """

    source = _prepared_subject(f"smtp-durable-source-{slug}")
    prepared = prepare_journey_for_delivery(**dry_run_preparation_arguments(source))
    source_journey = ProspectJourney.objects.get(id=prepared.journey_id)
    source_endpoint = ChannelEndpoint.objects.get(id=prepared.channel_endpoint_id)
    source_page = PersonalizedPageVersion.objects.get(id=prepared.page_version_id)
    source_message = MessageVersion.objects.get(id=prepared.message_version_id)
    source_evidence = EvidenceObject.objects.filter(journey=source_journey).first()
    assert source_evidence is not None

    now = timezone.now()
    scenario = copy.copy(source_journey.scenario)
    scenario.id = uuid4()
    scenario.name = f"smtp-sandbox-{slug}-{scenario.id}"
    scenario.execution_mode = ExecutionMode.SANDBOX
    scenario.execution_profile = ScenarioExecutionProfile.SANDBOX_CONTROLLED
    scenario.correlation_id = uuid4()
    scenario._state.adding = True

    journey = copy.copy(source_journey)
    journey.id = uuid4()
    journey.execution_mode = ExecutionMode.SANDBOX
    journey.correlation_id = uuid4()
    journey.simulation = True
    journey.scenario_id = scenario.id
    journey.normalized_account_key = f"sandbox-buyer-{journey.id}"
    journey.legal_entity_key = f"sandbox-legal-entity:{journey.id}"
    journey.status = JourneyStatus.DELIVERY_READY
    journey.personalized_page_version_id = None
    journey.latest_policy_decision_id = None
    journey.latest_delivery_attempt_id = None
    journey.latest_engagement_event_id = None
    journey.followup_schedule_id = None
    journey.handoff_id = None
    journey._state.adding = True

    evidence = copy.copy(source_evidence)
    evidence.id = uuid4()
    evidence.execution_mode = ExecutionMode.SANDBOX
    evidence.correlation_id = journey.correlation_id
    evidence.simulation = True
    evidence.scenario_id = scenario.id
    evidence.journey_id = journey.id
    evidence.evidence_ref = f"smtp-source:{evidence.id}"
    evidence.source_url = f"https://buyer-corp.cn/contact/{evidence.id}"
    evidence.canonical_url = evidence.source_url
    evidence.fetched_at = now - timedelta(days=1)
    evidence.observed_at = now - timedelta(days=1)
    evidence.valid_until = now + timedelta(days=30)
    evidence._state.adding = True

    endpoint_ref = f"smtp-endpoint-{uuid4()}"
    endpoint_values = {
        "endpoint_id": endpoint_ref,
        "provider_id": SMTP_CHANNEL_PROVIDER_ID,
        "account_key": journey.normalized_account_key,
        "endpoint_type": EndpointType.CORPORATE_EMAIL,
        "normalized_endpoint": RECIPIENT_ADDRESS,
        "source_ref": evidence.evidence_ref,
        "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
        "status": EndpointStatus.VALID,
        "simulation": True,
    }
    provider_endpoint = ProviderChannelEndpoint(
        **endpoint_values,
        content_hash=canonical_sha256(endpoint_values),
    )
    endpoint = copy.copy(source_endpoint)
    endpoint.id = uuid4()
    endpoint.execution_mode = ExecutionMode.SANDBOX
    endpoint.correlation_id = journey.correlation_id
    endpoint.simulation = True
    endpoint.scenario_id = scenario.id
    endpoint.journey_id = journey.id
    endpoint.provider_binding_version = SMTP_PROVIDER_BINDING_VERSION
    endpoint.provider_scenario_ref = str(scenario.id)
    endpoint.provider_endpoint_ref = endpoint_ref
    endpoint.endpoint_type = EndpointType.CORPORATE_EMAIL.value
    endpoint.normalized_endpoint = RECIPIENT_ADDRESS
    endpoint.source_ref = evidence.evidence_ref
    endpoint.authorization_basis = DataAuthorizationBasis.PUBLIC_CORPORATE.value
    endpoint.validation_version = "smtp-corporate-verification-v1"
    endpoint.status = ChannelEndpointStatus.VALID
    endpoint.reason_codes = [
        "CORPORATE_EMAIL_SOURCE_VERIFIED",
        "CORPORATE_EMAIL_DOMAIN_VERIFIED",
    ]
    endpoint.validated_at = now - timedelta(days=1)
    endpoint.valid_until = now + timedelta(days=30)
    endpoint.content_hash = provider_endpoint.content_hash
    endpoint._state.adding = True

    page_url = f"https://showra.supplier-corp.cn/p/{uuid4()}"
    unsubscribe_url = f"https://showra.supplier-corp.cn/u/{uuid4()}"
    page = copy.copy(source_page)
    page.id = uuid4()
    page.execution_mode = ExecutionMode.SANDBOX
    page.correlation_id = journey.correlation_id
    page.simulation = True
    page.scenario_id = scenario.id
    page.journey_id = journey.id
    page.provider_binding_version = "catalog-showra-page@sandbox-canary-v1"
    page.provider_page_version_ref = f"smtp-page-version-{uuid4()}"
    page.content_ref = page_url
    page.content_hash = canonical_sha256(
        {
            "journey_id": str(journey.id),
            "provider_page_version_ref": page.provider_page_version_ref,
            "page_url": page_url,
        }
    )
    page.public_access = False
    page.token_digest = canonical_sha256({"page_url": page_url})
    page.status = PageStatus.READY
    page.ready_at = now
    page.disabled_at = None
    page.expires_at = now + timedelta(days=30)
    page._state.adding = True

    approved_claim_refs = list(source_message.approved_claim_refs)
    body = (
        "您好，以下资料用于供应商验证，具体适配仍需图纸确认。\n"
        f"查看专属页面：{page_url}\n"
        f"如不希望继续接收，请退订：{unsubscribe_url}"
    )
    message = copy.copy(source_message)
    message.id = uuid4()
    message.execution_mode = ExecutionMode.SANDBOX
    message.correlation_id = journey.correlation_id
    message.simulation = True
    message.scenario_id = scenario.id
    message.journey_id = journey.id
    message.page_version_id = page.id
    message.content_ref = f"smtp-audited-message:{message.id}"
    message.approved_claim_refs = approved_claim_refs
    message.claim_audit_version = CLAIM_AUDIT_VERSION
    message.audit_reason_codes = list(CLAIM_AUDIT_PASS_REASON_CODES)
    message.status = MessageStatus.READY
    message.audited_at = now
    message_document = {
        "journey_id": str(journey.id),
        "page_version_id": str(page.id),
        "message_type": message.message_type,
        "content_ref": message.content_ref,
        "sender_identity_ref": SENDER_IDENTITY_REF,
        "subject": "粉末冶金齿轮 DFM 验证资料",
        "body": body,
        "approved_claim_refs": approved_claim_refs,
    }
    message.content_hash = canonical_sha256(message_document)
    message._state.adding = True

    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL session_replication_role = replica")
        SimulationScenario.objects.bulk_create([scenario])
        ProspectJourney.objects.bulk_create([journey])
        EvidenceObject.objects.bulk_create([evidence])
        ChannelEndpoint.objects.bulk_create([endpoint])
        PersonalizedPageVersion.objects.bulk_create([page])
        MessageVersion.objects.bulk_create([message])

    frozen = freeze_smtp_audited_message_payload(
        organization_id=journey.organization_id,
        message_version_id=message.id,
        channel_endpoint_id=endpoint.id,
        message_document=message_document,
        page_url=page_url,
        unsubscribe_url=unsubscribe_url,
        sender_identity_ref=SENDER_IDENTITY_REF,
    )
    return {
        "organization_id": journey.organization_id,
        "scenario": scenario,
        "journey": journey,
        "endpoint": endpoint,
        "provider_endpoint": provider_endpoint,
        "page": page,
        "message": message,
        "message_document": message_document,
        "page_url": page_url,
        "unsubscribe_url": unsubscribe_url,
        "payload_id": frozen.payload_id,
        "now": now,
    }


def _account(subject: dict[str, object]) -> TargetAccount:
    journey = subject["journey"]
    scenario = subject["scenario"]
    return TargetAccount(
        execution_mode=ProviderExecutionMode.SANDBOX,
        scenario_id=str(scenario.id),
        account_key=journey.normalized_account_key,
        legal_name="受控邮箱测试企业",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        evidence_refs=(subject["endpoint"].source_ref,),
    )


def _context(subject: dict[str, object]) -> JourneyDeliveryContext:
    journey = subject["journey"]
    return JourneyDeliveryContext(
        execution_mode=ProviderExecutionMode.SANDBOX,
        scenario_id=str(subject["scenario"].id),
        organization_id=str(subject["organization_id"]),
        journey_id=str(journey.id),
        campaign_id=str(journey.campaign_id),
        channel_endpoint_id=subject["endpoint"].provider_endpoint_ref,
        runtime_binding_id=str(journey.runtime_binding_id),
        activation_epoch=journey.activation_epoch,
        binding_generation=journey.binding_generation,
        logical_operation_id=str(journey.correlation_id),
        action_version=1,
        idempotency_key=f"smtp-sandbox-delivery:{journey.id}",
    )


def _content(subject: dict[str, object]) -> DeliveryContent:
    message = subject["message"]
    page = subject["page"]
    return DeliveryContent(
        page_version_id=page.provider_page_version_ref,
        page_content_hash=page.content_hash,
        message_version_id=str(message.id),
        message_content_hash=message.content_hash,
        approved_claim_refs=tuple(message.approved_claim_refs),
        sender_identity_ref=SENDER_IDENTITY_REF,
        unsubscribe_supported=True,
    )


def _config() -> SmtpChannelConfig:
    return SmtpChannelConfig(
        execution_mode=ProviderExecutionMode.SANDBOX,
        host="smtp.supplier-corp.cn",
        port=465,
        tls_mode=SmtpTlsMode.IMPLICIT_TLS,
        username=SENDER_ADDRESS,
        password="injected-test-secret",
        sender_address=SENDER_ADDRESS,
        sender_display_name="供应商业务团队",
        sender_identity_ref=SENDER_IDENTITY_REF,
        reply_to_address=SENDER_ADDRESS,
        regions=("CN-JS",),
        daily_limit=10,
        sandbox_allowlist=(RECIPIENT_ADDRESS,),
        live_send_enabled=False,
    )


def _provider(
    subject: dict[str, object],
    *,
    transport: RecordingTransport,
) -> SmtpCorporateEmailChannelProvider:
    now = subject["now"]
    return SmtpCorporateEmailChannelProvider(
        config=_config(),
        directory=DjangoCorporateEmailDirectory(
            organization_id=subject["organization_id"],
            journey_id=subject["journey"].id,
            clock=lambda: now,
        ),
        message_resolver=DjangoAuditedMessageResolver(
            organization_id=subject["organization_id"],
            clock=lambda: now,
        ),
        delivery_store=DjangoPostgresSmtpDeliveryStore(
            organization_id=subject["organization_id"],
            clock=lambda: now,
        ),
        transport=transport,
        now=lambda: now,
    )


def test_frozen_payload_is_exact_and_idempotent_across_wall_clock_retries() -> None:
    subject = _sandbox_subject("freeze-idempotent")
    message = subject["message"]
    endpoint = subject["endpoint"]

    replay = freeze_smtp_audited_message_payload(
        organization_id=subject["organization_id"],
        message_version_id=message.id,
        channel_endpoint_id=endpoint.id,
        message_document=subject["message_document"],
        page_url=subject["page_url"],
        unsubscribe_url=subject["unsubscribe_url"],
        sender_identity_ref=SENDER_IDENTITY_REF,
    )

    assert replay.created is False
    assert replay.payload_id == subject["payload_id"]
    assert SmtpAuditedMessagePayload.objects.count() == 1


def test_freeze_rejects_text_not_reproducing_message_version_hash() -> None:
    subject = _sandbox_subject("freeze-hash")
    changed = dict(subject["message_document"])
    changed["subject"] = "未经审计的标题"

    with pytest.raises(SmtpPersistenceError, match="SMTP_MESSAGE_DOCUMENT_HASH_MISMATCH"):
        freeze_smtp_audited_message_payload(
            organization_id=subject["organization_id"],
            message_version_id=subject["message"].id,
            channel_endpoint_id=subject["endpoint"].id,
            message_document=changed,
            page_url=subject["page_url"],
            unsubscribe_url=subject["unsubscribe_url"],
            sender_identity_ref=SENDER_IDENTITY_REF,
        )


def test_provider_restarts_reuse_one_durable_prepare_and_terminal_receipt() -> None:
    subject = _sandbox_subject("restart-terminal")
    transport = RecordingTransport()
    first_provider = _provider(subject, transport=transport)
    endpoint = first_provider.discover(_account(subject))[0]
    assert endpoint == subject["provider_endpoint"]

    prepared = first_provider.prepare(_context(subject), _content(subject))
    restarted_before_send = _provider(subject, transport=transport)
    assert restarted_before_send.prepare(_context(subject), _content(subject)) == prepared

    result = restarted_before_send.send(prepared)
    restarted_after_send = _provider(subject, transport=transport)
    assert restarted_after_send.send(prepared) == result
    assert result.status is DeliveryStatusCode.SENT
    assert result.simulation is True
    assert result.customer_side_effect_count == 1
    assert len(transport.messages) == 1
    assert SmtpDeliveryLedgerEntry.objects.get().state == SmtpDeliveryLedgerState.ACCEPTED


def test_unknown_transport_outcome_survives_restart_and_is_never_retried() -> None:
    subject = _sandbox_subject("restart-unknown")
    first_transport = RecordingTransport(error=TimeoutError("ambiguous timeout"))
    provider = _provider(subject, transport=first_transport)
    prepared = provider.prepare(_context(subject), _content(subject))

    with pytest.raises(LiveProviderError) as first_error:
        provider.send(prepared)
    assert first_error.value.code == "SMTP_SEND_OUTCOME_UNKNOWN"

    restarted_transport = RecordingTransport()
    restarted = _provider(subject, transport=restarted_transport)
    with pytest.raises(LiveProviderError) as restarted_error:
        restarted.send(prepared)
    assert restarted_error.value.code == "SMTP_SEND_OUTCOME_UNKNOWN"

    assert len(first_transport.messages) == 1
    assert restarted_transport.messages == []
    assert SmtpDeliveryLedgerEntry.objects.get().state == SmtpDeliveryLedgerState.UNKNOWN


def test_postgres_row_lock_allows_exactly_one_cross_connection_send_claim() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("cross-process SMTP claim is a PostgreSQL row-lock contract")
    subject = _sandbox_subject("postgres-claim")
    provider = _provider(subject, transport=RecordingTransport())
    prepared = provider.prepare(_context(subject), _content(subject))
    organization_id = subject["organization_id"]
    barrier = threading.Barrier(2)
    claims: list[bool] = []
    errors: list[BaseException] = []

    def claim() -> None:
        close_old_connections()
        try:
            store = DjangoPostgresSmtpDeliveryStore(organization_id=organization_id)
            barrier.wait(timeout=5)
            claims.append(store.claim_send(prepared.prepared_delivery_id))
        except BaseException as exc:  # pragma: no cover - assertion reports the exact error
            errors.append(exc)
        finally:
            close_old_connections()

    threads = [threading.Thread(target=claim) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(claims) == [False, True]
    assert SmtpDeliveryLedgerEntry.objects.get().state == SmtpDeliveryLedgerState.SENDING


def test_postgres_guards_reject_payload_and_ledger_intent_mutation() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("SMTP immutable-intent guards are PostgreSQL triggers")
    subject = _sandbox_subject("postgres-immutable")
    provider = _provider(subject, transport=RecordingTransport())
    provider.prepare(_context(subject), _content(subject))

    with (
        pytest.raises(IntegrityError, match="SMTP audited payload is immutable"),
        transaction.atomic(),
    ):
        SmtpAuditedMessagePayload.objects.filter(id=subject["payload_id"]).update(
            page_url="https://showra.supplier-corp.cn/p/tampered"
        )

    with (
        pytest.raises(IntegrityError, match="SMTP delivery ledger intent is immutable"),
        transaction.atomic(),
    ):
        SmtpDeliveryLedgerEntry.objects.update(request_hash="sha256:" + "f" * 64)
