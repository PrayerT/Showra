"""Live Shadow study scope: region containment semantics.

``growth_enforce_market_research_study_scope`` 冻结研究区域时必须与模型层
``policy_covers_region`` 保持一致：国粒度 policy（CN）覆盖省粒度研究区域
（CN-JS）。0009 的 ``@>`` 精确成员检查拒绝被国粒度覆盖的省粒度区域，与
模型 clean 校验不一致；本迁移以包含语义重写该函数。

reverse 沿用 0009 的 fail-closed 模式（不可逆，reversal 会阻塞执行）。
"""

from django.db import migrations

STUDY_SCOPE_FN = r"""CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_study_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.portfolio_productsnapshot AS product
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = 'LIVE'
      JOIN public.team_runtime_teamruntimebinding AS runtime
        ON runtime.id = NEW.runtime_binding_id
       AND runtime.organization_id = NEW.organization_id
       AND runtime.execution_mode = 'LIVE'
       AND NOT runtime.simulation
       AND runtime.execution_profile = 'LIVE_SHADOW'
       AND runtime.mandate_id = mandate.id
       AND runtime.mandate_version = NEW.mandate_version
       AND runtime.activation_epoch = NEW.runtime_activation_epoch
       AND runtime.generation = NEW.runtime_generation
     WHERE product.id = NEW.product_snapshot_id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = 'LIVE'
       AND NOT product.simulation
       AND product.content_hash = NEW.product_snapshot_hash
       AND mandate.version = NEW.mandate_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LiveShadowStudy product/mandate/runtime lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF public.growth_canonical_sha256(NEW.schedule_document)
       IS DISTINCT FROM NEW.schedule_hash
       OR NEW.customer_side_effects
       OR NEW.expires_at <= NEW.admitted_at THEN
        RAISE EXCEPTION 'LiveShadowStudy frozen schedule or safety fields invalid'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.study_key !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
       OR NEW.study_key ~* '[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}'
       OR NEW.study_key ~ '(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$)' THEN
        RAISE EXCEPTION 'LiveShadowStudy key is not an opaque identifier'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.lineage_state = 'LEGACY_BLOCKED' THEN
        IF TG_OP = 'INSERT' THEN
            RAISE EXCEPTION 'New LiveShadowStudy rows require BOUND lineage'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.lineage_state IS DISTINCT FROM 'LEGACY_BLOCKED' THEN
            RAISE EXCEPTION 'LiveShadowStudy lineage state is immutable'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.lineage_state = 'BOUND' THEN
        PERFORM 1
          FROM public.portfolio_portfoliosnapshot AS portfolio
          JOIN public.portfolio_productsnapshot AS product
            ON product.id = NEW.product_snapshot_id
           AND product.portfolio_snapshot_id = portfolio.id
           AND product.organization_id = NEW.organization_id
           AND product.execution_mode = 'LIVE'
           AND NOT product.simulation
           AND product.content_hash = NEW.product_snapshot_hash
          JOIN public.portfolio_productpromotionassessment AS assessment
            ON assessment.id = NEW.product_promotion_assessment_id
           AND assessment.organization_id = NEW.organization_id
           AND assessment.execution_mode = 'LIVE'
           AND NOT assessment.simulation
           AND assessment.status = 'READY'
           AND assessment.content_hash = NEW.product_promotion_assessment_hash
           AND assessment.portfolio_snapshot_id = portfolio.id
           AND assessment.product_snapshot_id = product.id
           AND assessment.mandate_id = NEW.mandate_id
           AND assessment.mandate_version = NEW.mandate_version
           AND assessment.rule_bundle_version = NEW.readiness_rule_bundle_version
           AND assessment.rule_bundle_version = 'STRICT_V2'
           AND jsonb_typeof(assessment.gate_result_ids) = 'array'
           AND jsonb_array_length(assessment.gate_result_ids) > 0
           AND public.growth_live_shadow_assessment_gates_pass(
                assessment.id, NEW.organization_id
           )
          JOIN public.portfolio_productmarkethypothesis AS hypothesis
            ON hypothesis.id = NEW.product_market_hypothesis_id
           AND hypothesis.organization_id = NEW.organization_id
           AND hypothesis.execution_mode = 'LIVE'
           AND NOT hypothesis.simulation
           AND hypothesis.status = 'SELECTED'
           AND hypothesis.content_hash = NEW.product_market_hypothesis_hash
           AND hypothesis.version = NEW.product_market_hypothesis_version
           AND hypothesis.portfolio_snapshot_id = portfolio.id
           AND hypothesis.product_snapshot_id = product.id
           AND hypothesis.product_promotion_assessment_id = assessment.id
           AND hypothesis.mandate_id = NEW.mandate_id
           AND hypothesis.mandate_version = NEW.mandate_version
           AND hypothesis.stale_reason_codes = '[]'::jsonb
          JOIN public.market_research_searchproviderbinding AS provider
            ON provider.id = NEW.search_provider_binding_id
           AND provider.organization_id = NEW.organization_id
           AND provider.execution_mode = 'LIVE'
           AND NOT provider.simulation
           AND provider.registry_snapshot_hash = NEW.provider_registry_snapshot_hash
           AND provider.capability_hash = NEW.provider_capability_hash
           AND provider.source_policy_set_hash = NEW.source_policy_set_hash
           AND provider.source_policy_hash = NEW.source_policy_hash
           AND provider.network_policy_hash = NEW.network_policy_hash
           AND provider.admitted_at <= NEW.admitted_at
           AND (provider.expires_at IS NULL OR provider.expires_at >= NEW.expires_at)
           AND (provider.source_policy_expires_at IS NULL
                OR provider.source_policy_expires_at >= NEW.expires_at)
           AND NOT provider.customer_side_effects
           AND NOT provider.customer_write_operations
           AND NOT provider.persisted_personal_data
         WHERE portfolio.id = NEW.portfolio_snapshot_id
           AND portfolio.organization_id = NEW.organization_id
           AND portfolio.execution_mode = 'LIVE'
           AND NOT portfolio.simulation
           AND portfolio.content_hash = NEW.portfolio_snapshot_hash
           AND public.growth_canonical_sha256(jsonb_build_object(
                'access_method', provider.access_method,
                'authorization_basis', provider.authorization_basis,
                'binding_id', provider.id,
                'binding_version', provider.binding_version,
                'capability_hash', provider.capability_hash,
                'customer_side_effects', provider.customer_side_effects,
                'customer_write_operations', provider.customer_write_operations,
                'execution_mode', provider.execution_mode,
                'network_policy_hash', provider.network_policy_hash,
                'organization_id', provider.organization_id,
                'persisted_personal_data', provider.persisted_personal_data,
                'provider_contract_version', provider.provider_contract_version,
                'provider_id', provider.provider_id,
                'provider_version', provider.provider_version,
                'redaction_policy_version', provider.redaction_policy_version,
                'registry_snapshot_hash', provider.registry_snapshot_hash,
                'response_receipt_key_id', provider.response_receipt_key_id,
                'response_receipt_key_version', provider.response_receipt_key_version,
                'simulation', provider.simulation,
                'source_id', provider.source_id,
                'source_policy_hash', provider.source_policy_hash,
                'source_policy_id', provider.source_policy_id,
                'source_policy_set_hash', provider.source_policy_set_hash,
                'source_policy_version', provider.source_policy_version,
                'supports_fetch', provider.supports_fetch
           )) = NEW.search_provider_binding_hash
           AND jsonb_typeof(hypothesis.product_market_gates) = 'array'
           AND jsonb_array_length(hypothesis.product_market_gates) > 0
           AND NOT EXISTS (
                SELECT 1
                  FROM jsonb_array_elements(hypothesis.product_market_gates) AS gate
                 WHERE jsonb_typeof(gate) <> 'object'
                    OR COALESCE(gate ->> 'gate_code', '') = ''
                    OR gate ->> 'outcome' IS DISTINCT FROM 'PASS'
                    OR gate -> 'reason_codes' IS DISTINCT FROM '[]'::jsonb
           )
           AND (
                SELECT count(DISTINCT gate ->> 'gate_code')
                  FROM jsonb_array_elements(hypothesis.product_market_gates) AS gate
           ) = jsonb_array_length(hypothesis.product_market_gates)
           AND jsonb_typeof(NEW.research_scope_document) = 'object'
           AND public.growth_jsonb_object_length(NEW.research_scope_document) = 10
           AND NEW.research_scope_document ?& ARRAY[
                'schema_version', 'hypothesis_ref', 'product_snapshot_ref', 'application_scenario',
                'target_account_type', 'geographic_regions', 'source_id',
                'research_purpose', 'product_terms', 'application_terms'
           ]
           AND public.growth_canonical_sha256(NEW.research_scope_document)
               = NEW.research_scope_hash
           AND NEW.research_scope_document ->> 'hypothesis_ref' = hypothesis.id::text
           AND NEW.research_scope_document ->> 'product_snapshot_ref' = product.id::text
           AND NEW.research_scope_document ->> 'application_scenario'
               = hypothesis.application_scenario
           AND NEW.research_scope_document ->> 'target_account_type'
               = hypothesis.target_account_type
           AND NEW.research_scope_document ->> 'source_id' = provider.source_id
           AND NEW.research_scope_document ->> 'schema_version'
               = 'live-shadow-research-scope-v1'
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
           AND jsonb_typeof(NEW.research_scope_document -> 'geographic_regions') = 'array'
           AND NEW.research_scope_document -> 'geographic_regions'
               = jsonb_build_array(hypothesis.geographic_region)
           AND NEW.research_scope_document -> 'product_terms'
               = jsonb_build_array(product.product_name)
           AND NEW.research_scope_document -> 'application_terms'
               = jsonb_build_array(hypothesis.application_scenario);
        IF NOT FOUND THEN
            RAISE EXCEPTION 'LiveShadowStudy frozen BOUND lineage mismatch'
                USING ERRCODE = '23503';
        END IF;
    ELSE
        RAISE EXCEPTION 'LiveShadowStudy lineage state is invalid'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE' AND ROW(
        OLD.organization_id, OLD.execution_mode, OLD.simulation, OLD.correlation_id,
        OLD.study_key, OLD.lineage_state,
        OLD.portfolio_snapshot_id, OLD.portfolio_snapshot_hash,
        OLD.product_snapshot_id, OLD.product_snapshot_hash,
        OLD.product_promotion_assessment_id, OLD.product_promotion_assessment_hash,
        OLD.readiness_rule_bundle_version,
        OLD.product_market_hypothesis_id, OLD.product_market_hypothesis_hash,
        OLD.product_market_hypothesis_version,
        OLD.search_provider_binding_id, OLD.search_provider_binding_hash,
        OLD.provider_registry_snapshot_hash, OLD.provider_capability_hash,
        OLD.source_policy_set_hash, OLD.source_policy_hash, OLD.network_policy_hash,
        OLD.research_scope_document, OLD.research_scope_hash,
        OLD.mandate_id, OLD.mandate_version, OLD.runtime_binding_id,
        OLD.runtime_activation_epoch, OLD.runtime_generation, OLD.planned_round_count,
        OLD.schedule_document, OLD.schedule_hash, OLD.initial_query_strategy_hash,
        OLD.budget_limit_micros, OLD.admitted_at, OLD.expires_at,
        OLD.customer_side_effects
    ) IS DISTINCT FROM ROW(
        NEW.organization_id, NEW.execution_mode, NEW.simulation, NEW.correlation_id,
        NEW.study_key, NEW.lineage_state,
        NEW.portfolio_snapshot_id, NEW.portfolio_snapshot_hash,
        NEW.product_snapshot_id, NEW.product_snapshot_hash,
        NEW.product_promotion_assessment_id, NEW.product_promotion_assessment_hash,
        NEW.readiness_rule_bundle_version,
        NEW.product_market_hypothesis_id, NEW.product_market_hypothesis_hash,
        NEW.product_market_hypothesis_version,
        NEW.search_provider_binding_id, NEW.search_provider_binding_hash,
        NEW.provider_registry_snapshot_hash, NEW.provider_capability_hash,
        NEW.source_policy_set_hash, NEW.source_policy_hash, NEW.network_policy_hash,
        NEW.research_scope_document, NEW.research_scope_hash,
        NEW.mandate_id, NEW.mandate_version, NEW.runtime_binding_id,
        NEW.runtime_activation_epoch, NEW.runtime_generation, NEW.planned_round_count,
        NEW.schedule_document, NEW.schedule_hash, NEW.initial_query_strategy_hash,
        NEW.budget_limit_micros, NEW.admitted_at, NEW.expires_at,
        NEW.customer_side_effects
    ) THEN
        RAISE EXCEPTION 'LiveShadowStudy definition is immutable'
            USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.charged_cost_micros < OLD.charged_cost_micros THEN
        RAISE EXCEPTION 'LiveShadowStudy charged cost cannot decrease'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

"""

FAIL_CLOSED_REVERSE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_study_scope()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, public AS $$
BEGIN
    RAISE EXCEPTION 'LIVE Shadow study scope migration was reversed; execution blocked'
        USING ERRCODE = '23514';
END;
$$;
"""


def apply_region_containment(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(STUDY_SCOPE_FN)


def block_reversal(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FAIL_CLOSED_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0020_sourcefetchattempt_live_shadow_fence"),
    ]

    operations = [
        migrations.RunPython(apply_region_containment, block_reversal, elidable=True),
    ]
