"""Control-plane-private RLS for the Agent-maintained direction ledger.

The discovery-chain receipts and the tenant source-admission ledger added in
0043..0049 are LIVE Shadow rows written by the control plane.  No Worker
identity may read them directly; they live in the same control-plane-private
category as opaque locator capabilities and use the same tenant-scoped public
policy that keeps Worker roles out while allowing the owning control-plane role
to operate through RLS.
"""

from __future__ import annotations

from django.db import migrations

TABLES = (
    "market_research_downstreammatchreceipt",
    "market_research_b2bdirectoryevidence",
    "market_research_websiteattributionevidence",
    "market_research_downstreamtargetdispatchintent",
    "market_research_researchsourceadmission",
)

WORKER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)

POLICY_NAMES = {
    "market_research_downstreammatchreceipt": "growth_downstream_match_control_plane",
    "market_research_b2bdirectoryevidence": "growth_b2b_directory_control_plane",
    "market_research_websiteattributionevidence": "growth_website_attribution_control_plane",
    "market_research_downstreamtargetdispatchintent": "growth_downstream_dispatch_control_plane",
    "market_research_researchsourceadmission": "growth_research_source_admission_control_plane",
}

TENANT_SCOPE_EXPRESSION = (
    "execution_mode = 'LIVE' AND NOT simulation "
    "AND organization_id = CASE "
    "WHEN current_setting('showra.organization_id', true) ~ "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
    "THEN current_setting('showra.organization_id', true)::uuid "
    "ELSE NULL::uuid END"
)


def install_control_plane_private_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles_sql = ", ".join(quote(role) for role in WORKER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            table_sql = quote(table)
            policy = POLICY_NAMES[table]
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table_sql} FORCE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
            cursor.execute(f"DROP POLICY IF EXISTS {quote(policy)} ON {table_sql}")
            cursor.execute(
                f"CREATE POLICY {quote(policy)} ON {table_sql} "
                f"FOR ALL TO PUBLIC USING ({TENANT_SCOPE_EXPRESSION}) "
                f"WITH CHECK ({TENANT_SCOPE_EXPRESSION})"
            )


def remove_control_plane_private_rls(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            table_sql = quote(table)
            policy = POLICY_NAMES[table]
            cursor.execute(f"DROP POLICY IF EXISTS {quote(policy)} ON {table_sql}")
            cursor.execute(f"ALTER TABLE {table_sql} NO FORCE ROW LEVEL SECURITY")
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0049_research_source_admission_executable_binding"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.RunPython(
            install_control_plane_private_rls,
            remove_control_plane_private_rls,
        )
    ]
