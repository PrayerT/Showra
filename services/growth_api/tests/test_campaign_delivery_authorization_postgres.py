"""P4 LIVE send chain: the client Campaign authorization gates real submission.

A LIVE Journey prepared to DELIVERY_READY (P3 chain) is claimed through the
same PREPARED -> SUBMITTED linearization point as DRY_RUN.  Inside the claim
transaction the authorization fence re-verifies that the client granted an
ACTIVE in-product Campaign authorization and that the frozen snapshot still
matches the current Campaign/Mandate; without it LIVE submission fails closed
with ``CAMPAIGN_DELIVERY_AUTHORIZATION_REQUIRED``.  DRY_RUN keeps its
simulation ledger and is never gated.

LIVE currentness requires the PostgreSQL guard (``clock_timestamp``, row
locks), so these tests run only against PostgreSQL; the shared SQLite test
database skips them.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.utils import timezone

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign
from journeys.campaign_authorization_services import (
    authorize_campaign_delivery,
    revoke_campaign_delivery,
)
from journeys.delivery_services import (
    DeliveryApplicationError,
    prepare_delivery_attempt,
    submit_delivery_attempt,
)
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    JourneyStatus,
    MessageVersion,
    ProspectJourney,
)
from journeys.preparation_services import prepare_journey_for_delivery
from journeys.services import create_prospect_journey_from_decision
from portfolio.models import (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
)
from providers.contracts import (
    DeliveryResult,
    DeliveryStatusCode,
    PreparedDelivery,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.registry import ProviderRegistry
from tests.test_journey_services import _account_and_decision
from tests.test_live_journey_preparation_services import (
    LIVE_CHANNEL_PROVIDER_ID,
    LIVE_PAGE_PROVIDER_ID,
    LIVE_TEMPLATE_VERSION,
    LiveChannelProviderStub,
    _content_hash,
    _live_prepared_subject,
)

pytestmark = pytest.mark.django_db(transaction=True)

LIVE_PROVIDER_BINDING = f"{LIVE_CHANNEL_PROVIDER_ID}@1.0"


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE delivery linearization is PostgreSQL-only")


class LiveDeliveryChannelStub(LiveChannelProviderStub):
    """LIVE channel stub whose send accepts and returns a real-shaped receipt.

    This remains a test double: zero network, zero real side effects, and
    ``external_side_effect_count`` stays 0 — it only simulates provider
    acceptance so the send linearization path can be exercised end to end.
    """

    def prepare(self, journey, content):
        # Mirrors the delivery_services expectation for a LIVE prepared
        # delivery (simulation=False, no scenario offset); the deterministic
        # content hash keeps the provider receipt verifiable.
        request_hash = canonical_sha256(
            {
                "journey": journey.model_dump(mode="json"),
                "content": content.model_dump(mode="json"),
            }
        )
        values = {
            "prepared_delivery_id": f"live-prepared-{journey.journey_id}",
            "provider_id": LIVE_CHANNEL_PROVIDER_ID,
            "execution_mode": ProviderExecutionMode(journey.execution_mode),
            "scenario_id": None,
            "organization_id": journey.organization_id,
            "journey_id": journey.journey_id,
            "endpoint_id": journey.channel_endpoint_id,
            "logical_operation_id": journey.logical_operation_id,
            "action_version": journey.action_version,
            "idempotency_key": journey.idempotency_key,
            "business_offset_seconds": 0,
            "authorization_fence": canonical_sha256(
                {
                    "runtime_binding_id": journey.runtime_binding_id,
                    "activation_epoch": journey.activation_epoch,
                    "binding_generation": journey.binding_generation,
                    "endpoint_id": journey.channel_endpoint_id,
                }
            ),
            "content_hash": request_hash,
            "simulation": False,
        }
        return PreparedDelivery(**values)

    def send(self, prepared):
        if prepared.execution_mode.value != "LIVE" or prepared.simulation:
            raise AssertionError("LIVE delivery stub rejects non-LIVE prepared deliveries")
        values = {
            "delivery_id": f"live-delivery-{prepared.prepared_delivery_id}",
            "provider_id": prepared.provider_id,
            "prepared_delivery_id": prepared.prepared_delivery_id,
            "provider_receipt_ref": f"receipt:{prepared.prepared_delivery_id}",
            "status": DeliveryStatusCode.DELIVERED,
            "accepted_at": self._now,
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        return DeliveryResult(**values, content_hash=_content_hash(values))


def _live_subject(slug: str):
    """DELIVERY_READY LIVE subject plus the Catalog sync state LIVE claim needs."""
    subject = _live_prepared_subject(slug)
    organization = subject["organization"]
    journey = subject["journey"]
    result = prepare_journey_for_delivery(
        organization_id=organization.id,
        journey_id=journey.id,
        provider_registry=subject["registry"],
        channel_provider_id=LIVE_CHANNEL_PROVIDER_ID,
        page_provider_id=LIVE_PAGE_PROVIDER_ID,
        provider_scenario_id="",
        template_version=LIVE_TEMPLATE_VERSION,
        approved_claim_refs=(subject["claim_ref"],),
        page_modules=(subject["module"],),
        message_type="INITIAL_OUTREACH",
        message_content_ref="live://messages/initial-v1",
        message_subject="粉末冶金齿轮 DFM 与打样建议",
        message_body="可提供图纸评审、DFM 与小批量打样，具体适配建议验证图纸。",
        sender_identity_ref="sender-identity-sintera-v1",
        logical_operation_id=uuid4(),
        action_version=1,
        idempotency_key=f"live-journey-{slug}",
        request_id=f"request-live-{slug}",
    )
    assert result.created is True
    journey = ProspectJourney.objects.get(id=result.journey_id)
    link = CatalogOrganizationLink.objects.get(organization=organization)
    now = timezone.now()
    CatalogPortfolioSyncState.objects.create(
        organization=organization,
        catalog_organization_link=link,
        contract_version="1.0",
        portfolio_cursor="",
        indexed_product_count=1,
        observed_high_water_cursor=0,
        last_event_cursor=0,
        last_polled_at=now,
        poll_generation=1,
        status=CatalogSyncStatus.IDLE,
        last_synced_at=now,
        last_reconciled_at=now,
        last_error_code="",
    )
    endpoint = ChannelEndpoint.objects.get(id=result.channel_endpoint_id)
    # The stub's validation clock must reproduce the persisted endpoint fence
    # exactly, or fresh-Worker revalidation rejects it as a mismatch.
    channel = LiveDeliveryChannelStub(
        account_key=journey.normalized_account_key,
        email=f"contact@{slug}.corp.test",
        now=endpoint.validated_at,
    )
    registry = ProviderRegistry(execution_mode=ProviderExecutionMode.LIVE)
    registry.register_page(subject["page"])
    registry.register_channel(channel)
    registry.seal()
    subject["journey"] = journey
    subject["channel"] = channel
    subject["registry"] = registry
    subject["endpoint"] = endpoint
    subject["message"] = MessageVersion.objects.get(id=result.message_version_id)
    return subject


def _prepare_attempt(subject, *, operation_id=None, key="live-delivery-001"):
    journey = subject["journey"]
    endpoint = subject["endpoint"]
    message = subject["message"]
    return prepare_delivery_attempt(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        channel_endpoint_id=endpoint.id,
        message_version_id=message.id,
        logical_operation_id=operation_id or uuid4(),
        action_version=1,
        idempotency_key=key,
        provider_id=LIVE_CHANNEL_PROVIDER_ID,
        provider_binding_version=LIVE_PROVIDER_BINDING,
        sender_identity_ref="sender-identity-sintera-v1",
        provider_registry=subject["registry"],
        prepared_at=timezone.now(),
    )


def _grant(subject, **kwargs):
    with transaction.atomic():
        return authorize_campaign_delivery(
            organization_id=subject["organization"].id,
            campaign_id=subject["journey"].campaign_id,
            **kwargs,
        )


def _submit_attempt(subject, attempt_id):
    return submit_delivery_attempt(
        organization_id=subject["journey"].organization_id,
        attempt_id=attempt_id,
        provider_id=LIVE_CHANNEL_PROVIDER_ID,
        provider_binding_version=LIVE_PROVIDER_BINDING,
        sender_identity_ref="sender-identity-sintera-v1",
        provider_registry=subject["registry"],
        submitted_at=timezone.now(),
    )


def test_live_submit_without_authorization_fails_closed() -> None:
    _require_postgresql()
    subject = _live_subject("live-send-no-auth")
    prepared = _prepare_attempt(subject)

    with pytest.raises(DeliveryApplicationError) as exc:
        _submit_attempt(subject, prepared.attempt_id)

    assert exc.value.reason_code == "CAMPAIGN_DELIVERY_AUTHORIZATION_REQUIRED"
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.status == DeliveryAttemptStatus.PREPARED
    assert subject["journey"].status == JourneyStatus.DELIVERY_READY
    assert subject["channel"].external_side_effect_count == 0


def test_live_submit_with_authorization_completes_and_freezes_fence() -> None:
    _require_postgresql()
    subject = _live_subject("live-send-authorized")
    granted = _grant(subject)
    prepared = _prepare_attempt(subject)

    submitted = _submit_attempt(subject, prepared.attempt_id)

    assert submitted.status == DeliveryAttemptStatus.DELIVERED
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.status == DeliveryAttemptStatus.DELIVERED
    assert attempt.provider_delivery_ref.startswith("live-delivery-")
    assert attempt.provider_receipt_hash
    journey = ProspectJourney.objects.get(id=subject["journey"].id)
    assert journey.status == JourneyStatus.SENT
    fence = attempt.authorization_fence_document
    assert fence["campaign_authorization_id"] == str(granted.authorization_id)
    assert fence["campaign_authorization_version"] == granted.version
    assert fence["campaign_authorization_hash"] == granted.document_hash
    assert canonical_sha256(fence) == attempt.authorization_fence
    assert subject["channel"].external_side_effect_count == 0
    assert AuditEvent.objects.filter(action="prospect_journey.transitioned").count() >= 3


def test_live_submit_after_authorization_drift_fails_closed() -> None:
    _require_postgresql()
    subject = _live_subject("live-send-drift")
    _grant(subject)
    # The client raises the Mandate's daily limit after the grant: the frozen
    # authorization no longer covers the current configuration.
    mandate = subject["journey"].mandate
    mandate.daily_delivery_limit = 20
    mandate.save(update_fields=["daily_delivery_limit", "updated_at"])
    prepared = _prepare_attempt(subject)

    with pytest.raises(DeliveryApplicationError) as exc:
        _submit_attempt(subject, prepared.attempt_id)

    assert exc.value.reason_code == "CAMPAIGN_AUTHORIZATION_STALE"
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.status == DeliveryAttemptStatus.PREPARED
    assert subject["channel"].external_side_effect_count == 0


def test_live_submit_after_revoke_fails_closed() -> None:
    _require_postgresql()
    subject = _live_subject("live-send-revoked")
    organization_id = subject["organization"].id
    granted = _grant(subject)
    revoke_campaign_delivery(
        organization_id=organization_id,
        authorization_id=granted.authorization_id,
        revoke_reason="client stop before Canary",
    )
    prepared = _prepare_attempt(subject)

    with pytest.raises(DeliveryApplicationError) as exc:
        _submit_attempt(subject, prepared.attempt_id)

    assert exc.value.reason_code == "CAMPAIGN_DELIVERY_AUTHORIZATION_REQUIRED"
    attempt = DeliveryAttempt.objects.get(id=prepared.attempt_id)
    assert attempt.status == DeliveryAttemptStatus.PREPARED
    assert subject["channel"].external_side_effect_count == 0


def test_live_submit_beyond_authorized_target_fails_closed() -> None:
    _require_postgresql()
    subject = _live_subject("live-send-target")
    organization_id = subject["organization"].id
    campaign = AutopilotCampaign.objects.get(id=subject["journey"].campaign_id)
    # Grant only one delivery even though the Campaign targets five.
    _grant(subject, target_count=1)
    first_prepared = _prepare_attempt(subject, key="live-delivery-target-1")
    first = _submit_attempt(subject, first_prepared.attempt_id)
    assert first.status == DeliveryAttemptStatus.DELIVERED

    # A second Journey on the same Campaign is prepared (DELIVERY_READY) and
    # prepared for send, but the claim re-verifies the authorized target.
    account, decision, evidence = _account_and_decision(
        hypothesis=campaign.hypothesis,
        account_key="live-account-target-two",
    )
    created = create_prospect_journey_from_decision(
        organization_id=organization_id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    second_journey = ProspectJourney.objects.get(id=created.journey_id)
    assert second_journey.status == JourneyStatus.ELIGIBLE
    # The LIVE channel stub pins one corporate account; give the second
    # Journey its own stub and sealed LIVE registry.
    second_channel = LiveDeliveryChannelStub(
        account_key=second_journey.normalized_account_key,
        email="contact@target-two.corp.test",
        now=timezone.now(),
    )
    second_registry = ProviderRegistry(execution_mode=ProviderExecutionMode.LIVE)
    second_registry.register_page(subject["page"])
    second_registry.register_channel(second_channel)
    second_registry.seal()
    result = prepare_journey_for_delivery(
        organization_id=organization_id,
        journey_id=second_journey.id,
        provider_registry=second_registry,
        channel_provider_id=LIVE_CHANNEL_PROVIDER_ID,
        page_provider_id=LIVE_PAGE_PROVIDER_ID,
        provider_scenario_id="",
        template_version=LIVE_TEMPLATE_VERSION,
        approved_claim_refs=(subject["claim_ref"],),
        page_modules=(subject["module"],),
        message_type="INITIAL_OUTREACH",
        message_content_ref="live://messages/initial-v2",
        message_subject="粉末冶金齿轮 DFM 与打样建议",
        message_body="可提供图纸评审、DFM 与小批量打样，具体适配建议验证图纸。",
        sender_identity_ref="sender-identity-sintera-v1",
        logical_operation_id=uuid4(),
        action_version=1,
        idempotency_key=f"live-journey-target-2-{second_journey.id}",
        request_id="request-live-target-2",
    )
    assert result.created is True
    second_endpoint = ChannelEndpoint.objects.get(id=result.channel_endpoint_id)
    second_message = MessageVersion.objects.get(id=result.message_version_id)
    # The second channel stub's validation clock must reproduce its own
    # persisted endpoint fence.
    second_channel._now = second_endpoint.validated_at
    prepared = prepare_delivery_attempt(
        organization_id=organization_id,
        journey_id=second_journey.id,
        channel_endpoint_id=second_endpoint.id,
        message_version_id=second_message.id,
        logical_operation_id=uuid4(),
        action_version=1,
        idempotency_key=f"live-delivery-target-2-{second_journey.id}",
        provider_id=LIVE_CHANNEL_PROVIDER_ID,
        provider_binding_version=LIVE_PROVIDER_BINDING,
        sender_identity_ref="sender-identity-sintera-v1",
        provider_registry=second_registry,
        prepared_at=timezone.now(),
    )

    with pytest.raises(DeliveryApplicationError) as exc:
        submit_delivery_attempt(
            organization_id=organization_id,
            attempt_id=prepared.attempt_id,
            provider_id=LIVE_CHANNEL_PROVIDER_ID,
            provider_binding_version=LIVE_PROVIDER_BINDING,
            sender_identity_ref="sender-identity-sintera-v1",
            provider_registry=second_registry,
            submitted_at=timezone.now(),
        )

    assert exc.value.reason_code == "CAMPAIGN_AUTHORIZATION_TARGET_EXCEEDED"
    assert DeliveryAttempt.objects.get(id=prepared.attempt_id).status == (
        DeliveryAttemptStatus.PREPARED
    )


def test_dry_run_submit_is_never_gated_by_campaign_authorization() -> None:
    _require_postgresql()
    from tests.test_journey_delivery_services import _prepare, _single_ready

    _graph, _provider, registry, journey, endpoint, message = _single_ready(
        "live-send-dry-run-control"
    )
    prepared = _prepare(registry, journey, endpoint, message)
    submitted = _submit(registry, journey, prepared.attempt_id)
    assert submitted.status == DeliveryAttemptStatus.DELIVERED
    fence = DeliveryAttempt.objects.get(id=prepared.attempt_id).authorization_fence_document
    assert fence["campaign_authorization_id"] is None
    assert fence["campaign_authorization_version"] is None
    assert fence["campaign_authorization_hash"] is None


def _submit(registry, journey, attempt_id):
    from tests.test_journey_delivery_services import _submit as _dry_run_submit

    return _dry_run_submit(registry, journey, attempt_id)
