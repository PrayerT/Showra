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


def test_experiment_migration_installs_mode_rls_scope_triggers_and_minimal_grants() -> None:
    migration = import_module("experiments.migrations.0001_initial")
    cursor = _FakeCursor(_safe_roles(migration))

    migration.install_mode_rls_scope_and_grants(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    for table in migration.MODE_TABLES:
        assert f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY' in sql
        assert f'REVOKE ALL PRIVILEGES ON TABLE "{table}"' in sql
        for mode in migration.MODE_ROLES.values():
            assert f'CREATE POLICY "growth_mode_{mode.lower()}" ON "{table}"' in sql
    assert "growth_enforce_market_experiment_scope" in sql
    assert "growth_enforce_growth_program_scope" in sql
    assert "growth_enforce_autopilot_campaign_scope" in sql
    assert "MarketExperiment execution context is immutable" in sql
    assert "AutopilotCampaign experiment mismatch" in sql
    assert "AutopilotCampaign program mismatch" in sql

    grants = [statement for statement, _ in cursor.executed if statement.startswith("GRANT")]
    assert any("SELECT, INSERT" in statement for statement in grants)
    experiment_update = next(
        statement
        for statement in grants
        if "UPDATE" in statement and '"experiments_marketexperiment"' in statement
    )
    assert '"status"' in experiment_update
    assert '"experiment_budget"' not in experiment_update
    assert '"execution_mode"' not in experiment_update


def test_experiment_migration_rejects_missing_or_privileged_mode_roles() -> None:
    migration = import_module("experiments.migrations.0001_initial")
    missing = _FakeCursor({})
    with pytest.raises(RuntimeError, match="mode roles are missing"):
        migration.install_mode_rls_scope_and_grants(None, _FakeSchemaEditor(missing))

    roles = _safe_roles(migration)
    unsafe_role = next(iter(roles))
    roles[unsafe_role] = (True, False, False, False, False, False, True)
    unsafe = _FakeCursor(roles)
    with pytest.raises(RuntimeError, match="not fail-closed"):
        migration.install_mode_rls_scope_and_grants(None, _FakeSchemaEditor(unsafe))
