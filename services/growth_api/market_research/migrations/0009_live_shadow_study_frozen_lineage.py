import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

SHA256_VALIDATOR = django.core.validators.RegexValidator(
    message="Expected a canonical sha256:<64 lowercase hex> value.",
    regex=r"^sha256:[0-9a-f]{64}$",
)

LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
LINEAGE_TABLES = {
    "portfolio_productpromotionassessment": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
    "portfolio_productmarkethypothesis": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
}

LINEAGE_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_assessment_gates_pass(
    expected_assessment_id uuid,
    expected_organization_id uuid
)
RETURNS boolean
LANGUAGE sql
STABLE
STRICT
SECURITY DEFINER
PARALLEL SAFE
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
          FROM public.portfolio_productpromotionassessment AS assessment
         WHERE assessment.id = expected_assessment_id
           AND assessment.organization_id = expected_organization_id
           AND expected_organization_id
               = public.growth_live_shadow_organization_id()
           AND assessment.execution_mode = 'LIVE'
           AND NOT assessment.simulation
           AND assessment.status = 'READY'
           AND assessment.rule_bundle_version = 'STRICT_V2'
           AND jsonb_typeof(assessment.gate_result_ids) = 'array'
           AND jsonb_array_length(assessment.gate_result_ids) > 0
           AND NOT EXISTS (
                SELECT 1
                  FROM jsonb_array_elements_text(assessment.gate_result_ids) AS raw(gate_id)
                  LEFT JOIN public.portfolio_productpromotiongateresult AS gate
                    ON gate.id = raw.gate_id::uuid
                 WHERE gate.id IS NULL
                    OR gate.organization_id <> assessment.organization_id
                    OR gate.execution_mode <> 'LIVE'
                    OR gate.simulation
                    OR gate.scenario_id IS DISTINCT FROM assessment.scenario_id
                    OR gate.team_run_id <> assessment.team_run_id
                    OR gate.portfolio_snapshot_id <> assessment.portfolio_snapshot_id
                    OR gate.product_snapshot_id IS DISTINCT FROM assessment.product_snapshot_id
                    OR gate.mandate_id <> assessment.mandate_id
                    OR gate.mandate_version <> assessment.mandate_version
                    OR gate.catalog_product_id <> assessment.catalog_product_id
                    OR gate.catalog_snapshot_id <> assessment.catalog_snapshot_id
                    OR gate.catalog_snapshot_version <> assessment.catalog_snapshot_version
                    OR gate.index_content_hash <> assessment.index_content_hash
                    OR gate.assessment_version <> assessment.assessment_version
                    OR gate.rule_bundle_version <> assessment.rule_bundle_version
                    OR gate.outcome <> 'PASS'
                    OR gate.reason_codes <> '[]'::jsonb
           )
           AND (
                SELECT count(*) = jsonb_array_length(assessment.gate_result_ids)
                   AND count(DISTINCT gate.id)
                       = jsonb_array_length(assessment.gate_result_ids)
                   AND min(gate.ordinal) = 1
                   AND max(gate.ordinal)
                       = jsonb_array_length(assessment.gate_result_ids)
                   AND count(DISTINCT gate.ordinal)
                       = jsonb_array_length(assessment.gate_result_ids)
                  FROM jsonb_array_elements_text(assessment.gate_result_ids) AS raw(gate_id)
                  JOIN public.portfolio_productpromotiongateresult AS gate
                    ON gate.id = raw.gate_id::uuid
           )
    )
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_study_scope()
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
           AND provider.source_policy_document -> 'regions'
               @> jsonb_build_array(hypothesis.geographic_region)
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

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_run_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchproviderbinding AS provider
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = NEW.study_id
       AND study.organization_id = NEW.organization_id
       AND study.execution_mode = 'LIVE'
       AND NOT study.simulation
       AND study.lineage_state = 'BOUND'
       AND study.product_snapshot_id = NEW.product_snapshot_id
       AND study.product_snapshot_hash = NEW.product_snapshot_hash
       AND study.mandate_id = NEW.mandate_id
       AND study.mandate_version = NEW.mandate_version
       AND study.runtime_binding_id = NEW.runtime_binding_id
       AND study.runtime_activation_epoch = NEW.runtime_activation_epoch
       AND study.runtime_generation = NEW.runtime_generation
       AND study.search_provider_binding_id = NEW.provider_binding_id
       AND study.admitted_at <= NEW.started_at
       AND study.expires_at > NEW.started_at
     WHERE provider.id = NEW.provider_binding_id
       AND provider.organization_id = NEW.organization_id
       AND provider.execution_mode = 'LIVE'
       AND NOT provider.simulation
       AND provider.provider_id = NEW.provider_id
       AND provider.provider_version = NEW.provider_version
       AND provider.binding_version = NEW.binding_version
       AND provider.source_id = NEW.source_id
       AND provider.source_policy_version = NEW.source_policy_version
       AND provider.source_policy_hash = NEW.source_policy_hash
       AND provider.source_policy_hash = study.source_policy_hash
       AND provider.source_policy_set_hash = study.source_policy_set_hash
       AND provider.network_policy_hash = study.network_policy_hash
       AND provider.capability_hash = study.provider_capability_hash
       AND provider.registry_snapshot_hash = study.provider_registry_snapshot_hash
       AND provider.authorization_basis = NEW.authorization_basis
       AND provider.access_method = NEW.access_method
       AND NEW.round_number BETWEEN 1 AND study.planned_round_count
       AND provider.admitted_at <= NEW.started_at
       AND (provider.expires_at IS NULL OR provider.expires_at > NEW.started_at)
       AND (provider.source_policy_expires_at IS NULL
            OR provider.source_policy_expires_at > NEW.started_at)
       AND study.research_scope_document ->> 'source_id' = NEW.source_id
       AND study.research_scope_document ->> 'target_account_type'
           = NEW.query_document ->> 'target_account_type_hypothesis'
       AND NEW.query_document -> 'geographic_regions'
           = study.research_scope_document -> 'geographic_regions'
       AND NEW.query_document -> 'product_terms'
           = study.research_scope_document -> 'product_terms'
       AND NEW.query_document -> 'application_terms'
           = study.research_scope_document -> 'application_terms';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchRun study/provider/research scope lineage mismatch'
            USING ERRCODE = '23503';
    END IF;

    IF public.growth_jsonb_object_length(NEW.query_document) <> 14
       OR NOT NEW.query_document ?& ARRAY[
         'contract_version', 'query_id', 'execution_mode', 'scenario_id',
         'source_ids', 'geographic_regions', 'product_snapshot_ref',
         'product_terms', 'application_terms', 'target_account_type_hypothesis',
         'published_after', 'published_before', 'page_size', 'cursor'
       ]
       OR NEW.query_document ->> 'execution_mode' IS DISTINCT FROM 'LIVE'
       OR NEW.query_document -> 'scenario_id' IS DISTINCT FROM 'null'::jsonb
       OR NEW.query_document -> 'source_ids'
          IS DISTINCT FROM jsonb_build_array(NEW.source_id)
       OR NEW.query_document ->> 'product_snapshot_ref'
          IS DISTINCT FROM NEW.product_snapshot_id::text
       OR NEW.query_document ->> 'cursor' IS DISTINCT FROM NEW.initial_cursor
       OR concat_ws(' ', NEW.query_document ->> 'product_terms',
                          NEW.query_document ->> 'application_terms',
                          NEW.query_document ->> 'target_account_type_hypothesis')
          ~* '([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$))'
       OR concat_ws(' ', NEW.query_document ->> 'product_terms',
                          NEW.query_document ->> 'application_terms',
                          NEW.query_document ->> 'target_account_type_hypothesis')
          ~* '(项目负责人|项目经理|监督人|法定代表人|授权代表|委托代理人|代理联系人)'
       OR concat_ws(' ', NEW.query_document ->> 'product_terms',
                          NEW.query_document ->> 'application_terms',
                          NEW.query_document ->> 'target_account_type_hypothesis')
          ~* '(project[[:space:]]+manager|legal[[:space:]]+representative)'
       OR NEW.run_key !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
       OR NEW.query_document ->> 'query_id' !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
       OR NEW.query_document ->> 'contract_version'
          IS DISTINCT FROM NEW.query_contract_version
       OR jsonb_typeof(NEW.query_document -> 'product_terms') <> 'array'
       OR jsonb_typeof(NEW.query_document -> 'application_terms') <> 'array'
       OR jsonb_typeof(NEW.query_document -> 'page_size') <> 'number' THEN
        RAISE EXCEPTION 'SearchRun frozen query schema, scope or PII guard failed'
            USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF ROW(
            OLD.study_id, OLD.round_number, OLD.scheduled_for,
            OLD.product_snapshot_id, OLD.product_snapshot_hash,
            OLD.mandate_id, OLD.mandate_version, OLD.runtime_binding_id,
            OLD.runtime_activation_epoch, OLD.runtime_generation,
            OLD.query_strategy_hash, OLD.provider_binding_id, OLD.run_key,
            OLD.query_contract_version, OLD.query_document, OLD.query_hash,
            OLD.initial_cursor, OLD.provider_id, OLD.provider_version,
            OLD.binding_version, OLD.source_id, OLD.source_policy_version,
            OLD.source_policy_hash, OLD.source_policy_expires_at,
            OLD.authorization_basis, OLD.access_method, OLD.started_at
        ) IS DISTINCT FROM ROW(
            NEW.study_id, NEW.round_number, NEW.scheduled_for,
            NEW.product_snapshot_id, NEW.product_snapshot_hash,
            NEW.mandate_id, NEW.mandate_version, NEW.runtime_binding_id,
            NEW.runtime_activation_epoch, NEW.runtime_generation,
            NEW.query_strategy_hash, NEW.provider_binding_id, NEW.run_key,
            NEW.query_contract_version, NEW.query_document, NEW.query_hash,
            NEW.initial_cursor, NEW.provider_id, NEW.provider_version,
            NEW.binding_version, NEW.source_id, NEW.source_policy_version,
            NEW.source_policy_hash, NEW.source_policy_expires_at,
            NEW.authorization_basis, NEW.access_method, NEW.started_at
        ) THEN
            RAISE EXCEPTION 'SearchRun frozen lineage is immutable'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.status <> 'RUNNING' AND ROW(
            OLD.output_cursor, OLD.status, OLD.page_count, OLD.candidate_count,
            OLD.error_code, OLD.completed_at
        ) IS DISTINCT FROM ROW(
            NEW.output_cursor, NEW.status, NEW.page_count, NEW.candidate_count,
            NEW.error_code, NEW.completed_at
        ) THEN
            RAISE EXCEPTION 'Terminal SearchRun progress is immutable'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.page_count < OLD.page_count OR NEW.candidate_count < OLD.candidate_count THEN
            RAISE EXCEPTION 'SearchRun counters cannot decrease'
                USING ERRCODE = '23514';
        END IF;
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
    RAISE EXCEPTION 'LIVE Shadow study lineage migration was reversed; execution blocked'
        USING ERRCODE = '23514';
END;
$$;
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_run_scope()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, public AS $$
BEGIN
    RAISE EXCEPTION 'LIVE Shadow run lineage migration was reversed; execution blocked'
        USING ERRCODE = '23514';
END;
$$;
"""


def install_frozen_lineage_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(LINEAGE_GUARD_SQL)
        cursor.execute(
            "REVOKE ALL ON FUNCTION "
            "public.growth_live_shadow_assessment_gates_pass(uuid, uuid) FROM PUBLIC"
        )
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [[LEDGER_ROLE, NETWORK_ROLE]],
        )
        roles = {row[0] for row in cursor.fetchall()}
        if LEDGER_ROLE not in roles:
            return
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.growth_live_shadow_assessment_gates_pass(uuid, uuid) "
            f"TO {quote(LEDGER_ROLE)}"
        )
        if NETWORK_ROLE in roles:
            cursor.execute(
                "REVOKE ALL ON FUNCTION "
                "public.growth_live_shadow_assessment_gates_pass(uuid, uuid) "
                f"FROM {quote(NETWORK_ROLE)}"
            )
        available_roles = sorted(roles)
        roles_sql = ", ".join(quote(role) for role in available_roles)
        for table, condition in LINEAGE_TABLES.items():
            table_sql = quote(table)
            policy = "growth_live_shadow_ledger_lineage_select"
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
            cursor.execute(f"DROP POLICY IF EXISTS {quote(policy)} ON {table_sql}")
            cursor.execute(
                f"CREATE POLICY {quote(policy)} ON {table_sql} FOR SELECT "
                f"TO {quote(LEDGER_ROLE)} USING ({condition})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")


def reverse_frozen_lineage_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FAIL_CLOSED_REVERSE_SQL)
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_live_shadow_assessment_gates_pass(uuid, uuid)"
        )
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [[LEDGER_ROLE, NETWORK_ROLE]],
        )
        roles = {row[0] for row in cursor.fetchall()}
        if not roles:
            return
        roles_sql = ", ".join(quote(role) for role in sorted(roles))
        for table in LINEAGE_TABLES:
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {roles_sql}")
            cursor.execute(
                f"DROP POLICY IF EXISTS {quote('growth_live_shadow_ledger_lineage_select')} "
                f"ON {quote(table)}"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0008_live_shadow_split_role_least_privilege"),
        ("organizations", "0002_add_operator_role"),
        ("portfolio", "0003_hypothesis_content_uniqueness"),
        ("team_runtime", "0012_program_supervisor_child_ledger_access"),
        ("teams", "0003_company_growth_roster_v1"),
    ]

    operations = [
        migrations.AddField(
            model_name="liveshadowstudy",
            name="lineage_state",
            field=models.CharField(
                choices=[("BOUND", "Bound"), ("LEGACY_BLOCKED", "Legacy blocked")],
                default="LEGACY_BLOCKED",
                max_length=24,
            ),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="portfolio_snapshot",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="live_shadow_studies",
                to="portfolio.portfoliosnapshot",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="product_promotion_assessment",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="live_shadow_studies",
                to="portfolio.productpromotionassessment",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="product_market_hypothesis",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="live_shadow_studies",
                to="portfolio.productmarkethypothesis",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="search_provider_binding",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="live_shadow_studies",
                to="market_research.searchproviderbinding",
            ),
        ),
        *(
            migrations.AddField(
                model_name="liveshadowstudy",
                name=name,
                field=models.CharField(
                    blank=True,
                    max_length=71,
                    null=True,
                    validators=[SHA256_VALIDATOR],
                ),
            )
            for name in (
                "portfolio_snapshot_hash",
                "product_promotion_assessment_hash",
                "product_market_hypothesis_hash",
                "search_provider_binding_hash",
                "provider_registry_snapshot_hash",
                "provider_capability_hash",
                "source_policy_set_hash",
                "source_policy_hash",
                "network_policy_hash",
                "research_scope_hash",
            )
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="readiness_rule_bundle_version",
            field=models.CharField(blank=True, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="product_market_hypothesis_version",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="liveshadowstudy",
            name="research_scope_document",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddConstraint(
            model_name="liveshadowstudy",
            constraint=models.CheckConstraint(
                condition=models.Q(lineage_state__in=["BOUND", "LEGACY_BLOCKED"]),
                name="market_research_study_lineage_state_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveshadowstudy",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(lineage_state="LEGACY_BLOCKED")
                    | models.Q(
                        lineage_state="BOUND",
                        portfolio_snapshot__isnull=False,
                        portfolio_snapshot_hash__isnull=False,
                        product_promotion_assessment__isnull=False,
                        product_promotion_assessment_hash__isnull=False,
                        readiness_rule_bundle_version__isnull=False,
                        product_market_hypothesis__isnull=False,
                        product_market_hypothesis_hash__isnull=False,
                        product_market_hypothesis_version__isnull=False,
                        search_provider_binding__isnull=False,
                        search_provider_binding_hash__isnull=False,
                        provider_registry_snapshot_hash__isnull=False,
                        provider_capability_hash__isnull=False,
                        source_policy_set_hash__isnull=False,
                        source_policy_hash__isnull=False,
                        network_policy_hash__isnull=False,
                        research_scope_hash__isnull=False,
                    )
                ),
                name="market_research_bound_study_lineage_complete",
            ),
        ),
        migrations.RunPython(
            install_frozen_lineage_guards,
            reverse_frozen_lineage_guards,
        ),
    ]
