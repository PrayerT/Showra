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
       AND run.execution_mode = NEW.execution_mode
       AND run.simulation IS NOT DISTINCT FROM NEW.simulation
       AND run.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND run.correlation_id = NEW.correlation_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'AgentArtifact TeamRun execution context mismatch'
            USING ERRCODE = '23503';
    END IF;

    PERFORM 1
      FROM public.team_runtime_teamworkitem AS item
     WHERE item.id = NEW.work_item_id
       AND item.team_run_id = NEW.team_run_id
       AND item.organization_id = NEW.organization_id
       AND item.execution_mode = NEW.execution_mode
       AND item.simulation IS NOT DISTINCT FROM NEW.simulation
       AND item.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND item.correlation_id = NEW.correlation_id
       AND item.assigned_role = NEW.producer_role;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'AgentArtifact WorkItem execution context mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""


REVERSE_SQL = """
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
"""


def strengthen_scope_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)


def restore_scope_trigger(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0006_agent_artifact_idempotency"),
    ]

    operations = [
        migrations.RunPython(strengthen_scope_trigger, restore_scope_trigger),
    ]
