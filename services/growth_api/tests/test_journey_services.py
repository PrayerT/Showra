from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from audit.models import AuditEvent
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
    evaluate_account_research,
)
from journeys.contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from journeys.models import (
    EpistemicType,
    EvidenceObject,
    EvidenceScope,
    GateResult,
    Handoff,
    HandoffType,
    JourneyStatus,
    ProspectJourney,
    ScoreComponent,
)
from journeys.services import JourneyApplicationError, create_prospect_journey_from_decision
from tests.test_experiment_services import _create, _prepared_graph

pytestmark = pytest.mark.django_db

HASH_A = "sha256:" + ("a" * 64)


def _account_and_decision(
    *,
    hypothesis,
    account_key: str,
    review: bool = False,
):
    evidence_ref = f"evidence:{account_key}:bundle-v1"
    evidence = AccountResearchEvidenceV1(
        entity_identity=(evidence_ref,),
        product_family=(evidence_ref,),
        direct_procurement_chain=(evidence_ref,),
        application_technical_fit=(evidence_ref,),
        region=(evidence_ref,),
        account_type=(evidence_ref,),
        exclusion=(evidence_ref,),
        mandate_scope=(evidence_ref,),
    )
    decision_input = AccountResearchInputV1(
        account_ref=f"account:{account_key}",
        product_market_hypothesis_ref=f"hypothesis:{hypothesis.id}:v{hypothesis.version}",
        product_family=ProductFamily.SINTERED_GEAR,
        entity_identity_status=EntityIdentityStatus.VERIFIED_ACTIVE,
        account_business_role=(
            AccountBusinessRole.BRAND_FULLY_OUTSOURCED
            if review
            else AccountBusinessRole.MANUFACTURER
        ),
        procurement_relationship=(
            ProcurementRelationship.UNKNOWN
            if review
            else ProcurementRelationship.VERIFIED_EXTERNAL_BUYER
        ),
        application_technical_fit=ApplicationTechnicalFit.VERIFIED_COMPATIBLE,
        account_region="CN-JS",
        allowed_regions=("CN-JS",),
        blocked_regions=(),
        account_type=CanonicalAccountType.POWER_TOOL_OEM,
        allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
        exclusion_classification=ExclusionClassification.CLEAR,
        evidence=evidence,
        score_signals=AccountMatchScoreSignalsV1(
            product_fit=30,
            demand_signal=20,
            signal_freshness=10,
            account_value=8,
            reachability=8,
        ),
    )
    account = JourneyAccountInputV1(
        normalized_account_key=account_key,
        legal_entity_key=f"CN:91320000:{account_key}",
        legal_name=f"模拟目标企业 {account_key}",
        geographic_region="CN-JS",
        account_type="电动工具 OEM",
        downstream_industry="电动工具",
        website=f"https://{account_key}.example.invalid",
        provider_result_ref=f"sim-result:{account_key}",
        provider_version="simulation-search-v1",
        discovered_at=timezone.now(),
        source_labels=("EXPECTED_GATE_PASS",),
    )
    evidence_input = EvidenceObjectInputV1(
        evidence_ref=evidence_ref,
        scope=EvidenceScope.ENTITY_IDENTITY,
        source_type="SIMULATION_FIXTURE",
        source_tier="SCENARIO",
        provider_name="simulation-search",
        provider_version="v1",
        source_url=f"simulation://accounts/{account_key}",
        canonical_url=f"simulation://accounts/{account_key}",
        external_source_id=f"sim-source:{account_key}",
        fetched_at=timezone.now(),
        observed_at=timezone.now(),
        content_hash=HASH_A,
        locator="fixture:account",
        excerpt="SIMULATION FIXTURE only",
        legal_basis="SIMULATION_FIXTURE",
        retention_policy="SCENARIO_LIFETIME",
        language="zh-CN",
        country="CN",
        subject_entity_ref=f"account:{account_key}",
        predicate="account_research_bundle",
        object_value={"simulation": True},
        epistemic_type=EpistemicType.SUPPORTED_INFERENCE,
        confidence=1.0,
        valid_until=timezone.now() + timedelta(days=30),
    )
    return account, evaluate_account_research(decision_input), (evidence_input,)


def _campaign_graph(slug: str):
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    created = _create(graph, binding, mandate, hypothesis)
    return graph, hypothesis, created.campaign_id


def test_create_eligible_journey_persists_independent_truth_records_and_is_idempotent() -> None:
    graph, hypothesis, campaign_id = _campaign_graph("journey-create")
    account, decision, evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key="sim-account-001",
    )

    created = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
        request_id="request-journey-create",
    )
    replay = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
        request_id="request-journey-replay",
    )

    journey = ProspectJourney.objects.get(id=created.journey_id)
    assert created.created is True
    assert replay.created is False
    assert replay.journey_id == created.journey_id
    assert journey.status == JourneyStatus.ELIGIBLE
    assert journey.version == 4
    assert EvidenceObject.objects.filter(journey=journey).count() == 1
    assert GateResult.objects.filter(journey=journey).count() == 6
    assert ScoreComponent.objects.filter(journey=journey).count() == 5
    assert (
        AuditEvent.objects.filter(
            entity_type="ProspectJourney",
            entity_id=journey.id,
            action="prospect_journey.transitioned",
        ).count()
        == 3
    )


def test_review_decision_creates_typed_review_handoff_not_sales_outcome() -> None:
    graph, hypothesis, campaign_id = _campaign_graph("journey-review")
    account, decision, evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key="sim-account-008",
        review=True,
    )

    result = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
    )

    journey = ProspectJourney.objects.get(id=result.journey_id)
    handoff = Handoff.objects.get(id=result.handoff_id)
    assert journey.status == JourneyStatus.REVIEW
    assert journey.outcome == ""
    assert handoff.handoff_type == HandoffType.ACCOUNT_REVIEW
    assert handoff.subject_id == journey.id


def test_missing_evidence_fails_before_creating_journey() -> None:
    graph, hypothesis, campaign_id = _campaign_graph("journey-evidence-missing")
    account, decision, _evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key="sim-account-007",
    )

    with pytest.raises(
        JourneyApplicationError,
        match="ACCOUNT_DECISION_EVIDENCE_MISSING",
    ):
        create_prospect_journey_from_decision(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
            account=account,
            decision=decision,
            evidence=(),
        )

    assert not ProspectJourney.objects.filter(campaign_id=campaign_id).exists()
