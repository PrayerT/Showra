from __future__ import annotations

import json
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command


def test_command_requires_exact_refs_and_forwards_explicit_evidence_admission() -> None:
    organization_id = uuid4()
    supplement_id = uuid4()
    case_id = uuid4()
    supplement_hash = f"sha256:{'a' * 64}"
    authority_hash = f"sha256:{'b' * 64}"
    output = StringIO()
    result = SimpleNamespace(
        case_id=case_id,
        case_content_hash=f"sha256:{'c' * 64}",
        qualification_projection_hash=f"sha256:{'d' * 64}",
        admission_class="EVIDENCE_REVIEW",
        six_gate_outcome="REVIEW",
        created=True,
    )

    with patch(
        "growth_runtime.management.commands.prepare_controlled_private_page_case."
        "prepare_controlled_private_page_case",
        return_value=result,
    ) as prepare:
        call_command(
            "prepare_controlled_private_page_case",
            organization_id=str(organization_id),
            supplement_id=str(supplement_id),
            supplement_hash=supplement_hash,
            authority_hash=authority_hash,
            admission_class="EVIDENCE_REVIEW",
            stdout=output,
        )

    prepare.assert_called_once_with(
        organization_id=organization_id,
        supplement_id=supplement_id,
        expected_supplement_hash=supplement_hash,
        expected_authority_hash=authority_hash,
        admission_class="EVIDENCE_REVIEW",
    )
    receipt = json.loads(output.getvalue())
    assert receipt["case_id"] == str(case_id)
    assert receipt["admission_class"] == "EVIDENCE_REVIEW"
    assert receipt["provider_call_count"] == 0
    assert receipt["provider_send_count"] == 0
    assert receipt["customer_side_effect_count"] == 0
