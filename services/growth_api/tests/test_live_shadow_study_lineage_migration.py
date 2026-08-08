from __future__ import annotations

import uuid
from importlib import import_module

import pytest
from django.db import connection

from market_research.models import (
    LiveShadowLineageState,
    LiveShadowStudy,
    SearchProviderBinding,
    search_provider_binding_fingerprint,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LEDGER_LINEAGE_TABLES,
    LIVE_SHADOW_LEDGER_ROLE,
    LIVE_SHADOW_NETWORK_ROLE,
    expected_column_privileges,
)


class _Cursor:
    def __init__(self, roles: tuple[str, ...]) -> None:
        self.roles = roles
        self.executed: list[tuple[str, object | None]] = []
        self._rows: list[tuple[str]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        self.executed.append((sql, params))
        self._rows = [(role,) for role in self.roles] if "FROM pg_roles" in sql else []

    def fetchall(self):
        return self._rows


class _Connection:
    vendor = "postgresql"

    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _SchemaEditor:
    def __init__(self, cursor: _Cursor) -> None:
        self.connection = _Connection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


def _migration():
    return import_module("market_research.migrations.0009_live_shadow_study_frozen_lineage")


def _provider_binding() -> SearchProviderBinding:
    digest = "sha256:" + "a" * 64
    return SearchProviderBinding(
        id=uuid.UUID("00000000-0000-4000-8000-000000000901"),
        organization_id=uuid.UUID("00000000-0000-4000-8000-000000000902"),
        provider_id="approved-search",
        provider_version="1.0",
        provider_contract_version="1.0",
        binding_version="binding-v1",
        source_id="official-public-api",
        source_policy_id="public-company-only",
        source_policy_version="1.0",
        source_policy_hash=digest,
        source_policy_set_hash=digest,
        network_policy_hash=digest,
        capability_hash=digest,
        response_receipt_key_id="receipt-key",
        response_receipt_key_version="v1",
        registry_snapshot_hash=digest,
        supports_fetch=False,
        persisted_personal_data=False,
        redaction_policy_version="redaction-v1",
        authorization_basis="PUBLIC_CORPORATE",
        access_method="OFFICIAL_PUBLIC_API",
        customer_side_effects=False,
        customer_write_operations=False,
    )


def test_study_schema_defaults_legacy_rows_to_permanently_blocked_lineage() -> None:
    field = LiveShadowStudy._meta.get_field("lineage_state")

    assert field.default == LiveShadowLineageState.LEGACY_BLOCKED
    assert {choice for choice, _label in field.choices} == {
        LiveShadowLineageState.BOUND,
        LiveShadowLineageState.LEGACY_BLOCKED,
    }
    assert {
        "portfolio_snapshot",
        "product_promotion_assessment",
        "product_market_hypothesis",
        "search_provider_binding",
        "research_scope_document",
        "research_scope_hash",
    } <= {field.name for field in LiveShadowStudy._meta.fields}


def test_provider_binding_fingerprint_is_stable_and_covers_admission_hashes() -> None:
    binding = _provider_binding()
    original = search_provider_binding_fingerprint(binding)

    assert original == search_provider_binding_fingerprint(binding)
    assert original.startswith("sha256:")

    binding.capability_hash = "sha256:" + "b" * 64
    assert search_provider_binding_fingerprint(binding) != original


def test_lineage_migration_replaces_scope_guards_and_grants_only_ledger_reads() -> None:
    migration = _migration()
    cursor = _Cursor((migration.LEDGER_ROLE, migration.NETWORK_ROLE))

    migration.install_frozen_lineage_guards(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _params in cursor.executed)
    assert "CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_study_scope" in sql
    assert "CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_run_scope" in sql
    assert "NEW.lineage_state = 'LEGACY_BLOCKED'" in sql
    assert "New LiveShadowStudy rows require BOUND lineage" in sql
    assert "growth_live_shadow_assessment_gates_pass" in sql
    assert "assessment.rule_bundle_version = 'STRICT_V2'" in sql
    assert "public.growth_jsonb_object_length(NEW.research_scope_document) = 10" in sql
    assert "= 'buyer-evidence-research'" in sql
    assert "@> jsonb_build_array(hypothesis.geographic_region)" in sql
    assert "provider.expires_at >= NEW.expires_at" in sql
    assert "provider.source_policy_expires_at >= NEW.expires_at" in sql
    assert "gate -> 'reason_codes' IS DISTINCT FROM '[]'::jsonb" in sql
    assert "study.search_provider_binding_id = NEW.provider_binding_id" in sql
    assert "= study.research_scope_document -> 'geographic_regions'" in sql
    assert "= study.research_scope_document -> 'product_terms'" in sql
    assert "= study.research_scope_document -> 'application_terms'" in sql
    for table in migration.LINEAGE_TABLES:
        assert f'GRANT SELECT ON TABLE "{table}" TO "{migration.LEDGER_ROLE}"' in sql
        assert f'GRANT SELECT ON TABLE "{table}" TO "{migration.NETWORK_ROLE}"' not in sql


def test_health_check_exposes_exact_new_lineage_reads_to_ledger_only() -> None:
    new_tables = {
        "portfolio_productpromotionassessment",
        "portfolio_productmarkethypothesis",
    }

    assert new_tables <= LIVE_SHADOW_LEDGER_LINEAGE_TABLES
    for table in new_tables:
        assert expected_column_privileges(
            table=table,
            column="id",
            expected_role=LIVE_SHADOW_LEDGER_ROLE,
        )["SELECT"]
        assert not expected_column_privileges(
            table=table,
            column="id",
            expected_role=LIVE_SHADOW_NETWORK_ROLE,
        )["SELECT"]


@pytest.mark.django_db(transaction=True)
def test_postgres_lineage_tables_are_readable_by_ledger_but_not_network() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE Shadow lineage role guards are PostgreSQL-only")
    with connection.cursor() as cursor:
        for table in (
            "portfolio_productpromotionassessment",
            "portfolio_productmarkethypothesis",
        ):
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'SELECT')",
                [LIVE_SHADOW_LEDGER_ROLE, table, LIVE_SHADOW_NETWORK_ROLE, table],
            )
            assert cursor.fetchone() == (True, False)
        cursor.execute(
            "SELECT has_function_privilege(%s, %s, 'EXECUTE'), "
            "has_function_privilege(%s, %s, 'EXECUTE')",
            [
                LIVE_SHADOW_LEDGER_ROLE,
                "public.growth_live_shadow_assessment_gates_pass(uuid,uuid)",
                LIVE_SHADOW_NETWORK_ROLE,
                "public.growth_live_shadow_assessment_gates_pass(uuid,uuid)",
            ],
        )
        assert cursor.fetchone() == (True, False)
