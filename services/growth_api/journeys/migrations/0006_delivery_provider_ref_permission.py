from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)


def grant_provider_delivery_ref_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    table = quote("journeys_deliveryattempt")
    column = quote("provider_delivery_ref")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"GRANT UPDATE ({column}) ON TABLE {table} TO {roles}")


def revoke_provider_delivery_ref_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    table = quote("journeys_deliveryattempt")
    column = quote("provider_delivery_ref")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE UPDATE ({column}) ON TABLE {table} FROM {roles}")


class Migration(migrations.Migration):
    dependencies = [("journeys", "0005_channel_provider_scenario_ref")]

    operations = [
        migrations.RunPython(
            grant_provider_delivery_ref_update,
            revoke_provider_delivery_ref_update,
        )
    ]
