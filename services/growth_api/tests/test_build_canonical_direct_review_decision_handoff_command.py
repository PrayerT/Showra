from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone


def _receipt_ids() -> dict[str, str]:
    return {
        "organization_id": str(uuid4()),
        "evaluated_at": timezone.now().isoformat(),
        "search_run_id": str(uuid4()),
        "candidate_observation_id": str(uuid4()),
        "registry_attempt_id": str(uuid4()),
        "issuer_profile_attempt_id": str(uuid4()),
        "identity_bundle_id": str(uuid4()),
        "registry_evidence_snapshot_id": str(uuid4()),
        "legal_entity_id": str(uuid4()),
        "source_search_run_id": str(uuid4()),
        "source_candidate_observation_id": str(uuid4()),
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


def test_command_builds_from_exact_ids_without_caller_fact_maps() -> None:
    values = _receipt_ids()
    handoff_document = {"schema_version": "test-handoff", "handoff_hash": "sha256:test"}
    handoff = SimpleNamespace(model_dump=lambda **_kwargs: handoff_document)
    output = StringIO()

    with (
        patch(
            "growth_runtime.management.commands."
            "build_canonical_direct_review_decision_handoff."
            "build_canonical_direct_review_decision_handoff_v1",
            return_value=handoff,
        ) as build,
        patch(
            "growth_runtime.management.commands."
            "build_canonical_direct_review_decision_handoff."
            "apply_canonical_direct_review_decision"
        ) as apply,
    ):
        call_command(
            "build_canonical_direct_review_decision_handoff",
            receipt_ids_json=json.dumps(values),
            stdout=output,
        )

    kwargs = build.call_args.kwargs
    assert set(kwargs) == set(values)
    assert "predicate_outcomes" not in kwargs
    assert "evidence_by_predicate" not in kwargs
    assert apply.call_count == 0
    result = json.loads(output.getvalue())
    assert result["handoff"] == handoff_document
    assert result["decision"] is None
    assert result["qualification_grant"] is False
    assert result["page_authorization"] == "NONE"
    assert result["delivery_authorization"] == "NONE"


def test_command_rejects_extra_predicate_or_missing_explicit_receipt() -> None:
    values = _receipt_ids()
    values["predicate_outcomes"] = {"DIRECT_ACCOUNT_ROLE": "PASS"}
    with pytest.raises(CommandError, match="exact canonical receipt-ID key set"):
        call_command(
            "build_canonical_direct_review_decision_handoff",
            receipt_ids_json=json.dumps(values),
        )

    values = _receipt_ids()
    values.pop("related_target_discovery_attempt_id")
    with pytest.raises(CommandError, match="exact canonical receipt-ID key set"):
        call_command(
            "build_canonical_direct_review_decision_handoff",
            receipt_ids_json=json.dumps(values),
        )
