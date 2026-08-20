"""Allow the explicit V2 envelope in the account-discovery operation fence."""

from importlib import import_module

from django.db import migrations

_BASE_MIGRATION = import_module("market_research.migrations.0013_search_attempt_operation_kind")
_BASE_FUNCTION_SQL = _BASE_MIGRATION.OPERATION_CONTRACT_GUARD_SQL.split(
    "CREATE TRIGGER growth_search_attempt_operation_contract_guard",
    maxsplit=1,
)[0]

FORWARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_assert_search_attempt_operation_contract_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    request_document jsonb := COALESCE(NEW.execution_request_document, '{}'::jsonb);
    request_contract_version text := request_document ->> 'contract_version';
BEGIN
    IF NEW.operation_kind = 'ACCOUNT_DISCOVERY' THEN
        IF request_document <> '{}'::jsonb
           AND (
                request_contract_version IS NULL
                OR request_contract_version NOT IN (
                    'live-account-discovery-execution-v1',
                    'live-account-discovery-execution-v2'
                )
           ) THEN
            RAISE EXCEPTION 'account-discovery attempt carries a non-discovery execution contract'
                USING ERRCODE = '23514';
        END IF;
        IF request_document <> '{}'::jsonb
           AND request_contract_version = 'live-search-execution-v1' THEN
            RAISE EXCEPTION 'account-discovery attempt crossed the buyer-evidence contract'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.operation_kind = 'BUYER_EVIDENCE_SEARCH' THEN
        IF request_document <> '{}'::jsonb
           AND request_contract_version IS DISTINCT FROM 'live-search-execution-v1' THEN
            RAISE EXCEPTION 'buyer-evidence attempt carries a non-search execution contract'
                USING ERRCODE = '23514';
        END IF;
        IF request_document <> '{}'::jsonb
           AND request_contract_version IN (
               'live-account-discovery-execution-v1',
               'live-account-discovery-execution-v2'
           ) THEN
            RAISE EXCEPTION 'buyer-evidence attempt crossed the account-discovery contract'
                USING ERRCODE = '23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'search attempt has an unknown operation_kind'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
"""


def install_v2_operation_contract(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        scope._reanchor_broker_manifest(cursor, fence=fence)


def restore_v1_operation_contract(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_BASE_FUNCTION_SQL)
        scope._reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0054_account_discovery_v2_attempt_lineage")]

    operations = [
        migrations.RunPython(
            install_v2_operation_contract,
            reverse_code=restore_v1_operation_contract,
        )
    ]
