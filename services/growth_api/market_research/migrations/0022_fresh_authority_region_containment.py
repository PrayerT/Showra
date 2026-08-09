# ruff: noqa: E501 — 内嵌 SQL 的函数声明行不可拆分（PostgreSQL 语法）。
"""区域包含语义同步到 dispatch 冻结校验（Demo/Pilot 路径）。

0021 只把包含语义修进 study 创建触发器（growth_enforce_market_research_study_
scope）：policy regions 是国粒度（CN），研究区域是省粒度（CN-JS），国粒度覆盖
省粒度。但 dispatch 时的 frozen authority 校验（growth_assert_network_dispatch_
authority_fresh_v2）里 source policy regions 仍是精确成员 `?`，导致已 BOUND 的
CN-JS 研究在 broker CLAIM 时被拒（Network dispatch frozen authority is not
usable）。

本迁移以 0016 版函数体为基础重装该函数，把 source policy regions 条件改为与
0021 一致的包含语义；随后重算 attestation authority manifest hash 并重锚到
attestation key（append-only 表，按 0016 模式在守卫触发器的单个更新窗口内
执行）。CLIAM/ISSUE/START 体内嵌的旧版定义是迁移重放时的死文本（0016 之后
独立 fresh 函数以最后落地者生效），不重放即无影响。

不可回退（reverse=noop）：与 0016 同模式，函数语义变更不属于可逆变更。
"""

from importlib import import_module

from django.db import migrations

FRESH_AUTHORITY_V2_SQL = r"""CREATE OR REPLACE FUNCTION public.growth_assert_network_dispatch_authority_fresh_v2(expected_organization_id uuid, expected_operation_key text, checked_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'public'
 SET row_security TO 'off'
AS $function$
DECLARE
    valid boolean;
BEGIN
    SELECT (
        study.lineage_state = 'BOUND'
        AND study.execution_mode = 'LIVE' AND NOT study.simulation
        AND study.organization_id = expected_organization_id
        AND study.admitted_at <= checked_at AND checked_at < study.expires_at
        AND run.execution_mode = 'LIVE' AND NOT run.simulation
        AND run.status = 'RUNNING'
        AND attempt.execution_mode = 'LIVE' AND NOT attempt.simulation
        AND attempt.status = 'RESERVED' AND attempt.network_started_at IS NULL
        AND checked_at < attempt.reservation_expires_at
        AND execution_grant.execution_mode = 'LIVE' AND NOT execution_grant.simulation
        AND execution_grant.status = 'ISSUED' AND execution_grant.consumed_at IS NULL
        AND execution_grant.consumed_by_worker = ''
        AND checked_at < execution_grant.expires_at
        AND execution_grant.capability_hash = public.growth_canonical_sha256(
            execution_grant.capability_document
        )
        -- intent (tenant scope audit) carries no execution_mode column; its
        -- LIVE lineage is enforced by the attempt/lease checks above.
        AND intent.operation_phase = 'ATTEMPT_DISPATCH'
        AND intent.operation_ref = attempt.operation_key
        -- lease (tenant access lease) carries no execution_mode column; its
        -- LIVE lineage is enforced by the attempt checks above.
        AND lease.issued_at <= intent.consumed_at
        AND intent.consumed_at <= checked_at AND checked_at < lease.expires_at
        AND admission.execution_mode = 'LIVE' AND NOT admission.simulation
        AND admission.organization_id = expected_organization_id
        AND admission.operation_scope = 'SEARCH_ONLY'
        AND admission.max_source_fetches = 0
        AND NOT admission.customer_side_effects
        AND NOT admission.customer_write_operations
        AND admission.issued_at <= checked_at AND checked_at < admission.expires_at
        AND admission.provider_binding_id = run.provider_binding_id
        AND admission.binding_fingerprint = study.search_provider_binding_hash
        AND binding.execution_mode = 'LIVE' AND NOT binding.simulation
        AND binding.organization_id = expected_organization_id
        AND NOT binding.customer_side_effects
        AND NOT binding.customer_write_operations
        AND NOT binding.persisted_personal_data
        AND binding.admitted_at <= checked_at
        AND (binding.expires_at IS NULL OR checked_at < binding.expires_at)
        AND (
            binding.source_policy_expires_at IS NULL
            OR checked_at < binding.source_policy_expires_at
        )
        AND study.search_provider_binding_id = binding.id
        AND study.provider_registry_snapshot_hash = binding.registry_snapshot_hash
        AND study.provider_capability_hash = binding.capability_hash
        AND study.source_policy_set_hash = binding.source_policy_set_hash
        AND study.source_policy_hash = binding.source_policy_hash
        AND study.network_policy_hash = binding.network_policy_hash
        AND study.search_provider_binding_hash = public.growth_canonical_sha256(
            jsonb_build_object(
                'access_method', binding.access_method,
                'authorization_basis', binding.authorization_basis,
                'binding_id', binding.id,
                'binding_version', binding.binding_version,
                'capability_hash', binding.capability_hash,
                'customer_side_effects', binding.customer_side_effects,
                'customer_write_operations', binding.customer_write_operations,
                'execution_mode', binding.execution_mode,
                'network_policy_hash', binding.network_policy_hash,
                'organization_id', binding.organization_id,
                'persisted_personal_data', binding.persisted_personal_data,
                'provider_contract_version', binding.provider_contract_version,
                'provider_id', binding.provider_id,
                'provider_version', binding.provider_version,
                'redaction_policy_version', binding.redaction_policy_version,
                'registry_snapshot_hash', binding.registry_snapshot_hash,
                'response_receipt_key_id', binding.response_receipt_key_id,
                'response_receipt_key_version', binding.response_receipt_key_version,
                'simulation', binding.simulation,
                'source_id', binding.source_id,
                'source_policy_hash', binding.source_policy_hash,
                'source_policy_id', binding.source_policy_id,
                'source_policy_set_hash', binding.source_policy_set_hash,
                'source_policy_version', binding.source_policy_version,
                'supports_fetch', binding.supports_fetch
            )
        )
        AND portfolio.execution_mode = 'LIVE' AND NOT portfolio.simulation
        AND portfolio.organization_id = expected_organization_id
        AND portfolio.content_hash = study.portfolio_snapshot_hash
        AND product.execution_mode = 'LIVE' AND NOT product.simulation
        AND product.organization_id = expected_organization_id
        AND product.portfolio_snapshot_id = portfolio.id
        AND product.content_hash = study.product_snapshot_hash
        AND product.content_hash = product.catalog_content_hash
        AND product.publication_status = 'PUBLISHED'
        AND product.catalog_created_at <= checked_at
        AND (product.capacity_snapshot ->> 'as_of')::timestamptz
            <= product.catalog_created_at
        AND (product.capacity_snapshot ->> 'valid_until')::timestamptz > checked_at
        AND checked_at - (product.capacity_snapshot ->> 'as_of')::timestamptz
            <= interval '90 days'
        AND (product.capacity_snapshot ->> 'valid_until')::timestamptz
            - (product.capacity_snapshot ->> 'as_of')::timestamptz
            <= interval '90 days'
        AND assessment.execution_mode = 'LIVE' AND NOT assessment.simulation
        AND assessment.organization_id = expected_organization_id
        AND assessment.status = 'READY'
        AND assessment.rule_bundle_version = 'STRICT_V2'
        AND study.readiness_rule_bundle_version = 'STRICT_V2'
        AND assessment.rule_bundle_version = study.readiness_rule_bundle_version
        AND assessment.content_hash = study.product_promotion_assessment_hash
        AND assessment.portfolio_snapshot_id = portfolio.id
        AND assessment.product_snapshot_id = product.id
        AND assessment.mandate_id = mandate.id
        AND assessment.mandate_version = study.mandate_version
        AND assessment.team_run_id = portfolio.team_run_id
        AND public.growth_live_shadow_assessment_gates_pass(
            assessment.id, expected_organization_id
        )
        AND hypothesis.execution_mode = 'LIVE' AND NOT hypothesis.simulation
        AND hypothesis.organization_id = expected_organization_id
        AND hypothesis.status = 'SELECTED'
        AND jsonb_array_length(hypothesis.stale_reason_codes) = 0
        AND hypothesis.content_hash = study.product_market_hypothesis_hash
        AND hypothesis.version = study.product_market_hypothesis_version
        AND hypothesis.portfolio_snapshot_id = portfolio.id
        AND hypothesis.product_snapshot_id = product.id
        AND hypothesis.product_promotion_assessment_id = assessment.id
        AND hypothesis.mandate_id = mandate.id
        AND hypothesis.mandate_version = study.mandate_version
        AND hypothesis.team_id = runtime.team_id
        AND jsonb_typeof(hypothesis.product_market_gates) = 'array'
        AND jsonb_array_length(hypothesis.product_market_gates) > 0
        AND NOT EXISTS (
            SELECT 1
             FROM jsonb_array_elements(hypothesis.product_market_gates) AS gate(value)
             WHERE jsonb_typeof(gate.value) <> 'object'
                OR jsonb_typeof(gate.value -> 'gate_code') <> 'string'
                OR coalesce(gate.value ->> 'gate_code', '') = ''
                OR gate.value ->> 'outcome' <> 'PASS'
                OR jsonb_typeof(gate.value -> 'reason_codes') <> 'array'
                OR jsonb_array_length(gate.value -> 'reason_codes') <> 0
        )
        AND (
            SELECT count(DISTINCT gate.value ->> 'gate_code')
              FROM jsonb_array_elements(hypothesis.product_market_gates) AS gate(value)
        ) = jsonb_array_length(hypothesis.product_market_gates)
        AND mandate.execution_mode = 'LIVE'
        AND mandate.organization_id = expected_organization_id
        AND mandate.version = study.mandate_version
        AND mandate.status = 'ACTIVE'
        AND mandate.activated_at IS NOT NULL
        AND mandate.effective_from <= checked_at
        AND (mandate.expires_at IS NULL OR checked_at < mandate.expires_at)
        AND (
            mandate.allowed_product_ids IS NULL
            OR (
                public.growth_jsonb_text_list_valid_v1(
                    mandate.allowed_product_ids, true
                )
                AND mandate.allowed_product_ids ? product.catalog_product_id::text
            )
        )
        AND public.growth_jsonb_text_list_valid_v1(
            mandate.excluded_product_ids, true
        )
        AND NOT (mandate.excluded_product_ids ? product.catalog_product_id::text)
        AND public.growth_jsonb_text_list_valid_v1(mandate.allowed_regions, false)
        AND mandate.allowed_regions ? hypothesis.geographic_region
        AND public.growth_jsonb_text_list_valid_v1(mandate.blocked_regions, true)
        AND NOT (mandate.blocked_regions ? hypothesis.geographic_region)
        AND public.growth_jsonb_text_list_valid_v1(mandate.blocked_industries, true)
        AND NOT (mandate.blocked_industries ? hypothesis.downstream_industry)
        AND public.growth_jsonb_text_list_valid_v1(
            mandate.allowed_account_types, false
        )
        AND mandate.allowed_account_types ? hypothesis.target_account_type
        AND public.growth_jsonb_text_list_valid_v1(mandate.allowed_channels, true)
        AND (
            (
                jsonb_array_length(mandate.allowed_channels) > 0
                AND mandate.allowed_channels ? hypothesis.preferred_channel
            )
            OR (
                jsonb_array_length(mandate.allowed_channels) = 0
                AND hypothesis.preferred_channel = 'NO_OUTBOUND_CHANNEL'
            )
        )
        AND (product.commercial_constraints ->> 'constraints_known')::boolean
        AND public.growth_jsonb_text_list_valid_v1(
            product.commercial_constraints -> 'allowed_regions', false
        )
        AND product.commercial_constraints -> 'allowed_regions'
            ? hypothesis.geographic_region
        AND EXISTS (
            SELECT 1
              FROM jsonb_array_elements_text(
                  product.commercial_constraints -> 'allowed_regions'
              ) AS region(value)
             WHERE mandate.allowed_regions ? region.value
        )
        AND runtime.execution_mode = 'LIVE' AND NOT runtime.simulation
        AND runtime.organization_id = expected_organization_id
        AND runtime.mandate_id = mandate.id
        AND runtime.mandate_version = study.mandate_version
        AND runtime.execution_profile = 'LIVE_SHADOW'
        AND runtime.desired_state = 'RUNNING'
        AND runtime.observed_state = 'RUNNING'
        AND runtime.activation_epoch = study.runtime_activation_epoch
        AND runtime.generation = study.runtime_generation
        AND study.research_scope_document = jsonb_build_object(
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
        AND study.research_scope_hash = public.growth_canonical_sha256(
            study.research_scope_document
        )
        AND jsonb_typeof(binding.source_policy_document -> 'allowed_purposes') = 'array'
        AND binding.source_policy_document -> 'allowed_purposes'
            ? 'buyer-evidence-research'
        AND jsonb_typeof(binding.source_policy_document -> 'prohibited_purposes') = 'array'
        AND NOT (
            binding.source_policy_document -> 'prohibited_purposes'
            ? 'buyer-evidence-research'
        )
        AND jsonb_typeof(binding.source_policy_document -> 'regions') = 'array'
        AND EXISTS (
            SELECT 1
              FROM jsonb_array_elements_text(
                  binding.source_policy_document -> 'regions'
              ) AS covered_region
             WHERE covered_region = hypothesis.geographic_region
                OR (covered_region NOT LIKE '%-%'
                    AND hypothesis.geographic_region LIKE covered_region || '-%')
        )
        AND NOT EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccesslease AS newer
             WHERE newer.organization_id = expected_organization_id
               AND newer.operation_ref = expected_operation_key
               AND newer.operation_phase = 'ATTEMPT_DISPATCH'
               AND newer.revocation_epoch > lease.revocation_epoch
        )
        AND NOT EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revoked
             WHERE revoked.lease_id = lease.id
               AND revoked.revocation_epoch >= lease.revocation_epoch
               AND revoked.revoked_at <= checked_at
        )
    ) INTO valid
      FROM public.market_research_searchattempt AS attempt
      JOIN public.market_research_searchrun AS run ON run.id = attempt.search_run_id
      JOIN public.market_research_liveshadowstudy AS study ON study.id = run.study_id
      JOIN public.market_research_searchexecutiongrant AS execution_grant
        ON execution_grant.search_attempt_id = attempt.id
      JOIN public.market_research_liveshadowtenantscopeaudit AS intent
        ON intent.search_attempt_id = attempt.id
       AND intent.operation_ref = expected_operation_key
       AND intent.operation_phase = 'ATTEMPT_DISPATCH'
      JOIN public.market_research_liveshadowtenantaccesslease AS lease
        ON lease.id = intent.lease_id
      JOIN public.market_research_searchprovideradmission AS admission
        ON admission.id = attempt.provider_admission_id
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = run.provider_binding_id
      JOIN public.portfolio_portfoliosnapshot AS portfolio
        ON portfolio.id = study.portfolio_snapshot_id
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = study.product_snapshot_id
      JOIN public.portfolio_productpromotionassessment AS assessment
        ON assessment.id = study.product_promotion_assessment_id
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = study.product_market_hypothesis_id
      JOIN public.teams_growthmandate AS mandate ON mandate.id = study.mandate_id
      JOIN public.team_runtime_teamruntimebinding AS runtime
        ON runtime.id = study.runtime_binding_id
     WHERE attempt.organization_id = expected_organization_id
       AND attempt.operation_key = expected_operation_key;
    IF valid IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Network dispatch frozen authority is not usable'
            USING ERRCODE = '23514';
    END IF;
END;
$function$

"""


def apply_fresh_authority_region_containment(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FRESH_AUTHORITY_V2_SQL)
        cursor.execute(fence.BROKER_AUTHORITY_MANIFEST_HASH_SQL)
        row = cursor.fetchone()
        if not row or row[0] is None:
            raise RuntimeError(
                "broker authority manifest recompute returned NULL; "
                "refusing to overwrite the attestation key"
            )
        key_table = fence.BROKER_ATTESTATION_KEY_TABLE
        guard_trigger = "growth_live_shadow_broker_attestation_key_append_only_v1"
        cursor.execute(f"ALTER TABLE {key_table} DISABLE TRIGGER {guard_trigger}")
        cursor.execute(
            f"UPDATE {key_table} SET authority_manifest_hash = %s",
            [row[0]],
        )
        cursor.execute(f"ALTER TABLE {key_table} ENABLE TRIGGER {guard_trigger}")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0021_study_scope_region_containment"),
    ]

    operations = [
        migrations.RunPython(
            apply_fresh_authority_region_containment,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
