from django.db import migrations

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)

TABLE = "journeys_deliveryattempt"
COLUMN = "provider_receipt_hash"


def grant_provider_receipt_hash_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"GRANT UPDATE ({quote(COLUMN)}) ON TABLE {quote(TABLE)} TO {roles}")


def revoke_provider_receipt_hash_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE UPDATE ({quote(COLUMN)}) ON TABLE {quote(TABLE)} FROM {roles}")


class Migration(migrations.Migration):
    dependencies = [("journeys", "0010_delivery_provider_receipt_hash")]

    operations = [
        migrations.RunPython(
            grant_provider_receipt_hash_update,
            revoke_provider_receipt_hash_update,
        )
    ]
