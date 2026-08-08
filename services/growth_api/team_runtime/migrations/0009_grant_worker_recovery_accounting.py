from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)


def grant_recovery_accounting(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
    table = quote("team_runtime_teamrun")
    column = quote("recovery_count")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"GRANT UPDATE ({column}) ON TABLE {table} TO {roles_sql}")


def revoke_recovery_accounting(apps, schema_editor):
    """Rollback remains least-privilege by removing the newly added grant."""

    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
    table = quote("team_runtime_teamrun")
    column = quote("recovery_count")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE UPDATE ({column}) ON TABLE {table} FROM {roles_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0008_revoke_worker_domain_revision"),
    ]

    operations = [
        migrations.RunPython(grant_recovery_accounting, revoke_recovery_accounting),
    ]
