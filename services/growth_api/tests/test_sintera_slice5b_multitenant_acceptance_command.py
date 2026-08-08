from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from django.core.management.base import CommandError

from growth_runtime.management.commands import (
    run_sintera_slice5b_multitenant_acceptance as acceptance,
)
from growth_runtime.slice5b_acceptance import (
    Slice5BAcceptanceAssertionError,
    TenantCycleResult,
    assert_concurrent_cycle_overlap,
    assert_replay_unchanged,
)


def _summary(*, identity: str = "stable") -> dict[str, object]:
    return {
        "organization_id": f"organization-{identity}",
        "team_id": f"team-{identity}",
        "runtime_binding_id": f"binding-{identity}",
        "source_experiment_id": f"experiment-{identity}",
        "source_campaign_id": f"campaign-{identity}",
        "graduation": {"decision": "PROMOTE"},
        "growth_program": {"id": f"program-{identity}"},
        "campaigns": {"program_campaign_id": f"program-campaign-{identity}"},
        "program_ledger": {"delivery_attempt_count": 14},
        "program_memory": {"version": 2},
        "idempotency": {"ledger_unchanged": True},
        "external_side_effect_count": 0,
    }


def _set_sealed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        acceptance.WORKER_BUILD_ID_ENV: "slice5b-worker-build-v1",
        acceptance.DATABASE_CREATED_ENV: "1",
        acceptance.MODE_ISOLATION_ENV: "1",
        acceptance.DENY_EGRESS_ENV: "1",
        acceptance.SHARED_WORKER_VERIFIED_ENV: "1",
        acceptance.RUN_ID_ENV: "slice5b-unit-test",
        acceptance.ATTEMPT_NUMBER_ENV: "1",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_sealed_environment_requires_shared_worker_and_positive_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_sealed_environment(monkeypatch)

    assert acceptance._sealed_environment() == (
        "slice5b-worker-build-v1",
        True,
        "slice5b-unit-test",
        1,
    )

    monkeypatch.delenv(acceptance.SHARED_WORKER_VERIFIED_ENV)
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_SHARED_WORKER_REQUIRED",
    ):
        acceptance._sealed_environment()

    _set_sealed_environment(monkeypatch)
    monkeypatch.setenv(acceptance.ATTEMPT_NUMBER_ENV, "0")
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_ATTEMPT_NUMBER_INVALID",
    ):
        acceptance._sealed_environment()


@pytest.mark.parametrize(
    ("initial_count", "expected"),
    [
        (0, "NEW_BUSINESS_LINEAGE"),
        (1, "RESUME_PARTIAL_BUSINESS_LINEAGE"),
        (3, "REPLAY_EXISTING_LINEAGE"),
    ],
)
def test_cycle_one_semantics_distinguishes_fresh_partial_and_replay(
    initial_count: int,
    expected: str,
) -> None:
    assert (
        acceptance._cycle_one_execution_semantics(
            initial_tenant_organization_count=initial_count,
            tenant_count=3,
        )
        == expected
    )


def test_persisted_phase_intervals_must_overlap_for_every_tenant() -> None:
    organizations = {UUID(int=index) for index in range(1, 4)}
    origin = datetime(2026, 8, 6, 9, tzinfo=UTC)
    rows = [
        {
            "id": UUID(int=100 + index),
            "organization_id": organization_id,
            "child_workflow_id": f"showra-growth-journey:tenant-{index}",
            "status": acceptance.TeamRunStatus.COMPLETED,
            "started_at": origin + timedelta(seconds=index),
            "completed_at": origin + timedelta(seconds=10 + index),
        }
        for index, organization_id in enumerate(sorted(organizations, key=str), start=1)
    ]

    evidence = acceptance._assert_phase_interval_overlap(
        phase_name="SOURCE_EXPERIMENT_JOURNEY",
        workflow_prefix=acceptance.SOURCE_JOURNEY_WORKFLOW_PREFIX,
        rows=rows,
        organization_ids=organizations,
    )

    assert evidence["persisted_team_run_count"] == 3
    assert evidence["all_tenant_intervals_overlapped"] is True
    assert evidence["overlap_seconds"] == 8.0

    rows[2] = {
        **rows[2],
        "started_at": origin + timedelta(seconds=12),
        "completed_at": origin + timedelta(seconds=20),
    }
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_DURABLE_BUSINESS_CONCURRENCY_NOT_OBSERVED",
    ):
        acceptance._assert_phase_interval_overlap(
            phase_name="SOURCE_EXPERIMENT_JOURNEY",
            workflow_prefix=acceptance.SOURCE_JOURNEY_WORKFLOW_PREFIX,
            rows=rows,
            organization_ids=organizations,
        )


def test_identity_cardinalities_require_150_products_snapshots_and_12_workflows() -> None:
    organizations = {UUID(int=index) for index in range(1, 4)}
    manifest_rows: list[tuple[UUID, UUID, UUID]] = []
    team_run_rows: list[tuple[UUID, str]] = []
    for tenant_index, organization_id in enumerate(
        sorted(organizations, key=str),
        start=1,
    ):
        for product_index in range(acceptance.PRODUCTS_PER_TENANT):
            identity = tenant_index * 1_000 + product_index
            manifest_rows.append((organization_id, UUID(int=identity), UUID(int=10_000 + identity)))
        for run_index in range(acceptance.TEAM_RUNS_PER_TENANT):
            team_run_rows.append((organization_id, f"workflow-{tenant_index}-{run_index}"))

    evidence = acceptance._assert_identity_cardinalities(
        organization_ids=organizations,
        manifest_identity_rows=manifest_rows,
        team_run_identity_rows=team_run_rows,
    )

    assert evidence["catalog_product_id_distinct_count"] == 150
    assert evidence["catalog_snapshot_id_distinct_count"] == 150
    assert evidence["team_run_workflow_id_distinct_count"] == 12

    manifest_rows[-1] = (
        manifest_rows[-1][0],
        manifest_rows[0][1],
        manifest_rows[-1][2],
    )
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_MANIFEST_IDENTITY_ALIASED",
    ):
        acceptance._assert_identity_cardinalities(
            organization_ids=organizations,
            manifest_identity_rows=manifest_rows,
            team_run_identity_rows=team_run_rows,
        )


def test_organization_identity_alias_fails_before_database_queries() -> None:
    prepared = tuple({"organization_slug": f"tenant-{index}"} for index in range(3))

    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_ORGANIZATION_IDENTITY_ALIASED",
    ):
        acceptance._assert_tenant_identity_isolation(
            prepared=prepared,
            organization_ids={UUID(int=1), UUID(int=2)},
        )


def test_fixture_derivation_records_base_hashes_and_disjoint_manifest_ids(
    tmp_path: Path,
) -> None:
    base_fixture_dir = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"

    prepared, base_hashes = acceptance._prepare_tenant_fixtures(
        base_fixture_dir=base_fixture_dir,
        fixture_root=tmp_path,
        run_id="slice5b-fixture-test",
        tenant_count=1,
    )

    assert acceptance.FIXTURE_TRANSFORM_VERSION == "sintera-fixture-variant/v1"
    assert set(base_hashes) == {"manifest", "overrides", "catalog", "oracle"}
    assert all(value.startswith("sha256:") for value in base_hashes.values())
    assert len(prepared[0]["catalog_product_ids"]) == 50
    assert len(prepared[0]["catalog_snapshot_ids"]) == 50
    assert prepared[0]["fixture_hashes"]["manifest"] != base_hashes["manifest"]


def test_concurrent_cycle_requires_all_tenants_to_overlap() -> None:
    results = (
        TenantCycleResult(1, "tenant-1", _summary(), 1_000, 9_000),
        TenantCycleResult(2, "tenant-2", _summary(), 2_000, 8_000),
        TenantCycleResult(3, "tenant-3", _summary(), 3_000, 7_000),
    )

    evidence = assert_concurrent_cycle_overlap(results)

    assert evidence["all_tenants_overlapped"] is True
    assert evidence["completion_order"] == ["tenant-3", "tenant-2", "tenant-1"]
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_CONCURRENCY_NOT_OBSERVED",
    ):
        assert_concurrent_cycle_overlap(
            (
                TenantCycleResult(1, "tenant-1", _summary(), 1_000, 2_000),
                TenantCycleResult(2, "tenant-2", _summary(), 3_000, 4_000),
            )
        )


def test_replay_comparison_rejects_summary_ledger_and_side_effect_drift() -> None:
    summary = _summary()
    document = {"counts": {"portfolio_read_models": 50}, "external_side_effect_count": 0}

    summary_hash, ledger_hash = assert_replay_unchanged(
        first_summary=summary,
        second_summary=summary,
        first_document=document,
        second_document=document,
        first_fingerprint="sha256:ledger",
        second_fingerprint="sha256:ledger",
    )

    assert summary_hash.startswith("sha256:")
    assert ledger_hash == "sha256:ledger"
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_TOP_LEVEL_REPLAY_DRIFTED",
    ):
        assert_replay_unchanged(
            first_summary=summary,
            second_summary=_summary(identity="changed"),
            first_document=document,
            second_document=document,
            first_fingerprint="sha256:ledger",
            second_fingerprint="sha256:ledger",
        )
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_CANONICAL_LEDGER_DRIFTED",
    ):
        assert_replay_unchanged(
            first_summary=summary,
            second_summary=summary,
            first_document=document,
            second_document=document | {"drift": True},
            first_fingerprint="sha256:ledger",
            second_fingerprint="sha256:changed",
        )


def test_formal_command_requires_postgresql_and_exact_topology(monkeypatch) -> None:
    monkeypatch.setattr(acceptance.connection, "vendor", "sqlite")
    with pytest.raises(CommandError, match="POSTGRESQL_REQUIRED"):
        acceptance.run_postgresql_slice5b_multitenant_acceptance(
            tenant_count=3,
            cycles=2,
            fixture_root=Path("fixtures"),
            timeout_seconds=300,
        )

    monkeypatch.setattr(acceptance.connection, "vendor", "postgresql")
    with pytest.raises(
        Slice5BAcceptanceAssertionError,
        match="SLICE5B_TOPOLOGY_INVALID",
    ):
        acceptance.run_postgresql_slice5b_multitenant_acceptance(
            tenant_count=2,
            cycles=2,
            fixture_root=Path("fixtures"),
            timeout_seconds=300,
        )
