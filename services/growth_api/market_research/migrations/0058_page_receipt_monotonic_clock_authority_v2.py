"""Re-apply the single logical-clock authority after V2 page-scope branching.

0057 rebuilt the page-scope guard from the legacy 0017 template (which still
used statement_timestamp()/clock_timestamp()) and therefore undid the 0035
monotonic-clock authority.  This migration re-applies the 0035 transformation
to 0057's V2-aware SQL so the guard keeps the V2 branches and the single
logical DB clock.
"""

from importlib import import_module

from django.db import migrations


def _page_scope_v2_sql_with_one_logical_clock() -> str:
    legacy = import_module(
        "market_research.migrations.0057_account_discovery_v2_page_scope"
    ).FORWARD_SQL
    declare_anchor = "DECLARE\n    run_page_count integer;"
    begin_anchor = "BEGIN\n    SELECT run.page_count,"
    if legacy.count(declare_anchor) != 1 or legacy.count(begin_anchor) != 1:
        raise RuntimeError("page scope function shape drifted before clock hardening")
    sql = legacy.replace(
        declare_anchor,
        "DECLARE\n    logical_now_value timestamptz;\n    run_page_count integer;",
        1,
    ).replace(
        begin_anchor,
        "BEGIN\n"
        "    logical_now_value := public.growth_live_shadow_monotonic_now();\n"
        "    SELECT run.page_count,",
        1,
    )
    sql = sql.replace("statement_timestamp()", "logical_now_value").replace(
        "clock_timestamp()",
        "logical_now_value",
    )
    if (
        "clock_timestamp()" in sql
        or "statement_timestamp()" in sql
        or sql.count("public.growth_live_shadow_monotonic_now()") != 1
        or "NEW.provider_receipt_verified_at > logical_now_value" not in sql
        or "NEW.provider_receipt_verified_at < logical_now_value - interval '5 minutes'"
        not in sql
    ):
        raise RuntimeError("page scope function did not receive one logical clock authority")
    return sql


PAGE_SCOPE_V2_MONOTONIC_CLOCK_SQL = _page_scope_v2_sql_with_one_logical_clock()


def install_page_scope_v2_monotonic_clock(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    # psycopg treats every percent sign as a client-side placeholder; the frozen
    # PII regular expressions contain literal %, so escape them for composition.
    schema_editor.execute(PAGE_SCOPE_V2_MONOTONIC_CLOCK_SQL.replace("%", "%%"))


def reverse_fail_closed(apps, schema_editor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError(
            "page receipt logical-clock authority cannot be removed automatically"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0057_account_discovery_v2_page_scope"),
    ]

    operations = [
        migrations.RunPython(
            install_page_scope_v2_monotonic_clock,
            reverse_code=reverse_fail_closed,
        ),
    ]
