from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import override_settings

from journeys.account_decisions import (
    AccountBusinessRole,
    AccountDecisionStatus,
    AccountGateCode,
    AccountGateOutcome,
    AccountMatchScoreSignalsV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
)
from journeys.canonical_qualification_bridge import (
    CanonicalAccountFactEvidenceV1,
    CanonicalFactEvidenceV1,
    CanonicalQualificationBridgeError,
    CanonicalQualificationProjectionV1,
    CanonicalShadowPredicateCodeV1,
    CanonicalShadowPredicateOutcomeV1,
    CanonicalShadowPredicateV1,
    CanonicalVerificationStateV1,
    apply_canonical_qualification_to_standard_journey,
    preview_canonical_qualification_standard_decision,
    project_canonical_qualification_to_account_decision,
)
from journeys.contracts import JourneyAccountInputV1
from journeys.models import EpistemicType, JourneyStatus, ProspectJourney
from market_research.models import LiveShadowLineageState, QualificationPredicate
from market_research.services import complete_search_run
from tests.test_qualification_gate_admission import (
    _derive,
    _live_campaign,
    _qualification_graph,
    _qualify,
)

pytestmark = pytest.mark.django_db


def _fact(
    state: CanonicalVerificationStateV1,
    ref: str,
) -> CanonicalFactEvidenceV1:
    return CanonicalFactEvidenceV1(state=state, evidence_refs=(ref,))


def _projection(
    *,
    application_state: CanonicalVerificationStateV1 = CanonicalVerificationStateV1.VERIFIED,
    source_state: CanonicalVerificationStateV1 = CanonicalVerificationStateV1.VERIFIED,
    shadow_outcome: CanonicalShadowPredicateOutcomeV1 = (CanonicalShadowPredicateOutcomeV1.PASS),
) -> CanonicalQualificationProjectionV1:
    shadow = tuple(
        CanonicalShadowPredicateV1(
            predicate=code,
            outcome=shadow_outcome,
            evidence_refs=(f"shadow-evidence:{code}",),
        )
        for code in CanonicalShadowPredicateCodeV1
    )
    return CanonicalQualificationProjectionV1(
        qualification_decision_ref="shadow-qualification-decision:one",
        qualification_decision_hash=f"sha256:{'a' * 64}",
        source_verification_state=source_state,
        shadow_predicates=shadow,
        account_ref="account:canonical-one",
        product_market_hypothesis_ref="hypothesis:one:v1",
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
        fact_evidence=CanonicalAccountFactEvidenceV1(
            entity_identity=_fact(CanonicalVerificationStateV1.VERIFIED, "entity-evidence"),
            product_family=_fact(CanonicalVerificationStateV1.VERIFIED, "product-evidence"),
            direct_procurement_chain=_fact(
                CanonicalVerificationStateV1.VERIFIED,
                "direct-evidence",
            ),
            application_technical_fit=_fact(application_state, "application-evidence"),
            region=_fact(CanonicalVerificationStateV1.VERIFIED, "region-evidence"),
            account_type=_fact(CanonicalVerificationStateV1.VERIFIED, "account-type-evidence"),
            exclusion=_fact(CanonicalVerificationStateV1.VERIFIED, "exclusion-evidence"),
            mandate_scope=_fact(CanonicalVerificationStateV1.VERIFIED, "mandate-evidence"),
        ),
        score_signals=AccountMatchScoreSignalsV1(
            product_fit=35,
            demand_signal=30,
            signal_freshness=15,
            account_value=10,
            reachability=10,
        ),
    )


def test_pure_projector_can_only_return_eligible_with_independently_verified_six_facts() -> None:
    decision = project_canonical_qualification_to_account_decision(_projection())

    assert decision.status == AccountDecisionStatus.ELIGIBLE
    assert tuple(gate.gate_code for gate in decision.gates) == tuple(AccountGateCode)
    assert {gate.outcome for gate in decision.gates} == {AccountGateOutcome.PASS}

    unverified = project_canonical_qualification_to_account_decision(
        _projection(application_state=CanonicalVerificationStateV1.UNVERIFIED)
    )
    assert unverified.status == AccountDecisionStatus.REVIEW
    application_gate = next(
        gate
        for gate in unverified.gates
        if gate.gate_code == AccountGateCode.APPLICATION_TECHNICAL_FIT
    )
    assert application_gate.outcome == AccountGateOutcome.UNKNOWN
    assert "APPLICATION_TECHNICAL_FIT_UNKNOWN" in application_gate.reason_codes


@pytest.mark.parametrize(
    ("source_state", "shadow_outcome", "reason_code"),
    (
        (
            CanonicalVerificationStateV1.UNVERIFIED,
            CanonicalShadowPredicateOutcomeV1.PASS,
            "CANONICAL_SOURCE_VERIFICATION_NOT_VERIFIED",
        ),
        (
            CanonicalVerificationStateV1.VERIFIED,
            CanonicalShadowPredicateOutcomeV1.UNKNOWN,
            "CANONICAL_QUALIFICATION_NOT_CANARY",
        ),
    ),
)
def test_pure_projector_rejects_unverified_or_unknown_shadow_lineage(
    source_state: CanonicalVerificationStateV1,
    shadow_outcome: CanonicalShadowPredicateOutcomeV1,
    reason_code: str,
) -> None:
    with pytest.raises(CanonicalQualificationBridgeError) as raised:
        project_canonical_qualification_to_account_decision(
            _projection(source_state=source_state, shadow_outcome=shadow_outcome)
        )

    assert raised.value.reason_code == reason_code


def _activate_study_runtime(study) -> None:
    team = study.runtime_binding.team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])


def _completed_canary_graph(slug: str, tmp_path):
    organization, _binding, study, run, entity, now = _qualification_graph(slug, tmp_path)
    _activate_study_runtime(study)
    canonical_decision = _qualify(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    campaign = _live_campaign(organization=organization, study=study)
    return organization, run, entity, canonical_decision, campaign


def test_production_preflight_is_read_only_and_missing_supplements_stay_review(
    tmp_path,
) -> None:
    organization, run, entity, canonical_decision, campaign = _completed_canary_graph(
        "canonical-six-preview",
        tmp_path,
    )

    preview = preview_canonical_qualification_standard_decision(
        organization_id=organization.id,
        campaign_id=campaign.campaign_id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
    )

    assert preview.status == AccountDecisionStatus.REVIEW
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert tuple(gate.gate_code for gate in preview.decision.gates) == tuple(AccountGateCode)
    outcomes = {gate.gate_code: gate.outcome for gate in preview.decision.gates}
    assert outcomes == {
        AccountGateCode.ENTITY_IDENTITY: AccountGateOutcome.PASS,
        AccountGateCode.DIRECT_PROCUREMENT_CHAIN: AccountGateOutcome.UNKNOWN,
        AccountGateCode.APPLICATION_TECHNICAL_FIT: AccountGateOutcome.UNKNOWN,
        AccountGateCode.REGION: AccountGateOutcome.PASS,
        AccountGateCode.ACCOUNT_TYPE: AccountGateOutcome.UNKNOWN,
        AccountGateCode.EXCLUSION: AccountGateOutcome.UNKNOWN,
    }
    assert preview.account.website == "https://example-tools.test/"
    assert "UNVERIFIED" not in preview.account.source_labels
    assert "SIMULATION" not in preview.account.source_labels
    assert preview.account.account_type == CanonicalAccountType.UNKNOWN
    assert preview.account.downstream_industry == "UNKNOWN"
    assert preview.account.provider_result_ref == (
        f"shadow-qualification-decision:{canonical_decision.id}"
    )

    evidence_by_ref = {item.evidence_ref: item for item in preview.evidence}
    assert set(preview.decision.evidence_refs).issubset(evidence_by_ref)
    assert len(evidence_by_ref) == 9
    assert all(
        evidence_by_ref[ref].epistemic_type == EpistemicType.SUPPORTED_INFERENCE
        for code in (
            QualificationPredicate.DIRECT_ACCOUNT_ROLE,
            QualificationPredicate.ONE_HOP_DOWNSTREAM,
            QualificationPredicate.MAKE_OR_BUY,
        )
        for ref in preview.projection.shadow_predicates[
            tuple(QualificationPredicate.values).index(code)
        ].evidence_refs
    )
    application_gate = next(
        gate
        for gate in preview.decision.gates
        if gate.gate_code == AccountGateCode.APPLICATION_TECHNICAL_FIT
    )
    assert application_gate.evidence_refs == ()
    mandate_evidence = next(
        item for item in preview.evidence if item.source_type == "GROWTH_MANDATE"
    )
    # The page auditor must eventually admit this exact internal authority type
    # explicitly; the bridge must never relabel it as public enterprise evidence.
    assert mandate_evidence.legal_basis == "INTERNAL_CONTROL_PLANE"


def test_production_preflight_rejects_a_non_bound_study_before_journey_write(tmp_path) -> None:
    organization, run, entity, _decision, campaign = _completed_canary_graph(
        "canonical-six-study-lineage",
        tmp_path,
    )
    type(run.study).objects.filter(id=run.study_id).update(
        lineage_state=LiveShadowLineageState.LEGACY_BLOCKED
    )

    with pytest.raises(CanonicalQualificationBridgeError) as captured:
        preview_canonical_qualification_standard_decision(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
        )

    assert captured.value.reason_code == "CANONICAL_BRIDGE_CAMPAIGN_LINEAGE_MISMATCH"
    assert ProspectJourney.objects.filter(organization=organization).count() == 0


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_manual_review_application_writes_exact_six_replays_and_never_dispatches_page(
    tmp_path,
    django_capture_on_commit_callbacks,
) -> None:
    organization, run, entity, _canonical_decision, campaign = _completed_canary_graph(
        "canonical-six-apply",
        tmp_path,
    )

    with (
        patch("growth_runtime.tasks.dispatch_live_page_content_task.delay") as dispatch,
        django_capture_on_commit_callbacks(execute=True),
    ):
        result = apply_canonical_qualification_to_standard_journey(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
            request_id="canonical-six-review",
        )

    assert result.created is True
    assert result.status == JourneyStatus.REVIEW
    assert result.gate_count == 6
    assert result.evidence_count == 9
    assert result.score_component_count == 5
    assert result.handoff_id is not None
    dispatch.assert_not_called()

    journey = ProspectJourney.objects.get(id=result.journey_id)
    account = JourneyAccountInputV1.model_validate(journey.account_profile)
    assert journey.account_profile == account.model_dump(mode="json")
    assert journey.status == JourneyStatus.REVIEW
    assert set(journey.gate_results.values_list("gate_code", flat=True)) == {
        code.value for code in AccountGateCode
    }

    replay = apply_canonical_qualification_to_standard_journey(
        organization_id=organization.id,
        campaign_id=campaign.campaign_id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
    )
    assert replay.created is False
    assert replay.journey_id == journey.id
    assert ProspectJourney.objects.filter(campaign_id=campaign.campaign_id).count() == 1


def test_missing_canonical_decision_creates_no_journey(tmp_path) -> None:
    organization, _binding, study, run, entity, now = _qualification_graph(
        "canonical-six-no-decision",
        tmp_path,
    )
    _activate_study_runtime(study)
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    campaign = _live_campaign(organization=organization, study=study)

    with pytest.raises(CanonicalQualificationBridgeError) as raised:
        preview_canonical_qualification_standard_decision(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
        )

    assert raised.value.reason_code == "CANONICAL_QUALIFICATION_DECISION_REQUIRED"
    assert ProspectJourney.objects.filter(organization=organization).count() == 0


def test_non_canary_canonical_decision_creates_no_journey(tmp_path) -> None:
    organization, _binding, study, run, entity, now = _qualification_graph(
        "canonical-six-non-canary",
        tmp_path,
    )
    _activate_study_runtime(study)
    decision = _derive(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    assert decision.recommendation == "REVIEW"
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    campaign = _live_campaign(organization=organization, study=study)

    with pytest.raises(CanonicalQualificationBridgeError) as raised:
        preview_canonical_qualification_standard_decision(
            organization_id=organization.id,
            campaign_id=campaign.campaign_id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
        )

    assert raised.value.reason_code == "CANONICAL_QUALIFICATION_NOT_CANARY"
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
