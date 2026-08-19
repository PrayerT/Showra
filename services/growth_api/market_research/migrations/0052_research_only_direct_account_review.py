from importlib import import_module

from django.db import migrations

_SCOPE_MIGRATION = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
_BASE = _SCOPE_MIGRATION._study_scope_function_v2()
_OLD_GATE_CLAUSE = """                    OR gate ->> 'outcome' IS DISTINCT FROM 'PASS'
                    OR gate -> 'reason_codes' IS DISTINCT FROM '[]'::jsonb"""
_NEW_GATE_CLAUSE = """                    OR NOT (
                         (
                              gate ->> 'outcome' = 'PASS'
                              AND gate -> 'reason_codes' = '[]'::jsonb
                         )
                         OR (
                              gate ->> 'gate_code' = 'DIRECT_ACCOUNT_TYPE'
                              AND gate ->> 'outcome' = 'REVIEW'
                              AND gate -> 'reason_codes' =
                                  '["DIRECT_ACCOUNT_RELATION_REQUIRES_INDEPENDENT_RESEARCH"]'::jsonb
                              AND hypothesis.preferred_channel = 'NO_OUTBOUND_CHANNEL'
                              AND hypothesis.selection_rationale ->> 'research_only' = 'true'
                              AND hypothesis.selection_rationale
                                  ->> 'delivery_authorization' = 'NONE'
                         )
                    )"""

if _BASE.count(_OLD_GATE_CLAUSE) != 1:
    raise RuntimeError("study gate migration source changed unexpectedly")

FORWARD_SQL = _BASE.replace(_OLD_GATE_CLAUSE, _NEW_GATE_CLAUSE)


def install_research_review_guard(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(FORWARD_SQL)


def restore_all_pass_guard(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(_BASE)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0051_public_read_provider_admission"),
    ]

    operations = [
        migrations.RunPython(
            install_research_review_guard,
            reverse_code=restore_all_pass_guard,
        ),
    ]
