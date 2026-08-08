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


def test_audit_read_is_mode_scoped_without_update_or_delete_privileges() -> None:
    migration = import_module("audit.migrations.0003_mode_scoped_worker_read")
    cursor = _FakeCursor()

    migration.install_mode_scoped_worker_read(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(cursor.executed)
    for role, mode in migration.MODE_ROLES.items():
        assert (
            f'CREATE POLICY "growth_mode_{mode.lower()}_read" '
            f'ON "audit_auditevent" FOR SELECT TO "{role}" '
            f"USING (execution_mode = '{mode}')"
        ) in sql
        assert (f'GRANT SELECT ON TABLE "audit_auditevent" TO "{role}"') in cursor.executed
    assert "GRANT UPDATE" not in sql
    assert "GRANT DELETE" not in sql
