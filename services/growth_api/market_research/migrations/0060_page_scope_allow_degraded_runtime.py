"""Allow DEGRADED runtime in the frozen page-scope guard.

The post-hoc canonical materializer replays completed doubao research while the
live Supervisor is transiently DEGRADED (still RUNNING-desired) after one bounded
child failure.  The frozen page-scope trigger requires observed_state RUNNING, so
canonical SearchPageReceipt commits fail.  Accept DEGRADED alongside RUNNING.
"""

from importlib import import_module

from django.db import migrations


def _page_scope_sql_allow_degraded_runtime() -> str:
    sql = import_module(
        "market_research.migrations.0058_page_receipt_monotonic_clock_authority_v2"
    ).PAGE_SCOPE_V2_MONOTONIC_CLOCK_SQL
    anchor = "AND runtime_binding.observed_state = 'RUNNING'"
    replacement = "AND runtime_binding.observed_state IN ('RUNNING', 'DEGRADED')"
    if sql.count(anchor) != 1:
        raise RuntimeError("page scope observed_state shape drifted")
    return sql.replace(anchor, replacement, 1)


PAGE_SCOPE_ALLOW_DEGRADED_RUNTIME_SQL = _page_scope_sql_allow_degraded_runtime()


def install_page_scope_degraded_runtime(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    # psycopg treats every percent sign as a client-side placeholder; the frozen
    # PII regular expressions contain literal %, so escape them for composition.
    schema_editor.execute(PAGE_SCOPE_ALLOW_DEGRADED_RUNTIME_SQL.replace("%", "%%"))


def reverse_fail_closed(apps, schema_editor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError(
            "page receipt DEGRADED-runtime allowance cannot be removed automatically"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0059_related_target_candidate_identity_closure_v2"),
    ]

    operations = [
        migrations.RunPython(
            install_page_scope_degraded_runtime,
            reverse_code=reverse_fail_closed,
        ),
    ]