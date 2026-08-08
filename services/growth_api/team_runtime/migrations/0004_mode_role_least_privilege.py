from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)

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

SHARED_TABLES = (
    "organizations_organization",
    "teams_companygrowthteam",
    "audit_auditevent",
)

# The dedicated mode Worker only runs the bounded Slice 1 persistence Activities.
# Control-plane APIs, Celery outbox dispatch, reconciliation, audit, and retention use
# a separate database identity and do not inherit these grants.
READ_TABLES = (
    "organizations_organization",
    "teams_companygrowthteam",
    "teams_growthmandate",
    "team_runtime_teamruntimebinding",
    "team_runtime_teamrun",
    "team_runtime_teamworkitem",
    "team_runtime_agentartifact",
    "team_runtime_runtimecommand",
)

UPDATE_COLUMNS = {
    "team_runtime_teamruntimebinding": (
        "observed_state",
        "last_heartbeat_at",
        "started_at",
        "stopped_at",
        "updated_at",
    ),
    "team_runtime_teamrun": (
        "status",
        "outcome",
        "usage",
        "result_refs",
        "error_code",
        "recovery_count",
        "started_at",
        "completed_at",
        "updated_at",
    ),
    "team_runtime_teamworkitem": (
        "status",
        "attempt_count",
        "output_artifact_ids",
        "error_code",
        "updated_at",
    ),
    "team_runtime_runtimecommand": (
        "status",
        "applied_at",
        "failed_at",
        "error_code",
        "error_details",
        "updated_at",
    ),
}

ALL_TABLES = (*SHARED_TABLES, *MODE_TABLES)


def _available_roles(cursor):
    cursor.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(%s)",
        [list(MODE_ROLES)],
    )
    return {row[0]: row[1:] for row in cursor.fetchall()}


def _revoke_all_table_access(cursor, quote, roles_sql):
    for table in ALL_TABLES:
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {roles_sql}")


def install_least_privilege(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        missing_roles = sorted(set(MODE_ROLES) - set(roles))
        if missing_roles:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing_roles)
            )
        unsafe_roles = sorted(
            role
            for role, attributes in roles.items()
            if attributes
            != (
                False,  # NOSUPERUSER
                False,  # NOCREATEDB
                False,  # NOCREATEROLE
                False,  # NOINHERIT
                False,  # NOREPLICATION
                False,  # NOBYPASSRLS
                True,  # LOGIN
            )
        )
        if unsafe_roles:
            raise RuntimeError("Growth mode roles are not fail-closed: " + ", ".join(unsafe_roles))

        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        _revoke_all_table_access(cursor, quote, roles_sql)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")

        read_tables_sql = ", ".join(quote(table) for table in READ_TABLES)
        cursor.execute(f"GRANT SELECT ON TABLE {read_tables_sql} TO {roles_sql}")

        for table, columns in UPDATE_COLUMNS.items():
            columns_sql = ", ".join(quote(column) for column in columns)
            cursor.execute(f"GRANT UPDATE ({columns_sql}) ON TABLE {quote(table)} TO {roles_sql}")


def remove_least_privilege_fail_closed(apps, schema_editor):
    """Never restore the broad grants from 0003 during a migration rollback."""

    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        available = _available_roles(cursor)
        if not available:
            return
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES if role in available)
        _revoke_all_table_access(cursor, quote, roles_sql)
        cursor.execute(f"REVOKE USAGE ON SCHEMA public FROM {roles_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
        ("team_runtime", "0003_mode_scoped_rls"),
    ]

    operations = [
        migrations.RunPython(
            install_least_privilege,
            remove_least_privilege_fail_closed,
        ),
    ]
