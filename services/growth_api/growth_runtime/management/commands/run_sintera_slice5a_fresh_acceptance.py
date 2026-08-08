from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from growth_runtime.management.commands.run_sintera_slice4_acceptance import (
    run_postgresql_slice4_acceptance,
)
from growth_runtime.slice5a_acceptance import (
    Slice5AAcceptanceAssertionError,
    assert_slice5a_ledger,
)
from organizations.models import Organization
from portfolio.contracts import canonical_sha256
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    load_sintera_slice2_fixture,
)

ACCEPTANCE_SCHEMA_VERSION = "showra.growth.sintera-slice5a-fresh-acceptance.v1"
ACCEPTANCE_RESULT = "SLICE5A_FRESH_DRY_RUN_ACCEPTED"
WORKER_BUILD_ID_ENV = "GROWTH_SLICE5A_WORKER_BUILD_ID"
DATABASE_CREATED_ENV = "GROWTH_SLICE5A_DATABASE_CREATED"
MODE_ISOLATION_ENV = "GROWTH_SLICE5A_MODE_ISOLATION_VERIFIED"
DENY_EGRESS_ENV = "GROWTH_SLICE5A_DENY_EGRESS_VERIFIED"


def _fail(reason_code: str, message: str) -> None:
    raise Slice5AAcceptanceAssertionError(reason_code, message)


def _uuid(summary: dict[str, object], field: str) -> UUID:
    try:
        return UUID(str(summary[field]))
    except (KeyError, TypeError, ValueError) as exc:
        raise Slice5AAcceptanceAssertionError(
            "SLICE5A_SUMMARY_IDENTITY_INVALID",
            f"Slice 4 summary is missing valid {field}",
        ) from exc


def _canonical_slice4_summary(summary: dict[str, object]) -> dict[str, Any]:
    try:
        return {
            "organization_id": summary["organization_id"],
            "team_id": summary["team_id"],
            "runtime_binding_id": summary["runtime_binding_id"],
            "source_experiment_id": summary["source_experiment_id"],
            "source_campaign_id": summary["source_campaign_id"],
            "graduation": summary["graduation"],
            "growth_program": summary["growth_program"],
            "campaigns": summary["campaigns"],
            "program_ledger": summary["program_ledger"],
            "program_memory": summary["program_memory"],
            "idempotency": summary["idempotency"],
            "external_side_effect_count": summary["external_side_effect_count"],
        }
    except KeyError as exc:
        _fail(
            "SLICE5A_SUMMARY_INCOMPLETE",
            f"Slice 4 result is missing {exc.args[0]}",
        )


def _fixture_hashes(fixture_dir: Path) -> dict[str, str]:
    fixture = load_sintera_slice2_fixture(fixture_dir)
    return {
        "manifest": fixture.manifest.content_hash,
        "overrides": canonical_sha256(fixture.overrides.model_dump(mode="json")),
        "catalog": fixture.catalog.content_hash,
        "oracle": str(fixture.oracle["content_hash"]),
    }


def _migration_leaves() -> list[str]:
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    return [f"{app}.{name}" for app, name in sorted(loader.graph.leaf_nodes())]


def run_postgresql_slice5a_fresh_acceptance(
    *,
    organization_slug: str,
    fixture_dir: Path,
    timeout_seconds: int,
) -> dict[str, object]:
    """Run the entire formal chain twice and prove no durable ledger drift."""

    if connection.vendor != "postgresql":
        raise CommandError(
            "POSTGRESQL_REQUIRED: formal Slice 5A acceptance refuses non-PostgreSQL databases"
        )
    worker_build_id = os.environ.get(WORKER_BUILD_ID_ENV, "").strip()
    if not worker_build_id:
        _fail(
            "SLICE5A_WORKER_BUILD_ID_REQUIRED",
            f"sealed lifecycle must provide {WORKER_BUILD_ID_ENV}",
        )
    database_created = os.environ.get(DATABASE_CREATED_ENV, "").strip()
    if database_created not in {"0", "1"}:
        _fail(
            "SLICE5A_DATABASE_PROVENANCE_REQUIRED",
            f"sealed lifecycle must provide {DATABASE_CREATED_ENV}=0 or 1",
        )
    for environment_name, reason_code in (
        (MODE_ISOLATION_ENV, "SLICE5A_MODE_ISOLATION_REQUIRED"),
        (DENY_EGRESS_ENV, "SLICE5A_DENY_EGRESS_REQUIRED"),
    ):
        if os.environ.get(environment_name, "").strip() != "1":
            _fail(
                reason_code,
                f"sealed lifecycle must successfully set {environment_name}=1",
            )
    existing_slugs = list(Organization.objects.order_by("slug").values_list("slug", flat=True))
    if database_created == "1" and existing_slugs:
        _fail(
            "SLICE5A_FRESH_DATABASE_NOT_EMPTY",
            "newly created acceptance database already contains Organizations",
        )
    if database_created == "0" and any(slug != organization_slug for slug in existing_slugs):
        _fail(
            "SLICE5A_RESUME_DATABASE_CONTAMINATED",
            "resumed acceptance database contains an unrelated Organization",
        )

    first = run_postgresql_slice4_acceptance(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )
    organization_id = _uuid(first, "organization_id")
    first_document, first_fingerprint = assert_slice5a_ledger(organization_id=organization_id)

    second = run_postgresql_slice4_acceptance(
        organization_slug=organization_slug,
        fixture_dir=fixture_dir,
        timeout_seconds=timeout_seconds,
    )
    if _uuid(second, "organization_id") != organization_id:
        _fail(
            "SLICE5A_ORGANIZATION_RECREATED",
            "top-level replay changed the acceptance organization identity",
        )
    second_document, second_fingerprint = assert_slice5a_ledger(organization_id=organization_id)

    first_summary = _canonical_slice4_summary(first)
    second_summary = _canonical_slice4_summary(second)
    first_summary_fingerprint = canonical_sha256(first_summary)
    second_summary_fingerprint = canonical_sha256(second_summary)
    if first_summary != second_summary or first_summary_fingerprint != second_summary_fingerprint:
        _fail(
            "SLICE5A_TOP_LEVEL_REPLAY_DRIFTED",
            "the second formal Slice 4 run changed stable result identities or ledgers",
        )
    if first_document != second_document or first_fingerprint != second_fingerprint:
        _fail(
            "SLICE5A_CANONICAL_LEDGER_DRIFTED",
            "the second formal Slice 4 run added or changed durable business records",
        )
    if (
        first.get("external_side_effect_count") != 0
        or second.get("external_side_effect_count") != 0
    ):
        _fail(
            "SLICE5A_EXTERNAL_SIDE_EFFECT_DETECTED",
            "both top-level executions must record zero customer-side external effects",
        )

    runtime_bindings = first_document["tables"]["runtime_bindings"]
    if sorted(binding["activation_epoch"] for binding in runtime_bindings) != [1, 2]:
        _fail(
            "SLICE5A_RUNTIME_BINDING_COUNT_DRIFTED",
            "fresh acceptance must retain the exact epoch 1 and epoch 2 bindings",
        )
    binding = next(
        (
            candidate
            for candidate in runtime_bindings
            if candidate["id"] == first["runtime_binding_id"]
        ),
        None,
    )
    if binding is None or binding["activation_epoch"] != 2:
        _fail(
            "SLICE5A_ACTIVE_RUNTIME_BINDING_DRIFTED",
            "Slice 4 did not return the retained epoch 2 runtime binding",
        )
    return {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "accepted": True,
        "acceptance_result": ACCEPTANCE_RESULT,
        "database": {
            "backend": "postgresql",
            "name": str(connection.settings_dict["NAME"]),
            "authoritative": True,
            "created_by_this_lifecycle": database_created == "1",
            "resumed_existing_database": database_created == "0",
        },
        "temporal": {
            "namespace": binding["temporal_namespace"],
            "task_queue": binding["task_queue"],
            "worker_build_id": worker_build_id,
            "top_level_run_count": 2,
            "replayed_history_count": second["replay"]["history_count"],
        },
        "fixture_hashes": _fixture_hashes(fixture_dir),
        "migration_leaves": _migration_leaves(),
        "organization_id": str(organization_id),
        "stable_ids": {
            "team_id": first["team_id"],
            "runtime_binding_id": first["runtime_binding_id"],
            "source_experiment_id": first["source_experiment_id"],
            "source_campaign_id": first["source_campaign_id"],
            "graduation_decision_id": first["graduation"]["decision_id"],
            "growth_program_id": first["growth_program"]["id"],
            "program_campaign_id": first["campaigns"]["program_campaign_id"],
            "program_memory_ref": first["program_memory"]["ref"],
        },
        "canonical_ledger": {
            "fingerprint": first_fingerprint,
            "summary_fingerprint": first_summary_fingerprint,
            "counts": first_document["counts"],
            "external_side_effect_count": first_document["external_side_effect_count"],
            "unchanged_on_top_level_replay": True,
        },
        "mode": {
            "execution_mode": "DRY_RUN",
            "simulation": True,
            "dotenv_disabled_required": True,
            "role_isolation_verified": True,
            "deny_egress_complementary_verified": True,
        },
        "external_side_effect_count": 0,
        "evidence_scope": {
            "proves": [
                "FRESH_POSTGRESQL_BUSINESS_BOOTSTRAP",
                "TEMPORAL_COMPANY_WORKER_EXECUTION",
                "TWO_TOP_LEVEL_IDEMPOTENT_RUNS",
                "CANONICAL_LEDGER_UNCHANGED",
                "ZERO_CUSTOMER_SIDE_EXTERNAL_EFFECTS",
            ],
            "does_not_prove": [
                "REAL_BUYER_DISCOVERY",
                "REAL_EMAIL_OR_CHANNEL_DELIVERY",
                "LIVE_MARKET_DEMAND",
                "LIVE_COMPLIANCE_OR_ADMISSION",
            ],
        },
    }


class Command(BaseCommand):
    help = (
        "Run the complete SINTERA Slice 2→3→4 chain twice on a sealed fresh "
        "PostgreSQL/Temporal lifecycle and compare its canonical DRY_RUN ledger."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument(
            "--fixture-dir",
            default=str(
                settings.BASE_DIR / "tests" / "fixtures" / "portfolio" / "sintera_slice2_v1"
            ),
        )
        parser.add_argument("--timeout", type=int, default=300)

    def handle(self, *args: object, **options: object) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 30 or timeout_seconds > 600:
            raise CommandError("--timeout must be between 30 and 600 seconds")
        try:
            result = run_postgresql_slice5a_fresh_acceptance(
                organization_slug=options["organization_slug"],
                fixture_dir=Path(options["fixture_dir"]),
                timeout_seconds=timeout_seconds,
            )
        except Slice5AAcceptanceAssertionError as exc:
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
