from __future__ import annotations

from importlib import import_module

import pytest


class _FakeCursor:
    def __init__(self, roles: dict[str, tuple[bool, ...]]) -> None:
        self.roles = roles
        self.executed: list[tuple[str, object | None]] = []
        self._rows: list[tuple[object, ...]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        self.executed.append((sql, params))
        if "FROM pg_roles" in sql:
            self._rows = [(role, *attributes) for role, attributes in self.roles.items()]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows


class _FakeConnection:
    vendor = "postgresql"

    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _FakeSchemaEditor:
    def __init__(self, cursor: _FakeCursor) -> None:
        self.connection = _FakeConnection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


def _safe_roles(migration) -> dict[str, tuple[bool, ...]]:
    safe = (False, False, False, False, False, False, True)
    return {role: safe for role in migration.MODE_ROLES}


def test_portfolio_migration_installs_rls_policies_triggers_and_minimal_grants() -> None:
    migration = import_module("portfolio.migrations.0002_mode_rls_least_privilege")
    cursor = _FakeCursor(_safe_roles(migration))

    migration.install_mode_rls_and_least_privilege(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    for table in migration.MODE_TABLES:
        assert f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY' in sql
        for mode in migration.MODE_ROLES.values():
            assert f'CREATE POLICY "growth_mode_{mode.lower()}" ON "{table}"' in sql
    for table in migration.ALL_TABLES:
        assert f'REVOKE ALL PRIVILEGES ON TABLE "{table}"' in sql

    select_statement = next(
        statement for statement, _ in cursor.executed if statement.startswith("GRANT SELECT")
    )
    assert '"portfolio_catalogorganizationlink"' in select_statement
    assert '"portfolio_portfolioreadmodel"' in select_statement
    assert '"portfolio_catalogportfoliosyncstate"' not in select_statement
    assert '"portfolio_catalogeventreceipt"' not in select_statement

    insert_statement = next(
        statement for statement, _ in cursor.executed if statement.startswith("GRANT INSERT")
    )
    assert '"portfolio_productpromotiongateresult"' in insert_statement
    assert '"portfolio_productpromotionassessment"' in insert_statement
    assert '"portfolio_simulationscenario"' not in insert_statement
    assert '"portfolio_simulationoverride"' not in insert_statement

    assert "growth_enforce_portfolio_snapshot_scope" in sql
    assert "growth_enforce_promotion_gate_scope" in sql
    assert "growth_enforce_promotion_assessment_scope" in sql
    assert "jsonb_array_elements_text(NEW.gate_result_ids)" in sql
    assert "WITH ORDINALITY AS gate_ref(value, position)" in sql
    assert "Snapshot-free assessment is not an approved index hard failure" in sql
    assert "growth_enforce_hypothesis_scope" in sql
    assert "growth_enforce_backlog_scope" in sql

    immutable_tables = {
        "portfolio_portfoliosnapshot",
        "portfolio_portfoliosnapshotitem",
        "portfolio_productsnapshot",
        "portfolio_productpromotiongateresult",
        "portfolio_productpromotionassessment",
    }
    for table in immutable_tables:
        assert table not in migration.UPDATE_COLUMNS


def test_portfolio_migration_rejects_missing_or_privileged_mode_roles() -> None:
    migration = import_module("portfolio.migrations.0002_mode_rls_least_privilege")
    missing = _FakeCursor({})
    with pytest.raises(RuntimeError, match="mode roles are missing"):
        migration.install_mode_rls_and_least_privilege(None, _FakeSchemaEditor(missing))

    roles = _safe_roles(migration)
    unsafe_role = next(iter(roles))
    roles[unsafe_role] = (True, False, False, False, False, False, True)
    unsafe = _FakeCursor(roles)
    with pytest.raises(RuntimeError, match="not fail-closed"):
        migration.install_mode_rls_and_least_privilege(None, _FakeSchemaEditor(unsafe))
