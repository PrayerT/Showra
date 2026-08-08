from types import SimpleNamespace
from uuid import uuid4

import pytest

from growth_runtime import slice5a_acceptance as acceptance


def _receipt(content_hash: str, *, timestamp_field: str) -> dict[str, object]:
    return {
        "schema_version": "receipt.v2",
        "content_hash": content_hash,
        "external_side_effect_count": 0,
        timestamp_field: "2026-08-06T12:34:56+00:00",
        "nested": {
            "recorded_at": "2026-08-06T12:34:56+00:00",
            "stable_ref": "receipt:stable",
        },
    }


def test_expected_counts_cover_complete_slice2_to_slice4_ledger() -> None:
    expected = acceptance.SLICE5A_EXPECTED_COUNTS

    assert {
        "portfolio_snapshot_items": expected["portfolio_snapshot_items"],
        "product_promotion_gate_results": expected["product_promotion_gate_results"],
        "product_promotion_assessments": expected["product_promotion_assessments"],
        "team_work_items": expected["team_work_items"],
        "agent_artifacts": expected["agent_artifacts"],
        "artifact_applications": expected["artifact_applications"],
        "team_events": expected["team_events"],
        "runtime_commands": expected["runtime_commands"],
        "runtime_inbox_messages": expected["runtime_inbox_messages"],
        "runtime_outbox_messages": expected["runtime_outbox_messages"],
        "simulation_clock_checkpoints": expected["simulation_clock_checkpoints"],
        "program_supervisor_receipts": expected["program_supervisor_receipts"],
        "evidence_objects": expected["evidence_objects"],
        "gate_results": expected["gate_results"],
        "score_components": expected["score_components"],
        "channel_endpoints": expected["channel_endpoints"],
        "personalized_page_versions": expected["personalized_page_versions"],
        "message_versions": expected["message_versions"],
        "policy_decision_records": expected["policy_decision_records"],
        "automation_stop_latches": expected["automation_stop_latches"],
        "followup_schedules": expected["followup_schedules"],
        "budget_reservations": expected["budget_reservations"],
        "frequency_reservations": expected["frequency_reservations"],
        "audit_events": expected["audit_events"],
        "market_search_provider_bindings": expected["market_search_provider_bindings"],
        "market_search_runs": expected["market_search_runs"],
        "market_search_candidate_observations": expected["market_search_candidate_observations"],
        "market_source_evidence_snapshots": expected["market_source_evidence_snapshots"],
        "market_shadow_qualification_decisions": expected["market_shadow_qualification_decisions"],
    } == {
        "portfolio_snapshot_items": 100,
        "product_promotion_gate_results": 316,
        "product_promotion_assessments": 100,
        "team_work_items": 16,
        "agent_artifacts": 16,
        "artifact_applications": 56,
        "team_events": 0,
        "runtime_commands": 1,
        "runtime_inbox_messages": 0,
        "runtime_outbox_messages": 0,
        "simulation_clock_checkpoints": 14,
        "program_supervisor_receipts": 3,
        "evidence_objects": 48,
        "gate_results": 96,
        "score_components": 80,
        "channel_endpoints": 12,
        "personalized_page_versions": 12,
        "message_versions": 14,
        "policy_decision_records": 14,
        "automation_stop_latches": 6,
        "followup_schedules": 12,
        "budget_reservations": 14,
        "frequency_reservations": 14,
        "audit_events": 134,
        "market_search_provider_bindings": 0,
        "market_search_runs": 0,
        "market_search_candidate_observations": 0,
        "market_source_evidence_snapshots": 0,
        "market_shadow_qualification_decisions": 0,
    }


def test_program_supervisor_receipts_use_actual_program_statistics_without_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_id = uuid4()
    statistics = {
        "program_supervisor_start_receipt_v2": _receipt(
            "sha256:start", timestamp_field="started_at"
        ),
        "program_supervisor_completion_receipts_v2": {
            "schema_version": "completion-collection.v2",
            "content_hash": "sha256:collection",
            "external_side_effect_count": 0,
            "entries": [_receipt("sha256:completion", timestamp_field="recorded_at")],
        },
        "program_supervisor_stop_receipt_v2": _receipt("sha256:stop", timestamp_field="stopped_at"),
    }

    class _Programs(list):
        def order_by(self, *_fields: str):
            return self

    class _Manager:
        @staticmethod
        def filter(**_filters):
            return _Programs([SimpleNamespace(id=program_id, statistics=statistics)])

    monkeypatch.setattr(
        acceptance,
        "GrowthProgram",
        SimpleNamespace(objects=_Manager()),
    )

    rows = acceptance._program_supervisor_receipt_rows(organization_id=uuid4())

    assert [row["receipt_type"] for row in rows] == ["COMPLETION", "START", "STOP"]
    assert all(
        volatile_field not in str(row)
        for row in rows
        for volatile_field in ("recorded_at", "started_at", "stopped_at")
    )
    assert rows[0]["document"]["content_hash"] == "sha256:completion"
    assert rows[1]["document"]["nested"] == {"stable_ref": "receipt:stable"}


def test_assert_ledger_rejects_new_subtable_count_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = dict(acceptance.SLICE5A_EXPECTED_COUNTS)
    counts["evidence_objects"] -= 1
    monkeypatch.setattr(
        acceptance,
        "build_slice5a_ledger_document",
        lambda **_kwargs: {"counts": counts, "tables": {}},
    )

    with pytest.raises(acceptance.Slice5AAcceptanceAssertionError) as captured:
        acceptance.assert_slice5a_ledger(organization_id=uuid4())

    assert captured.value.reason_code == "SLICE5A_CANONICAL_COUNT_MISMATCH"
    assert "evidence_objects" in str(captured.value)
