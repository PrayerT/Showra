from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.management import CommandError, call_command


def test_command_forwards_only_the_explicit_hashed_handoff() -> None:
    handoff = {
        "schema_version": "showra.growth.canonical-evidence-review-handoff.v1",
        "organization_id": str(uuid4()),
        "handoff_hash": f"sha256:{'a' * 64}",
    }
    output = StringIO()
    receipt = {
        "schema_version": ("showra.growth.canonical-evidence-review-preparation-receipt.v1"),
        "supplement_id": str(uuid4()),
        "supplement_hash": f"sha256:{'b' * 64}",
        "supplement_status": "REVIEW",
        "qualification_grant": False,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    result = SimpleNamespace(as_document=lambda: receipt)

    with patch(
        "growth_runtime.management.commands."
        "prepare_canonical_evidence_review_supplement."
        "prepare_canonical_evidence_review_supplement",
        return_value=result,
    ) as prepare:
        call_command(
            "prepare_canonical_evidence_review_supplement",
            handoff_json=json.dumps(handoff),
            stdout=output,
        )

    prepare.assert_called_once_with(handoff=handoff)
    assert json.loads(output.getvalue()) == receipt


def test_command_rejects_non_object_handoff_before_service_call() -> None:
    with patch(
        "growth_runtime.management.commands."
        "prepare_canonical_evidence_review_supplement."
        "prepare_canonical_evidence_review_supplement",
    ) as prepare:
        try:
            call_command(
                "prepare_canonical_evidence_review_supplement",
                handoff_json="[]",
            )
        except CommandError as exc:
            assert "must be one JSON object" in str(exc)
        else:  # pragma: no cover - the command must fail closed
            raise AssertionError("non-object handoff unexpectedly accepted")

    prepare.assert_not_called()
