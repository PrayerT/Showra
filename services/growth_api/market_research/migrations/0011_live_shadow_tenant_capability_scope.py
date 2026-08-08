import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
LEGACY_LIVE_ROLE = "showra_growth_live"
DRY_RUN_ROLE = "showra_growth_dry_run"
SANDBOX_ROLE = "showra_growth_sandbox"
TENANT_SCOPE_PURPOSE = "LIVE_SHADOW_SEARCH_LEDGER"
CAPABILITY_TABLES = (
    "market_research_liveshadowtenantaccesslease",
    "market_research_liveshadowtenantaccessrevocation",
    "market_research_liveshadowtenantscopeaudit",
)


CAPABILITY_GUARDS_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_reject_live_shadow_tenant_capability_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION 'LIVE Shadow tenant capability records are append-only'
        USING ERRCODE = '23514';
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_shadow_tenant_lease_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.token_sha256 !~ '^sha256:[0-9a-f]{{64}}$'
       OR NEW.allowed_db_role <> '{LEDGER_ROLE}'
       OR NEW.worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.purpose <> '{TENANT_SCOPE_PURPOSE}'
       OR NEW.operation_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR NEW.expires_at <= NEW.issued_at
       OR NEW.expires_at - NEW.issued_at < interval '5 seconds'
       OR NEW.expires_at - NEW.issued_at > interval '300 seconds'
       OR NEW.revocation_epoch < 1 THEN
        RAISE EXCEPTION 'LIVE Shadow tenant lease is not canonical'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_shadow_tenant_revocation_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
BEGIN
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = NEW.lease_id
     FOR KEY SHARE;
    IF NEW.organization_id <> lease_row.organization_id
       OR NEW.revocation_epoch <> lease_row.revocation_epoch
       OR NEW.reason_code !~ '^[A-Z][A-Z0-9_]*$'
       OR NEW.revoked_at > clock_timestamp() + interval '5 seconds' THEN
        RAISE EXCEPTION 'LIVE Shadow tenant revocation lineage mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_shadow_tenant_scope_audit_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    role_setting text;
    invoker_role text;
BEGIN
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = NEW.lease_id
     FOR KEY SHARE;
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF NEW.organization_id <> lease_row.organization_id
       OR NEW.allowed_db_role <> lease_row.allowed_db_role
       OR NEW.worker_identity <> lease_row.worker_identity
       OR NEW.purpose <> lease_row.purpose
       OR NEW.operation_ref <> lease_row.operation_ref
       OR NEW.invoker_current_user <> invoker_role
       OR NEW.invoker_session_user <> SESSION_USER::text
       OR NEW.backend_pid <> pg_backend_pid()
       OR NEW.transaction_id <> txid_current()
       OR abs(extract(epoch FROM (clock_timestamp() - NEW.consumed_at))) > 5 THEN
        RAISE EXCEPTION 'LIVE Shadow tenant scope audit lineage mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
"""


BEGIN_SCOPE_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_begin_scope(
    raw_token text,
    exact_worker_identity text,
    exact_purpose text,
    exact_operation_ref text
)
RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    role_setting text;
    invoker_role text;
    capability_hash text;
    consumed_at_value timestamptz;
    transaction_id_value bigint;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RAISE EXCEPTION 'LIVE Shadow tenant capability rejected'
            USING ERRCODE = '42501';
    END IF;
    IF raw_token IS NULL
       OR raw_token !~ '^[A-Za-z0-9_-]{{43}}$'
       OR exact_worker_identity IS NULL
       OR exact_worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR exact_purpose IS DISTINCT FROM '{TENANT_SCOPE_PURPOSE}'
       OR exact_operation_ref IS NULL
       OR exact_operation_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$' THEN
        RAISE EXCEPTION 'LIVE Shadow tenant capability rejected'
            USING ERRCODE = '42501';
    END IF;

    capability_hash := 'sha256:' || encode(
        digest(convert_to(raw_token, 'UTF8'), 'sha256'),
        'hex'
    );
    SELECT * INTO lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE token_sha256 = capability_hash
     FOR UPDATE;
    IF NOT FOUND
       OR lease_row.allowed_db_role <> invoker_role
       OR lease_row.worker_identity <> exact_worker_identity
       OR lease_row.purpose <> exact_purpose
       OR lease_row.operation_ref <> exact_operation_ref
       OR lease_row.issued_at > clock_timestamp()
       OR lease_row.expires_at <= clock_timestamp()
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revocation
             WHERE revocation.lease_id = lease_row.id
               AND revocation.revocation_epoch >= lease_row.revocation_epoch
               AND revocation.revoked_at <= clock_timestamp()
       )
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantscopeaudit AS consumed
             WHERE consumed.lease_id = lease_row.id
       ) THEN
        RAISE EXCEPTION 'LIVE Shadow tenant capability rejected'
            USING ERRCODE = '42501';
    END IF;

    consumed_at_value := clock_timestamp();
    transaction_id_value := txid_current();
    INSERT INTO public.market_research_liveshadowtenantscopeaudit (
        id,
        created_at,
        updated_at,
        lease_id,
        organization_id,
        allowed_db_role,
        worker_identity,
        purpose,
        operation_ref,
        invoker_current_user,
        invoker_session_user,
        backend_pid,
        transaction_id,
        consumed_at
    ) VALUES (
        gen_random_uuid(),
        consumed_at_value,
        consumed_at_value,
        lease_row.id,
        lease_row.organization_id,
        lease_row.allowed_db_role,
        lease_row.worker_identity,
        lease_row.purpose,
        lease_row.operation_ref,
        invoker_role,
        SESSION_USER::text,
        pg_backend_pid(),
        transaction_id_value,
        consumed_at_value
    );
    RETURN lease_row.organization_id;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_shadow_organization_id()
RETURNS uuid
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    role_setting text;
    invoker_role text;
    scoped_organization_id uuid;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RETURN NULL::uuid;
    END IF;
    SELECT scope.organization_id
      INTO scoped_organization_id
      FROM public.market_research_liveshadowtenantscopeaudit AS scope
      JOIN public.market_research_liveshadowtenantaccesslease AS lease
        ON lease.id = scope.lease_id
     WHERE scope.invoker_current_user = invoker_role
       AND scope.invoker_session_user = SESSION_USER::text
       AND scope.allowed_db_role = invoker_role
       AND scope.backend_pid = pg_backend_pid()
       AND scope.transaction_id = txid_current()
       AND lease.organization_id = scope.organization_id
       AND lease.worker_identity = scope.worker_identity
       AND lease.purpose = scope.purpose
       AND lease.operation_ref = scope.operation_ref
       AND lease.revocation_epoch >= 1
       AND lease.issued_at <= clock_timestamp()
       AND lease.expires_at > clock_timestamp()
       AND NOT EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revocation
             WHERE revocation.lease_id = lease.id
               AND revocation.revocation_epoch >= lease.revocation_epoch
               AND revocation.revoked_at <= clock_timestamp()
       )
     LIMIT 1;
    RETURN scoped_organization_id;
END;
$$;
"""


# The association lock is used both by the direct-login Ledger worker and by
# the trusted Django control plane. Only the function-owner session gets the
# latter bypass; a worker session always needs a consumed tenant capability.
LOCK_ASSOCIATIONS_SCOPE_SQL = r"""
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
    v_provider_binding_id uuid;
    v_study_id uuid;
BEGIN
    IF expected_organization_id IS DISTINCT FROM
       public.growth_live_shadow_organization_id()
       AND SESSION_USER <> CURRENT_USER THEN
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
           study.id
      INTO v_portfolio_id, v_product_id, v_assessment_id, v_hypothesis_id,
           v_mandate_id, v_runtime_id, v_provider_binding_id, v_study_id
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = run.study_id
       AND study.organization_id = expected_organization_id
      JOIN public.market_research_searchprovideradmission AS admission
        ON admission.id = expected_provider_admission_id
       AND admission.organization_id = expected_organization_id
       AND admission.provider_binding_id = run.provider_binding_id
     WHERE run.id = expected_search_run_id
       AND run.organization_id = expected_organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'LIVE Shadow search association lineage mismatch'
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
      WHERE id = v_provider_binding_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchprovideradmission
      WHERE id = expected_provider_admission_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_liveshadowstudy WHERE id = v_study_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchrun WHERE id = expected_search_run_id FOR UPDATE;
END;
$$;
"""


LEGACY_LOCK_ASSOCIATIONS_SCOPE_SQL = LOCK_ASSOCIATIONS_SCOPE_SQL.replace(
    "\n       AND SESSION_USER <> CURRENT_USER",
    "",
)


# The frozen-lineage trigger is also used by the trusted Django control plane
# while a Study is being created. A direct-login Ledger worker must present a
# transaction-bound tenant scope; the function owner can perform the same
# deterministic check without manufacturing a worker capability.
ASSESSMENT_GATE_SCOPE_SQL = r"""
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
           AND (
                expected_organization_id
                    = public.growth_live_shadow_organization_id()
                OR SESSION_USER = CURRENT_USER
           )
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
"""


LEGACY_ASSESSMENT_GATE_SCOPE_SQL = ASSESSMENT_GATE_SCOPE_SQL.replace(
    "AND (\n                expected_organization_id\n"
    "                    = public.growth_live_shadow_organization_id()\n"
    "                OR SESSION_USER = CURRENT_USER\n"
    "           )",
    "AND expected_organization_id\n               = public.growth_live_shadow_organization_id()",
)


LEGACY_ORGANIZATION_CONTEXT_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_organization_id()
RETURNS uuid
LANGUAGE sql
STABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT CASE
        WHEN current_setting('showra.organization_id', true) ~
             '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        THEN current_setting('showra.organization_id', true)::uuid
        ELSE NULL::uuid
    END
$$;
"""


def install_tenant_capability_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    worker_roles = (
        DRY_RUN_ROLE,
        SANDBOX_ROLE,
        LEGACY_LIVE_ROLE,
        NETWORK_ROLE,
        LEDGER_ROLE,
    )
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", [list(worker_roles)])
        available_roles = {row[0] for row in cursor.fetchall()}
        if available_roles != set(worker_roles):
            missing = sorted(set(worker_roles) - available_roles)
            raise RuntimeError(
                "LIVE Shadow tenant capability roles are missing: " + ", ".join(missing)
            )
        cursor.execute(CAPABILITY_GUARDS_SQL)
        cursor.execute(BEGIN_SCOPE_SQL)
        cursor.execute(LOCK_ASSOCIATIONS_SCOPE_SQL)
        cursor.execute(ASSESSMENT_GATE_SCOPE_SQL)
        roles_sql = ", ".join(quote(role) for role in worker_roles)
        for table in CAPABILITY_TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM PUBLIC, {roles_sql}")

        trigger_specs = {
            CAPABILITY_TABLES[0]: "growth_enforce_live_shadow_tenant_lease_v1",
            CAPABILITY_TABLES[1]: "growth_enforce_live_shadow_tenant_revocation_v1",
            CAPABILITY_TABLES[2]: "growth_enforce_live_shadow_tenant_scope_audit_v1",
        }
        for table, insert_function in trigger_specs.items():
            table_sql = quote(table)
            insert_trigger = quote(f"growth_{table.removeprefix('market_research_')}_insert_guard")
            mutation_trigger = quote(f"growth_{table.removeprefix('market_research_')}_append_only")
            cursor.execute(
                f"CREATE TRIGGER {insert_trigger} BEFORE INSERT ON {table_sql} "
                f"FOR EACH ROW EXECUTE FUNCTION public.{insert_function}()"
            )
            cursor.execute(
                f"CREATE TRIGGER {mutation_trigger} BEFORE UPDATE OR DELETE ON {table_sql} "
                "FOR EACH ROW EXECUTE FUNCTION "
                "public.growth_reject_live_shadow_tenant_capability_mutation()"
            )

        cursor.execute(
            "DROP POLICY IF EXISTS growth_live_shadow_network_select "
            "ON market_research_searchattempt"
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {quote(NETWORK_ROLE)}"
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {quote(NETWORK_ROLE)}"
        )
        capability_functions = (
            "public.growth_live_shadow_begin_scope(text, text, text, text)",
            "public.growth_live_shadow_organization_id()",
            "public.growth_reject_live_shadow_tenant_capability_mutation()",
            "public.growth_enforce_live_shadow_tenant_lease_v1()",
            "public.growth_enforce_live_shadow_tenant_revocation_v1()",
            "public.growth_enforce_live_shadow_tenant_scope_audit_v1()",
        )
        for function in capability_functions:
            cursor.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, {roles_sql}")
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text) "
            f"TO {quote(LEDGER_ROLE)}"
        )
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_organization_id() "
            f"TO {quote(LEDGER_ROLE)}"
        )


def remove_tenant_capability_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(LEGACY_LOCK_ASSOCIATIONS_SCOPE_SQL)
        cursor.execute(LEGACY_ASSESSMENT_GATE_SCOPE_SQL)
        cursor.execute(LEGACY_ORGANIZATION_CONTEXT_SQL)
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_organization_id() TO PUBLIC"
        )
        cursor.execute(
            "CREATE POLICY growth_live_shadow_network_select "
            "ON market_research_searchattempt FOR SELECT "
            f"TO {quote(NETWORK_ROLE)} USING ("
            "execution_mode = 'LIVE' AND NOT simulation AND "
            "organization_id = public.growth_live_shadow_organization_id())"
        )
        network_columns = (
            "id",
            "organization_id",
            "execution_mode",
            "simulation",
            "status",
            "network_started_at",
            "execution_request_document",
            "execution_request_hash",
            "request_nonce",
            "query_hash",
        )
        columns_sql = ", ".join(quote(column) for column in network_columns)
        cursor.execute(
            f"GRANT SELECT ({columns_sql}) ON TABLE market_research_searchattempt "
            f"TO {quote(NETWORK_ROLE)}"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_live_shadow_begin_scope(text, text, text, text)"
        )
        for function in (
            "growth_reject_live_shadow_tenant_capability_mutation",
            "growth_enforce_live_shadow_tenant_lease_v1",
            "growth_enforce_live_shadow_tenant_revocation_v1",
            "growth_enforce_live_shadow_tenant_scope_audit_v1",
        ):
            cursor.execute(f"DROP FUNCTION IF EXISTS public.{function}() CASCADE")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0010_searchattempt_ledger_completed_at_and_more"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="LiveShadowTenantAccessLease",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "token_sha256",
                    models.CharField(
                        max_length=71,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "allowed_db_role",
                    models.CharField(
                        default=LEDGER_ROLE,
                        editable=False,
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "worker_identity",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "purpose",
                    models.CharField(
                        default=TENANT_SCOPE_PURPOSE,
                        editable=False,
                        max_length=64,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "operation_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("issued_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                ("revocation_epoch", models.PositiveBigIntegerField(default=1)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_shadow_tenant_access_leases",
                        to="organizations.organization",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["organization", "purpose", "operation_ref"],
                        name="market_tenant_lease_op_idx",
                    ),
                    models.Index(fields=["expires_at"], name="market_tenant_lease_expiry_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=(
                            "organization",
                            "allowed_db_role",
                            "worker_identity",
                            "purpose",
                            "operation_ref",
                            "revocation_epoch",
                        ),
                        name="market_research_tenant_lease_operation_uniq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("allowed_db_role", LEDGER_ROLE)),
                        name="market_research_tenant_lease_ledger_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("purpose", TENANT_SCOPE_PURPOSE)),
                        name="market_research_tenant_lease_purpose",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("expires_at__gt", models.F("issued_at"))),
                        name="market_research_tenant_lease_expiry_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revocation_epoch__gte", 1)),
                        name="market_research_tenant_lease_epoch_positive",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="LiveShadowTenantAccessRevocation",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("revocation_epoch", models.PositiveBigIntegerField()),
                (
                    "reason_code",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected an uppercase machine-readable reason code.",
                                regex="^[A-Z][A-Z0-9_]*$",
                            )
                        ],
                    ),
                ),
                ("revoked_at", models.DateTimeField()),
                (
                    "lease",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revocation",
                        to="market_research.liveshadowtenantaccesslease",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_shadow_tenant_access_revocations",
                        to="organizations.organization",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("revocation_epoch__gte", 1)),
                        name="market_research_tenant_revoke_epoch_positive",
                    )
                ]
            },
        ),
        migrations.CreateModel(
            name="LiveShadowTenantScopeAudit",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "allowed_db_role",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "worker_identity",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "purpose",
                    models.CharField(
                        max_length=64,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "operation_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "invoker_current_user",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "invoker_session_user",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("backend_pid", models.PositiveIntegerField()),
                ("transaction_id", models.PositiveBigIntegerField()),
                ("consumed_at", models.DateTimeField()),
                (
                    "lease",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="scope_audit",
                        to="market_research.liveshadowtenantaccesslease",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_shadow_tenant_scope_audits",
                        to="organizations.organization",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["invoker_session_user", "backend_pid", "transaction_id"],
                        name="market_tenant_scope_idx",
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("invoker_session_user", "backend_pid", "transaction_id"),
                        name="market_research_tenant_scope_transaction_uniq",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("allowed_db_role", LEDGER_ROLE)),
                        name="market_research_tenant_scope_ledger_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("purpose", TENANT_SCOPE_PURPOSE)),
                        name="market_research_tenant_scope_purpose",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("backend_pid__gte", 1)),
                        name="market_research_tenant_scope_pid_positive",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("transaction_id__gte", 1)),
                        name="market_research_tenant_scope_xid_positive",
                    ),
                ],
            },
        ),
        migrations.RunPython(install_tenant_capability_scope, remove_tenant_capability_scope),
    ]
