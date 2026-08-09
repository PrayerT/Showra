from importlib import import_module

from django.db import migrations

"""Bring SourceFetchAttempt under the LIVE Shadow least-privilege fence.

Migration 0018 created the fetch ledger table as a plain Django table: no
row-level security, no scope guard, no canonical-hash guard, and no
context/append-only triggers.  Every LIVE Shadow tenant table carries that
fence (0008/0007/0015/0012); the fetch attempt must mirror ``SearchAttempt``
exactly, because the ledger role writes it directly through the
``commit_source_fetch_receipt`` service and the network role must have zero
table surface (reads happen only through the frozen-execution-request RPC).

This migration:
* extends ``growth_enforce_market_research_canonical_hash`` with a
  ``market_research_sourcefetchattempt`` branch (reservation/execution
  document lineage),
* adds a dedicated fetch scope guard
  (``growth_enforce_market_research_fetch_scope``) mirroring the
  attempt-scope rules against run/study/binding/admission,
* attaches the shared context, scope, canonical-hash and reject-delete
  triggers, and
* enables RLS with ledger select/update policies and column grants.

Like every 0012 exact-operation tenant table, the fetch ledger has no
INSERT policy (``INSERT_CONDITIONS`` is deliberately empty): reservations
are written by the owner-backed reserve path, and the ledger role only
advances lifecycle/charge columns while the parent candidate resource is
inside the failure-settle phase.
"""

LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
SPLIT_ROLES = (
    "showra_growth_live_shadow_network",
    "showra_growth_live_shadow_ledger",
)
VALIDATED_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
    "showra_growth_sandbox",
)

FETCH_TABLE = "market_research_sourcefetchattempt"

# Public manifest contract for ``check_growth_mode_isolation`` and
# ``tests/test_mode_role_permission_contract.py``: the fetch ledger joins the
# LIVE-only tenant table set and carries its own ledger update columns, with
# select/update scope expressions mirroring the 0012 exact-operation fence.
FETCH_TENANT_TABLES = (FETCH_TABLE,)
FETCH_LEDGER_UPDATE_COLUMNS = (
    "status",
    "network_started_at",
    "completed_at",
    "ledger_completed_at",
    "charged_cost_micros",
    "error_code",
    "staged_result_ref",
    "staged_result_hash",
    "provider_receipt_payload_hash",
    "customer_side_effects",
    "updated_at",
)

# The network role has zero direct table surface since migration 0011; the
# frozen execution request is only reachable through the broker RPC.
TENANT_SCOPE_SQL = (
    "execution_mode = 'LIVE' AND NOT simulation AND "
    "organization_id = public.growth_live_shadow_organization_id()"
)

# SourceFetchAttempt hangs under SearchCandidateObservation, so its ledger
# scope conditions resolve the parent candidate resource exactly like
# SourceEvidenceSnapshot.  The update policy additionally requires the
# failure-settle phase, mirroring the SearchAttempt update fence.
FETCH_SELECT_CONDITION = (
    "public.growth_live_shadow_operation_resource_allowed("
    "'CANDIDATE', organization_id, candidate_observation_id, "
    "ARRAY['ATTEMPT_DISPATCH','ATTEMPT_FAILURE_SETTLE',"
    "'ATTEMPT_RECONCILE','ROUND_FINALIZE']::text[])"
)
FETCH_UPDATE_CONDITION = (
    "public.growth_live_shadow_operation_resource_allowed("
    "'CANDIDATE', organization_id, candidate_observation_id, "
    "ARRAY['ATTEMPT_FAILURE_SETTLE']::text[])"
)

# Alias kept for symmetry with ``LEDGER_UPDATE_COLUMNS`` in 0012.
LEDGER_UPDATE_COLUMNS = FETCH_LEDGER_UPDATE_COLUMNS

FETCH_SCOPE_GUARD_SQL = r"""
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
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND run.status = 'RUNNING'
       AND EXISTS (
           SELECT 1 FROM public.market_research_searchcandidateobservation AS cand
            WHERE cand.id = NEW.candidate_observation_id
              AND cand.search_run_id = NEW.search_run_id
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SourceFetchAttempt run/study/binding lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.provider_admission_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.market_research_searchprovideradmission AS admission
         WHERE admission.id = NEW.provider_admission_id
           AND admission.organization_id = NEW.organization_id
           AND admission.provider_binding_id = NEW.fetch_provider_binding_id
           AND admission.issued_at <= NEW.reserved_at
           AND NEW.reserved_at < admission.expires_at
    ) THEN
        RAISE EXCEPTION 'SourceFetchAttempt production admission lineage mismatch'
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

# Extends the 0015 canonical-hash guard with the fetch-attempt branch.  The
# reservation document is frozen at reserve time; the execution request is the
# only payload a network Activity ever sees and must be the exact
# SourceFetchRequestV1 projection.
FETCH_ATTEMPT_HASH_BRANCH_SQL = r"""
    ELSIF TG_TABLE_NAME = 'market_research_sourcefetchattempt' THEN
        IF NEW.reservation_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.reservation_document)
           OR jsonb_typeof(NEW.reservation_document) <> 'object'
           OR public.growth_jsonb_object_length(NEW.reservation_document) <> 13
           OR NEW.reservation_document ->> 'request_nonce'
              IS DISTINCT FROM NEW.request_nonce
           OR NEW.reservation_document ->> 'search_run_id'
              IS DISTINCT FROM NEW.search_run_id::text
           OR NEW.reservation_document ->> 'fetch_provider_binding_id'
              IS DISTINCT FROM NEW.fetch_provider_binding_id::text
           OR NEW.reservation_document ->> 'provider_admission_id'
              IS DISTINCT FROM NEW.provider_admission_id::text
           OR NEW.reservation_document ->> 'reservation_key'
              IS DISTINCT FROM NEW.operation_key
           OR (NEW.reservation_document ->> 'attempt_ordinal')::integer
              IS DISTINCT FROM NEW.attempt_ordinal
           OR NEW.reservation_document ->> 'source_ref' IS DISTINCT FROM NEW.source_ref
           OR NEW.reservation_document ->> 'source_document_hash'
              IS DISTINCT FROM NEW.source_document_hash
           OR NEW.reservation_document ->> 'source_fetch_intent_ref'
              IS DISTINCT FROM NEW.source_fetch_intent_ref
           OR NEW.reservation_document ->> 'source_locator_capability_ref'
              IS DISTINCT FROM NEW.source_locator_capability_ref
           OR NEW.reservation_document ->> 'source_locator_capability_hash'
              IS DISTINCT FROM NEW.source_locator_capability_hash
           OR (NEW.reservation_document ->> 'reserved_cost_micros')::bigint
              IS DISTINCT FROM NEW.reserved_cost_micros
           OR (NEW.reservation_document ->> 'reserved_at')::timestamptz
              IS DISTINCT FROM NEW.reserved_at
           OR NEW.execution_request_hash IS DISTINCT FROM
              public.growth_canonical_sha256(NEW.execution_request_document)
           OR jsonb_typeof(NEW.execution_request_document) <> 'object'
           OR public.growth_jsonb_object_length(NEW.execution_request_document) <> 12
           OR NOT NEW.execution_request_document ?& ARRAY[
               'contract_version', 'request_id', 'fetch_attempt_ref',
               'provider_binding_ref', 'execution_mode', 'scenario_id',
               'discovery_source_id', 'origin_source_id', 'source_ref',
               'source_ref_document_hash', 'source_uri', 'purpose'
           ]
           OR NEW.execution_request_document ->> 'contract_version'
              IS DISTINCT FROM 'live-source-fetch-contract-v1'
           OR NEW.execution_request_document ->> 'request_id'
              IS DISTINCT FROM 'source-fetch-request:' || NEW.id::text
           OR NEW.execution_request_document ->> 'fetch_attempt_ref'
              IS DISTINCT FROM NEW.id::text
           OR NEW.execution_request_document ->> 'provider_binding_ref'
              IS DISTINCT FROM NEW.fetch_provider_binding_id::text
           OR NEW.execution_request_document ->> 'execution_mode'
              IS DISTINCT FROM 'LIVE'
           OR NEW.execution_request_document ->> 'scenario_id' IS NOT NULL
           OR NEW.execution_request_document ->> 'purpose'
              IS DISTINCT FROM 'buyer-evidence-research'
           OR NEW.execution_request_document ->> 'discovery_source_id'
              IS DISTINCT FROM (
                  SELECT run.source_id FROM public.market_research_searchrun AS run
                   WHERE run.id = NEW.search_run_id
              )
           OR NEW.execution_request_document ->> 'origin_source_id'
              IS DISTINCT FROM (
                  SELECT binding.source_id
                    FROM public.market_research_searchproviderbinding AS binding
                   WHERE binding.id = NEW.fetch_provider_binding_id
              )
           OR NEW.execution_request_document ->> 'source_ref'
              IS DISTINCT FROM NEW.source_ref
           OR NEW.execution_request_document ->> 'source_ref_document_hash'
              IS DISTINCT FROM NEW.source_locator_capability_hash
           OR NOT EXISTS (
               SELECT 1 FROM public.market_research_searchcandidateobservation AS cand
                JOIN jsonb_array_elements(cand.source_ref_documents) AS ref ON true
                WHERE cand.id = NEW.candidate_observation_id
                  AND ref ->> 'source_ref' = NEW.source_ref
                  AND ref ->> 'source_uri'
                      = NEW.execution_request_document ->> 'source_uri'
           ) THEN
            RAISE EXCEPTION 'SourceFetchAttempt reservation canonical lineage mismatch'
                USING ERRCODE = '23514';
        END IF;
"""


def _fetch_canonical_hash_branch_sql() -> str:
    """Rebase the 0015 table-dispatch function and add the fetch branch.

    ``CREATE OR REPLACE`` replaces the whole function, so the branch set must
    always be the complete 0015 function plus ``sourcefetchattempt`` — never a
    partial copy, or every table whose branch was dropped silently loses its
    canonical-hash guard (SearchPageReceipt, LiveShadowStrategyDecision and
    the ACCOUNT_DISCOVERY contract-version case live only in 0015).
    """
    base = import_module(
        "market_research.migrations.0015_exact_operation_kind_canonical_hash"
    ).EXACT_OPERATION_KIND_CANONICAL_HASH_SQL
    anchor = (
        "            RAISE EXCEPTION 'SearchAttempt reservation canonical lineage mismatch'\n"
        "                USING ERRCODE = '23514';\n"
        "        END IF;\n"
        "    ELSIF TG_TABLE_NAME = 'market_research_searchpagereceipt' THEN"
    )
    if base.count(anchor) != 1:
        raise RuntimeError("0015 canonical-hash branch anchor drifted")
    return base.replace(
        anchor,
        "            RAISE EXCEPTION 'SearchAttempt reservation canonical lineage mismatch'\n"
        "                USING ERRCODE = '23514';\n"
        "        END IF;\n"
        f"{FETCH_ATTEMPT_HASH_BRANCH_SQL}"
        "    ELSIF TG_TABLE_NAME = 'market_research_searchpagereceipt' THEN",
    )


FETCH_CANONICAL_HASH_BRANCH_SQL = _fetch_canonical_hash_branch_sql()

FETCH_TRIGGERS_SQL = """
DROP TRIGGER IF EXISTS growth_market_research_live_context
  ON public.market_research_sourcefetchattempt;
CREATE TRIGGER growth_market_research_live_context
  BEFORE INSERT OR UPDATE ON public.market_research_sourcefetchattempt
  FOR EACH ROW
  EXECUTE FUNCTION public.growth_enforce_market_research_live_context();

DROP TRIGGER IF EXISTS growth_market_research_fetch_scope
  ON public.market_research_sourcefetchattempt;
CREATE TRIGGER growth_market_research_fetch_scope
  BEFORE INSERT OR UPDATE ON public.market_research_sourcefetchattempt
  FOR EACH ROW
  EXECUTE FUNCTION public.growth_enforce_market_research_fetch_scope();

DROP TRIGGER IF EXISTS growth_market_research_canonical_hash
  ON public.market_research_sourcefetchattempt;
CREATE TRIGGER growth_market_research_canonical_hash
  BEFORE INSERT OR UPDATE ON public.market_research_sourcefetchattempt
  FOR EACH ROW
  EXECUTE FUNCTION public.growth_enforce_market_research_canonical_hash();

DROP TRIGGER IF EXISTS growth_market_research_reject_delete
  ON public.market_research_sourcefetchattempt;
CREATE TRIGGER growth_market_research_reject_delete
  BEFORE DELETE ON public.market_research_sourcefetchattempt
  FOR EACH ROW
  EXECUTE FUNCTION public.growth_reject_market_research_delete();
"""

FETCH_RLS_SQL = f"""
ALTER TABLE public.market_research_sourcefetchattempt ENABLE ROW LEVEL SECURITY;
REVOKE ALL PRIVILEGES ON TABLE public.market_research_sourcefetchattempt FROM PUBLIC;

DROP POLICY IF EXISTS growth_live_shadow_ledger_select ON public.market_research_sourcefetchattempt;
CREATE POLICY growth_live_shadow_ledger_select ON public.market_research_sourcefetchattempt
  FOR SELECT TO showra_growth_live_shadow_ledger
  USING ({FETCH_SELECT_CONDITION});

DROP POLICY IF EXISTS growth_live_shadow_ledger_update ON public.market_research_sourcefetchattempt;
CREATE POLICY growth_live_shadow_ledger_update ON public.market_research_sourcefetchattempt
  FOR UPDATE TO showra_growth_live_shadow_ledger
  USING ({FETCH_UPDATE_CONDITION})
  WITH CHECK ({FETCH_UPDATE_CONDITION});

GRANT SELECT ON TABLE public.market_research_sourcefetchattempt
  TO showra_growth_live_shadow_ledger;
GRANT UPDATE (status, network_started_at, completed_at, ledger_completed_at,
              charged_cost_micros, error_code, staged_result_ref, staged_result_hash,
              provider_receipt_payload_hash, customer_side_effects, updated_at)
  ON TABLE public.market_research_sourcefetchattempt
  TO showra_growth_live_shadow_ledger;
"""


def install_fetch_fence(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(VALIDATED_ROLES)],
        )
        present = {row[0] for row in cursor.fetchall()}
        missing = sorted(set(VALIDATED_ROLES) - present)
        if missing:
            raise RuntimeError(
                "LIVE Shadow split roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        cursor.execute(FETCH_SCOPE_GUARD_SQL)
        cursor.execute(FETCH_CANONICAL_HASH_BRANCH_SQL)
        cursor.execute(FETCH_TRIGGERS_SQL)
        cursor.execute(FETCH_RLS_SQL)


def uninstall_fetch_fence(apps, schema_editor):
    """Reverse: drop the SourceFetch triggers so downgrade/replay cycles
    (fence attack tests migrate back to 0011 then forward again) can
    reinstall them. Functions use CREATE OR REPLACE and are left in place."""

    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_market_research_live_context "
            "ON public.market_research_sourcefetchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_market_research_fetch_scope "
            "ON public.market_research_sourcefetchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_market_research_canonical_hash "
            "ON public.market_research_sourcefetchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_market_research_reject_delete "
            "ON public.market_research_sourcefetchattempt"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0019_fetch_attempt_study_accounting"),
    ]

    operations = [
        migrations.RunPython(
            install_fetch_fence,
            reverse_code=uninstall_fetch_fence,
        ),
    ]
