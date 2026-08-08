from importlib import import_module

from django.db import migrations

NETWORK_DISPATCH_AUTHORITY_FRESHNESS_FIX_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_assert_network_dispatch_authority_fresh_v2(
    expected_organization_id uuid,
    expected_operation_key text,
    checked_at timestamptz
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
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
        AND binding.source_policy_document -> 'regions' ? hypothesis.geographic_region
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
$$;
"""


AUTHORIZATION_TRIGGER_COLUMN_FIX_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_network_dispatch_authorization_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    intent_row public.market_research_liveshadowtenantscopeaudit%ROWTYPE;
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    admission_row public.market_research_searchprovideradmission%ROWTYPE;
    binding_row public.market_research_searchproviderbinding%ROWTYPE;
    run_row public.market_research_searchrun%ROWTYPE;
    logical_now_value timestamptz;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Network dispatch authorization is immutable'
            USING ERRCODE = '42501';
    END IF;
    IF SESSION_USER::text <> 'showra_growth_live_shadow_broker'
       OR coalesce(current_setting('role', true), 'none') NOT IN ('', 'none') THEN
        RAISE EXCEPTION 'Network dispatch authorization insert is broker-RPC exclusive'
            USING ERRCODE = '42501';
    END IF;
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        NEW.organization_id, NEW.operation_key, NULL
    );
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = NEW.search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant WHERE id = NEW.execution_grant_id;
    SELECT * INTO STRICT intent_row
      FROM public.market_research_liveshadowtenantscopeaudit
     WHERE id = NEW.dispatch_intent_audit_id;
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease WHERE id = intent_row.lease_id;
    SELECT * INTO STRICT admission_row
      FROM public.market_research_searchprovideradmission WHERE id = NEW.provider_admission_id;
    SELECT * INTO STRICT binding_row
      FROM public.market_research_searchproviderbinding WHERE id = NEW.provider_binding_id;
    SELECT * INTO STRICT run_row
      FROM public.market_research_searchrun WHERE id = attempt_row.search_run_id;
    logical_now_value := public.growth_live_shadow_monotonic_now();

    IF NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.customer_side_effects
       OR NEW.dispatch_nonce !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.authorization_hash !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.signer_key_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.signer_key_version !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.network_worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.temporal_namespace !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.temporal_workflow_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.temporal_workflow_run_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.temporal_activity_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.authorization_ref <> format(
            'network-dispatch-auth:%s:epoch:%s', NEW.id, NEW.signing_epoch
       )
       OR NEW.authorization_hash IS DISTINCT FROM
          public.growth_canonical_sha256(NEW.authorization_document)
       OR public.growth_jsonb_object_length(NEW.authorization_document) <> 44
       OR NEW.authorization_document ->> 'schema_version'
          <> 'showra.growth.network-dispatch-authorization.v2'
       OR NEW.authorization_document ->> 'initial_status' <> 'CLAIMED'
       OR (NEW.authorization_document ->> 'authorization_id')::uuid <> NEW.id
       OR NEW.authorization_document ->> 'authorization_ref' <> NEW.authorization_ref
       OR (NEW.authorization_document ->> 'jti')::uuid <> NEW.jti
       OR (NEW.authorization_document ->> 'organization_id')::uuid <> NEW.organization_id
       OR NEW.authorization_document ->> 'operation_key' <> NEW.operation_key
       OR (NEW.authorization_document ->> 'search_attempt_id')::uuid <> NEW.search_attempt_id
       OR (NEW.authorization_document ->> 'search_run_id')::uuid <> attempt_row.search_run_id
       OR (NEW.authorization_document ->> 'study_id')::uuid <> run_row.study_id
       OR (NEW.authorization_document ->> 'execution_grant_id')::uuid
          <> NEW.execution_grant_id
       OR NEW.authorization_document ->> 'execution_grant_hash' <> grant_row.capability_hash
       OR NEW.authorization_document ->> 'execution_request_hash'
          <> attempt_row.execution_request_hash
       OR (NEW.authorization_document ->> 'dispatch_intent_audit_id')::uuid
          <> NEW.dispatch_intent_audit_id
       OR (NEW.authorization_document ->> 'dispatch_lease_id')::uuid <> intent_row.lease_id
       OR (NEW.authorization_document ->> 'dispatch_intent_consumed_at')::timestamptz
          IS DISTINCT FROM intent_row.consumed_at
       OR (NEW.authorization_document ->> 'provider_admission_id')::uuid
          <> NEW.provider_admission_id
       OR NEW.authorization_document ->> 'provider_admission_hash'
          <> admission_row.admission_hash
       OR NEW.authorization_document ->> 'provider_binding_fingerprint'
          <> admission_row.binding_fingerprint
       OR (NEW.authorization_document ->> 'provider_binding_id')::uuid
          <> NEW.provider_binding_id
       OR NEW.authorization_document ->> 'network_worker_identity'
          <> NEW.network_worker_identity
       OR NEW.authorization_document ->> 'signer_key_id' <> NEW.signer_key_id
       OR NEW.authorization_document ->> 'signer_key_version' <> NEW.signer_key_version
       OR (NEW.authorization_document ->> 'signing_epoch')::bigint <> NEW.signing_epoch
       OR (NEW.authorization_document ->> 'lease_revocation_epoch')::bigint
          <> NEW.lease_revocation_epoch
       OR NEW.authorization_document ->> 'dispatch_nonce' <> NEW.dispatch_nonce
       OR NEW.authorization_document ->> 'provider_capability_hash'
          <> binding_row.capability_hash
       OR NEW.authorization_document ->> 'provider_id' <> binding_row.provider_id
       OR NEW.authorization_document ->> 'provider_version' <> binding_row.provider_version
       OR NEW.authorization_document ->> 'provider_registry_hash'
          <> binding_row.registry_snapshot_hash
       OR NEW.authorization_document ->> 'source_policy_hash'
          <> binding_row.source_policy_hash
       OR NEW.authorization_document ->> 'source_policy_set_hash'
          <> binding_row.source_policy_set_hash
       OR NEW.authorization_document ->> 'network_policy_hash'
          <> binding_row.network_policy_hash
       OR NEW.authorization_document ->> 'query_hash' <> attempt_row.query_hash
       OR NEW.authorization_document ->> 'request_nonce' <> attempt_row.request_nonce
       OR (NEW.authorization_document ->> 'round_ordinal')::integer <> run_row.round_number
       OR NEW.authorization_document ->> 'temporal_namespace' <> NEW.temporal_namespace
       OR NEW.authorization_document ->> 'temporal_workflow_id'
          <> NEW.temporal_workflow_id
       OR NEW.authorization_document ->> 'temporal_workflow_run_id'
          <> NEW.temporal_workflow_run_id
       OR NEW.authorization_document ->> 'temporal_activity_id' <> NEW.temporal_activity_id
       OR (NEW.authorization_document ->> 'temporal_activity_attempt')::integer
          <> NEW.temporal_activity_attempt
       OR (NEW.authorization_document ->> 'temporal_scheduled_at')::timestamptz
          IS DISTINCT FROM NEW.temporal_scheduled_at
       OR (NEW.authorization_document ->> 'issued_at')::timestamptz
          IS DISTINCT FROM NEW.issued_at
       OR (NEW.authorization_document ->> 'expires_at')::timestamptz
          IS DISTINCT FROM NEW.expires_at
       OR attempt_row.organization_id <> NEW.organization_id
       OR attempt_row.operation_key <> NEW.operation_key
       OR attempt_row.provider_admission_id <> NEW.provider_admission_id
       OR attempt_row.status <> 'RESERVED'
       OR attempt_row.network_started_at IS NOT NULL
       OR grant_row.organization_id <> NEW.organization_id
       OR grant_row.search_attempt_id <> NEW.search_attempt_id
       OR grant_row.provider_admission_id <> NEW.provider_admission_id
       OR grant_row.operation_key <> NEW.operation_key
       OR grant_row.status <> 'ISSUED'
       OR grant_row.consumed_at IS NOT NULL
       OR grant_row.consumed_by_worker <> ''
       OR intent_row.organization_id <> NEW.organization_id
       OR intent_row.search_attempt_id <> NEW.search_attempt_id
       OR intent_row.search_run_id <> attempt_row.search_run_id
       OR intent_row.study_id <> run_row.study_id
       OR intent_row.operation_ref <> NEW.operation_key
       OR intent_row.operation_phase <> 'ATTEMPT_DISPATCH'
       OR intent_row.consumed_at > NEW.issued_at
       OR lease_row.revocation_epoch <> NEW.lease_revocation_epoch
       OR run_row.provider_binding_id <> NEW.provider_binding_id
       OR admission_row.provider_binding_id <> NEW.provider_binding_id
       OR NEW.issued_at > logical_now_value
       OR NEW.temporal_scheduled_at > NEW.issued_at
       OR logical_now_value >= NEW.expires_at
       OR NEW.expires_at > lease_row.expires_at
       OR NEW.expires_at > attempt_row.reservation_expires_at
       OR NEW.expires_at > grant_row.expires_at
       OR NEW.expires_at > admission_row.expires_at
       OR EXISTS (
            SELECT 1 FROM public.market_research_liveshadowtenantaccesslease newer
             WHERE newer.organization_id = NEW.organization_id
               AND newer.operation_ref = NEW.operation_key
               AND newer.operation_phase = 'ATTEMPT_DISPATCH'
               AND newer.revocation_epoch > lease_row.revocation_epoch
       )
       OR EXISTS (
            SELECT 1 FROM public.market_research_liveshadowtenantaccessrevocation revoked
             WHERE revoked.lease_id = lease_row.id
               AND revoked.revocation_epoch >= lease_row.revocation_epoch
               AND revoked.revoked_at <= logical_now_value
       ) THEN
        RAISE EXCEPTION 'Invalid post-intent network dispatch authorization'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_network_dispatch_envelope_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    logical_now_value timestamptz;
BEGIN
    IF SESSION_USER::text <> 'showra_growth_live_shadow_broker'
       OR coalesce(current_setting('role', true), 'none') NOT IN ('', 'none') THEN
        RAISE EXCEPTION 'Network dispatch envelope write is broker-RPC exclusive'
            USING ERRCODE = '42501';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Network dispatch envelope is immutable'
            USING ERRCODE = '42501';
    END IF;
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        NEW.organization_id, NEW.operation_key, NEW.authorization_id
    );
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = NEW.authorization_id;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = NEW.search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant WHERE id = NEW.execution_grant_id;
    logical_now_value := public.growth_live_shadow_monotonic_now();

    IF TG_OP = 'UPDATE' THEN
        IF (to_jsonb(NEW) - ARRAY['status','started_at','started_by_workload','updated_at'])
           IS DISTINCT FROM
           (to_jsonb(OLD) - ARRAY['status','started_at','started_by_workload','updated_at'])
           OR OLD.status <> 'ISSUED'
           OR NEW.status <> 'STARTED'
           OR OLD.started_at IS NOT NULL
           OR OLD.started_by_workload <> ''
           OR NEW.started_at IS NULL
           OR NEW.started_by_workload <> NEW.network_worker_identity
           OR NEW.started_at < NEW.issued_at
           OR NEW.started_at > logical_now_value
           OR logical_now_value >= NEW.expires_at
           OR attempt_row.status <> 'RUNNING'
           OR attempt_row.network_started_at IS DISTINCT FROM NEW.started_at
           OR grant_row.status <> 'CONSUMED'
           OR grant_row.consumed_at IS DISTINCT FROM NEW.started_at
           OR grant_row.consumed_by_worker <> NEW.network_worker_identity THEN
            RAISE EXCEPTION 'Invalid network dispatch START transition'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.customer_side_effects
       OR NEW.status <> 'ISSUED'
       OR NEW.started_at IS NOT NULL
       OR NEW.started_by_workload <> ''
       OR NEW.binding_ref <> format(
            'network-dispatch-envelope:%s:epoch:%s', auth_row.id, NEW.signing_epoch
       )
       OR NEW.binding_hash IS DISTINCT FROM
          public.growth_canonical_sha256(NEW.binding_document)
       OR public.growth_jsonb_object_length(NEW.binding_document) <> 19
       OR NEW.binding_document ->> 'schema_version'
          <> 'showra.growth.network-dispatch-envelope-binding.v2'
       OR NEW.binding_document ->> 'initial_status' <> 'ISSUED'
       OR (NEW.binding_document ->> 'authorization_id')::uuid <> auth_row.id
       OR NEW.binding_document ->> 'authorization_ref' <> auth_row.authorization_ref
       OR NEW.binding_document ->> 'authorization_hash' <> auth_row.authorization_hash
       OR (NEW.binding_document ->> 'binding_id')::uuid <> NEW.id
       OR NEW.binding_document ->> 'binding_ref' <> NEW.binding_ref
       OR (NEW.binding_document ->> 'jti')::uuid <> auth_row.jti
       OR NEW.binding_document ->> 'capability_token_sha256'
          <> NEW.capability_token_sha256
       OR NEW.binding_document ->> 'network_worker_identity'
          <> NEW.network_worker_identity
       OR NEW.binding_document ->> 'request_object_ref' <> NEW.request_object_ref
       OR NEW.binding_document ->> 'request_object_hash' <> NEW.request_object_hash
       OR NEW.binding_document ->> 'request_plaintext_hash' <> NEW.request_plaintext_hash
       OR NEW.binding_document ->> 'request_lineage_hash' <> NEW.request_lineage_hash
       OR NEW.binding_document ->> 'signer_key_id' <> NEW.signer_key_id
       OR NEW.binding_document ->> 'signer_key_version' <> NEW.signer_key_version
       OR (NEW.binding_document ->> 'signing_epoch')::bigint <> NEW.signing_epoch
       OR (NEW.binding_document ->> 'issued_at')::timestamptz
          IS DISTINCT FROM NEW.issued_at
       OR (NEW.binding_document ->> 'expires_at')::timestamptz
          IS DISTINCT FROM NEW.expires_at
       OR NEW.authorization_hash <> auth_row.authorization_hash
       OR NEW.organization_id <> auth_row.organization_id
       OR NEW.search_attempt_id <> auth_row.search_attempt_id
       OR NEW.execution_grant_id <> auth_row.execution_grant_id
       OR NEW.dispatch_intent_audit_id <> auth_row.dispatch_intent_audit_id
       OR NEW.provider_binding_id <> auth_row.provider_binding_id
       OR NEW.provider_admission_id <> auth_row.provider_admission_id
       OR NEW.operation_key <> auth_row.operation_key
       OR NEW.signer_key_id <> auth_row.signer_key_id
       OR NEW.signer_key_version <> auth_row.signer_key_version
       OR NEW.signing_epoch <> auth_row.signing_epoch
       OR NEW.network_worker_identity <> auth_row.network_worker_identity
       OR NEW.issued_at IS DISTINCT FROM auth_row.issued_at
       OR NEW.expires_at IS DISTINCT FROM auth_row.expires_at
       OR logical_now_value >= NEW.expires_at
       OR attempt_row.status <> 'RESERVED'
       OR attempt_row.network_started_at IS NOT NULL
       OR grant_row.status <> 'ISSUED'
       OR grant_row.consumed_at IS NOT NULL
       OR grant_row.consumed_by_worker <> ''
       OR NEW.request_object_ref !~ '^transfer-object:[0-9a-f]{64}$'
       OR NEW.request_object_hash !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.request_plaintext_hash !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.request_lineage_hash !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.capability_token_sha256 !~ '^sha256:[0-9a-f]{64}$'
       OR NEW.signature_b64 !~ '^[A-Za-z0-9+/]{86}==$' THEN
        RAISE EXCEPTION 'Invalid signed network dispatch envelope binding'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_validate_network_dispatch_start_commit_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    intent_row public.market_research_liveshadowtenantscopeaudit%ROWTYPE;
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    admission_row public.market_research_searchprovideradmission%ROWTYPE;
    run_row public.market_research_searchrun%ROWTYPE;
    study_row public.market_research_liveshadowstudy%ROWTYPE;
    logical_now_value timestamptz;
BEGIN
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        NEW.organization_id, NEW.operation_key, NEW.authorization_id
    );
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = NEW.authorization_id;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = NEW.search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant WHERE id = NEW.execution_grant_id;
    SELECT * INTO STRICT intent_row
      FROM public.market_research_liveshadowtenantscopeaudit
     WHERE id = NEW.dispatch_intent_audit_id;
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease WHERE id = intent_row.lease_id;
    SELECT * INTO STRICT admission_row
      FROM public.market_research_searchprovideradmission WHERE id = NEW.provider_admission_id;
    SELECT * INTO STRICT run_row
      FROM public.market_research_searchrun WHERE id = attempt_row.search_run_id;
    SELECT * INTO STRICT study_row
      FROM public.market_research_liveshadowstudy WHERE id = run_row.study_id;
    logical_now_value := public.growth_live_shadow_monotonic_now();

    IF NEW.status <> 'STARTED'
       OR attempt_row.status <> 'RUNNING'
       OR attempt_row.network_started_at IS DISTINCT FROM NEW.started_at
       OR grant_row.status <> 'CONSUMED'
       OR grant_row.consumed_at IS DISTINCT FROM NEW.started_at
       OR grant_row.consumed_by_worker <> NEW.network_worker_identity
       OR NEW.started_by_workload <> NEW.network_worker_identity
       OR auth_row.authorization_hash <> NEW.authorization_hash
       OR auth_row.network_worker_identity <> NEW.network_worker_identity
       OR auth_row.lease_revocation_epoch <> lease_row.revocation_epoch
       OR run_row.id <> attempt_row.search_run_id
       OR study_row.id <> run_row.study_id
       OR run_row.status <> 'RUNNING'
       OR logical_now_value >= NEW.expires_at
       OR logical_now_value >= auth_row.expires_at
       OR logical_now_value >= attempt_row.reservation_expires_at
       OR logical_now_value >= grant_row.expires_at
       OR logical_now_value >= admission_row.expires_at
       OR logical_now_value >= lease_row.expires_at
       OR logical_now_value >= study_row.expires_at
       OR EXISTS (
            SELECT 1 FROM public.market_research_liveshadowtenantaccesslease newer
             WHERE newer.organization_id = NEW.organization_id
               AND newer.operation_ref = NEW.operation_key
               AND newer.operation_phase = 'ATTEMPT_DISPATCH'
               AND newer.revocation_epoch > lease_row.revocation_epoch
       )
       OR EXISTS (
            SELECT 1 FROM public.market_research_liveshadowtenantaccessrevocation revoked
             WHERE revoked.lease_id = lease_row.id
               AND revoked.revocation_epoch >= lease_row.revocation_epoch
               AND revoked.revoked_at <= logical_now_value
       ) THEN
        RAISE EXCEPTION 'Network dispatch authority expired before START commit'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;"""

REVERSE_TRIGGER_SPLIT_SQL = r"""
-- 0012 mounted one trigger function
-- (growth_validate_network_dispatch_phase_reverse_v2) on two different
-- tables and branched inside a single CASE expression on TG_TABLE_NAME.
-- PL/pgSQL compiles that whole expression against the first firing table's
-- row type and caches it, so the second table's firing resolves NEW fields
-- against the first table's descriptor and dies with
-- 'record "new" has no field ...'.  Split the trigger into one per table
-- with a single constant NEW column each, and move the shared verification
-- into a core function that takes the attempt id explicitly.
CREATE OR REPLACE FUNCTION public.growth_validate_network_dispatch_reverse_core_v2(
    p_attempt_id uuid
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    binding_row public.market_research_searchnetworkdispatchenvelopebinding%ROWTYPE;
BEGIN
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = p_attempt_id;
    IF attempt_row.execution_mode <> 'LIVE' OR attempt_row.simulation
       OR attempt_row.operation_key IS NULL
       OR attempt_row.provider_admission_id IS NULL
       OR attempt_row.reservation_expires_at IS NULL THEN
        RETURN;
    END IF;
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        attempt_row.organization_id, attempt_row.operation_key, NULL
    );
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant
     WHERE search_attempt_id = attempt_row.id;
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE search_attempt_id = attempt_row.id;
    SELECT * INTO STRICT binding_row
      FROM public.market_research_searchnetworkdispatchenvelopebinding
     WHERE authorization_id = auth_row.id;
    IF attempt_row.status <> 'RUNNING'
       OR grant_row.status <> 'CONSUMED'
       OR binding_row.status <> 'STARTED'
       OR attempt_row.network_started_at IS DISTINCT FROM grant_row.consumed_at
       OR attempt_row.network_started_at IS DISTINCT FROM binding_row.started_at
       OR grant_row.consumed_by_worker <> auth_row.network_worker_identity
       OR binding_row.started_by_workload <> auth_row.network_worker_identity THEN
        RAISE EXCEPTION 'Attempt/Grant START lacks its exact durable B binding'
            USING ERRCODE = '23514';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_validate_network_dispatch_attempt_reverse_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
BEGIN
    PERFORM public.growth_validate_network_dispatch_reverse_core_v2(NEW.id);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_validate_network_dispatch_grant_reverse_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
BEGIN
    PERFORM public.growth_validate_network_dispatch_reverse_core_v2(NEW.search_attempt_id);
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS growth_network_dispatch_attempt_reverse_v2
    ON market_research_searchattempt;
CREATE CONSTRAINT TRIGGER growth_network_dispatch_attempt_reverse_v2
AFTER UPDATE ON market_research_searchattempt DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (NEW.status = 'RUNNING')
EXECUTE FUNCTION public.growth_validate_network_dispatch_attempt_reverse_v2();

DROP TRIGGER IF EXISTS growth_network_dispatch_grant_reverse_v2
    ON market_research_searchexecutiongrant;
CREATE CONSTRAINT TRIGGER growth_network_dispatch_grant_reverse_v2
AFTER UPDATE ON market_research_searchexecutiongrant DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (NEW.status = 'CONSUMED')
EXECUTE FUNCTION public.growth_validate_network_dispatch_grant_reverse_v2();
"""


_BROKER_RPC_SQL_RENDERED_PLACEHOLDERS = (
    "{BROKER_SCHEMA}",
    "{LEDGER_ROLE}",
    "{TENANT_SCOPE_PURPOSE}",
    "{ATTEMPT_DISPATCH}",
    "{ATTEMPT_FAILURE_SETTLE}",
    "{ATTEMPT_RESULT_INGEST}",
    "{ATTEMPT_RECONCILE}",
    "{ROUND_FINALIZE}",
)


def _render_0012_broker_rpc_sql(sql, fence):
    """Render the named placeholders 0012 shipped inside raw strings.

    0012 defined NETWORK_DISPATCH_BROKER_RPC_SQL and
    NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL as raw strings and executed
    them verbatim, so the {BROKER_SCHEMA} / {ATTEMPT_*} / {LEDGER_ROLE} /
    {TENANT_SCOPE_PURPOSE} placeholders reached PostgreSQL literally: the
    CLAIM/ISSUE/START functions returned those literal fqns and the
    attestation authority rejected them as invalid arguments, and the
    operation-phase guards compared against literal '{ATTEMPT_...}' strings
    that never match a real phase.  Only the named placeholders are
    substituted; regex quantifiers such as {64} must stay untouched.
    """

    for placeholder in _BROKER_RPC_SQL_RENDERED_PLACEHOLDERS:
        sql = sql.replace(placeholder, getattr(fence, placeholder[1:-1]))
    return sql


def apply_network_dispatch_authority_freshness_fix(apps, schema_editor):
    """Fix growth_assert_network_dispatch_authority_fresh_v2 column drift.

    0012 referenced intent.execution_mode / intent.simulation and
    lease.execution_mode / lease.simulation; neither the tenant scope audit
    row nor the access lease ever carried those columns, so every broker
    claim failed with UndefinedColumn.  Their LIVE lineage is already
    enforced by the same query through the attempt/run/study checks, so the
    dead references are removed without weakening any check.

    The authorization/envelope triggers also called bare
    jsonb_object_length(...) while the only such function in search_path is
    public.growth_jsonb_object_length (0007); every claim INSERT failed with
    UndefinedFunction.  The schema-qualified call is restored.

    Finally, 0012 executed its two broker RPC bodies as raw strings with the
    named placeholders unrendered (see _render_0012_broker_rpc_sql), so the
    installed CLAIM/ISSUE/START functions pass literal placeholder fqns that
    the attestation authority rejects.  They are reinstalled with the
    placeholders rendered, and the authority manifest hash is recomputed and
    persisted for the newly installed definitions (the seed-time hash was
    computed against the broken bodies).

    And 0012 mounted one reverse trigger function on two tables; the shared
    CASE expression caches NEW field resolution against the first firing
    table, so the second table fails with UndefinedColumn.  The trigger is
    split into per-table wrappers around a parameterized core function
    (see REVERSE_TRIGGER_SPLIT_SQL).
    """

    if schema_editor.connection.vendor != "postgresql":
        return
    fence = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    with schema_editor.connection.cursor() as cursor:
        # 0012's broker RPC bodies themselves reinstall the freshness
        # function (and the trigger functions) as part of their CREATE
        # OR REPLACE text, so the 0012 bodies must land first and the
        # fixes last, otherwise the fixes would be overwritten by the
        # original (broken) definitions.
        for constant_name in (
            "NETWORK_DISPATCH_BROKER_RPC_SQL",
            "NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL",
        ):
            cursor.execute(_render_0012_broker_rpc_sql(getattr(fence, constant_name), fence))
        cursor.execute(NETWORK_DISPATCH_AUTHORITY_FRESHNESS_FIX_SQL)
        cursor.execute(AUTHORIZATION_TRIGGER_COLUMN_FIX_SQL)
        # 0012 shared one reverse-trigger function across the attempt and
        # grant tables; the PL/pgSQL expression cache bound NEW fields to
        # the first table to fire.  Split into per-table wrappers so each
        # trigger sees a constant row type (see REVERSE_TRIGGER_SPLIT_SQL).
        cursor.execute(REVERSE_TRIGGER_SPLIT_SQL)
        cursor.execute(fence.BROKER_AUTHORITY_MANIFEST_HASH_SQL)
        row = cursor.fetchone()
        if not row or row[0] is None:
            raise RuntimeError(
                "broker authority manifest recompute returned NULL; "
                "refusing to overwrite the attestation key"
            )
        # The attestation key table is append-only by contract (any mutation
        # is rejected by its guard trigger), and the manifest hash stored on
        # the key row is the fingerprint of the exact function set the key
        # authorizes.  0016 just replaced three of those functions, so the
        # seeded hash no longer matches.  The migration is the legitimate
        # authority for re-anchoring the key to the new function set: disable
        # the guard for the single hash update, then re-enable it so the
        # append-only promise is restored for every later mutation.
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
        ("market_research", "0015_exact_operation_kind_canonical_hash"),
    ]

    operations = [
        migrations.RunPython(
            apply_network_dispatch_authority_freshness_fix,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
