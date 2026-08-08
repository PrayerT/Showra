from __future__ import annotations

import json
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import ExperimentGraduationResult
from experiments.program_campaign_services import ProgramCampaignCreationResult
from growth_runtime.management.commands import run_sintera_slice4_acceptance as acceptance
from growth_runtime.slice4_acceptance import Slice4LedgerEvidence


def test_formal_slice4_acceptance_refuses_sqlite_before_slice3(monkeypatch) -> None:
    monkeypatch.setattr(acceptance.connection, "vendor", "sqlite")
    monkeypatch.setattr(
        acceptance,
        "run_postgresql_slice3_acceptance",
        lambda **kwargs: pytest.fail("Slice 3 must not run on SQLite"),
    )

    with pytest.raises(CommandError, match="POSTGRESQL_REQUIRED"):
        acceptance.run_postgresql_slice4_acceptance(
            organization_slug="sqlite-refused",
            fixture_dir=Path("unused"),
            timeout_seconds=300,
        )


def test_formal_slice4_acceptance_orchestrates_second_campaign_and_replay(
    monkeypatch,
) -> None:
    organization_id = uuid4()
    team_id = uuid4()
    binding_id = uuid4()
    experiment_id = uuid4()
    source_campaign_id = uuid4()
    program_id = uuid4()
    program_campaign_id = uuid4()
    team_run_id = uuid4()
    decision_id = uuid4()
    memory_id = uuid4()
    evaluation_at = datetime(2026, 8, 6, 12, tzinfo=UTC)

    source_summary = {
        "accepted": True,
        "organization_id": str(organization_id),
        "team_id": str(team_id),
        "runtime_binding_id": str(binding_id),
        "experiment_id": str(experiment_id),
        "campaign_id": str(source_campaign_id),
        "external_side_effect_count": 0,
    }
    program = SimpleNamespace(
        id=program_id,
        team_id=team_id,
        runtime_binding_id=binding_id,
        started_at=evaluation_at,
    )
    graduation_calls = 0

    def fake_graduate(**kwargs):
        nonlocal graduation_calls
        graduation_calls += 1
        assert kwargs == {
            "organization_id": organization_id,
            "experiment_id": experiment_id,
            "operation_key": acceptance.GRADUATION_OPERATION_KEY,
            "evaluation_at": evaluation_at,
        }
        return ExperimentGraduationResult(
            experiment_id=experiment_id,
            graduation_decision_id=decision_id,
            decision=GraduationDecisionKind.PROMOTE,
            reason_codes=("QUALIFIED_BUSINESS_OUTCOME_PRESENT",),
            growth_program_id=program_id,
            review_handoff_id=None,
            successor_hypothesis_id=None,
            policy_input_hash=f"sha256:{'a' * 64}",
            policy_output_hash=f"sha256:{'b' * 64}",
            operation_key=acceptance.GRADUATION_OPERATION_KEY,
            created=graduation_calls == 1,
        )

    campaign_calls = 0

    def fake_create_program_campaign(**kwargs):
        nonlocal campaign_calls
        campaign_calls += 1
        assert kwargs["organization_id"] == organization_id
        assert kwargs["growth_program_id"] == program_id
        assert kwargs["decision_at"] == evaluation_at
        return ProgramCampaignCreationResult(
            growth_program_id=program_id,
            campaign_id=program_campaign_id,
            operation_key=acceptance.PROGRAM_CAMPAIGN_OPERATION_KEY,
            batch_ordinal=1,
            parent_fingerprint=f"sha256:{'c' * 64}",
            request_fingerprint=f"sha256:{'d' * 64}",
            created=campaign_calls == 1,
        )

    program_run_calls = 0

    def fake_program_run(**kwargs):
        nonlocal program_run_calls
        program_run_calls += 1
        assert kwargs == {
            "organization_id": organization_id,
            "campaign_id": program_campaign_id,
            "timeout_seconds": 300,
        }
        return {
            "growth_program_id": str(program_id),
            "campaign_id": str(program_campaign_id),
            "team_run_id": str(team_run_id),
            "temporal_workflow_reused": True,
            "external_side_effect_count": 0,
        }

    ledger = Slice4LedgerEvidence(
        organization_id=organization_id,
        growth_program_id=program_id,
        source_experiment_id=experiment_id,
        source_campaign_id=source_campaign_id,
        program_campaign_id=program_campaign_id,
        team_run_id=team_run_id,
        program_status="RAMPING",
        activation_decision="KEEP_RAMPING",
        program_campaign_count=1,
        source_account_count=8,
        program_account_count=8,
        distinct_account_count=16,
        initial_delivery_count=6,
        followup_delivery_count=1,
        provider_receipt_count=7,
        program_memory_version=2,
        program_memory_ref=f"memory-record:{memory_id}:v2",
        program_memory_content_hash=f"sha256:{'e' * 64}",
        external_side_effect_count=0,
    )
    supervisor_workflow_id = (
        f"showra-growth-program-supervisor:{team_id}:epoch-1:program-{program_id}:v2"
    )
    child_workflow_id = (
        f"showra-growth-program-journey:{team_id}:epoch-1:campaign-{program_campaign_id}:v2"
    )
    supervisor = SimpleNamespace(
        workflow_id=supervisor_workflow_id,
        first_execution_run_id="program-supervisor-run-1",
        result_run_id="program-supervisor-run-2",
        child_workflow_id=child_workflow_id,
        child_workflow_run_id="program-temporal-run-v2",
        child_team_run_id=str(team_run_id),
        campaign_ref=f"autopilot-campaign:{program_campaign_id}:v1",
        start_receipt_hash=f"sha256:{'1' * 64}",
        completion_receipt_hash=f"sha256:{'2' * 64}",
        continuation_count=1,
        completed_snapshot=SimpleNamespace(
            continuation_count=1,
            reconciliation_pending=False,
            active_child_workflow_id=None,
        ),
        result=SimpleNamespace(
            final_status="STOPPED",
            completed_campaign_runs=1,
        ),
        external_side_effect_count=0,
    )
    replay_binding_ids: list[str] = []

    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    bootstrap_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        acceptance,
        "ensure_sintera_slice2_temporal_prerequisite",
        lambda **kwargs: bootstrap_calls.append(kwargs),
    )
    monkeypatch.setattr(
        acceptance,
        "run_postgresql_slice3_acceptance",
        lambda **kwargs: source_summary,
    )
    monkeypatch.setattr(
        acceptance,
        "_latest_evaluation_checkpoint",
        lambda value: evaluation_at,
    )
    monkeypatch.setattr(acceptance, "graduate_dry_run_experiment", fake_graduate)
    monkeypatch.setattr(
        acceptance,
        "_load_promoted_program",
        lambda **kwargs: program,
    )
    monkeypatch.setattr(
        acceptance,
        "create_dry_run_growth_program_campaign",
        fake_create_program_campaign,
    )
    monkeypatch.setattr(
        acceptance,
        "run_sintera_slice4_program_team_run",
        fake_program_run,
    )
    monkeypatch.setattr(
        acceptance,
        "_run_program_supervisor_v2",
        lambda **kwargs: supervisor,
    )
    monkeypatch.setattr(
        acceptance,
        "assert_slice4_program_ledger",
        lambda **kwargs: ledger,
    )
    monkeypatch.setattr(
        acceptance,
        "_program_v2_temporal_receipt",
        lambda **kwargs: {
            "workflow_id": child_workflow_id,
            "run_id": "program-temporal-run-v2",
        },
    )

    def fake_call_command(name, *, binding_id, no_color, stdout):
        assert name == "replay_growth_runtime_history"
        assert no_color is True
        replay_binding_ids.append(binding_id)
        stdout.write(
            "Growth runtime replay passed: bindings=1 histories=5 optional_missing=1 expired=0"
        )

    monkeypatch.setattr(acceptance, "call_command", fake_call_command)

    result = acceptance.run_postgresql_slice4_acceptance(
        organization_slug="sintera-slice4-formal",
        fixture_dir=Path("unused"),
        timeout_seconds=300,
    )

    assert bootstrap_calls == [
        {
            "organization_slug": "sintera-slice4-formal",
            "fixture_dir": Path("unused"),
            "timeout_seconds": 300,
        }
    ]
    assert result["accepted"] is True
    assert result["acceptance_result"] == "DRY_RUN_E2E_ACCEPTED"
    assert result["database"] == {"backend": "postgresql", "authoritative": True}
    assert result["graduation"]["decision"] == "PROMOTE"
    assert result["growth_program"]["status"] == "RAMPING"
    assert result["growth_program"]["activation_decision"] == "KEEP_RAMPING"
    assert result["campaigns"]["overall_count"] == 2
    assert result["campaigns"]["second_overall_campaign_completed"] is True
    assert result["program_memory"]["version"] == 2
    assert result["program_memory"]["active_version"] == "v2"
    assert result["program_supervisor"]["workflow_id"] == supervisor_workflow_id
    assert result["program_supervisor"]["continuation_count"] == 1
    assert result["program_supervisor"]["stopped"] is True
    assert {item["decision"] for item in result["graduation_branches"]} == {
        "PROMOTE",
        "ITERATE",
        "STOP",
        "INCONCLUSIVE",
        "REVIEW",
    }
    assert result["idempotency"] == {
        "graduation_reused": True,
        "program_campaign_reused": True,
        "program_team_run_workflow_reused": True,
        "program_supervisor_receipted": True,
        "ledger_unchanged": True,
    }
    assert result["replay"]["history_count"] == 5
    assert result["replay"]["program_journey_v2_required"] is True
    assert result["replay"]["program_supervisor_v2_required"] is True
    assert result["external_side_effect_count"] == 0
    assert "REAL_BUYER_DISCOVERY" in result["evidence_scope"]["does_not_prove"]
    assert "REAL_EMAIL_OR_CHANNEL_DELIVERY" in result["evidence_scope"]["does_not_prove"]
    assert graduation_calls == 2
    assert campaign_calls == 2
    assert program_run_calls == 2
    assert replay_binding_ids == [str(binding_id)]


def test_slice4_command_handle_emits_json_with_explicit_evidence_scope(monkeypatch) -> None:
    organization_id = uuid4()
    program_id = uuid4()
    campaign_id = uuid4()
    monkeypatch.setattr(
        acceptance,
        "run_postgresql_slice4_acceptance",
        lambda **kwargs: {
            "accepted": True,
            "acceptance_result": "DRY_RUN_E2E_ACCEPTED",
            "organization_id": str(organization_id),
            "growth_program": {"id": str(program_id), "status": "RAMPING"},
            "campaigns": {
                "program_campaign_id": str(campaign_id),
                "overall_count": 2,
            },
            "program_memory": {"version": 2},
            "external_side_effect_count": 0,
            "evidence_scope": {
                "does_not_prove": [
                    "REAL_BUYER_DISCOVERY",
                    "REAL_EMAIL_OR_CHANNEL_DELIVERY",
                ]
            },
        },
    )
    stdout = StringIO()

    call_command(
        "run_sintera_slice4_acceptance",
        organization_slug="json-smoke",
        fixture_dir="unused",
        timeout=300,
        stdout=stdout,
    )

    payload = json.loads(stdout.getvalue())
    assert payload["acceptance_result"] == "DRY_RUN_E2E_ACCEPTED"
    assert payload["growth_program"]["id"] == str(program_id)
    assert payload["campaigns"]["overall_count"] == 2
    assert payload["program_memory"]["version"] == 2
    assert payload["external_side_effect_count"] == 0
    assert payload["evidence_scope"]["does_not_prove"] == [
        "REAL_BUYER_DISCOVERY",
        "REAL_EMAIL_OR_CHANNEL_DELIVERY",
    ]
