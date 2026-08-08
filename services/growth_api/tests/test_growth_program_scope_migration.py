from __future__ import annotations

from importlib import import_module

from django.db.migrations.loader import MigrationLoader


class _FakeCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str) -> None:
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


def test_growth_program_guard_forward_requires_complete_promotion_proof() -> None:
    migration = import_module("experiments.migrations.0003_growth_program_promotion_guard")
    cursor = _FakeCursor()

    migration.strengthen_growth_program_scope(None, _FakeSchemaEditor(cursor))

    assert len(cursor.executed) == 1
    sql = cursor.executed[0]
    assert "CREATE OR REPLACE FUNCTION public.growth_enforce_growth_program_scope()" in sql
    assert "source.status = 'PROMOTED'" in sql
    assert "hypothesis.status = 'VALIDATED'" in sql
    assert "JOIN public.experiments_graduationdecision AS graduation" in sql
    assert "graduation.decision = 'PROMOTE'" in sql
    assert "source.runtime_binding_id = NEW.runtime_binding_id" in sql
    assert "source.activation_epoch = NEW.activation_epoch" in sql
    assert "source.binding_generation = NEW.binding_generation" in sql
    assert "source.correlation_id = NEW.correlation_id" in sql
    assert "hypothesis.correlation_id = NEW.correlation_id" in sql
    assert "graduation.correlation_id = NEW.correlation_id" in sql
    assert "GrowthProgram promotion proof mismatch" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = pg_catalog, public" in sql


def test_growth_program_guard_reverse_restores_initial_scope_semantics() -> None:
    migration = import_module("experiments.migrations.0003_growth_program_promotion_guard")
    initial = import_module("experiments.migrations.0001_initial")
    cursor = _FakeCursor()

    migration.restore_initial_growth_program_scope(None, _FakeSchemaEditor(cursor))

    assert len(cursor.executed) == 1
    sql = cursor.executed[0]
    assert "CREATE OR REPLACE FUNCTION public.growth_enforce_growth_program_scope()" in sql
    assert "GrowthProgram scope mismatch" in sql
    assert "source.status = 'PROMOTED'" not in sql
    assert "hypothesis.status = 'VALIDATED'" not in sql
    assert "experiments_graduationdecision" not in sql
    initial_start = initial.SCOPE_TRIGGER_SQL.index(
        "CREATE OR REPLACE FUNCTION public.growth_enforce_growth_program_scope()"
    )
    initial_end = initial.SCOPE_TRIGGER_SQL.index(
        "CREATE OR REPLACE FUNCTION public.growth_enforce_autopilot_campaign_scope()",
        initial_start,
    )
    assert sql.strip() == initial.SCOPE_TRIGGER_SQL[initial_start:initial_end].strip()


def test_migration_graph_orders_audit_before_mode_grants_and_program_guard() -> None:
    mode_grants = import_module("team_runtime.migrations.0004_mode_role_least_privilege")
    assert ("audit", "0001_initial") in mode_grants.Migration.dependencies

    loader = MigrationLoader(connection=None, ignore_no_migrations=True)
    plan = loader.graph.forwards_plan(("experiments", "0003_growth_program_promotion_guard"))

    assert plan.index(("audit", "0001_initial")) < plan.index(
        ("team_runtime", "0004_mode_role_least_privilege")
    )
    assert plan.index(("experiments", "0002_graduationdecision")) < plan.index(
        ("experiments", "0003_growth_program_promotion_guard")
    )
