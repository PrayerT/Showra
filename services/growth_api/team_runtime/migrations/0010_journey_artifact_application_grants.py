from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)

READ_TABLES = ("team_runtime_artifactapplication",)
INSERT_TABLES = ("team_runtime_artifactapplication",)

FORWARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_artifact_application_scope()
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
        OLD.scenario_id,
        OLD.correlation_id,
        OLD.artifact_id,
        OLD.application_type,
        OLD.target_entity_type,
        OLD.target_entity_id,
        OLD.target_version,
        OLD.application_service_version,
        OLD.policy_version,
        OLD.applied_at
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id,
        NEW.correlation_id,
        NEW.artifact_id,
        NEW.application_type,
        NEW.target_entity_type,
        NEW.target_entity_id,
        NEW.target_version,
        NEW.application_service_version,
        NEW.policy_version,
        NEW.applied_at
    ) THEN
        RAISE EXCEPTION 'ArtifactApplication ledger fields are immutable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM public.team_runtime_agentartifact AS artifact
     WHERE artifact.id = NEW.artifact_id
       AND artifact.organization_id = NEW.organization_id
       AND artifact.execution_mode = NEW.execution_mode
       AND artifact.simulation IS NOT DISTINCT FROM NEW.simulation
       AND artifact.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND artifact.correlation_id = NEW.correlation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ArtifactApplication execution context mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_artifact_application_scope
    ON public.team_runtime_artifactapplication;
CREATE TRIGGER growth_artifact_application_scope
BEFORE INSERT OR UPDATE ON public.team_runtime_artifactapplication
FOR EACH ROW
EXECUTE FUNCTION public.growth_enforce_artifact_application_scope();
"""

REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS growth_artifact_application_scope
    ON public.team_runtime_artifactapplication;
DROP FUNCTION IF EXISTS public.growth_enforce_artifact_application_scope();
"""


def install_journey_artifact_application_access(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
    table_sql = quote("team_runtime_artifactapplication")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)
        cursor.execute(f"GRANT SELECT, INSERT ON TABLE {table_sql} TO {roles_sql}")


def remove_journey_artifact_application_access(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
    table_sql = quote("team_runtime_artifactapplication")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE SELECT, INSERT ON TABLE {table_sql} FROM {roles_sql}")
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [("team_runtime", "0009_grant_worker_recovery_accounting")]

    operations = [
        migrations.RunPython(
            install_journey_artifact_application_access,
            remove_journey_artifact_application_access,
        )
    ]
