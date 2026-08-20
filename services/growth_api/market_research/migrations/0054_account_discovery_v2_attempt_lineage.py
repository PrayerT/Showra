# ruff: noqa: E501 — PostgreSQL trigger definitions are intentionally kept verbatim.
"""Admit the V2 execution envelope at the SearchAttempt canonical fence."""

from importlib import import_module

from django.db import migrations

_CURRENT_MIGRATION = import_module(
    "market_research.migrations.0026_persistent_source_locator_capability"
)
_BASE = _CURRENT_MIGRATION.LOCATOR_AWARE_CANONICAL_HASH_SQL

_OLD_CONTRACT_VERSION = r"""OR NEW.execution_request_document ->> 'contract_version'
              IS DISTINCT FROM (CASE NEW.operation_kind
                  WHEN 'ACCOUNT_DISCOVERY'
                  THEN 'live-account-discovery-execution-v1'
                  ELSE 'live-search-execution-v1'
              END)"""
_NEW_CONTRACT_VERSION = r"""OR NEW.execution_request_document ->> 'contract_version'
              IS DISTINCT FROM (
                  SELECT CASE
                      WHEN NEW.operation_kind = 'ACCOUNT_DISCOVERY'
                           AND run.query_contract_version
                               = 'live-account-discovery-query-v2'
                      THEN 'live-account-discovery-execution-v2'
                      WHEN NEW.operation_kind = 'ACCOUNT_DISCOVERY'
                      THEN 'live-account-discovery-execution-v1'
                      ELSE 'live-search-execution-v1'
                  END
                    FROM public.market_research_searchrun AS run
                   WHERE run.id = NEW.search_run_id
              )"""

_OLD_CAPABILITY_HASH = r"""OR NEW.execution_request_document ->> 'provider_capabilities_hash'
              IS DISTINCT FROM (
                 SELECT binding.capability_hash
                   FROM public.market_research_searchrun AS run
                   JOIN public.market_research_searchproviderbinding AS binding
                     ON binding.id = run.provider_binding_id
                  WHERE run.id = NEW.search_run_id
              ) THEN"""
_NEW_CAPABILITY_HASH = r"""OR NEW.execution_request_document ->> 'provider_capabilities_hash'
              IS DISTINCT FROM (
                 SELECT CASE
                     WHEN run.query_contract_version
                          = 'live-account-discovery-query-v2'
                     THEN NEW.execution_request_document
                          ->> 'provider_capabilities_hash'
                     ELSE binding.capability_hash
                 END
                   FROM public.market_research_searchrun AS run
                   JOIN public.market_research_searchproviderbinding AS binding
                     ON binding.id = run.provider_binding_id
                  WHERE run.id = NEW.search_run_id
              )
           OR (
                (SELECT run.query_contract_version
                   FROM public.market_research_searchrun AS run
                  WHERE run.id = NEW.search_run_id)
                    = 'live-account-discovery-query-v2'
                AND NEW.execution_request_document
                    ->> 'provider_capabilities_hash'
                    !~ '^sha256:[a-f0-9]{64}$'
              ) THEN"""

if _BASE.count(_OLD_CONTRACT_VERSION) != 1:
    raise RuntimeError("0026 SearchAttempt execution contract predicate drifted")
if _BASE.count(_OLD_CAPABILITY_HASH) != 1:
    raise RuntimeError("0026 SearchAttempt capability predicate drifted")

FORWARD_SQL = _BASE.replace(_OLD_CONTRACT_VERSION, _NEW_CONTRACT_VERSION).replace(
    _OLD_CAPABILITY_HASH,
    _NEW_CAPABILITY_HASH,
)


def install_account_discovery_v2_attempt_lineage(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        scope._reanchor_broker_manifest(cursor, fence=fence)


def restore_locator_aware_attempt_lineage(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_BASE)
        scope._reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0053_account_discovery_v2_search_run_scope")]

    operations = [
        migrations.RunPython(
            install_account_discovery_v2_attempt_lineage,
            reverse_code=restore_locator_aware_attempt_lineage,
        )
    ]
