from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from journeys.canonical_direct_review_application import (
    CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1,
    CanonicalDirectReviewApplicationError,
    CanonicalDirectReviewDecisionHandoffV1,
    _assert_direct_review_lineage_shape,
)
from market_research.models import PredicateOutcome, QualificationPredicate
from providers.contracts import canonical_sha256


def _handoff_document() -> dict[str, object]:
    identifiers = {
        "organization_id": str(uuid4()),
        "search_run_id": str(uuid4()),
        "live_shadow_study_id": str(uuid4()),
        "candidate_observation_id": str(uuid4()),
        "source_search_run_id": str(uuid4()),
        "source_candidate_observation_id": str(uuid4()),
        "legal_entity_id": str(uuid4()),
        "identity_bundle_id": str(uuid4()),
        "registry_evidence_snapshot_id": str(uuid4()),
        "registry_attempt_id": str(uuid4()),
        "issuer_profile_attempt_id": str(uuid4()),
        "origin_source_fetch_attempt_id": str(uuid4()),
        "origin_source_fetch_authority_pin_id": str(uuid4()),
        "origin_evidence_snapshot_id": str(uuid4()),
        "related_entity_observation_id": str(uuid4()),
        "related_target_discovery_attempt_id": str(uuid4()),
        "source_verifier_team_run_id": str(uuid4()),
        "account_researcher_work_item_id": str(uuid4()),
        "source_verifier_work_item_id": str(uuid4()),
        "source_verifier_artifact_id": str(uuid4()),
        "source_verifier_proposal_application_id": str(uuid4()),
    }
    prefixed_hash_fields = (
        "search_run_query_hash",
        "live_shadow_study_scope_hash",
        "candidate_observation_hash",
        "candidate_source_ref_set_hash",
        "source_search_run_query_hash",
        "source_search_run_study_scope_hash",
        "source_candidate_observation_hash",
        "source_candidate_ref_set_hash",
        "legal_entity_identity_hash",
        "identity_bundle_hash",
        "identity_official_domain_profile_hash",
        "registry_evidence_snapshot_hash",
        "registry_result_hash",
        "registry_document_hash",
        "registry_authority_hash",
        "issuer_profile_result_hash",
        "issuer_profile_request_hash",
        "issuer_profile_allowlisted_hash",
        "origin_source_fetch_reservation_hash",
        "origin_source_fetch_execution_request_hash",
        "origin_source_fetch_staged_result_hash",
        "origin_source_fetch_receipt_hash",
        "origin_source_fetch_authority_pin_hash",
        "origin_evidence_snapshot_hash",
        "origin_source_content_hash",
        "origin_sanitized_content_hash",
        "origin_text_span_set_hash",
        "origin_span_text_hash",
        "related_entity_selector_hash",
        "related_entity_result_hash",
        "related_entity_target_mention_hash",
        "related_entity_context_hash",
        "related_target_discovery_result_hash",
        "related_target_discovery_authority_hash",
        "related_target_discovery_lineage_hash",
        "source_verifier_team_run_fence_hash",
        "account_researcher_work_item_fence_hash",
        "source_verifier_work_item_fence_hash",
        "source_verifier_proposal_application_fence_hash",
    )
    document: dict[str, object] = {
        "schema_version": CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1,
        "evaluated_at": timezone.now().isoformat(),
        "origin_span_ref": "source-text-span:test-page-3",
        "source_verifier_artifact_content_hash": "f" * 64,
        "identity_receipt_lineage_kind": "JIANGSU_OFFICIAL_REGISTRY",
        "target_discovery_receipt_lineage_kind": "RELATED_TARGET_DISCOVERY",
        **identifiers,
        **{
            field: f"sha256:{index:064x}"
            for index, field in enumerate(
                prefixed_hash_fields,
                start=1,
            )
        },
    }
    return document


def _handoff() -> CanonicalDirectReviewDecisionHandoffV1:
    document = _handoff_document()
    return CanonicalDirectReviewDecisionHandoffV1.model_validate(
        {**document, "handoff_hash": canonical_sha256(document)}
    )


def test_handoff_is_ref_hash_only_and_contains_no_caller_predicates() -> None:
    handoff = _handoff()

    assert handoff.schema_version == CANONICAL_DIRECT_REVIEW_HANDOFF_SCHEMA_V1
    assert "predicate_outcomes" not in type(handoff).model_fields
    assert "evidence_by_predicate" not in type(handoff).model_fields
    assert "buyer_signal_id" not in type(handoff).model_fields

    tampered = handoff.model_dump(mode="json")
    tampered["candidate_observation_id"] = str(uuid4())
    with pytest.raises(ValueError, match="handoff hash mismatch"):
        CanonicalDirectReviewDecisionHandoffV1.model_validate(tampered)


def test_pure_lineage_shape_accepts_only_six_pass_two_unknown_exact_evidence() -> None:
    registry_snapshot_id = uuid4()
    origin_snapshot_id = uuid4()
    outcomes = {
        code: (
            PredicateOutcome.PASS
            if code in QualificationPredicate.values[:6]
            else PredicateOutcome.UNKNOWN
        )
        for code in QualificationPredicate.values
    }
    evidence = {
        **{code: (registry_snapshot_id,) for code in QualificationPredicate.values[:3]},
        **{code: (origin_snapshot_id,) for code in QualificationPredicate.values[3:6]},
        **{code: () for code in QualificationPredicate.values[6:]},
    }

    _assert_direct_review_lineage_shape(
        predicate_outcomes=outcomes,
        evidence_by_predicate=evidence,
        registry_snapshot_id=registry_snapshot_id,
        origin_snapshot_id=origin_snapshot_id,
    )

    overclaimed = {
        **outcomes,
        QualificationPredicate.ACTIVE_BUYER_SIGNAL: PredicateOutcome.PASS,
    }
    with pytest.raises(CanonicalDirectReviewApplicationError) as captured:
        _assert_direct_review_lineage_shape(
            predicate_outcomes=overclaimed,
            evidence_by_predicate=evidence,
            registry_snapshot_id=registry_snapshot_id,
            origin_snapshot_id=origin_snapshot_id,
        )
    assert captured.value.reason_code == "CANONICAL_DIRECT_REVIEW_PREDICATE_SHAPE_INVALID"

    unbound = {
        **evidence,
        QualificationPredicate.MAKE_OR_BUY: (uuid4(),),
    }
    with pytest.raises(CanonicalDirectReviewApplicationError) as captured:
        _assert_direct_review_lineage_shape(
            predicate_outcomes=outcomes,
            evidence_by_predicate=unbound,
            registry_snapshot_id=registry_snapshot_id,
            origin_snapshot_id=origin_snapshot_id,
        )
    assert captured.value.reason_code == "CANONICAL_DIRECT_REVIEW_EVIDENCE_SHAPE_INVALID"


def test_command_forwards_only_the_complete_handoff_document() -> None:
    handoff = _handoff().model_dump(mode="json")
    output = StringIO()
    receipt = {
        "schema_version": "showra.growth.canonical-direct-review-decision-receipt.v1",
        "qualification_decision_id": str(uuid4()),
        "qualification_decision_hash": f"sha256:{'a' * 64}",
        "qualification_level": "VERIFIED_DIRECT_ACCOUNT",
        "recommendation": "REVIEW",
        "qualification_grant": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    result = SimpleNamespace(as_document=lambda: receipt)

    with patch(
        "growth_runtime.management.commands.apply_canonical_direct_review_decision."
        "apply_canonical_direct_review_decision",
        return_value=result,
    ) as apply:
        call_command(
            "apply_canonical_direct_review_decision",
            handoff_json=json.dumps(handoff),
            stdout=output,
        )

    apply.assert_called_once_with(handoff=handoff)
    assert json.loads(output.getvalue()) == receipt


def test_command_rejects_non_object_before_application() -> None:
    with (
        patch(
            "growth_runtime.management.commands.apply_canonical_direct_review_decision."
            "apply_canonical_direct_review_decision",
        ) as apply,
        pytest.raises(CommandError, match="must be one JSON object"),
    ):
        call_command(
            "apply_canonical_direct_review_decision",
            handoff_json="[]",
        )
    apply.assert_not_called()
