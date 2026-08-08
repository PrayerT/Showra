from django.db import migrations

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

TABLES = (
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
)

INSERT_TABLES = TABLES

UPDATE_COLUMNS = {
    "journeys_prospectjourney": (
        "account_profile",
        "evidence_refs",
        "account_gate_status",
        "account_match_score",
        "priority_band",
        "risks",
        "unknowns",
        "delivery_readiness",
        "outcome",
        "status",
        "version",
        "personalized_page_version_id",
        "latest_policy_decision_id",
        "latest_delivery_attempt_id",
        "latest_engagement_event_id",
        "followup_schedule_id",
        "handoff_id",
        "updated_at",
    ),
    "journeys_channelendpoint": (
        "validation_version",
        "status",
        "reason_codes",
        "validated_at",
        "valid_until",
        "updated_at",
    ),
    "journeys_personalizedpageversion": (
        "status",
        "ready_at",
        "disabled_at",
        "updated_at",
    ),
    "journeys_messageversion": (
        "audit_reason_codes",
        "status",
        "audited_at",
        "updated_at",
    ),
    "journeys_policydecisionrecord": (
        "status",
        "invalidated_at",
        "updated_at",
    ),
    "journeys_deliveryattempt": (
        "authorization_fence",
        "provider_receipt_ref",
        "status",
        "attempt_count",
        "error_code",
        "submitted_at",
        "completed_at",
        "updated_at",
    ),
    "journeys_suppressionentry": (
        "status",
        "revoked_by_id",
        "revoked_at",
        "updated_at",
    ),
    "journeys_followupschedule": (
        "completed_followups",
        "trigger_event_id",
        "stop_reason",
        "status",
        "updated_at",
    ),
    "journeys_handoff": (
        "priority",
        "status",
        "assigned_to_id",
        "resolution_code",
        "accepted_at",
        "resolved_at",
        "updated_at",
    ),
    "journeys_budgetreservation": (
        "status",
        "committed_at",
        "released_at",
        "updated_at",
    ),
    "journeys_frequencyreservation": (
        "status",
        "committed_at",
        "released_at",
        "updated_at",
    ),
}


def install_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(MODE_ROLES)],
        )
        available = {row[0] for row in cursor.fetchall()}
        missing = sorted(set(MODE_ROLES) - available)
        if missing:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")
        for table in TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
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
                if table in INSERT_TABLES:
                    cursor.execute(f"GRANT INSERT ON TABLE {table_sql} TO {role_sql}")
                columns = UPDATE_COLUMNS.get(table)
                if columns:
                    columns_sql = ", ".join(quote(column) for column in columns)
                    cursor.execute(
                        f"GRANT UPDATE ({columns_sql}) ON TABLE {table_sql} TO {role_sql}"
                    )


def remove_mode_isolation(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        for table in TABLES:
            table_sql = quote(table)
            for mode in MODE_ROLES.values():
                policy_sql = quote(f"growth_journey_mode_{mode.lower()}")
                cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")


class Migration(migrations.Migration):
    dependencies = [("journeys", "0001_initial")]

    operations = [migrations.RunPython(install_mode_isolation, remove_mode_isolation)]
