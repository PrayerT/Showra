# ruff: noqa: E501 — PostgreSQL trigger definitions are intentionally kept verbatim.
"""Admit the lineage-complete V2 account-discovery result page projection."""

from importlib import import_module

from django.db import migrations

_PREVIOUS = import_module("market_research.migrations.0054_account_discovery_v2_attempt_lineage")
_BASE = _PREVIOUS.FORWARD_SQL

_V1_RESULT_SET_PROJECTION = r"""OR NEW.result_set_hash IS DISTINCT FROM public.growth_canonical_sha256(
              jsonb_build_object(
                 'contract_version', NEW.result_page_document -> 'contract_version',
                 'query_id', NEW.result_page_document -> 'query_id',
                 'provider_id', NEW.result_page_document -> 'provider_id',
                 'execution_mode', NEW.result_page_document -> 'execution_mode',
                 'scenario_id', NEW.result_page_document -> 'scenario_id',
                 'observations', NEW.result_page_document -> 'observations',
                 'next_cursor', NEW.result_page_document -> 'next_cursor',
                 'raw_hit_count', NEW.result_page_document -> 'raw_hit_count',
                 'accepted_hit_count', NEW.result_page_document -> 'accepted_hit_count',
                 'rejected_hit_count', NEW.result_page_document -> 'rejected_hit_count',
                 'rejection_reason_counts',
                    NEW.result_page_document -> 'rejection_reason_counts',
                 'provider_response_hash',
                    NEW.result_page_document -> 'provider_response_hash'
              )
           )"""

_VERSIONED_RESULT_SET_PROJECTION = r"""OR NEW.result_set_hash IS DISTINCT FROM public.growth_canonical_sha256(
              CASE
                 WHEN NEW.result_page_document ->> 'contract_version'
                      = 'live-account-discovery-contract-v2'
                 THEN jsonb_build_object(
                    'contract_version', NEW.result_page_document -> 'contract_version',
                    'query_id', NEW.result_page_document -> 'query_id',
                    'query_plan_ref', NEW.result_page_document -> 'query_plan_ref',
                    'query_plan_hash', NEW.result_page_document -> 'query_plan_hash',
                    'query_plan_artifact_ref',
                       NEW.result_page_document -> 'query_plan_artifact_ref',
                    'query_plan_artifact_hash',
                       NEW.result_page_document -> 'query_plan_artifact_hash',
                    'variant_id', NEW.result_page_document -> 'variant_id',
                    'provider_id', NEW.result_page_document -> 'provider_id',
                    'execution_mode', NEW.result_page_document -> 'execution_mode',
                    'scenario_id', NEW.result_page_document -> 'scenario_id',
                    'buyer_signal_type', NEW.result_page_document -> 'buyer_signal_type',
                    'qualification_status',
                       NEW.result_page_document -> 'qualification_status',
                    'observations', NEW.result_page_document -> 'observations',
                    'next_cursor', NEW.result_page_document -> 'next_cursor',
                    'raw_hit_count', NEW.result_page_document -> 'raw_hit_count',
                    'accepted_hit_count', NEW.result_page_document -> 'accepted_hit_count',
                    'rejected_hit_count', NEW.result_page_document -> 'rejected_hit_count',
                    'rejection_reason_counts',
                       NEW.result_page_document -> 'rejection_reason_counts',
                    'provider_response_hash',
                       NEW.result_page_document -> 'provider_response_hash'
                 )
                 ELSE jsonb_build_object(
                    'contract_version', NEW.result_page_document -> 'contract_version',
                    'query_id', NEW.result_page_document -> 'query_id',
                    'provider_id', NEW.result_page_document -> 'provider_id',
                    'execution_mode', NEW.result_page_document -> 'execution_mode',
                    'scenario_id', NEW.result_page_document -> 'scenario_id',
                    'observations', NEW.result_page_document -> 'observations',
                    'next_cursor', NEW.result_page_document -> 'next_cursor',
                    'raw_hit_count', NEW.result_page_document -> 'raw_hit_count',
                    'accepted_hit_count', NEW.result_page_document -> 'accepted_hit_count',
                    'rejected_hit_count', NEW.result_page_document -> 'rejected_hit_count',
                    'rejection_reason_counts',
                       NEW.result_page_document -> 'rejection_reason_counts',
                    'provider_response_hash',
                       NEW.result_page_document -> 'provider_response_hash'
                 )
              END
           )"""

if _BASE.count(_V1_RESULT_SET_PROJECTION) != 1:
    raise RuntimeError("0054 SearchPageReceipt result-set projection drifted")

FORWARD_SQL = _BASE.replace(
    _V1_RESULT_SET_PROJECTION,
    _VERSIONED_RESULT_SET_PROJECTION,
)


def install_account_discovery_v2_receipt_lineage(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        scope._reanchor_broker_manifest(cursor, fence=fence)


def restore_v1_receipt_lineage(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_BASE)
        scope._reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0055_account_discovery_v2_operation_contract")]

    operations = [
        migrations.RunPython(
            install_account_discovery_v2_receipt_lineage,
            reverse_code=restore_v1_receipt_lineage,
        )
    ]
