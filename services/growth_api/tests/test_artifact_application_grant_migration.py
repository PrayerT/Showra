from __future__ import annotations

from importlib import import_module


class _FakeCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        assert params is None
        self.executed.append(sql)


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


def test_journey_worker_gets_only_scoped_artifact_application_read_and_insert() -> None:
    migration = import_module("team_runtime.migrations.0010_journey_artifact_application_grants")
    cursor = _FakeCursor()

    migration.install_journey_artifact_application_access(
        None,
        _FakeSchemaEditor(cursor),
    )

    sql = "\n".join(cursor.executed)
    assert "CREATE OR REPLACE FUNCTION public.growth_enforce_artifact_application_scope()" in sql
    assert "ArtifactApplication ledger fields are immutable" in sql
    assert "artifact.organization_id = NEW.organization_id" in sql
    assert "artifact.execution_mode = NEW.execution_mode" in sql
    assert "artifact.simulation IS NOT DISTINCT FROM NEW.simulation" in sql
    assert "artifact.scenario_id IS NOT DISTINCT FROM NEW.scenario_id" in sql
    assert "artifact.correlation_id = NEW.correlation_id" in sql
    assert 'GRANT SELECT, INSERT ON TABLE "team_runtime_artifactapplication"' in cursor.executed[-1]
    assert "GRANT UPDATE" not in sql
    assert "GRANT DELETE" not in sql
