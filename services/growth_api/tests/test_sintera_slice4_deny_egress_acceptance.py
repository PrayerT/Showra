from __future__ import annotations

import json
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError

from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import ExperimentGraduationResult
from experiments.program_campaign_services import ProgramCampaignCreationResult
from growth_runtime.management.commands import (
    run_sintera_slice4_deny_egress_acceptance as acceptance,
)
from growth_runtime.slice4_acceptance import Slice4LedgerEvidence


def test_slice4_deny_egress_refuses_non_sqlite_before_source_gate(monkeypatch) -> None:
    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    monkeypatch.setattr(
        acceptance,
        "_run_slice3_prerequisite",
        lambda **kwargs: pytest.fail("the source gate must not run on PostgreSQL"),
    )

    with pytest.raises(CommandError, match="SLICE4_DENY_EGRESS_DATABASE_INVALID"):
        acceptance.run_slice4_deny_egress_acceptance(
            organization_slug="wrong-database",
            timeout_seconds=300,
        )


def test_slice4_deny_egress_runs_second_campaign_memory_v2_and_replay(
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
        "external_side_effect_count": 0,
        "network": {
            "interface_names": ["lo"],
            "public_ipv4_connect_blocked": True,
        },
    }
    context = acceptance.DenyEgressSlice4Context(
        organization_id=organization_id,
        experiment_id=experiment_id,
        source_campaign_id=source_campaign_id,
        runtime_binding_id=binding_id,
        evaluation_at=evaluation_at,
    )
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
            "temporal_workflow_reused": program_run_calls == 2,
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
    replay_binding_ids: list[str] = []

    monkeypatch.setattr(acceptance.connection, "vendor", "sqlite")
    monkeypatch.setitem(acceptance.connection.settings_dict, "NAME", "/tmp/gate.sqlite3")
    monkeypatch.setattr(
        acceptance,
        "_run_slice3_prerequisite",
        lambda **kwargs: source_summary,
    )
    monkeypatch.setattr(acceptance, "_load_source_context", lambda **kwargs: context)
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
        "assert_slice4_program_ledger",
        lambda **kwargs: ledger,
    )
    monkeypatch.setattr(
        acceptance,
        "_program_temporal_receipt",
        lambda **kwargs: {
            "workflow_id": (
                f"showra-growth-program-journey:{team_id}:epoch-1:campaign-{program_campaign_id}:v2"
            ),
            "run_id": "program-temporal-run-v2",
        },
    )

    def fake_call_command(name, *, binding_id, history_retention_hours, stdout):
        assert name == "replay_growth_runtime_history"
        assert history_retention_hours == 24
        replay_binding_ids.append(binding_id)
        stdout.write(
            "Growth runtime replay passed: bindings=1 histories=3 optional_missing=1 expired=0"
        )

    monkeypatch.setattr(acceptance, "call_command", fake_call_command)

    result = acceptance.run_slice4_deny_egress_acceptance(
        organization_slug="sintera-slice4-deny-egress",
        timeout_seconds=300,
    )

    assert result["accepted"] is True
    assert result["acceptance_result"] == "SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED"
    assert result["database"] == {
        "backend": "sqlite",
        "ephemeral": True,
        "complementary_only": True,
        "does_not_replace_postgresql_acceptance": True,
    }
    assert result["network"] == source_summary["network"]
    assert result["graduation"]["decision"] == "PROMOTE"
    assert result["growth_program"]["status"] == "RAMPING"
    assert result["growth_program"]["activation_decision"] == "KEEP_RAMPING"
    assert result["campaigns"]["overall_count"] == 2
    assert result["campaigns"]["second_overall_campaign_completed"] is True
    assert result["program_memory"]["version"] == 2
    assert result["program_memory"]["active_version"] == "v2"
    assert result["replay"]["history_count"] == 3
    assert result["external_side_effect_count"] == 0
    assert (
        "POSTGRESQL_LOCKING_OR_TRANSACTION_SEMANTICS" in result["evidence_scope"]["does_not_prove"]
    )
    assert graduation_calls == 2
    assert campaign_calls == 2
    assert program_run_calls == 2
    assert replay_binding_ids == [str(binding_id)]


def test_slice4_deny_egress_command_emits_explicit_complementary_scope(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        acceptance,
        "run_slice4_deny_egress_acceptance",
        lambda **kwargs: {
            "accepted": True,
            "acceptance_result": "SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED",
            "database": {
                "backend": "sqlite",
                "complementary_only": True,
                "does_not_replace_postgresql_acceptance": True,
            },
            "campaigns": {"overall_count": 2},
            "program_memory": {"version": 2},
            "external_side_effect_count": 0,
        },
    )
    stdout = StringIO()

    call_command(
        "run_sintera_slice4_deny_egress_acceptance",
        organization_slug="json-smoke",
        timeout=300,
        stdout=stdout,
    )

    payload = json.loads(stdout.getvalue())
    assert payload["acceptance_result"] == "SLICE4_DENY_EGRESS_COMPLEMENTARY_ACCEPTED"
    assert payload["database"]["complementary_only"] is True
    assert payload["database"]["does_not_replace_postgresql_acceptance"] is True
    assert payload["campaigns"]["overall_count"] == 2
    assert payload["program_memory"]["version"] == 2
    assert payload["external_side_effect_count"] == 0


def test_slice4_deny_egress_container_assets_select_networkless_gate() -> None:
    service_root = Path(settings.BASE_DIR)
    repository_root = service_root.parent.parent
    wrapper = (repository_root / "scripts" / "growth" / "verify-slice4-deny-egress.sh").read_text()
    entrypoint = (service_root / "docker" / "deny-egress" / "entrypoint.sh").read_text()

    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
    ):
        assert flag in wrapper
    assert "GROWTH_DENY_EGRESS_ACCEPTANCE_SLICE=slice4" in wrapper
    assert "--mount" not in wrapper
    assert "docker.sock" not in wrapper
    assert "run_sintera_slice3_deny_egress_acceptance" in entrypoint
    assert "run_sintera_slice4_deny_egress_acceptance" in entrypoint
