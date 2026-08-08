from django.db import migrations

FORWARD_SQL = """
REVOKE UPDATE (last_domain_revision)
ON TABLE public.team_runtime_teamruntimebinding
FROM showra_growth_dry_run, showra_growth_sandbox, showra_growth_live;
"""


REVERSE_SQL = """
-- Fail closed: a rollback must not restore Worker control over the command revision.
REVOKE UPDATE (last_domain_revision)
ON TABLE public.team_runtime_teamruntimebinding
FROM showra_growth_dry_run, showra_growth_sandbox, showra_growth_live;
"""


def revoke_domain_revision(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)


def keep_domain_revision_revoked(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0007_agent_artifact_execution_context_trigger"),
    ]

    operations = [
        migrations.RunPython(revoke_domain_revision, keep_domain_revision_revoked),
    ]
