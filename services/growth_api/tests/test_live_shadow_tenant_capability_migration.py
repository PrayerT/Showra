from __future__ import annotations

from importlib import import_module


class _Cursor:
    def __init__(self, roles: tuple[str, ...]) -> None:
        self.roles = roles
        self.statements: list[str] = []
        self._rows: list[tuple[str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, sql, params=None) -> None:
        self.statements.append(" ".join(str(sql).split()))
        self._rows = [(role,) for role in self.roles] if "FROM pg_roles" in str(sql) else []

    def fetchall(self):
        return self._rows


class _Connection:
    vendor = "postgresql"

    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor

    def cursor(self) -> _Cursor:
        return self._cursor


class _SchemaEditor:
    def __init__(self, cursor: _Cursor) -> None:
        self.connection = _Connection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


def _migration():
    return import_module("market_research.migrations.0011_live_shadow_tenant_capability_scope")


def test_migration_installs_transaction_bound_scope_and_removes_guc_trust() -> None:
    migration = _migration()
    roles = (
        migration.DRY_RUN_ROLE,
        migration.SANDBOX_ROLE,
        migration.LEGACY_LIVE_ROLE,
        migration.NETWORK_ROLE,
        migration.LEDGER_ROLE,
    )
    cursor = _Cursor(roles)

    migration.install_tenant_capability_scope(None, _SchemaEditor(cursor))

    sql = "\n".join(cursor.statements)
    assert "growth_live_shadow_begin_scope" in sql
    assert "SECURITY DEFINER" in migration.BEGIN_SCOPE_SQL
    assert "SET search_path = pg_catalog, public" in migration.BEGIN_SCOPE_SQL
    assert "FOR UPDATE" in migration.BEGIN_SCOPE_SQL
    assert "pg_backend_pid()" in migration.BEGIN_SCOPE_SQL
    assert "txid_current()" in migration.BEGIN_SCOPE_SQL
    assert "market_research_liveshadowtenantscopeaudit" in migration.BEGIN_SCOPE_SQL
    organization_function = migration.BEGIN_SCOPE_SQL.split(
        "CREATE OR REPLACE FUNCTION public.growth_live_shadow_organization_id()",
        maxsplit=1,
    )[1]
    assert "showra.organization_id" not in organization_function
    assert "current_setting('role', true)" in organization_function
    assert (
        "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_begin_scope(text, text, text, text) "
        'TO "showra_growth_live_shadow_ledger"'
    ) in sql
    assert (
        "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_organization_id() "
        'TO "showra_growth_live_shadow_ledger"'
    ) in sql
    assert "DROP POLICY IF EXISTS growth_live_shadow_network_select" in sql
    assert (
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM "
        '"showra_growth_live_shadow_network"'
    ) in sql
    for table in migration.CAPABILITY_TABLES:
        assert f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY' in sql
        protected_lines = [line for line in cursor.statements if table in line]
        assert any("REVOKE ALL PRIVILEGES" in line for line in protected_lines)
        assert not any("GRANT SELECT" in line or "GRANT INSERT" in line for line in protected_lines)


def test_migration_uses_append_only_token_hash_and_exact_ledger_binding() -> None:
    migration = _migration()

    guards = migration.CAPABILITY_GUARDS_SQL
    begin_scope = migration.BEGIN_SCOPE_SQL
    assert "token_sha256" in guards
    assert "raw_token" not in guards
    assert "raw_token text" in begin_scope
    assert "digest(convert_to(raw_token, 'UTF8'), 'sha256')" in begin_scope
    assert migration.LEDGER_ROLE in guards
    assert migration.TENANT_SCOPE_PURPOSE in guards
    assert (
        "BEFORE UPDATE OR DELETE"
        in "\n".join(
            _Cursor(
                (
                    migration.DRY_RUN_ROLE,
                    migration.SANDBOX_ROLE,
                    migration.LEGACY_LIVE_ROLE,
                    migration.NETWORK_ROLE,
                    migration.LEDGER_ROLE,
                )
            ).statements
        )
        or "append-only" in guards
    )
    assert ("market_research", "0010_searchattempt_ledger_completed_at_and_more") in (
        migration.Migration.dependencies
    )
