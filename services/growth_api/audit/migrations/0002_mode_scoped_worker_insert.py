from django.db import migrations, models

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}


def install_mode_scoped_worker_insert(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    table = quote("audit_auditevent")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        for role, mode in MODE_ROLES.items():
            role_sql = quote(role)
            policy_sql = quote(f"growth_mode_{mode.lower()}")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table}")
            cursor.execute(
                f"CREATE POLICY {policy_sql} ON {table} "
                f"FOR INSERT TO {role_sql} "
                f"WITH CHECK (execution_mode = '{mode}')"
            )
            cursor.execute(f"GRANT INSERT ON TABLE {table} TO {role_sql}")


def remove_mode_scoped_worker_insert(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    table = quote("audit_auditevent")
    with schema_editor.connection.cursor() as cursor:
        for role, mode in MODE_ROLES.items():
            role_sql = quote(role)
            policy_sql = quote(f"growth_mode_{mode.lower()}")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table}")
            cursor.execute(f"REVOKE INSERT ON TABLE {table} FROM {role_sql}")
        cursor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
        ("team_runtime", "0010_journey_artifact_application_grants"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditevent",
            name="execution_mode",
            field=models.CharField(
                blank=True,
                choices=[
                    ("DRY_RUN", "Dry run"),
                    ("SANDBOX", "Sandbox"),
                    ("LIVE", "Live"),
                ],
                default="",
                max_length=16,
            ),
        ),
        migrations.RunPython(
            install_mode_scoped_worker_insert,
            remove_mode_scoped_worker_insert,
        ),
    ]
