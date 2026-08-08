"""Extend the three-mode least-privilege isolation to the P4 authorization table.

``journeys_campaigndeliveryauthorization`` carries ``execution_mode`` like the
other journey tables (0002), so the Worker boot health check requires the same
row-level security posture: one per-mode policy, SELECT/INSERT for the mode
role, and UPDATE only on the columns the authorization lifecycle actually
moves (status, supersede chain, revoke fields).  The frozen document and hash
columns stay read-only.  Mirror of ``0002_mode_rls_least_privilege`` scoped to
the single new table.
"""

from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

TABLE = "journeys_campaigndeliveryauthorization"

UPDATE_COLUMNS = (
    "status",
    "superseded_by_id",
    "revoked_at",
    "revoke_reason",
    "updated_at",
)


def install_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        table_sql = quote(TABLE)
        cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
        for role, mode in MODE_ROLES.items():
            policy_sql = quote(f"growth_journey_mode_{mode.lower()}")
            role_sql = quote(role)
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
            cursor.execute(
                f"CREATE POLICY {policy_sql} ON {table_sql} "
                f"FOR ALL TO {role_sql} "
                f"USING (execution_mode = '{mode}') "
                f"WITH CHECK (execution_mode = '{mode}')"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {role_sql}")
            cursor.execute(f"GRANT INSERT ON TABLE {table_sql} TO {role_sql}")
            columns_sql = ", ".join(quote(column) for column in UPDATE_COLUMNS)
            cursor.execute(f"GRANT UPDATE ({columns_sql}) ON TABLE {table_sql} TO {role_sql}")


def remove_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        table_sql = quote(TABLE)
        for mode in MODE_ROLES.values():
            policy_sql = quote(f"growth_journey_mode_{mode.lower()}")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
        cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("journeys", "0015_campaigndeliveryauthorization"),
    ]

    operations = [
        migrations.RunPython(install_mode_isolation, remove_mode_isolation),
    ]
