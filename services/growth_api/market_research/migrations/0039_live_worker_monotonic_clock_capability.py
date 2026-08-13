from django.db import migrations

MONOTONIC_CLOCK_FUNCTION = "public.growth_live_shadow_monotonic_now()"
LIVE_WORKER_ROLE = "showra_growth_live"
NON_OWNER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    LIVE_WORKER_ROLE,
    "showra_growth_live_shadow_network",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_broker",
)


def _quote(schema_editor, identifier: str) -> str:
    return schema_editor.connection.ops.quote_name(identifier)


def grant_live_worker_clock_capability(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    grantees = ", ".join(_quote(schema_editor, role) for role in NON_OWNER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        # Rebuild the whole non-owner ACL so a prior PUBLIC/default grant cannot
        # silently broaden the clock capability on an upgraded database.
        cursor.execute(f"REVOKE ALL ON FUNCTION {MONOTONIC_CLOCK_FUNCTION} FROM PUBLIC, {grantees}")
        cursor.execute(
            f"GRANT EXECUTE ON FUNCTION {MONOTONIC_CLOCK_FUNCTION} "
            f"TO {_quote(schema_editor, LIVE_WORKER_ROLE)}"
        )


def revoke_live_worker_clock_capability(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"REVOKE ALL ON FUNCTION {MONOTONIC_CLOCK_FUNCTION} "
            f"FROM {_quote(schema_editor, LIVE_WORKER_ROLE)}"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0038_related_entity_short_name_validation_v1"),
    ]

    operations = [
        migrations.RunPython(
            grant_live_worker_clock_capability,
            revoke_live_worker_clock_capability,
        ),
    ]
