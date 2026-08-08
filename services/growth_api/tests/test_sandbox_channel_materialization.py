from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from django.test import override_settings
from django.utils import timezone

from journeys.account_decisions import (
    AccountBusinessRole,
    AccountMatchScoreSignalsV1,
    AccountResearchEvidenceV1,
    AccountResearchInputV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
)
from journeys.contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    EpistemicType,
    EvidenceObject,
    EvidenceScope,
    GateResult,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    ScoreComponent,
)
from journeys.sandbox_channel_services import (
    SandboxChannelMaterializationError,
    SandboxCorporateChannelInputV1,
    materialize_sandbox_channel_ready_journey,
)
from journeys.sandbox_page_services import materialize_sandbox_page_ready
from organizations.models import Organization, OrganizationType
from portfolio.contracts import canonical_sha256
from portfolio.models import ProductSnapshot
from providers.contracts import DataAuthorizationBasis, EndpointType
from tests.test_sandbox_page_materialization import RECIPIENT, _sandbox_graph
from tests.test_sandbox_page_materialization import _arguments as page_arguments
from tests.test_sandbox_page_materialization import _provider as page_provider

pytestmark = pytest.mark.django_db


def _remove_fixture_journey(graph: dict[str, object]) -> None:
    journey = graph["journey"]
    ChannelEndpoint.objects.filter(journey=journey).delete()
    GateResult.objects.filter(journey=journey).delete()
    ScoreComponent.objects.filter(journey=journey).delete()
    EvidenceObject.objects.filter(journey=journey).delete()
    ProspectJourney.objects.filter(id=journey.id).delete()


def _inputs(graph: dict[str, object]) -> dict[str, object]:
    now = timezone.now()
    account_key = f"buyer-{uuid4().hex}"
    identity_ref = f"public-identity-{uuid4().hex}"
    channel_ref = f"public-channel-{uuid4().hex}"
    account = JourneyAccountInputV1(
        normalized_account_key=account_key,
        legal_entity_key=f"CN-USCC-{uuid4().hex[:18].upper()}",
        legal_name="江苏恒达电动工具制造有限公司",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        downstream_industry="电动工具",
        website="https://buyer.example.cn/company",
        provider_result_ref=f"public-search:{account_key}",
        provider_version="public-corporate-search-v1",
        discovered_at=now - timedelta(hours=1),
        source_labels=("PUBLIC_CORPORATE",),
    )
    identity = EvidenceObjectInputV1(
        evidence_ref=identity_ref,
        scope=EvidenceScope.ENTITY_IDENTITY,
        source_type="CORPORATE_WEBSITE",
        source_tier="PRIMARY",
        provider_name="public-corporate-search",
        provider_version="v1",
        source_url="https://buyer.example.cn/company",
        canonical_url="https://buyer.example.cn/company",
        external_source_id=f"enterprise:{account_key}",
        fetched_at=now - timedelta(hours=1),
        observed_at=now - timedelta(hours=1),
        content_hash=canonical_sha256(
            {"legal_name": account.legal_name, "region": account.geographic_region}
        ),
        locator="company-profile",
        excerpt="江苏恒达电动工具制造有限公司企业公开信息",
        legal_basis=DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        retention_policy="PUBLIC_SOURCE_90_DAYS",
        language="zh-CN",
        country="CN",
        subject_entity_ref=f"account:{account_key}",
        predicate="account_research_bundle",
        object_value={"legal_name": account.legal_name, "active": True},
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=now + timedelta(days=30),
    )
    channel_evidence = EvidenceObjectInputV1(
        evidence_ref=channel_ref,
        scope=EvidenceScope.CHANNEL,
        source_type="CORPORATE_WEBSITE",
        source_tier="PRIMARY",
        provider_name="public-corporate-search",
        provider_version="v1",
        source_url="https://buyer.example.cn/business-channel",
        canonical_url="https://buyer.example.cn/business-channel",
        external_source_id=f"enterprise-channel:{account_key}",
        fetched_at=now - timedelta(hours=1),
        observed_at=now - timedelta(hours=1),
        content_hash=canonical_sha256(
            {
                "endpoint_type": EndpointType.CORPORATE_EMAIL.value,
                "normalized_endpoint": RECIPIENT,
            }
        ),
        locator="corporate-contact-channel",
        excerpt="企业公开商务渠道",
        legal_basis=DataAuthorizationBasis.PUBLIC_CORPORATE.value,
        retention_policy="PUBLIC_SOURCE_90_DAYS",
        language="zh-CN",
        country="CN",
        subject_entity_ref=f"account:{account_key}",
        predicate="corporate_channel",
        object_value={
            "endpoint_type": EndpointType.CORPORATE_EMAIL.value,
            "normalized_endpoint": RECIPIENT,
        },
        epistemic_type=EpistemicType.VERIFIED_FACT,
        confidence=1.0,
        valid_until=now + timedelta(days=30),
    )
    evidence_map = AccountResearchEvidenceV1(
        entity_identity=(identity_ref,),
        product_family=(identity_ref,),
        direct_procurement_chain=(identity_ref,),
        application_technical_fit=(identity_ref,),
        region=(identity_ref,),
        account_type=(identity_ref,),
        exclusion=(identity_ref,),
        mandate_scope=(identity_ref,),
    )
    research = AccountResearchInputV1(
        account_ref=f"account:{account_key}",
        product_market_hypothesis_ref=f"hypothesis:{graph['campaign'].hypothesis_id}:v1",
        product_family=ProductFamily.SINTERED_GEAR,
        entity_identity_status=EntityIdentityStatus.VERIFIED_ACTIVE,
        account_business_role=AccountBusinessRole.MANUFACTURER,
        procurement_relationship=ProcurementRelationship.VERIFIED_EXTERNAL_BUYER,
        application_technical_fit=ApplicationTechnicalFit.VERIFIED_COMPATIBLE,
        account_region="CN-JS",
        allowed_regions=("CN-JS",),
        blocked_regions=(),
        account_type=CanonicalAccountType.POWER_TOOL_OEM,
        allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
        exclusion_classification=ExclusionClassification.CLEAR,
        evidence=evidence_map,
        score_signals=AccountMatchScoreSignalsV1(
            product_fit=30,
            demand_signal=20,
            signal_freshness=10,
            account_value=8,
            reachability=8,
        ),
    )
    channel = SandboxCorporateChannelInputV1(
        provider_endpoint_ref=f"sandbox-endpoint-{uuid4().hex}",
        normalized_endpoint=RECIPIENT,
        source_ref=channel_ref,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        validated_at=now - timedelta(minutes=1),
        valid_until=now + timedelta(days=7),
    )
    return {
        "organization_id": graph["organization"].id,
        "campaign_id": graph["campaign"].id,
        "account": account,
        "research_input": research,
        "evidence": (identity, channel_evidence),
        "channel": channel,
        "request_id": "sandbox-channel-test",
    }


@override_settings(GROWTH_SMTP_SANDBOX_ALLOWLIST=(RECIPIENT,))
def test_materializes_standard_channel_ready_journey_and_feeds_page_provider() -> None:
    graph = _sandbox_graph("channel-success")
    _remove_fixture_journey(graph)
    arguments = _inputs(graph)

    created = materialize_sandbox_channel_ready_journey(**arguments)
    replay = materialize_sandbox_channel_ready_journey(**arguments)

    journey = ProspectJourney.objects.get(id=created.journey_id)
    endpoint = ChannelEndpoint.objects.get(id=created.channel_endpoint_id)
    assert created.journey_created is True
    assert created.endpoint_created is True
    assert created.replayed is False
    assert replay.journey_created is False
    assert replay.endpoint_created is False
    assert replay.replayed is True
    assert replay.channel_endpoint_id == endpoint.id
    assert journey.status == JourneyStatus.CHANNEL_READY
    assert journey.execution_mode == "SANDBOX"
    assert journey.simulation is True
    assert journey.scenario_id == graph["scenario"].id
    assert endpoint.normalized_endpoint == RECIPIENT
    assert endpoint.source_ref == arguments["channel"].source_ref
    assert PersonalizedPageVersion.objects.filter(journey=journey).count() == 0
    assert MessageVersion.objects.filter(journey=journey).count() == 0
    assert PolicyDecisionRecord.objects.filter(journey=journey).count() == 0
    assert DeliveryAttempt.objects.filter(journey=journey).count() == 0

    graph.update(
        {
            "journey": journey,
            "endpoint": endpoint,
            "operation_id": uuid4(),
            "idempotency_key": f"sandbox-page-{uuid4().hex}",
        }
    )
    provider, calls, _provider_page_id = page_provider(graph)
    try:
        page = materialize_sandbox_page_ready(**page_arguments(graph, provider=provider))
    finally:
        provider.close()
    assert page.journey_status == JourneyStatus.PAGE_READY
    assert len(calls) == 3


@override_settings(GROWTH_SMTP_SANDBOX_ALLOWLIST=(RECIPIENT,))
def test_rejects_non_pass_gate_without_persisting_a_journey() -> None:
    graph = _sandbox_graph("channel-review")
    _remove_fixture_journey(graph)
    arguments = _inputs(graph)
    research = arguments["research_input"].model_copy(
        update={"application_technical_fit": ApplicationTechnicalFit.UNKNOWN}
    )

    with pytest.raises(SandboxChannelMaterializationError) as caught:
        materialize_sandbox_channel_ready_journey(**{**arguments, "research_input": research})

    assert caught.value.reason_code == "SANDBOX_CHANNEL_ACCOUNT_NOT_ELIGIBLE"
    assert not ProspectJourney.objects.filter(campaign=graph["campaign"]).exists()
    assert not ChannelEndpoint.objects.filter(journey__campaign=graph["campaign"]).exists()


@override_settings(GROWTH_SMTP_SANDBOX_ALLOWLIST=("other@example.cn",))
def test_rejects_recipient_outside_deployment_allowlist_before_persistence() -> None:
    graph = _sandbox_graph("channel-allowlist")
    _remove_fixture_journey(graph)
    arguments = _inputs(graph)

    with pytest.raises(SandboxChannelMaterializationError) as caught:
        materialize_sandbox_channel_ready_journey(**arguments)

    assert caught.value.reason_code == "SANDBOX_CHANNEL_ENDPOINT_NOT_ADMITTED"
    assert not ProspectJourney.objects.filter(campaign=graph["campaign"]).exists()


@override_settings(GROWTH_SMTP_SANDBOX_ALLOWLIST=(RECIPIENT,))
def test_rejects_cross_tenant_product_drift_and_conflicting_evidence() -> None:
    graph = _sandbox_graph("channel-fail-closed")
    _remove_fixture_journey(graph)
    arguments = _inputs(graph)
    foreign = Organization.objects.create(
        name="Foreign Supplier",
        slug=f"foreign-channel-{uuid4().hex}",
        type=OrganizationType.SUPPLIER,
    )
    with pytest.raises(SandboxChannelMaterializationError) as cross_tenant:
        materialize_sandbox_channel_ready_journey(**{**arguments, "organization_id": foreign.id})
    assert cross_tenant.value.reason_code == "SANDBOX_CHANNEL_CAMPAIGN_NOT_FOUND"

    created = materialize_sandbox_channel_ready_journey(**arguments)
    identity, channel_evidence = arguments["evidence"]
    changed_identity = identity.model_copy(
        update={"content_hash": canonical_sha256({"changed": True})}
    )
    with pytest.raises(SandboxChannelMaterializationError) as evidence_drift:
        materialize_sandbox_channel_ready_journey(
            **{**arguments, "evidence": (changed_identity, channel_evidence)}
        )
    assert evidence_drift.value.reason_code == "SANDBOX_CHANNEL_IDEMPOTENCY_CONFLICT"
    assert ChannelEndpoint.objects.filter(journey_id=created.journey_id).count() == 1

    other = _sandbox_graph("channel-product-drift")
    _remove_fixture_journey(other)
    other_arguments = _inputs(other)
    ProductSnapshot.objects.filter(id=other["product"].id).update(content_hash=f"sha256:{'f' * 64}")
    with pytest.raises(SandboxChannelMaterializationError) as product_drift:
        materialize_sandbox_channel_ready_journey(**other_arguments)
    assert product_drift.value.reason_code == "SANDBOX_CHANNEL_PRODUCT_TRUTH_INVALID"
    assert not ProspectJourney.objects.filter(campaign=other["campaign"]).exists()
