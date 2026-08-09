from django.db import migrations

# 修复 growth_live_shadow_operation_context 的 planner 慢路径：
# 函数体是 14+ 表 JOIN，且查询里含 pg_backend_pid()/txid_current() 等
# volatile 表达式，plpgsql 无法缓存 SPI 计划，RLS policy 每行评估都重新
# 规划。默认 join 搜索空间下每次规划约 1.3s（EXPLAIN 实测：空表也
# 1300ms），一次 settle UPDATE 触发两次 policy 调用 >5s，撞上
# growth_enforce_search_attempt_production_v1 的 5 秒窗口导致合法
# ledger 完成被误拒（"database time once"）。加 SET join_collapse_limit /
# from_collapse_limit = 4 收紧规划空间后约 12-22ms，语义不变（仅影响
# planner 搜索策略，不影响查询结果）。

_FORWARD_SQL = """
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
     scoped_logical_now timestamp with time zone
 )
 LANGUAGE plpgsql
 SECURITY DEFINER ROWS 1
 SET search_path TO 'pg_catalog', 'public'
 SET row_security TO 'off'
 SET join_collapse_limit = 4
 SET from_collapse_limit = 4
AS $function$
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
    IF invoker_role <> 'showra_growth_live_shadow_ledger' THEN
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
            scope.operation_phase <> 'ATTEMPT_DISPATCH'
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
            (scope.operation_phase = 'ATTEMPT_DISPATCH'
             AND attempt.status IN ('RESERVED', 'RUNNING'))
            OR (scope.operation_phase = 'ATTEMPT_FAILURE_SETTLE'
                AND attempt.status IN (
                    'RUNNING', 'SUCCEEDED', 'FAILED_RETRYABLE',
                    'FAILED_TERMINAL', 'AMBIGUOUS', 'CANCELLED'
                ))
            OR (scope.operation_phase = 'ATTEMPT_RECONCILE')
            OR (scope.operation_phase = 'ROUND_FINALIZE'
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
$function$

"""

_REVERSE_SQL = """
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
     scoped_logical_now timestamp with time zone
 )
 LANGUAGE plpgsql
 SECURITY DEFINER ROWS 1
 SET search_path TO 'pg_catalog', 'public'
 SET row_security TO 'off'
AS $function$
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
    IF invoker_role <> 'showra_growth_live_shadow_ledger' THEN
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
            scope.operation_phase <> 'ATTEMPT_DISPATCH'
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
            (scope.operation_phase = 'ATTEMPT_DISPATCH'
             AND attempt.status IN ('RESERVED', 'RUNNING'))
            OR (scope.operation_phase = 'ATTEMPT_FAILURE_SETTLE'
                AND attempt.status IN (
                    'RUNNING', 'SUCCEEDED', 'FAILED_RETRYABLE',
                    'FAILED_TERMINAL', 'AMBIGUOUS', 'CANCELLED'
                ))
            OR (scope.operation_phase = 'ATTEMPT_RECONCILE')
            OR (scope.operation_phase = 'ROUND_FINALIZE'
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
$function$

"""


def install_planner_fence(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        # sqlite（CI 测试库）不执行 PL/pgSQL：planner fence 只对 PostgreSQL
        # 生产/门禁库生效。
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_FORWARD_SQL)


def remove_planner_fence(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0024_attempt_lineage_constraint_cancelled_ledger"),
    ]

    operations = [
        migrations.RunPython(install_planner_fence, remove_planner_fence),
    ]
