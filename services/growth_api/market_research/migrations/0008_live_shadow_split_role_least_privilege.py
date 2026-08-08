from django.db import migrations

LEGACY_LIVE_ROLE = "showra_growth_live"
NETWORK_ROLE = "showra_growth_live_shadow_network"
LEDGER_ROLE = "showra_growth_live_shadow_ledger"
VALIDATED_ROLES = (LEGACY_LIVE_ROLE, NETWORK_ROLE, LEDGER_ROLE)
SPLIT_ROLES = (NETWORK_ROLE, LEDGER_ROLE)

TENANT_TABLES = (
    "market_research_searchproviderbinding",
    "market_research_liveshadowstudy",
    "market_research_searchrun",
    "market_research_searchattempt",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_legalentityidentity",
    "market_research_legalentityalias",
    "market_research_buyersignalobservation",
    "market_research_shadowqualificationdecision",
    "market_research_liveshadowstrategydecision",
    "market_research_qualificationevidencelink",
)
GLOBAL_QUOTA_TABLE = "market_research_liveproviderquotawindow"

# A network Activity receives only the already-reserved, immutable execution
# request. Even inside that one table it cannot read quota/cost accounting,
# reservation internals, provider receipts, or terminal outcome fields.
NETWORK_READ_COLUMNS = {
    "market_research_searchattempt": (
        "id",
        "organization_id",
        "execution_mode",
        "simulation",
        "status",
        "network_started_at",
        "execution_request_document",
        "execution_request_hash",
        "request_nonce",
        "query_hash",
    ),
}
NETWORK_READ_TABLES = tuple(NETWORK_READ_COLUMNS)

LEDGER_UPDATE_COLUMNS = {
    "market_research_liveshadowstudy": (
        "reserved_cost_micros",
        "charged_cost_micros",
        "updated_at",
    ),
    "market_research_searchrun": (
        "output_cursor",
        "status",
        "page_count",
        "candidate_count",
        "error_code",
        "completed_at",
        "updated_at",
    ),
    "market_research_searchattempt": (
        "status",
        "network_started_at",
        "completed_at",
        "quota_released_at",
        "charged_cost_micros",
        "error_code",
        "updated_at",
    ),
    "market_research_searchcandidateobservation": (
        "resolved_identity_id",
        "updated_at",
    ),
}
GLOBAL_QUOTA_UPDATE_COLUMNS = (
    "reserved_request_count",
    "consumed_request_count",
    "reserved_cost_micros",
    "charged_cost_micros",
    "updated_at",
)

# These are the only non-market-research rows required to establish and
# repeatedly re-check immutable LIVE Shadow lineage in the ledger service.
LINEAGE_POLICY_CONDITIONS = {
    "portfolio_productsnapshot": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
    "portfolio_portfoliosnapshot": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
    "team_runtime_teamruntimebinding": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
    "team_runtime_teamrun": (
        "execution_mode = 'LIVE' AND NOT simulation AND "
        "organization_id = public.growth_live_shadow_organization_id()"
    ),
    "teams_growthmandate": (
        "execution_mode = 'LIVE' AND organization_id = public.growth_live_shadow_organization_id()"
    ),
}
SHARED_LINEAGE_READ_TABLES = ("organizations_organization",)

JOURNEY_FORBIDDEN_TABLES = (
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_deliveryattempt",
)

TENANT_SCOPE_SQL = (
    "execution_mode = 'LIVE' AND NOT simulation AND "
    "organization_id = public.growth_live_shadow_organization_id()"
)
GLOBAL_QUOTA_SCOPE_SQL = "execution_mode = 'LIVE' AND NOT simulation"

ORGANIZATION_CONTEXT_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_live_shadow_organization_id()
RETURNS uuid
LANGUAGE sql
STABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT CASE
        WHEN current_setting('showra.organization_id', true) ~
             '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        THEN current_setting('showra.organization_id', true)::uuid
        ELSE NULL::uuid
    END
$$;
"""


def _available_roles(cursor):
    cursor.execute(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
        "rolinherit, rolreplication, rolbypassrls, rolcanlogin "
        "FROM pg_roles WHERE rolname = ANY(%s)",
        [list(VALIDATED_ROLES)],
    )
    return {row[0]: row[1:] for row in cursor.fetchall()}


def _unsafe_role_memberships(cursor):
    cursor.execute(
        "SELECT member_role.rolname, granted_role.rolname "
        "FROM pg_auth_members AS membership "
        "JOIN pg_roles AS member_role ON member_role.oid = membership.member "
        "JOIN pg_roles AS granted_role ON granted_role.oid = membership.roleid "
        "WHERE member_role.rolname = ANY(%s)",
        [list(SPLIT_ROLES)],
    )
    return tuple(cursor.fetchall())


def _drop_policy(cursor, quote, *, table: str, policy: str) -> None:
    cursor.execute(f"DROP POLICY IF EXISTS {quote(policy)} ON {quote(table)}")


def _create_tenant_policies(cursor, quote, *, table: str) -> None:
    table_sql = quote(table)
    ledger_role = quote(LEDGER_ROLE)
    _drop_policy(cursor, quote, table=table, policy="growth_market_research_live")
    for policy in (
        "growth_live_shadow_ledger_select",
        "growth_live_shadow_ledger_insert",
        "growth_live_shadow_ledger_update",
        "growth_live_shadow_network_select",
    ):
        _drop_policy(cursor, quote, table=table, policy=policy)

    cursor.execute(
        f"CREATE POLICY {quote('growth_live_shadow_ledger_select')} ON {table_sql} "
        f"FOR SELECT TO {ledger_role} USING ({TENANT_SCOPE_SQL})"
    )
    cursor.execute(
        f"CREATE POLICY {quote('growth_live_shadow_ledger_insert')} ON {table_sql} "
        f"FOR INSERT TO {ledger_role} WITH CHECK ({TENANT_SCOPE_SQL})"
    )
    if table in LEDGER_UPDATE_COLUMNS:
        cursor.execute(
            f"CREATE POLICY {quote('growth_live_shadow_ledger_update')} ON {table_sql} "
            f"FOR UPDATE TO {ledger_role} USING ({TENANT_SCOPE_SQL}) "
            f"WITH CHECK ({TENANT_SCOPE_SQL})"
        )
    if table in NETWORK_READ_TABLES:
        cursor.execute(
            f"CREATE POLICY {quote('growth_live_shadow_network_select')} ON {table_sql} "
            f"FOR SELECT TO {quote(NETWORK_ROLE)} USING ({TENANT_SCOPE_SQL})"
        )


def _create_global_quota_policies(cursor, quote) -> None:
    table_sql = quote(GLOBAL_QUOTA_TABLE)
    ledger_role = quote(LEDGER_ROLE)
    _drop_policy(
        cursor,
        quote,
        table=GLOBAL_QUOTA_TABLE,
        policy="growth_market_research_live",
    )
    for command in ("select", "insert", "update"):
        _drop_policy(
            cursor,
            quote,
            table=GLOBAL_QUOTA_TABLE,
            policy=f"growth_live_shadow_quota_{command}",
        )
    cursor.execute(
        f"CREATE POLICY {quote('growth_live_shadow_quota_select')} ON {table_sql} "
        f"FOR SELECT TO {ledger_role} USING ({GLOBAL_QUOTA_SCOPE_SQL})"
    )
    cursor.execute(
        f"CREATE POLICY {quote('growth_live_shadow_quota_insert')} ON {table_sql} "
        f"FOR INSERT TO {ledger_role} WITH CHECK ({GLOBAL_QUOTA_SCOPE_SQL})"
    )
    cursor.execute(
        f"CREATE POLICY {quote('growth_live_shadow_quota_update')} ON {table_sql} "
        f"FOR UPDATE TO {ledger_role} USING ({GLOBAL_QUOTA_SCOPE_SQL}) "
        f"WITH CHECK ({GLOBAL_QUOTA_SCOPE_SQL})"
    )


def install_live_shadow_split_role_least_privilege(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        if set(roles) != set(VALIDATED_ROLES):
            missing = sorted(set(VALIDATED_ROLES) - set(roles))
            raise RuntimeError(
                "LIVE Shadow split roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        safe_attributes = (False, False, False, False, False, False, True)
        unsafe = sorted(role for role, attributes in roles.items() if attributes != safe_attributes)
        if unsafe:
            raise RuntimeError("LIVE Shadow split roles are not fail-closed: " + ", ".join(unsafe))
        unsafe_memberships = _unsafe_role_memberships(cursor)
        if unsafe_memberships:
            raise RuntimeError("LIVE Shadow split roles must not inherit any database role")

        cursor.execute(ORGANIZATION_CONTEXT_SQL)
        split_roles_sql = ", ".join(quote(role) for role in SPLIT_ROLES)
        all_roles_sql = ", ".join(quote(role) for role in VALIDATED_ROLES)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {split_roles_sql}")

        for table in TENANT_TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {all_roles_sql}")
            _create_tenant_policies(cursor, quote, table=table)
            cursor.execute(f"GRANT SELECT, INSERT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")

        for table, columns in LEDGER_UPDATE_COLUMNS.items():
            columns_sql = ", ".join(quote(column) for column in columns)
            cursor.execute(
                f"GRANT UPDATE ({columns_sql}) ON TABLE {quote(table)} TO {quote(LEDGER_ROLE)}"
            )
        for table, columns in NETWORK_READ_COLUMNS.items():
            columns_sql = ", ".join(quote(column) for column in columns)
            cursor.execute(
                f"GRANT SELECT ({columns_sql}) ON TABLE {quote(table)} TO {quote(NETWORK_ROLE)}"
            )

        quota_sql = quote(GLOBAL_QUOTA_TABLE)
        cursor.execute(f"ALTER TABLE {quota_sql} ENABLE ROW LEVEL SECURITY")
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quota_sql} FROM {all_roles_sql}")
        _create_global_quota_policies(cursor, quote)
        cursor.execute(f"GRANT SELECT, INSERT ON TABLE {quota_sql} TO {quote(LEDGER_ROLE)}")
        quota_columns_sql = ", ".join(quote(column) for column in GLOBAL_QUOTA_UPDATE_COLUMNS)
        cursor.execute(
            f"GRANT UPDATE ({quota_columns_sql}) ON TABLE {quota_sql} TO {quote(LEDGER_ROLE)}"
        )

        for table, condition in LINEAGE_POLICY_CONDITIONS.items():
            table_sql = quote(table)
            policy = "growth_live_shadow_ledger_lineage_select"
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {split_roles_sql}")
            _drop_policy(cursor, quote, table=table, policy=policy)
            cursor.execute(
                f"CREATE POLICY {quote(policy)} ON {table_sql} FOR SELECT "
                f"TO {quote(LEDGER_ROLE)} USING ({condition})"
            )
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")
        for table in SHARED_LINEAGE_READ_TABLES:
            table_sql = quote(table)
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {split_roles_sql}")
            cursor.execute(f"GRANT SELECT ON TABLE {table_sql} TO {quote(LEDGER_ROLE)}")

        for table in JOURNEY_FORBIDDEN_TABLES:
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {split_roles_sql}")


def remove_live_shadow_split_roles_fail_closed(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles = _available_roles(cursor)
        available_split_roles = tuple(role for role in SPLIT_ROLES if role in roles)
        available_roles = tuple(role for role in VALIDATED_ROLES if role in roles)
        if not available_roles:
            return
        available_roles_sql = ", ".join(quote(role) for role in available_roles)
        for table in TENANT_TABLES:
            cursor.execute(
                f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {available_roles_sql}"
            )
            for policy in (
                "growth_live_shadow_ledger_select",
                "growth_live_shadow_ledger_insert",
                "growth_live_shadow_ledger_update",
                "growth_live_shadow_network_select",
            ):
                _drop_policy(cursor, quote, table=table, policy=policy)
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON TABLE {quote(GLOBAL_QUOTA_TABLE)} FROM {available_roles_sql}"
        )
        for command in ("select", "insert", "update"):
            _drop_policy(
                cursor,
                quote,
                table=GLOBAL_QUOTA_TABLE,
                policy=f"growth_live_shadow_quota_{command}",
            )
        if available_split_roles:
            split_roles_sql = ", ".join(quote(role) for role in available_split_roles)
            for table in LINEAGE_POLICY_CONDITIONS:
                cursor.execute(
                    f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {split_roles_sql}"
                )
                _drop_policy(
                    cursor,
                    quote,
                    table=table,
                    policy="growth_live_shadow_ledger_lineage_select",
                )
            for table in (*SHARED_LINEAGE_READ_TABLES, *JOURNEY_FORBIDDEN_TABLES):
                cursor.execute(
                    f"REVOKE ALL PRIVILEGES ON TABLE {quote(table)} FROM {split_roles_sql}"
                )
            cursor.execute(f"REVOKE USAGE ON SCHEMA public FROM {split_roles_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0007_searchattempt_reservation_document_and_more"),
    ]

    operations = [
        migrations.RunPython(
            install_live_shadow_split_role_least_privilege,
            remove_live_shadow_split_roles_fail_closed,
        ),
    ]
