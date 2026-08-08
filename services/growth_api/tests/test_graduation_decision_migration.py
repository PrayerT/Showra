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


def test_graduation_migration_installs_rls_scope_immutability_and_insert_only_grants() -> None:
    migration = import_module("experiments.migrations.0002_graduationdecision")
    cursor = _FakeCursor(_safe_roles(migration))

    migration.install_mode_rls_scope_and_grants(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    table = '"experiments_graduationdecision"'
    assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY" in sql
    assert f"REVOKE ALL PRIVILEGES ON TABLE {table}" in sql
    for mode in migration.MODE_ROLES.values():
        assert f'CREATE POLICY "growth_mode_{mode.lower()}" ON {table}' in sql
        assert f"USING (execution_mode = '{mode}')" in sql
        assert f"WITH CHECK (execution_mode = '{mode}')" in sql

    assert "growth_enforce_graduation_decision_scope" in sql
    assert "growth_reject_graduation_decision_mutation" in sql
    assert "BEFORE INSERT ON public.experiments_graduationdecision" in sql
    assert "BEFORE UPDATE OR DELETE ON public.experiments_graduationdecision" in sql
    assert "GraduationDecision is immutable" in sql
    assert "GraduationDecision experiment lineage mismatch" in sql
    assert "GraduationDecision recommendation artifact mismatch" in sql
    assert "GraduationDecision review succession mismatch" in sql
    assert "experiment.status = 'EVALUATING'" in sql
    assert "experiment.status = 'REVIEW'" in sql
    assert "run.runtime_binding_id = experiment.runtime_binding_id" in sql
    assert "hypothesis.mandate_version = NEW.mandate_version" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = pg_catalog, public" in sql

    grants = [statement for statement, _ in cursor.executed if statement.startswith("GRANT")]
    table_grants = [statement for statement in grants if table in statement]
    assert len(table_grants) == 1
    assert table_grants[0].startswith(f"GRANT SELECT, INSERT ON TABLE {table}")
    assert "UPDATE" not in table_grants[0]
    assert "DELETE" not in table_grants[0]


def test_graduation_migration_rejects_missing_or_privileged_mode_roles() -> None:
    migration = import_module("experiments.migrations.0002_graduationdecision")

    with pytest.raises(RuntimeError, match="mode roles are missing"):
        migration.install_mode_rls_scope_and_grants(
            None,
            _FakeSchemaEditor(_FakeCursor({})),
        )

    roles = _safe_roles(migration)
    unsafe_role = next(iter(roles))
    roles[unsafe_role] = (False, False, False, False, False, True, True)
    with pytest.raises(RuntimeError, match="not fail-closed"):
        migration.install_mode_rls_scope_and_grants(
            None,
            _FakeSchemaEditor(_FakeCursor(roles)),
        )


def test_graduation_migration_reverse_removes_triggers_policies_and_grants() -> None:
    migration = import_module("experiments.migrations.0002_graduationdecision")
    cursor = _FakeCursor(_safe_roles(migration))

    migration.remove_mode_rls_scope_and_grants(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    assert "DROP TRIGGER IF EXISTS growth_graduation_decision_immutable" in sql
    assert "DROP TRIGGER IF EXISTS growth_graduation_decision_scope" in sql
    assert "DROP FUNCTION IF EXISTS public.growth_reject_graduation_decision_mutation" in sql
    assert "DROP FUNCTION IF EXISTS public.growth_enforce_graduation_decision_scope" in sql
    assert 'REVOKE ALL PRIVILEGES ON TABLE "experiments_graduationdecision"' in sql
    assert 'ALTER TABLE "experiments_graduationdecision" DISABLE ROW LEVEL SECURITY' in sql
