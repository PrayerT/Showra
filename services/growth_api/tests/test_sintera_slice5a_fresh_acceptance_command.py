from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from django.core.management.base import CommandError

from growth_runtime.management.commands import (
    run_sintera_slice5a_fresh_acceptance as acceptance,
)
from growth_runtime.slice5a_acceptance import Slice5AAcceptanceAssertionError


def _slice4_summary(*, organization_id) -> dict[str, object]:
    team_id = uuid4()
    binding_id = uuid4()
    experiment_id = uuid4()
    source_campaign_id = uuid4()
    decision_id = uuid4()
    program_id = uuid4()
    program_campaign_id = uuid4()
    memory_id = uuid4()
    return {
        "accepted": True,
        "organization_id": str(organization_id),
        "team_id": str(team_id),
        "runtime_binding_id": str(binding_id),
        "source_experiment_id": str(experiment_id),
        "source_campaign_id": str(source_campaign_id),
        "graduation": {
            "decision_id": str(decision_id),
            "decision": "PROMOTE",
            "growth_program_id": str(program_id),
        },
        "growth_program": {"id": str(program_id), "status": "RAMPING"},
        "campaigns": {
            "source_campaign_id": str(source_campaign_id),
            "program_campaign_id": str(program_campaign_id),
            "overall_count": 2,
        },
        "program_ledger": {"delivery_attempt_count": 14},
        "program_memory": {
            "version": 2,
            "ref": f"memory-record:{memory_id}:v2",
            "content_hash": f"sha256:{'a' * 64}",
        },
        "idempotency": {"ledger_unchanged": True},
        "replay": {"history_count": 5},
        "external_side_effect_count": 0,
    }


def _ledger_document(*, organization_id, active_binding_id) -> dict[str, object]:
    return {
        "organization_id": str(organization_id),
        "counts": {"portfolio_read_models": 50, "delivery_attempts": 14},
        "tables": {
            "runtime_bindings": [
                {
                    "id": str(uuid4()),
                    "temporal_namespace": "slice5a-test-namespace",
                    "task_queue": "showra-growth-portfolio-offline-replay-v1",
                    "activation_epoch": 1,
                },
                {
                    "id": str(active_binding_id),
                    "temporal_namespace": "slice5a-test-namespace",
                    "task_queue": "showra-growth-portfolio-offline-replay-v1",
                    "activation_epoch": 2,
                },
            ]
        },
        "external_side_effect_count": 0,
    }


@pytest.mark.django_db
def test_fresh_acceptance_runs_top_level_twice_and_compares_canonical_ledger(
    monkeypatch,
) -> None:
    organization_id = uuid4()
    summary = _slice4_summary(organization_id=organization_id)
    document = _ledger_document(
        organization_id=organization_id,
        active_binding_id=summary["runtime_binding_id"],
    )
    calls: list[dict[str, object]] = []
    monkeypatch.setenv(acceptance.WORKER_BUILD_ID_ENV, "company-worker-test-v1")
    monkeypatch.setenv(acceptance.DATABASE_CREATED_ENV, "1")
    monkeypatch.setenv(acceptance.MODE_ISOLATION_ENV, "1")
    monkeypatch.setenv(acceptance.DENY_EGRESS_ENV, "1")
    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    monkeypatch.setitem(acceptance.connection.settings_dict, "NAME", "slice5a_test")

    def fake_slice4(**kwargs):
        calls.append(kwargs)
        return summary

    monkeypatch.setattr(acceptance, "run_postgresql_slice4_acceptance", fake_slice4)
    monkeypatch.setattr(
        acceptance,
        "assert_slice5a_ledger",
        lambda **kwargs: (document, f"sha256:{'b' * 64}"),
    )
    monkeypatch.setattr(
        acceptance,
        "_fixture_hashes",
        lambda fixture_dir: {
            "manifest": "manifest-hash",
            "overrides": "overrides-hash",
            "catalog": "catalog-hash",
            "oracle": "oracle-hash",
        },
    )
    monkeypatch.setattr(acceptance, "_migration_leaves", lambda: ["teams.0001_initial"])

    result = acceptance.run_postgresql_slice5a_fresh_acceptance(
        organization_slug="slice5a-test",
        fixture_dir=Path("fixture"),
        timeout_seconds=300,
    )

    assert calls == [
        {
            "organization_slug": "slice5a-test",
            "fixture_dir": Path("fixture"),
            "timeout_seconds": 300,
        },
        {
            "organization_slug": "slice5a-test",
            "fixture_dir": Path("fixture"),
            "timeout_seconds": 300,
        },
    ]
    assert result["acceptance_result"] == acceptance.ACCEPTANCE_RESULT
    assert result["database"] == {
        "backend": "postgresql",
        "name": "slice5a_test",
        "authoritative": True,
        "created_by_this_lifecycle": True,
        "resumed_existing_database": False,
    }
    assert result["temporal"]["top_level_run_count"] == 2
    assert result["temporal"]["worker_build_id"] == "company-worker-test-v1"
    assert result["canonical_ledger"]["unchanged_on_top_level_replay"] is True
    assert result["external_side_effect_count"] == 0


@pytest.mark.django_db
def test_fresh_acceptance_rejects_canonical_ledger_drift(monkeypatch) -> None:
    organization_id = uuid4()
    summary = _slice4_summary(organization_id=organization_id)
    document = _ledger_document(
        organization_id=organization_id,
        active_binding_id=summary["runtime_binding_id"],
    )
    second_document = document | {"drift": True}
    ledgers = iter(
        (
            (document, f"sha256:{'b' * 64}"),
            (second_document, f"sha256:{'c' * 64}"),
        )
    )
    monkeypatch.setenv(acceptance.WORKER_BUILD_ID_ENV, "company-worker-test-v1")
    monkeypatch.setenv(acceptance.DATABASE_CREATED_ENV, "1")
    monkeypatch.setenv(acceptance.MODE_ISOLATION_ENV, "1")
    monkeypatch.setenv(acceptance.DENY_EGRESS_ENV, "1")
    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    monkeypatch.setattr(
        acceptance,
        "run_postgresql_slice4_acceptance",
        lambda **kwargs: summary,
    )
    monkeypatch.setattr(acceptance, "assert_slice5a_ledger", lambda **kwargs: next(ledgers))

    with pytest.raises(
        Slice5AAcceptanceAssertionError,
        match="SLICE5A_CANONICAL_LEDGER_DRIFTED",
    ):
        acceptance.run_postgresql_slice5a_fresh_acceptance(
            organization_slug="slice5a-drift",
            fixture_dir=Path("fixture"),
            timeout_seconds=300,
        )


def test_fresh_acceptance_requires_postgresql_and_sealed_worker_identity(
    monkeypatch,
) -> None:
    monkeypatch.setattr(acceptance.connection, "vendor", "sqlite")
    with pytest.raises(CommandError, match="POSTGRESQL_REQUIRED"):
        acceptance.run_postgresql_slice5a_fresh_acceptance(
            organization_slug="slice5a-sqlite",
            fixture_dir=Path("fixture"),
            timeout_seconds=300,
        )

    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    monkeypatch.delenv(acceptance.WORKER_BUILD_ID_ENV, raising=False)
    with pytest.raises(
        Slice5AAcceptanceAssertionError,
        match="SLICE5A_WORKER_BUILD_ID_REQUIRED",
    ):
        acceptance.run_postgresql_slice5a_fresh_acceptance(
            organization_slug="slice5a-unsealed",
            fixture_dir=Path("fixture"),
            timeout_seconds=300,
        )
