from importlib import import_module

from django.db.migrations.loader import MigrationLoader


class _Cursor:
    def __init__(self) -> None:
        self.executed: list[tuple[str, object | None]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if sql.startswith("SELECT rolname"):
            self._rows = [
                (role, False, False, False, False, False, False, True)
                for role in (
                    "showra_growth_dry_run",
                    "showra_growth_sandbox",
                    "showra_growth_live",
                )
            ]

    def fetchall(self):
        return self._rows


class _Connection:
    vendor = "postgresql"

    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _SchemaEditor:
    def __init__(self, cursor):
        self.connection = _Connection(cursor)

    @staticmethod
    def quote_name(value):
        return f'"{value}"'


def test_clock_migration_installs_fail_closed_scope_immutability_and_least_privilege() -> None:
    migration = import_module("experiments.migrations.0004_simulation_clock_checkpoint")
    cursor = _Cursor()

    migration.install_rls_scope_and_grants(None, _SchemaEditor(cursor))
    sql = "\n".join(statement for statement, _params in cursor.executed)

    assert 'ALTER TABLE "experiments_simulationclockcheckpoint" ENABLE ROW LEVEL SECURITY' in sql
    assert "GRANT SELECT, INSERT ON TABLE" in sql
    assert "GRANT UPDATE" not in sql
    assert "GRANT DELETE" not in sql
    assert "experiment.execution_mode = 'DRY_RUN'" in sql
    assert "scenario.execution_profile = 'OFFLINE_REPLAY'" in sql
    assert "scenario.provider_fixture_versions = NEW.provider_fixture_versions" in sql
    assert "NEW.business_offset_seconds" in sql
    assert "SimulationClockCheckpoint scope mismatch" in sql
    assert "SimulationClockCheckpoint is immutable" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = pg_catalog, public" in sql


def test_clock_migration_is_ordered_after_reservation_links_and_program_guard() -> None:
    loader = MigrationLoader(connection=None, ignore_no_migrations=True)
    plan = loader.graph.forwards_plan(("experiments", "0004_simulation_clock_checkpoint"))

    assert plan.index(("journeys", "0007_delivery_reservation_attempt_link")) < plan.index(
        ("experiments", "0004_simulation_clock_checkpoint")
    )
    assert plan.index(("experiments", "0003_growth_program_promotion_guard")) < plan.index(
        ("experiments", "0004_simulation_clock_checkpoint")
    )


def test_delivery_receipt_hash_migration_installs_postgres_immutability_guard() -> None:
    migration = import_module("journeys.migrations.0010_delivery_provider_receipt_hash")
    cursor = _Cursor()

    migration.install_immutable_receipt_hash(None, _SchemaEditor(cursor))
    sql = "\n".join(statement for statement, _params in cursor.executed)

    assert "BEFORE UPDATE OF provider_receipt_hash" in sql
    assert "OLD.provider_receipt_hash <> ''" in sql
    assert "DeliveryAttempt provider receipt hash is immutable" in sql
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = pg_catalog, public" in sql


def test_delivery_receipt_hash_permission_is_granted_to_mode_workers() -> None:
    migration = import_module("journeys.migrations.0011_delivery_provider_receipt_hash_permission")
    cursor = _Cursor()

    migration.grant_provider_receipt_hash_update(None, _SchemaEditor(cursor))
    sql = "\n".join(statement for statement, _params in cursor.executed)

    assert (
        'GRANT UPDATE ("provider_receipt_hash") ON TABLE '
        '"journeys_deliveryattempt" TO "showra_growth_dry_run", '
        '"showra_growth_sandbox", "showra_growth_live"'
    ) in sql
