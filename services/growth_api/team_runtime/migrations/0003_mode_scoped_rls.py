from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

MODE_TABLES = (
    "teams_growthmandate",
    "team_runtime_teamruntimebinding",
    "team_runtime_teamrun",
    "team_runtime_teamworkitem",
    "team_runtime_agentartifact",
    "team_runtime_artifactapplication",
    "team_runtime_teamevent",
    "team_runtime_memoryrecord",
    "team_runtime_runtimecommand",
    "team_runtime_runtimeinboxmessage",
    "team_runtime_runtimeoutboxmessage",
    "team_runtime_idempotencyrecord",
)


def install_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(MODE_ROLES)],
        )
        available_roles = {row[0] for row in cursor.fetchall()}
        missing_roles = sorted(set(MODE_ROLES) - available_roles)
        if missing_roles:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing_roles)
            )

        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")

        for table in MODE_TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            # Install policies before granting any table mutation. Migration 0004
            # grants the minimal read/column-update matrix and 0005 only grants
            # Artifact INSERT after its cross-scope trigger exists.
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
            for role, mode in MODE_ROLES.items():
                policy = quote(f"growth_mode_{mode.lower()}")
                role_sql = quote(role)
                cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table_sql}")
                cursor.execute(
                    f"CREATE POLICY {policy} ON {table_sql} "
                    f"FOR ALL TO {role_sql} "
                    f"USING (execution_mode = '{mode}') "
                    f"WITH CHECK (execution_mode = '{mode}')"
                )


def remove_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table in MODE_TABLES:
            table_sql = quote(table)
            for mode in MODE_ROLES.values():
                policy = quote(f"growth_mode_{mode.lower()}")
                cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table_sql}")
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0002_initial"),
        ("teams", "0002_provision_existing_teams"),
    ]

    operations = [
        migrations.RunPython(install_mode_isolation, remove_mode_isolation),
    ]
