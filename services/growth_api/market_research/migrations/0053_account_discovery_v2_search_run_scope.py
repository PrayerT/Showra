# ruff: noqa: E501 — PostgreSQL trigger definitions are intentionally kept verbatim.
"""Admit the canonical account-discovery V2 query at the SearchRun fence.

The application model already validates ``LiveAccountDiscoveryQueryV2``.  The
PostgreSQL trigger installed before that contract existed still expected the
legacy ``geographic_regions`` field, so a valid V2 query was rejected before
the first provider call.  Keep the legacy and related-target branches intact
while adding the exact, bounded V2 projection.
"""

from __future__ import annotations

from importlib import import_module

from django.db import migrations

_SCOPE_MIGRATION = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
_BASE = _SCOPE_MIGRATION._search_run_scope_function_v3()

_OLD_REGION_SCOPE = r"""AND NEW.query_document -> 'geographic_regions'
           = study.research_scope_document -> 'geographic_regions'"""
_NEW_REGION_SCOPE = r"""AND (
            (
                NEW.query_contract_version = 'live-account-discovery-query-v2'
                AND NEW.query_document -> 'regions'
                    = study.research_scope_document -> 'geographic_regions'
            )
            OR (
                NEW.query_contract_version <> 'live-account-discovery-query-v2'
                AND NEW.query_document -> 'geographic_regions'
                    = study.research_scope_document -> 'geographic_regions'
            )
       )"""

_LEGACY_BRANCH_START = r"""    ELSE
        IF public.growth_jsonb_object_length(NEW.query_document) <> 14"""
_V2_BRANCH = r"""    ELSIF NEW.query_contract_version = 'live-account-discovery-query-v2' THEN
        IF public.growth_jsonb_object_length(NEW.query_document) <> 29
           OR NOT NEW.query_document ?& ARRAY[
             'contract_version', 'operation_kind', 'query_id', 'execution_mode',
             'scenario_id', 'query_plan_ref', 'query_plan_hash',
             'query_plan_artifact_ref', 'query_plan_artifact_hash', 'variant_id',
             'intent_code', 'product_snapshot_ref', 'product_snapshot_hash',
             'source_ids', 'product_terms', 'application_terms',
             'direct_account_role_terms', 'negative_terms', 'regions', 'language',
             'source_types', 'page_size', 'max_pages', 'max_calls',
             'max_cost_micros', 'cursor_strategy', 'cursor',
             'evidence_goal_codes', 'stop_condition_codes'
           ]
           OR NEW.query_document ->> 'operation_kind' IS DISTINCT FROM
              'ACCOUNT_DISCOVERY'
           OR NEW.query_document ->> 'product_snapshot_hash' IS DISTINCT FROM
              replace(NEW.product_snapshot_hash, 'sha256:', '')
           OR NEW.query_document -> 'regions' IS DISTINCT FROM (
              SELECT research_scope_document -> 'geographic_regions'
                FROM public.market_research_liveshadowstudy WHERE id = NEW.study_id
           )
           OR NEW.query_document -> 'product_terms' IS DISTINCT FROM (
              SELECT research_scope_document -> 'product_terms'
                FROM public.market_research_liveshadowstudy WHERE id = NEW.study_id
           )
           OR jsonb_typeof(NEW.query_document -> 'application_terms') <> 'array'
           OR jsonb_typeof(NEW.query_document -> 'direct_account_role_terms') <> 'array'
           OR jsonb_typeof(NEW.query_document -> 'negative_terms') <> 'array'
           OR jsonb_typeof(NEW.query_document -> 'source_types') <> 'array'
           OR jsonb_typeof(NEW.query_document -> 'evidence_goal_codes') <> 'array'
           OR jsonb_typeof(NEW.query_document -> 'stop_condition_codes') <> 'array'
           OR NEW.query_document ->> 'cursor_strategy' IS DISTINCT FROM
              'FIRST_PAGE_ONLY'
           OR NEW.query_document -> 'cursor' IS DISTINCT FROM 'null'::jsonb
           OR NEW.query_document -> 'max_pages' IS DISTINCT FROM '1'::jsonb
           OR NEW.query_document -> 'max_calls' IS DISTINCT FROM '1'::jsonb
           OR concat_ws(' ', NEW.query_document ->> 'direct_account_role_terms',
                             NEW.query_document ->> 'negative_terms')
              ~* '([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$))'
           THEN
            RAISE EXCEPTION 'Account-discovery V2 SearchRun query semantics are invalid'
                USING ERRCODE = '23514';
        END IF;
    ELSE
        IF public.growth_jsonb_object_length(NEW.query_document) <> 14"""

if _BASE.count(_OLD_REGION_SCOPE) != 1:
    raise RuntimeError("0041 SearchRun region scope predicate drifted")
if _BASE.count(_LEGACY_BRANCH_START) != 1:
    raise RuntimeError("0041 SearchRun legacy query branch drifted")

FORWARD_SQL = _BASE.replace(_OLD_REGION_SCOPE, _NEW_REGION_SCOPE).replace(
    _LEGACY_BRANCH_START,
    _V2_BRANCH,
)


def install_account_discovery_v2_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        _SCOPE_MIGRATION._reanchor_broker_manifest(cursor, fence=fence)


def restore_v3_search_run_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_BASE)
        _SCOPE_MIGRATION._reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0052_research_only_direct_account_review")]

    operations = [
        migrations.RunPython(
            install_account_discovery_v2_scope,
            reverse_code=restore_v3_search_run_scope,
        )
    ]
