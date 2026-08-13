from django.db import migrations

LIVE_ROLE = "showra_growth_live"

# ProductTruth consumes these control-plane facts read-only.  Catalog
# reconciliation/polling remains owner-backed Celery work; the LIVE Worker must
# never receive INSERT/UPDATE on the Catalog projection tables.
READ_TABLES = (
    "organizations_membership",
    "portfolio_catalogportfoliosyncstate",
    "team_runtime_idempotencyrecord",
)

INSERT_TABLES = ("team_runtime_idempotencyrecord",)

UPDATE_COLUMNS = {
    # The formal SourceVerifier persists its proposal as PRODUCED and only the
    # deterministic application stage may accept it.  Keep that transition
    # column-scoped; every other Artifact field remains immutable to the LIVE
    # Worker.
    "team_runtime_agentartifact": (
        "status",
        "updated_at",
    ),
    "team_runtime_idempotencyrecord": (
        "status",
        "target_entity_id",
        "result_ref",
        "error_code",
        "started_at",
        "completed_at",
        "expires_at",
        "updated_at",
    ),
    # PortfolioSnapshot and TeamRun form an intentional nullable back-reference:
    # create the run, insert its snapshot, then attach the frozen snapshot ref.
    "team_runtime_teamrun": ("portfolio_snapshot_id",),
}


def _assert_live_role_is_fail_closed(cursor) -> None:
    cursor.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, "
        "rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = %s",
        [LIVE_ROLE],
    )
    if cursor.fetchone() != (False, False, False, False, False, False, True):
        raise RuntimeError(f"Growth LIVE role is missing or not fail-closed: {LIVE_ROLE}")


def grant_live_product_truth_worker_permissions(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    role = quote(LIVE_ROLE)
    with schema_editor.connection.cursor() as cursor:
        _assert_live_role_is_fail_closed(cursor)
        read_tables = ", ".join(quote(table) for table in READ_TABLES)
        insert_tables = ", ".join(quote(table) for table in INSERT_TABLES)
        cursor.execute(f"GRANT SELECT ON TABLE {read_tables} TO {role}")
        cursor.execute(f"GRANT INSERT ON TABLE {insert_tables} TO {role}")
        for table, columns in UPDATE_COLUMNS.items():
            quoted_columns = ", ".join(quote(column) for column in columns)
            cursor.execute(f"GRANT UPDATE ({quoted_columns}) ON TABLE {quote(table)} TO {role}")


def revoke_live_product_truth_worker_permissions(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    role = quote(LIVE_ROLE)
    with schema_editor.connection.cursor() as cursor:
        for table, columns in UPDATE_COLUMNS.items():
            quoted_columns = ", ".join(quote(column) for column in columns)
            cursor.execute(f"REVOKE UPDATE ({quoted_columns}) ON TABLE {quote(table)} FROM {role}")
        insert_tables = ", ".join(quote(table) for table in INSERT_TABLES)
        read_tables = ", ".join(quote(table) for table in READ_TABLES)
        cursor.execute(f"REVOKE INSERT ON TABLE {insert_tables} FROM {role}")
        cursor.execute(f"REVOKE SELECT ON TABLE {read_tables} FROM {role}")


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0002_add_operator_role"),
        ("portfolio", "0006_live_readiness_pre_mandate_ledger"),
        ("team_runtime", "0013_source_verifier_roster_v2"),
    ]

    operations = [
        migrations.RunPython(
            grant_live_product_truth_worker_permissions,
            revoke_live_product_truth_worker_permissions,
        )
    ]
