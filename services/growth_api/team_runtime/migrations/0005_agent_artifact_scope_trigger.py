from django.db import migrations

FORWARD_SQL = """
CREATE OR REPLACE FUNCTION public.growth_enforce_agent_artifact_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.team_runtime_teamrun AS run
     WHERE run.id = NEW.team_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = NEW.execution_mode;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'AgentArtifact TeamRun scope mismatch'
            USING ERRCODE = '23503';
    END IF;

    PERFORM 1
      FROM public.team_runtime_teamworkitem AS item
     WHERE item.id = NEW.work_item_id
       AND item.team_run_id = NEW.team_run_id
       AND item.organization_id = NEW.organization_id
       AND item.execution_mode = NEW.execution_mode;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'AgentArtifact WorkItem scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_agent_artifact_scope
    ON public.team_runtime_agentartifact;
CREATE TRIGGER growth_agent_artifact_scope
BEFORE INSERT OR UPDATE OF
    organization_id, execution_mode, team_run_id, work_item_id
ON public.team_runtime_agentartifact
FOR EACH ROW
EXECUTE FUNCTION public.growth_enforce_agent_artifact_scope();

GRANT INSERT ON TABLE public.team_runtime_agentartifact TO
    showra_growth_dry_run,
    showra_growth_sandbox,
    showra_growth_live;
"""


REVERSE_SQL = """
REVOKE INSERT ON TABLE public.team_runtime_agentartifact FROM
    showra_growth_dry_run,
    showra_growth_sandbox,
    showra_growth_live;
DROP TRIGGER IF EXISTS growth_agent_artifact_scope
    ON public.team_runtime_agentartifact;
DROP FUNCTION IF EXISTS public.growth_enforce_agent_artifact_scope();
"""


def install_scope_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)


def remove_scope_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0004_mode_role_least_privilege"),
    ]

    operations = [
        migrations.RunPython(install_scope_trigger, remove_scope_trigger),
    ]
