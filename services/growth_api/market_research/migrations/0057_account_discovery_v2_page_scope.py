# ruff: noqa: E501 — PostgreSQL trigger definitions are intentionally kept verbatim.
"""Branch the frozen SearchPageReceipt scope guard for V2 discovery pages."""

from importlib import import_module

from django.db import migrations

_BASE_MIGRATION = import_module("market_research.migrations.0017_page_scope_operation_kind_branch")
_BASE = _BASE_MIGRATION.PAGE_SCOPE_OPERATION_KIND_BRANCH_SQL
_CANDIDATE_BASE = _BASE_MIGRATION.CANDIDATE_SCOPE_OPERATION_KIND_BRANCH_SQL

_V1_SCHEMA_FENCE = r"""IF jsonb_typeof(NEW.result_page_document) <> 'object'
       OR public.growth_jsonb_object_length(NEW.result_page_document) <> 23
       OR NOT NEW.result_page_document ?& ARRAY[
         'contract_version', 'query_id', 'provider_id', 'search_attempt_ref',
         'provider_binding_ref', 'request_nonce', 'provider_capabilities_hash',
         'query_hash', 'captured_at', 'response_receipt_key_id',
         'response_receipt_key_version', 'execution_mode', 'scenario_id',
         'observations', 'next_cursor', 'raw_hit_count', 'accepted_hit_count',
         'rejected_hit_count', 'rejection_reason_counts', 'provider_response_hash',
         'result_set_hash', 'provider_receipt_payload_hash', 'provider_receipt_hmac'
       ]
       OR NEW.result_page_document ->> 'contract_version'
          IS DISTINCT FROM (
             CASE WHEN attempt_operation_kind = 'ACCOUNT_DISCOVERY'
                  THEN 'live-account-discovery-contract-v1'
                  ELSE 'live-search-contract-v1' END
          )"""

_VERSIONED_SCHEMA_FENCE = r"""IF jsonb_typeof(NEW.result_page_document) <> 'object'
       OR (
          NEW.result_page_document ->> 'contract_version'
             = 'live-account-discovery-contract-v2'
          AND (
             attempt_operation_kind <> 'ACCOUNT_DISCOVERY'
             OR public.growth_jsonb_object_length(NEW.result_page_document) <> 30
             OR NOT NEW.result_page_document ?& ARRAY[
                'contract_version', 'query_id', 'query_plan_ref', 'query_plan_hash',
                'query_plan_artifact_ref', 'query_plan_artifact_hash', 'variant_id',
                'provider_id', 'search_attempt_ref', 'provider_binding_ref',
                'request_nonce', 'provider_capabilities_hash', 'query_hash',
                'captured_at', 'response_receipt_key_id',
                'response_receipt_key_version', 'execution_mode', 'scenario_id',
                'buyer_signal_type', 'qualification_status', 'observations',
                'next_cursor', 'raw_hit_count', 'accepted_hit_count',
                'rejected_hit_count', 'rejection_reason_counts',
                'provider_response_hash', 'result_set_hash',
                'provider_receipt_payload_hash', 'provider_receipt_hmac'
             ]
             OR NEW.result_page_document ->> 'query_plan_ref' IS DISTINCT FROM (
                SELECT query_document ->> 'query_plan_ref'
                  FROM public.market_research_searchrun WHERE id = NEW.search_run_id
             )
             OR NEW.result_page_document ->> 'query_plan_hash' IS DISTINCT FROM (
                SELECT query_document ->> 'query_plan_hash'
                  FROM public.market_research_searchrun WHERE id = NEW.search_run_id
             )
             OR NEW.result_page_document ->> 'query_plan_artifact_ref' IS DISTINCT FROM (
                SELECT query_document ->> 'query_plan_artifact_ref'
                  FROM public.market_research_searchrun WHERE id = NEW.search_run_id
             )
             OR NEW.result_page_document ->> 'query_plan_artifact_hash' IS DISTINCT FROM (
                SELECT query_document ->> 'query_plan_artifact_hash'
                  FROM public.market_research_searchrun WHERE id = NEW.search_run_id
             )
             OR NEW.result_page_document ->> 'variant_id' IS DISTINCT FROM (
                SELECT query_document ->> 'variant_id'
                  FROM public.market_research_searchrun WHERE id = NEW.search_run_id
             )
             OR NEW.result_page_document ->> 'buyer_signal_type'
                IS DISTINCT FROM 'UNKNOWN'
             OR NEW.result_page_document ->> 'qualification_status'
                IS DISTINCT FROM 'UNVERIFIED'
          )
       )
       OR (
          NEW.result_page_document ->> 'contract_version'
             IS DISTINCT FROM 'live-account-discovery-contract-v2'
          AND (
             public.growth_jsonb_object_length(NEW.result_page_document) <> 23
             OR NOT NEW.result_page_document ?& ARRAY[
                'contract_version', 'query_id', 'provider_id', 'search_attempt_ref',
                'provider_binding_ref', 'request_nonce', 'provider_capabilities_hash',
                'query_hash', 'captured_at', 'response_receipt_key_id',
                'response_receipt_key_version', 'execution_mode', 'scenario_id',
                'observations', 'next_cursor', 'raw_hit_count', 'accepted_hit_count',
                'rejected_hit_count', 'rejection_reason_counts',
                'provider_response_hash', 'result_set_hash',
                'provider_receipt_payload_hash', 'provider_receipt_hmac'
             ]
             OR NEW.result_page_document ->> 'contract_version'
                IS DISTINCT FROM (
                   CASE WHEN attempt_operation_kind = 'ACCOUNT_DISCOVERY'
                        THEN 'live-account-discovery-contract-v1'
                        ELSE 'live-search-contract-v1' END
                )
          )
       )"""

_V1_CAPABILITY_FENCE = r"""OR NEW.result_page_document ->> 'provider_capabilities_hash'
          IS DISTINCT FROM binding_capability_hash"""
_VERSIONED_CAPABILITY_FENCE = r"""OR NEW.result_page_document ->> 'provider_capabilities_hash'
          IS DISTINCT FROM (
             CASE
                WHEN NEW.result_page_document ->> 'contract_version'
                     = 'live-account-discovery-contract-v2'
                THEN (
                   SELECT execution_request_document ->> 'provider_capabilities_hash'
                     FROM public.market_research_searchattempt
                    WHERE id = NEW.search_attempt_id
                )
                ELSE binding_capability_hash
             END
          )"""

_V1_SOURCE_POLICY_FENCE = r"""OR ref ->> 'authorization_basis'
                         IS DISTINCT FROM run_authorization_basis
                      OR ref ->> 'access_method' IS DISTINCT FROM run_access_method
                      OR ref ->> 'terms_content_hash'
                         IS DISTINCT FROM run_terms_content_hash"""
_VERSIONED_SOURCE_POLICY_FENCE = r"""OR (
                         NEW.result_page_document ->> 'contract_version'
                            = 'live-account-discovery-contract-v2'
                         AND (
                            ref ->> 'authorization_basis'
                               IS DISTINCT FROM 'PUBLIC_CORPORATE'
                            OR ref ->> 'access_method'
                               IS DISTINCT FROM 'PUBLIC_WEB'
                            OR ref ->> 'terms_content_hash'
                               !~ '^sha256:[a-f0-9]{64}$'
                         )
                      )
                      OR (
                         NEW.result_page_document ->> 'contract_version'
                            IS DISTINCT FROM 'live-account-discovery-contract-v2'
                         AND (
                            ref ->> 'authorization_basis'
                               IS DISTINCT FROM run_authorization_basis
                            OR ref ->> 'access_method'
                               IS DISTINCT FROM run_access_method
                            OR ref ->> 'terms_content_hash'
                               IS DISTINCT FROM run_terms_content_hash
                         )
                      )"""

_V1_SOURCE_URI_FENCE = r"""OR ref ->> 'source_uri'
                         !~ '^https://(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?::[0-9]{1,5})?/?$'"""
_VERSIONED_SOURCE_URI_FENCE = r"""OR (
                         NEW.result_page_document ->> 'contract_version'
                            IS DISTINCT FROM 'live-account-discovery-contract-v2'
                         AND ref ->> 'source_uri'
                            !~ '^https://(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?::[0-9]{1,5})?/?$'
                      )
                      OR (
                         NEW.result_page_document ->> 'contract_version'
                            = 'live-account-discovery-contract-v2'
                         AND ref ->> 'source_uri'
                            !~ '^https://(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?::[0-9]{1,5})?(?:/[^@?#[:space:]]*)?$'
                      )"""

for old, label in (
    (_V1_SCHEMA_FENCE, "page schema"),
    (_V1_CAPABILITY_FENCE, "capability hash"),
    (_V1_SOURCE_POLICY_FENCE, "source policy"),
    (_V1_SOURCE_URI_FENCE, "source URI"),
):
    if _BASE.count(old) != 1:
        raise RuntimeError(f"0017 {label} predicate drifted")

FORWARD_SQL = (
    _BASE.replace(_V1_SCHEMA_FENCE, _VERSIONED_SCHEMA_FENCE)
    .replace(_V1_CAPABILITY_FENCE, _VERSIONED_CAPABILITY_FENCE)
    .replace(_V1_SOURCE_POLICY_FENCE, _VERSIONED_SOURCE_POLICY_FENCE)
    .replace(_V1_SOURCE_URI_FENCE, _VERSIONED_SOURCE_URI_FENCE)
)

_V1_CANDIDATE_SOURCE_POLICY_FENCE = r"""OR ref ->> 'authorization_basis'
                   IS DISTINCT FROM run.authorization_basis
                OR ref ->> 'access_method' IS DISTINCT FROM run.access_method
                OR ref ->> 'terms_content_hash'
                   IS DISTINCT FROM binding.source_policy_document ->> 'terms_content_hash'"""
_VERSIONED_CANDIDATE_SOURCE_POLICY_FENCE = r"""OR (
                   page.result_page_document ->> 'contract_version'
                      = 'live-account-discovery-contract-v2'
                   AND (
                      ref ->> 'authorization_basis'
                         IS DISTINCT FROM 'PUBLIC_CORPORATE'
                      OR ref ->> 'access_method'
                         IS DISTINCT FROM 'PUBLIC_WEB'
                      OR ref ->> 'terms_content_hash'
                         !~ '^sha256:[a-f0-9]{64}$'
                   )
                )
                OR (
                   page.result_page_document ->> 'contract_version'
                      IS DISTINCT FROM 'live-account-discovery-contract-v2'
                   AND (
                      ref ->> 'authorization_basis'
                         IS DISTINCT FROM run.authorization_basis
                      OR ref ->> 'access_method' IS DISTINCT FROM run.access_method
                      OR ref ->> 'terms_content_hash'
                         IS DISTINCT FROM binding.source_policy_document
                            ->> 'terms_content_hash'
                   )
                )"""

if _CANDIDATE_BASE.count(_V1_CANDIDATE_SOURCE_POLICY_FENCE) != 1:
    raise RuntimeError("0017 candidate source policy predicate drifted")

CANDIDATE_FORWARD_SQL = _CANDIDATE_BASE.replace(
    _V1_CANDIDATE_SOURCE_POLICY_FENCE,
    _VERSIONED_CANDIDATE_SOURCE_POLICY_FENCE,
)


def install_account_discovery_v2_page_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        cursor.execute(CANDIDATE_FORWARD_SQL)
        scope._reanchor_broker_manifest(cursor, fence=fence)


def restore_v1_page_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    scope = import_module("market_research.migrations.0041_v3_query_plan_research_scope")
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_BASE)
        cursor.execute(_CANDIDATE_BASE)
        scope._reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0056_account_discovery_v2_receipt_lineage")]

    operations = [
        migrations.RunPython(
            install_account_discovery_v2_page_scope,
            reverse_code=restore_v1_page_scope,
        )
    ]
