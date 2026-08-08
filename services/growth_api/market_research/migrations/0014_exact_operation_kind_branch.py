from django.db import migrations

LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
BROKER_ROLE = "showra_growth_live_shadow_broker"
DRY_RUN_ROLE = "showra_growth_dry_run"
SANDBOX_ROLE = "showra_growth_sandbox"
TENANT_SCOPE_PURPOSE = "LIVE_SHADOW_SEARCH_LEDGER"
ATTEMPT_DISPATCH = "ATTEMPT_DISPATCH"
ATTEMPT_FAILURE_SETTLE = "ATTEMPT_FAILURE_SETTLE"
ATTEMPT_RESULT_INGEST = "ATTEMPT_RESULT_INGEST"
ATTEMPT_RECONCILE = "ATTEMPT_RECONCILE"
ROUND_FINALIZE = "ROUND_FINALIZE"
ACCOUNT_DISCOVERY = "ACCOUNT_DISCOVERY"
SEARCH_KIND = "BUYER_EVIDENCE_SEARCH"

EXACT_OPERATION_KIND_BRANCH_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_operation_key_prefix_v1(
    expected_operation_kind text
)
RETURNS text
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT CASE expected_operation_kind
        WHEN 'ACCOUNT_DISCOVERY' THEN 'live-account-discovery'
        ELSE 'live-search'
    END;
$$;

CREATE OR REPLACE FUNCTION public.growth_acquire_search_reservation_lock_v2(
    expected_organization_id uuid,
    expected_search_run_id uuid,
    expected_operation_key text,
    expected_page_ordinal integer,
    expected_attempt_ordinal integer
)
RETURNS void
LANGUAGE plpgsql
VOLATILE
PARALLEL UNSAFE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    role_setting text;
    invoker_role text;
    canonical_operation_key text;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    canonical_operation_key := CASE
        WHEN expected_operation_key LIKE 'live-account-discovery:%'
        THEN 'live-account-discovery:' || expected_search_run_id::text
             || ':page:' || expected_page_ordinal::text
             || ':attempt:' || expected_attempt_ordinal::text
        ELSE 'live-search:' || expected_search_run_id::text
             || ':page:' || expected_page_ordinal::text
             || ':attempt:' || expected_attempt_ordinal::text
        END;
    IF invoker_role <> CURRENT_USER::text
       OR expected_page_ordinal < 1
       OR expected_attempt_ordinal < 1
       OR expected_operation_key IS DISTINCT FROM canonical_operation_key
       OR expected_operation_key !~
          '^(live-search|live-account-discovery):[0-9a-f-]{{36}}:page:[1-9][0-9]*:attempt:[1-9][0-9]*$'
       OR NOT EXISTS (
            SELECT 1
              FROM public.market_research_searchrun AS run
             WHERE run.id = expected_search_run_id
               AND run.organization_id = expected_organization_id
               AND run.execution_mode = 'LIVE'
               AND NOT run.simulation
       ) THEN
        RAISE EXCEPTION 'Search reservation lock scope is not authorized'
            USING ERRCODE = '42501';
    END IF;
    -- Keep the byte-for-byte v1 lock key so old and new application workers
    -- serialize one another during a rolling deployment.  The exact run and
    -- canonical operation-key checks above constrain this otherwise-native
    -- lock domain.
    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(expected_operation_key, 0)
    );
END;
$$;


CREATE OR REPLACE FUNCTION public.growth_enforce_live_shadow_tenant_lease_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    exact_lineage boolean;
    previous_lease public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    previous_found boolean;
    replacement_valid boolean;
    logical_now_value timestamptz;
BEGIN
    IF NEW.search_attempt_id IS NOT NULL THEN
        PERFORM 1
          FROM public.market_research_searchattempt
         WHERE id = NEW.search_attempt_id
         FOR UPDATE;
    END IF;
    SELECT * INTO previous_lease
      FROM public.market_research_liveshadowtenantaccesslease AS previous
     WHERE previous.organization_id = NEW.organization_id
       AND previous.operation_ref = NEW.operation_ref
       AND previous.operation_phase = NEW.operation_phase
     ORDER BY previous.revocation_epoch DESC, previous.issued_at DESC, previous.id DESC
    LIMIT 1
    FOR UPDATE;
    previous_found := FOUND;
    logical_now_value := public.growth_live_shadow_monotonic_now();
    IF NOT previous_found THEN
        replacement_valid := NEW.revocation_epoch = 1;
    ELSE
        replacement_valid := (
            NEW.revocation_epoch = previous_lease.revocation_epoch + 1
            AND (
                (
                    NEW.operation_phase = '{ATTEMPT_RECONCILE}'
                    AND EXISTS (
                        SELECT 1
                          FROM public.market_research_liveshadowtenantscopeaudit AS consumed
                         WHERE consumed.lease_id = previous_lease.id
                    )
                )
                OR (
                    NOT EXISTS (
                        SELECT 1
                          FROM public.market_research_liveshadowtenantscopeaudit AS consumed
                         WHERE consumed.lease_id = previous_lease.id
                    )
                    AND (
                        previous_lease.expires_at <= logical_now_value
                        OR EXISTS (
                            SELECT 1
                              FROM public.market_research_liveshadowtenantaccessrevocation
                                   AS revoked
                             WHERE revoked.lease_id = previous_lease.id
                               AND revoked.revocation_epoch >= previous_lease.revocation_epoch
                               AND revoked.revoked_at <= logical_now_value
                        )
                    )
                )
            )
        );
    END IF;
    SELECT EXISTS (
        SELECT 1
          FROM public.market_research_searchattempt AS attempt
          JOIN public.market_research_searchrun AS run
            ON run.id = attempt.search_run_id
           AND run.organization_id = attempt.organization_id
           AND run.execution_mode = 'LIVE'
           AND NOT run.simulation
          JOIN public.market_research_liveshadowstudy AS study
            ON study.id = run.study_id
           AND study.organization_id = run.organization_id
           AND study.execution_mode = 'LIVE'
           AND NOT study.simulation
           AND study.lineage_state = 'BOUND'
         WHERE attempt.id = NEW.search_attempt_id
           AND attempt.organization_id = NEW.organization_id
           AND attempt.execution_mode = 'LIVE'
           AND NOT attempt.simulation
           AND attempt.search_run_id = NEW.search_run_id
           AND run.study_id = NEW.study_id
           AND attempt.operation_key = NEW.operation_ref
           AND attempt.operation_key = (
            CASE attempt.operation_kind
                WHEN 'ACCOUNT_DISCOVERY' THEN 'live-account-discovery:'
                ELSE 'live-search:' END
            || run.id::text
            || ':page:' || attempt.page_ordinal::text
            || ':attempt:' || attempt.attempt_ordinal::text
       )
           AND attempt.provider_admission_id IS NOT NULL
           AND attempt.reservation_expires_at IS NOT NULL
           AND (
                NEW.operation_phase <> '{ATTEMPT_DISPATCH}'
                OR NEW.expires_at <= attempt.reservation_expires_at
           )
           AND (
                (NEW.operation_phase = '{ATTEMPT_DISPATCH}'
                 AND attempt.status = 'RESERVED')
                OR (NEW.operation_phase = '{ATTEMPT_FAILURE_SETTLE}'
                    AND attempt.status = 'RUNNING')
                OR (NEW.operation_phase = '{ATTEMPT_RECONCILE}')
                OR (NEW.operation_phase = '{ROUND_FINALIZE}'
                    AND attempt.status IN (
                        'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL',
                        'AMBIGUOUS', 'CANCELLED'
                    ))
           )
    ) INTO exact_lineage;
    IF NEW.token_sha256 !~ '^sha256:[0-9a-f]{{64}}$'
       OR NEW.allowed_db_role <> '{LEDGER_ROLE}'
       OR NEW.worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.purpose <> '{TENANT_SCOPE_PURPOSE}'
       OR NEW.operation_ref !~ (
            '^(live-search|live-account-discovery):[0-9a-f-]{{36}}:page:[1-9][0-9]*'
            || ':attempt:[1-9][0-9]*$'
       )
       OR NEW.operation_phase NOT IN (
            '{ATTEMPT_DISPATCH}', '{ATTEMPT_FAILURE_SETTLE}',
            '{ATTEMPT_RECONCILE}', '{ROUND_FINALIZE}'
       )
       OR NEW.study_id IS NULL
       OR NEW.search_run_id IS NULL
       OR NEW.search_attempt_id IS NULL
       OR NEW.expires_at <= NEW.issued_at
       OR NEW.expires_at - NEW.issued_at < interval '5 seconds'
       OR NEW.expires_at - NEW.issued_at > interval '300 seconds'
       OR abs(extract(epoch FROM (logical_now_value - NEW.issued_at))) > 5
       OR NEW.revocation_epoch < 1
       OR NOT replacement_valid
       OR NOT exact_lineage THEN
        RAISE EXCEPTION 'LIVE Shadow exact operation lease is not canonical'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;


CREATE OR REPLACE FUNCTION public.growth_live_shadow_begin_scope(
    raw_token text,
    exact_worker_identity text,
    exact_purpose text,
    exact_operation_ref text,
    exact_operation_phase text
)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    role_setting text;
    invoker_role text;
    capability_hash text;
    consumed_at_value timestamptz;
    transaction_id_value bigint;
    exact_lineage boolean;
    lease_found boolean;
    lock_lineage_found boolean;
    portfolio_id_value uuid;
    product_id_value uuid;
    assessment_id_value uuid;
    hypothesis_id_value uuid;
    mandate_id_value uuid;
    runtime_id_value uuid;
    provider_binding_id_value uuid;
    provider_admission_id_value uuid;
    study_id_value uuid;
    run_id_value uuid;
    quota_window_id_value uuid;
    logical_now_value timestamptz;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RAISE EXCEPTION 'LIVE Shadow exact operation capability rejected'
            USING ERRCODE = '42501';
    END IF;
    IF raw_token IS NULL
       OR raw_token !~ '^[A-Za-z0-9_-]{{43}}$'
       OR exact_worker_identity IS NULL
       OR exact_worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR exact_purpose IS DISTINCT FROM '{TENANT_SCOPE_PURPOSE}'
       OR exact_operation_ref IS NULL
       OR exact_operation_ref !~ (
            '^(live-search|live-account-discovery):[0-9a-f-]{{36}}:page:[1-9][0-9]*'
            || ':attempt:[1-9][0-9]*$'
       )
       OR exact_operation_phase NOT IN (
            '{ATTEMPT_DISPATCH}', '{ATTEMPT_FAILURE_SETTLE}',
            '{ATTEMPT_RESULT_INGEST}', '{ATTEMPT_RECONCILE}', '{ROUND_FINALIZE}'
       ) THEN
        RAISE EXCEPTION 'LIVE Shadow exact operation capability rejected'
            USING ERRCODE = '42501';
    END IF;

    capability_hash := 'sha256:' || encode(
        digest(convert_to(raw_token, 'UTF8'), 'sha256'),
        'hex'
    );
    SELECT * INTO lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE token_sha256 = capability_hash;
    lease_found := FOUND;
    IF lease_found THEN
        SELECT study.portfolio_snapshot_id,
               study.product_snapshot_id,
               study.product_promotion_assessment_id,
               study.product_market_hypothesis_id,
               study.mandate_id,
               study.runtime_binding_id,
               run.provider_binding_id,
               attempt.provider_admission_id,
               study.id,
               run.id,
               attempt.quota_window_id
          INTO portfolio_id_value, product_id_value, assessment_id_value,
               hypothesis_id_value, mandate_id_value, runtime_id_value,
               provider_binding_id_value, provider_admission_id_value,
               study_id_value, run_id_value, quota_window_id_value
          FROM public.market_research_searchattempt AS attempt
          JOIN public.market_research_searchrun AS run
            ON run.id = attempt.search_run_id
          JOIN public.market_research_liveshadowstudy AS study
            ON study.id = run.study_id
         WHERE attempt.id = lease_row.search_attempt_id
           AND attempt.search_run_id = lease_row.search_run_id
           AND run.study_id = lease_row.study_id;
        lock_lineage_found := FOUND;
    ELSE
        lock_lineage_found := false;
    END IF;
    IF lock_lineage_found THEN
        -- Global order: frozen associations / Run / Study / Admission,
        -- phase quota when needed, Attempt, Lease, then Grant/audit DML.
        PERFORM 1
          FROM public.portfolio_portfoliosnapshot
         WHERE id = portfolio_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.portfolio_productsnapshot
         WHERE id = product_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.portfolio_productpromotionassessment
         WHERE id = assessment_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.portfolio_productmarkethypothesis
         WHERE id = hypothesis_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.teams_growthmandate
         WHERE id = mandate_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.team_runtime_teamruntimebinding
         WHERE id = runtime_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.market_research_searchproviderbinding
         WHERE id = provider_binding_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.market_research_searchprovideradmission
         WHERE id = provider_admission_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.market_research_liveshadowstudy
         WHERE id = study_id_value
         FOR UPDATE;
        PERFORM 1
          FROM public.market_research_searchrun
         WHERE id = run_id_value
         FOR UPDATE;
        IF lease_row.operation_phase = '{ATTEMPT_FAILURE_SETTLE}' THEN
            PERFORM 1
              FROM public.market_research_liveproviderquotawindow
             WHERE id = quota_window_id_value
             FOR UPDATE;
        END IF;
        PERFORM 1
          FROM public.market_research_searchattempt
         WHERE id = lease_row.search_attempt_id
         FOR UPDATE;
        SELECT * INTO lease_row
          FROM public.market_research_liveshadowtenantaccesslease
         WHERE id = lease_row.id
         FOR UPDATE;
    END IF;
    logical_now_value := public.growth_live_shadow_monotonic_now();

    SELECT EXISTS (
        SELECT 1
          FROM public.market_research_searchattempt AS attempt
          JOIN public.market_research_searchrun AS run
            ON run.id = attempt.search_run_id
           AND run.organization_id = attempt.organization_id
           AND run.execution_mode = 'LIVE'
           AND NOT run.simulation
          JOIN public.market_research_liveshadowstudy AS study
            ON study.id = run.study_id
           AND study.organization_id = run.organization_id
           AND study.execution_mode = 'LIVE'
           AND NOT study.simulation
           AND study.lineage_state = 'BOUND'
          JOIN public.market_research_searchproviderbinding AS binding
            ON binding.id = run.provider_binding_id
           AND binding.id = study.search_provider_binding_id
           AND binding.organization_id = run.organization_id
           AND binding.execution_mode = 'LIVE'
           AND NOT binding.simulation
          JOIN public.market_research_searchprovideradmission AS admission
            ON admission.id = attempt.provider_admission_id
           AND admission.organization_id = attempt.organization_id
           AND admission.provider_binding_id = binding.id
           AND admission.execution_mode = 'LIVE'
           AND NOT admission.simulation
           AND admission.operation_scope = 'SEARCH_ONLY'
           AND admission.max_source_fetches = 0
         WHERE attempt.id = lease_row.search_attempt_id
           AND attempt.organization_id = lease_row.organization_id
           AND attempt.execution_mode = 'LIVE'
           AND NOT attempt.simulation
           AND attempt.search_run_id = lease_row.search_run_id
           AND run.study_id = lease_row.study_id
           AND attempt.operation_key = lease_row.operation_ref
           AND attempt.operation_key = (
            CASE attempt.operation_kind
                WHEN 'ACCOUNT_DISCOVERY' THEN 'live-account-discovery:'
                ELSE 'live-search:' END
            || run.id::text
            || ':page:' || attempt.page_ordinal::text
            || ':attempt:' || attempt.attempt_ordinal::text
       )
           AND attempt.query_hash = run.query_hash
           AND attempt.provider_id = run.provider_id
           AND attempt.provider_version = run.provider_version
           AND attempt.source_id = run.source_id
           AND attempt.source_policy_hash = run.source_policy_hash
           AND run.product_snapshot_id = study.product_snapshot_id
           AND run.product_snapshot_hash = study.product_snapshot_hash
           AND run.mandate_id = study.mandate_id
           AND run.mandate_version = study.mandate_version
           AND run.runtime_binding_id = study.runtime_binding_id
           AND run.runtime_activation_epoch = study.runtime_activation_epoch
           AND run.runtime_generation = study.runtime_generation
           AND (
                lease_row.operation_phase <> '{ATTEMPT_DISPATCH}'
                OR (
                    attempt.reservation_expires_at > logical_now_value
                    AND admission.expires_at > logical_now_value
                    AND study.expires_at > logical_now_value
                )
           )
           AND (
                (lease_row.operation_phase = '{ATTEMPT_DISPATCH}'
                 AND attempt.status = 'RESERVED')
                OR (lease_row.operation_phase = '{ATTEMPT_FAILURE_SETTLE}'
                    AND attempt.status = 'RUNNING')
                OR (lease_row.operation_phase = '{ATTEMPT_RECONCILE}')
                OR (lease_row.operation_phase = '{ROUND_FINALIZE}'
                    AND attempt.status IN (
                        'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL',
                        'AMBIGUOUS', 'CANCELLED'
                    )
                    AND attempt.ledger_completed_at IS NOT NULL
                    AND run.status = 'RUNNING')
           )
    ) INTO exact_lineage;

    IF NOT lease_found
       OR lease_row.allowed_db_role <> invoker_role
       OR lease_row.worker_identity <> exact_worker_identity
       OR lease_row.purpose <> exact_purpose
       OR lease_row.operation_ref <> exact_operation_ref
       OR lease_row.operation_phase <> exact_operation_phase
       OR lease_row.study_id IS NULL
       OR lease_row.search_run_id IS NULL
       OR lease_row.search_attempt_id IS NULL
       OR lease_row.issued_at > logical_now_value
       OR lease_row.expires_at <= logical_now_value
       OR NOT exact_lineage
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccesslease AS newer
             WHERE newer.organization_id = lease_row.organization_id
               AND newer.operation_ref = lease_row.operation_ref
               AND newer.operation_phase = lease_row.operation_phase
               AND newer.revocation_epoch > lease_row.revocation_epoch
       )
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revocation
             WHERE revocation.lease_id = lease_row.id
               AND revocation.revocation_epoch >= lease_row.revocation_epoch
               AND revocation.revoked_at <= logical_now_value
       )
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantscopeaudit AS consumed
             WHERE consumed.lease_id = lease_row.id
       ) THEN
        RAISE EXCEPTION 'LIVE Shadow exact operation capability rejected'
            USING ERRCODE = '42501';
    END IF;

    consumed_at_value := logical_now_value;
    transaction_id_value := txid_current();
    INSERT INTO public.market_research_liveshadowtenantscopeaudit (
        id, created_at, updated_at, lease_id, organization_id,
        allowed_db_role, worker_identity, purpose, operation_ref,
        operation_phase, study_id, search_run_id, search_attempt_id,
        invoker_current_user, invoker_session_user, backend_pid,
        transaction_id, consumed_at
    ) VALUES (
        gen_random_uuid(), consumed_at_value, consumed_at_value, lease_row.id,
        lease_row.organization_id, lease_row.allowed_db_role,
        lease_row.worker_identity, lease_row.purpose, lease_row.operation_ref,
        lease_row.operation_phase, lease_row.study_id, lease_row.search_run_id,
        lease_row.search_attempt_id, invoker_role, SESSION_USER::text,
        pg_backend_pid(), transaction_id_value, consumed_at_value
    );
    RETURN lease_row.organization_id;
END;
$$;


CREATE OR REPLACE FUNCTION public.growth_live_shadow_operation_context()
RETURNS TABLE (
    scoped_organization_id uuid,
    scoped_study_id uuid,
    scoped_search_run_id uuid,
    scoped_search_attempt_id uuid,
    scoped_operation_ref text,
    scoped_operation_phase text,
    scoped_worker_identity text,
    scoped_provider_binding_id uuid,
    scoped_provider_admission_id uuid,
    scoped_quota_window_id uuid,
    scoped_portfolio_snapshot_id uuid,
    scoped_product_snapshot_id uuid,
    scoped_assessment_id uuid,
    scoped_hypothesis_id uuid,
    scoped_mandate_id uuid,
    scoped_runtime_binding_id uuid,
    scoped_team_run_id uuid,
    scoped_logical_now timestamptz
)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
ROWS 1
AS $$
DECLARE
    role_setting text;
    invoker_role text;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT scope.organization_id,
           scope.study_id,
           scope.search_run_id,
           scope.search_attempt_id,
           scope.operation_ref::text,
           scope.operation_phase::text,
           scope.worker_identity::text,
           binding.id,
           admission.id,
           attempt.quota_window_id,
           portfolio.id,
           product.id,
           assessment.id,
           hypothesis.id,
           mandate.id,
           runtime.id,
           assessment.team_run_id,
           scope.consumed_at
      FROM public.market_research_liveshadowtenantscopeaudit AS scope
      JOIN public.market_research_liveshadowtenantaccesslease AS lease
        ON lease.id = scope.lease_id
       AND lease.organization_id = scope.organization_id
       AND lease.worker_identity = scope.worker_identity
       AND lease.allowed_db_role = scope.allowed_db_role
       AND lease.purpose = scope.purpose
       AND lease.operation_ref = scope.operation_ref
       AND lease.operation_phase = scope.operation_phase
       AND lease.study_id = scope.study_id
       AND lease.search_run_id = scope.search_run_id
       AND lease.search_attempt_id = scope.search_attempt_id
      JOIN public.market_research_searchattempt AS attempt
        ON attempt.id = scope.search_attempt_id
       AND attempt.organization_id = scope.organization_id
       AND attempt.search_run_id = scope.search_run_id
       AND attempt.operation_key = scope.operation_ref
       AND attempt.execution_mode = 'LIVE'
       AND NOT attempt.simulation
      JOIN public.market_research_searchrun AS run
        ON run.id = scope.search_run_id
       AND run.id = attempt.search_run_id
       AND run.organization_id = scope.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = scope.study_id
       AND study.id = run.study_id
       AND study.organization_id = scope.organization_id
       AND study.execution_mode = 'LIVE'
       AND NOT study.simulation
       AND study.lineage_state = 'BOUND'
      JOIN public.portfolio_portfoliosnapshot AS portfolio
        ON portfolio.id = study.portfolio_snapshot_id
       AND portfolio.organization_id = scope.organization_id
       AND portfolio.execution_mode = 'LIVE'
       AND NOT portfolio.simulation
       AND portfolio.content_hash = study.portfolio_snapshot_hash
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = study.product_snapshot_id
       AND product.portfolio_snapshot_id = portfolio.id
       AND product.organization_id = scope.organization_id
       AND product.execution_mode = 'LIVE'
       AND NOT product.simulation
       AND product.content_hash = study.product_snapshot_hash
      JOIN public.portfolio_productpromotionassessment AS assessment
        ON assessment.id = study.product_promotion_assessment_id
       AND assessment.portfolio_snapshot_id = portfolio.id
       AND assessment.product_snapshot_id = product.id
       AND assessment.organization_id = scope.organization_id
       AND assessment.execution_mode = 'LIVE'
       AND NOT assessment.simulation
       AND assessment.status = 'READY'
       AND assessment.rule_bundle_version = 'STRICT_V2'
       AND assessment.content_hash = study.product_promotion_assessment_hash
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = study.product_market_hypothesis_id
       AND hypothesis.portfolio_snapshot_id = portfolio.id
       AND hypothesis.product_snapshot_id = product.id
       AND hypothesis.product_promotion_assessment_id = assessment.id
       AND hypothesis.organization_id = scope.organization_id
       AND hypothesis.execution_mode = 'LIVE'
       AND NOT hypothesis.simulation
       AND hypothesis.content_hash = study.product_market_hypothesis_hash
       AND hypothesis.version = study.product_market_hypothesis_version
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = study.mandate_id
       AND mandate.id = assessment.mandate_id
       AND mandate.id = hypothesis.mandate_id
       AND mandate.organization_id = scope.organization_id
       AND mandate.execution_mode = 'LIVE'
       AND mandate.version = study.mandate_version
      JOIN public.team_runtime_teamruntimebinding AS runtime
        ON runtime.id = study.runtime_binding_id
       AND runtime.organization_id = scope.organization_id
       AND runtime.execution_mode = 'LIVE'
       AND NOT runtime.simulation
       AND runtime.execution_profile = 'LIVE_SHADOW'
       AND runtime.mandate_id = mandate.id
       AND runtime.mandate_version = mandate.version
       AND runtime.activation_epoch = study.runtime_activation_epoch
       AND runtime.generation = study.runtime_generation
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = study.search_provider_binding_id
       AND binding.id = run.provider_binding_id
       AND binding.organization_id = scope.organization_id
       AND binding.execution_mode = 'LIVE'
       AND NOT binding.simulation
      JOIN public.market_research_searchprovideradmission AS admission
        ON admission.id = attempt.provider_admission_id
       AND admission.organization_id = scope.organization_id
       AND admission.provider_binding_id = binding.id
       AND admission.execution_mode = 'LIVE'
       AND NOT admission.simulation
       AND admission.operation_scope = 'SEARCH_ONLY'
       AND admission.max_source_fetches = 0
     WHERE scope.invoker_current_user = invoker_role
       AND scope.invoker_session_user = SESSION_USER::text
       AND scope.allowed_db_role = invoker_role
       AND scope.backend_pid = pg_backend_pid()
       AND scope.transaction_id = txid_current()
       AND lease.revocation_epoch >= 1
       AND lease.issued_at <= scope.consumed_at
       AND lease.expires_at > scope.consumed_at
       AND attempt.operation_key = (
            CASE attempt.operation_kind
                WHEN 'ACCOUNT_DISCOVERY' THEN 'live-account-discovery:'
                ELSE 'live-search:' END
            || run.id::text
            || ':page:' || attempt.page_ordinal::text
            || ':attempt:' || attempt.attempt_ordinal::text
       )
       AND attempt.query_hash = run.query_hash
       AND attempt.provider_id = run.provider_id
       AND attempt.provider_version = run.provider_version
       AND attempt.source_id = run.source_id
       AND attempt.source_policy_hash = run.source_policy_hash
       AND run.product_snapshot_id = study.product_snapshot_id
       AND run.product_snapshot_hash = study.product_snapshot_hash
       AND run.mandate_id = study.mandate_id
       AND run.mandate_version = study.mandate_version
       AND run.runtime_binding_id = study.runtime_binding_id
       AND run.runtime_activation_epoch = study.runtime_activation_epoch
       AND run.runtime_generation = study.runtime_generation
       AND (
            scope.operation_phase <> '{ATTEMPT_DISPATCH}'
            OR (
                attempt.reservation_expires_at > scope.consumed_at
                AND admission.expires_at > scope.consumed_at
                AND study.expires_at > scope.consumed_at
                AND hypothesis.status = 'SELECTED'
                AND hypothesis.stale_reason_codes = '[]'::jsonb
                AND mandate.status = 'ACTIVE'
                AND mandate.effective_from <= scope.consumed_at
                AND (mandate.expires_at IS NULL
                     OR mandate.expires_at > scope.consumed_at)
                AND runtime.desired_state = 'RUNNING'
                AND runtime.observed_state IN ('PROVISIONED', 'RUNNING')
            )
       )
       AND (
            (scope.operation_phase = '{ATTEMPT_DISPATCH}'
             AND attempt.status IN ('RESERVED', 'RUNNING'))
            OR (scope.operation_phase = '{ATTEMPT_FAILURE_SETTLE}'
                AND attempt.status IN (
                    'RUNNING', 'SUCCEEDED', 'FAILED_RETRYABLE',
                    'FAILED_TERMINAL', 'AMBIGUOUS', 'CANCELLED'
                ))
            OR (scope.operation_phase = '{ATTEMPT_RECONCILE}')
            OR (scope.operation_phase = '{ROUND_FINALIZE}'
                AND attempt.status IN (
                    'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL',
                    'AMBIGUOUS', 'CANCELLED'
                )
                AND attempt.ledger_completed_at IS NOT NULL)
       )
       AND NOT EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revocation
             WHERE revocation.lease_id = lease.id
               AND revocation.revocation_epoch >= lease.revocation_epoch
               AND revocation.revoked_at <= scope.consumed_at
       )
     LIMIT 1;
END;
$$;
"""


def apply_operation_kind_branch(apps, schema_editor):
    """PostgreSQL-only: branch canonical operation keys on operation kind.

    Replaces the buyer-evidence-only key grammar from 0012 with an
    operation-kind-discriminated grammar.  Account discovery attempts get
    'live-account-discovery:...' keys; every other attempt keeps the v1
    'live-search:...' key so in-flight buyer-evidence runs keep their
    existing keys and advisory-lock domains during rolling deploys.
    """

    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        # psycopg3 parses '%' placeholders when params are passed; the SQL
        # uses PostgreSQL %ROWTYPE, so execute without params (0012 pattern).
        cursor.execute(EXACT_OPERATION_KIND_BRANCH_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0013_search_attempt_operation_kind"),
    ]

    operations = [
        migrations.RunPython(
            apply_operation_kind_branch,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
