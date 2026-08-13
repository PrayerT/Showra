from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CanonicalDirectReviewPredicateProposalV1,
    CanonicalSourceFetchRelatedReceiptBindingV1,
    JiangsuRegistryIdentityReceiptBindingV1,
    build_canonical_direct_review_source_verifier_application_v1,
    materialize_canonical_direct_review_source_verification_artifact_v1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierProposalStatusV3,
    SourceVerifierSemanticDecisionSetV3,
    SourceVerifierSemanticPredicateDecisionV3,
)


def _hash(marker: str) -> str:
    return f"sha256:{marker * 64}"


def _ref(prefix: str, identifier: UUID | None = None) -> str:
    return f"{prefix}:{identifier or uuid4()}"


def _identity_binding() -> JiangsuRegistryIdentityReceiptBindingV1:
    return JiangsuRegistryIdentityReceiptBindingV1(
        registry_attempt_ref=_ref("jiangsu-official-registry-attempt"),
        registry_result_hash=_hash("a"),
        registry_document_hash=_hash("b"),
        registry_provider_receipt_hash=_hash("4"),
        registry_request_hash=_hash("5"),
        registry_authority_ref="jiangsu-registry-authority:test",
        registry_authority_hash=_hash("c"),
        registry_source_id="jiangsu-official-registry",
        registry_source_policy_hash=_hash("6"),
        issuer_profile_attempt_ref=_ref("cninfo-issuer-profile-attempt"),
        issuer_profile_result_hash=_hash("d"),
        issuer_profile_request_hash=_hash("e"),
        issuer_profile_allowlist_hash=_hash("f"),
        identity_bundle_ref=_ref("legal-entity-identity-evidence-bundle"),
        identity_bundle_hash=_hash("1"),
        legal_entity_ref=_ref("legal-entity-identity"),
        legal_entity_hash=_hash("2"),
        evidence_snapshot_ref=_ref("source-evidence-snapshot"),
        evidence_snapshot_hash=_hash("3"),
        evidence_content_hash=_hash("4"),
    )


def _direct_binding() -> CanonicalSourceFetchRelatedReceiptBindingV1:
    return CanonicalSourceFetchRelatedReceiptBindingV1(
        source_search_run_ref=_ref("search-run"),
        source_search_run_query_hash=_hash("4"),
        source_search_run_study_scope_hash=_hash("5"),
        source_candidate_observation_ref=_ref("search-candidate-observation"),
        source_candidate_observation_hash=_hash("6"),
        source_candidate_ref_set_hash=_hash("7"),
        source_fetch_attempt_ref=_ref("source-fetch-attempt"),
        source_fetch_reservation_hash=_hash("5"),
        source_fetch_execution_request_hash=_hash("6"),
        source_fetch_staged_result_hash=_hash("7"),
        source_fetch_receipt_hash=_hash("8"),
        source_fetch_authority_pin_ref=_ref("canonical-source-fetch-v2-authority-pin"),
        source_fetch_authority_pin_hash=_hash("9"),
        evidence_snapshot_ref=_ref("source-evidence-snapshot"),
        evidence_snapshot_hash=_hash("a"),
        evidence_content_hash=_hash("b"),
        sanitized_content_hash=_hash("c"),
        text_span_set_hash=_hash("d"),
        span_ref="source-text-span:page-3",
        span_text_hash=_hash("e"),
        related_entity_observation_ref=_ref("related-entity-observation-attempt"),
        related_entity_selector_hash=_hash("f"),
        related_entity_result_hash=_hash("1"),
        related_entity_target_mention_hash=_hash("2"),
        related_entity_context_hash=_hash("3"),
        related_target_discovery_attempt_ref=_ref("related-target-discovery-attempt"),
        related_target_discovery_result_hash=_hash("4"),
        related_target_discovery_authority_hash=_hash("5"),
        related_target_discovery_lineage_hash=_hash("6"),
    )


def _semantic_decisions(
    *,
    signal_status: SourceVerifierProposalStatusV3 = SourceVerifierProposalStatusV3.UNKNOWN,
    direct_ordinal: int = 0,
) -> SourceVerifierSemanticDecisionSetV3:
    return SourceVerifierSemanticDecisionSetV3(
        decisions=tuple(
            SourceVerifierSemanticPredicateDecisionV3(
                predicate=predicate,
                status=(
                    signal_status
                    if predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[6:]
                    else SourceVerifierProposalStatusV3.SUPPORTED
                ),
                evidence_ordinals=(
                    ()
                    if (
                        predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[6:]
                        and signal_status == SourceVerifierProposalStatusV3.UNKNOWN
                    )
                    else (direct_ordinal,)
                ),
            )
            for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        )
    )


def _artifact(**overrides):
    values = {
        "organization_id": str(uuid4()),
        "team_run_id": str(uuid4()),
        "account_researcher_work_item_ref": _ref("team-work-item"),
        "source_verifier_work_item_ref": _ref("team-work-item"),
        "study_ref": _ref("live-shadow-study"),
        "candidate_observation_ref": _ref("search-candidate-observation"),
        "search_run_ref": _ref("search-run"),
        "evidence_index_ref": "canonical-direct-review-evidence-index:test",
        "evidence_index_hash": _hash("4"),
        "prompt_bundle_version": "source-verifier-direct-review-prompts-v1",
        "model_bundle_version": "model-snapshot:test",
        "semantic_decisions": _semantic_decisions(),
        "identity_evidence": _identity_binding(),
        "direct_relation_evidence": _direct_binding(),
    }
    values.update(overrides)
    return materialize_canonical_direct_review_source_verification_artifact_v1(**values)


def test_artifact_separates_registry_and_fetch_receipts_with_no_authority() -> None:
    artifact = _artifact()

    assert artifact.schema_version == CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1
    assert tuple(item.status.value for item in artifact.predicate_proposals) == (
        *("SUPPORTED" for _ in range(6)),
        "UNKNOWN",
        "UNKNOWN",
    )
    assert all(
        item.receipt_kind == "JIANGSU_OFFICIAL_REGISTRY"
        for proposal in artifact.predicate_proposals[:3]
        for item in proposal.evidence
    )
    assert all(
        item.receipt_kind == "CANONICAL_SOURCE_FETCH_V2"
        for proposal in artifact.predicate_proposals[3:6]
        for item in proposal.evidence
    )
    assert all(not proposal.evidence for proposal in artifact.predicate_proposals[6:])
    assert artifact.qualification_grant_count == 0
    assert artifact.buyer_signal_grant_count == 0
    assert artifact.page_grant_count == 0
    assert artifact.interaction_grant_count == 0
    assert artifact.delivery_grant_count == 0
    assert artifact.provider_call_count == 0
    assert artifact.external_side_effect_count == 0
    assert len(artifact.receipt_refs) == 6
    assert len(artifact.evidence_snapshot_refs) == 6
    assert len(canonical_payload_hash(artifact)) == 64


def test_signal_overclaim_and_wrong_semantic_ordinal_fail_closed() -> None:
    with pytest.raises(ValidationError, match="signal predicates must remain UNKNOWN"):
        _artifact(
            semantic_decisions=_semantic_decisions(
                signal_status=SourceVerifierProposalStatusV3.SUPPORTED
            )
        )

    with pytest.raises(ValueError, match="single frozen receipt"):
        _artifact(semantic_decisions=_semantic_decisions(direct_ordinal=1))


def test_receipt_kind_cannot_cross_predicate_boundary() -> None:
    with pytest.raises(ValidationError, match="identity predicates require"):
        CanonicalDirectReviewPredicateProposalV1(
            predicate=SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3[0],
            status=SourceVerifierProposalStatusV3.SUPPORTED,
            evidence=(_direct_binding(),),
            reason_codes=("FETCH_VERIFIED_EVIDENCE_SUPPORTS",),
        )

    payload = _artifact().model_dump(mode="json")
    payload["raw_document"] = "must never be accepted"
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        type(_artifact()).model_validate(payload)

    target_candidate_ref = _ref("search-candidate-observation")
    same_candidate_binding = _direct_binding().model_copy(
        update={"source_candidate_observation_ref": target_candidate_ref}
    )
    with pytest.raises(ValidationError, match="source candidate must differ"):
        _artifact(
            candidate_observation_ref=target_candidate_ref,
            direct_relation_evidence=same_candidate_binding,
        )


def test_application_contract_hashes_exact_artifact_without_grants() -> None:
    artifact = _artifact()
    artifact_id = uuid4()
    application = build_canonical_direct_review_source_verifier_application_v1(
        organization_id=artifact.organization_id,
        team_run_id=artifact.team_run_id,
        source_verifier_work_item_ref=artifact.source_verifier_work_item_ref,
        candidate_observation_ref=artifact.candidate_observation_ref,
        artifact_ref=f"agent-artifact:{artifact_id}",
        artifact_content_hash=canonical_payload_hash(artifact),
    )

    assert application.application_hash.startswith("sha256:")
    assert not application.qualification_grant
    assert application.buyer_signal_authorization == "NONE"
    assert application.page_authorization == "NONE"
    assert application.interaction_authorization == "NONE"
    assert application.delivery_authorization == "NONE"

    tampered = application.model_dump(mode="json")
    tampered["candidate_observation_ref"] = _ref("search-candidate-observation")
    with pytest.raises(ValidationError, match="application hash mismatch"):
        type(application).model_validate(tampered)
