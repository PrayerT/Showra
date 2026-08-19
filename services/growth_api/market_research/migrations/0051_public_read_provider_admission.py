from importlib import import_module

from django.db import migrations, models

PUBLIC_READ_ADMISSION_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_search_provider_admission_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'SearchProviderAdmission is immutable'
            USING ERRCODE = '23514';
    END IF;
    IF NOT (
           (NEW.operation_scope = 'SEARCH_ONLY' AND NEW.max_source_fetches = 0)
        OR (NEW.operation_scope = 'PUBLIC_READ'
            AND NEW.max_source_fetches BETWEEN 1 AND 5)
       )
       OR NEW.customer_side_effects
       OR NEW.customer_write_operations
       OR NEW.expires_at <= NEW.issued_at
       OR public.growth_canonical_sha256(NEW.admission_document)
          IS DISTINCT FROM NEW.admission_hash
       OR NEW.admission_document ->> 'admission_key' <> NEW.admission_key
       OR NEW.admission_document ->> 'organization_id' <> NEW.organization_id::text
       OR NEW.admission_document ->> 'provider_binding_id' <> NEW.provider_binding_id::text
       OR NEW.admission_document ->> 'operation_scope' <> NEW.operation_scope
       OR (NEW.admission_document ->> 'max_source_fetches')::integer
          <> NEW.max_source_fetches
       OR (NEW.operation_scope = 'PUBLIC_READ' AND NOT EXISTS (
           SELECT 1
             FROM public.market_research_searchproviderbinding AS binding
            WHERE binding.id = NEW.provider_binding_id
              AND binding.organization_id = NEW.organization_id
              AND binding.supports_fetch
       )) THEN
        RAISE EXCEPTION 'SearchProviderAdmission is not canonical read authority'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
"""


PUBLIC_READ_FETCH_SCOPE_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_fetch_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = run.study_id
       AND study.organization_id = NEW.organization_id
       AND study.admitted_at <= NEW.reserved_at
       AND NEW.reserved_at < study.expires_at
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = NEW.fetch_provider_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.admitted_at <= NEW.reserved_at
       AND (binding.expires_at IS NULL OR NEW.reserved_at < binding.expires_at)
       AND (binding.source_policy_expires_at IS NULL
            OR NEW.reserved_at < binding.source_policy_expires_at)
       AND binding.supports_fetch
      JOIN public.market_research_searchprovideradmission AS admission
        ON admission.id = NEW.provider_admission_id
       AND admission.organization_id = NEW.organization_id
       AND admission.provider_binding_id = NEW.fetch_provider_binding_id
       AND admission.operation_scope = 'PUBLIC_READ'
       AND admission.max_source_fetches BETWEEN 1 AND 5
       AND admission.issued_at <= NEW.reserved_at
       AND NEW.reserved_at < admission.expires_at
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND run.status IN ('RUNNING', 'COMPLETED')
       AND EXISTS (
           SELECT 1 FROM public.market_research_searchcandidateobservation AS cand
            WHERE cand.id = NEW.candidate_observation_id
              AND cand.search_run_id = NEW.search_run_id
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SourceFetchAttempt run/study/binding/admission lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.customer_side_effects OR NEW.charged_cost_micros > NEW.reserved_cost_micros
       OR (NEW.status = 'AMBIGUOUS' AND NEW.network_started_at IS NULL)
       OR (NEW.status IN ('FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS')
           AND NEW.network_started_at IS NOT NULL
           AND NEW.charged_cost_micros <> NEW.reserved_cost_micros) THEN
        RAISE EXCEPTION 'SourceFetchAttempt lifecycle or worst-case charge is invalid'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
"""


PUBLIC_READ_LOCK_ASSOCIATIONS_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_lock_search_associations(
    expected_organization_id uuid,
    expected_search_run_id uuid,
    expected_provider_admission_id uuid
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_portfolio_id uuid;
    v_product_id uuid;
    v_assessment_id uuid;
    v_hypothesis_id uuid;
    v_mandate_id uuid;
    v_runtime_id uuid;
    v_search_provider_binding_id uuid;
    v_authorized_provider_binding_id uuid;
    v_study_id uuid;
BEGIN
    IF expected_organization_id IS DISTINCT FROM
       public.growth_live_shadow_organization_id() THEN
        RAISE EXCEPTION 'LIVE Shadow organization context mismatch'
            USING ERRCODE = '42501';
    END IF;

    SELECT study.portfolio_snapshot_id,
           study.product_snapshot_id,
           study.product_promotion_assessment_id,
           study.product_market_hypothesis_id,
           study.mandate_id,
           study.runtime_binding_id,
           run.provider_binding_id,
           admission.provider_binding_id,
           study.id
      INTO v_portfolio_id, v_product_id, v_assessment_id, v_hypothesis_id,
           v_mandate_id, v_runtime_id, v_search_provider_binding_id,
           v_authorized_provider_binding_id, v_study_id
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = run.study_id
       AND study.organization_id = expected_organization_id
      JOIN public.market_research_searchprovideradmission AS admission
        ON admission.id = expected_provider_admission_id
       AND admission.organization_id = expected_organization_id
      JOIN public.market_research_searchproviderbinding AS authorized_binding
        ON authorized_binding.id = admission.provider_binding_id
       AND authorized_binding.organization_id = expected_organization_id
     WHERE run.id = expected_search_run_id
       AND run.organization_id = expected_organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND (
           (admission.operation_scope = 'SEARCH_ONLY'
            AND admission.max_source_fetches = 0
            AND admission.provider_binding_id = run.provider_binding_id)
           OR
           (admission.operation_scope = 'PUBLIC_READ'
            AND admission.max_source_fetches BETWEEN 1 AND 5
            AND authorized_binding.supports_fetch)
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIVE Shadow operation association lineage mismatch'
            USING ERRCODE = '23503';
    END IF;

    PERFORM 1 FROM public.portfolio_portfoliosnapshot WHERE id = v_portfolio_id FOR UPDATE;
    PERFORM 1 FROM public.portfolio_productsnapshot WHERE id = v_product_id FOR UPDATE;
    PERFORM 1 FROM public.portfolio_productpromotionassessment
      WHERE id = v_assessment_id FOR UPDATE;
    PERFORM 1 FROM public.portfolio_productmarkethypothesis
      WHERE id = v_hypothesis_id FOR UPDATE;
    PERFORM 1 FROM public.teams_growthmandate WHERE id = v_mandate_id FOR UPDATE;
    PERFORM 1 FROM public.team_runtime_teamruntimebinding WHERE id = v_runtime_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchproviderbinding
      WHERE id IN (v_search_provider_binding_id, v_authorized_provider_binding_id)
      ORDER BY id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchprovideradmission
      WHERE id = expected_provider_admission_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_liveshadowstudy WHERE id = v_study_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchrun WHERE id = expected_search_run_id FOR UPDATE;
END;
$$;
"""


def install_public_read_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(PUBLIC_READ_LOCK_ASSOCIATIONS_SQL)
        cursor.execute(PUBLIC_READ_ADMISSION_GUARD_SQL)
        cursor.execute(PUBLIC_READ_FETCH_SCOPE_GUARD_SQL)


def restore_search_only_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    search_migration = import_module(
        "market_research.migrations.0010_searchattempt_ledger_completed_at_and_more"
    )
    fetch_migration = import_module(
        "market_research.migrations.0020_sourcefetchattempt_live_shadow_fence"
    )
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(search_migration.LOCK_ASSOCIATIONS_SQL)
        cursor.execute(search_migration.PRODUCTION_LEDGER_GUARDS_SQL)
        cursor.execute(fetch_migration.FETCH_SCOPE_GUARD_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0050_live_only_agent_maintained_ledger_rls"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="searchprovideradmission",
            name="market_research_search_admission_scope_only",
        ),
        migrations.AddConstraint(
            model_name="searchprovideradmission",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(operation_scope="SEARCH_ONLY", max_source_fetches=0)
                    | models.Q(
                        operation_scope="PUBLIC_READ",
                        max_source_fetches__gte=1,
                        max_source_fetches__lte=5,
                    )
                ),
                name="market_research_search_admission_scope_only",
            ),
        ),
        migrations.RunPython(
            install_public_read_guards,
            reverse_code=restore_search_only_guards,
        ),
    ]
