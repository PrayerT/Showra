from __future__ import annotations

from importlib import import_module


class _Cursor:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, sql, params=None) -> None:
        del params
        self.statements.append(" ".join(str(sql).split()))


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
    return import_module(
        "market_research.migrations.0010_searchattempt_ledger_completed_at_and_more"
    )


def test_search_only_ledger_migration_installs_lock_and_least_privilege_matrix() -> None:
    migration = _migration()
    cursor = _Cursor()

    migration.install_search_only_production_ledger(None, _SchemaEditor(cursor))

    sql = "\n".join(cursor.statements)
    assert "growth_live_shadow_lock_search_associations" in sql
    lock_sql = " ".join(migration.LOCK_ASSOCIATIONS_SQL.split())
    lock_order = (
        "portfolio_portfoliosnapshot",
        "portfolio_productsnapshot",
        "portfolio_productpromotionassessment",
        "portfolio_productmarkethypothesis",
        "teams_growthmandate",
        "team_runtime_teamruntimebinding",
        "market_research_searchproviderbinding",
        "market_research_searchprovideradmission",
        "market_research_liveshadowstudy",
        "market_research_searchrun",
    )
    offsets = [lock_sql.rindex(table) for table in lock_order]
    assert offsets == sorted(offsets)
    assert (
        "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_lock_search_associations(uuid, "
        'uuid, uuid) TO "showra_growth_live_shadow_ledger"'
    ) in sql
    assert (
        'GRANT SELECT ON TABLE "market_research_searchprovideradmission" '
        'TO "showra_growth_live_shadow_ledger"'
    ) in sql
    assert (
        'GRANT INSERT ON TABLE "market_research_searchprovideradmission" '
        'TO "showra_growth_live_shadow_ledger"'
    ) not in sql
    assert (
        'GRANT INSERT ON TABLE "market_research_searchexecutiongrant" '
        'TO "showra_growth_live_shadow_ledger"'
    ) in sql
    assert "showra_growth_live_shadow_network" not in "\n".join(
        line for line in cursor.statements if line.startswith("GRANT")
    )


def test_search_only_ledger_migration_depends_on_frozen_lineage() -> None:
    migration = _migration()

    assert ("market_research", "0009_live_shadow_study_frozen_lineage") in (
        migration.Migration.dependencies
    )
