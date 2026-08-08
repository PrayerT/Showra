from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)

READ_TABLES = (
    "team_runtime_memoryrecord",
    "team_runtime_teamevent",
)
INSERT_TABLES = (
    "team_runtime_teamworkitem",
    "team_runtime_memoryrecord",
)
UPDATE_COLUMNS = {
    "team_runtime_teamrun": ("child_workflow_run_id", "deadline_at"),
    "team_runtime_teamworkitem": ("deadline_at", "not_before"),
    "team_runtime_memoryrecord": ("status", "updated_at"),
}


def grant_program_supervisor_child_ledger_access(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    read_tables = ", ".join(quote(table) for table in READ_TABLES)
    insert_tables = ", ".join(quote(table) for table in INSERT_TABLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"GRANT SELECT ON TABLE {read_tables} TO {roles}")
        cursor.execute(f"GRANT INSERT ON TABLE {insert_tables} TO {roles}")
        for table, columns in UPDATE_COLUMNS.items():
            quoted_columns = ", ".join(quote(column) for column in columns)
            cursor.execute(f"GRANT UPDATE ({quoted_columns}) ON TABLE {quote(table)} TO {roles}")


def revoke_program_supervisor_child_ledger_access(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    read_tables = ", ".join(quote(table) for table in READ_TABLES)
    insert_tables = ", ".join(quote(table) for table in INSERT_TABLES)
    with schema_editor.connection.cursor() as cursor:
        for table, columns in UPDATE_COLUMNS.items():
            quoted_columns = ", ".join(quote(column) for column in columns)
            cursor.execute(f"REVOKE UPDATE ({quoted_columns}) ON TABLE {quote(table)} FROM {roles}")
        cursor.execute(f"REVOKE INSERT ON TABLE {insert_tables} FROM {roles}")
        cursor.execute(f"REVOKE SELECT ON TABLE {read_tables} FROM {roles}")


class Migration(migrations.Migration):
    dependencies = [("team_runtime", "0011_program_supervisor_team_run_insert")]

    operations = [
        migrations.RunPython(
            grant_program_supervisor_child_ledger_access,
            revoke_program_supervisor_child_ledger_access,
        )
    ]
