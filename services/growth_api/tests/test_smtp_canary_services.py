from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from experiments.models import AutopilotCampaign, MarketExperiment
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    PageStatus,
    PolicyDecision,
    PolicyDecisionRecord,
    PolicyRecordStatus,
    ProspectJourney,
    SmtpDeliveryLedgerEntry,
)
from journeys.smtp_canary_services import (
    SmtpCanaryApplicationError,
    materialize_sandbox_smtp_canary,
    submit_sandbox_smtp_canary,
)
from organizations.models import Membership, OrganizationRole
from portfolio.models import PortfolioSnapshot, ProductMarketHypothesis, ProductSnapshot
from providers.contracts import canonical_sha256
from providers.smtp_channel import SmtpCorporateEmailChannelProvider
from team_runtime.models import ExecutionProfile, TeamRuntimeBinding
from teams.models import ExecutionMode, GrowthMandate
from tests.test_smtp_durable_store import (
    RecordingTransport,
    _config,
    _provider,
    _sandbox_subject,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _coherent_subject(slug: str) -> dict[str, object]:
    subject = _sandbox_subject(slug)
    journey = subject["journey"]
    scenario = subject["scenario"]
    campaign = journey.campaign
    parent = campaign.experiment
    assert parent is not None
    binding = journey.runtime_binding
    mandate = journey.mandate
    hypothesis = journey.hypothesis
    product = journey.product_snapshot
    portfolio = product.portfolio_snapshot
    correlation_id = journey.correlation_id

    def rewrite_lineage() -> None:
        GrowthMandate.objects.filter(id=mandate.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            effective_from=subject["now"] - timedelta(days=1),
            allowed_channels=["CORPORATE_EMAIL"],
            allowed_claim_policy={"approved_claims_only": True},
        )
        TeamRuntimeBinding.objects.filter(id=binding.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
            scenario_version=scenario.version,
            scenario_content_hash=scenario.content_hash,
            execution_profile=ExecutionProfile.SANDBOX_CONTROLLED,
        )
        PortfolioSnapshot.objects.filter(id=portfolio.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
        )
        ProductSnapshot.objects.filter(id=product.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
        )
        ProductMarketHypothesis.objects.filter(id=hypothesis.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
        )
        MarketExperiment.objects.filter(id=parent.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
        )
        AutopilotCampaign.objects.filter(id=campaign.id).update(
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=correlation_id,
            simulation=True,
            scenario_id=scenario.id,
        )

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SET session_replication_role = replica")
        try:
            rewrite_lineage()
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SET session_replication_role = origin")
    else:
        rewrite_lineage()
    mandate.refresh_from_db()
    binding.refresh_from_db()
    campaign.refresh_from_db()
    parent.refresh_from_db()
    hypothesis.refresh_from_db()
    product.refresh_from_db()

    policy_input = {
        "journey_id": str(journey.id),
        "endpoint_id": str(subject["endpoint"].id),
        "message_id": str(subject["message"].id),
        "decision": PolicyDecision.ALLOW,
    }
    policy = PolicyDecisionRecord.objects.create(
        organization_id=journey.organization_id,
        execution_mode=ExecutionMode.SANDBOX,
        correlation_id=correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        journey=journey,
        decision=PolicyDecision.ALLOW,
        input_refs=[f"smtp-canary:{journey.id}"],
        input_hash=canonical_sha256(policy_input),
        rule_bundle_version="sandbox-smtp-canary-policy-v1",
        reason_codes=["SANDBOX_ALLOWLIST_CANARY_ALLOWED"],
        status=PolicyRecordStatus.ACTIVE,
        valid_until=subject["now"] + timedelta(days=1),
    )
    ProspectJourney.objects.filter(id=journey.id).update(
        personalized_page_version_id=subject["page"].id,
        latest_policy_decision=policy,
    )
    journey.refresh_from_db()
    subject.update(
        {
            "journey": journey,
            "campaign": campaign,
            "parent": parent,
            "binding": binding,
            "mandate": mandate,
            "hypothesis": hypothesis,
            "product": product,
            "policy": policy,
        }
    )
    return subject


def _materialize(subject, *, provider=None, key="smtp-canary-operation-1"):
    return materialize_sandbox_smtp_canary(
        organization_id=subject["organization_id"],
        journey_id=subject["journey"].id,
        channel_endpoint_id=subject["endpoint"].id,
        message_version_id=subject["message"].id,
        policy_decision_id=subject["policy"].id,
        message_document=subject["message_document"],
        unsubscribe_url=subject["unsubscribe_url"],
        idempotency_key=key,
        provider=provider,
        materialized_at=subject["now"],
    )


def test_materialize_and_submit_replay_without_duplicate_transport_send() -> None:
    subject = _coherent_subject("canary-success")
    transport = RecordingTransport()
    provider = _provider(subject, transport=transport)

    first = _materialize(subject, provider=provider)
    replay = _materialize(subject, provider=provider)
    submitted = submit_sandbox_smtp_canary(
        organization_id=subject["organization_id"],
        attempt_id=first.attempt_id,
        idempotency_key="smtp-canary-operation-1",
        provider=provider,
        submitted_at=subject["now"],
    )
    submit_replay = submit_sandbox_smtp_canary(
        organization_id=subject["organization_id"],
        attempt_id=first.attempt_id,
        idempotency_key="smtp-canary-operation-1",
        provider=provider,
        submitted_at=subject["now"],
    )

    assert first.created is True
    assert replay.replayed is True
    assert replay.attempt_id == first.attempt_id
    assert submitted.status == DeliveryAttemptStatus.SENT
    assert submit_replay.replayed is True
    assert submit_replay.status == DeliveryAttemptStatus.SENT
    assert DeliveryAttempt.objects.count() == 1
    assert SmtpDeliveryLedgerEntry.objects.count() == 1
    assert len(transport.messages) == 1


@override_settings(GROWTH_SMTP_ENABLED=False)
def test_disabled_deployment_binding_is_blocked_before_attempt() -> None:
    subject = _coherent_subject("canary-disabled")

    with pytest.raises(SmtpCanaryApplicationError, match="SMTP_PROVIDER_DISABLED"):
        _materialize(subject)

    assert not DeliveryAttempt.objects.exists()


def test_non_allowlisted_recipient_is_blocked_before_attempt() -> None:
    subject = _coherent_subject("canary-non-allowlist")
    config = _config().model_copy(update={"sandbox_allowlist": ("safe@other-corp.cn",)})
    transport = RecordingTransport()
    baseline = _provider(subject, transport=transport)
    provider = SmtpCorporateEmailChannelProvider(
        config=config,
        directory=baseline._directory,
        message_resolver=baseline._message_resolver,
        delivery_store=baseline._store,
        transport=transport,
        now=lambda: subject["now"],
    )

    with pytest.raises(
        SmtpCanaryApplicationError,
        match="SMTP_SANDBOX_RECIPIENT_NOT_ALLOWLISTED",
    ):
        _materialize(subject, provider=provider)

    assert not DeliveryAttempt.objects.exists()
    assert not SmtpDeliveryLedgerEntry.objects.exists()
    assert transport.messages == []


def test_wrong_mode_and_not_ready_page_fail_closed() -> None:
    subject = _coherent_subject("canary-wrong-mode")
    provider = _provider(subject, transport=RecordingTransport())
    dry_run_journey = (
        ProspectJourney.objects.filter(campaign=subject["campaign"])
        .exclude(id=subject["journey"].id)
        .first()
    )
    assert dry_run_journey is not None
    dry_run_endpoint = dry_run_journey.channel_endpoints.first()
    dry_run_message = dry_run_journey.message_versions.first()
    assert dry_run_endpoint is not None
    assert dry_run_message is not None

    with pytest.raises(SmtpCanaryApplicationError, match="SMTP_SANDBOX_SCOPE_REQUIRED"):
        materialize_sandbox_smtp_canary(
            organization_id=subject["organization_id"],
            journey_id=dry_run_journey.id,
            channel_endpoint_id=dry_run_endpoint.id,
            message_version_id=dry_run_message.id,
            policy_decision_id=dry_run_journey.latest_policy_decision_id,
            message_document={},
            unsubscribe_url=subject["unsubscribe_url"],
            idempotency_key="smtp-canary-wrong-mode",
            provider=provider,
            materialized_at=subject["now"],
        )

    type(subject["page"]).objects.filter(id=subject["page"].id).update(status=PageStatus.DISABLED)

    with pytest.raises(SmtpCanaryApplicationError, match="SMTP_CANARY_PAGE_NOT_READY"):
        _materialize(subject, provider=provider)

    assert not DeliveryAttempt.objects.exists()


def test_postgres_concurrent_submit_uses_one_delivery_and_one_transport_call() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("cross-connection Canary CAS is a PostgreSQL contract")
    subject = _coherent_subject("canary-concurrent")
    transport = RecordingTransport()
    prepared = _materialize(subject, provider=_provider(subject, transport=transport))
    barrier = threading.Barrier(2)
    results = []
    errors: list[BaseException] = []

    def submit() -> None:
        close_old_connections()
        try:
            provider = _provider(subject, transport=transport)
            barrier.wait(timeout=5)
            results.append(
                submit_sandbox_smtp_canary(
                    organization_id=subject["organization_id"],
                    attempt_id=prepared.attempt_id,
                    idempotency_key="smtp-canary-operation-1",
                    provider=provider,
                    submitted_at=subject["now"],
                )
            )
        except BaseException as exc:  # pragma: no cover - assertion reports exact error
            errors.append(exc)
        finally:
            close_old_connections()

    threads = [threading.Thread(target=submit) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    assert len(results) == 2
    assert len(transport.messages) == 1
    assert DeliveryAttempt.objects.get(id=prepared.attempt_id).status == DeliveryAttemptStatus.SENT
    assert SmtpDeliveryLedgerEntry.objects.get().idempotency_key == "smtp-canary-operation-1"


@override_settings(
    GROWTH_SMTP_ENABLED=True,
    GROWTH_SMTP_EXECUTION_MODE="SANDBOX",
    GROWTH_SMTP_HOST="smtp.supplier-corp.cn",
    GROWTH_SMTP_PORT=465,
    GROWTH_SMTP_TLS_MODE="IMPLICIT_TLS",
    GROWTH_SMTP_USERNAME="growth@supplier-corp.cn",
    GROWTH_SMTP_PASSWORD="injected-test-secret",
    GROWTH_SMTP_SENDER_ADDRESS="growth@supplier-corp.cn",
    GROWTH_SMTP_SENDER_DISPLAY_NAME="供应商业务团队",
    GROWTH_SMTP_SENDER_IDENTITY_REF="sender-supplier-growth-v1",
    GROWTH_SMTP_REPLY_TO_ADDRESS="growth@supplier-corp.cn",
    GROWTH_SMTP_REGIONS=["CN-JS"],
    GROWTH_SMTP_DAILY_LIMIT=10,
    GROWTH_SMTP_TIMEOUT_SECONDS=30,
    GROWTH_SMTP_SANDBOX_ALLOWLIST=["controlled-inbox@buyer-corp.cn"],
    GROWTH_SMTP_LIVE_SEND_ENABLED=False,
)
def test_operator_rest_materialize_is_strict_and_idempotent_without_network() -> None:
    subject = _coherent_subject("canary-api")
    user = get_user_model().objects.create_user(
        username="smtp-canary-operator@example.com",
        password="test-password",
    )
    Membership.objects.create(
        organization_id=subject["organization_id"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    url = reverse(
        "growth-sandbox-smtp-canary-materialize",
        kwargs={"journey_id": subject["journey"].id},
    )
    body = {
        "channel_endpoint_id": str(subject["endpoint"].id),
        "message_version_id": str(subject["message"].id),
        "policy_decision_id": str(subject["policy"].id),
        "message_document": subject["message_document"],
        "unsubscribe_url": subject["unsubscribe_url"],
    }
    headers = {
        "HTTP_X_ORGANIZATION_ID": str(subject["organization_id"]),
        "HTTP_IDEMPOTENCY_KEY": "smtp-canary-api-operation-1",
    }

    created = client.post(url, body, format="json", **headers)
    replay = client.post(url, body, format="json", **headers)
    unknown = client.post(url, {**body, "execution_mode": "LIVE"}, format="json", **headers)

    assert created.status_code == 201, created.json()
    assert created.json()["attempt"]["status"] == DeliveryAttemptStatus.PREPARED
    assert created.json()["created"] is True
    assert replay.status_code == 200, replay.json()
    assert replay.json()["replayed"] is True
    assert unknown.status_code == 400, unknown.json()
    assert DeliveryAttempt.objects.count() == 1
    assert SmtpDeliveryLedgerEntry.objects.count() == 1
