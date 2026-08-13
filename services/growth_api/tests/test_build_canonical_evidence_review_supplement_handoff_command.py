from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.core.management import CommandError, call_command

from journeys.canonical_evidence_review_preparation import (
    CanonicalEvidenceReviewPreparationError,
    build_canonical_evidence_review_supplement_handoff_v1,
)
from providers.contracts import canonical_sha256

pytestmark = pytest.mark.django_db


def _hash(character: str) -> str:
    return f"sha256:{character * 64}"


def _bindings(*, decision_id: UUID, candidate_id: UUID) -> SimpleNamespace:
    registry = SimpleNamespace(
        registry_attempt_id=uuid4(),
        registry_result_hash=_hash("1"),
        registry_document_hash=_hash("2"),
        authority_hash=_hash("3"),
    )
    profile = SimpleNamespace(
        profile_attempt_id=uuid4(),
        profile_result_hash=_hash("4"),
        profile_request_hash=_hash("5"),
        allowlisted_profile_hash=_hash("6"),
    )
    identity = SimpleNamespace(
        registry_exact=registry,
        issuer_profile=profile,
        registry_evidence=SimpleNamespace(
            snapshot_id=uuid4(),
            snapshot_hash=_hash("7"),
        ),
    )
    return SimpleNamespace(
        qualification_decision_id=decision_id,
        qualification_decision_hash=_hash("8"),
        live_shadow_study_id=uuid4(),
        live_shadow_study_scope_hash=_hash("9"),
        candidate_observation_id=candidate_id,
        candidate_observation_hash=_hash("a"),
        legal_entity_id=uuid4(),
        legal_entity_identity_hash=_hash("b"),
        identity_evidence_bundle=identity,
        product_snapshot_id=uuid4(),
        product_snapshot_hash=_hash("c"),
        product_promotion_assessment_id=uuid4(),
        product_promotion_assessment_hash=_hash("d"),
        product_market_hypothesis_id=uuid4(),
        product_market_hypothesis_hash=_hash("e"),
    )


def test_builder_reconstructs_complete_handoff_from_exact_receipt_ids() -> None:
    organization_id = uuid4()
    decision_id = uuid4()
    candidate_id = uuid4()
    bindings = _bindings(decision_id=decision_id, candidate_id=candidate_id)

    with patch(
        "journeys.canonical_evidence_review_preparation."
        "build_canonical_research_review_source_bindings",
        return_value=bindings,
    ) as build:
        handoff = build_canonical_evidence_review_supplement_handoff_v1(
            organization_id=organization_id,
            qualification_decision_id=decision_id,
            qualification_decision_hash=bindings.qualification_decision_hash,
            registry_attempt_id=bindings.identity_evidence_bundle.registry_exact.registry_attempt_id,
            issuer_profile_attempt_id=(
                bindings.identity_evidence_bundle.issuer_profile.profile_attempt_id
            ),
            candidate_observation_id=candidate_id,
        )

    build.assert_called_once_with(
        organization_id=organization_id,
        decision_id=decision_id,
        registry_attempt_id=(bindings.identity_evidence_bundle.registry_exact.registry_attempt_id),
        issuer_profile_attempt_id=(
            bindings.identity_evidence_bundle.issuer_profile.profile_attempt_id
        ),
        issuer_profile_candidate_observation_id=candidate_id,
    )
    document = handoff.model_dump(mode="json", exclude={"handoff_hash"})
    assert handoff.handoff_hash == canonical_sha256(document)
    assert handoff.qualification_decision_id == decision_id
    assert handoff.candidate_observation_id == candidate_id
    assert handoff.registry_evidence_snapshot_id == (
        bindings.identity_evidence_bundle.registry_evidence.snapshot_id
    )
    assert "predicate_outcomes" not in document
    assert "evidence_text" not in document


def test_builder_rejects_decision_hash_drift() -> None:
    decision_id = uuid4()
    candidate_id = uuid4()
    bindings = _bindings(decision_id=decision_id, candidate_id=candidate_id)
    with (
        patch(
            "journeys.canonical_evidence_review_preparation."
            "build_canonical_research_review_source_bindings",
            return_value=bindings,
        ),
        pytest.raises(
            CanonicalEvidenceReviewPreparationError,
            match="DECISION_RECEIPT_MISMATCH",
        ),
    ):
        build_canonical_evidence_review_supplement_handoff_v1(
            organization_id=uuid4(),
            qualification_decision_id=decision_id,
            qualification_decision_hash=_hash("f"),
            registry_attempt_id=uuid4(),
            issuer_profile_attempt_id=uuid4(),
            candidate_observation_id=candidate_id,
        )


def test_command_accepts_only_receipt_ids_and_emits_server_built_handoff() -> None:
    values = {
        "organization_id": str(uuid4()),
        "qualification_decision_id": str(uuid4()),
        "qualification_decision_hash": _hash("1"),
        "registry_attempt_id": str(uuid4()),
        "issuer_profile_attempt_id": str(uuid4()),
        "candidate_observation_id": str(uuid4()),
    }
    output = StringIO()
    handoff = SimpleNamespace(
        model_dump=lambda **kwargs: {
            "schema_version": "showra.growth.canonical-evidence-review-handoff.v1",
            **values,
            "handoff_hash": _hash("2"),
        }
    )
    with patch(
        "growth_runtime.management.commands."
        "build_canonical_evidence_review_supplement_handoff."
        "build_canonical_evidence_review_supplement_handoff_v1",
        return_value=handoff,
    ) as build:
        call_command(
            "build_canonical_evidence_review_supplement_handoff",
            receipt_ids_json=json.dumps(values),
            stdout=output,
        )

    build.assert_called_once_with(**values)
    assert json.loads(output.getvalue())["handoff_hash"] == _hash("2")


def test_command_rejects_caller_authored_predicates() -> None:
    values = {
        "organization_id": str(uuid4()),
        "qualification_decision_id": str(uuid4()),
        "qualification_decision_hash": _hash("1"),
        "registry_attempt_id": str(uuid4()),
        "issuer_profile_attempt_id": str(uuid4()),
        "candidate_observation_id": str(uuid4()),
        "predicate_outcomes": {"MAKE_OR_BUY": "PASS"},
    }
    with pytest.raises(CommandError, match="exact evidence-review receipt key set"):
        call_command(
            "build_canonical_evidence_review_supplement_handoff",
            receipt_ids_json=json.dumps(values),
        )
