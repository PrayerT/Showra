from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)

TABLE = "team_runtime_teamrun"


def grant_program_supervisor_team_run_insert(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"GRANT INSERT ON TABLE {quote(TABLE)} TO {roles}")


def revoke_program_supervisor_team_run_insert(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE INSERT ON TABLE {quote(TABLE)} FROM {roles}")


class Migration(migrations.Migration):
    dependencies = [("team_runtime", "0010_journey_artifact_application_grants")]

    operations = [
        migrations.RunPython(
            grant_program_supervisor_team_run_insert,
            revoke_program_supervisor_team_run_insert,
        )
    ]
