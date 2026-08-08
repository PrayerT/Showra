from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}
LIVE_ROLE = "showra_growth_live"

TABLES = (
    "market_research_searchproviderbinding",
    "market_research_searchrun",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_legalentityidentity",
    "market_research_legalentityalias",
    "market_research_buyersignalobservation",
    "market_research_shadowqualificationdecision",
    "market_research_qualificationevidencelink",
)

APPEND_ONLY_TABLES = tuple(
    table
    for table in TABLES
    if table
    not in {
        "market_research_searchrun",
        "market_research_searchcandidateobservation",
    }
)

UPDATE_COLUMNS = {
    "market_research_searchrun": (
        "output_cursor",
        "status",
        "page_count",
        "candidate_count",
        "error_code",
        "completed_at",
        "updated_at",
    ),
    "market_research_searchcandidateobservation": (
        "resolved_identity_id",
        "updated_at",
    ),
}

SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_live_context()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND ROW(
        OLD.organization_id,
        OLD.execution_mode,
        OLD.simulation,
        OLD.correlation_id
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.correlation_id
    ) THEN
        RAISE EXCEPTION 'LIVE Shadow organization and execution context are immutable'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.execution_mode <> 'LIVE' OR NEW.simulation THEN
        RAISE EXCEPTION 'Market research ledger accepts only non-simulated LIVE records'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_reject_market_research_update()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION 'LIVE Shadow evidence ledger records are append-only'
        USING ERRCODE = '23514';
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
      FROM public.market_research_searchproviderbinding AS binding
     WHERE binding.id = NEW.provider_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.execution_mode = 'LIVE'
       AND NOT binding.simulation
       AND binding.provider_id = NEW.provider_id
       AND binding.provider_version = NEW.provider_version
       AND binding.binding_version = NEW.binding_version
       AND binding.source_id = NEW.source_id
       AND binding.source_policy_version = NEW.source_policy_version
       AND binding.source_policy_hash = NEW.source_policy_hash
       AND binding.source_policy_expires_at IS NOT DISTINCT FROM NEW.source_policy_expires_at
       AND binding.authorization_basis = NEW.authorization_basis
       AND binding.access_method = NEW.access_method
       AND (binding.expires_at IS NULL OR binding.expires_at > NEW.started_at)
       AND (binding.source_policy_expires_at IS NULL
            OR binding.source_policy_expires_at > NEW.started_at)
       AND NOT binding.customer_side_effects
       AND NOT binding.customer_write_operations;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchRun provider binding scope or frozen lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF ROW(
            OLD.provider_binding_id,
            OLD.run_key,
            OLD.query_contract_version,
            OLD.query_document,
            OLD.query_hash,
            OLD.initial_cursor,
            OLD.provider_id,
            OLD.provider_version,
            OLD.binding_version,
            OLD.source_id,
            OLD.source_policy_version,
            OLD.source_policy_hash,
            OLD.source_policy_expires_at,
            OLD.authorization_basis,
            OLD.access_method,
            OLD.started_at
        ) IS DISTINCT FROM ROW(
            NEW.provider_binding_id,
            NEW.run_key,
            NEW.query_contract_version,
            NEW.query_document,
            NEW.query_hash,
            NEW.initial_cursor,
            NEW.provider_id,
            NEW.provider_version,
            NEW.binding_version,
            NEW.source_id,
            NEW.source_policy_version,
            NEW.source_policy_hash,
            NEW.source_policy_expires_at,
            NEW.authorization_basis,
            NEW.access_method,
            NEW.started_at
        ) THEN
            RAISE EXCEPTION 'SearchRun query, cursor and provider lineage are immutable'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.status <> 'RUNNING' AND ROW(
            OLD.output_cursor,
            OLD.status,
            OLD.page_count,
            OLD.candidate_count,
            OLD.error_code,
            OLD.completed_at
        ) IS DISTINCT FROM ROW(
            NEW.output_cursor,
            NEW.status,
            NEW.page_count,
            NEW.candidate_count,
            NEW.error_code,
            NEW.completed_at
        ) THEN
            RAISE EXCEPTION 'Terminal SearchRun progress is immutable'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.page_count < OLD.page_count OR NEW.candidate_count < OLD.candidate_count THEN
            RAISE EXCEPTION 'SearchRun counters cannot decrease'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.status NOT IN ('RUNNING', 'COMPLETED', 'FAILED')
           OR (NEW.status = 'RUNNING' AND NEW.completed_at IS NOT NULL)
           OR (NEW.status <> 'RUNNING' AND NEW.completed_at IS NULL) THEN
            RAISE EXCEPTION 'SearchRun lifecycle transition is invalid'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF NEW.query_document ->> 'execution_mode' IS DISTINCT FROM 'LIVE'
       OR NEW.query_document -> 'scenario_id' IS DISTINCT FROM 'null'::jsonb
       OR NEW.query_document -> 'source_ids'
          IS DISTINCT FROM jsonb_build_array(NEW.source_id)
       OR NEW.query_document ->> 'cursor' IS DISTINCT FROM NEW.initial_cursor THEN
        RAISE EXCEPTION 'SearchRun frozen query scope or source mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_page_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    run_page_count integer;
    run_initial_cursor text;
    run_output_cursor text;
BEGIN
    SELECT run.page_count, run.initial_cursor, run.output_cursor
      INTO run_page_count, run_initial_cursor, run_output_cursor
      FROM public.market_research_searchrun AS run
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND run.query_hash = NEW.query_hash
       AND run.provider_id = NEW.provider_id
       AND run.provider_version = NEW.provider_version
       AND run.source_policy_hash = NEW.source_policy_hash
     FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchPageReceipt run scope or frozen lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.page_ordinal <> run_page_count + 1 THEN
        RAISE EXCEPTION 'SearchPageReceipt ordinal must be contiguous'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.request_cursor IS DISTINCT FROM (
       CASE WHEN NEW.page_ordinal = 1 THEN run_initial_cursor ELSE run_output_cursor END
    ) THEN
        RAISE EXCEPTION 'SearchPageReceipt cursor continuity mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_candidate_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_searchpagereceipt AS page
        ON page.id = NEW.page_receipt_id
       AND page.search_run_id = run.id
       AND page.organization_id = NEW.organization_id
       AND page.execution_mode = 'LIVE'
       AND NOT page.simulation
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND NEW.source_id = run.source_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchCandidateObservation page/run scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.resolved_identity_id IS NOT NULL THEN
        PERFORM 1 FROM public.market_research_legalentityidentity AS entity
         WHERE entity.id = NEW.resolved_identity_id
           AND entity.organization_id = NEW.organization_id
           AND entity.execution_mode = 'LIVE'
           AND NOT entity.simulation;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Candidate resolved identity scope mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF ROW(
            OLD.search_run_id,
            OLD.page_receipt_id,
            OLD.provider_candidate_ref,
            OLD.source_id,
            OLD.legal_name_hint,
            OLD.jurisdiction_hint,
            OLD.registration_identifier_hint,
            OLD.official_domain_hint,
            OLD.notice_identifier,
            OLD.notice_title,
            OLD.buyer_signal_type_hint,
            OLD.published_at,
            OLD.expires_at,
            OLD.sanitized_snippet,
            OLD.captured_at,
            OLD.observation_document,
            OLD.observation_hash
        ) IS DISTINCT FROM ROW(
            NEW.search_run_id,
            NEW.page_receipt_id,
            NEW.provider_candidate_ref,
            NEW.source_id,
            NEW.legal_name_hint,
            NEW.jurisdiction_hint,
            NEW.registration_identifier_hint,
            NEW.official_domain_hint,
            NEW.notice_identifier,
            NEW.notice_title,
            NEW.buyer_signal_type_hint,
            NEW.published_at,
            NEW.expires_at,
            NEW.sanitized_snippet,
            NEW.captured_at,
            NEW.observation_document,
            NEW.observation_hash
        ) THEN
            RAISE EXCEPTION 'SearchCandidateObservation source fields are immutable'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.resolved_identity_id IS NOT NULL
           AND OLD.resolved_identity_id IS DISTINCT FROM NEW.resolved_identity_id THEN
            RAISE EXCEPTION 'Candidate identity resolution is write-once'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_evidence_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchcandidateobservation AS candidate
      JOIN public.market_research_searchrun AS run
        ON run.id = candidate.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.source_id = NEW.source_id
       AND candidate.source_id = NEW.source_id
       AND run.source_policy_version = NEW.source_policy_version
       AND run.source_policy_hash = NEW.source_policy_hash
       AND run.authorization_basis = NEW.authorization_basis
       AND run.access_method = NEW.access_method
     WHERE candidate.id = NEW.candidate_observation_id
       AND candidate.organization_id = NEW.organization_id
       AND candidate.execution_mode = 'LIVE'
       AND NOT candidate.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SourceEvidenceSnapshot candidate or source policy scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_entity_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1 FROM public.market_research_sourceevidencesnapshot AS evidence
     WHERE evidence.id = NEW.verification_evidence_id
       AND evidence.organization_id = NEW.organization_id
       AND evidence.execution_mode = 'LIVE'
       AND NOT evidence.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LegalEntityIdentity verification evidence scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_alias_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_legalentityidentity AS entity
      JOIN public.market_research_sourceevidencesnapshot AS evidence
        ON evidence.id = NEW.source_evidence_id
       AND evidence.organization_id = NEW.organization_id
     WHERE entity.id = NEW.legal_entity_id
       AND entity.organization_id = NEW.organization_id
       AND entity.jurisdiction = NEW.jurisdiction
       AND entity.execution_mode = 'LIVE'
       AND NOT entity.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LegalEntityAlias entity/evidence scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_signal_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_legalentityidentity AS entity
      JOIN public.market_research_searchcandidateobservation AS candidate
        ON candidate.id = NEW.candidate_observation_id
       AND candidate.resolved_identity_id = entity.id
       AND candidate.organization_id = NEW.organization_id
      JOIN public.market_research_sourceevidencesnapshot AS evidence
        ON evidence.id = NEW.source_evidence_id
       AND evidence.candidate_observation_id = candidate.id
       AND evidence.organization_id = NEW.organization_id
     WHERE entity.id = NEW.legal_entity_id
       AND entity.organization_id = NEW.organization_id
       AND entity.execution_mode = 'LIVE'
       AND NOT entity.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'BuyerSignalObservation entity/candidate/evidence scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_decision_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_legalentityidentity AS entity
        ON entity.id = NEW.legal_entity_id
       AND entity.organization_id = NEW.organization_id
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ShadowQualificationDecision run/entity scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.buyer_signal_id IS NOT NULL THEN
        PERFORM 1 FROM public.market_research_buyersignalobservation AS signal
         WHERE signal.id = NEW.buyer_signal_id
           AND signal.legal_entity_id = NEW.legal_entity_id
           AND signal.organization_id = NEW.organization_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'ShadowQualificationDecision buyer signal scope mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    IF NOT NEW.shadow_only OR NEW.customer_side_effects THEN
        RAISE EXCEPTION 'Shadow qualification decisions cannot authorize side effects'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.recommendation = 'ALLOW_CANARY'
       AND (NEW.qualification_level <> 'ACTIVE_BUYER_SIGNAL'
            OR NEW.buyer_signal_id IS NULL
            OR NEW.legal_entity_status_predicate <> 'PASS'
            OR NEW.registration_identity_predicate <> 'PASS'
            OR NEW.official_domain_ownership_predicate <> 'PASS'
            OR NEW.direct_account_role_predicate <> 'PASS'
            OR NEW.one_hop_downstream_predicate <> 'PASS'
            OR NEW.make_or_buy_predicate <> 'PASS'
            OR NEW.active_buyer_signal_predicate <> 'PASS'
            OR NEW.signal_freshness_predicate <> 'PASS') THEN
        RAISE EXCEPTION 'ALLOW_CANARY requires every qualification predicate to PASS'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_decision_evidence_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_shadowqualificationdecision AS decision
      JOIN public.market_research_legalentityidentity AS entity
        ON entity.id = decision.legal_entity_id
       AND entity.organization_id = NEW.organization_id
      JOIN public.market_research_sourceevidencesnapshot AS evidence
        ON evidence.id = NEW.evidence_snapshot_id
       AND evidence.organization_id = NEW.organization_id
      JOIN public.market_research_searchcandidateobservation AS candidate
        ON candidate.id = evidence.candidate_observation_id
       AND candidate.resolved_identity_id = entity.id
       AND candidate.organization_id = NEW.organization_id
     WHERE decision.id = NEW.decision_id
       AND decision.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'QualificationEvidenceLink decision/evidence scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""

TRIGGERS = {
    "market_research_searchrun": (
        "growth_market_research_run_scope",
        "growth_enforce_market_research_run_scope",
    ),
    "market_research_searchpagereceipt": (
        "growth_market_research_page_scope",
        "growth_enforce_market_research_page_scope",
    ),
    "market_research_searchcandidateobservation": (
        "growth_market_research_candidate_scope",
        "growth_enforce_market_research_candidate_scope",
    ),
    "market_research_sourceevidencesnapshot": (
        "growth_market_research_evidence_scope",
        "growth_enforce_market_research_evidence_scope",
    ),
    "market_research_legalentityidentity": (
        "growth_market_research_entity_scope",
        "growth_enforce_market_research_entity_scope",
    ),
    "market_research_legalentityalias": (
        "growth_market_research_alias_scope",
        "growth_enforce_market_research_alias_scope",
    ),
    "market_research_buyersignalobservation": (
        "growth_market_research_signal_scope",
        "growth_enforce_market_research_signal_scope",
    ),
    "market_research_shadowqualificationdecision": (
        "growth_market_research_decision_scope",
        "growth_enforce_market_research_decision_scope",
    ),
    "market_research_qualificationevidencelink": (
        "growth_market_research_decision_evidence_scope",
        "growth_enforce_market_research_decision_evidence_scope",
    ),
}


def _available_roles(cursor):
    cursor.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(%s)",
        [list(MODE_ROLES)],
    )
    return {row[0]: row[1:] for row in cursor.fetchall()}


def install_live_rls_scope_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        missing = sorted(set(MODE_ROLES) - set(roles))
        if missing:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        safe = (False, False, False, False, False, False, True)
        unsafe = sorted(role for role, attributes in roles.items() if attributes != safe)
        if unsafe:
            raise RuntimeError("Growth mode roles are not fail-closed: " + ", ".join(unsafe))

        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        live_role_sql = quote(LIVE_ROLE)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {live_role_sql}")
        cursor.execute(SCOPE_SQL)
        for table in TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
            for mode in MODE_ROLES.values():
                cursor.execute(
                    f"DROP POLICY IF EXISTS {quote(f'growth_market_research_{mode.lower()}')} "
                    f"ON {table_sql}"
                )
            cursor.execute(
                f"CREATE POLICY {quote('growth_market_research_live')} ON {table_sql} "
                f"FOR ALL TO {live_role_sql} "
                "USING (execution_mode = 'LIVE' AND NOT simulation) "
                "WITH CHECK (execution_mode = 'LIVE' AND NOT simulation)"
            )
            cursor.execute(f"GRANT SELECT, INSERT ON TABLE {table_sql} TO {live_role_sql}")
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_live_context')} "
                f"ON {table_sql}"
            )
            cursor.execute(
                f"CREATE TRIGGER {quote('growth_market_research_live_context')} "
                f"BEFORE INSERT OR UPDATE ON {table_sql} FOR EACH ROW "
                "EXECUTE FUNCTION public.growth_enforce_market_research_live_context()"
            )
        for table in APPEND_ONLY_TABLES:
            table_sql = quote(table)
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_append_only')} "
                f"ON {table_sql}"
            )
            cursor.execute(
                f"CREATE TRIGGER {quote('growth_market_research_append_only')} "
                f"BEFORE UPDATE ON {table_sql} FOR EACH ROW "
                "EXECUTE FUNCTION public.growth_reject_market_research_update()"
            )
        for table, (trigger, function) in TRIGGERS.items():
            table_sql = quote(table)
            cursor.execute(f"DROP TRIGGER IF EXISTS {quote(trigger)} ON {table_sql}")
            cursor.execute(
                f"CREATE TRIGGER {quote(trigger)} BEFORE INSERT OR UPDATE ON {table_sql} "
                f"FOR EACH ROW EXECUTE FUNCTION public.{function}()"
            )
        for table, columns in UPDATE_COLUMNS.items():
            columns_sql = ", ".join(quote(column) for column in columns)
            cursor.execute(
                f"GRANT UPDATE ({columns_sql}) ON TABLE {quote(table)} TO {live_role_sql}"
            )


def remove_live_rls_scope_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        if roles:
            roles_sql = ", ".join(quote(role) for role in roles)
            for table in TABLES:
                cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {roles_sql}")
        for table, (trigger, _) in TRIGGERS.items():
            cursor.execute(f"DROP TRIGGER IF EXISTS {quote(trigger)} ON {quote(table)}")
        for table in TABLES:
            table_sql = quote(table)
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_append_only')} "
                f"ON {table_sql}"
            )
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_live_context')} "
                f"ON {table_sql}"
            )
            for mode in MODE_ROLES.values():
                cursor.execute(
                    f"DROP POLICY IF EXISTS {quote(f'growth_market_research_{mode.lower()}')} "
                    f"ON {table_sql}"
                )
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")
        for function in (
            "growth_enforce_market_research_decision_evidence_scope",
            "growth_enforce_market_research_decision_scope",
            "growth_enforce_market_research_signal_scope",
            "growth_enforce_market_research_alias_scope",
            "growth_enforce_market_research_entity_scope",
            "growth_enforce_market_research_evidence_scope",
            "growth_enforce_market_research_candidate_scope",
            "growth_enforce_market_research_page_scope",
            "growth_enforce_market_research_run_scope",
            "growth_reject_market_research_update",
            "growth_enforce_market_research_live_context",
        ):
            cursor.execute(f"DROP FUNCTION IF EXISTS public.{function}()")


class Migration(migrations.Migration):
    dependencies = [("market_research", "0001_initial")]

    operations = [
        migrations.RunPython(
            install_live_rls_scope_guards,
            remove_live_rls_scope_guards,
        )
    ]
