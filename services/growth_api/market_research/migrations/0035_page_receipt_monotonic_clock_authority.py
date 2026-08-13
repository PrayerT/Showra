from importlib import import_module

from django.db import migrations


def _page_scope_sql_with_one_logical_clock() -> str:
    legacy = import_module(
        "market_research.migrations.0017_page_scope_operation_kind_branch"
    ).PAGE_SCOPE_OPERATION_KIND_BRANCH_SQL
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
        or "NEW.provider_receipt_verified_at < logical_now_value - interval '5 minutes'" not in sql
    ):
        raise RuntimeError("page scope function did not receive one logical clock authority")
    return sql


PAGE_SCOPE_MONOTONIC_CLOCK_SQL = _page_scope_sql_with_one_logical_clock()


def install_page_scope_monotonic_clock(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    # Django's psycopg schema editor treats every percent sign as a client-side
    # placeholder.  The frozen PII regular expressions contain literal `%`, so
    # escape them for composition; PostgreSQL receives the original pattern.
    schema_editor.execute(PAGE_SCOPE_MONOTONIC_CLOCK_SQL.replace("%", "%%"))


def reverse_fail_closed(apps, schema_editor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError("page receipt logical-clock authority cannot be removed automatically")


class Migration(migrations.Migration):
    dependencies = [
        (
            "market_research",
            "0034_qualification_related_entity_evidence_link_v1",
        ),
    ]

    operations = [
        migrations.RunPython(
            install_page_scope_monotonic_clock,
            reverse_code=reverse_fail_closed,
        ),
    ]
