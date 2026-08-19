import json
import uuid
from importlib import import_module

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
BROKER_ROLE = "showra_growth_live_shadow_broker"
LEGACY_LIVE_ROLE = "showra_growth_live"
DRY_RUN_ROLE = "showra_growth_dry_run"
SANDBOX_ROLE = "showra_growth_sandbox"
BROKER_SCHEMA = "growth_live_shadow_broker_v2"
BROKER_ATTESTATION_KEY_TABLE = "public.growth_live_shadow_broker_attestation_key_v1"
BROKER_ATTESTATION_MANIFEST = "showra.growth.live-shadow-broker-attestation.v1"
BROKER_ATTESTATION_MIGRATION = "market_research.0012_live_shadow_exact_operation_fence"
APPLICATION_DATABASE_ROLES = (
    DRY_RUN_ROLE,
    SANDBOX_ROLE,
    LEGACY_LIVE_ROLE,
    NETWORK_ROLE,
    LEDGER_ROLE,
)
APPROVED_DATABASE_LOGIN_ROLES = (*APPLICATION_DATABASE_ROLES, BROKER_ROLE)
SENSITIVE_DATABASE_ROLES = (NETWORK_ROLE, LEDGER_ROLE, BROKER_ROLE)
TENANT_SCOPE_PURPOSE = "LIVE_SHADOW_SEARCH_LEDGER"

ATTEMPT_DISPATCH = "ATTEMPT_DISPATCH"
ATTEMPT_FAILURE_SETTLE = "ATTEMPT_FAILURE_SETTLE"
ATTEMPT_RESULT_INGEST = "ATTEMPT_RESULT_INGEST"
ATTEMPT_RECONCILE = "ATTEMPT_RECONCILE"
ROUND_FINALIZE = "ROUND_FINALIZE"
OPERATION_PHASES = (
    ATTEMPT_DISPATCH,
    ATTEMPT_FAILURE_SETTLE,
    ATTEMPT_RESULT_INGEST,
    ATTEMPT_RECONCILE,
    ROUND_FINALIZE,
)

MONOTONIC_CLOCK_FUNCTION = "public.growth_live_shadow_monotonic_now()"
ACCOUNT_LOCK_WRAPPER = (
    "public.growth_acquire_account_transaction_lock_v2(uuid, text, boolean, uuid, text)"
)
RESERVATION_LOCK_WRAPPER = (
    "public.growth_acquire_search_reservation_lock_v2(uuid, uuid, text, integer, integer)"
)
NARROW_ADVISORY_LOCK_WRAPPERS = (ACCOUNT_LOCK_WRAPPER, RESERVATION_LOCK_WRAPPER)
ADVISORY_ACQUISITION_FUNCTIONS = (
    "pg_catalog.pg_advisory_lock(bigint)",
    "pg_catalog.pg_advisory_lock(integer, integer)",
    "pg_catalog.pg_advisory_lock_shared(bigint)",
    "pg_catalog.pg_advisory_lock_shared(integer, integer)",
    "pg_catalog.pg_advisory_xact_lock(bigint)",
    "pg_catalog.pg_advisory_xact_lock(integer, integer)",
    "pg_catalog.pg_advisory_xact_lock_shared(bigint)",
    "pg_catalog.pg_advisory_xact_lock_shared(integer, integer)",
    "pg_catalog.pg_try_advisory_lock(bigint)",
    "pg_catalog.pg_try_advisory_lock(integer, integer)",
    "pg_catalog.pg_try_advisory_lock_shared(bigint)",
    "pg_catalog.pg_try_advisory_lock_shared(integer, integer)",
    "pg_catalog.pg_try_advisory_xact_lock(bigint)",
    "pg_catalog.pg_try_advisory_xact_lock(integer, integer)",
    "pg_catalog.pg_try_advisory_xact_lock_shared(bigint)",
    "pg_catalog.pg_try_advisory_xact_lock_shared(integer, integer)",
)
BROKER_RPC_FUNCTIONS = (
    f"{BROKER_SCHEMA}.growth_broker_claim_network_dispatch_v2("
    "uuid, text, text, text, text, bigint, text, text, text, text, text, "
    "integer, timestamp with time zone, integer, uuid, text, bigint, text, text, text)",
    f"{BROKER_SCHEMA}.growth_broker_issue_network_dispatch_envelope_v2("
    "uuid, uuid, uuid, text, text, text, text, text, text, text, "
    "uuid, text, bigint, text, text, text)",
    f"{BROKER_SCHEMA}.growth_broker_start_network_dispatch_v2("
    "uuid, uuid, text, text, text, uuid, text, bigint, text, text, text)",
)
BROKER_PRIVATE_FUNCTIONS = (
    "public.growth_reject_live_shadow_broker_attestation_key_mutation_v1()",
    "public.growth_build_live_shadow_broker_attested_response_v1("
    "text, uuid, text, bigint, text, text, text, jsonb)",
    "public.growth_assert_network_dispatch_broker_session_v2()",
    "public.growth_isoformat_utc_v1(timestamp with time zone)",
    "public.growth_assert_live_shadow_broker_request_hash_v1(text, text, jsonb)",
    "public.growth_jsonb_text_list_valid_v1(jsonb, boolean)",
    "public.growth_build_network_dispatch_authorization_document_v2("
    "uuid, text, uuid, uuid, text, uuid, uuid, uuid, uuid, uuid, text, text, "
    "bigint, text, text, text, text, integer, timestamp with time zone, text, "
    "text, bigint, timestamp with time zone, timestamp with time zone)",
    "public.growth_build_network_dispatch_binding_document_v2("
    "uuid, text, uuid, text, text, text, text, text)",
    "public.growth_assert_network_dispatch_authority_fresh_v2("
    "uuid, text, timestamp with time zone)",
    "public.growth_enforce_network_dispatch_phase_writer_v2()",
    "public.growth_validate_network_dispatch_phase_reverse_v2()",
)
BROKER_ATTESTATION_MANIFEST_ROUTINES = (*BROKER_RPC_FUNCTIONS, *BROKER_PRIVATE_FUNCTIONS)
_BROKER_ATTESTATION_MANIFEST_ROUTINE_VALUES_SQL = ",\n".join(
    f"    ('{signature}')" for signature in BROKER_ATTESTATION_MANIFEST_ROUTINES
)
BROKER_AUTHORITY_MANIFEST_HASH_SQL = rf"""
WITH target(signature) AS (
    VALUES
{_BROKER_ATTESTATION_MANIFEST_ROUTINE_VALUES_SQL}
), routine_rows AS (
    SELECT target.signature,
           procedure.oid,
           procedure.prokind,
           procedure.prosecdef,
           procedure.provolatile,
           procedure.proparallel,
           procedure.proconfig,
           owner_role.rolname::text AS owner_name,
           'sha256:' || encode(
               public.digest(
                   convert_to(pg_get_functiondef(procedure.oid), 'UTF8'), 'sha256'
               ),
               'hex'
           ) AS definition_sha256,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'grantor', grantor_role.rolname::text,
                   'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                   'privilege_type', acl.privilege_type,
                   'is_grantable', acl.is_grantable
               ) ORDER BY grantor_role.rolname,
                          coalesce(grantee_role.rolname::text, 'PUBLIC'),
                          acl.privilege_type,
                          acl.is_grantable), '[]'::jsonb)
                 FROM pg_catalog.aclexplode(coalesce(
                     procedure.proacl,
                     pg_catalog.acldefault('f', procedure.proowner)
                 )) AS acl
                 JOIN pg_catalog.pg_roles AS grantor_role
                   ON grantor_role.oid = acl.grantor
                 LEFT JOIN pg_catalog.pg_roles AS grantee_role
                   ON grantee_role.oid = acl.grantee
           ) AS acl_document
      FROM target
      JOIN pg_catalog.pg_proc AS procedure
        ON procedure.oid = pg_catalog.to_regprocedure(target.signature)
      JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = procedure.proowner
), routine_manifest AS (
    SELECT count(*) AS resolved_count,
           coalesce(jsonb_agg(jsonb_build_object(
               'signature', signature,
               'prokind', prokind,
               'security_definer', prosecdef,
               'volatility', provolatile,
               'parallel', proparallel,
               'config', coalesce(to_jsonb(proconfig), '[]'::jsonb),
               'owner', owner_name,
               'acl', acl_document,
               'definition_sha256', definition_sha256
           ) ORDER BY signature), '[]'::jsonb) AS document
      FROM routine_rows
), schema_manifest AS (
    SELECT owner_role.rolname::text AS owner_name,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'grantor', grantor_role.rolname::text,
                   'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                   'privilege_type', acl.privilege_type,
                   'is_grantable', acl.is_grantable
               ) ORDER BY grantor_role.rolname,
                          coalesce(grantee_role.rolname::text, 'PUBLIC'),
                          acl.privilege_type,
                          acl.is_grantable), '[]'::jsonb)
                 FROM pg_catalog.aclexplode(coalesce(
                     namespace.nspacl,
                     pg_catalog.acldefault('n', namespace.nspowner)
                 )) AS acl
                 JOIN pg_catalog.pg_roles AS grantor_role
                   ON grantor_role.oid = acl.grantor
                 LEFT JOIN pg_catalog.pg_roles AS grantee_role
                   ON grantee_role.oid = acl.grantee
           ) AS acl_document
      FROM pg_catalog.pg_namespace AS namespace
      JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = namespace.nspowner
     WHERE namespace.nspname = '{BROKER_SCHEMA}'
), key_table_manifest AS (
    SELECT owner_role.rolname::text AS owner_name,
           relation.relkind,
           relation.relpersistence,
           relation.relrowsecurity,
           relation.relforcerowsecurity,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'grantor', grantor_role.rolname::text,
                   'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                   'privilege_type', acl.privilege_type,
                   'is_grantable', acl.is_grantable
               ) ORDER BY grantor_role.rolname,
                          coalesce(grantee_role.rolname::text, 'PUBLIC'),
                          acl.privilege_type,
                          acl.is_grantable), '[]'::jsonb)
                 FROM pg_catalog.aclexplode(coalesce(
                     relation.relacl,
                     pg_catalog.acldefault('r', relation.relowner)
                 )) AS acl
                 JOIN pg_catalog.pg_roles AS grantor_role
                   ON grantor_role.oid = acl.grantor
                 LEFT JOIN pg_catalog.pg_roles AS grantee_role
                   ON grantee_role.oid = acl.grantee
           ) AS acl_document,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'ordinal', attribute.attnum,
                   'name', attribute.attname,
                   'type_schema', type_namespace.nspname,
                   'type_name', type.typname,
                   'type_modifier', attribute.atttypmod,
                   'not_null', attribute.attnotnull,
                   'identity', attribute.attidentity,
                   'generated', attribute.attgenerated,
                   'default', pg_catalog.pg_get_expr(
                       attribute_default.adbin, attribute_default.adrelid
                   ),
                   'acl', (
                       SELECT coalesce(jsonb_agg(jsonb_build_object(
                           'grantor', grantor_role.rolname::text,
                           'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                           'privilege_type', acl.privilege_type,
                           'is_grantable', acl.is_grantable
                       ) ORDER BY grantor_role.rolname,
                                  coalesce(grantee_role.rolname::text, 'PUBLIC'),
                                  acl.privilege_type,
                                  acl.is_grantable), '[]'::jsonb)
                         FROM pg_catalog.aclexplode(attribute.attacl) AS acl
                         JOIN pg_catalog.pg_roles AS grantor_role
                           ON grantor_role.oid = acl.grantor
                         LEFT JOIN pg_catalog.pg_roles AS grantee_role
                           ON grantee_role.oid = acl.grantee
                   )
               ) ORDER BY attribute.attnum), '[]'::jsonb)
                 FROM pg_catalog.pg_attribute AS attribute
                 JOIN pg_catalog.pg_type AS type ON type.oid = attribute.atttypid
                 JOIN pg_catalog.pg_namespace AS type_namespace
                   ON type_namespace.oid = type.typnamespace
                 LEFT JOIN pg_catalog.pg_attrdef AS attribute_default
                   ON attribute_default.adrelid = attribute.attrelid
                  AND attribute_default.adnum = attribute.attnum
                WHERE attribute.attrelid = relation.oid
                  AND attribute.attnum > 0
                  AND NOT attribute.attisdropped
           ) AS column_document,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'name', constraint_row.conname,
                   'type', constraint_row.contype,
                   'validated', constraint_row.convalidated,
                   'deferrable', constraint_row.condeferrable,
                   'deferred', constraint_row.condeferred,
                   'definition', pg_catalog.pg_get_constraintdef(
                       constraint_row.oid, false
                   )
               ) ORDER BY constraint_row.conname), '[]'::jsonb)
                 FROM pg_catalog.pg_constraint AS constraint_row
                WHERE constraint_row.conrelid = relation.oid
           ) AS constraint_document,
           (
               SELECT coalesce(jsonb_agg(jsonb_build_object(
                   'name', trigger_row.tgname,
                   'enabled', trigger_row.tgenabled,
                   'type', trigger_row.tgtype,
                   'attributes', trigger_row.tgattr::text,
                   'qualifier', pg_catalog.pg_get_expr(
                       trigger_row.tgqual, trigger_row.tgrelid
                   ),
                   'function_schema', function_namespace.nspname,
                   'function_name', trigger_function.proname,
                   'function_arguments', pg_catalog.pg_get_function_identity_arguments(
                       trigger_function.oid
                   )
               ) ORDER BY trigger_row.tgname), '[]'::jsonb)
                 FROM pg_catalog.pg_trigger AS trigger_row
                 JOIN pg_catalog.pg_proc AS trigger_function
                   ON trigger_function.oid = trigger_row.tgfoid
                 JOIN pg_catalog.pg_namespace AS function_namespace
                   ON function_namespace.oid = trigger_function.pronamespace
                WHERE trigger_row.tgrelid = relation.oid
                  AND NOT trigger_row.tgisinternal
           ) AS trigger_document
      FROM pg_catalog.pg_class AS relation
      JOIN pg_catalog.pg_namespace AS namespace ON namespace.oid = relation.relnamespace
      JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = relation.relowner
     WHERE relation.oid = '{BROKER_ATTESTATION_KEY_TABLE}'::regclass
)
SELECT CASE
    WHEN routine_manifest.resolved_count = {len(BROKER_ATTESTATION_MANIFEST_ROUTINES)}
     AND schema_manifest.owner_name = CURRENT_USER::text
     AND key_table_manifest.owner_name = CURRENT_USER::text
    THEN public.growth_canonical_sha256(jsonb_build_object(
        'schema_version', '{BROKER_ATTESTATION_MANIFEST}',
        'migration_id', '{BROKER_ATTESTATION_MIGRATION}',
        'migration_owner', CURRENT_USER::text,
        'broker_role', '{BROKER_ROLE}',
        'broker_schema', '{BROKER_SCHEMA}',
        'broker_schema_owner', schema_manifest.owner_name,
        'broker_schema_acl', schema_manifest.acl_document,
        'attestation_key_table_owner', key_table_manifest.owner_name,
        'attestation_key_table_acl', key_table_manifest.acl_document,
        'attestation_key_table_kind', key_table_manifest.relkind,
        'attestation_key_table_persistence', key_table_manifest.relpersistence,
        'attestation_key_table_rls', key_table_manifest.relrowsecurity,
        'attestation_key_table_force_rls', key_table_manifest.relforcerowsecurity,
        'attestation_key_table_columns', key_table_manifest.column_document,
        'attestation_key_table_constraints', key_table_manifest.constraint_document,
        'attestation_key_table_triggers', key_table_manifest.trigger_document,
        'routines', routine_manifest.document
    ))
    ELSE NULL
END AS authority_manifest_hash
  FROM routine_manifest
  CROSS JOIN schema_manifest
  CROSS JOIN key_table_manifest
""".strip()
PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE = "public.growth_exact_fence_public_schema_acl_snapshot_v1"
ROUTINE_ACL_SNAPSHOT_TABLE = "public.growth_exact_fence_routine_acl_snapshot_v1"
DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE = "public.growth_exact_fence_default_routine_acl_snapshot_v1"
BASELINE_AFFECTED_ROUTINES = (
    "public.growth_reject_live_shadow_tenant_capability_mutation()",
    "public.growth_enforce_live_shadow_tenant_lease_v1()",
    "public.growth_enforce_live_shadow_tenant_revocation_v1()",
    "public.growth_enforce_live_shadow_tenant_scope_audit_v1()",
    "public.growth_live_shadow_begin_scope(text,text,text,text)",
    "public.growth_live_shadow_organization_id()",
    "public.growth_live_shadow_lock_search_associations(uuid,uuid,uuid)",
    "public.growth_live_shadow_assessment_gates_pass(uuid,uuid)",
    "public.growth_enforce_search_provider_admission_v1()",
    "public.growth_enforce_search_attempt_production_v1()",
    "public.growth_enforce_search_execution_grant_v1()",
    "public.growth_validate_market_research_quota_accounting()",
    "public.growth_validate_market_research_study_accounting()",
)
_BASELINE_AFFECTED_ROUTINE_VALUES_SQL = ",\n".join(
    f"    ('{signature}')" for signature in BASELINE_AFFECTED_ROUTINES
)
PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL = rf"""
CREATE TABLE {PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE} (
    singleton boolean PRIMARY KEY CHECK (singleton),
    owner_name name NOT NULL,
    acl_document jsonb NOT NULL,
    public_usage boolean NOT NULL,
    public_usage_grantable boolean NOT NULL,
    public_create boolean NOT NULL,
    public_create_grantable boolean NOT NULL
);

WITH public_schema AS (
    SELECT namespace.nspowner,
           owner_role.rolname::name AS owner_name,
           coalesce(
               namespace.nspacl,
               pg_catalog.acldefault('n', namespace.nspowner)
           ) AS acl
      FROM pg_catalog.pg_namespace AS namespace
      JOIN pg_catalog.pg_roles AS owner_role
        ON owner_role.oid = namespace.nspowner
     WHERE namespace.nspname = 'public'
), exploded AS (
    SELECT public_schema.owner_name,
           acl.grantee,
           coalesce(grantee_role.rolname::text, 'PUBLIC') AS grantee_name,
           acl.privilege_type,
           acl.is_grantable
      FROM public_schema
     CROSS JOIN LATERAL pg_catalog.aclexplode(public_schema.acl) AS acl
      LEFT JOIN pg_catalog.pg_roles AS grantee_role
        ON grantee_role.oid = acl.grantee
), canonical AS (
    SELECT owner_name,
           coalesce(
               jsonb_agg(
                   jsonb_build_object(
                       'grantee', grantee_name,
                       'privilege_type', privilege_type,
                       'is_grantable', is_grantable
                   ) ORDER BY grantee_name, privilege_type, is_grantable
               ),
               '[]'::jsonb
           ) AS acl_document
      FROM exploded
     GROUP BY owner_name
)
INSERT INTO {PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE} (
    singleton, owner_name, acl_document,
    public_usage, public_usage_grantable,
    public_create, public_create_grantable
)
SELECT true, canonical.owner_name, canonical.acl_document,
       EXISTS (
           SELECT 1 FROM exploded
            WHERE grantee = 0 AND privilege_type = 'USAGE'
       ),
       EXISTS (
           SELECT 1 FROM exploded
            WHERE grantee = 0 AND privilege_type = 'USAGE' AND is_grantable
       ),
       EXISTS (
           SELECT 1 FROM exploded
            WHERE grantee = 0 AND privilege_type = 'CREATE'
       ),
       EXISTS (
           SELECT 1 FROM exploded
            WHERE grantee = 0 AND privilege_type = 'CREATE' AND is_grantable
       )
  FROM canonical;

CREATE TABLE {ROUTINE_ACL_SNAPSHOT_TABLE} (
    target_signature text PRIMARY KEY,
    schema_name name NOT NULL,
    routine_name name NOT NULL,
    identity_arguments text NOT NULL,
    routine_kind text NOT NULL,
    owner_name name NOT NULL,
    acl_document jsonb NOT NULL
);

WITH target(target_signature) AS (
    VALUES
{_BASELINE_AFFECTED_ROUTINE_VALUES_SQL}
), resolved AS (
    SELECT target.target_signature,
           namespace.nspname AS schema_name,
           procedure.proname AS routine_name,
           pg_catalog.pg_get_function_identity_arguments(procedure.oid)
               AS identity_arguments,
           procedure.prokind::text AS routine_kind,
           owner_role.rolname AS owner_name,
           procedure.proowner,
           procedure.proacl
      FROM target
      JOIN pg_catalog.pg_proc AS procedure
        ON procedure.oid = pg_catalog.to_regprocedure(target.target_signature)
      JOIN pg_catalog.pg_namespace AS namespace
        ON namespace.oid = procedure.pronamespace
      JOIN pg_catalog.pg_roles AS owner_role
        ON owner_role.oid = procedure.proowner
), canonical AS (
    SELECT resolved.*,
           (
               SELECT coalesce(
                   jsonb_agg(
                       jsonb_build_object(
                           'grantor', grantor_role.rolname::text,
                           'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                           'privilege_type', acl.privilege_type,
                           'is_grantable', acl.is_grantable
                       ) ORDER BY grantor_role.rolname,
                                  coalesce(grantee_role.rolname::text, 'PUBLIC'),
                                  acl.privilege_type,
                                  acl.is_grantable
                   ),
                   '[]'::jsonb
               )
                 FROM pg_catalog.aclexplode(
                     coalesce(
                         resolved.proacl,
                         pg_catalog.acldefault('f', resolved.proowner)
                     )
                 ) AS acl
                 JOIN pg_catalog.pg_roles AS grantor_role
                   ON grantor_role.oid = acl.grantor
                 LEFT JOIN pg_catalog.pg_roles AS grantee_role
                   ON grantee_role.oid = acl.grantee
           ) AS acl_document
      FROM resolved
)
INSERT INTO {ROUTINE_ACL_SNAPSHOT_TABLE} (
    target_signature, schema_name, routine_name, identity_arguments,
    routine_kind, owner_name, acl_document
)
SELECT target_signature, schema_name, routine_name, identity_arguments,
       routine_kind, owner_name, acl_document
  FROM canonical;

CREATE TABLE {DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE} (
    singleton boolean PRIMARY KEY CHECK (singleton),
    owner_name name NOT NULL,
    row_existed boolean NOT NULL,
    acl_document jsonb NOT NULL
);

WITH owner_role AS (
    SELECT oid, rolname
      FROM pg_catalog.pg_roles
     WHERE rolname = current_user
), baseline AS (
    SELECT owner_role.oid AS owner_oid,
           owner_role.rolname AS owner_name,
           defaults.oid IS NOT NULL AS row_existed,
           coalesce(
               defaults.defaclacl,
               pg_catalog.acldefault('f', owner_role.oid)
           ) AS acl
      FROM owner_role
      LEFT JOIN pg_catalog.pg_default_acl AS defaults
        ON defaults.defaclrole = owner_role.oid
       AND defaults.defaclnamespace = 0
       AND defaults.defaclobjtype = 'f'
), canonical AS (
    SELECT baseline.owner_name,
           baseline.row_existed,
           coalesce(
               jsonb_agg(
                   jsonb_build_object(
                       'grantor', grantor_role.rolname::text,
                       'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),
                       'privilege_type', acl.privilege_type,
                       'is_grantable', acl.is_grantable
                   ) ORDER BY grantor_role.rolname,
                              coalesce(grantee_role.rolname::text, 'PUBLIC'),
                              acl.privilege_type,
                              acl.is_grantable
               ),
               '[]'::jsonb
           ) AS acl_document
      FROM baseline
      CROSS JOIN LATERAL pg_catalog.aclexplode(baseline.acl) AS acl
      JOIN pg_catalog.pg_roles AS grantor_role ON grantor_role.oid = acl.grantor
      LEFT JOIN pg_catalog.pg_roles AS grantee_role ON grantee_role.oid = acl.grantee
     GROUP BY baseline.owner_name, baseline.row_existed
)
INSERT INTO {DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE} (
    singleton, owner_name, row_existed, acl_document
)
SELECT true, owner_name, row_existed, acl_document FROM canonical;
"""
MONOTONIC_CLOCK_SQL = r"""
CREATE SEQUENCE public.growth_live_shadow_clock_v1
    AS bigint
    MINVALUE 1
    NO MAXVALUE
    START WITH 1
    INCREMENT BY 1
    CACHE 1
    NO CYCLE;

CREATE TABLE public.growth_live_shadow_clock_guard_v1 (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    lock_key bigint NOT NULL UNIQUE
);

INSERT INTO public.growth_live_shadow_clock_guard_v1 (singleton, lock_key)
VALUES (true, hashtextextended(gen_random_uuid()::text, 617284913));

CREATE OR REPLACE FUNCTION public.growth_live_shadow_monotonic_now()
RETURNS timestamptz
LANGUAGE plpgsql
VOLATILE
PARALLEL UNSAFE
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    wall_micros bigint;
    previous_micros bigint;
    effective_micros bigint;
    guard_key bigint;
    lock_attempts integer := 0;
    lock_held boolean := false;
BEGIN
    SELECT lock_key INTO STRICT guard_key
      FROM public.growth_live_shadow_clock_guard_v1
     WHERE singleton;
    LOOP
        -- Assignment and acquisition are one statement, so cancellation cannot
        -- leave an acquired session lock hidden behind a stale local flag.
        SELECT pg_try_advisory_lock(guard_key) INTO lock_held;
        EXIT WHEN lock_held;
        lock_attempts := lock_attempts + 1;
        IF lock_attempts >= 1000 THEN
            RAISE EXCEPTION 'LIVE Shadow monotonic clock guard is busy'
                USING ERRCODE = '55P03';
        END IF;
        PERFORM pg_sleep(0.001);
    END LOOP;
    SELECT last_value
      INTO previous_micros
      FROM public.growth_live_shadow_clock_v1;
    wall_micros := floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint;
    -- Calls may share the same logical microsecond.  Repeated policy/RLS reads
    -- must never pump time forward; only wall time or a previously committed
    -- sequence floor may advance it.
    effective_micros := greatest(wall_micros, previous_micros);
    PERFORM setval(
        'public.growth_live_shadow_clock_v1'::regclass,
        effective_micros,
        true
    );
    IF NOT pg_advisory_unlock(guard_key) THEN
        RAISE EXCEPTION 'LIVE Shadow monotonic clock guard ownership was lost'
            USING ERRCODE = '55000';
    END IF;
    lock_held := false;
    RETURN TIMESTAMPTZ 'epoch'
        + (effective_micros::text || ' microseconds')::interval;
EXCEPTION WHEN query_canceled OR assert_failure THEN
    IF lock_held THEN
        PERFORM pg_advisory_unlock(guard_key);
    END IF;
    RAISE;
WHEN OTHERS THEN
    IF lock_held THEN
        PERFORM pg_advisory_unlock(guard_key);
    END IF;
    RAISE;
END;
$$;
"""


NARROW_ADVISORY_LOCK_WRAPPERS_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_acquire_account_transaction_lock_v2(
    expected_organization_id uuid,
    expected_execution_mode text,
    expected_simulation boolean,
    expected_scenario_id uuid,
    expected_normalized_account_key text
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
    expected_role text;
    canonical_scope text;
    lock_digest bytea;
    first_unsigned bigint;
    second_unsigned bigint;
    first_key integer;
    second_key integer;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    expected_role := CASE expected_execution_mode
        WHEN 'DRY_RUN' THEN '{DRY_RUN_ROLE}'
        WHEN 'SANDBOX' THEN '{SANDBOX_ROLE}'
        WHEN 'LIVE' THEN '{LEGACY_LIVE_ROLE}'
        ELSE NULL
    END;
    IF expected_role IS NULL
       OR (
            invoker_role <> expected_role
            AND invoker_role <> CURRENT_USER::text
       )
       OR expected_normalized_account_key IS NULL
       OR expected_normalized_account_key = ''
       OR expected_normalized_account_key <> btrim(expected_normalized_account_key)
       OR length(expected_normalized_account_key) > 512
       OR expected_normalized_account_key ~ '[[:cntrl:]]'
       OR (
            expected_execution_mode IN ('DRY_RUN', 'SANDBOX')
            AND (NOT expected_simulation OR expected_scenario_id IS NULL)
       )
       OR (
            expected_execution_mode = 'LIVE'
            AND (expected_simulation OR expected_scenario_id IS NOT NULL)
       ) THEN
        RAISE EXCEPTION 'Account lock scope is not authorized'
            USING ERRCODE = '42501';
    END IF;
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
     WHERE journey.organization_id = expected_organization_id
       AND journey.execution_mode = expected_execution_mode
       AND journey.simulation = expected_simulation
       AND journey.scenario_id IS NOT DISTINCT FROM expected_scenario_id
       AND journey.normalized_account_key = expected_normalized_account_key
     LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Account lock scope does not resolve to an exact Journey'
            USING ERRCODE = '42501';
    END IF;
    IF expected_simulation AND NOT EXISTS (
        SELECT 1
          FROM public.portfolio_simulationscenario AS scenario
         WHERE scenario.id = expected_scenario_id
           AND scenario.organization_id = expected_organization_id
           AND scenario.execution_mode = expected_execution_mode
    ) THEN
        RAISE EXCEPTION 'Account lock scenario scope is not authorized'
            USING ERRCODE = '42501';
    END IF;
    canonical_scope := concat_ws(
        '|',
        expected_organization_id::text,
        expected_execution_mode,
        CASE WHEN expected_simulation THEN 'simulation' ELSE 'live' END,
        coalesce(expected_scenario_id::text, '-'),
        expected_normalized_account_key
    );
    lock_digest := pg_catalog.sha256(
        pg_catalog.convert_to(
            'showra-growth-account-lock-v1|' || canonical_scope,
            'UTF8'
        )
    );
    first_unsigned := get_byte(lock_digest, 0)::bigint * 16777216
        + get_byte(lock_digest, 1)::bigint * 65536
        + get_byte(lock_digest, 2)::bigint * 256
        + get_byte(lock_digest, 3)::bigint;
    second_unsigned := get_byte(lock_digest, 4)::bigint * 16777216
        + get_byte(lock_digest, 5)::bigint * 65536
        + get_byte(lock_digest, 6)::bigint * 256
        + get_byte(lock_digest, 7)::bigint;
    first_key := (
        CASE WHEN first_unsigned >= 2147483648
             THEN first_unsigned - 4294967296 ELSE first_unsigned END
    )::integer;
    second_key := (
        CASE WHEN second_unsigned >= 2147483648
             THEN second_unsigned - 4294967296 ELSE second_unsigned END
    )::integer;
    PERFORM pg_catalog.pg_advisory_xact_lock(first_key, second_key);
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
    canonical_operation_key := 'live-search:' || expected_search_run_id::text
        || ':page:' || expected_page_ordinal::text
        || ':attempt:' || expected_attempt_ordinal::text;
    IF invoker_role <> CURRENT_USER::text
       OR expected_page_ordinal < 1
       OR expected_attempt_ordinal < 1
       OR expected_operation_key IS DISTINCT FROM canonical_operation_key
       OR expected_operation_key !~
          '^live-search:[0-9a-f-]{{36}}:page:[1-9][0-9]*:attempt:[1-9][0-9]*$'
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
"""


BROKER_ATTESTATION_AUTHORITY_SQL = rf"""
CREATE TABLE {BROKER_ATTESTATION_KEY_TABLE} (
    installation_id uuid NOT NULL,
    key_id text PRIMARY KEY
        CHECK (key_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{{0,127}}$'),
    key_epoch bigint NOT NULL UNIQUE CHECK (key_epoch >= 1),
    key_version text NOT NULL
        CHECK (key_version ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{{0,63}}$'),
    authority_manifest_hash text NOT NULL
        CHECK (authority_manifest_hash ~ '^sha256:[0-9a-f]{{64}}$'),
    hmac_secret bytea NOT NULL CHECK (octet_length(hmac_secret) = 32),
    signing_not_before timestamptz NOT NULL,
    signing_not_after timestamptz NOT NULL,
    verification_not_after timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    CHECK (signing_not_after > signing_not_before),
    CHECK (signing_not_after - signing_not_before <= interval '365 days'),
    CHECK (verification_not_after > signing_not_after),
    CHECK (verification_not_after - signing_not_after <= interval '30 days')
);

CREATE OR REPLACE FUNCTION public.growth_reject_live_shadow_broker_attestation_key_mutation_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    expected_epoch bigint;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'LIVE Shadow Broker attestation keys are append-only'
            USING ERRCODE = '42501';
    END IF;
    IF SESSION_USER::text <> CURRENT_USER::text THEN
        RAISE EXCEPTION 'LIVE Shadow Broker attestation key issuer is not authorized'
            USING ERRCODE = '42501';
    END IF;
    IF EXISTS (
        SELECT 1 FROM {BROKER_ATTESTATION_KEY_TABLE} AS existing
         WHERE existing.installation_id <> NEW.installation_id
    ) THEN
        RAISE EXCEPTION 'LIVE Shadow Broker installation identity is immutable'
            USING ERRCODE = '23514';
    END IF;
    SELECT coalesce(max(existing.key_epoch), 0) + 1
      INTO expected_epoch
      FROM {BROKER_ATTESTATION_KEY_TABLE} AS existing;
    IF NEW.key_epoch <> expected_epoch OR EXISTS (
        SELECT 1 FROM {BROKER_ATTESTATION_KEY_TABLE} AS existing
         WHERE tstzrange(
                   existing.signing_not_before,
                   existing.signing_not_after,
                   '[)'
               ) && tstzrange(NEW.signing_not_before, NEW.signing_not_after, '[)')
    ) THEN
        RAISE EXCEPTION 'LIVE Shadow Broker signing epochs must be contiguous and non-overlapping'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER growth_live_shadow_broker_attestation_key_append_only_v1
BEFORE INSERT OR UPDATE OR DELETE ON {BROKER_ATTESTATION_KEY_TABLE}
FOR EACH ROW EXECUTE FUNCTION
public.growth_reject_live_shadow_broker_attestation_key_mutation_v1();

CREATE OR REPLACE FUNCTION public.growth_build_live_shadow_broker_attested_response_v1(
    expected_rpc_fqn text,
    expected_installation_id uuid,
    expected_key_id text,
    expected_key_epoch bigint,
    expected_key_version text,
    expected_challenge text,
    expected_request_hash text,
    response_payload jsonb
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    authority_key {BROKER_ATTESTATION_KEY_TABLE}%ROWTYPE;
    exact_surface boolean;
    current_manifest_hash text;
    payload_json text;
    response_hash text;
    transcript text;
    field_value text;
    transcript_fields text[];
BEGIN
    IF expected_rpc_fqn NOT IN (
           '{BROKER_SCHEMA}.growth_broker_claim_network_dispatch_v2',
           '{BROKER_SCHEMA}.growth_broker_issue_network_dispatch_envelope_v2',
           '{BROKER_SCHEMA}.growth_broker_start_network_dispatch_v2'
       )
       OR expected_challenge !~ '^[0-9a-f]{{64}}$'
       OR expected_request_hash !~ '^sha256:[0-9a-f]{{64}}$'
       OR response_payload IS NULL THEN
        RAISE EXCEPTION 'LIVE Shadow Broker attestation arguments are invalid'
            USING ERRCODE = '22023';
    END IF;

    SELECT count(*) = 3
       AND count(*) FILTER (
             WHERE procedure.oid = ANY(ARRAY[
                 to_regprocedure('{BROKER_RPC_FUNCTIONS[0]}'),
                 to_regprocedure('{BROKER_RPC_FUNCTIONS[1]}'),
                 to_regprocedure('{BROKER_RPC_FUNCTIONS[2]}')
             ]::oid[])
           ) = 3
       AND bool_and(procedure.prokind = 'f')
       AND bool_and(procedure.prosecdef)
       AND bool_and(procedure.proowner = (
             SELECT oid FROM pg_roles WHERE rolname = CURRENT_USER
           ))
       AND bool_and(coalesce(
             procedure.proconfig @> ARRAY['search_path=pg_catalog'], false
           ))
       AND bool_and(coalesce(
             procedure.proconfig @> ARRAY['row_security=off'], false
           ))
      INTO exact_surface
      FROM pg_proc AS procedure
      JOIN pg_namespace AS namespace ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname = '{BROKER_SCHEMA}';
    IF exact_surface IS DISTINCT FROM true
       OR has_schema_privilege('{BROKER_ROLE}', 'public', 'USAGE')
       OR NOT has_schema_privilege('{BROKER_ROLE}', '{BROKER_SCHEMA}', 'USAGE')
       OR has_schema_privilege('{BROKER_ROLE}', '{BROKER_SCHEMA}', 'CREATE') THEN
        RAISE EXCEPTION 'LIVE Shadow Broker attestation surface drifted'
            USING ERRCODE = '42501';
    END IF;

    SELECT manifest.authority_manifest_hash
      INTO current_manifest_hash
      FROM (
          {BROKER_AUTHORITY_MANIFEST_HASH_SQL}
      ) AS manifest;
    IF current_manifest_hash IS NULL THEN
        RAISE EXCEPTION 'LIVE Shadow Broker authority manifest is incomplete'
            USING ERRCODE = '42501';
    END IF;

    SELECT * INTO STRICT authority_key
      FROM {BROKER_ATTESTATION_KEY_TABLE} AS candidate
     WHERE candidate.installation_id = expected_installation_id
       AND candidate.key_id = expected_key_id
       AND candidate.key_epoch = expected_key_epoch
       AND candidate.key_version = expected_key_version
       AND candidate.signing_not_before <= clock_timestamp()
       AND candidate.signing_not_after > clock_timestamp();
    IF authority_key.authority_manifest_hash <> current_manifest_hash THEN
        RAISE EXCEPTION 'LIVE Shadow Broker authority manifest drifted'
            USING ERRCODE = '42501';
    END IF;

    payload_json := response_payload::text;
    response_hash := 'sha256:' || encode(
        public.digest(convert_to(payload_json, 'UTF8'), 'sha256'), 'hex'
    );
    transcript_fields := ARRAY[
        '{BROKER_ATTESTATION_MANIFEST}',
        '{BROKER_ATTESTATION_MIGRATION}',
        CURRENT_USER::text,
        current_manifest_hash,
        expected_rpc_fqn,
        expected_challenge,
        authority_key.installation_id::text,
        authority_key.key_id,
        authority_key.key_epoch::text,
        authority_key.key_version,
        expected_request_hash,
        response_hash
    ];
    transcript := '';
    FOREACH field_value IN ARRAY transcript_fields LOOP
        transcript := transcript
            || octet_length(convert_to(field_value, 'UTF8'))::text
            || ':' || field_value;
    END LOOP;
    RETURN jsonb_build_object(
        'schema_version', '{BROKER_ATTESTATION_MANIFEST}',
        'migration_id', '{BROKER_ATTESTATION_MIGRATION}',
        'migration_owner', CURRENT_USER::text,
        'authority_manifest_hash', current_manifest_hash,
        'rpc_fqn', expected_rpc_fqn,
        'installation_id', authority_key.installation_id::text,
        'key_id', authority_key.key_id,
        'key_epoch', authority_key.key_epoch,
        'key_version', authority_key.key_version,
        'challenge', expected_challenge,
        'request_hash', expected_request_hash,
        'response_hash', response_hash,
        'payload_json', payload_json,
        'attestation_hmac', 'hmac-sha256:' || encode(
            public.hmac(
                convert_to(transcript, 'UTF8'), authority_key.hmac_secret, 'sha256'
            ),
            'hex'
        )
    );
END;
$$;
"""


INITIALIZE_BROKER_ATTESTATION_AUTHORITY_SQL = rf"""
WITH manifest AS (
    {BROKER_AUTHORITY_MANIFEST_HASH_SQL}
), seed AS (
    SELECT gen_random_uuid() AS installation_id,
           gen_random_uuid() AS key_uuid,
           clock_timestamp() AS created_at,
           manifest.authority_manifest_hash
      FROM manifest
     WHERE manifest.authority_manifest_hash IS NOT NULL
)
INSERT INTO {BROKER_ATTESTATION_KEY_TABLE} (
    installation_id, key_id, key_epoch, key_version, authority_manifest_hash,
    hmac_secret, signing_not_before, signing_not_after,
    verification_not_after, created_at
)
SELECT installation_id,
       'broker-attestation:' || key_uuid::text,
       1,
       'v1',
       authority_manifest_hash,
       public.gen_random_bytes(32),
       created_at,
       created_at + interval '365 days',
       created_at + interval '395 days',
       created_at
  FROM seed;
"""


NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL = (
    r"""

CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."""
    r"""growth_broker_issue_network_dispatch_envelope_v2(
    expected_organization_id uuid,
    expected_authorization_id uuid,
    expected_binding_id uuid,
    expected_request_object_ref text,
    expected_request_object_hash text,
    expected_request_plaintext_hash text,
    expected_request_lineage_hash text,
    expected_capability_token_sha256 text,
    expected_binding_hash text,
    expected_signature_b64 text,
    expected_attestation_installation_id uuid,
    expected_attestation_key_id text,
    expected_attestation_key_epoch bigint,
    expected_attestation_key_version text,
    expected_attestation_challenge text,
    expected_attestation_request_hash text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    preliminary_operation_key text;
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    intent_row public.market_research_liveshadowtenantscopeaudit%ROWTYPE;
    existing_row public.market_research_searchnetworkdispatchenvelopebinding%ROWTYPE;
    inserted_row public.market_research_searchnetworkdispatchenvelopebinding%ROWTYPE;
    checked_at timestamptz;
    binding_ref text;
    binding_document jsonb;
    calculated_binding_hash text;
BEGIN
    PERFORM public.growth_assert_network_dispatch_broker_session_v2();
    PERFORM public.growth_assert_live_shadow_broker_request_hash_v1(
        'growth_live_shadow_broker_v2.growth_broker_issue_network_dispatch_envelope_v2',
        expected_attestation_request_hash,
        jsonb_build_object(
            'organization_id', expected_organization_id::text,
            'authorization_id', expected_authorization_id::text,
            'binding_id', expected_binding_id::text,
            'request_object_ref', expected_request_object_ref,
            'request_object_hash', expected_request_object_hash,
            'request_plaintext_hash', expected_request_plaintext_hash,
            'request_lineage_hash', expected_request_lineage_hash,
            'capability_token_sha256', expected_capability_token_sha256,
            'binding_hash', expected_binding_hash,
            'signature_b64', expected_signature_b64
        )
    );
    IF expected_request_object_ref !~ '^transfer-object:[0-9a-f]{64}$'
       OR expected_request_object_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_request_plaintext_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_request_lineage_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_capability_token_sha256 !~ '^sha256:[0-9a-f]{64}$'
       OR expected_binding_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_signature_b64 !~ '^[A-Za-z0-9+/]{86}==$' THEN
        RAISE EXCEPTION 'Invalid network dispatch envelope arguments'
            USING ERRCODE = '22023';
    END IF;
    SELECT operation_key INTO STRICT preliminary_operation_key
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = expected_authorization_id
       AND organization_id = expected_organization_id;
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        expected_organization_id, preliminary_operation_key, expected_authorization_id
    );
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = expected_authorization_id
       AND organization_id = expected_organization_id;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = auth_row.search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant WHERE id = auth_row.execution_grant_id;
    SELECT * INTO STRICT intent_row
      FROM public.market_research_liveshadowtenantscopeaudit
     WHERE id = auth_row.dispatch_intent_audit_id;
    IF auth_row.authorization_document IS DISTINCT FROM
          public.growth_build_network_dispatch_authorization_document_v2(
              auth_row.id, auth_row.authorization_ref, auth_row.jti,
              auth_row.organization_id, auth_row.operation_key,
              auth_row.search_attempt_id, auth_row.execution_grant_id,
              auth_row.dispatch_intent_audit_id, auth_row.provider_binding_id,
              auth_row.provider_admission_id, auth_row.signer_key_id,
              auth_row.signer_key_version, auth_row.signing_epoch,
              auth_row.temporal_namespace, auth_row.temporal_workflow_id,
              auth_row.temporal_workflow_run_id, auth_row.temporal_activity_id,
              auth_row.temporal_activity_attempt, auth_row.temporal_scheduled_at,
              auth_row.dispatch_nonce, auth_row.network_worker_identity,
              auth_row.lease_revocation_epoch, auth_row.issued_at, auth_row.expires_at
          )
       OR auth_row.authorization_hash <> public.growth_canonical_sha256(
              auth_row.authorization_document
          ) THEN
        RAISE EXCEPTION 'Dispatch authorization is not canonical'
            USING ERRCODE = '23514';
    END IF;

    binding_ref := format(
        'network-dispatch-envelope:%s:epoch:%s', auth_row.id, auth_row.signing_epoch
    );
    binding_document := public.growth_build_network_dispatch_binding_document_v2(
        expected_binding_id, binding_ref, auth_row.id,
        expected_capability_token_sha256, expected_request_object_ref,
        expected_request_object_hash, expected_request_plaintext_hash,
        expected_request_lineage_hash
    );
    calculated_binding_hash := public.growth_canonical_sha256(binding_document);
    IF calculated_binding_hash <> expected_binding_hash THEN
        RAISE EXCEPTION 'Network dispatch binding hash mismatch'
            USING ERRCODE = '23514';
    END IF;
    SELECT * INTO existing_row
      FROM public.market_research_searchnetworkdispatchenvelopebinding
     WHERE authorization_id = auth_row.id
     FOR UPDATE;
    IF FOUND THEN
        IF existing_row.id <> expected_binding_id
           OR existing_row.organization_id <> expected_organization_id
           OR existing_row.search_attempt_id <> attempt_row.id
           OR existing_row.execution_grant_id <> grant_row.id
           OR existing_row.dispatch_intent_audit_id <> intent_row.id
           OR existing_row.provider_binding_id <> auth_row.provider_binding_id
           OR existing_row.provider_admission_id <> auth_row.provider_admission_id
           OR existing_row.operation_key <> auth_row.operation_key
           OR existing_row.capability_token_sha256 <> expected_capability_token_sha256
           OR existing_row.request_object_ref <> expected_request_object_ref
           OR existing_row.request_object_hash <> expected_request_object_hash
           OR existing_row.request_plaintext_hash <> expected_request_plaintext_hash
           OR existing_row.request_lineage_hash <> expected_request_lineage_hash
           OR existing_row.binding_document IS DISTINCT FROM binding_document
           OR existing_row.binding_hash <> expected_binding_hash
           OR existing_row.signature_b64 <> expected_signature_b64 THEN
            RAISE EXCEPTION 'Network dispatch envelope idempotency conflict'
                USING ERRCODE = '23514';
        END IF;
        RETURN public.growth_build_live_shadow_broker_attested_response_v1(
            '{BROKER_SCHEMA}.growth_broker_issue_network_dispatch_envelope_v2',
            expected_attestation_installation_id,
            expected_attestation_key_id,
            expected_attestation_key_epoch,
            expected_attestation_key_version,
            expected_attestation_challenge,
            expected_attestation_request_hash,
            jsonb_build_object(
                'state', 'ALREADY_ISSUED',
                'binding', existing_row.binding_document || jsonb_build_object(
                    'binding_hash', existing_row.binding_hash,
                    'signature_b64', existing_row.signature_b64
                )
            )
        );
    END IF;
    checked_at := public.growth_live_shadow_monotonic_now();
    PERFORM public.growth_assert_network_dispatch_authority_fresh_v2(
        expected_organization_id, auth_row.operation_key, checked_at
    );
    IF checked_at >= auth_row.expires_at THEN
        RAISE EXCEPTION 'Dispatch authorization expired before envelope issue'
            USING ERRCODE = '57014';
    END IF;
    INSERT INTO public.market_research_searchnetworkdispatchenvelopebinding (
        id, created_at, updated_at, execution_mode, simulation, correlation_id,
        organization_id, authorization_id, search_attempt_id, execution_grant_id,
        dispatch_intent_audit_id, provider_binding_id, provider_admission_id,
        operation_key, binding_ref, authorization_hash, capability_token_sha256,
        binding_document, binding_hash, signer_key_id, signer_key_version,
        signing_epoch, signature_b64, request_object_ref, request_object_hash,
        request_plaintext_hash, request_lineage_hash, network_worker_identity,
        issued_at, expires_at, status, started_at, started_by_workload,
        customer_side_effects
    ) VALUES (
        expected_binding_id, checked_at, checked_at, 'LIVE', false,
        attempt_row.correlation_id, expected_organization_id, auth_row.id,
        attempt_row.id, grant_row.id, intent_row.id, auth_row.provider_binding_id,
        auth_row.provider_admission_id, auth_row.operation_key, binding_ref,
        auth_row.authorization_hash, expected_capability_token_sha256,
        binding_document, expected_binding_hash, auth_row.signer_key_id,
        auth_row.signer_key_version, auth_row.signing_epoch, expected_signature_b64,
        expected_request_object_ref, expected_request_object_hash,
        expected_request_plaintext_hash, expected_request_lineage_hash,
        auth_row.network_worker_identity, auth_row.issued_at, auth_row.expires_at,
        'ISSUED', NULL, '', false
    ) RETURNING * INTO STRICT inserted_row;
    RETURN public.growth_build_live_shadow_broker_attested_response_v1(
        '{BROKER_SCHEMA}.growth_broker_issue_network_dispatch_envelope_v2',
        expected_attestation_installation_id,
        expected_attestation_key_id,
        expected_attestation_key_epoch,
        expected_attestation_key_version,
        expected_attestation_challenge,
        expected_attestation_request_hash,
        jsonb_build_object(
            'state', 'ISSUED',
            'binding', inserted_row.binding_document || jsonb_build_object(
                'binding_hash', inserted_row.binding_hash,
                'signature_b64', inserted_row.signature_b64
            )
        )
    );
END;
$$;

CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2(
    expected_organization_id uuid,
    expected_jti uuid,
    expected_authorization_hash text,
    expected_binding_hash text,
    expected_capability_token_sha256 text,
    expected_attestation_installation_id uuid,
    expected_attestation_key_id text,
    expected_attestation_key_epoch bigint,
    expected_attestation_key_version text,
    expected_attestation_challenge text,
    expected_attestation_request_hash text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    preliminary_authorization_id uuid;
    preliminary_operation_key text;
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    binding_row public.market_research_searchnetworkdispatchenvelopebinding%ROWTYPE;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    checked_at timestamptz;
    committed_start jsonb;
BEGIN
    PERFORM public.growth_assert_network_dispatch_broker_session_v2();
    PERFORM public.growth_assert_live_shadow_broker_request_hash_v1(
        'growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2',
        expected_attestation_request_hash,
        jsonb_build_object(
            'organization_id', expected_organization_id::text,
            'jti', expected_jti::text,
            'authorization_hash', expected_authorization_hash,
            'binding_hash', expected_binding_hash,
            'capability_token_sha256', expected_capability_token_sha256
        )
    );
    IF expected_authorization_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_binding_hash !~ '^sha256:[0-9a-f]{64}$'
       OR expected_capability_token_sha256 !~ '^sha256:[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Invalid network dispatch START arguments'
            USING ERRCODE = '22023';
    END IF;
    SELECT id, operation_key
      INTO STRICT preliminary_authorization_id, preliminary_operation_key
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE organization_id = expected_organization_id
       AND jti = expected_jti;
    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        expected_organization_id, preliminary_operation_key,
        preliminary_authorization_id
    );
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = preliminary_authorization_id;
    SELECT * INTO STRICT binding_row
      FROM public.market_research_searchnetworkdispatchenvelopebinding
     WHERE authorization_id = auth_row.id
     FOR UPDATE;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = auth_row.search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant WHERE id = auth_row.execution_grant_id;

    -- The raw capability never crosses the PostgreSQL protocol boundary. The
    -- pinned broker bundle re-derives and constant-time checks it in process,
    -- then sends only this digest for the durable START comparison.
    IF auth_row.authorization_hash <> expected_authorization_hash
       OR binding_row.authorization_hash <> expected_authorization_hash
       OR binding_row.binding_hash <> expected_binding_hash
       OR binding_row.capability_token_sha256 <> expected_capability_token_sha256
       OR auth_row.authorization_document IS DISTINCT FROM
          public.growth_build_network_dispatch_authorization_document_v2(
              auth_row.id, auth_row.authorization_ref, auth_row.jti,
              auth_row.organization_id, auth_row.operation_key,
              auth_row.search_attempt_id, auth_row.execution_grant_id,
              auth_row.dispatch_intent_audit_id, auth_row.provider_binding_id,
              auth_row.provider_admission_id, auth_row.signer_key_id,
              auth_row.signer_key_version, auth_row.signing_epoch,
              auth_row.temporal_namespace, auth_row.temporal_workflow_id,
              auth_row.temporal_workflow_run_id, auth_row.temporal_activity_id,
              auth_row.temporal_activity_attempt, auth_row.temporal_scheduled_at,
              auth_row.dispatch_nonce, auth_row.network_worker_identity,
              auth_row.lease_revocation_epoch, auth_row.issued_at, auth_row.expires_at
          )
       OR auth_row.authorization_hash <> public.growth_canonical_sha256(
              auth_row.authorization_document
          )
       OR binding_row.binding_document IS DISTINCT FROM
          public.growth_build_network_dispatch_binding_document_v2(
              binding_row.id, binding_row.binding_ref, auth_row.id,
              binding_row.capability_token_sha256, binding_row.request_object_ref,
              binding_row.request_object_hash, binding_row.request_plaintext_hash,
              binding_row.request_lineage_hash
          )
       OR binding_row.binding_hash <> public.growth_canonical_sha256(
              binding_row.binding_document
          ) THEN
        RAISE EXCEPTION 'Network dispatch START authentication rejected'
            USING ERRCODE = '28000';
    END IF;
    IF binding_row.status = 'STARTED' THEN
        IF attempt_row.status <> 'RUNNING'
           OR grant_row.status <> 'CONSUMED'
           OR binding_row.started_at IS NULL
           OR binding_row.started_by_workload <> auth_row.network_worker_identity
           OR attempt_row.network_started_at IS DISTINCT FROM binding_row.started_at
           OR grant_row.consumed_at IS DISTINCT FROM binding_row.started_at
           OR grant_row.consumed_by_worker <> auth_row.network_worker_identity THEN
            RAISE EXCEPTION 'Committed network dispatch START evidence is inconsistent'
                USING ERRCODE = '23514';
        END IF;
        committed_start := jsonb_build_object(
            'schema_version', 'showra.growth.committed-network-dispatch-start.v2',
            'state', 'STARTED',
            'organization_id', auth_row.organization_id::text,
            'authorization_id', auth_row.id::text,
            'authorization_hash', auth_row.authorization_hash,
            'binding_id', binding_row.id::text,
            'binding_hash', binding_row.binding_hash,
            'jti', auth_row.jti::text,
            'search_attempt_id', attempt_row.id::text,
            'operation_key', auth_row.operation_key,
            'network_worker_identity', auth_row.network_worker_identity,
            'started_at', public.growth_isoformat_utc_v1(binding_row.started_at),
            'expires_at', public.growth_isoformat_utc_v1(binding_row.expires_at),
            'signer_key_id', auth_row.signer_key_id,
            'signer_key_version', auth_row.signer_key_version,
            'signing_epoch', auth_row.signing_epoch
        );
        RETURN public.growth_build_live_shadow_broker_attested_response_v1(
            '{BROKER_SCHEMA}.growth_broker_start_network_dispatch_v2',
            expected_attestation_installation_id,
            expected_attestation_key_id,
            expected_attestation_key_epoch,
            expected_attestation_key_version,
            expected_attestation_challenge,
            expected_attestation_request_hash,
            jsonb_build_object(
                'disposition', 'ALREADY_STARTED',
                'committed_start', committed_start
            )
        );
    ELSIF binding_row.status <> 'ISSUED' THEN
        RAISE EXCEPTION 'Network dispatch already STARTED; outcome is ambiguous'
            USING ERRCODE = '40003';
    END IF;
    checked_at := public.growth_live_shadow_monotonic_now();
    PERFORM public.growth_assert_network_dispatch_authority_fresh_v2(
        expected_organization_id, auth_row.operation_key, checked_at
    );
    IF checked_at >= auth_row.expires_at OR checked_at >= binding_row.expires_at THEN
        RAISE EXCEPTION 'Network dispatch START authority expired'
            USING ERRCODE = '57014';
    END IF;
    UPDATE public.market_research_searchattempt
       SET status = 'RUNNING', network_started_at = checked_at, updated_at = checked_at
     WHERE id = attempt_row.id
       AND status = 'RESERVED'
       AND network_started_at IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Network dispatch START attempt CAS failed'
            USING ERRCODE = '40001';
    END IF;
    UPDATE public.market_research_searchexecutiongrant
       SET status = 'CONSUMED', consumed_at = checked_at,
           consumed_by_worker = auth_row.network_worker_identity, updated_at = checked_at
     WHERE id = grant_row.id
       AND status = 'ISSUED'
       AND consumed_at IS NULL
       AND consumed_by_worker = '';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Network dispatch START grant CAS failed'
            USING ERRCODE = '40001';
    END IF;
    UPDATE public.market_research_searchnetworkdispatchenvelopebinding
       SET status = 'STARTED', started_at = checked_at,
           started_by_workload = auth_row.network_worker_identity,
           updated_at = checked_at
     WHERE id = binding_row.id
       AND status = 'ISSUED'
       AND started_at IS NULL
       AND started_by_workload = '';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Network dispatch START envelope CAS failed'
            USING ERRCODE = '40001';
    END IF;
    committed_start := jsonb_build_object(
        'schema_version', 'showra.growth.committed-network-dispatch-start.v2',
        'state', 'STARTED',
        'organization_id', auth_row.organization_id::text,
        'authorization_id', auth_row.id::text,
        'authorization_hash', auth_row.authorization_hash,
        'binding_id', binding_row.id::text,
        'binding_hash', binding_row.binding_hash,
        'jti', auth_row.jti::text,
        'search_attempt_id', attempt_row.id::text,
        'operation_key', auth_row.operation_key,
        'network_worker_identity', auth_row.network_worker_identity,
        'started_at', public.growth_isoformat_utc_v1(checked_at),
        'expires_at', public.growth_isoformat_utc_v1(binding_row.expires_at),
        'signer_key_id', auth_row.signer_key_id,
        'signer_key_version', auth_row.signer_key_version,
        'signing_epoch', auth_row.signing_epoch
    );
    RETURN public.growth_build_live_shadow_broker_attested_response_v1(
        '{BROKER_SCHEMA}.growth_broker_start_network_dispatch_v2',
        expected_attestation_installation_id,
        expected_attestation_key_id,
        expected_attestation_key_epoch,
        expected_attestation_key_version,
        expected_attestation_challenge,
        expected_attestation_request_hash,
        jsonb_build_object(
            'disposition', 'STARTED',
            'committed_start', committed_start
        )
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_network_dispatch_phase_writer_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
BEGIN
    IF TG_TABLE_NAME = 'market_research_searchattempt' THEN
        IF NEW.execution_mode <> 'LIVE' OR NEW.simulation
           OR NEW.operation_key IS NULL OR NEW.provider_admission_id IS NULL
           OR NEW.reservation_expires_at IS NULL THEN
            RETURN NEW;
        END IF;
        IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'RESERVED' OR NEW.network_started_at IS NOT NULL THEN
                RAISE EXCEPTION 'Production SearchAttempt initial state must be RESERVED'
                    USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.network_started_at IS DISTINCT FROM OLD.network_started_at
           OR NEW.status = 'RUNNING' THEN
            PERFORM public.growth_assert_network_dispatch_broker_session_v2();
            IF OLD.status <> 'RESERVED' OR NEW.status <> 'RUNNING'
               OR OLD.network_started_at IS NOT NULL
               OR NEW.network_started_at IS NULL THEN
                RAISE EXCEPTION 'SearchAttempt network START is RPC-exclusive'
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_searchexecutiongrant' THEN
        IF NEW.execution_mode <> 'LIVE' OR NEW.simulation
           OR NOT EXISTS (
                SELECT 1 FROM public.market_research_searchattempt AS attempt
                 WHERE attempt.id = NEW.search_attempt_id
                   AND attempt.execution_mode = 'LIVE'
                   AND NOT attempt.simulation
                   AND attempt.operation_key IS NOT NULL
                   AND attempt.provider_admission_id IS NOT NULL
                   AND attempt.reservation_expires_at IS NOT NULL
           ) THEN
            RETURN NEW;
        END IF;
        IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'ISSUED'
               OR NEW.consumed_at IS NOT NULL
               OR NEW.consumed_by_worker <> '' THEN
                RAISE EXCEPTION 'Production SearchExecutionGrant initial state must be ISSUED'
                    USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.status = 'CONSUMED' OR OLD.status = 'CONSUMED'
           OR NEW.consumed_at IS DISTINCT FROM OLD.consumed_at
           OR NEW.consumed_by_worker IS DISTINCT FROM OLD.consumed_by_worker THEN
            PERFORM public.growth_assert_network_dispatch_broker_session_v2();
            IF OLD.status <> 'ISSUED' OR NEW.status <> 'CONSUMED'
               OR OLD.consumed_at IS NOT NULL OR OLD.consumed_by_worker <> ''
               OR NEW.consumed_at IS NULL OR NEW.consumed_by_worker = '' THEN
                RAISE EXCEPTION 'SearchExecutionGrant consumption is RPC-exclusive'
                    USING ERRCODE = '42501';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_validate_network_dispatch_phase_reverse_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    attempt_id uuid;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    binding_row public.market_research_searchnetworkdispatchenvelopebinding%ROWTYPE;
BEGIN
    attempt_id := CASE
        WHEN TG_TABLE_NAME = 'market_research_searchattempt' THEN NEW.id
        ELSE NEW.search_attempt_id
    END;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt WHERE id = attempt_id;
    IF attempt_row.execution_mode <> 'LIVE' OR attempt_row.simulation
       OR attempt_row.operation_key IS NULL
       OR attempt_row.provider_admission_id IS NULL
       OR attempt_row.reservation_expires_at IS NULL THEN
        RETURN NULL;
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
    RETURN NULL;
END;
$$;
"""
)

INITIALIZE_MONOTONIC_CLOCK_SQL = r"""
WITH event_times(value) AS (
    SELECT admitted_at FROM public.market_research_searchproviderbinding
    UNION ALL
    SELECT admitted_at FROM public.market_research_liveshadowstudy
    UNION ALL
    SELECT issued_at FROM public.market_research_searchprovideradmission
    UNION ALL
    SELECT started_at FROM public.market_research_searchrun
    UNION ALL
    SELECT completed_at FROM public.market_research_searchrun WHERE completed_at IS NOT NULL
    UNION ALL
    SELECT reserved_at FROM public.market_research_searchattempt
    UNION ALL
    SELECT network_started_at FROM public.market_research_searchattempt
      WHERE network_started_at IS NOT NULL
    UNION ALL
    SELECT completed_at FROM public.market_research_searchattempt WHERE completed_at IS NOT NULL
    UNION ALL
    SELECT quota_released_at FROM public.market_research_searchattempt
      WHERE quota_released_at IS NOT NULL
    UNION ALL
    SELECT ledger_completed_at FROM public.market_research_searchattempt
      WHERE ledger_completed_at IS NOT NULL
    UNION ALL
    SELECT issued_at FROM public.market_research_searchexecutiongrant
    UNION ALL
    SELECT consumed_at FROM public.market_research_searchexecutiongrant
      WHERE consumed_at IS NOT NULL
    UNION ALL
    SELECT issued_at FROM public.market_research_liveshadowtenantaccesslease
    UNION ALL
    SELECT revoked_at FROM public.market_research_liveshadowtenantaccessrevocation
    UNION ALL
    SELECT consumed_at FROM public.market_research_liveshadowtenantscopeaudit
), clock_floor AS (
    SELECT greatest(
        floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint,
        coalesce(
            floor(extract(epoch FROM max(value)) * 1000000)::bigint,
            1::bigint
        )
    ) AS micros
      FROM event_times
)
SELECT setval(
    'public.growth_live_shadow_clock_v1'::regclass,
    micros,
    true
)
FROM clock_floor;
"""

READ_PHASES_SQL = (
    "ARRAY['ATTEMPT_DISPATCH','ATTEMPT_FAILURE_SETTLE',"
    "'ATTEMPT_RECONCILE','ROUND_FINALIZE']::text[]"
)

TENANT_TABLES = (
    "market_research_searchproviderbinding",
    "market_research_liveshadowstudy",
    "market_research_searchrun",
    "market_research_searchattempt",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_legalentityidentity",
    "market_research_legalentityalias",
    "market_research_buyersignalobservation",
    "market_research_shadowqualificationdecision",
    "market_research_liveshadowstrategydecision",
    "market_research_qualificationevidencelink",
    "market_research_searchprovideradmission",
    "market_research_searchexecutiongrant",
)
GLOBAL_QUOTA_TABLE = "market_research_liveproviderquotawindow"

LINEAGE_TABLE_KINDS = {
    "portfolio_portfoliosnapshot": "PORTFOLIO_SNAPSHOT",
    "portfolio_productsnapshot": "PRODUCT_SNAPSHOT",
    "portfolio_productpromotionassessment": "ASSESSMENT",
    "portfolio_productmarkethypothesis": "HYPOTHESIS",
    "teams_growthmandate": "MANDATE",
    "team_runtime_teamruntimebinding": "RUNTIME_BINDING",
    "team_runtime_teamrun": "TEAM_RUN",
}

LEDGER_UPDATE_COLUMNS = {
    "market_research_liveshadowstudy": (
        "reserved_cost_micros",
        "charged_cost_micros",
        "updated_at",
    ),
    "market_research_searchrun": (
        "output_cursor",
        "status",
        "page_count",
        "candidate_count",
        "error_code",
        "completed_at",
        "updated_at",
    ),
    "market_research_searchattempt": (
        "status",
        "network_started_at",
        "completed_at",
        "quota_released_at",
        "charged_cost_micros",
        "error_code",
        "ledger_completed_at",
        "updated_at",
    ),
    "market_research_searchexecutiongrant": (
        "status",
        "consumed_at",
        "consumed_by_worker",
        "updated_at",
    ),
    "market_research_searchcandidateobservation": (
        "resolved_identity_id",
        "updated_at",
    ),
    GLOBAL_QUOTA_TABLE: (
        "reserved_request_count",
        "consumed_request_count",
        "reserved_cost_micros",
        "charged_cost_micros",
        "updated_at",
    ),
}


EXACT_CAPABILITY_GUARDS_SQL = rf"""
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
                'live-search:' || run.id::text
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
       OR NEW.operation_ref !~ '^live-search:[0-9a-f-]{{36}}:page:[1-9][0-9]*:attempt:[1-9][0-9]*$'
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

CREATE OR REPLACE FUNCTION public.growth_enforce_live_shadow_tenant_scope_audit_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    role_setting text;
    invoker_role text;
    exact_lineage boolean;
    logical_now_value timestamptz;
BEGIN
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = NEW.lease_id
     FOR KEY SHARE;
    logical_now_value := NEW.consumed_at;
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    SELECT EXISTS (
        SELECT 1
          FROM public.market_research_searchattempt AS attempt
          JOIN public.market_research_searchrun AS run
            ON run.id = attempt.search_run_id
           AND run.organization_id = attempt.organization_id
          JOIN public.market_research_liveshadowstudy AS study
            ON study.id = run.study_id
           AND study.organization_id = run.organization_id
         WHERE attempt.id = NEW.search_attempt_id
           AND attempt.organization_id = NEW.organization_id
           AND attempt.search_run_id = NEW.search_run_id
           AND run.study_id = NEW.study_id
           AND attempt.operation_key = NEW.operation_ref
           AND attempt.execution_mode = 'LIVE'
           AND NOT attempt.simulation
           AND run.execution_mode = 'LIVE'
           AND NOT run.simulation
           AND study.execution_mode = 'LIVE'
           AND NOT study.simulation
           AND study.lineage_state = 'BOUND'
    ) INTO exact_lineage;
    IF NEW.organization_id <> lease_row.organization_id
       OR NEW.allowed_db_role <> lease_row.allowed_db_role
       OR NEW.worker_identity <> lease_row.worker_identity
       OR NEW.purpose <> lease_row.purpose
       OR NEW.operation_ref <> lease_row.operation_ref
       OR NEW.operation_phase <> lease_row.operation_phase
       OR NEW.study_id <> lease_row.study_id
       OR NEW.search_run_id <> lease_row.search_run_id
       OR NEW.search_attempt_id <> lease_row.search_attempt_id
       OR NEW.invoker_current_user <> invoker_role
       OR NEW.invoker_session_user <> SESSION_USER::text
       OR NEW.backend_pid <> pg_backend_pid()
       OR NEW.transaction_id <> txid_current()
       OR abs(extract(epoch FROM (logical_now_value - NEW.consumed_at))) > 5
       OR NOT exact_lineage THEN
        RAISE EXCEPTION 'LIVE Shadow exact operation audit lineage mismatch'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

"""


BEGIN_EXACT_SCOPE_SQL = rf"""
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
            '^live-search:[0-9a-f-]{{36}}:page:[1-9][0-9]*'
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
                'live-search:' || run.id::text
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
"""


EXACT_OPERATION_CONTEXT_SQL = rf"""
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
            'live-search:' || run.id::text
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

CREATE OR REPLACE FUNCTION public.growth_live_shadow_organization_id()
RETURNS uuid
LANGUAGE sql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
    SELECT scoped_organization_id
      FROM public.growth_live_shadow_operation_context()
     LIMIT 1
$$;

CREATE OR REPLACE FUNCTION public.growth_live_shadow_operation_resource_allowed(
    expected_resource_kind text,
    expected_organization_id uuid,
    expected_resource_id uuid,
    allowed_operation_phases text[]
)
RETURNS boolean
LANGUAGE sql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
    SELECT EXISTS (
        SELECT 1
          FROM public.growth_live_shadow_operation_context() AS scope
         WHERE scope.scoped_organization_id = expected_organization_id
           AND scope.scoped_operation_phase = ANY(allowed_operation_phases)
           AND CASE expected_resource_kind
                WHEN 'STUDY' THEN expected_resource_id = scope.scoped_study_id
                WHEN 'SEARCH_RUN' THEN expected_resource_id = scope.scoped_search_run_id
                WHEN 'SEARCH_ATTEMPT' THEN expected_resource_id = scope.scoped_search_attempt_id
                WHEN 'RUN_ATTEMPT' THEN (
                    expected_resource_id = scope.scoped_search_attempt_id
                    OR (
                        scope.scoped_operation_phase = 'ROUND_FINALIZE'
                        AND EXISTS (
                            SELECT 1 FROM public.market_research_searchattempt AS run_attempt
                             WHERE run_attempt.id = expected_resource_id
                               AND run_attempt.organization_id = scope.scoped_organization_id
                               AND run_attempt.search_run_id = scope.scoped_search_run_id
                               AND run_attempt.execution_mode = 'LIVE'
                               AND NOT run_attempt.simulation
                        )
                    )
                )
                WHEN 'PROVIDER_BINDING' THEN
                    expected_resource_id = scope.scoped_provider_binding_id
                WHEN 'PROVIDER_ADMISSION' THEN
                    expected_resource_id = scope.scoped_provider_admission_id
                WHEN 'QUOTA_WINDOW' THEN expected_resource_id = scope.scoped_quota_window_id
                WHEN 'PORTFOLIO_SNAPSHOT' THEN
                    expected_resource_id = scope.scoped_portfolio_snapshot_id
                WHEN 'PRODUCT_SNAPSHOT' THEN
                    expected_resource_id = scope.scoped_product_snapshot_id
                WHEN 'ASSESSMENT' THEN expected_resource_id = scope.scoped_assessment_id
                WHEN 'HYPOTHESIS' THEN expected_resource_id = scope.scoped_hypothesis_id
                WHEN 'MANDATE' THEN expected_resource_id = scope.scoped_mandate_id
                WHEN 'RUNTIME_BINDING' THEN
                    expected_resource_id = scope.scoped_runtime_binding_id
                WHEN 'TEAM_RUN' THEN expected_resource_id = scope.scoped_team_run_id
                WHEN 'PAGE_RECEIPT' THEN EXISTS (
                    SELECT 1 FROM public.market_research_searchpagereceipt AS page
                     WHERE page.id = expected_resource_id
                       AND page.organization_id = scope.scoped_organization_id
                       AND page.search_run_id = scope.scoped_search_run_id
                       AND (
                            page.search_attempt_id = scope.scoped_search_attempt_id
                            OR scope.scoped_operation_phase = 'ROUND_FINALIZE'
                       )
                       AND page.execution_mode = 'LIVE' AND NOT page.simulation
                )
                WHEN 'CANDIDATE' THEN EXISTS (
                    SELECT 1
                      FROM public.market_research_searchcandidateobservation AS candidate
                      JOIN public.market_research_searchpagereceipt AS page
                        ON page.id = candidate.page_receipt_id
                     WHERE candidate.id = expected_resource_id
                       AND candidate.organization_id = scope.scoped_organization_id
                       AND candidate.search_run_id = scope.scoped_search_run_id
                       AND (
                            page.search_attempt_id = scope.scoped_search_attempt_id
                            OR scope.scoped_operation_phase = 'ROUND_FINALIZE'
                       )
                       AND candidate.execution_mode = 'LIVE' AND NOT candidate.simulation
                )
                WHEN 'SOURCE_EVIDENCE' THEN EXISTS (
                    SELECT 1
                      FROM public.market_research_sourceevidencesnapshot AS evidence
                      JOIN public.market_research_searchcandidateobservation AS candidate
                        ON candidate.id = evidence.candidate_observation_id
                      JOIN public.market_research_searchpagereceipt AS page
                        ON page.id = candidate.page_receipt_id
                     WHERE evidence.id = expected_resource_id
                       AND evidence.organization_id = scope.scoped_organization_id
                       AND candidate.search_run_id = scope.scoped_search_run_id
                       AND page.search_attempt_id = scope.scoped_search_attempt_id
                       AND evidence.execution_mode = 'LIVE' AND NOT evidence.simulation
                )
                WHEN 'LEGAL_ENTITY' THEN EXISTS (
                    SELECT 1
                      FROM public.market_research_legalentityidentity AS entity
                      JOIN public.market_research_sourceevidencesnapshot AS evidence
                        ON evidence.id = entity.verification_evidence_id
                      JOIN public.market_research_searchcandidateobservation AS candidate
                        ON candidate.id = evidence.candidate_observation_id
                      JOIN public.market_research_searchpagereceipt AS page
                        ON page.id = candidate.page_receipt_id
                     WHERE entity.id = expected_resource_id
                       AND entity.organization_id = scope.scoped_organization_id
                       AND candidate.search_run_id = scope.scoped_search_run_id
                       AND page.search_attempt_id = scope.scoped_search_attempt_id
                       AND entity.execution_mode = 'LIVE' AND NOT entity.simulation
                )
                WHEN 'BUYER_SIGNAL' THEN EXISTS (
                    SELECT 1
                      FROM public.market_research_buyersignalobservation AS signal
                      JOIN public.market_research_searchcandidateobservation AS candidate
                        ON candidate.id = signal.candidate_observation_id
                      JOIN public.market_research_searchpagereceipt AS page
                        ON page.id = candidate.page_receipt_id
                     WHERE signal.id = expected_resource_id
                       AND signal.organization_id = scope.scoped_organization_id
                       AND candidate.search_run_id = scope.scoped_search_run_id
                       AND page.search_attempt_id = scope.scoped_search_attempt_id
                       AND signal.execution_mode = 'LIVE' AND NOT signal.simulation
                )
                WHEN 'QUALIFICATION_DECISION' THEN EXISTS (
                    SELECT 1
                      FROM public.market_research_shadowqualificationdecision AS decision
                     WHERE decision.id = expected_resource_id
                       AND decision.organization_id = scope.scoped_organization_id
                       AND decision.search_run_id = scope.scoped_search_run_id
                       AND decision.execution_mode = 'LIVE' AND NOT decision.simulation
                )
                ELSE false
           END
    )
$$;
"""


# Deferred accounting triggers must see every attempt sharing a quota/study.
# Under exact-operation RLS a SECURITY INVOKER trigger would see only the
# current attempt and could accept or reject from an incomplete aggregate.
ACCOUNTING_DEFINER_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_validate_market_research_quota_accounting()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    quota_id uuid;
    expected_reserved_requests bigint;
    expected_consumed_requests bigint;
    expected_reserved_cost bigint;
    expected_charged_cost bigint;
    actual public.market_research_liveproviderquotawindow%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME = 'market_research_liveproviderquotawindow' THEN
        quota_id := NEW.id;
    ELSE
        quota_id := NEW.quota_window_id;
    END IF;
    SELECT * INTO actual
      FROM public.market_research_liveproviderquotawindow
     WHERE id = quota_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT
      count(*) FILTER (WHERE status IN ('RESERVED', 'RUNNING')),
      count(*) FILTER (WHERE status IN (
        'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
      ) AND network_started_at IS NOT NULL),
      COALESCE(sum(reserved_cost_micros) FILTER (
        WHERE status IN ('RESERVED', 'RUNNING')
      ), 0),
      COALESCE(sum(charged_cost_micros) FILTER (
        WHERE status IN (
          'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
        ) AND network_started_at IS NOT NULL
      ), 0)
      INTO expected_reserved_requests, expected_consumed_requests,
           expected_reserved_cost, expected_charged_cost
      FROM public.market_research_searchattempt
     WHERE quota_window_id = quota_id;
    IF ROW(actual.reserved_request_count, actual.consumed_request_count,
           actual.reserved_cost_micros, actual.charged_cost_micros)
       IS DISTINCT FROM ROW(expected_reserved_requests, expected_consumed_requests,
                            expected_reserved_cost, expected_charged_cost) THEN
        RAISE EXCEPTION 'Platform provider quota accounting does not match attempt leases'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_validate_market_research_study_accounting()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    target_study_id uuid;
    expected_reserved bigint;
    expected_charged bigint;
    actual public.market_research_liveshadowstudy%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME = 'market_research_liveshadowstudy' THEN
        target_study_id := NEW.id;
    ELSE
        SELECT study_id INTO target_study_id
          FROM public.market_research_searchrun WHERE id = NEW.search_run_id;
    END IF;
    SELECT * INTO actual FROM public.market_research_liveshadowstudy
     WHERE id = target_study_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT
      COALESCE(sum(attempt.reserved_cost_micros) FILTER (
        WHERE attempt.status IN ('RESERVED', 'RUNNING')
      ), 0),
      COALESCE(sum(attempt.charged_cost_micros) FILTER (
        WHERE attempt.status IN (
          'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
        ) AND attempt.network_started_at IS NOT NULL
      ), 0)
      INTO expected_reserved, expected_charged
      FROM public.market_research_searchattempt AS attempt
      JOIN public.market_research_searchrun AS run ON run.id = attempt.search_run_id
     WHERE run.study_id = target_study_id;
    IF ROW(actual.reserved_cost_micros, actual.charged_cost_micros)
       IS DISTINCT FROM ROW(expected_reserved, expected_charged) THEN
        RAISE EXCEPTION 'LIVE Shadow study budget accounting does not match attempts'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
"""


EXACT_PHASE_TRANSITION_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_enforce_exact_search_attempt_phase_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    scoped_attempt_id uuid;
    scoped_phase text;
    role_setting text;
    invoker_role text;
    logical_now_value timestamptz;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RETURN NEW;
    END IF;
    SELECT context.scoped_search_attempt_id,
           context.scoped_operation_phase,
           context.scoped_logical_now
      INTO scoped_attempt_id, scoped_phase, logical_now_value
      FROM public.growth_live_shadow_operation_context() AS context
     LIMIT 1;
    IF scoped_attempt_id IS NULL OR scoped_attempt_id <> OLD.id OR NEW.id <> OLD.id THEN
        RAISE EXCEPTION 'SearchAttempt update is outside exact operation scope'
            USING ERRCODE = '42501';
    END IF;
    IF scoped_phase = '{ATTEMPT_DISPATCH}' THEN
        RAISE EXCEPTION 'ATTEMPT_DISPATCH is an immutable intent; only broker claim may start it'
            USING ERRCODE = '42501';
    ELSIF scoped_phase = '{ATTEMPT_FAILURE_SETTLE}' THEN
        IF OLD.status <> 'RUNNING'
           OR NEW.status NOT IN (
                'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
           )
           OR NEW.network_started_at IS DISTINCT FROM OLD.network_started_at
           OR NEW.completed_at IS NULL
           OR NEW.ledger_completed_at IS NULL
           OR NEW.completed_at IS DISTINCT FROM NEW.ledger_completed_at
           OR abs(extract(epoch FROM (logical_now_value - NEW.completed_at))) > 5
           OR NEW.quota_released_at IS DISTINCT FROM OLD.quota_released_at
           OR NEW.charged_cost_micros <> NEW.reserved_cost_micros
           OR NEW.error_code = ''
           OR NEW.error_code !~ '^[A-Z][A-Z0-9_]{{0,79}}$' THEN
            RAISE EXCEPTION 'ATTEMPT_FAILURE_SETTLE cannot create success or result data'
                USING ERRCODE = '42501';
        END IF;
    ELSE
        RAISE EXCEPTION 'SearchAttempt is read-only in this exact operation phase'
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_exact_search_grant_phase_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    scoped_attempt_id uuid;
    scoped_phase text;
    scoped_worker_identity text;
    role_setting text;
    invoker_role text;
    logical_now_value timestamptz;
BEGIN
    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role <> '{LEDGER_ROLE}' THEN
        RETURN NEW;
    END IF;
    SELECT context.scoped_search_attempt_id,
           context.scoped_operation_phase,
           context.scoped_worker_identity,
           context.scoped_logical_now
      INTO scoped_attempt_id, scoped_phase, scoped_worker_identity, logical_now_value
      FROM public.growth_live_shadow_operation_context() AS context
     LIMIT 1;
    IF scoped_attempt_id IS NULL
       OR scoped_attempt_id <> OLD.search_attempt_id
       OR NEW.search_attempt_id <> OLD.search_attempt_id
       OR scoped_phase <> '{ATTEMPT_DISPATCH}' THEN
        RAISE EXCEPTION 'SearchExecutionGrant update is outside exact dispatch intent'
            USING ERRCODE = '42501';
    END IF;
    RAISE EXCEPTION 'ATTEMPT_DISPATCH intent cannot consume a grant; broker claim owns it'
        USING ERRCODE = '42501';
END;
$$;
"""


NETWORK_DISPATCH_GUARDS_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_lock_network_dispatch_authority_graph_v2(
    expected_organization_id uuid,
    expected_operation_key text,
    expected_authorization_id uuid DEFAULT NULL
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    attempt_id uuid;
    run_id uuid;
    admission_id uuid;
    quota_id uuid;
    intent_ids uuid[];
    intent_id uuid;
    lease_id uuid;
BEGIN
    SELECT attempt.id, attempt.search_run_id, attempt.provider_admission_id,
           attempt.quota_window_id
      INTO STRICT attempt_id, run_id, admission_id, quota_id
      FROM public.market_research_searchattempt AS attempt
     WHERE attempt.organization_id = expected_organization_id
       AND attempt.operation_key = expected_operation_key;
    SELECT array_agg(audit.id ORDER BY audit.id)
      INTO intent_ids
      FROM public.market_research_liveshadowtenantscopeaudit AS audit
     WHERE audit.organization_id = expected_organization_id
       AND audit.search_attempt_id = attempt_id
       AND audit.operation_ref = expected_operation_key
       AND audit.operation_phase = 'ATTEMPT_DISPATCH';
    IF cardinality(intent_ids) IS DISTINCT FROM 1 THEN
        RAISE EXCEPTION 'Network dispatch requires exactly one committed intent'
            USING ERRCODE = '23514';
    END IF;
    intent_id := intent_ids[1];
    SELECT audit.lease_id INTO STRICT lease_id
      FROM public.market_research_liveshadowtenantscopeaudit AS audit
     WHERE audit.id = intent_id;

    -- The same global order is used by every production service path:
    -- frozen associations -> quota -> Attempt -> Lease -> Grant/audit -> A.
    PERFORM public.growth_live_shadow_lock_search_associations(
        expected_organization_id, run_id, admission_id
    );
    PERFORM 1 FROM public.market_research_liveproviderquotawindow
     WHERE id = quota_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchattempt
     WHERE id = attempt_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = lease_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_searchexecutiongrant
     WHERE search_attempt_id = attempt_id FOR UPDATE;
    PERFORM 1 FROM public.market_research_liveshadowtenantscopeaudit
     WHERE id = intent_id FOR UPDATE;
    IF expected_authorization_id IS NOT NULL THEN
        PERFORM 1 FROM public.market_research_searchnetworkdispatchauthorization
         WHERE id = expected_authorization_id
           AND organization_id = expected_organization_id
           AND operation_key = expected_operation_key
         FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Network dispatch authorization lineage is missing'
                USING ERRCODE = '23514';
        END IF;
    END IF;
END;
$$;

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
       OR jsonb_object_length(NEW.authorization_document) <> 44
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
       OR jsonb_object_length(NEW.binding_document) <> 19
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
$$;
"""


NETWORK_DISPATCH_BROKER_RPC_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_assert_network_dispatch_broker_session_v2()
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    role_setting text;
BEGIN
    role_setting := current_setting('role', true);
    IF SESSION_USER::text <> 'showra_growth_live_shadow_broker'
       OR (role_setting IS NOT NULL AND role_setting NOT IN ('', 'none')) THEN
        RAISE EXCEPTION 'Network dispatch broker requires its dedicated direct login'
            USING ERRCODE = '42501';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_isoformat_utc_v1(value timestamptz)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = pg_catalog
AS $$
    SELECT to_char(value AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS')
        || CASE
             WHEN extract(microseconds FROM value)::bigint % 1000000 = 0 THEN ''
             ELSE '.' || to_char(value AT TIME ZONE 'UTC', 'US')
           END
        || '+00:00'
$$;

CREATE OR REPLACE FUNCTION public.growth_assert_live_shadow_broker_request_hash_v1(
    expected_rpc_fqn text,
    expected_request_hash text,
    request_arguments jsonb
)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    calculated_request_hash text;
BEGIN
    IF expected_rpc_fqn NOT IN (
           'growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2',
           'growth_live_shadow_broker_v2.growth_broker_issue_network_dispatch_envelope_v2',
           'growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2'
       )
       OR expected_request_hash !~ '^sha256:[0-9a-f]{64}$'
       OR request_arguments IS NULL
       OR jsonb_typeof(request_arguments) <> 'object' THEN
        RAISE EXCEPTION 'LIVE Shadow Broker request proof is invalid'
            USING ERRCODE = '28000';
    END IF;
    calculated_request_hash := public.growth_canonical_sha256(jsonb_build_object(
        'arguments', request_arguments,
        'rpc_fqn', expected_rpc_fqn,
        'schema_version', 'showra.growth.live-shadow-broker-request.v1'
    ));
    IF calculated_request_hash <> expected_request_hash THEN
        RAISE EXCEPTION 'LIVE Shadow Broker request proof does not match arguments'
            USING ERRCODE = '28000';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_jsonb_text_list_valid_v1(
    value jsonb,
    allow_empty boolean
)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = pg_catalog
AS $$
    SELECT jsonb_typeof(value) = 'array'
       AND (allow_empty OR jsonb_array_length(value) > 0)
       AND NOT EXISTS (
            SELECT 1
              FROM jsonb_array_elements(value) AS element(item)
             WHERE jsonb_typeof(element.item) <> 'string'
                OR btrim(element.item #>> '{}') = ''
       )
$$;

CREATE OR REPLACE FUNCTION public.growth_build_network_dispatch_authorization_document_v2(
    authorization_id uuid,
    authorization_ref text,
    authorization_jti uuid,
    expected_organization_id uuid,
    expected_operation_key text,
    expected_search_attempt_id uuid,
    expected_execution_grant_id uuid,
    expected_dispatch_intent_audit_id uuid,
    expected_provider_binding_id uuid,
    expected_provider_admission_id uuid,
    expected_signer_key_id text,
    expected_signer_key_version text,
    expected_signing_epoch bigint,
    expected_temporal_namespace text,
    expected_temporal_workflow_id text,
    expected_temporal_workflow_run_id text,
    expected_temporal_activity_id text,
    expected_temporal_activity_attempt integer,
    expected_temporal_scheduled_at timestamptz,
    expected_dispatch_nonce text,
    expected_network_worker_identity text,
    expected_lease_revocation_epoch bigint,
    expected_issued_at timestamptz,
    expected_expires_at timestamptz
)
RETURNS jsonb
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
BEGIN
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt
     WHERE id = expected_search_attempt_id;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant
     WHERE id = expected_execution_grant_id;
    SELECT * INTO STRICT intent_row
      FROM public.market_research_liveshadowtenantscopeaudit
     WHERE id = expected_dispatch_intent_audit_id;
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = intent_row.lease_id;
    SELECT * INTO STRICT admission_row
      FROM public.market_research_searchprovideradmission
     WHERE id = expected_provider_admission_id;
    SELECT * INTO STRICT binding_row
      FROM public.market_research_searchproviderbinding
     WHERE id = expected_provider_binding_id;
    SELECT * INTO STRICT run_row
      FROM public.market_research_searchrun
     WHERE id = attempt_row.search_run_id;

    RETURN jsonb_build_object(
        'authorization_id', authorization_id::text,
        'authorization_ref', authorization_ref,
        'dispatch_intent_audit_id', intent_row.id::text,
        'dispatch_intent_consumed_at',
            public.growth_isoformat_utc_v1(intent_row.consumed_at),
        'dispatch_lease_id', lease_row.id::text,
        'dispatch_nonce', expected_dispatch_nonce,
        'execution_grant_hash', grant_row.capability_hash,
        'execution_grant_id', grant_row.id::text,
        'execution_request_hash', attempt_row.execution_request_hash,
        'expires_at', public.growth_isoformat_utc_v1(expected_expires_at),
        'initial_status', 'CLAIMED',
        'issued_at', public.growth_isoformat_utc_v1(expected_issued_at),
        'jti', authorization_jti::text,
        'lease_revocation_epoch', expected_lease_revocation_epoch,
        'network_policy_hash', binding_row.network_policy_hash,
        'network_worker_identity', expected_network_worker_identity,
        'operation_key', expected_operation_key,
        'organization_id', expected_organization_id::text,
        'provider_admission_hash', admission_row.admission_hash,
        'provider_admission_id', admission_row.id::text,
        'provider_binding_fingerprint', admission_row.binding_fingerprint,
        'provider_binding_id', binding_row.id::text,
        'provider_capability_hash', binding_row.capability_hash,
        'provider_id', binding_row.provider_id,
        'provider_registry_hash', binding_row.registry_snapshot_hash,
        'provider_version', binding_row.provider_version,
        'query_hash', attempt_row.query_hash,
        'request_nonce', attempt_row.request_nonce,
        'round_ordinal', run_row.round_number,
        'schema_version', 'showra.growth.network-dispatch-authorization.v2',
        'search_attempt_id', attempt_row.id::text,
        'search_run_id', run_row.id::text,
        'signer_key_id', expected_signer_key_id,
        'signer_key_version', expected_signer_key_version,
        'signing_epoch', expected_signing_epoch,
        'source_policy_hash', binding_row.source_policy_hash,
        'source_policy_set_hash', binding_row.source_policy_set_hash,
        'study_id', run_row.study_id::text,
        'temporal_activity_attempt', expected_temporal_activity_attempt,
        'temporal_activity_id', expected_temporal_activity_id,
        'temporal_namespace', expected_temporal_namespace,
        'temporal_scheduled_at',
            public.growth_isoformat_utc_v1(expected_temporal_scheduled_at),
        'temporal_workflow_id', expected_temporal_workflow_id,
        'temporal_workflow_run_id', expected_temporal_workflow_run_id
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_build_network_dispatch_binding_document_v2(
    binding_id uuid,
    binding_ref text,
    expected_authorization_id uuid,
    expected_capability_token_sha256 text,
    expected_request_object_ref text,
    expected_request_object_hash text,
    expected_request_plaintext_hash text,
    expected_request_lineage_hash text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    auth_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
BEGIN
    SELECT * INTO STRICT auth_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE id = expected_authorization_id;
    RETURN jsonb_build_object(
        'authorization_hash', auth_row.authorization_hash,
        'authorization_id', auth_row.id::text,
        'authorization_ref', auth_row.authorization_ref,
        'binding_id', binding_id::text,
        'binding_ref', binding_ref,
        'capability_token_sha256', expected_capability_token_sha256,
        'expires_at', public.growth_isoformat_utc_v1(auth_row.expires_at),
        'initial_status', 'ISSUED',
        'issued_at', public.growth_isoformat_utc_v1(auth_row.issued_at),
        'jti', auth_row.jti::text,
        'network_worker_identity', auth_row.network_worker_identity,
        'request_lineage_hash', expected_request_lineage_hash,
        'request_object_hash', expected_request_object_hash,
        'request_object_ref', expected_request_object_ref,
        'request_plaintext_hash', expected_request_plaintext_hash,
        'schema_version', 'showra.growth.network-dispatch-envelope-binding.v2',
        'signer_key_id', auth_row.signer_key_id,
        'signer_key_version', auth_row.signer_key_version,
        'signing_epoch', auth_row.signing_epoch
    );
END;
$$;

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
        AND intent.execution_mode = 'LIVE' AND NOT intent.simulation
        AND intent.operation_phase = 'ATTEMPT_DISPATCH'
        AND intent.operation_ref = attempt.operation_key
        AND lease.execution_mode = 'LIVE' AND NOT lease.simulation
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

CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2(
    expected_organization_id uuid,
    expected_operation_key text,
    expected_ledger_worker_identity text,
    expected_signer_key_id text,
    expected_signer_key_version text,
    expected_signing_epoch bigint,
    expected_network_worker_identity text,
    expected_temporal_namespace text,
    expected_temporal_workflow_id text,
    expected_temporal_workflow_run_id text,
    expected_temporal_activity_id text,
    expected_temporal_activity_attempt integer,
    expected_temporal_scheduled_at timestamptz,
    ttl_seconds integer,
    expected_attestation_installation_id uuid,
    expected_attestation_key_id text,
    expected_attestation_key_epoch bigint,
    expected_attestation_key_version text,
    expected_attestation_challenge text,
    expected_attestation_request_hash text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $$
DECLARE
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    admission_row public.market_research_searchprovideradmission%ROWTYPE;
    run_row public.market_research_searchrun%ROWTYPE;
    study_row public.market_research_liveshadowstudy%ROWTYPE;
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    intent_row public.market_research_liveshadowtenantscopeaudit%ROWTYPE;
    existing_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
    authorization_id uuid;
    authorization_jti uuid;
    authorization_ref text;
    dispatch_nonce text;
    issued_at timestamptz;
    expires_at timestamptz;
    authorization_document jsonb;
    authorization_hash text;
    inserted_row public.market_research_searchnetworkdispatchauthorization%ROWTYPE;
BEGIN
    PERFORM public.growth_assert_network_dispatch_broker_session_v2();
    PERFORM public.growth_assert_live_shadow_broker_request_hash_v1(
        'growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2',
        expected_attestation_request_hash,
        jsonb_build_object(
            'organization_id', expected_organization_id::text,
            'operation_key', expected_operation_key,
            'ledger_worker_identity', expected_ledger_worker_identity,
            'signer_key_id', expected_signer_key_id,
            'signer_key_version', expected_signer_key_version,
            'signing_epoch', expected_signing_epoch,
            'network_worker_identity', expected_network_worker_identity,
            'temporal_namespace', expected_temporal_namespace,
            'temporal_workflow_id', expected_temporal_workflow_id,
            'temporal_workflow_run_id', expected_temporal_workflow_run_id,
            'temporal_activity_id', expected_temporal_activity_id,
            'temporal_activity_attempt', expected_temporal_activity_attempt,
            'temporal_scheduled_at',
                public.growth_isoformat_utc_v1(expected_temporal_scheduled_at),
            'ttl_seconds', ttl_seconds
        )
    );
    IF expected_operation_key !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_ledger_worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_signer_key_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_signer_key_version !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_network_worker_identity !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_temporal_namespace !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_temporal_workflow_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_temporal_workflow_run_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_temporal_activity_id !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
       OR expected_signing_epoch < 1
       OR expected_temporal_activity_attempt < 1
       OR ttl_seconds < 5 OR ttl_seconds > 60 THEN
        RAISE EXCEPTION 'Invalid network dispatch claim arguments'
            USING ERRCODE = '22023';
    END IF;

    PERFORM public.growth_lock_network_dispatch_authority_graph_v2(
        expected_organization_id, expected_operation_key, NULL
    );
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt
     WHERE organization_id = expected_organization_id
       AND operation_key = expected_operation_key;
    SELECT * INTO STRICT grant_row
      FROM public.market_research_searchexecutiongrant
     WHERE search_attempt_id = attempt_row.id;
    SELECT * INTO STRICT admission_row
      FROM public.market_research_searchprovideradmission
     WHERE id = attempt_row.provider_admission_id;
    SELECT * INTO STRICT run_row
      FROM public.market_research_searchrun WHERE id = attempt_row.search_run_id;
    SELECT * INTO STRICT study_row
      FROM public.market_research_liveshadowstudy WHERE id = run_row.study_id;
    SELECT * INTO STRICT intent_row
      FROM public.market_research_liveshadowtenantscopeaudit
     WHERE organization_id = expected_organization_id
       AND search_attempt_id = attempt_row.id
       AND operation_ref = expected_operation_key
       AND operation_phase = 'ATTEMPT_DISPATCH';
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease WHERE id = intent_row.lease_id;
    IF intent_row.worker_identity <> expected_ledger_worker_identity THEN
        RAISE EXCEPTION 'Network dispatch claim lineage mismatch'
            USING ERRCODE = '23514';
    END IF;

    SELECT * INTO existing_row
      FROM public.market_research_searchnetworkdispatchauthorization
     WHERE organization_id = expected_organization_id
       AND operation_key = expected_operation_key
     FOR UPDATE;
    IF FOUND THEN
        IF existing_row.search_attempt_id <> attempt_row.id
           OR existing_row.execution_grant_id <> grant_row.id
           OR existing_row.dispatch_intent_audit_id <> intent_row.id
           OR existing_row.provider_binding_id <> run_row.provider_binding_id
           OR existing_row.provider_admission_id <> admission_row.id
           OR existing_row.signer_key_id <> expected_signer_key_id
           OR existing_row.signer_key_version <> expected_signer_key_version
           OR existing_row.signing_epoch <> expected_signing_epoch
           OR existing_row.network_worker_identity <> expected_network_worker_identity
           OR existing_row.temporal_namespace <> expected_temporal_namespace
           OR existing_row.temporal_workflow_id <> expected_temporal_workflow_id
           OR existing_row.temporal_workflow_run_id <> expected_temporal_workflow_run_id
           OR existing_row.temporal_activity_id <> expected_temporal_activity_id
           OR expected_temporal_activity_attempt < existing_row.temporal_activity_attempt
           OR existing_row.temporal_scheduled_at IS DISTINCT FROM expected_temporal_scheduled_at
           OR existing_row.lease_revocation_epoch <> lease_row.revocation_epoch
           OR existing_row.authorization_document IS DISTINCT FROM
              public.growth_build_network_dispatch_authorization_document_v2(
                  existing_row.id, existing_row.authorization_ref, existing_row.jti,
                  existing_row.organization_id, existing_row.operation_key,
                  existing_row.search_attempt_id, existing_row.execution_grant_id,
                  existing_row.dispatch_intent_audit_id, existing_row.provider_binding_id,
                  existing_row.provider_admission_id, existing_row.signer_key_id,
                  existing_row.signer_key_version, existing_row.signing_epoch,
                  existing_row.temporal_namespace, existing_row.temporal_workflow_id,
                  existing_row.temporal_workflow_run_id, existing_row.temporal_activity_id,
                  existing_row.temporal_activity_attempt,
                  existing_row.temporal_scheduled_at, existing_row.dispatch_nonce,
                  existing_row.network_worker_identity, existing_row.lease_revocation_epoch,
                  existing_row.issued_at, existing_row.expires_at
              )
           OR existing_row.authorization_hash <> public.growth_canonical_sha256(
                  existing_row.authorization_document
              ) THEN
            RAISE EXCEPTION 'Network dispatch claim idempotency conflict'
                USING ERRCODE = '23514';
        END IF;
        RETURN public.growth_build_live_shadow_broker_attested_response_v1(
            '{BROKER_SCHEMA}.growth_broker_claim_network_dispatch_v2',
            expected_attestation_installation_id,
            expected_attestation_key_id,
            expected_attestation_key_epoch,
            expected_attestation_key_version,
            expected_attestation_challenge,
            expected_attestation_request_hash,
            jsonb_build_object(
                'state', 'ALREADY_CLAIMED',
                'authorization', existing_row.authorization_document
                    || jsonb_build_object(
                        'authorization_hash', existing_row.authorization_hash
                    )
            )
        );
    END IF;

    issued_at := public.growth_live_shadow_monotonic_now();
    PERFORM public.growth_assert_network_dispatch_authority_fresh_v2(
        expected_organization_id, expected_operation_key, issued_at
    );
    IF expected_temporal_scheduled_at > issued_at THEN
        RAISE EXCEPTION 'Network dispatch claim lineage mismatch'
            USING ERRCODE = '23514';
    END IF;
    expires_at := least(
        issued_at + make_interval(secs => ttl_seconds),
        lease_row.expires_at,
        attempt_row.reservation_expires_at,
        grant_row.expires_at,
        admission_row.expires_at,
        study_row.expires_at
    );
    IF expires_at - issued_at < interval '5 seconds' THEN
        RAISE EXCEPTION 'Network dispatch authorization window unavailable'
            USING ERRCODE = '57014';
    END IF;
    authorization_id := gen_random_uuid();
    authorization_jti := gen_random_uuid();
    authorization_ref := format(
        'network-dispatch-auth:%s:epoch:%s', authorization_id, expected_signing_epoch
    );
    dispatch_nonce := 'sha256:' || encode(
        public.digest(
            gen_random_uuid()::text || ':' || authorization_id::text, 'sha256'
        ),
        'hex'
    );
    authorization_document := public.growth_build_network_dispatch_authorization_document_v2(
        authorization_id, authorization_ref, authorization_jti,
        expected_organization_id, expected_operation_key, attempt_row.id, grant_row.id,
        intent_row.id, run_row.provider_binding_id, admission_row.id,
        expected_signer_key_id, expected_signer_key_version, expected_signing_epoch,
        expected_temporal_namespace, expected_temporal_workflow_id,
        expected_temporal_workflow_run_id, expected_temporal_activity_id,
        expected_temporal_activity_attempt, expected_temporal_scheduled_at,
        dispatch_nonce, expected_network_worker_identity, lease_row.revocation_epoch,
        issued_at, expires_at
    );
    authorization_hash := public.growth_canonical_sha256(authorization_document);
    INSERT INTO public.market_research_searchnetworkdispatchauthorization (
        id, created_at, updated_at, execution_mode, simulation, correlation_id,
        organization_id, search_attempt_id, execution_grant_id,
        dispatch_intent_audit_id, provider_binding_id, provider_admission_id,
        operation_key, authorization_ref, jti, authorization_document,
        authorization_hash, signer_key_id, signer_key_version, signing_epoch,
        temporal_namespace, temporal_workflow_id, temporal_workflow_run_id,
        temporal_activity_id, temporal_activity_attempt, temporal_scheduled_at,
        dispatch_nonce, network_worker_identity, lease_revocation_epoch,
        issued_at, expires_at, customer_side_effects
    ) VALUES (
        authorization_id, issued_at, issued_at, 'LIVE', false, attempt_row.correlation_id,
        expected_organization_id, attempt_row.id, grant_row.id, intent_row.id,
        run_row.provider_binding_id, admission_row.id, expected_operation_key,
        authorization_ref, authorization_jti, authorization_document,
        authorization_hash, expected_signer_key_id, expected_signer_key_version,
        expected_signing_epoch, expected_temporal_namespace, expected_temporal_workflow_id,
        expected_temporal_workflow_run_id, expected_temporal_activity_id,
        expected_temporal_activity_attempt, expected_temporal_scheduled_at,
        dispatch_nonce, expected_network_worker_identity, lease_row.revocation_epoch,
        issued_at, expires_at, false
    ) RETURNING * INTO STRICT inserted_row;
    RETURN public.growth_build_live_shadow_broker_attested_response_v1(
        '{BROKER_SCHEMA}.growth_broker_claim_network_dispatch_v2',
        expected_attestation_installation_id,
        expected_attestation_key_id,
        expected_attestation_key_epoch,
        expected_attestation_key_version,
        expected_attestation_challenge,
        expected_attestation_request_hash,
        jsonb_build_object(
            'state', 'CLAIMED',
            'authorization', inserted_row.authorization_document
                || jsonb_build_object(
                    'authorization_hash', inserted_row.authorization_hash
                )
        )
    );
END;
$$;
"""


SCOPE_COMPLETION_SQL = rf"""
CREATE OR REPLACE FUNCTION public.growth_validate_exact_scope_completion_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
SET row_security = off
AS $$
DECLARE
    lease_row public.market_research_liveshadowtenantaccesslease%ROWTYPE;
    attempt_row public.market_research_searchattempt%ROWTYPE;
    grant_row public.market_research_searchexecutiongrant%ROWTYPE;
    logical_now_value timestamptz;
BEGIN
    SELECT * INTO STRICT lease_row
      FROM public.market_research_liveshadowtenantaccesslease
     WHERE id = NEW.lease_id;
    SELECT * INTO STRICT attempt_row
      FROM public.market_research_searchattempt
     WHERE id = NEW.search_attempt_id
       AND organization_id = NEW.organization_id
       AND search_run_id = NEW.search_run_id
       AND operation_key = NEW.operation_ref;
    SELECT * INTO grant_row
      FROM public.market_research_searchexecutiongrant
     WHERE search_attempt_id = attempt_row.id
       AND organization_id = NEW.organization_id;
    logical_now_value := public.growth_live_shadow_monotonic_now();

    IF lease_row.expires_at <= logical_now_value
       OR EXISTS (
            SELECT 1
              FROM public.market_research_liveshadowtenantaccessrevocation AS revoked
             WHERE revoked.lease_id = lease_row.id
               AND revoked.revocation_epoch >= lease_row.revocation_epoch
               AND revoked.revoked_at <= logical_now_value
       ) THEN
        RAISE EXCEPTION 'Exact operation scope expired or was revoked before commit'
            USING ERRCODE = '42501';
    END IF;

    IF NEW.operation_phase = '{ATTEMPT_DISPATCH}' THEN
        IF attempt_row.status <> 'RESERVED'
           OR attempt_row.network_started_at IS NOT NULL
           OR grant_row.id IS NULL
           OR grant_row.status <> 'ISSUED'
           OR grant_row.consumed_at IS NOT NULL
           OR grant_row.consumed_by_worker <> ''
           OR EXISTS (
                SELECT 1
                  FROM public.market_research_searchnetworkdispatchauthorization AS authority
                 WHERE authority.search_attempt_id = attempt_row.id
           ) THEN
            RAISE EXCEPTION 'ATTEMPT_DISPATCH scope did not commit an immutable intent'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.operation_phase = '{ATTEMPT_FAILURE_SETTLE}' THEN
        IF attempt_row.status NOT IN (
                'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
           )
           OR attempt_row.completed_at IS NULL
           OR attempt_row.ledger_completed_at IS NULL
           OR attempt_row.completed_at IS DISTINCT FROM attempt_row.ledger_completed_at
           OR attempt_row.charged_cost_micros <> attempt_row.reserved_cost_micros
           OR grant_row.id IS NULL
           OR grant_row.status <> 'CONSUMED' THEN
            RAISE EXCEPTION 'ATTEMPT_FAILURE_SETTLE scope did not commit exact terminal state'
                USING ERRCODE = '23514';
        END IF;
    ELSIF NEW.operation_phase = '{ATTEMPT_RESULT_INGEST}' THEN
        RAISE EXCEPTION 'ATTEMPT_RESULT_INGEST is disabled; use exact commit'
            USING ERRCODE = '42501';
    ELSIF NEW.operation_phase = '{ATTEMPT_RECONCILE}' THEN
        -- Read-only recovery after a lost commit response. RLS grants no DML
        -- for this phase; consuming and committing the audit is sufficient.
        NULL;
    ELSIF NEW.operation_phase = '{ROUND_FINALIZE}' THEN
        IF attempt_row.status NOT IN (
                'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL',
                'AMBIGUOUS', 'CANCELLED'
           )
           OR attempt_row.ledger_completed_at IS NULL THEN
            RAISE EXCEPTION 'ROUND_FINALIZE read scope lacks a terminal anchor attempt'
                USING ERRCODE = '23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'Unknown exact operation phase at commit'
            USING ERRCODE = '42501';
    END IF;
    RETURN NULL;
END;
$$;
"""


def _parent_allowed(kind: str, id_sql: str, phases_sql: str = READ_PHASES_SQL) -> str:
    return (
        "public.growth_live_shadow_operation_resource_allowed("
        f"'{kind}', organization_id, {id_sql}, {phases_sql})"
    )


def _global_allowed(kind: str, id_sql: str, phases_sql: str = READ_PHASES_SQL) -> str:
    return (
        "public.growth_live_shadow_operation_resource_allowed("
        f"'{kind}', public.growth_live_shadow_organization_id(), "
        f"{id_sql}, {phases_sql})"
    )


SELECT_CONDITIONS = {
    "market_research_searchproviderbinding": _parent_allowed("PROVIDER_BINDING", "id"),
    "market_research_liveshadowstudy": _parent_allowed("STUDY", "id"),
    "market_research_searchrun": _parent_allowed("SEARCH_RUN", "id"),
    "market_research_searchattempt": _parent_allowed("RUN_ATTEMPT", "id"),
    "market_research_searchprovideradmission": _parent_allowed("PROVIDER_ADMISSION", "id"),
    "market_research_searchexecutiongrant": _parent_allowed("SEARCH_ATTEMPT", "search_attempt_id"),
    "market_research_searchpagereceipt": _parent_allowed("RUN_ATTEMPT", "search_attempt_id"),
    "market_research_searchcandidateobservation": _parent_allowed(
        "PAGE_RECEIPT", "page_receipt_id"
    ),
    "market_research_sourceevidencesnapshot": _parent_allowed(
        "CANDIDATE", "candidate_observation_id"
    ),
    "market_research_legalentityidentity": _parent_allowed(
        "SOURCE_EVIDENCE", "verification_evidence_id"
    ),
    "market_research_legalentityalias": (
        _parent_allowed("LEGAL_ENTITY", "legal_entity_id")
        + " AND "
        + _parent_allowed("SOURCE_EVIDENCE", "source_evidence_id")
    ),
    "market_research_buyersignalobservation": (
        _parent_allowed("CANDIDATE", "candidate_observation_id")
        + " AND "
        + _parent_allowed("SOURCE_EVIDENCE", "source_evidence_id")
        + " AND "
        + _parent_allowed("LEGAL_ENTITY", "legal_entity_id")
    ),
    "market_research_shadowqualificationdecision": (
        _parent_allowed("SEARCH_RUN", "search_run_id")
        + " AND "
        + _parent_allowed("LEGAL_ENTITY", "legal_entity_id")
        + " AND (buyer_signal_id IS NULL OR "
        + _parent_allowed("BUYER_SIGNAL", "buyer_signal_id")
        + ")"
    ),
    "market_research_liveshadowstrategydecision": (
        _parent_allowed("STUDY", "study_id")
        + " AND "
        + _parent_allowed("SEARCH_RUN", "search_run_id")
    ),
    "market_research_qualificationevidencelink": (
        _parent_allowed("QUALIFICATION_DECISION", "decision_id")
        + " AND "
        + _parent_allowed("SOURCE_EVIDENCE", "evidence_snapshot_id")
    ),
    GLOBAL_QUOTA_TABLE: _global_allowed("QUOTA_WINDOW", "id"),
}

FAILURE_SETTLE_PHASES_SQL = f"ARRAY['{ATTEMPT_FAILURE_SETTLE}']::text[]"
DISPATCH_PHASES_SQL = f"ARRAY['{ATTEMPT_DISPATCH}']::text[]"
FINALIZE_PHASES_SQL = f"ARRAY['{ROUND_FINALIZE}']::text[]"

# RESULT_INGEST deliberately has no policy until a DB-verifiable transfer
# receipt is bound to this exact SearchAttempt. ROUND_FINALIZE is also read-only
# until a trusted deterministic finalizer computes the action from full-run DB
# state. Raw Ledger DML cannot manufacture either result or strategy records.
INSERT_CONDITIONS: dict[str, str] = {}

UPDATE_CONDITIONS = {
    "market_research_liveshadowstudy": _parent_allowed("STUDY", "id", FAILURE_SETTLE_PHASES_SQL),
    "market_research_searchattempt": _parent_allowed(
        "SEARCH_ATTEMPT",
        "id",
        FAILURE_SETTLE_PHASES_SQL,
    ),
    GLOBAL_QUOTA_TABLE: _global_allowed("QUOTA_WINDOW", "id", FAILURE_SETTLE_PHASES_SQL),
}


def _exact_legacy_functions() -> tuple[str, str]:
    legacy = import_module("market_research.migrations.0011_live_shadow_tenant_capability_scope")
    lock_sql = legacy.LOCK_ASSOCIATIONS_SCOPE_SQL.replace(
        "    v_study_id uuid;\nBEGIN\n",
        "    v_study_id uuid;\n"
        "    role_setting text;\n"
        "    invoker_role text;\n"
        "BEGIN\n"
        "    role_setting := current_setting('role', true);\n"
        "    invoker_role := CASE\n"
        "        WHEN role_setting IS NULL OR role_setting IN ('', 'none')\n"
        "        THEN SESSION_USER::text\n"
        "        ELSE role_setting\n"
        "    END;\n",
    ).replace(
        "IF expected_organization_id IS DISTINCT FROM\n"
        "       public.growth_live_shadow_organization_id()\n"
        "       AND SESSION_USER <> CURRENT_USER THEN",
        f"IF invoker_role = '{LEDGER_ROLE}' AND (\n"
        "       NOT public.growth_live_shadow_operation_resource_allowed(\n"
        "           'SEARCH_RUN', expected_organization_id, expected_search_run_id,\n"
        f"           {READ_PHASES_SQL}\n"
        "       )\n"
        "       OR NOT public.growth_live_shadow_operation_resource_allowed(\n"
        "           'PROVIDER_ADMISSION', expected_organization_id,\n"
        f"           expected_provider_admission_id, {READ_PHASES_SQL}\n"
        "       )\n"
        "   ) THEN",
    )
    assessment_sql = legacy.ASSESSMENT_GATE_SCOPE_SQL.replace(
        "expected_organization_id\n"
        "                    = public.growth_live_shadow_organization_id()\n"
        "                OR SESSION_USER = CURRENT_USER",
        "public.growth_live_shadow_operation_resource_allowed(\n"
        "                    'ASSESSMENT', expected_organization_id,\n"
        f"                    expected_assessment_id, {READ_PHASES_SQL}\n"
        "                )\n"
        "                OR (\n"
        "                    (current_setting('role', true) IS NULL\n"
        "                     OR current_setting('role', true) IN ('', 'none'))\n"
        f"                    AND SESSION_USER::text <> '{LEDGER_ROLE}'\n"
        "                )",
    ).replace("LANGUAGE sql\nSTABLE", "LANGUAGE sql\nVOLATILE", 1)
    if "SESSION_USER = CURRENT_USER" in lock_sql or "SESSION_USER = CURRENT_USER" in assessment_sql:
        raise RuntimeError("Legacy SECURITY DEFINER identity bypass survived exact fencing")
    return lock_sql, assessment_sql


def _drop_market_policies(cursor, quote, table: str) -> None:
    for policy in (
        "growth_market_research_live",
        "growth_live_shadow_ledger_select",
        "growth_live_shadow_ledger_insert",
        "growth_live_shadow_ledger_update",
        "growth_live_shadow_quota_select",
        "growth_live_shadow_quota_insert",
        "growth_live_shadow_quota_update",
    ):
        cursor.execute(f"DROP POLICY IF EXISTS {quote(policy)} ON {quote(table)}")


def _public_schema_acl_document_sql() -> str:
    return (
        "SELECT coalesce(jsonb_agg(jsonb_build_object("
        "  'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'),"
        "  'privilege_type', acl.privilege_type,"
        "  'is_grantable', acl.is_grantable"
        ") ORDER BY coalesce(grantee_role.rolname::text, 'PUBLIC'), "
        "acl.privilege_type, acl.is_grantable), '[]'::jsonb) "
        "FROM pg_catalog.pg_namespace AS namespace "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
        "  namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
        ")) AS acl "
        "LEFT JOIN pg_catalog.pg_roles AS grantee_role ON grantee_role.oid = acl.grantee "
        "WHERE namespace.nspname = 'public'"
    )


def _reject_duplicate_json_keys(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError(f"duplicate JSON key: {key}")
        document[key] = value
    return document


def _decode_acl_document(
    value,
    *,
    label: str,
    required_keys: frozenset[str],
    allowed_privileges: frozenset[str],
) -> list[dict[str, object]]:
    if isinstance(value, str):
        try:
            value = json.loads(value, object_pairs_hook=_reject_duplicate_json_keys)
        except (ValueError, RecursionError) as exc:
            raise RuntimeError(f"{label} is not valid JSON") from exc
    if not isinstance(value, list) or not value:
        raise RuntimeError(f"{label} must be a non-empty JSON array")

    identities: set[tuple[object, ...]] = set()
    key_order = tuple(sorted(required_keys))
    for acl in value:
        if not isinstance(acl, dict) or set(acl) != required_keys:
            raise RuntimeError(f"{label} contains an invalid ACL entry shape")
        for field in required_keys - {"is_grantable"}:
            if not isinstance(acl[field], str) or not acl[field]:
                raise RuntimeError(f"{label} contains an invalid {field}")
        if type(acl["is_grantable"]) is not bool:
            raise RuntimeError(f"{label} contains an invalid is_grantable")
        if acl["privilege_type"] not in allowed_privileges:
            raise RuntimeError(f"{label} contains an unexpected privilege type")
        identity = tuple(acl[key] for key in key_order)
        if identity in identities:
            raise RuntimeError(f"{label} contains a duplicate ACL entry")
        identities.add(identity)
    return value


def _decode_schema_acl_document(value, *, label: str) -> list[dict[str, object]]:
    return _decode_acl_document(
        value,
        label=label,
        required_keys=frozenset({"grantee", "privilege_type", "is_grantable"}),
        allowed_privileges=frozenset({"USAGE", "CREATE"}),
    )


def _decode_routine_acl_document(value, *, label: str) -> list[dict[str, object]]:
    return _decode_acl_document(
        value,
        label=label,
        required_keys=frozenset({"grantor", "grantee", "privilege_type", "is_grantable"}),
        allowed_privileges=frozenset({"EXECUTE"}),
    )


def _restore_public_schema_acl(cursor, quote) -> None:
    cursor.execute(
        f"SELECT owner_name, acl_document, public_usage, public_usage_grantable, "
        f"public_create, public_create_grantable "
        f"FROM {PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE} WHERE singleton"
    )
    baseline = cursor.fetchone()
    if baseline is None:
        raise RuntimeError("0012 public schema ACL baseline snapshot is missing")
    (
        owner_name,
        baseline_acl_document,
        public_usage,
        public_usage_grantable,
        public_create,
        public_create_grantable,
    ) = baseline
    baseline_acl_document = _decode_schema_acl_document(
        baseline_acl_document,
        label="0012 public schema ACL baseline",
    )
    cursor.execute(
        "SELECT owner_role.rolname::name "
        "FROM pg_catalog.pg_namespace AS namespace "
        "JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = namespace.nspowner "
        "WHERE namespace.nspname = 'public'"
    )
    if cursor.fetchone()[0] != owner_name:
        raise RuntimeError("public schema owner drifted while exact fence was installed")
    cursor.execute("REVOKE ALL PRIVILEGES ON SCHEMA public FROM PUBLIC")
    for privilege, allowed, grantable in (
        ("USAGE", public_usage, public_usage_grantable),
        ("CREATE", public_create, public_create_grantable),
    ):
        if allowed:
            grant_option = " WITH GRANT OPTION" if grantable else ""
            cursor.execute(f"GRANT {privilege} ON SCHEMA public TO PUBLIC{grant_option}")
    cursor.execute(_public_schema_acl_document_sql())
    current = cursor.fetchone()
    if (
        current is None
        or _decode_schema_acl_document(
            current[0],
            label="0012 restored public schema ACL",
        )
        != baseline_acl_document
    ):
        raise RuntimeError("public schema ACL did not reverse to its exact baseline")
    cursor.execute(f"DROP TABLE {PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE}")


def _default_routine_acl_contract(cursor):
    cursor.execute(
        "WITH owner_role AS ("
        "  SELECT oid, rolname FROM pg_catalog.pg_roles WHERE rolname = current_user"
        "), baseline AS ("
        "  SELECT owner_role.oid AS owner_oid, owner_role.rolname AS owner_name, "
        "         defaults.oid IS NOT NULL AS row_existed, "
        "         coalesce(defaults.defaclacl, "
        "                  pg_catalog.acldefault('f', owner_role.oid)) AS acl "
        "  FROM owner_role "
        "  LEFT JOIN pg_catalog.pg_default_acl AS defaults "
        "    ON defaults.defaclrole = owner_role.oid "
        "   AND defaults.defaclnamespace = 0 "
        "   AND defaults.defaclobjtype = 'f'"
        ") SELECT baseline.owner_name, baseline.row_existed, "
        "coalesce(jsonb_agg(jsonb_build_object("
        "  'grantor', grantor_role.rolname::text, "
        "  'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'), "
        "  'privilege_type', acl.privilege_type, "
        "  'is_grantable', acl.is_grantable"
        ") ORDER BY grantor_role.rolname, "
        "coalesce(grantee_role.rolname::text, 'PUBLIC'), "
        "acl.privilege_type, acl.is_grantable), '[]'::jsonb) "
        "FROM baseline "
        "CROSS JOIN LATERAL pg_catalog.aclexplode(baseline.acl) AS acl "
        "JOIN pg_catalog.pg_roles AS grantor_role ON grantor_role.oid = acl.grantor "
        "LEFT JOIN pg_catalog.pg_roles AS grantee_role ON grantee_role.oid = acl.grantee "
        "GROUP BY baseline.owner_name, baseline.row_existed"
    )
    contract = cursor.fetchone()
    if contract is None:
        return None
    owner_name, row_existed, acl_document = contract
    if not isinstance(owner_name, str) or not owner_name or type(row_existed) is not bool:
        raise RuntimeError("0012 routine default ACL identity is malformed")
    return (
        owner_name,
        row_existed,
        _decode_routine_acl_document(
            acl_document,
            label="0012 routine default ACL",
        ),
    )


def _assert_hardened_default_routine_acl(cursor) -> None:
    contract = _default_routine_acl_contract(cursor)
    if contract is None:
        raise RuntimeError("0012 could not read the migration owner's routine default ACL")
    _owner_name, _row_existed, acl_document = contract
    forbidden_grantees = {"PUBLIC", *APPROVED_DATABASE_LOGIN_ROLES}
    if any(
        acl["privilege_type"] == "EXECUTE" and acl["grantee"] in forbidden_grantees
        for acl in acl_document
    ):
        raise RuntimeError("0012 routine defaults can expose future broker-schema routines")


def _assert_default_routine_acl_restore_authority(cursor) -> None:
    contract = _default_routine_acl_contract(cursor)
    if contract is None:
        raise RuntimeError("0012 could not read the migration owner's routine default ACL")
    owner_name, _row_existed, acl_document = contract
    cursor.execute("SELECT current_user")
    if cursor.fetchone()[0] != owner_name or any(
        acl["grantor"] != owner_name
        or acl["privilege_type"] != "EXECUTE"
        or (acl["grantee"] == "PUBLIC" and acl["is_grantable"] is True)
        for acl in acl_document
    ):
        raise RuntimeError("0012 requires owner-restorable routine default ACLs")


def _restore_default_routine_acl(cursor, quote) -> None:
    cursor.execute(
        f"SELECT owner_name, row_existed, acl_document "
        f"FROM {DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE} WHERE singleton"
    )
    baseline = cursor.fetchone()
    if baseline is None:
        raise RuntimeError("0012 routine default ACL baseline snapshot is missing")
    owner_name, row_existed, baseline_acl_document = baseline
    baseline_acl_document = _decode_routine_acl_document(
        baseline_acl_document,
        label="0012 routine default ACL baseline",
    )
    cursor.execute("SELECT current_user")
    if cursor.fetchone()[0] != owner_name:
        raise RuntimeError("0012 routine default ACL owner drifted")
    current_contract = _default_routine_acl_contract(cursor)
    if current_contract is None:
        raise RuntimeError("0012 could not read the current routine default ACL")
    current_acl_document = current_contract[2]
    required_acl_keys = {"grantor", "grantee", "privilege_type", "is_grantable"}
    for acl in baseline_acl_document:
        if (
            not isinstance(acl, dict)
            or set(acl) != required_acl_keys
            or acl["grantor"] != owner_name
            or acl["privilege_type"] != "EXECUTE"
            or not isinstance(acl["is_grantable"], bool)
            or not isinstance(acl["grantee"], str)
            or not acl["grantee"]
            or (acl["grantee"] == "PUBLIC" and acl["is_grantable"])
        ):
            raise RuntimeError("0012 routine default ACL baseline is unsafe")
    current_grantees = {acl["grantee"] for acl in current_acl_document}
    baseline_grantees = {acl["grantee"] for acl in baseline_acl_document}
    named_grantees = (current_grantees | baseline_grantees) - {"PUBLIC"}
    if named_grantees:
        cursor.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
            [sorted(named_grantees)],
        )
        if {row[0] for row in cursor.fetchall()} != named_grantees:
            raise RuntimeError("0012 cannot restore routine defaults for a missing role")
    owner_sql = quote(owner_name)
    for grantee in sorted(current_grantees | baseline_grantees):
        grantee_sql = "PUBLIC" if grantee == "PUBLIC" else quote(grantee)
        cursor.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner_sql} "
            f"REVOKE ALL ON FUNCTIONS FROM {grantee_sql}"
        )
    for acl in baseline_acl_document:
        grantee = acl["grantee"]
        grantee_sql = "PUBLIC" if grantee == "PUBLIC" else quote(grantee)
        grant_option = " WITH GRANT OPTION" if acl["is_grantable"] else ""
        cursor.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner_sql} "
            f"GRANT EXECUTE ON FUNCTIONS TO {grantee_sql}{grant_option}"
        )
    if _default_routine_acl_contract(cursor) != (
        owner_name,
        row_existed,
        baseline_acl_document,
    ):
        raise RuntimeError("0012 routine default ACL did not reverse to its exact baseline")
    cursor.execute(f"DROP TABLE {DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE}")


def _assert_baseline_routine_snapshot(cursor) -> None:
    cursor.execute(
        "SELECT count(*), "
        "coalesce(bool_and(schema_name = 'public'), false), "
        "coalesce(bool_and(routine_kind = 'f'), false), "
        "coalesce(bool_and(owner_name = current_user), false), "
        "NOT EXISTS ("
        "  SELECT 1 FROM "
        f"  {ROUTINE_ACL_SNAPSHOT_TABLE} AS snapshot "
        "  CROSS JOIN LATERAL jsonb_array_elements(snapshot.acl_document) AS acl "
        "  WHERE acl ->> 'grantor' <> snapshot.owner_name::text "
        "     OR acl ->> 'privilege_type' <> 'EXECUTE' "
        "     OR (acl ->> 'grantee' = 'PUBLIC' "
        "         AND (acl ->> 'is_grantable')::boolean)"
        "), array_agg(target_signature ORDER BY target_signature) "
        f"FROM {ROUTINE_ACL_SNAPSHOT_TABLE}"
    )
    count, all_public, all_functions, owner_restorable, acl_restorable, signatures = (
        cursor.fetchone()
    )
    if (
        count != len(BASELINE_AFFECTED_ROUTINES)
        or not all_public
        or not all_functions
        or not owner_restorable
        or not acl_restorable
        or tuple(signatures or ()) != tuple(sorted(BASELINE_AFFECTED_ROUTINES))
    ):
        raise RuntimeError(
            "0012 could not snapshot every pre-existing routine it replaces or revokes"
        )


def _routine_contract(cursor, target_signature: str):
    cursor.execute(
        "SELECT namespace.nspname, procedure.proname, "
        "pg_catalog.pg_get_function_identity_arguments(procedure.oid), "
        "procedure.prokind::text, owner_role.rolname, "
        "(SELECT coalesce(jsonb_agg(jsonb_build_object("
        "  'grantor', grantor_role.rolname::text, "
        "  'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'), "
        "  'privilege_type', acl.privilege_type, "
        "  'is_grantable', acl.is_grantable"
        ") ORDER BY grantor_role.rolname, "
        "coalesce(grantee_role.rolname::text, 'PUBLIC'), "
        "acl.privilege_type, acl.is_grantable), '[]'::jsonb) "
        "FROM pg_catalog.aclexplode(coalesce("
        "  procedure.proacl, pg_catalog.acldefault('f', procedure.proowner)"
        ")) AS acl "
        "JOIN pg_catalog.pg_roles AS grantor_role ON grantor_role.oid = acl.grantor "
        "LEFT JOIN pg_catalog.pg_roles AS grantee_role ON grantee_role.oid = acl.grantee"
        ") "
        "FROM pg_catalog.pg_proc AS procedure "
        "JOIN pg_catalog.pg_namespace AS namespace "
        "  ON namespace.oid = procedure.pronamespace "
        "JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = procedure.proowner "
        "WHERE procedure.oid = pg_catalog.to_regprocedure(%s)",
        [target_signature],
    )
    contract = cursor.fetchone()
    if contract is None:
        return None
    return (
        *contract[:-1],
        _decode_routine_acl_document(
            contract[-1],
            label="0012 routine ACL contract for " + target_signature,
        ),
    )


def _restore_baseline_routine_acls(cursor, quote) -> None:
    cursor.execute("SELECT current_user")
    migration_owner = cursor.fetchone()[0]
    cursor.execute(
        "SELECT target_signature, schema_name, routine_name, identity_arguments, "
        "routine_kind, owner_name, acl_document "
        f"FROM {ROUTINE_ACL_SNAPSHOT_TABLE} ORDER BY target_signature"
    )
    snapshots = cursor.fetchall()
    if len(snapshots) != len(BASELINE_AFFECTED_ROUTINES):
        raise RuntimeError("0012 routine ACL baseline snapshot is incomplete")
    for (
        target_signature,
        schema_name,
        routine_name,
        identity_arguments,
        routine_kind,
        owner_name,
        baseline_acl_document,
    ) in snapshots:
        baseline_acl_document = _decode_routine_acl_document(
            baseline_acl_document,
            label="0012 routine ACL baseline for " + target_signature,
        )
        current_contract = _routine_contract(cursor, target_signature)
        if current_contract is None:
            raise RuntimeError("0012 downgrade did not recreate routine: " + target_signature)
        current_schema, current_name, current_arguments, current_kind, current_owner, _ = (
            current_contract
        )
        if (
            schema_name != current_schema
            or routine_name != current_name
            or identity_arguments != current_arguments
            or routine_kind != current_kind
            or owner_name != current_owner
            or routine_kind != "f"
            or owner_name != migration_owner
        ):
            raise RuntimeError(
                "0012 downgrade routine identity or owner drifted: " + target_signature
            )
        required_acl_keys = {"grantor", "grantee", "privilege_type", "is_grantable"}
        for acl in baseline_acl_document:
            if (
                not isinstance(acl, dict)
                or set(acl) != required_acl_keys
                or acl["grantor"] != owner_name
                or acl["privilege_type"] != "EXECUTE"
                or not isinstance(acl["is_grantable"], bool)
                or not isinstance(acl["grantee"], str)
                or not acl["grantee"]
                or (acl["grantee"] == "PUBLIC" and acl["is_grantable"])
            ):
                raise RuntimeError("0012 routine ACL baseline is unsafe: " + target_signature)

        cursor.execute(
            "SELECT DISTINCT coalesce(grantee_role.rolname::text, 'PUBLIC') "
            "FROM pg_catalog.pg_proc AS procedure "
            "CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
            "  procedure.proacl, pg_catalog.acldefault('f', procedure.proowner)"
            ")) AS acl "
            "LEFT JOIN pg_catalog.pg_roles AS grantee_role ON grantee_role.oid = acl.grantee "
            "WHERE procedure.oid = pg_catalog.to_regprocedure(%s)",
            [target_signature],
        )
        current_grantees = {row[0] for row in cursor.fetchall()}
        baseline_grantees = {acl["grantee"] for acl in baseline_acl_document}
        named_grantees = (current_grantees | baseline_grantees) - {"PUBLIC"}
        if named_grantees:
            cursor.execute(
                "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
                [sorted(named_grantees)],
            )
            if {row[0] for row in cursor.fetchall()} != named_grantees:
                raise RuntimeError(
                    "0012 cannot restore ACL for a missing role on " + target_signature
                )

        routine_sql = f"{quote(schema_name)}.{quote(routine_name)}({identity_arguments})"
        for grantee in sorted(current_grantees | baseline_grantees):
            grantee_sql = "PUBLIC" if grantee == "PUBLIC" else quote(grantee)
            cursor.execute(
                f"REVOKE ALL PRIVILEGES ON FUNCTION {routine_sql} FROM {grantee_sql} CASCADE"
            )
        for acl in baseline_acl_document:
            grantee = acl["grantee"]
            grantee_sql = "PUBLIC" if grantee == "PUBLIC" else quote(grantee)
            grant_option = " WITH GRANT OPTION" if acl["is_grantable"] else ""
            cursor.execute(
                f"GRANT EXECUTE ON FUNCTION {routine_sql} TO {grantee_sql}{grant_option}"
            )
        restored_contract = _routine_contract(cursor, target_signature)
        if restored_contract != (
            schema_name,
            routine_name,
            identity_arguments,
            routine_kind,
            owner_name,
            baseline_acl_document,
        ):
            raise RuntimeError(
                "0012 routine ACL did not reverse to its exact baseline: " + target_signature
            )
    cursor.execute(f"DROP TABLE {ROUTINE_ACL_SNAPSHOT_TABLE}")


def _assert_narrow_advisory_lock_authority(cursor) -> None:
    cursor.execute(
        "SELECT role.rolname, "
        "pg_catalog.has_function_privilege(role.oid, "
        "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
        "pg_catalog.has_function_privilege(role.oid, "
        "  pg_catalog.to_regprocedure(%s), 'EXECUTE') "
        "FROM pg_catalog.pg_roles AS role "
        "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
        [
            ACCOUNT_LOCK_WRAPPER,
            RESERVATION_LOCK_WRAPPER,
            list(APPROVED_DATABASE_LOGIN_ROLES),
        ],
    )
    actual = {
        role: (account_allowed, reservation_allowed)
        for role, account_allowed, reservation_allowed in cursor.fetchall()
    }
    expected = {
        role: (role in {DRY_RUN_ROLE, SANDBOX_ROLE, LEGACY_LIVE_ROLE}, False)
        for role in APPROVED_DATABASE_LOGIN_ROLES
    }
    if actual != expected:
        raise RuntimeError("LIVE Shadow narrow advisory-lock wrapper authority drifted")
    cursor.execute(
        "SELECT procedure.oid, procedure.prokind, procedure.prosecdef, "
        "coalesce(procedure.proconfig @> ARRAY['search_path=pg_catalog'], false), "
        "coalesce(procedure.proconfig @> ARRAY['row_security=off'], false), "
        "procedure.proowner = ("
        "  SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
        ") FROM pg_catalog.pg_proc AS procedure "
        "WHERE procedure.oid = ANY(ARRAY["
        "  pg_catalog.to_regprocedure(%s), pg_catalog.to_regprocedure(%s)"
        "]::oid[]) ORDER BY procedure.oid",
        [ACCOUNT_LOCK_WRAPPER, RESERVATION_LOCK_WRAPPER],
    )
    definitions = cursor.fetchall()
    if len(definitions) != 2 or any(
        prokind != "f"
        or not security_definer
        or not pinned_path
        or not row_security_off
        or not owned_by_migration_authority
        for (
            _oid,
            prokind,
            security_definer,
            pinned_path,
            row_security_off,
            owned_by_migration_authority,
        ) in definitions
    ):
        raise RuntimeError("LIVE Shadow narrow advisory-lock wrapper definition drifted")
    cursor.execute(
        "SELECT role.rolname, signature.value "
        "FROM pg_catalog.pg_roles AS role "
        "CROSS JOIN unnest(%s::text[]) AS signature(value) "
        "WHERE role.rolname = ANY(%s) "
        "AND pg_catalog.has_function_privilege("
        "  role.oid, pg_catalog.to_regprocedure(signature.value), 'EXECUTE'"
        ") ORDER BY role.rolname, signature.value",
        [list(ADVISORY_ACQUISITION_FUNCTIONS), list(APPROVED_DATABASE_LOGIN_ROLES)],
    )
    if cursor.fetchall():
        raise RuntimeError("A Growth runtime role regained a native advisory-lock primitive")


def _assert_broker_attestation_authority(cursor) -> None:
    cursor.execute(
        "SELECT relation.relowner = ("
        "  SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
        "), NOT EXISTS ("
        "  SELECT 1 FROM pg_catalog.pg_roles AS role "
        "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
        "    relation.relacl, pg_catalog.acldefault('r', relation.relowner)"
        "  )) AS acl "
        "  WHERE role.rolname = ANY(%s) "
        "    AND (acl.grantee = role.oid OR acl.grantee = 0)"
        "), NOT EXISTS ("
        "  SELECT 1 FROM pg_catalog.pg_attribute AS attribute "
        "  WHERE attribute.attrelid = relation.oid "
        "    AND attribute.attnum > 0 AND NOT attribute.attisdropped "
        "    AND coalesce(pg_catalog.cardinality(attribute.attacl), 0) <> 0"
        "), EXISTS ("
        "  SELECT 1 FROM pg_catalog.pg_trigger AS trigger "
        "  JOIN pg_catalog.pg_proc AS procedure ON procedure.oid = trigger.tgfoid "
        "  WHERE trigger.tgrelid = relation.oid AND NOT trigger.tgisinternal "
        "    AND trigger.tgname = "
        "      'growth_live_shadow_broker_attestation_key_append_only_v1' "
        "    AND procedure.oid = pg_catalog.to_regprocedure("
        "      'public.growth_reject_live_shadow_broker_attestation_key_mutation_v1()'"
        "    )"
        ") FROM pg_catalog.pg_class AS relation "
        "WHERE relation.oid = %s::regclass",
        [list(APPROVED_DATABASE_LOGIN_ROLES), BROKER_ATTESTATION_KEY_TABLE],
    )
    row = cursor.fetchone()
    if row != (True, True, True, True):
        raise RuntimeError("LIVE Shadow Broker attestation-key authority drifted")

    cursor.execute(BROKER_AUTHORITY_MANIFEST_HASH_SQL)
    manifest_row = cursor.fetchone()
    current_manifest_hash = manifest_row[0] if manifest_row else None
    if not isinstance(current_manifest_hash, str) or not current_manifest_hash.startswith(
        "sha256:"
    ):
        raise RuntimeError("LIVE Shadow Broker authority manifest is incomplete")
    cursor.execute(
        f"SELECT count(*), count(DISTINCT installation_id), min(key_epoch), "
        f"max(key_epoch), count(*) FILTER (WHERE signing_not_before <= clock_timestamp() "
        f"AND signing_not_after > clock_timestamp()), "
        f"coalesce(bool_and(authority_manifest_hash = %s), false), "
        f"coalesce(bool_and(octet_length(hmac_secret) = 32), false), "
        f"coalesce(bool_and(signing_not_after > signing_not_before "
        f"AND signing_not_after - signing_not_before <= interval '365 days' "
        f"AND verification_not_after > signing_not_after "
        f"AND verification_not_after - signing_not_after <= interval '30 days'), false) "
        f"FROM {BROKER_ATTESTATION_KEY_TABLE}",
        [current_manifest_hash],
    )
    (
        key_count,
        installation_count,
        minimum_epoch,
        maximum_epoch,
        active_key_count,
        manifest_exact,
        secret_exact,
        verification_bounded,
    ) = cursor.fetchone()
    if (
        key_count < 1
        or installation_count != 1
        or minimum_epoch != 1
        or maximum_epoch != key_count
        or active_key_count != 1
        or not manifest_exact
        or not secret_exact
        or not verification_bounded
    ):
        raise RuntimeError("LIVE Shadow Broker attestation keyring drifted")


def _assert_broker_callable_surface(cursor) -> None:
    _assert_runtime_database_privileges(cursor)
    _assert_hardened_default_routine_acl(cursor)
    _assert_narrow_advisory_lock_authority(cursor)
    _assert_broker_attestation_authority(cursor)
    unknown_connected_roles = _unknown_connected_login_roles(cursor)
    if unknown_connected_roles:
        raise RuntimeError(
            "Growth database acquired an unapproved CONNECT-capable login role: "
            + ", ".join(unknown_connected_roles)
        )
    expected_names = {
        "growth_broker_claim_network_dispatch_v2",
        "growth_broker_issue_network_dispatch_envelope_v2",
        "growth_broker_start_network_dispatch_v2",
    }
    cursor.execute(
        "SELECT namespace.nspname, procedure.proname, procedure.prokind "
        "FROM pg_catalog.pg_roles AS broker_role "
        "JOIN pg_catalog.pg_namespace AS namespace ON true "
        "JOIN pg_catalog.pg_proc AS procedure "
        "  ON procedure.pronamespace = namespace.oid "
        "WHERE broker_role.rolname = %s "
        "  AND namespace.nspname <> 'information_schema' "
        "  AND namespace.nspname !~ '^pg_' "
        "  AND pg_catalog.has_schema_privilege("
        "        broker_role.oid, namespace.oid, 'USAGE'"
        "      ) "
        "  AND pg_catalog.has_function_privilege("
        "        broker_role.oid, procedure.oid, 'EXECUTE'"
        "      ) "
        "ORDER BY namespace.nspname, procedure.proname, procedure.oid",
        [BROKER_ROLE],
    )
    callable_rows = cursor.fetchall()
    if {(namespace, name, prokind) for namespace, name, prokind in callable_rows} != {
        (BROKER_SCHEMA, name, "f") for name in expected_names
    } or len(callable_rows) != 3:
        raise RuntimeError("LIVE Shadow broker callable routine surface is not exactly three RPCs")
    cursor.execute(
        "SELECT procedure.proname, procedure.prokind, procedure.prosecdef, "
        "       coalesce(procedure.proconfig @> ARRAY['search_path=pg_catalog'], false), "
        "       coalesce(procedure.proconfig @> ARRAY['row_security=off'], false), "
        "       procedure.proowner = ("
        "         SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
        "       ), "
        "       EXISTS ("
        "         SELECT 1 FROM pg_catalog.aclexplode(coalesce("
        "           procedure.proacl, "
        "           pg_catalog.acldefault('f', procedure.proowner)"
        "         )) AS acl WHERE acl.grantee = 0 "
        "           AND acl.privilege_type = 'EXECUTE'"
        "       ) "
        "FROM pg_catalog.pg_proc AS procedure "
        "JOIN pg_catalog.pg_namespace AS namespace "
        "  ON namespace.oid = procedure.pronamespace "
        "WHERE namespace.nspname = %s "
        "ORDER BY procedure.proname, procedure.oid",
        [BROKER_SCHEMA],
    )
    private_rows = cursor.fetchall()
    if len(private_rows) != 3 or {row[0] for row in private_rows} != expected_names:
        raise RuntimeError("LIVE Shadow broker schema contains an unexpected routine")
    if any(
        prokind != "f"
        or not security_definer
        or not pinned_path
        or not row_security_off
        or not owned_by_migration_authority
        or public_execute
        for (
            _,
            prokind,
            security_definer,
            pinned_path,
            row_security_off,
            owned_by_migration_authority,
            public_execute,
        ) in private_rows
    ):
        raise RuntimeError("LIVE Shadow broker RPC security definition drifted")
    cursor.execute(
        "SELECT pg_catalog.has_schema_privilege(%s, 'public', 'USAGE'), "
        "       pg_catalog.has_schema_privilege(%s, %s, 'USAGE'), "
        "       pg_catalog.has_schema_privilege(%s, %s, 'CREATE'), "
        "       EXISTS ("
        "         SELECT 1 FROM pg_catalog.pg_class AS relation "
        "         JOIN pg_catalog.pg_namespace AS namespace "
        "           ON namespace.oid = relation.relnamespace "
        "         WHERE namespace.nspname = %s"
        "       ), EXISTS ("
        "         SELECT 1 FROM pg_catalog.pg_type AS owned_type "
        "         JOIN pg_catalog.pg_namespace AS namespace "
        "           ON namespace.oid = owned_type.typnamespace "
        "         WHERE namespace.nspname = %s"
        "       ), EXISTS ("
        "         SELECT 1 FROM pg_catalog.pg_auth_members AS membership "
        "         JOIN pg_catalog.pg_roles AS member_role "
        "           ON member_role.oid = membership.member "
        "         WHERE member_role.rolname = %s"
        "       ), EXISTS ("
        "         SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
        "          WHERE namespace.nspowner = ("
        "            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
        "          )"
        "         UNION ALL "
        "         SELECT 1 FROM pg_catalog.pg_class AS relation "
        "          WHERE relation.relowner = ("
        "            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
        "          )"
        "         UNION ALL "
        "         SELECT 1 FROM pg_catalog.pg_proc AS procedure "
        "          WHERE procedure.proowner = ("
        "            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
        "          )"
        "         UNION ALL "
        "         SELECT 1 FROM pg_catalog.pg_type AS owned_type "
        "          WHERE owned_type.typowner = ("
        "            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
        "          )"
        "       )",
        [
            BROKER_ROLE,
            BROKER_ROLE,
            BROKER_SCHEMA,
            BROKER_ROLE,
            BROKER_SCHEMA,
            BROKER_SCHEMA,
            BROKER_SCHEMA,
            BROKER_ROLE,
            BROKER_ROLE,
            BROKER_ROLE,
            BROKER_ROLE,
            BROKER_ROLE,
        ],
    )
    (
        public_usage,
        private_usage,
        private_create,
        schema_has_relations,
        schema_has_types,
        broker_has_memberships,
        broker_owns_objects,
    ) = cursor.fetchone()
    if (
        public_usage
        or not private_usage
        or private_create
        or schema_has_relations
        or schema_has_types
        or broker_has_memberships
        or broker_owns_objects
    ):
        raise RuntimeError("LIVE Shadow broker schema or role authority surface drifted")
    cursor.execute(
        "SELECT role.rolname, EXISTS ("
        "  SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
        "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
        "    namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
        "  )) AS acl "
        "  WHERE namespace.nspname = 'public' "
        "    AND acl.grantee = role.oid AND acl.privilege_type = 'USAGE'"
        ") FROM pg_catalog.pg_roles AS role "
        "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
        [list(APPLICATION_DATABASE_ROLES)],
    )
    application_usage = cursor.fetchall()
    if {role for role, _allowed in application_usage} != set(APPLICATION_DATABASE_ROLES) or any(
        not allowed for _role, allowed in application_usage
    ):
        raise RuntimeError("Growth application public schema visibility regressed")


def _scope_frozen_production_ledger_guards(production_sql: str) -> str:
    logical_clock_sql = f"""    role_setting := current_setting('role', true);
    invoker_role := CASE
        WHEN role_setting IS NULL OR role_setting IN ('', 'none')
        THEN SESSION_USER::text
        ELSE role_setting
    END;
    IF invoker_role = '{LEDGER_ROLE}' AND TG_OP = 'UPDATE' THEN
        SELECT context.scoped_logical_now
          INTO logical_now_value
          FROM public.growth_live_shadow_operation_context() AS context
         LIMIT 1;
        IF logical_now_value IS NULL THEN
            RAISE EXCEPTION 'LIVE Shadow ledger update lacks a frozen operation scope'
                USING ERRCODE = '42501';
        END IF;
    ELSE
        logical_now_value := public.growth_live_shadow_monotonic_now();
    END IF;
"""
    sql = production_sql.replace(
        "DECLARE\n    canonical_operation_key text;",
        "DECLARE\n    logical_now_value timestamptz;\n"
        "    role_setting text;\n    invoker_role text;\n"
        "    canonical_operation_key text;",
        1,
    ).replace(
        "BEGIN\n    IF NEW.operation_key IS NULL THEN",
        "BEGIN\n" + logical_clock_sql + "    IF NEW.operation_key IS NULL THEN",
        1,
    )
    sql = sql.replace(
        "DECLARE\n    v_attempt_operation_key text;",
        "DECLARE\n    logical_now_value timestamptz;\n"
        "    role_setting text;\n    invoker_role text;\n"
        "    v_attempt_operation_key text;",
        1,
    ).replace(
        "BEGIN\n    SELECT attempt.operation_key,",
        "BEGIN\n" + logical_clock_sql + "    SELECT attempt.operation_key,",
        1,
    )
    sql = sql.replace("clock_timestamp()", "logical_now_value").replace(
        "SECURITY INVOKER\nSET search_path = pg_catalog, public",
        "SECURITY DEFINER\nSET search_path = pg_catalog, public\nSET row_security = off",
    )
    if "clock_timestamp()" in sql or sql.count(MONOTONIC_CLOCK_FUNCTION) != 2:
        raise RuntimeError("Production ledger guards did not receive one logical clock sample each")
    return sql


def _unknown_connected_login_roles(cursor) -> tuple[str, ...]:
    cursor.execute(
        "SELECT role.rolname "
        "FROM pg_catalog.pg_roles AS role "
        "JOIN pg_catalog.pg_database AS database "
        "  ON database.datname = current_database() "
        "WHERE role.rolcanlogin AND NOT role.rolsuper "
        "  AND role.oid <> database.datdba "
        "  AND pg_catalog.has_database_privilege("
        "        role.oid, database.oid, 'CONNECT'"
        "      ) "
        "  AND NOT (role.rolname = ANY(%s)) "
        "ORDER BY role.rolname",
        [list(APPROVED_DATABASE_LOGIN_ROLES)],
    )
    return tuple(row[0] for row in cursor.fetchall())


def _assert_preexisting_routine_restore_authority(cursor) -> None:
    cursor.execute(
        "WITH target(signature) AS (SELECT unnest(%s::text[])), resolved AS ("
        "  SELECT target.signature, procedure.prokind, procedure.proowner, "
        "         namespace.nspname, owner_role.rolname AS owner_name, "
        "         procedure.proacl "
        "  FROM target "
        "  JOIN pg_catalog.pg_proc AS procedure "
        "    ON procedure.oid = pg_catalog.to_regprocedure(target.signature) "
        "  JOIN pg_catalog.pg_namespace AS namespace "
        "    ON namespace.oid = procedure.pronamespace "
        "  JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = procedure.proowner"
        ") SELECT count(*), "
        "coalesce(bool_and(prokind = 'f' AND nspname = 'public' "
        "  AND owner_name = current_user), false), "
        "NOT EXISTS ("
        "  SELECT 1 FROM resolved "
        "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
        "    resolved.proacl, pg_catalog.acldefault('f', resolved.proowner)"
        "  )) AS acl "
        "  WHERE acl.grantor <> resolved.proowner "
        "     OR acl.privilege_type <> 'EXECUTE' "
        "     OR (acl.grantee = 0 AND acl.is_grantable)"
        ") FROM resolved",
        [list(BASELINE_AFFECTED_ROUTINES)],
    )
    count, identities_restorable, grants_restorable = cursor.fetchone()
    if (
        count != len(BASELINE_AFFECTED_ROUTINES)
        or not identities_restorable
        or not grants_restorable
    ):
        raise RuntimeError(
            "0012 requires owner-restorable ACLs on every pre-existing affected routine"
        )


def _assert_runtime_database_privileges(cursor) -> None:
    cursor.execute(
        "SELECT role.rolname, "
        "pg_catalog.has_database_privilege(role.oid, database.oid, 'CONNECT'), "
        "pg_catalog.has_database_privilege(role.oid, database.oid, 'CREATE'), "
        "pg_catalog.has_database_privilege(role.oid, database.oid, 'TEMPORARY') "
        "FROM pg_catalog.pg_roles AS role "
        "JOIN pg_catalog.pg_database AS database "
        "  ON database.datname = current_database() "
        "WHERE role.rolname = ANY(%s) "
        "ORDER BY role.rolname",
        [list(APPROVED_DATABASE_LOGIN_ROLES)],
    )
    privileges = {
        role: (can_connect, can_create, can_use_temporary)
        for role, can_connect, can_create, can_use_temporary in cursor.fetchall()
    }
    if set(privileges) != set(APPROVED_DATABASE_LOGIN_ROLES):
        raise RuntimeError("LIVE Shadow exact-operation roles are missing")
    disconnected = sorted(role for role, values in privileges.items() if not values[0])
    if disconnected:
        raise RuntimeError(
            "LIVE Shadow runtime roles require explicit database CONNECT: "
            + ", ".join(disconnected)
        )
    elevated = sorted(
        role for role in SENSITIVE_DATABASE_ROLES if privileges[role][1] or privileges[role][2]
    )
    if elevated:
        raise RuntimeError(
            "LIVE Shadow network, ledger, and broker roles must not have database "
            "CREATE or TEMPORARY: " + ", ".join(elevated)
        )


def preflight_exact_operation_fence(apps, schema_editor):
    """Fail before any 0012 object exists if the database cannot enforce P0."""

    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version_num')::integer")
        if cursor.fetchone()[0] < 170000:
            raise RuntimeError("LIVE Shadow exact-operation fence requires PostgreSQL 17+")
        cursor.execute("SELECT current_setting('max_prepared_transactions')::integer")
        if cursor.fetchone()[0] != 0:
            raise RuntimeError("LIVE Shadow exact-operation fence forbids prepared transactions")
        unknown_connected_roles = _unknown_connected_login_roles(cursor)
        if unknown_connected_roles:
            raise RuntimeError(
                "Growth database has an unapproved CONNECT-capable login role: "
                + ", ".join(unknown_connected_roles)
            )
        cursor.execute(
            "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
            "rolinherit, rolreplication, rolbypassrls "
            "FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)",
            [list(APPROVED_DATABASE_LOGIN_ROLES)],
        )
        rows = {row[0]: row[1:] for row in cursor.fetchall()}
        expected_roles = set(APPROVED_DATABASE_LOGIN_ROLES)
        if set(rows) != expected_roles:
            raise RuntimeError("LIVE Shadow exact-operation roles are missing")
        expected_flags = (True, False, False, False, False, False, False)
        if any(flags != expected_flags for flags in rows.values()):
            raise RuntimeError(
                "LIVE Shadow worker roles must be direct-login, NOINHERIT, and unprivileged"
            )
        _assert_preexisting_routine_restore_authority(cursor)
        _assert_default_routine_acl_restore_authority(cursor)
        _assert_runtime_database_privileges(cursor)
        cursor.execute(
            "SELECT pg_catalog.has_schema_privilege(%s, 'public', 'CREATE'), "
            "EXISTS ("
            "  SELECT 1 FROM pg_catalog.pg_auth_members AS membership "
            "  JOIN pg_catalog.pg_roles AS member_role "
            "    ON member_role.oid = membership.member "
            "  WHERE member_role.rolname = %s"
            "), EXISTS ("
            "  SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
            "   WHERE namespace.nspowner = ("
            "     SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            "   )"
            "  UNION ALL "
            "  SELECT 1 FROM pg_catalog.pg_class AS relation "
            "   WHERE relation.relowner = ("
            "     SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            "   )"
            "  UNION ALL "
            "  SELECT 1 FROM pg_catalog.pg_proc AS procedure "
            "   WHERE procedure.proowner = ("
            "     SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            "   )"
            "  UNION ALL "
            "  SELECT 1 FROM pg_catalog.pg_type AS owned_type "
            "   WHERE owned_type.typowner = ("
            "     SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            "   )"
            ")",
            [BROKER_ROLE] * 6,
        )
        broker_can_create, broker_is_member, broker_owns_objects = cursor.fetchone()
        if broker_can_create or broker_is_member or broker_owns_objects:
            raise RuntimeError(
                "LIVE Shadow broker must have no role memberships, CREATE, or ownership"
            )
        cursor.execute(
            "SELECT pg_catalog.has_database_privilege(%s, current_database(), 'CREATE'), "
            "pg_catalog.has_database_privilege(%s, current_database(), 'TEMPORARY'), "
            "EXISTS ("
            "  SELECT 1 FROM pg_catalog.pg_database AS database "
            "   WHERE database.datname = current_database() "
            "     AND database.datdba = ("
            "       SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            "     )"
            ")",
            [BROKER_ROLE] * 3,
        )
        if any(cursor.fetchone()):
            raise RuntimeError("LIVE Shadow broker must not own or create objects in the database")
        cursor.execute(
            "SELECT EXISTS ("
            "  SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
            "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
            "    namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
            "  )) AS acl "
            "  JOIN pg_catalog.pg_roles AS broker_role ON broker_role.oid = acl.grantee "
            "  WHERE namespace.nspname = 'public' "
            "    AND broker_role.rolname = %s "
            "    AND acl.privilege_type IN ('USAGE', 'CREATE')"
            "), EXISTS ("
            "  SELECT 1 FROM pg_catalog.pg_stat_activity AS activity "
            "   WHERE activity.usename = %s AND activity.pid <> pg_catalog.pg_backend_pid()"
            "), pg_catalog.to_regnamespace(%s) IS NOT NULL",
            [BROKER_ROLE, BROKER_ROLE, BROKER_SCHEMA],
        )
        broker_has_direct_public_acl, broker_connected, broker_schema_exists = cursor.fetchone()
        if broker_has_direct_public_acl or broker_connected or broker_schema_exists:
            raise RuntimeError(
                "LIVE Shadow broker must be disconnected with no direct public ACL or schema"
            )
        for application_role in APPLICATION_DATABASE_ROLES:
            cursor.execute(
                "SELECT EXISTS ("
                "  SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
                "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
                "    namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
                "  )) AS acl "
                "  JOIN pg_catalog.pg_roles AS application_role "
                "    ON application_role.oid = acl.grantee "
                "  WHERE namespace.nspname = 'public' "
                "    AND application_role.rolname = %s "
                "    AND acl.privilege_type = 'USAGE'"
                ")",
                [application_role],
            )
            if not cursor.fetchone()[0]:
                raise RuntimeError(
                    "Growth application roles require direct public schema USAGE: "
                    + application_role
                )
        cursor.execute(
            "SELECT database.datdba = ("
            "         SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
            "       ), pg_catalog.pg_has_role("
            "         current_user, namespace.nspowner, 'USAGE'"
            "       ), ARRAY("
            "         SELECT role.rolname "
            "           FROM pg_catalog.pg_roles AS role "
            "          WHERE NOT role.rolsuper "
            "            AND role.rolname <> current_user "
            "            AND role.oid <> namespace.nspowner "
            "            AND pg_catalog.has_schema_privilege("
            "                  role.rolname, 'public', 'CREATE'"
            "                ) "
            "          ORDER BY role.rolname"
            "       ) "
            "FROM pg_catalog.pg_database AS database "
            "JOIN pg_catalog.pg_namespace AS namespace "
            "  ON namespace.nspname = 'public' "
            "WHERE database.datname = current_database()"
        )
        migration_owner_is_database_owner, migration_owner_controls_schema, creators = (
            cursor.fetchone()
        )
        if not migration_owner_is_database_owner or not migration_owner_controls_schema or creators:
            raise RuntimeError(
                "LIVE Shadow migrations require one database-owning public-schema authority"
            )
        for signature in ADVISORY_ACQUISITION_FUNCTIONS:
            cursor.execute(
                "SELECT p.oid, p.proowner, "
                "pg_catalog.has_function_privilege('public', p.oid, 'EXECUTE'), "
                "NOT EXISTS ("
                "  SELECT 1 FROM pg_catalog.aclexplode("
                "    coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))"
                "  ) AS acl "
                "  WHERE acl.privilege_type <> 'EXECUTE' "
                "     OR acl.grantee NOT IN (0::oid, p.proowner) "
                "     OR (acl.grantee = 0 AND acl.is_grantable)"
                ") "
                "FROM pg_catalog.pg_proc AS p "
                "WHERE p.oid = pg_catalog.to_regprocedure(%s)",
                [signature],
            )
            row = cursor.fetchone()
            if row is None or not row[2] or not row[3]:
                raise RuntimeError(
                    "Unexpected advisory-lock ACL before exact-operation migration: " + signature
                )
            cursor.execute(
                "SELECT r.rolsuper OR p.proowner = r.oid "
                "FROM pg_catalog.pg_roles AS r, pg_catalog.pg_proc AS p "
                "WHERE r.rolname = current_user AND p.oid = %s",
                [row[0]],
            )
            if not cursor.fetchone()[0]:
                raise RuntimeError("Migration owner cannot harden advisory-lock ACLs")


def noop_preflight_reverse(apps, schema_editor):
    del apps, schema_editor


def install_exact_operation_fence(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    production_ledger = import_module(
        "market_research.migrations.0010_searchattempt_ledger_completed_at_and_more"
    )
    with schema_editor.connection.cursor() as cursor:
        # This is intentionally the first install statement.  It freezes both
        # public-schema ACLs and every pre-existing routine ACL that 0012 will
        # replace, revoke, or drop before any authority surface is changed.
        cursor.execute(PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL)
        _assert_baseline_routine_snapshot(cursor)
        for snapshot_table in (
            PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE,
            ROUTINE_ACL_SNAPSHOT_TABLE,
            DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE,
        ):
            cursor.execute(
                f"REVOKE ALL PRIVILEGES ON TABLE {snapshot_table} "
                f"FROM PUBLIC, {quote(DRY_RUN_ROLE)}, {quote(SANDBOX_ROLE)}, "
                f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, "
                f"{quote(LEDGER_ROLE)}, {quote(BROKER_ROLE)}"
            )
        runtime_grantees = ", ".join(
            ("PUBLIC", *(quote(role) for role in APPROVED_DATABASE_LOGIN_ROLES))
        )
        cursor.execute(
            "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM " + runtime_grantees
        )
        _assert_hardened_default_routine_acl(cursor)
        cursor.execute(f"CREATE SCHEMA {quote(BROKER_SCHEMA)} AUTHORIZATION CURRENT_USER")
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON SCHEMA {quote(BROKER_SCHEMA)} "
            f"FROM PUBLIC, {quote(BROKER_ROLE)}"
        )
        for signature in ADVISORY_ACQUISITION_FUNCTIONS:
            cursor.execute(
                f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC, {quote(BROKER_ROLE)}"
            )
        cursor.execute(NARROW_ADVISORY_LOCK_WRAPPERS_SQL)
        for function in NARROW_ADVISORY_LOCK_WRAPPERS:
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, "
                + ", ".join(quote(role) for role in APPROVED_DATABASE_LOGIN_ROLES)
            )
        cursor.execute(
            f"GRANT EXECUTE ON FUNCTION {ACCOUNT_LOCK_WRAPPER} TO "
            f"{quote(DRY_RUN_ROLE)}, {quote(SANDBOX_ROLE)}, {quote(LEGACY_LIVE_ROLE)}"
        )
        cursor.execute(MONOTONIC_CLOCK_SQL)
        cursor.execute(INITIALIZE_MONOTONIC_CLOCK_SQL)
        cursor.execute(BROKER_ATTESTATION_AUTHORITY_SQL)
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON TABLE {BROKER_ATTESTATION_KEY_TABLE} FROM "
            + ", ".join(("PUBLIC", *(quote(role) for role in APPROVED_DATABASE_LOGIN_ROLES)))
        )
        cursor.execute(
            _scope_frozen_production_ledger_guards(production_ledger.PRODUCTION_LEDGER_GUARDS_SQL)
        )
        cursor.execute(EXACT_CAPABILITY_GUARDS_SQL)
        cursor.execute(BEGIN_EXACT_SCOPE_SQL)
        cursor.execute(EXACT_OPERATION_CONTEXT_SQL)
        cursor.execute(ACCOUNTING_DEFINER_SQL)
        cursor.execute(EXACT_PHASE_TRANSITION_SQL)
        cursor.execute(NETWORK_DISPATCH_GUARDS_SQL)
        cursor.execute(NETWORK_DISPATCH_BROKER_RPC_SQL)
        cursor.execute(NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL)
        cursor.execute(SCOPE_COMPLETION_SQL)
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_searchattempt_exact_phase_v1 "
            "ON market_research_searchattempt"
        )
        cursor.execute(
            "CREATE TRIGGER growth_searchattempt_exact_phase_v1 "
            "BEFORE UPDATE ON market_research_searchattempt FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_enforce_exact_search_attempt_phase_v1()"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_searchexecutiongrant_exact_phase_v1 "
            "ON market_research_searchexecutiongrant"
        )
        cursor.execute(
            "CREATE TRIGGER growth_searchexecutiongrant_exact_phase_v1 "
            "BEFORE UPDATE ON market_research_searchexecutiongrant FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_enforce_exact_search_grant_phase_v1()"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_exact_scope_completion_v1 "
            "ON market_research_liveshadowtenantscopeaudit"
        )
        cursor.execute(
            "CREATE CONSTRAINT TRIGGER growth_exact_scope_completion_v1 "
            "AFTER INSERT ON market_research_liveshadowtenantscopeaudit "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_validate_exact_scope_completion_v1()"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_auth_v2 "
            "ON market_research_searchnetworkdispatchauthorization"
        )
        cursor.execute(
            "CREATE TRIGGER growth_network_dispatch_auth_v2 "
            "BEFORE INSERT OR UPDATE OR DELETE "
            "ON market_research_searchnetworkdispatchauthorization FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_enforce_network_dispatch_authorization_v2()"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_envelope_v2 "
            "ON market_research_searchnetworkdispatchenvelopebinding"
        )
        cursor.execute(
            "CREATE TRIGGER growth_network_dispatch_envelope_v2 "
            "BEFORE INSERT OR UPDATE OR DELETE "
            "ON market_research_searchnetworkdispatchenvelopebinding FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_enforce_network_dispatch_envelope_v2()"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_start_commit_v2 "
            "ON market_research_searchnetworkdispatchenvelopebinding"
        )
        cursor.execute(
            "CREATE CONSTRAINT TRIGGER growth_network_dispatch_start_commit_v2 "
            "AFTER UPDATE ON market_research_searchnetworkdispatchenvelopebinding "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "WHEN (NEW.status = 'STARTED') "
            "EXECUTE FUNCTION public.growth_validate_network_dispatch_start_commit_v2()"
        )
        for table in (
            "market_research_searchattempt",
            "market_research_searchexecutiongrant",
        ):
            trigger_name = (
                "growth_network_dispatch_attempt_writer_v2"
                if table == "market_research_searchattempt"
                else "growth_network_dispatch_grant_writer_v2"
            )
            cursor.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON {table}")
            cursor.execute(
                f"CREATE TRIGGER {trigger_name} BEFORE INSERT OR UPDATE ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION "
                "public.growth_enforce_network_dispatch_phase_writer_v2()"
            )
            reverse_trigger_name = (
                "growth_network_dispatch_attempt_reverse_v2"
                if table == "market_research_searchattempt"
                else "growth_network_dispatch_grant_reverse_v2"
            )
            reverse_when = (
                "NEW.status = 'RUNNING'"
                if table == "market_research_searchattempt"
                else "NEW.status = 'CONSUMED'"
            )
            cursor.execute(f"DROP TRIGGER IF EXISTS {reverse_trigger_name} ON {table}")
            cursor.execute(
                f"CREATE CONSTRAINT TRIGGER {reverse_trigger_name} "
                f"AFTER UPDATE ON {table} DEFERRABLE INITIALLY DEFERRED "
                f"FOR EACH ROW WHEN ({reverse_when}) EXECUTE FUNCTION "
                "public.growth_validate_network_dispatch_phase_reverse_v2()"
            )
        lock_sql, assessment_sql = _exact_legacy_functions()
        if "growth_live_shadow_operation_resource_allowed" not in lock_sql:
            raise RuntimeError("Exact-operation lock replacement did not apply")
        if "growth_live_shadow_operation_resource_allowed" not in assessment_sql:
            raise RuntimeError("Exact-operation assessment replacement did not apply")
        cursor.execute(lock_sql)
        cursor.execute(assessment_sql)

        cursor.execute(
            "REVOKE ALL ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text) FROM PUBLIC"
        )
        cursor.execute(
            "REVOKE ALL ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text) "
            f"FROM {quote(LEDGER_ROLE)}"
        )
        cursor.execute(
            "DROP FUNCTION public.growth_live_shadow_begin_scope(text, text, text, text)"
        )

        exact_functions = (
            "public.growth_live_shadow_begin_scope(text, text, text, text, text)",
            "public.growth_live_shadow_operation_context()",
            "public.growth_live_shadow_operation_resource_allowed(text, uuid, uuid, text[])",
            "public.growth_live_shadow_organization_id()",
            "public.growth_live_shadow_lock_search_associations(uuid, uuid, uuid)",
            "public.growth_live_shadow_assessment_gates_pass(uuid, uuid)",
        )
        for function in exact_functions:
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, "
                f"{quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, {quote(BROKER_ROLE)}"
            )
        for function in exact_functions:
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {quote(LEDGER_ROLE)}")
        cursor.execute(
            f"REVOKE ALL ON FUNCTION {MONOTONIC_CLOCK_FUNCTION} FROM PUBLIC, "
            f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, "
            f"{quote(BROKER_ROLE)}"
        )
        cursor.execute(
            "REVOKE ALL PRIVILEGES ON SEQUENCE "
            "public.growth_live_shadow_clock_v1 FROM PUBLIC, "
            f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, "
            f"{quote(BROKER_ROLE)}"
        )
        cursor.execute(
            "REVOKE ALL PRIVILEGES ON TABLE "
            "public.growth_live_shadow_clock_guard_v1 FROM PUBLIC, "
            f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, "
            f"{quote(BROKER_ROLE)}"
        )
        for function in (
            "public.growth_validate_market_research_quota_accounting()",
            "public.growth_validate_market_research_study_accounting()",
            "public.growth_enforce_exact_search_attempt_phase_v1()",
            "public.growth_enforce_exact_search_grant_phase_v1()",
            "public.growth_validate_exact_scope_completion_v1()",
            "public.growth_lock_network_dispatch_authority_graph_v2(uuid, text, uuid)",
            "public.growth_enforce_network_dispatch_authorization_v2()",
            "public.growth_enforce_network_dispatch_envelope_v2()",
            "public.growth_validate_network_dispatch_start_commit_v2()",
        ):
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, "
                f"{quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, {quote(BROKER_ROLE)}"
            )

        for function in (*BROKER_PRIVATE_FUNCTIONS, *BROKER_RPC_FUNCTIONS):
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, "
                f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, "
                f"{quote(LEDGER_ROLE)}, {quote(BROKER_ROLE)}"
            )
        # Broker isolation is a schema-visibility boundary.  Existing public
        # routine/default ACLs stay byte-for-byte untouched, while the fixed
        # application roles retain their direct public USAGE grants verified
        # by preflight.  PUBLIC and the broker lose public schema visibility;
        # only the dedicated schema and its three RPCs are exposed to broker.
        cursor.execute("REVOKE ALL PRIVILEGES ON SCHEMA public FROM PUBLIC")
        cursor.execute(f"REVOKE ALL PRIVILEGES ON SCHEMA public FROM {quote(BROKER_ROLE)}")
        cursor.execute(f"GRANT USAGE ON SCHEMA {quote(BROKER_SCHEMA)} TO {quote(BROKER_ROLE)}")
        for function in BROKER_RPC_FUNCTIONS:
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {quote(BROKER_ROLE)}")
        cursor.execute(INITIALIZE_BROKER_ATTESTATION_AUTHORITY_SQL)

        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {quote(NETWORK_ROLE)}"
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {quote(NETWORK_ROLE)}"
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {quote(BROKER_ROLE)}"
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {quote(BROKER_ROLE)}"
        )
        for table in (
            "market_research_searchnetworkdispatchauthorization",
            "market_research_searchnetworkdispatchenvelopebinding",
        ):
            cursor.execute(
                f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM PUBLIC, "
                f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}, "
                f"{quote(BROKER_ROLE)}"
            )

        for table in (*TENANT_TABLES, GLOBAL_QUOTA_TABLE):
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {quote(LEDGER_ROLE)}")
            _drop_market_policies(cursor, quote, table)
            select_condition = SELECT_CONDITIONS[table]
            cursor.execute(
                f"CREATE POLICY {quote('growth_live_shadow_ledger_select')} ON {table_sql} "
                f"FOR SELECT TO {quote(LEDGER_ROLE)} USING ({select_condition})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
            insert_condition = INSERT_CONDITIONS.get(table)
            if insert_condition is not None:
                cursor.execute(
                    f"CREATE POLICY {quote('growth_live_shadow_ledger_insert')} ON {table_sql} "
                    f"FOR INSERT TO {quote(LEDGER_ROLE)} WITH CHECK ({insert_condition})"
                )
                cursor.execute(f"GRANT INSERT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
            update_condition = UPDATE_CONDITIONS.get(table)
            if update_condition is not None:
                cursor.execute(
                    f"CREATE POLICY {quote('growth_live_shadow_ledger_update')} ON {table_sql} "
                    f"FOR UPDATE TO {quote(LEDGER_ROLE)} USING ({update_condition}) "
                    f"WITH CHECK ({update_condition})"
                )
                columns_sql = ", ".join(quote(column) for column in LEDGER_UPDATE_COLUMNS[table])
                cursor.execute(
                    f"GRANT UPDATE ({columns_sql}) ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}"
                )

        for table, resource_kind in LINEAGE_TABLE_KINDS.items():
            table_sql = quote(table)
            policy = quote("growth_live_shadow_ledger_lineage_select")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {quote(LEDGER_ROLE)}")
            cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table_sql}")
            condition = (
                "public.growth_live_shadow_operation_resource_allowed("
                f"'{resource_kind}', organization_id, id, {READ_PHASES_SQL})"
            )
            cursor.execute(
                f"CREATE POLICY {policy} ON {table_sql} FOR SELECT TO {quote(LEDGER_ROLE)} "
                f"USING ({condition})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")

        # Organization has no attempt-level key. Trusted functions can read it as owner;
        # a Ledger worker cannot safely enumerate it directly.
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON TABLE {quote('organizations_organization')} "
            f"FROM {quote(LEDGER_ROLE)}"
        )
        _assert_broker_callable_surface(cursor)


def remove_exact_operation_fence(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    legacy = import_module("market_research.migrations.0011_live_shadow_tenant_capability_scope")
    split = import_module("market_research.migrations.0008_live_shadow_split_role_least_privilege")
    lineage = import_module("market_research.migrations.0009_live_shadow_study_frozen_lineage")
    production_ledger = import_module(
        "market_research.migrations.0010_searchattempt_ledger_completed_at_and_more"
    )
    with schema_editor.connection.cursor() as cursor:
        # Removing operation_phase would collapse independently monotonic phase
        # epochs back onto the 0011 org-wide key and could widen a still-valid
        # exact token. Never rewrite or discard immutable capability evidence.
        # Operators must retire/purge 0012 capability records under the formal
        # retention procedure before an intentional downgrade.
        cursor.execute(
            "SELECT EXISTS ("
            "SELECT 1 FROM market_research_liveshadowtenantaccesslease "
            "WHERE operation_phase IS NOT NULL "
            "UNION ALL "
            "SELECT 1 FROM market_research_liveshadowtenantscopeaudit "
            "WHERE operation_phase IS NOT NULL "
            "UNION ALL "
            "SELECT 1 FROM market_research_searchnetworkdispatchauthorization "
            "UNION ALL "
            "SELECT 1 FROM market_research_searchnetworkdispatchenvelopebinding"
            ")"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "0012 downgrade blocked: exact-operation lease/audit evidence exists"
            )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_exact_scope_completion_v1 "
            "ON market_research_liveshadowtenantscopeaudit"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_searchattempt_exact_phase_v1 "
            "ON market_research_searchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_searchexecutiongrant_exact_phase_v1 "
            "ON market_research_searchexecutiongrant"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_start_commit_v2 "
            "ON market_research_searchnetworkdispatchenvelopebinding"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_envelope_v2 "
            "ON market_research_searchnetworkdispatchenvelopebinding"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_auth_v2 "
            "ON market_research_searchnetworkdispatchauthorization"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_attempt_writer_v2 "
            "ON market_research_searchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_grant_writer_v2 "
            "ON market_research_searchexecutiongrant"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_attempt_reverse_v2 "
            "ON market_research_searchattempt"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS growth_network_dispatch_grant_reverse_v2 "
            "ON market_research_searchexecutiongrant"
        )
        for function in BROKER_RPC_FUNCTIONS:
            cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
        cursor.execute(f"DROP SCHEMA {quote(BROKER_SCHEMA)} RESTRICT")
        cursor.execute(
            "DROP FUNCTION IF EXISTS "
            "public.growth_build_live_shadow_broker_attested_response_v1("
            "text, uuid, text, bigint, text, text, text, jsonb)"
        )
        cursor.execute(
            "DROP TRIGGER IF EXISTS "
            "growth_live_shadow_broker_attestation_key_append_only_v1 ON "
            f"{BROKER_ATTESTATION_KEY_TABLE}"
        )
        cursor.execute(f"DROP TABLE {BROKER_ATTESTATION_KEY_TABLE}")
        cursor.execute(
            "DROP FUNCTION IF EXISTS "
            "public.growth_reject_live_shadow_broker_attestation_key_mutation_v1()"
        )
        for function in NARROW_ADVISORY_LOCK_WRAPPERS:
            cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
        for function in (
            "public.growth_enforce_network_dispatch_phase_writer_v2()",
            "public.growth_validate_network_dispatch_phase_reverse_v2()",
            "public.growth_assert_network_dispatch_authority_fresh_v2("
            "uuid, text, timestamp with time zone)",
            "public.growth_build_network_dispatch_binding_document_v2("
            "uuid, text, uuid, text, text, text, text, text)",
            "public.growth_build_network_dispatch_authorization_document_v2("
            "uuid, text, uuid, uuid, text, uuid, uuid, uuid, uuid, uuid, text, text, "
            "bigint, text, text, text, text, integer, timestamp with time zone, text, "
            "text, bigint, timestamp with time zone, timestamp with time zone)",
            "public.growth_jsonb_text_list_valid_v1(jsonb, boolean)",
            "public.growth_assert_live_shadow_broker_request_hash_v1(text, text, jsonb)",
            "public.growth_isoformat_utc_v1(timestamp with time zone)",
            "public.growth_assert_network_dispatch_broker_session_v2()",
        ):
            cursor.execute(f"DROP FUNCTION IF EXISTS {function}")
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_enforce_exact_search_attempt_phase_v1()"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_enforce_exact_search_grant_phase_v1()"
        )
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_validate_exact_scope_completion_v1()")
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_validate_network_dispatch_start_commit_v2()"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_enforce_network_dispatch_envelope_v2()"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_enforce_network_dispatch_authorization_v2()"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS "
            "public.growth_lock_network_dispatch_authority_graph_v2(uuid, text, uuid)"
        )
        cursor.execute(
            ACCOUNTING_DEFINER_SQL.replace("SECURITY DEFINER", "SECURITY INVOKER").replace(
                "SET row_security = off\n", ""
            )
        )
        cursor.execute(legacy.CAPABILITY_GUARDS_SQL)
        cursor.execute(legacy.BEGIN_SCOPE_SQL)
        cursor.execute(legacy.LOCK_ASSOCIATIONS_SCOPE_SQL)
        cursor.execute(legacy.ASSESSMENT_GATE_SCOPE_SQL)
        cursor.execute(
            "REVOKE ALL ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text, text) "
            f"FROM PUBLIC, {quote(LEDGER_ROLE)}, {quote(NETWORK_ROLE)}"
        )
        cursor.execute(
            "DROP FUNCTION public.growth_live_shadow_begin_scope(text, text, text, text, text)"
        )
        cursor.execute(
            "REVOKE ALL ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text) "
            f"FROM PUBLIC, {quote(DRY_RUN_ROLE)}, {quote(SANDBOX_ROLE)}, "
            f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, "
            f"{quote(LEDGER_ROLE)}, {quote(BROKER_ROLE)}"
        )
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.growth_live_shadow_begin_scope(text, text, text, text) "
            f"TO {quote(LEDGER_ROLE)}"
        )
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION public.growth_live_shadow_organization_id() "
            f"TO {quote(LEDGER_ROLE)}"
        )

        legacy_tenant_scope = (
            "execution_mode = 'LIVE' AND NOT simulation AND "
            "organization_id = public.growth_live_shadow_organization_id()"
        )
        for table in TENANT_TABLES:
            table_sql = quote(table)
            _drop_market_policies(cursor, quote, table)
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {quote(LEDGER_ROLE)}")
            cursor.execute(
                f"CREATE POLICY {quote('growth_live_shadow_ledger_select')} ON {table_sql} "
                f"FOR SELECT TO {quote(LEDGER_ROLE)} USING ({legacy_tenant_scope})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
            cursor.execute(
                f"CREATE POLICY {quote('growth_live_shadow_ledger_insert')} ON {table_sql} "
                f"FOR INSERT TO {quote(LEDGER_ROLE)} WITH CHECK ({legacy_tenant_scope})"
            )
            cursor.execute(f"GRANT INSERT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
            if table in LEDGER_UPDATE_COLUMNS:
                cursor.execute(
                    f"CREATE POLICY {quote('growth_live_shadow_ledger_update')} ON {table_sql} "
                    f"FOR UPDATE TO {quote(LEDGER_ROLE)} USING ({legacy_tenant_scope}) "
                    f"WITH CHECK ({legacy_tenant_scope})"
                )
                columns_sql = ", ".join(quote(column) for column in LEDGER_UPDATE_COLUMNS[table])
                cursor.execute(
                    f"GRANT UPDATE ({columns_sql}) ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}"
                )

        quota_sql = quote(GLOBAL_QUOTA_TABLE)
        _drop_market_policies(cursor, quote, GLOBAL_QUOTA_TABLE)
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quota_sql} FROM {quote(LEDGER_ROLE)}")
        for command in ("select", "insert", "update"):
            cursor.execute(
                f"CREATE POLICY {quote('growth_live_shadow_quota_' + command)} "
                f"ON {quota_sql} FOR {command.upper()} TO {quote(LEDGER_ROLE)} "
                + (
                    "USING (execution_mode = 'LIVE' AND NOT simulation) "
                    "WITH CHECK (execution_mode = 'LIVE' AND NOT simulation)"
                    if command == "update"
                    else (
                        "WITH CHECK (execution_mode = 'LIVE' AND NOT simulation)"
                        if command == "insert"
                        else "USING (execution_mode = 'LIVE' AND NOT simulation)"
                    )
                )
            )
        cursor.execute(f"GRANT SELECT, INSERT ON TABLE {quota_sql} TO {quote(LEDGER_ROLE)}")
        quota_columns = ", ".join(
            quote(column) for column in LEDGER_UPDATE_COLUMNS[GLOBAL_QUOTA_TABLE]
        )
        cursor.execute(
            f"GRANT UPDATE ({quota_columns}) ON TABLE {quota_sql} TO {quote(LEDGER_ROLE)}"
        )

        legacy_lineage_conditions = {
            **split.LINEAGE_POLICY_CONDITIONS,
            **lineage.LINEAGE_TABLES,
        }
        for table, condition in legacy_lineage_conditions.items():
            table_sql = quote(table)
            policy = quote("growth_live_shadow_ledger_lineage_select")
            cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table_sql}")
            cursor.execute(
                f"CREATE POLICY {policy} ON {table_sql} FOR SELECT TO {quote(LEDGER_ROLE)} "
                f"USING ({condition})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
        cursor.execute(
            f"GRANT SELECT ON TABLE {quote('organizations_organization')} TO {quote(LEDGER_ROLE)}"
        )
        cursor.execute(
            "DROP FUNCTION public.growth_live_shadow_operation_resource_allowed("
            "text, uuid, uuid, text[])"
        )
        cursor.execute("DROP FUNCTION public.growth_live_shadow_operation_context()")
        cursor.execute(production_ledger.PRODUCTION_LEDGER_GUARDS_SQL)
        cursor.execute(
            f"REVOKE ALL ON FUNCTION {MONOTONIC_CLOCK_FUNCTION} FROM PUBLIC, "
            f"{quote(LEGACY_LIVE_ROLE)}, {quote(NETWORK_ROLE)}, {quote(LEDGER_ROLE)}"
        )
        cursor.execute(f"DROP FUNCTION {MONOTONIC_CLOCK_FUNCTION}")
        cursor.execute("DROP TABLE public.growth_live_shadow_clock_guard_v1")
        cursor.execute("DROP SEQUENCE public.growth_live_shadow_clock_v1")
        for signature in ADVISORY_ACQUISITION_FUNCTIONS:
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC")
        _restore_baseline_routine_acls(cursor, quote)
        _restore_default_routine_acl(cursor, quote)
        _restore_public_schema_acl(cursor, quote)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0011_live_shadow_tenant_capability_scope"),
    ]

    operations = [
        migrations.RunPython(preflight_exact_operation_fence, noop_preflight_reverse),
        migrations.RemoveConstraint(
            model_name="liveshadowtenantaccesslease",
            name="market_research_tenant_lease_operation_uniq",
        ),
        migrations.AddField(
            model_name="liveshadowtenantaccesslease",
            name="operation_phase",
            field=models.CharField(
                blank=True,
                choices=[
                    (ATTEMPT_DISPATCH, "Attempt dispatch"),
                    (ATTEMPT_FAILURE_SETTLE, "Attempt failure settle"),
                    (ATTEMPT_RESULT_INGEST, "Attempt result ingest"),
                    (ATTEMPT_RECONCILE, "Attempt reconcile"),
                    (ROUND_FINALIZE, "Round finalize"),
                ],
                max_length=32,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantaccesslease",
            name="search_attempt",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_access_leases",
                to="market_research.searchattempt",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantaccesslease",
            name="search_run",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_access_leases",
                to="market_research.searchrun",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantaccesslease",
            name="study",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_access_leases",
                to="market_research.liveshadowstudy",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantscopeaudit",
            name="operation_phase",
            field=models.CharField(
                blank=True,
                choices=[
                    (ATTEMPT_DISPATCH, "Attempt dispatch"),
                    (ATTEMPT_FAILURE_SETTLE, "Attempt failure settle"),
                    (ATTEMPT_RESULT_INGEST, "Attempt result ingest"),
                    (ATTEMPT_RECONCILE, "Attempt reconcile"),
                    (ROUND_FINALIZE, "Round finalize"),
                ],
                max_length=32,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantscopeaudit",
            name="search_attempt",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_scope_audits",
                to="market_research.searchattempt",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantscopeaudit",
            name="search_run",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_scope_audits",
                to="market_research.searchrun",
            ),
        ),
        migrations.AddField(
            model_name="liveshadowtenantscopeaudit",
            name="study",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenant_scope_audits",
                to="market_research.liveshadowstudy",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveshadowtenantaccesslease",
            constraint=models.UniqueConstraint(
                fields=(
                    "organization",
                    "operation_ref",
                    "operation_phase",
                    "revocation_epoch",
                ),
                name="market_research_exact_lease_operation_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveshadowtenantaccesslease",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        operation_phase__isnull=True,
                        study__isnull=True,
                        search_run__isnull=True,
                        search_attempt__isnull=True,
                    )
                    | models.Q(
                        operation_phase__in=OPERATION_PHASES,
                        study__isnull=False,
                        search_run__isnull=False,
                        search_attempt__isnull=False,
                    )
                ),
                name="market_research_exact_lease_shape_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveshadowtenantscopeaudit",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        operation_phase__isnull=True,
                        study__isnull=True,
                        search_run__isnull=True,
                        search_attempt__isnull=True,
                    )
                    | models.Q(
                        operation_phase__in=OPERATION_PHASES,
                        study__isnull=False,
                        search_run__isnull=False,
                        search_attempt__isnull=False,
                    )
                ),
                name="market_research_exact_scope_shape_valid",
            ),
        ),
        migrations.AddIndex(
            model_name="liveshadowtenantaccesslease",
            index=models.Index(
                fields=["search_attempt", "operation_phase", "expires_at"],
                name="market_exact_lease_attempt_idx",
            ),
        ),
        migrations.CreateModel(
            name="SearchNetworkDispatchAuthorization",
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
                    "execution_mode",
                    models.CharField(
                        choices=[("LIVE", "Live")],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "operation_key",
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
                    "authorization_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=(
                                    "Expected one canonical network dispatch authorization ref."
                                ),
                                regex=(
                                    "^network-dispatch-auth:[0-9a-f]{8}-[0-9a-f]{4}-"
                                    "[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:epoch:"
                                    "[1-9][0-9]*$"
                                ),
                            )
                        ],
                    ),
                ),
                ("jti", models.UUIDField(editable=False, unique=True)),
                ("authorization_document", models.JSONField()),
                (
                    "authorization_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "signer_key_id",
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
                    "signer_key_version",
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
                ("signing_epoch", models.PositiveBigIntegerField()),
                (
                    "temporal_namespace",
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
                    "temporal_workflow_id",
                    models.CharField(
                        max_length=256,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "temporal_workflow_run_id",
                    models.CharField(
                        max_length=256,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "temporal_activity_id",
                    models.CharField(
                        max_length=256,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("temporal_activity_attempt", models.PositiveIntegerField()),
                ("temporal_scheduled_at", models.DateTimeField()),
                (
                    "dispatch_nonce",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "network_worker_identity",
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
                ("lease_revocation_epoch", models.PositiveBigIntegerField()),
                ("issued_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                (
                    "customer_side_effects",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "dispatch_intent_audit",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_authorization",
                        to="market_research.liveshadowtenantscopeaudit",
                    ),
                ),
                (
                    "execution_grant",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_authorization",
                        to="market_research.searchexecutiongrant",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "provider_admission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_authorizations",
                        to="market_research.searchprovideradmission",
                    ),
                ),
                (
                    "provider_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_authorizations",
                        to="market_research.searchproviderbinding",
                    ),
                ),
                (
                    "search_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_authorization",
                        to="market_research.searchattempt",
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.CreateModel(
            name="SearchNetworkDispatchEnvelopeBinding",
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
                    "execution_mode",
                    models.CharField(
                        choices=[("LIVE", "Live")],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "operation_key",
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
                    "binding_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected one canonical network dispatch envelope ref."),
                                regex=(
                                    "^network-dispatch-envelope:[0-9a-f]{8}-"
                                    "[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
                                    "[0-9a-f]{12}:epoch:[1-9][0-9]*$"
                                ),
                            )
                        ],
                    ),
                ),
                (
                    "authorization_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "capability_token_sha256",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("binding_document", models.JSONField()),
                (
                    "binding_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "signer_key_id",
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
                    "signer_key_version",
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
                ("signing_epoch", models.PositiveBigIntegerField()),
                (
                    "signature_b64",
                    models.CharField(
                        max_length=88,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical base64 Ed25519 signature.",
                                regex="^[A-Za-z0-9+/]{86}==$",
                            )
                        ],
                    ),
                ),
                (
                    "request_object_ref",
                    models.CharField(
                        max_length=80,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected one canonical immutable transfer object ref."),
                                regex="^transfer-object:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "request_object_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "request_plaintext_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "request_lineage_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "network_worker_identity",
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
                ("issued_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                (
                    "status",
                    models.CharField(
                        choices=[("ISSUED", "Issued"), ("STARTED", "Started")],
                        default="ISSUED",
                        max_length=16,
                    ),
                ),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                (
                    "started_by_workload",
                    models.CharField(
                        blank=True,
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
                    "customer_side_effects",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "authorization",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="envelope_binding",
                        to="market_research.searchnetworkdispatchauthorization",
                    ),
                ),
                (
                    "dispatch_intent_audit",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_envelope",
                        to="market_research.liveshadowtenantscopeaudit",
                    ),
                ),
                (
                    "execution_grant",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_envelope",
                        to="market_research.searchexecutiongrant",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "provider_admission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_envelopes",
                        to="market_research.searchprovideradmission",
                    ),
                ),
                (
                    "provider_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_envelopes",
                        to="market_research.searchproviderbinding",
                    ),
                ),
                (
                    "search_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="network_dispatch_envelope",
                        to="market_research.searchattempt",
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.AddIndex(
            model_name="searchnetworkdispatchauthorization",
            index=models.Index(
                fields=["organization", "network_worker_identity", "expires_at"],
                name="market_dispatch_auth_wkr_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_dispatch_auth_live",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_dispatch_auth_nosim",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_key"),
                name="market_research_dispatch_auth_operation_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.UniqueConstraint(
                fields=("organization", "authorization_ref"),
                name="market_research_dispatch_auth_ref_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("lease_revocation_epoch__gte", 1),
                    ("signing_epoch__gte", 1),
                    ("temporal_activity_attempt__gte", 1),
                ),
                name="market_research_dispatch_auth_epochs_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.CheckConstraint(
                condition=models.Q(("expires_at__gt", models.F("issued_at"))),
                name="market_research_dispatch_auth_expiry_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchauthorization",
            constraint=models.CheckConstraint(
                condition=models.Q(("customer_side_effects", False)),
                name="market_research_dispatch_auth_read_only",
            ),
        ),
        migrations.AddIndex(
            model_name="searchnetworkdispatchenvelopebinding",
            index=models.Index(
                fields=["organization", "network_worker_identity", "expires_at"],
                name="market_dispatch_env_wkr_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_dispatch_env_live",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_dispatch_env_nosim",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_key"),
                name="market_research_dispatch_env_operation_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.UniqueConstraint(
                fields=("organization", "binding_ref"),
                name="market_research_dispatch_env_ref_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(("signing_epoch__gte", 1)),
                name="market_research_dispatch_env_epoch_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(("expires_at__gt", models.F("issued_at"))),
                name="market_research_dispatch_env_expiry_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(("customer_side_effects", False)),
                name="market_research_dispatch_env_read_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="searchnetworkdispatchenvelopebinding",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("started_at__isnull", True),
                        ("started_by_workload", ""),
                        ("status", "ISSUED"),
                    ),
                    models.Q(
                        ("started_at__isnull", False),
                        ("status", "STARTED"),
                        models.Q(("started_by_workload", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="market_research_dispatch_env_lifecycle_valid",
            ),
        ),
        migrations.RunPython(install_exact_operation_fence, remove_exact_operation_fence),
    ]
