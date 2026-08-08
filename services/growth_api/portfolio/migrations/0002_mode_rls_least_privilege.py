from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

MODE_TABLES = (
    "portfolio_simulationscenario",
    "portfolio_scenariomanifestitem",
    "portfolio_simulationoverride",
    "portfolio_portfoliosnapshot",
    "portfolio_portfoliosnapshotitem",
    "portfolio_productsnapshot",
    "portfolio_productpromotiongateresult",
    "portfolio_productpromotionassessment",
    "portfolio_productmarkethypothesis",
    "portfolio_opportunitybacklogitem",
)

CONTROL_TABLES = (
    "portfolio_catalogorganizationlink",
    "portfolio_catalogportfoliosyncstate",
    "portfolio_catalogeventreceipt",
    "portfolio_portfolioreadmodel",
)

# Mode Workers can consume the organization mapping, read-only Catalog projection,
# frozen Scenario inputs, and their own mode rows.  Catalog reconciliation state and
# event receipts remain control-plane only.
READ_TABLES = (
    "portfolio_catalogorganizationlink",
    "portfolio_portfolioreadmodel",
    *MODE_TABLES,
)

INSERT_TABLES = (
    "portfolio_portfoliosnapshot",
    "portfolio_portfoliosnapshotitem",
    "portfolio_productsnapshot",
    "portfolio_productpromotiongateresult",
    "portfolio_productpromotionassessment",
    "portfolio_productmarkethypothesis",
    "portfolio_opportunitybacklogitem",
)

UPDATE_COLUMNS = {
    "portfolio_productmarkethypothesis": (
        "status",
        "selection_rationale",
        "stale_reason_codes",
        "updated_at",
    ),
    "portfolio_opportunitybacklogitem": (
        "priority",
        "priority_reason_codes",
        "blocked_reason_codes",
        "next_review_at",
        "last_team_run_id",
        "updated_at",
    ),
}

ALL_TABLES = (*CONTROL_TABLES, *MODE_TABLES)

SCOPE_TRIGGER_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_portfolio_snapshot_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.team_runtime_teamrun AS run
      JOIN public.portfolio_catalogorganizationlink AS link
        ON link.id = NEW.catalog_organization_link_id
       AND link.organization_id = NEW.organization_id
     WHERE run.id = NEW.team_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = NEW.execution_mode
       AND run.simulation = NEW.simulation
       AND run.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND run.correlation_id = NEW.correlation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PortfolioSnapshot scope mismatch' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_portfolio_item_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.portfolio_portfoliosnapshot AS snap
      JOIN public.portfolio_portfolioreadmodel AS source
        ON source.id = NEW.source_read_model_id
       AND source.organization_id = NEW.organization_id
       AND source.catalog_product_id = NEW.catalog_product_id
       AND source.catalog_snapshot_id = NEW.catalog_snapshot_id
       AND source.catalog_snapshot_version = NEW.catalog_snapshot_version
       AND source.sequence = NEW.sequence
       AND source.content_hash = NEW.index_content_hash
     WHERE snap.id = NEW.portfolio_snapshot_id
       AND snap.organization_id = NEW.organization_id
       AND snap.execution_mode = NEW.execution_mode
       AND snap.simulation = NEW.simulation
       AND snap.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PortfolioSnapshotItem scope mismatch' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_product_snapshot_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.portfolio_portfoliosnapshot AS snap
      JOIN public.portfolio_portfoliosnapshotitem AS item
        ON item.id = NEW.portfolio_snapshot_item_id
       AND item.portfolio_snapshot_id = snap.id
       AND item.organization_id = NEW.organization_id
       AND item.execution_mode = NEW.execution_mode
       AND item.simulation = NEW.simulation
       AND item.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND item.catalog_product_id = NEW.catalog_product_id
       AND item.catalog_snapshot_id = NEW.catalog_snapshot_id
       AND item.catalog_snapshot_version = NEW.catalog_snapshot_version
       AND item.sequence = NEW.sequence
       AND item.index_content_hash = NEW.catalog_content_hash
     WHERE snap.id = NEW.portfolio_snapshot_id
       AND snap.organization_id = NEW.organization_id
       AND snap.execution_mode = NEW.execution_mode
       AND snap.simulation = NEW.simulation
       AND snap.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProductSnapshot scope mismatch' USING ERRCODE = '23503';
    END IF;

    IF NEW.simulation_override_id IS NOT NULL THEN
        PERFORM 1
          FROM public.portfolio_simulationoverride AS override_row
         WHERE override_row.id = NEW.simulation_override_id
           AND override_row.organization_id = NEW.organization_id
           AND override_row.execution_mode = NEW.execution_mode
           AND override_row.simulation = NEW.simulation
           AND override_row.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
           AND override_row.catalog_product_id = NEW.catalog_product_id
           AND override_row.base_catalog_snapshot_id = NEW.catalog_snapshot_id
           AND override_row.base_catalog_snapshot_version = NEW.catalog_snapshot_version
           AND override_row.base_content_hash = NEW.catalog_content_hash;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ProductSnapshot override scope mismatch' USING ERRCODE = '23503';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_promotion_gate_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.team_runtime_teamrun AS run
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
      JOIN public.portfolio_portfoliosnapshot AS snap
        ON snap.id = NEW.portfolio_snapshot_id
       AND snap.team_run_id = run.id
       AND snap.organization_id = NEW.organization_id
       AND snap.execution_mode = NEW.execution_mode
       AND snap.simulation = NEW.simulation
       AND snap.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_portfoliosnapshotitem AS item
        ON item.portfolio_snapshot_id = snap.id
       AND item.catalog_product_id = NEW.catalog_product_id
       AND item.catalog_snapshot_id = NEW.catalog_snapshot_id
       AND item.catalog_snapshot_version = NEW.catalog_snapshot_version
       AND item.index_content_hash = NEW.index_content_hash
     WHERE run.id = NEW.team_run_id
       AND run.mandate_id = mandate.id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = NEW.execution_mode
       AND run.simulation = NEW.simulation
       AND run.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProductPromotionGateResult scope mismatch' USING ERRCODE = '23503';
    END IF;

    IF NEW.product_snapshot_id IS NOT NULL THEN
        PERFORM 1
          FROM public.portfolio_productsnapshot AS product
         WHERE product.id = NEW.product_snapshot_id
           AND product.portfolio_snapshot_id = NEW.portfolio_snapshot_id
           AND product.organization_id = NEW.organization_id
           AND product.execution_mode = NEW.execution_mode
           AND product.simulation = NEW.simulation
           AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
           AND product.catalog_product_id = NEW.catalog_product_id
           AND product.catalog_snapshot_id = NEW.catalog_snapshot_id
           AND product.catalog_snapshot_version = NEW.catalog_snapshot_version
           AND product.catalog_content_hash = NEW.index_content_hash;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ProductPromotionGateResult product mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_promotion_assessment_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    requested_gate_count integer;
    matching_gate_count integer;
    failed_gate_count integer;
    unknown_gate_count integer;
BEGIN
    PERFORM 1
      FROM public.team_runtime_teamrun AS run
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
      JOIN public.portfolio_portfoliosnapshot AS snap
        ON snap.id = NEW.portfolio_snapshot_id
       AND snap.team_run_id = run.id
       AND snap.organization_id = NEW.organization_id
       AND snap.execution_mode = NEW.execution_mode
       AND snap.simulation = NEW.simulation
       AND snap.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_portfoliosnapshotitem AS item
        ON item.portfolio_snapshot_id = snap.id
       AND item.catalog_product_id = NEW.catalog_product_id
       AND item.catalog_snapshot_id = NEW.catalog_snapshot_id
       AND item.catalog_snapshot_version = NEW.catalog_snapshot_version
       AND item.index_content_hash = NEW.index_content_hash
     WHERE run.id = NEW.team_run_id
       AND run.mandate_id = mandate.id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = NEW.execution_mode
       AND run.simulation = NEW.simulation
       AND run.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProductPromotionAssessment scope mismatch' USING ERRCODE = '23503';
    END IF;

    IF NEW.product_snapshot_id IS NOT NULL THEN
        PERFORM 1
          FROM public.portfolio_productsnapshot AS product
         WHERE product.id = NEW.product_snapshot_id
           AND product.portfolio_snapshot_id = NEW.portfolio_snapshot_id
           AND product.organization_id = NEW.organization_id
           AND product.execution_mode = NEW.execution_mode
           AND product.simulation = NEW.simulation
           AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
           AND product.catalog_product_id = NEW.catalog_product_id
           AND product.catalog_snapshot_id = NEW.catalog_snapshot_id
           AND product.catalog_snapshot_version = NEW.catalog_snapshot_version
           AND product.catalog_content_hash = NEW.index_content_hash;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ProductPromotionAssessment product mismatch'
                USING ERRCODE = '23503';
        END IF;
    ELSIF NEW.status <> 'NOT_READY'
          OR jsonb_typeof(NEW.reason_codes) <> 'array'
          OR jsonb_array_length(NEW.reason_codes) = 0
          OR EXISTS (
              SELECT 1
                FROM jsonb_array_elements_text(NEW.reason_codes) AS reason(value)
               WHERE reason.value NOT IN (
                   'PRODUCT_NOT_PUBLISHED',
                   'PRODUCT_ARCHIVED',
                   'NO_APPROVED_CLAIMS',
                   'CAPACITY_UNAVAILABLE',
                   'MANDATE_PRODUCT_EXCLUDED',
                   'NO_PAGE_READY_MEDIA'
               )
          ) THEN
        RAISE EXCEPTION 'Snapshot-free assessment is not an approved index hard failure'
            USING ERRCODE = '23514';
    END IF;

    IF jsonb_typeof(NEW.gate_result_ids) <> 'array'
       OR jsonb_array_length(NEW.gate_result_ids) = 0 THEN
        RAISE EXCEPTION 'ProductPromotionAssessment requires gate IDs'
            USING ERRCODE = '23514';
    END IF;
    requested_gate_count := jsonb_array_length(NEW.gate_result_ids);

    SELECT count(DISTINCT gate_ref.value),
           count(*) FILTER (WHERE gate.outcome = 'FAIL'),
           count(*) FILTER (WHERE gate.outcome = 'UNKNOWN')
      INTO matching_gate_count, failed_gate_count, unknown_gate_count
      FROM jsonb_array_elements_text(NEW.gate_result_ids)
           WITH ORDINALITY AS gate_ref(value, position)
      JOIN public.portfolio_productpromotiongateresult AS gate
        ON gate.id = gate_ref.value::uuid
       AND gate.ordinal = gate_ref.position
       AND gate.organization_id = NEW.organization_id
       AND gate.execution_mode = NEW.execution_mode
       AND gate.simulation = NEW.simulation
       AND gate.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND gate.team_run_id = NEW.team_run_id
       AND gate.mandate_id = NEW.mandate_id
       AND gate.mandate_version = NEW.mandate_version
       AND gate.portfolio_snapshot_id = NEW.portfolio_snapshot_id
       AND gate.catalog_product_id = NEW.catalog_product_id
       AND gate.catalog_snapshot_id = NEW.catalog_snapshot_id
       AND gate.catalog_snapshot_version = NEW.catalog_snapshot_version
       AND gate.index_content_hash = NEW.index_content_hash
       AND gate.assessment_version = NEW.assessment_version
       AND gate.rule_bundle_version = NEW.rule_bundle_version
       AND (
            (NEW.product_snapshot_id IS NULL AND gate.product_snapshot_id IS NULL)
            OR (
                NEW.product_snapshot_id IS NOT NULL
                AND (gate.product_snapshot_id IS NULL
                     OR gate.product_snapshot_id = NEW.product_snapshot_id)
            )
       );
    IF matching_gate_count <> requested_gate_count THEN
        RAISE EXCEPTION 'ProductPromotionAssessment gate scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.status = 'READY' AND (failed_gate_count > 0 OR unknown_gate_count > 0) THEN
        RAISE EXCEPTION 'READY assessment gates must all pass' USING ERRCODE = '23514';
    ELSIF NEW.status = 'REVIEW_REQUIRED'
          AND (failed_gate_count > 0 OR unknown_gate_count = 0) THEN
        RAISE EXCEPTION 'REVIEW_REQUIRED assessment needs unknown gates and no failures'
            USING ERRCODE = '23514';
    ELSIF NEW.status = 'NOT_READY' AND failed_gate_count = 0 THEN
        RAISE EXCEPTION 'NOT_READY assessment needs a failed gate' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_hypothesis_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.teams_companygrowthteam AS team
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.company_growth_team_id = team.id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
      JOIN public.portfolio_portfoliosnapshot AS snap
        ON snap.id = NEW.portfolio_snapshot_id
       AND snap.organization_id = NEW.organization_id
       AND snap.execution_mode = NEW.execution_mode
       AND snap.simulation = NEW.simulation
       AND snap.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = NEW.product_snapshot_id
       AND product.portfolio_snapshot_id = snap.id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = NEW.execution_mode
       AND product.simulation = NEW.simulation
       AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productpromotionassessment AS assessment
        ON assessment.id = NEW.product_promotion_assessment_id
       AND assessment.portfolio_snapshot_id = snap.id
       AND assessment.product_snapshot_id = product.id
       AND assessment.mandate_id = mandate.id
       AND assessment.organization_id = NEW.organization_id
       AND assessment.execution_mode = NEW.execution_mode
       AND assessment.simulation = NEW.simulation
       AND assessment.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND assessment.status = 'READY'
     WHERE team.id = NEW.team_id
       AND team.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProductMarketHypothesis scope mismatch' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_backlog_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.teams_companygrowthteam AS team
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = NEW.hypothesis_id
       AND hypothesis.team_id = team.id
       AND hypothesis.organization_id = NEW.organization_id
       AND hypothesis.execution_mode = NEW.execution_mode
       AND hypothesis.simulation = NEW.simulation
       AND hypothesis.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
     WHERE team.id = NEW.team_id
       AND team.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'OpportunityBacklogItem scope mismatch' USING ERRCODE = '23503';
    END IF;

    IF NEW.last_team_run_id IS NOT NULL THEN
        PERFORM 1
          FROM public.team_runtime_teamrun AS run
         WHERE run.id = NEW.last_team_run_id
           AND run.team_id = NEW.team_id
           AND run.organization_id = NEW.organization_id
           AND run.execution_mode = NEW.execution_mode
           AND run.simulation = NEW.simulation
           AND run.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'OpportunityBacklogItem TeamRun scope mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_portfolio_snapshot_scope
    ON public.portfolio_portfoliosnapshot;
CREATE TRIGGER growth_portfolio_snapshot_scope
BEFORE INSERT ON public.portfolio_portfoliosnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_portfolio_snapshot_scope();

DROP TRIGGER IF EXISTS growth_portfolio_item_scope
    ON public.portfolio_portfoliosnapshotitem;
CREATE TRIGGER growth_portfolio_item_scope
BEFORE INSERT ON public.portfolio_portfoliosnapshotitem
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_portfolio_item_scope();

DROP TRIGGER IF EXISTS growth_product_snapshot_scope
    ON public.portfolio_productsnapshot;
CREATE TRIGGER growth_product_snapshot_scope
BEFORE INSERT ON public.portfolio_productsnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_product_snapshot_scope();

DROP TRIGGER IF EXISTS growth_promotion_gate_scope
    ON public.portfolio_productpromotiongateresult;
CREATE TRIGGER growth_promotion_gate_scope
BEFORE INSERT ON public.portfolio_productpromotiongateresult
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_promotion_gate_scope();

DROP TRIGGER IF EXISTS growth_promotion_assessment_scope
    ON public.portfolio_productpromotionassessment;
CREATE TRIGGER growth_promotion_assessment_scope
BEFORE INSERT ON public.portfolio_productpromotionassessment
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_promotion_assessment_scope();

DROP TRIGGER IF EXISTS growth_hypothesis_scope
    ON public.portfolio_productmarkethypothesis;
CREATE TRIGGER growth_hypothesis_scope
BEFORE INSERT OR UPDATE OF status, selection_rationale, stale_reason_codes
ON public.portfolio_productmarkethypothesis
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_hypothesis_scope();

DROP TRIGGER IF EXISTS growth_backlog_scope
    ON public.portfolio_opportunitybacklogitem;
CREATE TRIGGER growth_backlog_scope
BEFORE INSERT OR UPDATE ON public.portfolio_opportunitybacklogitem
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_backlog_scope();
"""

DROP_SCOPE_TRIGGER_SQL = r"""
DROP TRIGGER IF EXISTS growth_backlog_scope
    ON public.portfolio_opportunitybacklogitem;
DROP TRIGGER IF EXISTS growth_hypothesis_scope
    ON public.portfolio_productmarkethypothesis;
DROP TRIGGER IF EXISTS growth_promotion_assessment_scope
    ON public.portfolio_productpromotionassessment;
DROP TRIGGER IF EXISTS growth_promotion_gate_scope
    ON public.portfolio_productpromotiongateresult;
DROP TRIGGER IF EXISTS growth_product_snapshot_scope
    ON public.portfolio_productsnapshot;
DROP TRIGGER IF EXISTS growth_portfolio_item_scope
    ON public.portfolio_portfoliosnapshotitem;
DROP TRIGGER IF EXISTS growth_portfolio_snapshot_scope
    ON public.portfolio_portfoliosnapshot;

DROP FUNCTION IF EXISTS public.growth_enforce_backlog_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_hypothesis_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_promotion_assessment_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_promotion_gate_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_product_snapshot_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_portfolio_item_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_portfolio_snapshot_scope();
"""


def _available_roles(cursor):
    cursor.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(%s)",
        [list(MODE_ROLES)],
    )
    return {row[0]: row[1:] for row in cursor.fetchall()}


def install_mode_rls_and_least_privilege(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        missing_roles = sorted(set(MODE_ROLES) - set(roles))
        if missing_roles:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing_roles)
            )
        safe_attributes = (False, False, False, False, False, False, True)
        unsafe_roles = sorted(
            role for role, attributes in roles.items() if attributes != safe_attributes
        )
        if unsafe_roles:
            raise RuntimeError("Growth mode roles are not fail-closed: " + ", ".join(unsafe_roles))

        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")
        for table in ALL_TABLES:
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {roles_sql}")

        for table in MODE_TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            for role, mode in MODE_ROLES.items():
                policy_sql = quote(f"growth_mode_{mode.lower()}")
                role_sql = quote(role)
                cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
                cursor.execute(
                    f"CREATE POLICY {policy_sql} ON {table_sql} "
                    f"FOR ALL TO {role_sql} "
                    f"USING (execution_mode = '{mode}') "
                    f"WITH CHECK (execution_mode = '{mode}')"
                )

        cursor.execute(SCOPE_TRIGGER_SQL)

        read_sql = ", ".join(quote(table) for table in READ_TABLES)
        insert_sql = ", ".join(quote(table) for table in INSERT_TABLES)
        cursor.execute(f"GRANT SELECT ON TABLE {read_sql} TO {roles_sql}")
        cursor.execute(f"GRANT INSERT ON TABLE {insert_sql} TO {roles_sql}")
        for table, columns in UPDATE_COLUMNS.items():
            columns_sql = ", ".join(quote(column) for column in columns)
            cursor.execute(f"GRANT UPDATE ({columns_sql}) ON TABLE {quote(table)} TO {roles_sql}")


def remove_mode_rls_fail_closed(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        if roles:
            roles_sql = ", ".join(quote(role) for role in roles)
            for table in ALL_TABLES:
                cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {roles_sql}")
        cursor.execute(DROP_SCOPE_TRIGGER_SQL)
        for table in MODE_TABLES:
            table_sql = quote(table)
            for mode in MODE_ROLES.values():
                policy_sql = quote(f"growth_mode_{mode.lower()}")
                cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("portfolio", "0001_initial"),
        ("team_runtime", "0009_grant_worker_recovery_accounting"),
    ]

    operations = [
        migrations.RunPython(
            install_mode_rls_and_least_privilege,
            remove_mode_rls_fail_closed,
        ),
    ]
