from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connection
from django.db.migrations.loader import MigrationLoader

from growth_runtime.management.commands.run_sintera_slice4_acceptance import (
    run_postgresql_slice4_acceptance,
)
from growth_runtime.slice5a_acceptance import assert_slice5a_ledger
from growth_runtime.slice5b_acceptance import (
    Slice5BAcceptanceAssertionError,
    TenantCycleResult,
    assert_concurrent_cycle_overlap,
    assert_replay_unchanged,
    fail,
)
from organizations.models import Organization
from portfolio.contracts import canonical_sha256
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    load_sintera_slice2_fixture,
)
from portfolio.models import (
    CatalogOrganizationLink,
    ScenarioManifestItem,
    SimulationScenario,
)
from portfolio.scan_services import (
    SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS,
    SINTERA_JOURNEY_TIMELINE_REF,
)
from portfolio.sintera_fixture_variant import (
    SinteraFixtureVariantError,
    rebase_sintera_slice2_fixture,
    write_sintera_slice2_fixture,
)
from team_runtime.models import TeamRun, TeamRunStatus

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.sintera-slice5b-multitenant-acceptance.v2"
ACCEPTANCE_RESULT = "SLICE5B_MULTITENANT_DRY_RUN_ACCEPTED"
WORKER_BUILD_ID_ENV = "GROWTH_SLICE5B_WORKER_BUILD_ID"
DATABASE_CREATED_ENV = "GROWTH_SLICE5B_DATABASE_CREATED"
MODE_ISOLATION_ENV = "GROWTH_SLICE5B_MODE_ISOLATION_VERIFIED"
DENY_EGRESS_ENV = "GROWTH_SLICE5B_DENY_EGRESS_VERIFIED"
SHARED_WORKER_VERIFIED_ENV = "GROWTH_SLICE5B_SHARED_WORKER_VERIFIED"
ATTEMPT_NUMBER_ENV = "GROWTH_SLICE5B_ATTEMPT_NUMBER"
RUN_ID_ENV = "GROWTH_SLICE5B_RUN_ID"
FIXTURE_TRANSFORM_VERSION = "sintera-fixture-variant/v1"
PRODUCTS_PER_TENANT = 50
TEAM_RUNS_PER_TENANT = 4
SOURCE_JOURNEY_WORKFLOW_PREFIX = "showra-growth-journey:"
PROGRAM_JOURNEY_WORKFLOW_PREFIX = "showra-growth-program-journey:"
_RUN_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{2,31}$")
_ATTEMPT_NUMBER_PATTERN = re.compile(r"^[1-9][0-9]*$")


def _sealed_environment() -> tuple[str, bool, str, int]:
    worker_build_id = os.environ.get(WORKER_BUILD_ID_ENV, "").strip()
    if not worker_build_id:
        fail(
            "SLICE5B_WORKER_BUILD_ID_REQUIRED",
            f"sealed lifecycle must provide {WORKER_BUILD_ID_ENV}",
        )
    database_created = os.environ.get(DATABASE_CREATED_ENV, "").strip()
    if database_created not in {"0", "1"}:
        fail(
            "SLICE5B_DATABASE_PROVENANCE_REQUIRED",
            f"sealed lifecycle must provide {DATABASE_CREATED_ENV}=0 or 1",
        )
    for environment_name, reason_code in (
        (MODE_ISOLATION_ENV, "SLICE5B_MODE_ISOLATION_REQUIRED"),
        (DENY_EGRESS_ENV, "SLICE5B_DENY_EGRESS_REQUIRED"),
        (SHARED_WORKER_VERIFIED_ENV, "SLICE5B_SHARED_WORKER_REQUIRED"),
    ):
        if os.environ.get(environment_name, "").strip() != "1":
            fail(
                reason_code,
                f"sealed lifecycle must successfully set {environment_name}=1",
            )
    run_id = os.environ.get(RUN_ID_ENV, "").strip()
    if _RUN_ID_PATTERN.fullmatch(run_id) is None:
        fail(
            "SLICE5B_RUN_ID_INVALID",
            f"sealed lifecycle must provide a valid {RUN_ID_ENV}",
        )
    attempt_number_value = os.environ.get(ATTEMPT_NUMBER_ENV, "").strip()
    if _ATTEMPT_NUMBER_PATTERN.fullmatch(attempt_number_value) is None:
        fail(
            "SLICE5B_ATTEMPT_NUMBER_INVALID",
            f"sealed lifecycle must provide a positive integer {ATTEMPT_NUMBER_ENV}",
        )
    return worker_build_id, database_created == "1", run_id, int(attempt_number_value)


def _tenant_slug(*, run_id: str, tenant_index: int) -> str:
    return f"sintera-slice5b-{run_id}-t{tenant_index:02d}"


def _fixture_document_hashes(fixture: Any) -> dict[str, str]:
    return {
        "manifest": fixture.manifest.content_hash,
        "overrides": canonical_sha256(fixture.overrides.model_dump(mode="json")),
        "catalog": fixture.catalog.content_hash,
        "oracle": str(fixture.oracle["content_hash"]),
    }


def _prepare_tenant_fixtures(
    *,
    base_fixture_dir: Path,
    fixture_root: Path,
    run_id: str,
    tenant_count: int,
) -> tuple[tuple[dict[str, Any], ...], dict[str, str]]:
    base = load_sintera_slice2_fixture(base_fixture_dir)
    base_fixture_hashes = _fixture_document_hashes(base)
    prepared: list[dict[str, Any]] = []
    for tenant_index in range(1, tenant_count + 1):
        slug = _tenant_slug(run_id=run_id, tenant_index=tenant_index)
        variant = rebase_sintera_slice2_fixture(base, slug)
        output_dir = fixture_root / slug
        write_sintera_slice2_fixture(variant, output_dir)
        prepared.append(
            {
                "tenant_index": tenant_index,
                "organization_slug": slug,
                "fixture_dir": output_dir,
                "catalog_organization_id": variant.manifest.catalog_organization_id,
                "scenario_id": variant.manifest.scenario_id,
                "catalog_product_ids": frozenset(
                    UUID(item.catalog_product_id) for item in variant.manifest.products
                ),
                "catalog_snapshot_ids": frozenset(
                    UUID(item.catalog_snapshot_id) for item in variant.manifest.products
                ),
                "fixture_hashes": _fixture_document_hashes(variant),
            }
        )
    return tuple(prepared), base_fixture_hashes


def _run_tenant(
    *,
    tenant_index: int,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> TenantCycleResult:
    close_old_connections()
    started_ns = time.monotonic_ns()
    try:
        summary = run_postgresql_slice4_acceptance(
            organization_slug=organization_slug,
            fixture_dir=fixture_dir,
            timeout_seconds=timeout_seconds,
        )
    finally:
        completed_ns = time.monotonic_ns()
        close_old_connections()
    return TenantCycleResult(
        tenant_index=tenant_index,
        organization_slug=organization_slug,
        summary=summary,
        started_ns=started_ns,
        completed_ns=completed_ns,
    )


def _run_cycle(
    *,
    prepared: tuple[dict[str, Any], ...],
    timeout_seconds: int,
    reverse: bool,
) -> tuple[TenantCycleResult, ...]:
    ordered = tuple(reversed(prepared)) if reverse else prepared
    futures: dict[Future[TenantCycleResult], str] = {}
    failures: list[tuple[str, BaseException]] = []
    results: list[TenantCycleResult] = []
    with ThreadPoolExecutor(
        max_workers=len(ordered),
        thread_name_prefix="growth-slice5b-tenant",
    ) as executor:
        for tenant in ordered:
            future = executor.submit(
                _run_tenant,
                tenant_index=tenant["tenant_index"],
                organization_slug=tenant["organization_slug"],
                fixture_dir=tenant["fixture_dir"],
                timeout_seconds=timeout_seconds,
            )
            futures[future] = tenant["organization_slug"]
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except BaseException as exc:  # retain every tenant's durable failure evidence
                failures.append((futures[future], exc))
    if failures:
        details = "; ".join(f"{slug}: {error}" for slug, error in failures)
        fail("SLICE5B_TENANT_EXECUTION_FAILED", details)
    return tuple(sorted(results, key=lambda item: item.tenant_index))


def _migration_leaves() -> list[str]:
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    return [f"{app}.{name}" for app, name in sorted(loader.graph.leaf_nodes())]


def _assert_fresh_or_resumable_database(*, expected_slugs: set[str], database_created: bool) -> int:
    existing_slugs = set(Organization.objects.values_list("slug", flat=True))
    if database_created and existing_slugs:
        fail(
            "SLICE5B_FRESH_DATABASE_NOT_EMPTY",
            "newly created acceptance database already contains Organizations",
        )
    if not database_created and not existing_slugs.issubset(expected_slugs):
        fail(
            "SLICE5B_RESUME_DATABASE_CONTAMINATED",
            "resumed acceptance database contains an unrelated Organization",
        )
    return len(existing_slugs)


def _cycle_one_execution_semantics(
    *, initial_tenant_organization_count: int, tenant_count: int
) -> str:
    if initial_tenant_organization_count == 0:
        return "NEW_BUSINESS_LINEAGE"
    if initial_tenant_organization_count == tenant_count:
        return "REPLAY_EXISTING_LINEAGE"
    return "RESUME_PARTIAL_BUSINESS_LINEAGE"


def _assert_identity_cardinalities(
    *,
    organization_ids: set[UUID],
    manifest_identity_rows: list[tuple[UUID, UUID, UUID]],
    team_run_identity_rows: list[tuple[UUID, str]],
) -> dict[str, Any]:
    expected_manifest_count = len(organization_ids) * PRODUCTS_PER_TENANT
    manifest_counts = Counter(row[0] for row in manifest_identity_rows)
    product_ids = [row[1] for row in manifest_identity_rows]
    snapshot_ids = [row[2] for row in manifest_identity_rows]
    if (
        len(manifest_identity_rows) != expected_manifest_count
        or set(manifest_counts) != organization_ids
        or set(manifest_counts.values()) != {PRODUCTS_PER_TENANT}
        or len(set(product_ids)) != expected_manifest_count
        or len(set(snapshot_ids)) != expected_manifest_count
    ):
        fail(
            "SLICE5B_MANIFEST_IDENTITY_ALIASED",
            "each tenant must persist 50 globally disjoint Catalog product and snapshot IDs",
        )

    expected_team_run_count = len(organization_ids) * TEAM_RUNS_PER_TENANT
    team_run_counts = Counter(row[0] for row in team_run_identity_rows)
    workflow_ids = [row[1] for row in team_run_identity_rows]
    if (
        len(team_run_identity_rows) != expected_team_run_count
        or set(team_run_counts) != organization_ids
        or set(team_run_counts.values()) != {TEAM_RUNS_PER_TENANT}
        or len(set(workflow_ids)) != expected_team_run_count
        or any(not workflow_id for workflow_id in workflow_ids)
    ):
        fail(
            "SLICE5B_TEAM_RUN_IDENTITY_ALIASED",
            "each tenant must persist four globally disjoint TeamRun workflow IDs",
        )
    return {
        "catalog_product_id_count": len(product_ids),
        "catalog_product_id_distinct_count": len(set(product_ids)),
        "catalog_snapshot_id_count": len(snapshot_ids),
        "catalog_snapshot_id_distinct_count": len(set(snapshot_ids)),
        "team_run_workflow_id_count": len(workflow_ids),
        "team_run_workflow_id_distinct_count": len(set(workflow_ids)),
        "per_tenant_catalog_product_count": PRODUCTS_PER_TENANT,
        "per_tenant_team_run_count": TEAM_RUNS_PER_TENANT,
    }


def _assert_phase_interval_overlap(
    *,
    phase_name: str,
    workflow_prefix: str,
    rows: list[dict[str, Any]],
    organization_ids: set[UUID],
) -> dict[str, Any]:
    if (
        len(rows) != len(organization_ids)
        or {row["organization_id"] for row in rows} != organization_ids
        or len({row["id"] for row in rows}) != len(organization_ids)
        or len({row["child_workflow_id"] for row in rows}) != len(organization_ids)
    ):
        fail(
            "SLICE5B_DURABLE_PHASE_CARDINALITY_INVALID",
            f"{phase_name} must have exactly one persisted TeamRun per tenant",
        )
    for row in rows:
        started_at = row["started_at"]
        completed_at = row["completed_at"]
        if (
            row["status"] != TeamRunStatus.COMPLETED
            or not str(row["child_workflow_id"]).startswith(workflow_prefix)
            or not isinstance(started_at, datetime)
            or not isinstance(completed_at, datetime)
            or started_at >= completed_at
        ):
            fail(
                "SLICE5B_DURABLE_PHASE_INTERVAL_INVALID",
                f"{phase_name} has an incomplete or malformed persisted TeamRun interval",
            )
    latest_start = max(row["started_at"] for row in rows)
    earliest_completion = min(row["completed_at"] for row in rows)
    if latest_start >= earliest_completion:
        fail(
            "SLICE5B_DURABLE_BUSINESS_CONCURRENCY_NOT_OBSERVED",
            f"persisted {phase_name} TeamRun intervals did not overlap across all tenants",
        )
    intervals = [
        {
            "organization_id": str(row["organization_id"]),
            "team_run_id": str(row["id"]),
            "workflow_id": row["child_workflow_id"],
            "started_at": row["started_at"].isoformat(),
            "completed_at": row["completed_at"].isoformat(),
        }
        for row in sorted(rows, key=lambda item: str(item["organization_id"]))
    ]
    return {
        "phase": phase_name,
        "persisted_team_run_count": len(rows),
        "all_tenant_intervals_overlapped": True,
        "overlap_seconds": round((earliest_completion - latest_start).total_seconds(), 6),
        "intervals": intervals,
    }


def _assert_durable_business_phase_overlap(*, organization_ids: set[UUID]) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    for key, phase_name, workflow_prefix in (
        (
            "source_experiment_journey",
            "SOURCE_EXPERIMENT_JOURNEY",
            SOURCE_JOURNEY_WORKFLOW_PREFIX,
        ),
        (
            "growth_program_journey",
            "GROWTH_PROGRAM_JOURNEY",
            PROGRAM_JOURNEY_WORKFLOW_PREFIX,
        ),
    ):
        rows = list(
            TeamRun.objects.filter(
                organization_id__in=organization_ids,
                child_workflow_id__startswith=workflow_prefix,
            )
            .order_by("organization_id")
            .values(
                "id",
                "organization_id",
                "child_workflow_id",
                "status",
                "started_at",
                "completed_at",
            )
        )
        evidence[key] = _assert_phase_interval_overlap(
            phase_name=phase_name,
            workflow_prefix=workflow_prefix,
            rows=rows,
            organization_ids=organization_ids,
        )
    return evidence


def _scenario_evidence(*, tenant: dict[str, Any], organization_id: UUID) -> dict[str, Any]:
    try:
        scenario = SimulationScenario.objects.get(
            id=UUID(str(tenant["scenario_id"])),
            organization_id=organization_id,
        )
    except SimulationScenario.DoesNotExist:
        fail(
            "SLICE5B_SCENARIO_LINEAGE_MISSING",
            "tenant Scenario was not persisted under its expected organization",
        )
    if (
        scenario.portfolio_manifest_hash != tenant["fixture_hashes"]["manifest"]
        or scenario.provider_fixture_versions != SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS
        or scenario.event_timeline_ref != SINTERA_JOURNEY_TIMELINE_REF
        or not scenario.content_hash.startswith("sha256:")
    ):
        fail(
            "SLICE5B_SCENARIO_LINEAGE_DRIFTED",
            "persisted Scenario hash or downstream Provider timeline drifted from the fixture",
        )
    return {
        "scenario_id": str(scenario.id),
        "scenario_version": scenario.version,
        "scenario_content_hash": scenario.content_hash,
        "portfolio_manifest_hash": scenario.portfolio_manifest_hash,
        "provider_fixture_versions": scenario.provider_fixture_versions,
        "event_timeline_ref": scenario.event_timeline_ref,
    }


def _assert_tenant_identity_isolation(
    *, prepared: tuple[dict[str, Any], ...], organization_ids: set[UUID]
) -> dict[str, Any]:
    if len(organization_ids) != len(prepared):
        fail(
            "SLICE5B_ORGANIZATION_IDENTITY_ALIASED",
            "the tenant results did not contain one distinct Organization ID per tenant",
        )
    organizations_by_slug = dict(
        Organization.objects.filter(
            slug__in=[tenant["organization_slug"] for tenant in prepared]
        ).values_list("slug", "id")
    )
    if (
        set(organizations_by_slug) != {tenant["organization_slug"] for tenant in prepared}
        or set(organizations_by_slug.values()) != organization_ids
    ):
        fail(
            "SLICE5B_ORGANIZATION_IDENTITY_DRIFTED",
            "persisted tenant slugs did not resolve to the completed Organization IDs",
        )

    catalog_rows = list(
        CatalogOrganizationLink.objects.filter(organization_id__in=organization_ids)
        .order_by("organization_id")
        .values_list("organization_id", "catalog_organization_id")
    )
    scenario_rows = list(
        SimulationScenario.objects.filter(organization_id__in=organization_ids)
        .order_by("organization_id")
        .values_list("organization_id", "id")
    )
    expected_catalog_ids = {UUID(str(tenant["catalog_organization_id"])) for tenant in prepared}
    expected_scenario_ids = {UUID(str(tenant["scenario_id"])) for tenant in prepared}
    if (
        len(catalog_rows) != len(prepared)
        or {row[1] for row in catalog_rows} != expected_catalog_ids
        or len({row[1] for row in catalog_rows}) != len(prepared)
        or len(scenario_rows) != len(prepared)
        or {row[1] for row in scenario_rows} != expected_scenario_ids
        or len({row[1] for row in scenario_rows}) != len(prepared)
    ):
        fail(
            "SLICE5B_TENANT_IDENTITY_ALIASED",
            "Catalog organization or Scenario identity crossed a tenant boundary",
        )
    for tenant in prepared:
        organization_id = organizations_by_slug[tenant["organization_slug"]]
        expected_catalog_id = UUID(str(tenant["catalog_organization_id"]))
        expected_scenario_id = UUID(str(tenant["scenario_id"]))
        if (organization_id, expected_catalog_id) not in catalog_rows or (
            organization_id,
            expected_scenario_id,
        ) not in scenario_rows:
            fail(
                "SLICE5B_TENANT_IDENTITY_CROSSED",
                "a tenant resolved to another tenant's Catalog organization or Scenario",
            )
        manifest_rows = list(
            ScenarioManifestItem.objects.filter(
                organization_id=organization_id,
                scenario_id=expected_scenario_id,
            ).values_list("catalog_product_id", "catalog_snapshot_id")
        )
        if (
            {row[0] for row in manifest_rows} != tenant["catalog_product_ids"]
            or {row[1] for row in manifest_rows} != tenant["catalog_snapshot_ids"]
            or len(manifest_rows) != PRODUCTS_PER_TENANT
        ):
            fail(
                "SLICE5B_TENANT_MANIFEST_DRIFTED",
                "a tenant's persisted manifest IDs differ from its derived fixture",
            )

    manifest_identity_rows = list(
        ScenarioManifestItem.objects.filter(
            organization_id__in=organization_ids,
            scenario_id__in=expected_scenario_ids,
        ).values_list("organization_id", "catalog_product_id", "catalog_snapshot_id")
    )
    team_run_identity_rows = list(
        TeamRun.objects.filter(organization_id__in=organization_ids).values_list(
            "organization_id", "child_workflow_id"
        )
    )
    cardinalities = _assert_identity_cardinalities(
        organization_ids=organization_ids,
        manifest_identity_rows=manifest_identity_rows,
        team_run_identity_rows=team_run_identity_rows,
    )
    return {
        "catalog_organization_ids_disjoint": True,
        "scenario_ids_disjoint": True,
        "organization_ids_disjoint": True,
        **cardinalities,
    }


def run_postgresql_slice5b_multitenant_acceptance(
    *,
    tenant_count: int,
    cycles: int,
    fixture_root: Path,
    timeout_seconds: int,
    base_fixture_dir: Path | None = None,
) -> dict[str, object]:
    if connection.vendor != "postgresql":
        raise CommandError(
            "POSTGRESQL_REQUIRED: formal Slice 5B acceptance refuses non-PostgreSQL databases"
        )
    if tenant_count != 3 or cycles != 2:
        fail(
            "SLICE5B_TOPOLOGY_INVALID",
            "formal Slice 5B requires exactly 3 tenants and 2 concurrent cycles",
        )
    worker_build_id, database_created, run_id, attempt_number = _sealed_environment()
    source_dir = base_fixture_dir or (
        settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
    )
    fixture_root.mkdir(parents=True, exist_ok=True)
    prepared, base_fixture_hashes = _prepare_tenant_fixtures(
        base_fixture_dir=Path(source_dir),
        fixture_root=fixture_root,
        run_id=run_id,
        tenant_count=tenant_count,
    )
    expected_slugs = {str(item["organization_slug"]) for item in prepared}
    initial_tenant_organization_count = _assert_fresh_or_resumable_database(
        expected_slugs=expected_slugs,
        database_created=database_created,
    )
    cycle_one_execution_semantics = _cycle_one_execution_semantics(
        initial_tenant_organization_count=initial_tenant_organization_count,
        tenant_count=tenant_count,
    )

    first_cycle = _run_cycle(
        prepared=prepared,
        timeout_seconds=timeout_seconds,
        reverse=False,
    )
    first_concurrency = assert_concurrent_cycle_overlap(first_cycle)
    first_evidence: dict[str, dict[str, Any]] = {}
    for result in first_cycle:
        organization_id = UUID(str(result.summary["organization_id"]))
        organization = Organization.objects.get(id=organization_id)
        if organization.slug != result.organization_slug:
            fail(
                "SLICE5B_ORGANIZATION_IDENTITY_DRIFTED",
                "tenant result resolved to the wrong Organization",
            )
        document, fingerprint = assert_slice5a_ledger(organization_id=organization_id)
        first_evidence[result.organization_slug] = {
            "summary": result.summary,
            "document": document,
            "fingerprint": fingerprint,
            "organization_id": organization_id,
        }

    second_cycle = _run_cycle(
        prepared=prepared,
        timeout_seconds=timeout_seconds,
        reverse=True,
    )
    second_concurrency = assert_concurrent_cycle_overlap(second_cycle)
    tenant_receipts: list[dict[str, Any]] = []
    organization_ids: set[UUID] = set()
    for result in second_cycle:
        first = first_evidence[result.organization_slug]
        organization_id = UUID(str(result.summary["organization_id"]))
        if organization_id != first["organization_id"]:
            fail(
                "SLICE5B_ORGANIZATION_RECREATED",
                "the second cycle changed a tenant Organization identity",
            )
        second_document, second_fingerprint = assert_slice5a_ledger(organization_id=organization_id)
        summary_fingerprint, ledger_fingerprint = assert_replay_unchanged(
            first_summary=first["summary"],
            second_summary=result.summary,
            first_document=first["document"],
            second_document=second_document,
            first_fingerprint=first["fingerprint"],
            second_fingerprint=second_fingerprint,
        )
        tenant = next(
            item for item in prepared if item["organization_slug"] == result.organization_slug
        )
        if organization_id in organization_ids:
            fail(
                "SLICE5B_ORGANIZATION_IDENTITY_ALIASED",
                "two tenant receipts resolved to the same Organization ID",
            )
        organization_ids.add(organization_id)
        tenant_receipts.append(
            {
                "tenant_index": result.tenant_index,
                "organization_slug": result.organization_slug,
                "organization_id": str(organization_id),
                "fixture_hashes": tenant["fixture_hashes"],
                "scenario": _scenario_evidence(
                    tenant=tenant,
                    organization_id=organization_id,
                ),
                "stable_ids": {
                    "team_id": result.summary["team_id"],
                    "runtime_binding_id": result.summary["runtime_binding_id"],
                    "source_experiment_id": result.summary["source_experiment_id"],
                    "source_campaign_id": result.summary["source_campaign_id"],
                    "growth_program_id": result.summary["growth_program"]["id"],
                    "program_campaign_id": result.summary["campaigns"]["program_campaign_id"],
                },
                "canonical_ledger": {
                    "fingerprint": ledger_fingerprint,
                    "summary_fingerprint": summary_fingerprint,
                    "counts": second_document["counts"],
                    "unchanged_on_second_cycle": True,
                },
                "external_side_effect_count": 0,
            }
        )
    tenant_receipts.sort(key=lambda item: item["tenant_index"])
    identity_isolation = _assert_tenant_identity_isolation(
        prepared=prepared,
        organization_ids=organization_ids,
    )
    durable_phase_overlap = _assert_durable_business_phase_overlap(
        organization_ids=organization_ids
    )
    fixture_derivation = {
        "transform_version": FIXTURE_TRANSFORM_VERSION,
        "base_fixture_hashes": base_fixture_hashes,
        "derived_tenant_fixture_count": tenant_count,
    }
    aggregate_document = {
        "schema_version": "showra.growth.slice5b-stable-evidence.v2",
        "tenant_count": tenant_count,
        "cycles": cycles,
        "acceptance_invocation_count": tenant_count * cycles,
        "fixture_derivation": fixture_derivation,
        "tenants": tenant_receipts,
        "identity_isolation": identity_isolation,
        "durable_business_phase_overlap": durable_phase_overlap,
        "external_side_effect_count": 0,
    }

    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "acceptance_result": ACCEPTANCE_RESULT,
        "lifecycle": {
            "run_id": run_id,
            "attempt_number": attempt_number,
            "attempt_kind": "FRESH" if database_created else "RESUME",
        },
        "database": {
            "backend": "postgresql",
            "name": str(connection.settings_dict["NAME"]),
            "authoritative": True,
            "created_by_this_lifecycle": database_created,
            "resumed_existing_database": not database_created,
        },
        "temporal": {
            "namespace": os.environ.get("GROWTH_TEMPORAL_NAMESPACE", ""),
            "task_queue": os.environ.get("GROWTH_TEMPORAL_TASK_QUEUE", ""),
            "worker_build_id": worker_build_id,
            "shared_company_worker_count": 1,
            "shared_company_worker_verified": True,
        },
        "topology": {
            "tenant_count": tenant_count,
            "cycles": cycles,
            "acceptance_invocation_count": tenant_count * cycles,
            "concurrent_tenants_per_cycle": tenant_count,
            "initial_tenant_organization_count": initial_tenant_organization_count,
            "cycle_1_acceptance_invocations": {
                **first_concurrency,
                "execution_semantics": cycle_one_execution_semantics,
            },
            "cycle_2_acceptance_invocations": {
                **second_concurrency,
                "execution_semantics": "IDEMPOTENT_REPLAY_EXISTING_LINEAGE",
            },
            "all_tenants_completed_both_bounded_cycles": True,
            "durable_business_phase_overlap": durable_phase_overlap,
        },
        "fixture_derivation": fixture_derivation,
        "tenant_isolation": identity_isolation,
        "tenants": tenant_receipts,
        "migration_leaves": _migration_leaves(),
        "stable_evidence_fingerprint": canonical_sha256(aggregate_document),
        "mode": {
            "execution_mode": "DRY_RUN",
            "simulation": True,
            "role_isolation_verified": True,
            "deny_egress_complementary_verified": True,
        },
        "external_side_effect_count": 0,
        "evidence_scope": {
            "proves": [
                "THREE_TENANTS_SHARED_POSTGRESQL_AND_TEMPORAL_WORKER",
                "CONCURRENT_ACCEPTANCE_INVOCATIONS_IN_BOTH_BOUNDED_CYCLES",
                "PERSISTED_SOURCE_AND_PROGRAM_JOURNEY_PHASE_OVERLAP",
                "ALL_THREE_TENANTS_COMPLETED_BOTH_BOUNDED_CYCLES",
                "FIFTY_PRODUCT_PORTFOLIO_PER_TENANT",
                "TENANT_IDENTITY_ISOLATION",
                "CANONICAL_LEDGER_UNCHANGED_ON_REPLAY",
                "ZERO_CUSTOMER_SIDE_EXTERNAL_EFFECTS",
            ],
            "does_not_prove": [
                "LONG_HORIZON_FAIR_SCHEDULING_OR_STARVATION_ABSENCE",
                "UNBOUNDED_CONTINUOUS_OPERATION",
                "THIRD_OR_LATER_NEW_CUSTOMER_BATCH",
                "SECOND_CYCLE_NEW_BUSINESS_LINEAGE",
                "REAL_BUYER_DISCOVERY",
                "REAL_EMAIL_OR_CHANNEL_DELIVERY",
                "LIVE_MARKET_DEMAND",
            ],
        },
    }


class Command(BaseCommand):
    help = (
        "Run three isolated 50-product companies through two concurrent Slice 4 "
        "cycles on one PostgreSQL database and one Temporal Company Worker."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--tenant-count", type=int, default=3)
        parser.add_argument("--cycles", type=int, default=2)
        parser.add_argument("--fixture-root", required=True)
        parser.add_argument("--timeout", type=int, default=600)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 3600:
            raise CommandError("--timeout must be between 30 and 3600 seconds")
        try:
            result = run_postgresql_slice5b_multitenant_acceptance(
                tenant_count=options["tenant_count"],
                cycles=options["cycles"],
                fixture_root=Path(options["fixture_root"]),
                timeout_seconds=timeout_seconds,
            )
        except (Slice5BAcceptanceAssertionError, SinteraFixtureVariantError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
