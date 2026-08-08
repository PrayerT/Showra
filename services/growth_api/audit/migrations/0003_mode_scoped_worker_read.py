from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

READ_TABLES = ("audit_auditevent",)


def install_mode_scoped_worker_read(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    table = quote(READ_TABLES[0])
    with schema_editor.connection.cursor() as cursor:
        for role, mode in MODE_ROLES.items():
            role_sql = quote(role)
            policy_sql = quote(f"growth_mode_{mode.lower()}_read")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table}")
            cursor.execute(
                f"CREATE POLICY {policy_sql} ON {table} "
                f"FOR SELECT TO {role_sql} "
                f"USING (execution_mode = '{mode}')"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table} TO {role_sql}")


def remove_mode_scoped_worker_read(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    table = quote(READ_TABLES[0])
    with schema_editor.connection.cursor() as cursor:
        for role, mode in MODE_ROLES.items():
            role_sql = quote(role)
            policy_sql = quote(f"growth_mode_{mode.lower()}_read")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table}")
            cursor.execute(f"REVOKE SELECT ON TABLE {table} FROM {role_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0002_mode_scoped_worker_insert"),
    ]

    operations = [
        migrations.RunPython(
            install_mode_scoped_worker_read,
            remove_mode_scoped_worker_read,
        ),
    ]
