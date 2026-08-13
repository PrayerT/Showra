# ruff: noqa: E501 — PostgreSQL trigger definitions are intentionally kept verbatim.
"""Freeze V3 Agent QueryPlan terms/window in canonical Study scope.

V1 scope remains byte-for-byte compatible.  The new v2 scope is accepted only
when its QueryPlan ref/hash matches the already-frozen multiround authority and
its publication window ends no later than the first scheduled round.
"""

from __future__ import annotations

from importlib import import_module

from django.db import migrations

AUTHORITY_V1_KEYS = r"""'schema_version', 'authority_ref', 'base_exact_preparation_ref',
            'base_exact_preparation_receipt_hash',
            'base_exact_preparation_request_hash', 'base_study_plan_ref',
            'base_study_plan_hash', 'mandate_ref', 'mandate_version',
            'mandate_content_hash', 'official_research_cycle_authority_ref',
            'official_research_cycle_authority_hash',
            'official_research_cycle_authority_document', 'query_plan_ref',
            'query_plan_hash', 'query_plan_artifact_ref',
            'query_plan_artifact_hash', 'query_plan_application_ref',
            'query_plan_application_hash',
            'query_plan_application_service_version',
            'query_plan_application_policy_version', 'risk_review_artifact_ref',
            'risk_review_hash', 'risk_review_application_ref',
            'risk_review_application_hash',
            'risk_review_application_service_version',
            'risk_review_application_policy_version', 'product_snapshot_ref',
            'product_snapshot_hash', 'provider_binding_ref',
            'provider_binding_fingerprint', 'source_policy_hash',
            'network_policy_hash', 'geographic_regions', 'planned_round_count',
            'scheduled_rounds', 'followup_round_count',
            'followup_operation_kind', 'followup_query_authority',
            'followup_region_policy', 'followup_product_policy',
            'followup_provider_policy', 'max_followup_pages',
            'budget_limit_micros', 'customer_side_effect_count',
            'external_write_count'"""

AUTHORITY_SCOPE_V2_KEYS = r"""'approved_query_plan_scope_document',
            'approved_query_plan_scope_hash'"""

AUTHORITY_VERSIONED_KEYSET_PREDICATE = rf"""OR (
            (
                NEW.research_scope_document ->> 'schema_version'
                    = 'live-shadow-research-scope-v1'
                AND public.growth_jsonb_object_length(authority) = 46
                AND authority ?& ARRAY[
                    {AUTHORITY_V1_KEYS}
                ]
                AND NOT authority ? 'approved_query_plan_scope_document'
                AND NOT authority ? 'approved_query_plan_scope_hash'
            )
            OR (
                NEW.research_scope_document ->> 'schema_version'
                    = 'live-shadow-research-scope-v2'
                AND public.growth_jsonb_object_length(authority) = 48
                AND authority ?& ARRAY[
                    {AUTHORITY_V1_KEYS},
                    {AUTHORITY_SCOPE_V2_KEYS}
                ]
                AND jsonb_typeof(
                    authority -> 'approved_query_plan_scope_document'
                ) = 'object'
                AND public.growth_jsonb_object_length(
                    authority -> 'approved_query_plan_scope_document'
                ) = 6
                AND authority -> 'approved_query_plan_scope_document' ?& ARRAY[
                    'query_plan_ref', 'query_plan_hash', 'product_terms',
                    'application_terms', 'published_after', 'published_before'
                ]
                AND authority -> 'approved_query_plan_scope_document'
                    = jsonb_build_object(
                        'query_plan_ref',
                            NEW.research_scope_document -> 'query_plan_ref',
                        'query_plan_hash',
                            NEW.research_scope_document -> 'query_plan_hash',
                        'product_terms',
                            NEW.research_scope_document -> 'product_terms',
                        'application_terms',
                            NEW.research_scope_document -> 'application_terms',
                        'published_after',
                            NEW.research_scope_document -> 'published_after',
                        'published_before',
                            NEW.research_scope_document -> 'published_before'
                    )
                AND authority ->> 'approved_query_plan_scope_hash'
                    = public.growth_canonical_sha256(
                        authority -> 'approved_query_plan_scope_document'
                    )
                AND authority ->> 'query_plan_ref'
                    = authority -> 'approved_query_plan_scope_document'
                        ->> 'query_plan_ref'
                AND authority ->> 'query_plan_hash'
                    = authority -> 'approved_query_plan_scope_document'
                        ->> 'query_plan_hash'
            )
       ) IS NOT TRUE
       """

STUDY_SCOPE_V2_PREDICATE = r"""AND jsonb_typeof(NEW.research_scope_document) = 'object'
           AND public.growth_canonical_sha256(NEW.research_scope_document)
               = NEW.research_scope_hash
           AND NEW.research_scope_document ->> 'hypothesis_ref' = hypothesis.id::text
           AND NEW.research_scope_document ->> 'product_snapshot_ref' = product.id::text
           AND NEW.research_scope_document ->> 'application_scenario'
               = hypothesis.application_scenario
           AND NEW.research_scope_document ->> 'target_account_type'
               = hypothesis.target_account_type
           AND NEW.research_scope_document ->> 'source_id' = provider.source_id
           AND NEW.research_scope_document ->> 'research_purpose'
               = 'buyer-evidence-research'
           AND jsonb_typeof(provider.source_policy_document -> 'allowed_purposes') = 'array'
           AND provider.source_policy_document -> 'allowed_purposes'
               @> '["buyer-evidence-research"]'::jsonb
           AND jsonb_typeof(provider.source_policy_document -> 'prohibited_purposes') = 'array'
           AND NOT provider.source_policy_document -> 'prohibited_purposes'
               @> '["buyer-evidence-research"]'::jsonb
           AND jsonb_typeof(provider.source_policy_document -> 'regions') = 'array'
           AND EXISTS (
                SELECT 1
                  FROM jsonb_array_elements_text(
                           provider.source_policy_document -> 'regions'
                       ) AS covered_region
                 WHERE covered_region = hypothesis.geographic_region
                    OR (covered_region NOT LIKE '%-%'
                        AND hypothesis.geographic_region LIKE covered_region || '-%')
           )
           AND NEW.research_scope_document -> 'geographic_regions'
               = jsonb_build_array(hypothesis.geographic_region)
           AND (
                (
                    public.growth_jsonb_object_length(NEW.research_scope_document) = 10
                    AND NEW.research_scope_document ->> 'schema_version'
                        = 'live-shadow-research-scope-v1'
                    AND NEW.research_scope_document ?& ARRAY[
                        'schema_version', 'hypothesis_ref', 'product_snapshot_ref',
                        'application_scenario', 'target_account_type', 'geographic_regions',
                        'source_id', 'research_purpose', 'product_terms', 'application_terms'
                    ]
                    AND NEW.research_scope_document -> 'product_terms'
                        = jsonb_build_array(product.product_name)
                    AND NEW.research_scope_document -> 'application_terms'
                        = jsonb_build_array(hypothesis.application_scenario)
                )
                OR
                (
                    public.growth_jsonb_object_length(NEW.research_scope_document) = 14
                    AND NEW.research_scope_document ->> 'schema_version'
                        = 'live-shadow-research-scope-v2'
                    AND NEW.research_scope_document ?& ARRAY[
                        'schema_version', 'hypothesis_ref', 'product_snapshot_ref',
                        'application_scenario', 'target_account_type', 'geographic_regions',
                        'source_id', 'research_purpose', 'product_terms', 'application_terms',
                        'query_plan_ref', 'query_plan_hash', 'published_after', 'published_before'
                    ]
                    AND length(NEW.research_scope_document ->> 'query_plan_ref') BETWEEN 1 AND 256
                    AND NEW.research_scope_document ->> 'query_plan_hash' ~ '^[a-f0-9]{64}$'
                    AND NEW.multiround_authority_document ->> 'schema_version'
                        = 'showra.growth.live-research-study-schedule-extension.v2'
                    AND NEW.multiround_authority_document
                        -> 'approved_query_plan_scope_document'
                        = jsonb_build_object(
                            'query_plan_ref', NEW.research_scope_document -> 'query_plan_ref',
                            'query_plan_hash', NEW.research_scope_document -> 'query_plan_hash',
                            'product_terms', NEW.research_scope_document -> 'product_terms',
                            'application_terms', NEW.research_scope_document -> 'application_terms',
                            'published_after', NEW.research_scope_document -> 'published_after',
                            'published_before', NEW.research_scope_document -> 'published_before'
                        )
                    AND NEW.multiround_authority_document
                        ->> 'approved_query_plan_scope_hash'
                        = public.growth_canonical_sha256(
                            NEW.multiround_authority_document
                            -> 'approved_query_plan_scope_document'
                        )
                    AND public.growth_jsonb_text_list_valid_v1(
                        NEW.research_scope_document -> 'product_terms', false
                    )
                    AND jsonb_array_length(
                        NEW.research_scope_document -> 'product_terms'
                    ) <= 8
                    AND (
                        SELECT count(DISTINCT item #>> '{}')
                          FROM jsonb_array_elements(
                              NEW.research_scope_document -> 'product_terms'
                          ) AS term(item)
                    ) = jsonb_array_length(NEW.research_scope_document -> 'product_terms')
                    AND public.growth_jsonb_text_list_valid_v1(
                        NEW.research_scope_document -> 'application_terms', false
                    )
                    AND jsonb_array_length(
                        NEW.research_scope_document -> 'application_terms'
                    ) <= 8
                    AND (
                        SELECT count(DISTINCT item #>> '{}')
                          FROM jsonb_array_elements(
                              NEW.research_scope_document -> 'application_terms'
                          ) AS term(item)
                    ) = jsonb_array_length(NEW.research_scope_document -> 'application_terms')
                    AND (NEW.research_scope_document ->> 'published_after')::timestamptz
                        < (NEW.research_scope_document ->> 'published_before')::timestamptz
                    AND (NEW.research_scope_document ->> 'published_before')::timestamptz
                        <= (NEW.schedule_document -> 'rounds' -> 0 ->> 'scheduled_for')::timestamptz
                )
           );"""


FRESH_SCOPE_V2_PREDICATE = r"""AND (
            study.research_scope_document = jsonb_build_object(
                'schema_version', 'live-shadow-research-scope-v1',
                'hypothesis_ref', hypothesis.id::text,
                'product_snapshot_ref', product.id::text,
                'application_scenario', hypothesis.application_scenario,
                'target_account_type', hypothesis.target_account_type,
                'geographic_regions', jsonb_build_array(hypothesis.geographic_region),
                'source_id', binding.source_id,
                'research_purpose', 'buyer-evidence-research',
                'product_terms', jsonb_build_array(product.product_name),
                'application_terms', jsonb_build_array(hypothesis.application_scenario)
            )
            OR (
                public.growth_jsonb_object_length(study.research_scope_document) = 14
                AND study.research_scope_document ->> 'schema_version'
                    = 'live-shadow-research-scope-v2'
                AND study.research_scope_document ->> 'hypothesis_ref' = hypothesis.id::text
                AND study.research_scope_document ->> 'product_snapshot_ref' = product.id::text
                AND study.research_scope_document ->> 'application_scenario'
                    = hypothesis.application_scenario
                AND study.research_scope_document ->> 'target_account_type'
                    = hypothesis.target_account_type
                AND study.research_scope_document -> 'geographic_regions'
                    = jsonb_build_array(hypothesis.geographic_region)
                AND study.research_scope_document ->> 'source_id' = binding.source_id
                AND study.research_scope_document ->> 'research_purpose'
                    = 'buyer-evidence-research'
                AND study.multiround_authority_document ->> 'schema_version'
                    = 'showra.growth.live-research-study-schedule-extension.v2'
                AND study.multiround_authority_document
                    -> 'approved_query_plan_scope_document'
                    = jsonb_build_object(
                        'query_plan_ref', study.research_scope_document -> 'query_plan_ref',
                        'query_plan_hash', study.research_scope_document -> 'query_plan_hash',
                        'product_terms', study.research_scope_document -> 'product_terms',
                        'application_terms', study.research_scope_document -> 'application_terms',
                        'published_after', study.research_scope_document -> 'published_after',
                        'published_before', study.research_scope_document -> 'published_before'
                    )
                AND study.multiround_authority_document
                    ->> 'approved_query_plan_scope_hash'
                    = public.growth_canonical_sha256(
                        study.multiround_authority_document
                        -> 'approved_query_plan_scope_document'
                    )
                AND run.query_document -> 'product_terms'
                    = study.research_scope_document -> 'product_terms'
                AND run.query_document -> 'application_terms'
                    = study.research_scope_document -> 'application_terms'
                AND run.query_document ->> 'published_after'
                    = study.research_scope_document ->> 'published_after'
                AND run.query_document ->> 'published_before'
                    = study.research_scope_document ->> 'published_before'
                AND (study.research_scope_document ->> 'published_after')::timestamptz
                    < (study.research_scope_document ->> 'published_before')::timestamptz
                AND (study.research_scope_document ->> 'published_before')::timestamptz
                    <= run.scheduled_for
            )
        )"""

SEARCH_RUN_SCOPE_V2_WINDOW_PREDICATE = r"""AND NEW.query_document -> 'product_terms'
           = study.research_scope_document -> 'product_terms'
       AND (
            study.research_scope_document ->> 'schema_version'
                IS DISTINCT FROM 'live-shadow-research-scope-v2'
            OR (
                NEW.query_document ->> 'published_after'
                    = study.research_scope_document ->> 'published_after'
                AND NEW.query_document ->> 'published_before'
                    = study.research_scope_document ->> 'published_before'
            )
       );"""


def _multiround_authority_guard_v3() -> str:
    previous = import_module(
        "market_research.migrations.0033_related_target_discovery_v1"
    ).STUDY_AUTHORITY_GUARD_SQL
    function_name = "growth_guard_study_multiround_authority_v2"
    if previous.count(function_name) != 2:
        raise RuntimeError("0033 Study multiround authority function reference drifted")
    previous = previous.replace(
        function_name,
        "growth_guard_study_multiround_authority_v3",
    )
    start_marker = (
        "OR public.growth_jsonb_object_length(authority) <> 46\n       OR NOT authority ?& ARRAY["
    )
    end_marker = "OR NEW.multiround_authority_hash IS DISTINCT FROM"
    if previous.count(start_marker) != 1 or previous.count(end_marker) != 1:
        raise RuntimeError("0033 Study multiround authority keyset predicate drifted")
    start = previous.index(start_marker)
    end = previous.index(end_marker, start)
    return previous[:start] + AUTHORITY_VERSIONED_KEYSET_PREDICATE + previous[end:]


def _study_scope_function_v2() -> str:
    previous = import_module(
        "market_research.migrations.0021_study_scope_region_containment"
    ).STUDY_SCOPE_FN
    start = previous.index("AND jsonb_typeof(NEW.research_scope_document) = 'object'")
    end_marker = (
        "AND NEW.research_scope_document -> 'application_terms'\n"
        "               = jsonb_build_array(hypothesis.application_scenario);"
    )
    end = previous.index(end_marker, start) + len(end_marker)
    return previous[:start] + STUDY_SCOPE_V2_PREDICATE + previous[end:]


def _fresh_authority_function_v2() -> str:
    previous = import_module(
        "market_research.migrations.0022_fresh_authority_region_containment"
    ).FRESH_AUTHORITY_V2_SQL
    start = previous.index("AND study.research_scope_document = jsonb_build_object(")
    end_marker = "        )\n        AND study.research_scope_hash"
    end = previous.index(end_marker, start) + len("        )")
    return previous[:start] + FRESH_SCOPE_V2_PREDICATE + previous[end:]


def _search_run_scope_function_v3() -> str:
    previous = import_module(
        "market_research.migrations.0038_related_entity_short_name_validation_v1"
    ).TARGET_SEARCH_RUN_SCOPE_V2_SQL
    marker = r"""AND NEW.query_document -> 'product_terms'
           = study.research_scope_document -> 'product_terms';"""
    if previous.count(marker) != 1:
        raise RuntimeError("0038 SearchRun scope product predicate drifted")
    return previous.replace(marker, SEARCH_RUN_SCOPE_V2_WINDOW_PREDICATE)


def _reanchor_broker_manifest(cursor, *, fence) -> None:
    cursor.execute(fence.BROKER_AUTHORITY_MANIFEST_HASH_SQL)
    row = cursor.fetchone()
    if not row or row[0] is None:
        raise RuntimeError("broker authority manifest recompute returned NULL")
    key_table = fence.BROKER_ATTESTATION_KEY_TABLE
    guard_trigger = "growth_live_shadow_broker_attestation_key_append_only_v1"
    cursor.execute(f"ALTER TABLE {key_table} DISABLE TRIGGER {guard_trigger}")
    cursor.execute(
        f"UPDATE {key_table} SET authority_manifest_hash = %s",
        [row[0]],
    )
    cursor.execute(f"ALTER TABLE {key_table} ENABLE TRIGGER {guard_trigger}")


def apply_v3_query_plan_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_multiround_authority_guard_v3())
        cursor.execute(_study_scope_function_v2())
        cursor.execute(_search_run_scope_function_v3())
        cursor.execute(_fresh_authority_function_v2())
        _reanchor_broker_manifest(cursor, fence=fence)


def reverse_v3_query_plan_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    previous_study = import_module("market_research.migrations.0021_study_scope_region_containment")
    previous_fresh = import_module(
        "market_research.migrations.0022_fresh_authority_region_containment"
    )
    previous_multiround = import_module(
        "market_research.migrations.0033_related_target_discovery_v1"
    )
    previous_run_scope = import_module(
        "market_research.migrations.0038_related_entity_short_name_validation_v1"
    )
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1
                  FROM public.market_research_liveshadowstudy
                 WHERE research_scope_document ->> 'schema_version'
                       = 'live-shadow-research-scope-v2'
            )
            """
        )
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse V3 QueryPlan scope while scope-v2 Studies exist")
        cursor.execute(previous_multiround.STUDY_AUTHORITY_GUARD_SQL)
        cursor.execute(previous_study.STUDY_SCOPE_FN)
        cursor.execute(previous_run_scope.TARGET_SEARCH_RUN_SCOPE_V2_SQL)
        cursor.execute(previous_fresh.FRESH_AUTHORITY_V2_SQL)
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_guard_study_multiround_authority_v3()"
        )
        _reanchor_broker_manifest(cursor, fence=fence)


class Migration(migrations.Migration):
    dependencies = [("market_research", "0040_live_worker_exact_preparation_absence_capability")]

    operations = [
        migrations.RunPython(
            apply_v3_query_plan_scope,
            reverse_code=reverse_v3_query_plan_scope,
        )
    ]
