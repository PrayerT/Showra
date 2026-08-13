from __future__ import annotations

import json
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core.management import call_command

from growth_runtime.controlled_private_page_receipt_operations import (
    ControlledPrivatePageDisableExecutionV1,
    ControlledPrivatePageDisablePreflightV1,
    ControlledPrivatePageInspectionV1,
    ControlledPrivatePageReceiptOperationError,
    DirectReviewCompletionInspectionV1,
    execute_controlled_private_page_disable_v1,
    preflight_controlled_private_page_disable_v1,
)
from growth_runtime.management.commands.disable_controlled_private_page import (
    _valid_reconcile_attempt_receipt,
)
from journeys.models import ControlledPrivatePageDisableStatus, PageStatus


def _page_inspection(*, status: str = "READY") -> ControlledPrivatePageInspectionV1:
    return ControlledPrivatePageInspectionV1(
        organization_id=str(uuid4()),
        case_id=str(uuid4()),
        preview_version_id=str(uuid4()),
        preview_status=status,
        preview_url=("https://showra.example.cn/s/" + "A" * 24) if status == "READY" else None,
        preview_accessible=status == "READY",
        checked_at="2026-08-11T00:00:00+00:00",
        materialization_receipt_hash=f"sha256:{'a' * 64}",
        disable_outbox_id=None,
        disable_outbox_status=None,
        disable_receipt_hash=None,
    )


def test_inspect_direct_review_completion_command_emits_only_committed_refs() -> None:
    organization_id = uuid4()
    team_run_id = uuid4()
    result = DirectReviewCompletionInspectionV1(
        organization_id=str(organization_id),
        team_run_id=str(team_run_id),
        account_researcher_work_item_id=str(uuid4()),
        source_verifier_work_item_id=str(uuid4()),
        source_verifier_artifact_id=str(uuid4()),
        source_verifier_artifact_hash="f" * 64,
        source_verifier_proposal_application_id=str(uuid4()),
        source_verifier_proposal_application_hash=f"sha256:{'e' * 64}",
        result_hash=f"sha256:{'d' * 64}",
        receipt_hash=f"sha256:{'c' * 64}",
    )
    output = StringIO()
    with patch(
        "growth_runtime.management.commands.inspect_direct_review_completion."
        "inspect_direct_review_completion_v1",
        return_value=result,
    ) as inspect:
        call_command(
            "inspect_direct_review_completion",
            organization_id=str(organization_id),
            team_run_id=str(team_run_id),
            stdout=output,
        )
    inspect.assert_called_once_with(
        organization_id=str(organization_id), team_run_id=str(team_run_id)
    )
    receipt = json.loads(output.getvalue())
    assert receipt["source_verifier_artifact_id"] == result.source_verifier_artifact_id
    assert receipt["provider_call_count"] == 0
    assert receipt["customer_side_effect_count"] == 0


def test_inspect_private_page_command_returns_server_decided_url_only() -> None:
    inspection = _page_inspection()
    output = StringIO()
    with patch(
        "growth_runtime.management.commands.inspect_controlled_private_page."
        "inspect_controlled_private_page_v1",
        return_value=inspection,
    ) as inspect:
        call_command(
            "inspect_controlled_private_page",
            organization_id=inspection.organization_id,
            case_id=inspection.case_id,
            stdout=output,
        )
    inspect.assert_called_once_with(
        organization_id=inspection.organization_id,
        case_id=inspection.case_id,
    )
    receipt = json.loads(output.getvalue())
    assert receipt["preview_version_id"] == inspection.preview_version_id
    assert receipt["preview_url"] == inspection.preview_url
    assert "provider_page_version_ref" not in receipt


def test_disable_command_check_and_local_execute_never_call_provider() -> None:
    inspection = _page_inspection(status="BLOCKED")
    preflight = ControlledPrivatePageDisablePreflightV1(
        organization_id=inspection.organization_id,
        case_id=inspection.case_id,
        preview_version_id=inspection.preview_version_id,
        reason_code="OPERATOR_DISABLED",
        state="READY",
        authority_state="CURRENT",
        materialization_receipt_hash=inspection.materialization_receipt_hash,
        disable_outbox_id=None,
        disable_outbox_status=None,
        disable_outbox_provider_page_version_ref=None,
        disable_outbox_attempt_count=None,
    )
    output = StringIO()
    common = {
        "organization_id": inspection.organization_id,
        "case_id": inspection.case_id,
        "preview_version_id": inspection.preview_version_id,
        "reason_code": preflight.reason_code,
    }
    with patch(
        "growth_runtime.management.commands.disable_controlled_private_page."
        "preflight_controlled_private_page_disable_v1",
        return_value=preflight,
    ) as check:
        call_command("disable_controlled_private_page", check_only=True, stdout=output, **common)
    check.assert_called_once_with(**common)
    receipt = json.loads(output.getvalue())
    assert receipt["mode"] == "CHECK_ONLY"
    assert receipt["provider_call_count"] == 0

    final = replace(
        inspection,
        disable_outbox_id=str(uuid4()),
        disable_outbox_status="PENDING",
        disable_receipt_hash=f"sha256:{'b' * 64}",
    )
    execution = ControlledPrivatePageDisableExecutionV1(
        preflight=preflight,
        final_inspection=final,
        local_disable_written=True,
    )
    output = StringIO()
    with patch(
        "growth_runtime.management.commands.disable_controlled_private_page."
        "execute_controlled_private_page_disable_v1",
        return_value=execution,
    ) as execute:
        call_command(
            "disable_controlled_private_page",
            execute_approved_disable=True,
            stdout=output,
            **common,
        )
    execute.assert_called_once_with(**common)
    receipt = json.loads(output.getvalue())
    assert receipt["mode"] == "EXECUTE_APPROVED_DISABLE"
    assert receipt["execution"]["provider_call_count"] == 0
    assert receipt["execution"]["final_inspection"]["disable_outbox_status"] == "PENDING"


def test_disable_preflight_refuses_existing_outbox_with_different_reason() -> None:
    organization_id, case_id, preview_id = uuid4(), uuid4(), uuid4()
    case = SimpleNamespace(organization_id=organization_id)
    preview = SimpleNamespace(status=PageStatus.BLOCKED)
    outbox = SimpleNamespace(
        id=uuid4(),
        status=ControlledPrivatePageDisableStatus.PENDING,
        reason_code="MANDATE_PAUSED",
    )
    with (
        patch(
            "growth_runtime.controlled_private_page_receipt_operations._load_case",
            return_value=case,
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations._case_authority_state",
            return_value="STALE",
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations._exact_preview",
            return_value=preview,
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations._exact_materialization_receipt",
            return_value={},
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations._disable_outbox",
            return_value=outbox,
        ),
        pytest.raises(
            ControlledPrivatePageReceiptOperationError,
            match="CONTROLLED_PAGE_DISABLE_REASON_MISMATCH",
        ),
    ):
        preflight_controlled_private_page_disable_v1(
            organization_id=organization_id,
            case_id=case_id,
            preview_version_id=preview_id,
            reason_code="OPERATOR_DISABLED",
        )


def test_disable_execute_does_not_rewrite_existing_pending_outbox() -> None:
    inspection = _page_inspection(status="BLOCKED")
    preflight = ControlledPrivatePageDisablePreflightV1(
        organization_id=inspection.organization_id,
        case_id=inspection.case_id,
        preview_version_id=inspection.preview_version_id,
        reason_code="OPERATOR_DISABLED",
        state="PENDING_RECONCILIATION",
        authority_state="CURRENT",
        materialization_receipt_hash=inspection.materialization_receipt_hash,
        disable_outbox_id=str(uuid4()),
        disable_outbox_status="PENDING",
        disable_outbox_provider_page_version_ref="catalog-preview:known",
        disable_outbox_attempt_count=0,
    )
    with (
        patch(
            "growth_runtime.controlled_private_page_receipt_operations."
            "preflight_controlled_private_page_disable_v1",
            return_value=preflight,
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations."
            "inspect_controlled_private_page_v1",
            return_value=inspection,
        ),
        patch(
            "growth_runtime.controlled_private_page_receipt_operations."
            "close_controlled_private_page_preview",
        ) as close,
    ):
        result = execute_controlled_private_page_disable_v1.__wrapped__(
            organization_id=inspection.organization_id,
            case_id=inspection.case_id,
            preview_version_id=inspection.preview_version_id,
            reason_code=preflight.reason_code,
        )
    assert result.local_disable_written is False
    close.assert_not_called()


def test_reconcile_receipt_accepts_exact_already_completed_race_only() -> None:
    assert _valid_reconcile_attempt_receipt(
        receipt={"provider_call_count": 1, "attempt_count": 3},
        previous_attempt_count=2,
    )
    assert _valid_reconcile_attempt_receipt(
        receipt={"provider_call_count": 0, "attempt_count": 2},
        previous_attempt_count=2,
    )
    assert not _valid_reconcile_attempt_receipt(
        receipt={"provider_call_count": 0, "attempt_count": 1},
        previous_attempt_count=2,
    )
    assert not _valid_reconcile_attempt_receipt(
        receipt={"provider_call_count": 1, "attempt_count": 2},
        previous_attempt_count=2,
    )
