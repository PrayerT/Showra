from __future__ import annotations

from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import override_settings

import journeys.canonical_account_supplements as canonical_supplements
from experiments.models import AutopilotCampaign
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3,
    SourceVerificationArtifactV3,
    SourceVerifierProposalStatusV3,
)
from journeys.account_decisions import AccountDecisionStatus, AccountGateCode, AccountGateOutcome
from journeys.canonical_account_supplements import (
    CanonicalAccountSupplementError,
    CanonicalAccountSupplementSourceBindingsV1,
    CanonicalAccountSupplementSourceBindingsV2,
    CanonicalEvidenceSnapshotBindingV1,
    CanonicalPredicateBindingV1,
    CanonicalSupplementFactBindingV1,
    CanonicalSupplementFactSourceV1,
    CanonicalSupplementFactStateV1,
    build_canonical_research_review_source_bindings,
    canonical_product_truth_binding,
    materialize_canonical_account_supplement,
    project_canonical_supplement_evidence_review,
    project_canonical_supplement_research_review,
    validate_canonical_account_supplement,
)
from journeys.canonical_evidence_review_preparation import (
    CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1,
    CanonicalEvidenceReviewPreparationError,
    CanonicalEvidenceReviewSupplementHandoffV1,
    prepare_canonical_evidence_review_supplement,
)
from journeys.canonical_qualification_bridge import (
    preview_canonical_qualification_standard_decision,
)
from journeys.models import (
    CanonicalSupplementStatus,
    EpistemicType,
    ProspectJourney,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from market_research.cninfo_issuer_profile_exact_operation import (
    CommittedCninfoIssuerProfileEvidenceV1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    CommittedJiangsuOfficialRegistryEvidenceV1,
)
from market_research.models import (
    EvidenceLevel,
    LegalEntityIdentity,
    LegalEntityOperatingStatus,
    PredicateOutcome,
    QualificationPredicate,
    ShadowQualificationDecision,
    SourceEvidenceSnapshot,
)
from market_research.services import complete_search_run, evaluate_shadow_qualification
from providers.cninfo_issuer_profile import CninfoIssuerProfileResultV1
from providers.contracts import canonical_sha256
from providers.jiangsu_official_registry import JiangsuOfficialRegistryResultV1
from team_runtime.models import AgentArtifact
from teams.models import ExecutionMode
from tests.test_canonical_qualification_bridge import _completed_canary_graph
from tests.test_qualification_gate_admission import (
    _qualification_graph,
    _qualification_inputs,
    _source_verification_artifact,
)

pytestmark = pytest.mark.django_db

_TEST_COMMITTED_PROFILES: dict[UUID, CommittedCninfoIssuerProfileEvidenceV1] = {}
_TEST_COMMITTED_REGISTRIES: dict[
    UUID,
    CommittedJiangsuOfficialRegistryEvidenceV1,
] = {}


def _committed_issuer_profile_for_decision(
    decision,
) -> CommittedCninfoIssuerProfileEvidenceV1:
    existing = next(
        (
            value
            for value in _TEST_COMMITTED_PROFILES.values()
            if value.search_run_id == decision.search_run_id
            and value.resolved_identity_id == decision.legal_entity_id
        ),
        None,
    )
    if existing is not None:
        return existing
    entity = decision.legal_entity
    candidate = decision.search_run.candidate_observations.get(resolved_identity=entity)
    attempt_id = uuid4()
    result = CninfoIssuerProfileResultV1.model_construct(
        request_hash=f"sha256:{'1' * 64}",
        allowlisted_profile_hash=f"sha256:{'2' * 64}",
        legal_name=entity.legal_name,
        geographic_region=entity.jurisdiction,
        official_domain_hint=entity.official_domain,
        captured_at=entity.verified_at,
        evidence_level="ISSUER_PROFILE_ORIGIN_ONLY",
        semantic_grants=(),
    )
    committed = CommittedCninfoIssuerProfileEvidenceV1(
        organization_id=decision.organization_id,
        profile_attempt_id=attempt_id,
        profile_result_hash=f"sha256:{'3' * 64}",
        parent_search_attempt_id=candidate.page_receipt.search_attempt_id,
        search_run_id=decision.search_run_id,
        candidate_observation_id=candidate.id,
        candidate_ref=candidate.provider_candidate_ref,
        candidate_observation_hash=candidate.observation_hash,
        candidate_source_ref_set_hash=candidate.source_ref_set_hash,
        resolved_identity_id=entity.id,
        resolved_identity_hash=entity.identity_hash,
        result=result,
    )
    _TEST_COMMITTED_PROFILES[attempt_id] = committed
    return committed


def _committed_registry_for_decision(
    decision,
    *,
    profile: CommittedCninfoIssuerProfileEvidenceV1,
) -> CommittedJiangsuOfficialRegistryEvidenceV1:
    existing = next(
        (
            value
            for value in _TEST_COMMITTED_REGISTRIES.values()
            if value.candidate_observation_id == profile.candidate_observation_id
            and value.profile_attempt_id == profile.profile_attempt_id
        ),
        None,
    )
    if existing is not None:
        return existing
    entity = decision.legal_entity
    attempt_id = uuid4()
    result = JiangsuOfficialRegistryResultV1.model_construct(
        legal_name=entity.legal_name,
        registration_identifier=entity.registration_identifier,
        jurisdiction=entity.jurisdiction,
        operating_status=entity.operating_status,
        evidence_level="OFFICIAL_REGISTRY_RECORD",
        verified_fact_codes=(
            "LEGAL_NAME",
            "REGISTRATION_IDENTIFIER",
            "OPERATING_STATUS",
            "JURISDICTION",
        ),
        semantic_grants=(),
        official_domain=None,
    )
    committed = CommittedJiangsuOfficialRegistryEvidenceV1(
        organization_id=decision.organization_id,
        registry_attempt_id=attempt_id,
        registry_result_hash=f"sha256:{'4' * 64}",
        registry_document_hash=f"sha256:{'5' * 64}",
        candidate_observation_id=profile.candidate_observation_id,
        candidate_observation_hash=profile.candidate_observation_hash,
        profile_attempt_id=profile.profile_attempt_id,
        profile_result_hash=profile.profile_result_hash,
        authority_ref="jiangsu-registry-authority:test-v1",
        authority_hash=f"sha256:{'6' * 64}",
        result=result,
    )
    _TEST_COMMITTED_REGISTRIES[attempt_id] = committed
    return committed


@pytest.fixture(autouse=True)
def _committed_issuer_profile_consumer_boundary(monkeypatch):
    """Keep legacy qualification fixtures behind the frozen exact-op boundary.

    The exact Attempt/Candidate loader has its own database contract tests.  In
    this supplement unit module we replace only that stable boundary, retaining
    exact ids/hashes so all supplement drift checks still execute.
    """

    _TEST_COMMITTED_PROFILES.clear()
    _TEST_COMMITTED_REGISTRIES.clear()

    def load_committed(*, organization_id, profile_attempt_id, candidate_observation_id):
        committed = _TEST_COMMITTED_PROFILES[UUID(str(profile_attempt_id))]
        assert committed.organization_id == UUID(str(organization_id))
        assert committed.candidate_observation_id == UUID(str(candidate_observation_id))
        return committed

    def load_registry(*, organization_id, registry_attempt_id):
        committed = _TEST_COMMITTED_REGISTRIES[UUID(str(registry_attempt_id))]
        assert committed.organization_id == UUID(str(organization_id))
        return committed

    monkeypatch.setattr(
        canonical_supplements,
        "load_committed_cninfo_issuer_profile_evidence_v1",
        load_committed,
    )
    monkeypatch.setattr(
        canonical_supplements,
        "load_committed_jiangsu_official_registry_evidence_v1",
        load_registry,
    )
    yield
    _TEST_COMMITTED_PROFILES.clear()
    _TEST_COMMITTED_REGISTRIES.clear()


def _evidence_binding(snapshot) -> CanonicalEvidenceSnapshotBindingV1:
    return CanonicalEvidenceSnapshotBindingV1(
        snapshot_id=snapshot.id,
        snapshot_hash=snapshot.snapshot_hash,
    )


def _evidence_review_handoff(
    bindings: CanonicalAccountSupplementSourceBindingsV1,
) -> CanonicalEvidenceReviewSupplementHandoffV1:
    identity = bindings.identity_evidence_bundle
    registry = identity.registry_exact
    registry_snapshot = identity.registry_evidence
    profile = identity.issuer_profile
    document = {
        "schema_version": CANONICAL_EVIDENCE_REVIEW_HANDOFF_SCHEMA_V1,
        "organization_id": str(
            ShadowQualificationDecision.objects.get(
                id=bindings.qualification_decision_id
            ).organization_id
        ),
        "qualification_decision_id": str(bindings.qualification_decision_id),
        "qualification_decision_hash": bindings.qualification_decision_hash,
        "live_shadow_study_id": str(bindings.live_shadow_study_id),
        "live_shadow_study_scope_hash": bindings.live_shadow_study_scope_hash,
        "candidate_observation_id": str(bindings.candidate_observation_id),
        "candidate_observation_hash": bindings.candidate_observation_hash,
        "legal_entity_id": str(bindings.legal_entity_id),
        "legal_entity_identity_hash": bindings.legal_entity_identity_hash,
        "registry_evidence_snapshot_id": str(registry_snapshot.snapshot_id),
        "registry_evidence_snapshot_hash": registry_snapshot.snapshot_hash,
        "registry_attempt_id": str(registry.registry_attempt_id),
        "registry_result_hash": registry.registry_result_hash,
        "registry_document_hash": registry.registry_document_hash,
        "registry_authority_hash": registry.authority_hash,
        "issuer_profile_attempt_id": str(profile.profile_attempt_id),
        "issuer_profile_result_hash": profile.profile_result_hash,
        "issuer_profile_request_hash": profile.profile_request_hash,
        "issuer_profile_allowlisted_hash": profile.allowlisted_profile_hash,
        "product_snapshot_id": str(bindings.product_snapshot_id),
        "product_snapshot_hash": bindings.product_snapshot_hash,
        "product_promotion_assessment_id": str(bindings.product_promotion_assessment_id),
        "product_promotion_assessment_hash": (bindings.product_promotion_assessment_hash),
        "product_market_hypothesis_id": str(bindings.product_market_hypothesis_id),
        "product_market_hypothesis_hash": bindings.product_market_hypothesis_hash,
    }
    return CanonicalEvidenceReviewSupplementHandoffV1.model_validate(
        {**document, "handoff_hash": canonical_sha256(document)}
    )


def _source_bindings(
    *,
    decision,
    state: CanonicalSupplementFactStateV1,
    application_state: CanonicalSupplementFactStateV1 | None = None,
) -> CanonicalAccountSupplementSourceBindingsV1:
    study = decision.search_run.study
    signal = decision.buyer_signal
    candidate = decision.search_run.candidate_observations.get(
        resolved_identity=decision.legal_entity
    )
    links = list(
        decision.evidence_links.select_related("evidence_snapshot").order_by(
            "predicate_code",
            "evidence_snapshot_id",
        )
    )
    by_predicate = {code: [] for code in QualificationPredicate.values}
    for link in links:
        by_predicate[link.predicate_code].append(link.evidence_snapshot)
    direct_snapshot = by_predicate[QualificationPredicate.DIRECT_ACCOUNT_ROLE][0]
    direct_evidence = (_evidence_binding(direct_snapshot),)
    resolved_application_state = application_state or state
    facts = {
        "ACCOUNT_BUSINESS_ROLE": CanonicalSupplementFactBindingV1(
            value="MANUFACTURER",
            state=state,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            evidence=direct_evidence,
        ),
        "ACCOUNT_TYPE": CanonicalSupplementFactBindingV1(
            value="POWER_TOOL_OEM",
            state=state,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            evidence=direct_evidence,
        ),
        "APPLICATION_TECHNICAL_FIT": CanonicalSupplementFactBindingV1(
            value=(
                "UNKNOWN"
                if resolved_application_state == CanonicalSupplementFactStateV1.UNKNOWN
                else "VERIFIED_COMPATIBLE"
            ),
            state=resolved_application_state,
            source_kind=(
                CanonicalSupplementFactSourceV1.NONE
                if resolved_application_state == CanonicalSupplementFactStateV1.UNKNOWN
                else CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE
            ),
            evidence=(
                ()
                if resolved_application_state == CanonicalSupplementFactStateV1.UNKNOWN
                else direct_evidence
            ),
        ),
        "EXCLUSION": CanonicalSupplementFactBindingV1(
            value="CLEAR",
            state=state,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            evidence=direct_evidence,
        ),
        "PROCUREMENT_RELATIONSHIP": CanonicalSupplementFactBindingV1(
            value="VERIFIED_EXTERNAL_BUYER",
            state=state,
            source_kind=CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            evidence=direct_evidence,
        ),
        "PRODUCT_FAMILY": CanonicalSupplementFactBindingV1(
            value="SINTERED_GEAR",
            state=state,
            source_kind=CanonicalSupplementFactSourceV1.PRODUCT_TRUTH,
            product_truth=canonical_product_truth_binding(study),
        ),
    }
    assessment = study.product_promotion_assessment
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    identity_bundle = canonical_supplements._canonical_identity_evidence_bundle(
        decision=decision,
        committed_profile=committed_profile,
        committed_registry=committed_registry,
    )
    return CanonicalAccountSupplementSourceBindingsV1(
        qualification_decision_id=decision.id,
        qualification_decision_hash=decision.decision_hash,
        live_shadow_study_id=study.id,
        live_shadow_study_scope_hash=study.research_scope_hash,
        candidate_observation_id=candidate.id,
        candidate_observation_hash=candidate.observation_hash,
        legal_entity_id=decision.legal_entity_id,
        legal_entity_identity_hash=decision.legal_entity.identity_hash,
        identity_evidence_bundle=identity_bundle,
        buyer_signal_id=signal.id if signal is not None else None,
        buyer_signal_hash=signal.observation_hash if signal is not None else None,
        buyer_signal_evidence=(
            _evidence_binding(signal.source_evidence) if signal is not None else None
        ),
        product_snapshot_id=study.product_snapshot_id,
        product_snapshot_hash=study.product_snapshot.content_hash,
        product_promotion_assessment_id=assessment.id,
        product_promotion_assessment_hash=assessment.content_hash,
        product_market_hypothesis_id=study.product_market_hypothesis_id,
        product_market_hypothesis_hash=study.product_market_hypothesis.content_hash,
        predicates=tuple(
            CanonicalPredicateBindingV1(
                predicate=code,
                outcome=decision.predicate_outcomes[code],
                evidence=tuple(
                    sorted(
                        (_evidence_binding(snapshot) for snapshot in by_predicate[code]),
                        key=lambda item: str(item.snapshot_id),
                    )
                ),
            )
            for code in QualificationPredicate.values
        ),
        facts=facts,
    )


def _graph(slug: str, tmp_path):
    organization, run, entity, decision, campaign_result = _completed_canary_graph(
        slug,
        tmp_path,
    )
    campaign = AutopilotCampaign.objects.select_related(
        "hypothesis__product_promotion_assessment",
        "product_snapshot",
    ).get(id=campaign_result.campaign_id)
    return organization, run, entity, decision, campaign


def _completed_direct_only_graph(
    slug: str,
    tmp_path,
    *,
    controlled_private_page: bool = False,
):
    """Produce six canonical PASS predicates with signal/freshness UNKNOWN."""

    organization, _binding, study, run, entity, now = _qualification_graph(
        slug,
        tmp_path,
        controlled_private_page=controlled_private_page,
    )
    team = study.runtime_binding.team
    team.active_runtime_binding = study.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    artifact = _source_verification_artifact(
        organization=organization,
        run=run,
        entity=entity,
        now=now,
    )
    payload = SourceVerificationArtifactV3.model_validate(artifact.structured_payload)
    signal_codes = {
        QualificationPredicate.ACTIVE_BUYER_SIGNAL,
        QualificationPredicate.SIGNAL_FRESHNESS,
    }
    proposals = tuple(
        item.model_copy(
            update={
                "status": SourceVerifierProposalStatusV3.UNKNOWN,
                "source_fetch_attempt_refs": (),
                "evidence_snapshot_refs": (),
                "evidence_content_hashes": (),
                "reason_codes": (
                    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3[
                        SourceVerifierProposalStatusV3.UNKNOWN
                    ],
                ),
            }
        )
        if item.predicate.value in signal_codes
        else item
        for item in payload.predicate_proposals
    )
    payload = payload.model_copy(
        update={
            "predicate_proposals": proposals,
            "source_fetch_attempt_refs": tuple(
                value for item in proposals for value in item.source_fetch_attempt_refs
            ),
            "evidence_snapshot_refs": tuple(
                value for item in proposals for value in item.evidence_snapshot_refs
            ),
            "evidence_content_hashes": tuple(
                value for item in proposals for value in item.evidence_content_hashes
            ),
        }
    )
    AgentArtifact.objects.filter(id=artifact.id).update(
        structured_payload=payload.model_dump(mode="json"),
        evidence_refs=list(payload.evidence_snapshot_refs),
        content_hash=canonical_payload_hash(payload),
    )
    signal, outcomes, evidence_by_predicate = _qualification_inputs(entity=entity)
    assert signal is not None
    for code in signal_codes:
        outcomes[code] = PredicateOutcome.UNKNOWN
        evidence_by_predicate[code] = ()
    decision = evaluate_shadow_qualification(
        organization_id=organization.id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
        predicate_outcomes=outcomes,
        evidence_by_predicate=evidence_by_predicate,
        rule_version="shadow-qualification-direct-only-v1",
        evaluated_at=now,
        buyer_signal_id=None,
        source_verification_artifact_id=artifact.id,
    )
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    return organization, run, entity, decision


def test_v1_source_bindings_round_trip_preserves_legacy_canonical_hash(tmp_path) -> None:
    _organization, _run, _entity, decision, _campaign = _graph(
        "canonical-supplement-v1-hash-compatibility",
        tmp_path,
    )
    bindings = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.SUPPORTED_INFERENCE,
        application_state=CanonicalSupplementFactStateV1.UNKNOWN,
    )
    legacy_document = bindings.model_dump(mode="json")
    legacy_hash = canonical_sha256(legacy_document)

    assert legacy_document["schema_version"] == (
        "showra.growth.canonical-account-supplement-source-bindings.v1"
    )
    assert all("related_evidence" not in item for item in legacy_document["predicates"])
    assert all("related_evidence" not in item for item in legacy_document["facts"].values())
    reloaded = CanonicalAccountSupplementSourceBindingsV1.model_validate(legacy_document)
    assert reloaded.model_dump(mode="json") == legacy_document
    assert canonical_sha256(reloaded.model_dump(mode="json")) == legacy_hash


def test_related_entity_evidence_requires_v2_outer_contract(tmp_path) -> None:
    _organization, _run, _entity, decision, _campaign = _graph(
        "canonical-supplement-v2-related-contract",
        tmp_path,
    )
    document = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.SUPPORTED_INFERENCE,
        application_state=CanonicalSupplementFactStateV1.UNKNOWN,
    ).model_dump(mode="json")

    def related_binding(predicate: str, marker: str) -> dict[str, object]:
        return {
            "link_id": str(uuid4()),
            "application_hash": f"sha256:{marker * 64}",
            "predicate": predicate,
            "evidence_snapshot": document["predicates"][3]["evidence"][0],
            "related_target_discovery_attempt_id": str(uuid4()),
            "related_target_discovery_result_hash": f"sha256:{'a' * 64}",
            "related_target_discovery_authority_hash": f"sha256:{'b' * 64}",
            "related_target_discovery_lineage_hash": f"sha256:{'c' * 64}",
            "target_discovery_receipt_lineage_kind": "RELATED_TARGET_DISCOVERY",
        }

    direct = related_binding(QualificationPredicate.DIRECT_ACCOUNT_ROLE, "d")
    procurement = related_binding(QualificationPredicate.MAKE_OR_BUY, "e")
    for predicate in document["predicates"]:
        if predicate["predicate"] == QualificationPredicate.DIRECT_ACCOUNT_ROLE:
            predicate["evidence"] = []
            predicate["related_evidence"] = [direct]
        elif predicate["predicate"] == QualificationPredicate.MAKE_OR_BUY:
            predicate["evidence"] = []
            predicate["related_evidence"] = [procurement]
    for fact_code, binding in (
        ("ACCOUNT_BUSINESS_ROLE", direct),
        ("PROCUREMENT_RELATIONSHIP", procurement),
    ):
        document["facts"][fact_code]["evidence"] = []
        document["facts"][fact_code]["related_evidence"] = [binding]

    with pytest.raises(ValueError, match="V1 source bindings cannot carry"):
        CanonicalAccountSupplementSourceBindingsV1.model_validate(document)
    document["schema_version"] = "showra.growth.canonical-account-supplement-source-bindings.v2"
    validated = CanonicalAccountSupplementSourceBindingsV2.model_validate(document)
    assert validated.schema_version.endswith(".v2")
    assert validated.predicates[3].related_evidence[0].predicate == (
        QualificationPredicate.DIRECT_ACCOUNT_ROLE
    )


@override_settings(GROWTH_LIVE_PAGE_CONTENT_ENABLED=True)
def test_product_drawing_review_constraint_blocks_eligible_journey_cutover(
    tmp_path,
) -> None:
    organization, run, _entity, decision, _campaign = _graph(
        "canonical-supplement-drawing-review",
        tmp_path,
    )
    assert any(
        item.get("key") == "final_fit_confirmation"
        and item.get("value") == "REQUIRED"
        and item.get("epistemic_type") == "VERIFIED_FACT"
        for item in run.study.product_snapshot.technical_constraints
    )
    with (
        patch("growth_runtime.tasks.dispatch_live_page_content_task.delay") as dispatch,
        pytest.raises(CanonicalAccountSupplementError) as captured,
    ):
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=_source_bindings(
                decision=decision,
                state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            ),
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_PRODUCT_REQUIRES_DRAWING_REVIEW"
    dispatch.assert_not_called()
    assert not decision.account_qualification_supplements.exists()
    assert not ProspectJourney.objects.filter(organization=organization).exists()


def test_server_builder_keeps_unclosed_research_facts_unknown_and_grants_nothing(
    tmp_path,
) -> None:
    organization, run, entity, decision = _completed_direct_only_graph(
        "canonical-supplement-direct-only",
        tmp_path,
    )
    assert decision.qualification_level == "VERIFIED_DIRECT_ACCOUNT"
    assert decision.recommendation == "REVIEW"
    assert decision.buyer_signal_id is None
    assert decision.active_buyer_signal_predicate == PredicateOutcome.UNKNOWN
    assert decision.signal_freshness_predicate == PredicateOutcome.UNKNOWN

    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )
    assert bindings.identity_evidence_bundle.registry_verified_fields == (
        "LEGAL_NAME",
        "REGISTRATION_IDENTIFIER",
        "JURISDICTION",
        "OPERATING_STATUS",
    )
    assert bindings.identity_evidence_bundle.registry_exact.registry_attempt_id == (
        committed_registry.registry_attempt_id
    )
    assert bindings.identity_evidence_bundle.registry_exact.evidence_level == (
        "OFFICIAL_REGISTRY_RECORD"
    )
    assert bindings.identity_evidence_bundle.registry_exact.semantic_grants == ()
    assert bindings.identity_evidence_bundle.registry_exact.official_domain is None
    assert bindings.identity_evidence_bundle.issuer_profile_corroborated_fields == (
        "LEGAL_NAME",
        "GEOGRAPHIC_REGION",
        "OFFICIAL_DOMAIN",
    )
    assert bindings.identity_evidence_bundle.issuer_profile.evidence_level == (
        "ISSUER_PROFILE_ORIGIN_ONLY"
    )
    assert bindings.identity_evidence_bundle.issuer_profile.semantic_grants == ()
    assert bindings.facts["PRODUCT_FAMILY"].state == "VERIFIED_FACT"
    assert bindings.facts["ACCOUNT_BUSINESS_ROLE"].state == "VERIFIED_FACT"
    assert bindings.facts["PROCUREMENT_RELATIONSHIP"].state == "VERIFIED_FACT"
    assert {
        code: bindings.facts[code].state
        for code in (
            "ACCOUNT_TYPE",
            "APPLICATION_TECHNICAL_FIT",
            "EXCLUSION",
        )
    } == {
        "ACCOUNT_TYPE": CanonicalSupplementFactStateV1.UNKNOWN,
        "APPLICATION_TECHNICAL_FIT": CanonicalSupplementFactStateV1.UNKNOWN,
        "EXCLUSION": CanonicalSupplementFactStateV1.UNKNOWN,
    }
    supplement = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=bindings,
    )

    assert supplement.status == CanonicalSupplementStatus.REVIEW
    assert supplement.application_technical_fit == "UNKNOWN"
    assert supplement.reason_codes == [
        "CANONICAL_ACCOUNT_TYPE_UNKNOWN",
        "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
        "CANONICAL_EXCLUSION_UNKNOWN",
    ]
    assert supplement.study_id == run.study_id
    assert supplement.supplement_document["study_scope_hash"] == run.study.research_scope_hash
    assert validate_canonical_account_supplement(supplement).id == supplement.id
    evidence_review = project_canonical_supplement_evidence_review(supplement)
    assert evidence_review.review_outcome == "EVIDENCE_REVIEW"
    assert evidence_review.verified_fact_codes == (
        "ACCOUNT_BUSINESS_ROLE",
        "PROCUREMENT_RELATIONSHIP",
        "PRODUCT_FAMILY",
    )
    assert evidence_review.unknown_fact_codes == (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    assert evidence_review.reason_codes == (
        "CANONICAL_ACCOUNT_TYPE_UNKNOWN",
        "CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN",
        "CANONICAL_EXCLUSION_UNKNOWN",
    )
    assert evidence_review.qualification_grant is False
    assert evidence_review.controlled_private_page_authorization == "NONE"
    assert evidence_review.interaction_authorization == "NONE"
    assert evidence_review.delivery_authorization == "NONE"
    assert evidence_review.public_access is False
    assert evidence_review.customer_side_effects is False
    assert (
        evidence_review.identity_evidence_bundle_hash
        == bindings.identity_evidence_bundle.bundle_hash
    )
    with pytest.raises(CanonicalAccountSupplementError) as projection_error:
        project_canonical_supplement_research_review(supplement)
    assert projection_error.value.reason_code == "CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_NOT_SAFE"
    assert not AutopilotCampaign.objects.filter(organization=organization).exists()
    assert not ProspectJourney.objects.filter(organization=organization).exists()
    assert run.candidate_observations.get(resolved_identity=entity).id == UUID(
        supplement.source_bindings["candidate_observation_id"]
    )


def test_production_preparation_accepts_only_complete_exact_handoff(tmp_path) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-production-handoff",
        tmp_path,
    )
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )
    handoff = _evidence_review_handoff(bindings)

    result = prepare_canonical_evidence_review_supplement(handoff=handoff)
    replay = prepare_canonical_evidence_review_supplement(handoff=handoff)

    assert result.supplement_id == replay.supplement_id
    assert result.supplement_hash == replay.supplement_hash
    assert result.receipt_hash == replay.receipt_hash
    assert result.supplement_status == CanonicalSupplementStatus.REVIEW
    assert result.qualification_grant is False
    assert result.buyer_signal_authorization == "NONE"
    assert result.page_authorization == "NONE"
    assert result.interaction_authorization == "NONE"
    assert result.journey_authorization == "NONE"
    assert result.delivery_authorization == "NONE"
    assert result.public_access is False
    assert result.provider_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert not AutopilotCampaign.objects.filter(organization=organization).exists()
    assert not ProspectJourney.objects.filter(organization=organization).exists()


def test_production_preparation_rejects_rehashed_caller_ref_drift(tmp_path) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-production-handoff-drift",
        tmp_path,
    )
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )
    document = _evidence_review_handoff(bindings).model_dump(
        mode="json",
        exclude={"handoff_hash"},
    )
    document["qualification_decision_hash"] = f"sha256:{'f' * 64}"
    drifted = {
        **document,
        "handoff_hash": canonical_sha256(document),
    }

    with pytest.raises(CanonicalEvidenceReviewPreparationError) as captured:
        prepare_canonical_evidence_review_supplement(handoff=drifted)

    assert captured.value.reason_code == "CANONICAL_EVIDENCE_REVIEW_HANDOFF_MISMATCH"
    assert not decision.account_qualification_supplements.exists()


def test_caller_cannot_upgrade_account_type_or_exclusion_for_private_page(
    tmp_path,
) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-no-caller-upgrade",
        tmp_path,
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=_source_bindings(
                decision=decision,
                state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
                application_state=CanonicalSupplementFactStateV1.UNKNOWN,
            ),
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_ACCOUNT_FACTS_NOT_DETERMINISTIC"
    assert not decision.account_qualification_supplements.exists()


def test_builder_requires_one_committed_issuer_profile_pair(
    tmp_path,
    monkeypatch,
) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-profile-required",
        tmp_path,
    )
    monkeypatch.undo()

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        build_canonical_research_review_source_bindings(
            organization_id=organization.id,
            decision_id=decision.id,
            registry_attempt_id=uuid4(),
            issuer_profile_attempt_id=uuid4(),
            issuer_profile_candidate_observation_id=uuid4(),
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_ISSUER_PROFILE_REQUIRED"
    assert not decision.account_qualification_supplements.exists()


def test_identity_bundle_hash_or_issuer_lineage_drift_fails_closed(tmp_path) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-identity-bundle-drift",
        tmp_path,
    )
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )
    bundle = bindings.identity_evidence_bundle
    issuer = bundle.issuer_profile.model_copy(update={"profile_result_hash": f"sha256:{'f' * 64}"})
    bundle_document = bundle.model_dump(mode="json", exclude={"bundle_hash"})
    bundle_document["issuer_profile"] = issuer.model_dump(mode="json")
    drifted_bundle = type(bundle).model_validate(
        {
            **bundle_document,
            "bundle_hash": canonical_sha256(bundle_document),
        }
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=bindings.model_copy(
                update={"identity_evidence_bundle": drifted_bundle}
            ),
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_BINDING_MISMATCH"
    assert not decision.account_qualification_supplements.exists()


def test_identity_bundle_reloads_committed_profile_and_rejects_missing_receipt(
    tmp_path,
    monkeypatch,
) -> None:
    organization, _run, _entity, decision = _completed_direct_only_graph(
        "canonical-supplement-identity-profile-reload",
        tmp_path,
    )
    committed_profile = _committed_issuer_profile_for_decision(decision)
    committed_registry = _committed_registry_for_decision(
        decision,
        profile=committed_profile,
    )
    bindings = build_canonical_research_review_source_bindings(
        organization_id=organization.id,
        decision_id=decision.id,
        registry_attempt_id=committed_registry.registry_attempt_id,
        issuer_profile_attempt_id=committed_profile.profile_attempt_id,
        issuer_profile_candidate_observation_id=(committed_profile.candidate_observation_id),
    )

    def missing_committed_profile(**_kwargs):
        from market_research.cninfo_issuer_profile_exact_operation import (
            CninfoIssuerProfileExactOperationConflict,
        )

        raise CninfoIssuerProfileExactOperationConflict(
            "CNINFO_ISSUER_PROFILE_RESULT_NOT_COMMITTED"
        )

    monkeypatch.setattr(
        canonical_supplements,
        "load_committed_cninfo_issuer_profile_evidence_v1",
        missing_committed_profile,
    )
    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=bindings,
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_ISSUER_PROFILE_INVALID"
    assert not decision.account_qualification_supplements.exists()


def test_supported_inference_is_versioned_but_cannot_pass_six_gates(tmp_path) -> None:
    organization, run, entity, decision, campaign = _graph(
        "canonical-supplement-inference",
        tmp_path,
    )
    inference = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=_source_bindings(
            decision=decision,
            state=CanonicalSupplementFactStateV1.SUPPORTED_INFERENCE,
            application_state=CanonicalSupplementFactStateV1.UNKNOWN,
        ),
    )
    assert inference.status == CanonicalSupplementStatus.REVIEW
    assert len(inference.reason_codes) == 6
    with pytest.raises(CanonicalAccountSupplementError) as evidence_review_error:
        project_canonical_supplement_evidence_review(inference)
    assert (
        evidence_review_error.value.reason_code == "CANONICAL_SUPPLEMENT_EVIDENCE_REVIEW_NOT_SAFE"
    )
    with pytest.raises(CanonicalAccountSupplementError) as research_review_error:
        project_canonical_supplement_research_review(inference)
    assert (
        research_review_error.value.reason_code == "CANONICAL_SUPPLEMENT_RESEARCH_REVIEW_NOT_SAFE"
    )
    review = preview_canonical_qualification_standard_decision(
        organization_id=organization.id,
        campaign_id=campaign.id,
        search_run_id=run.id,
        legal_entity_id=entity.id,
    )
    assert review.status == AccountDecisionStatus.REVIEW
    supplement_evidence = tuple(
        item
        for item in review.evidence
        if item.evidence_ref.startswith("canonical-account-supplement-")
    )
    assert supplement_evidence
    assert {item.epistemic_type for item in supplement_evidence} == {
        EpistemicType.SUPPORTED_INFERENCE
    }
    assert {
        gate.outcome
        for gate in review.decision.gates
        if gate.gate_code
        in {
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateCode.APPLICATION_TECHNICAL_FIT,
            AccountGateCode.ACCOUNT_TYPE,
            AccountGateCode.EXCLUSION,
        }
    } == {AccountGateOutcome.UNKNOWN}

    verified_bindings = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
        application_state=CanonicalSupplementFactStateV1.UNKNOWN,
    )
    verified = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=verified_bindings,
    )
    replay = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=verified_bindings,
    )
    assert verified.supplement_version == 2
    assert verified.status == CanonicalSupplementStatus.REVIEW
    assert verified.reason_codes == ["CANONICAL_APPLICATION_TECHNICAL_FIT_UNKNOWN"]
    assert replay.id == verified.id
    assert (
        preview_canonical_qualification_standard_decision(
            organization_id=organization.id,
            campaign_id=campaign.id,
            search_run_id=run.id,
            legal_entity_id=entity.id,
        ).supplement_id
        == verified.id
    )


def test_fact_set_rejects_any_canonical_ref_or_hash_drift(tmp_path) -> None:
    organization, _run, _entity, decision, campaign = _graph(
        "canonical-supplement-hash-drift",
        tmp_path,
    )
    bindings = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
    ).model_copy(update={"candidate_observation_hash": f"sha256:{'f' * 64}"})

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=bindings,
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_BINDING_MISMATCH"
    assert not decision.account_qualification_supplements.exists()


def test_issuer_profile_corroboration_cannot_replace_registry_active_identity(
    tmp_path,
) -> None:
    organization, _run, _entity, decision, _campaign = _graph(
        "canonical-supplement-issuer-corroboration",
        tmp_path,
    )
    bindings = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
        application_state=CanonicalSupplementFactStateV1.UNKNOWN,
    )
    identity_evidence_id = decision.legal_entity.verification_evidence_id
    SourceEvidenceSnapshot.objects.filter(id=identity_evidence_id).update(
        evidence_level=EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
    )
    LegalEntityIdentity.objects.filter(id=decision.legal_entity_id).update(
        operating_status=LegalEntityOperatingStatus.UNKNOWN,
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=bindings,
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_IDENTITY_INVALID"
    assert not decision.account_qualification_supplements.exists()


def test_product_family_cannot_be_upgraded_from_buyer_snapshot(tmp_path) -> None:
    organization, _run, _entity, decision, campaign = _graph(
        "canonical-supplement-product-authority",
        tmp_path,
    )
    bindings = _source_bindings(
        decision=decision,
        state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
    )
    buyer_evidence = bindings.facts["ACCOUNT_TYPE"].evidence
    invalid_product_fact = bindings.facts["PRODUCT_FAMILY"].model_copy(
        update={
            "source_kind": CanonicalSupplementFactSourceV1.ACCOUNT_EVIDENCE,
            "evidence": buyer_evidence,
            "product_truth": None,
        }
    )
    invalid_bindings = bindings.model_copy(
        update={
            "facts": {
                **bindings.facts,
                "PRODUCT_FAMILY": invalid_product_fact,
            }
        }
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        materialize_canonical_account_supplement(
            organization_id=organization.id,
            decision_id=decision.id,
            source_bindings=invalid_bindings,
        )

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_BINDINGS_INVALID"
    assert not decision.account_qualification_supplements.exists()


def test_current_suppression_invalidates_a_previously_ready_supplement(tmp_path) -> None:
    organization, _run, _entity, decision, campaign = _graph(
        "canonical-supplement-suppression-drift",
        tmp_path,
    )
    supplement = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=_source_bindings(
            decision=decision,
            state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            application_state=CanonicalSupplementFactStateV1.UNKNOWN,
        ),
    )
    entity = decision.legal_entity
    stable_key = entity.registration_identifier or entity.official_domain
    SuppressionEntry.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=decision.correlation_id,
        simulation=False,
        scenario_id=None,
        normalized_account_key=f"legal-entity:{entity.jurisdiction}:{stable_key}",
        channel_scope="ALL",
        source_event_id=uuid4(),
        reason_code="CANONICAL_TEST_SUPPRESSION",
        permanence=SuppressionPermanence.PERMANENT,
        status=SuppressionStatus.ACTIVE,
    )

    with pytest.raises(CanonicalAccountSupplementError) as captured:
        validate_canonical_account_supplement(supplement)

    assert captured.value.reason_code == "CANONICAL_SUPPLEMENT_POLICY_DRIFT"


def test_supplement_postgres_rls_grants_and_database_immutability(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only RLS and immutability contract")
    organization, _run, _entity, decision, campaign = _graph(
        "canonical-supplement-postgres-guards",
        tmp_path,
    )
    supplement = materialize_canonical_account_supplement(
        organization_id=organization.id,
        decision_id=decision.id,
        source_bindings=_source_bindings(
            decision=decision,
            state=CanonicalSupplementFactStateV1.VERIFIED_FACT,
            application_state=CanonicalSupplementFactStateV1.UNKNOWN,
        ),
    )
    table = "public.journeys_canonicalaccountqualificationsupplement"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
            [table],
        )
        assert cursor.fetchone() == (True,)
        cursor.execute(
            "SELECT tgname, pg_get_triggerdef(oid, true) FROM pg_trigger "
            "WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [table],
        )
        triggers = dict(cursor.fetchall())
        assert (
            "BEFORE UPDATE OR DELETE" in triggers["growth_canonical_account_supplement_immutable"]
        )
        for role in (
            "showra_growth_dry_run",
            "showra_growth_sandbox",
            "showra_growth_live",
        ):
            cursor.execute(
                "SELECT "
                "has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [role, table, role, table, role, table, role, table],
            )
            assert cursor.fetchone() == (True, True, False, False)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_dry_run"')
        cursor.execute(f"SELECT count(*) FROM {table} WHERE id = %s", [supplement.id])
        assert cursor.fetchone() == (0,)

    with pytest.raises(DatabaseError, match="Supplement is immutable"), transaction.atomic():
        type(supplement).objects.filter(id=supplement.id).update(status="REVIEW")
    with pytest.raises(DatabaseError, match="Supplement is immutable"), transaction.atomic():
        type(supplement).objects.filter(id=supplement.id).delete()
