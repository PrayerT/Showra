from django.db import migrations

CAPABILITY_FUNCTION = (
    "public.growth_live_exact_preparation_provider_rows_absent_v1(uuid, uuid, uuid)"
)
LIVE_WORKER_ROLE = "showra_growth_live"
NON_OWNER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    LIVE_WORKER_ROLE,
    "showra_growth_live_shadow_network",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_broker",
)

CREATE_CAPABILITY_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_live_exact_preparation_provider_rows_absent_v1(
    p_organization_id uuid,
    p_mandate_id uuid,
    p_team_run_id uuid
)
RETURNS boolean
LANGUAGE plpgsql
VOLATILE
PARALLEL UNSAFE
SECURITY DEFINER
SET search_path = pg_catalog
SET row_security = off
AS $function$
DECLARE
    target_binding_id uuid;
    configured_role text;
    invoker_role text;
BEGIN
    configured_role := pg_catalog.current_setting('role', true);
    invoker_role := CASE
        WHEN configured_role IS NULL OR configured_role IN ('', 'none')
            THEN SESSION_USER::text
        ELSE configured_role
    END;
    IF SESSION_USER::text <> 'showra_growth_live'
       OR invoker_role <> 'showra_growth_live' THEN
        RAISE EXCEPTION 'LIVE exact-preparation caller is not the direct LIVE worker'
            USING ERRCODE = '42501';
    END IF;

    SELECT team_run.runtime_binding_id
      INTO target_binding_id
      FROM public.team_runtime_teamrun AS team_run
     WHERE team_run.id = p_team_run_id
       AND team_run.organization_id = p_organization_id
       AND team_run.mandate_id = p_mandate_id
       AND team_run.execution_mode = 'LIVE'
       AND team_run.simulation IS FALSE
       AND team_run.scenario_id IS NULL
       AND team_run.status = 'RUNNING';
    IF target_binding_id IS NULL THEN
        RETURN false;
    END IF;

    PERFORM 1
      FROM public.team_runtime_teamruntimebinding AS binding
     WHERE binding.id = target_binding_id
       AND binding.organization_id = p_organization_id
       AND binding.mandate_id = p_mandate_id
       AND binding.execution_mode = 'LIVE'
       AND binding.simulation IS FALSE
       AND binding.scenario_id IS NULL
       AND binding.execution_profile = 'LIVE_SHADOW'
     FOR UPDATE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    PERFORM 1
      FROM public.team_runtime_teamrun AS team_run
      JOIN public.team_runtime_teamruntimebinding AS binding
        ON binding.id = team_run.runtime_binding_id
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = team_run.mandate_id
     WHERE team_run.id = p_team_run_id
       AND team_run.organization_id = p_organization_id
       AND team_run.mandate_id = p_mandate_id
       AND team_run.runtime_binding_id = target_binding_id
       AND team_run.team_id = binding.team_id
       AND team_run.team_id = mandate.company_growth_team_id
       AND binding.team_id = mandate.company_growth_team_id
       AND team_run.execution_mode = 'LIVE'
       AND team_run.simulation IS FALSE
       AND team_run.scenario_id IS NULL
       AND team_run.status = 'RUNNING'
       AND team_run.mandate_version = mandate.version
       AND mandate.organization_id = p_organization_id
       AND mandate.execution_mode = 'LIVE'
       AND binding.organization_id = p_organization_id
       AND binding.mandate_id = p_mandate_id
       AND binding.execution_mode = 'LIVE'
       AND binding.simulation IS FALSE
       AND binding.scenario_id IS NULL
       AND binding.execution_profile = 'LIVE_SHADOW'
       AND binding.mandate_version = mandate.version
     FOR UPDATE OF team_run;
    IF NOT FOUND THEN
        RETURN false;
    END IF;

    RETURN NOT EXISTS (
        SELECT 1
          FROM public.market_research_searchrun AS search_run
         WHERE search_run.mandate_id = p_mandate_id
    ) AND NOT EXISTS (
        SELECT 1
          FROM public.market_research_sourcefetchattempt AS fetch_attempt
          JOIN public.market_research_searchrun AS fetch_search_run
            ON fetch_search_run.id = fetch_attempt.search_run_id
         WHERE fetch_search_run.mandate_id = p_mandate_id
    );
END;
$function$;
"""


def _quote(schema_editor, identifier: str) -> str:
    return schema_editor.connection.ops.quote_name(identifier)


def create_exact_preparation_absence_capability(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    grantees = ", ".join(_quote(schema_editor, role) for role in NON_OWNER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(CREATE_CAPABILITY_SQL)
        cursor.execute(f"REVOKE ALL ON FUNCTION {CAPABILITY_FUNCTION} FROM PUBLIC, {grantees}")
        cursor.execute(
            "SELECT DISTINCT role.rolname "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "CROSS JOIN LATERAL aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "JOIN pg_roles AS role ON role.oid = acl.grantee "
            "WHERE namespace.nspname = 'public' "
            "AND proc.oid = %s::regprocedure "
            "AND acl.privilege_type = 'EXECUTE' "
            "AND acl.grantee <> proc.proowner",
            [CAPABILITY_FUNCTION],
        )
        for (role_name,) in cursor.fetchall():
            cursor.execute(
                f"REVOKE ALL ON FUNCTION {CAPABILITY_FUNCTION} "
                f"FROM {_quote(schema_editor, role_name)}"
            )
        cursor.execute(
            f"GRANT EXECUTE ON FUNCTION {CAPABILITY_FUNCTION} "
            f"TO {_quote(schema_editor, LIVE_WORKER_ROLE)}"
        )


def drop_exact_preparation_absence_capability(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    grantees = ", ".join(_quote(schema_editor, role) for role in NON_OWNER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE ALL ON FUNCTION {CAPABILITY_FUNCTION} FROM PUBLIC, {grantees}")
        cursor.execute(f"DROP FUNCTION {CAPABILITY_FUNCTION}")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0039_live_worker_monotonic_clock_capability"),
    ]

    operations = [
        migrations.RunPython(
            create_exact_preparation_absence_capability,
            drop_exact_preparation_absence_capability,
        ),
    ]
