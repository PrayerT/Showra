from importlib import import_module

MIGRATION = import_module(
    "market_research.migrations.0058_page_receipt_monotonic_clock_authority_v2"
)


def test_page_scope_v2_clock_migration_keeps_single_logical_clock() -> None:
    sql = MIGRATION.PAGE_SCOPE_V2_MONOTONIC_CLOCK_SQL

    assert sql.count("public.growth_live_shadow_monotonic_now()") == 1
    assert "statement_timestamp()" not in sql
    assert "clock_timestamp()" not in sql
    assert "logical_now_value timestamptz;" in sql
    assert "NEW.provider_receipt_verified_at > logical_now_value" in sql
    assert (
        "NEW.provider_receipt_verified_at < logical_now_value - interval '5 minutes'"
        in sql
    )


def test_page_scope_v2_clock_migration_preserves_v2_branching() -> None:
    sql = MIGRATION.PAGE_SCOPE_V2_MONOTONIC_CLOCK_SQL

    assert "live-account-discovery-contract-v2" in sql
    assert "ACCOUNT_DISCOVERY" in sql
    assert "run_page_count integer;" in sql
    # 仅重建 page-scope 函数，不触碰 candidate-scope 函数。
    assert "growth_enforce_market_research_candidate_scope" not in sql


def test_page_scope_v2_clock_migration_depends_on_v2_page_scope() -> None:
    assert ("market_research", "0057_account_discovery_v2_page_scope") in (
        MIGRATION.Migration.dependencies
    )
