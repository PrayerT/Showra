"""Re-apply the related-target identity closure after V2 candidate branching.

0057 rebuilt the Candidate scope guard from the legacy 0017 template and
therefore undid 0036's related-target identity closure.  This migration
re-applies the 0036 closure on top of 0057's V2-aware candidate SQL.
"""

from importlib import import_module

from django.db import migrations

CLOSURE = import_module(
    "market_research.migrations.0036_related_target_candidate_identity_closure"
).RELATED_TARGET_IDENTITY_CLOSURE_SQL


def _candidate_scope_v2_sql_with_related_target_identity_closure() -> str:
    legacy = import_module(
        "market_research.migrations.0057_account_discovery_v2_page_scope"
    ).CANDIDATE_FORWARD_SQL
    begin_anchor = "AS $$\nBEGIN\n    PERFORM 1"
    status_anchor = "       AND run.status = 'RUNNING'"
    if legacy.count(begin_anchor) != 1 or legacy.count(status_anchor) != 1:
        raise RuntimeError("candidate scope function shape drifted before target closure")
    sql = legacy.replace(
        begin_anchor,
        "AS $$\nDECLARE\n"
        "    candidate_run_status text;\n"
        "    related_target_identity_resolution boolean := false;\n"
        "BEGIN\n" + CLOSURE + "    PERFORM 1",
        1,
    ).replace(
        status_anchor,
        "       AND (run.status = 'RUNNING' OR related_target_identity_resolution)",
        1,
    )
    required_fragments = (
        "related_target_identity_resolution boolean := false",
        "market_research_relatedtargetdiscoveryattempt",
        "market_research_jiangsuofficialregistryattempt",
        "receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'",
        "OLD.resolved_identity_id IS NULL",
        "NEW.resolved_identity_id IS NOT NULL",
        "target_run.status = 'COMPLETED'",
        "target_run.query_contract_version =",
        "live-related-target-search-query-v1",
    )
    if any(fragment not in sql for fragment in required_fragments):
        raise RuntimeError("candidate target-identity closure is incomplete")
    return sql


CANDIDATE_SCOPE_V2_RELATED_TARGET_IDENTITY_SQL = (
    _candidate_scope_v2_sql_with_related_target_identity_closure()
)


def install_candidate_scope_v2_related_target_identity_closure(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(CANDIDATE_SCOPE_V2_RELATED_TARGET_IDENTITY_SQL.replace("%", "%%"))


def reverse_fail_closed(apps, schema_editor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError(
            "related-target Candidate identity closure cannot be removed automatically"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0058_page_receipt_monotonic_clock_authority_v2"),
    ]

    operations = [
        migrations.RunPython(
            install_candidate_scope_v2_related_target_identity_closure,
            reverse_code=reverse_fail_closed,
        ),
    ]
