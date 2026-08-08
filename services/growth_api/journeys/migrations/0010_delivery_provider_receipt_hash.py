from django.db import migrations, models

import journeys.models

IMMUTABLE_FUNCTION_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_reject_delivery_receipt_hash_replacement()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF OLD.provider_receipt_hash <> ''
       AND NEW.provider_receipt_hash IS DISTINCT FROM OLD.provider_receipt_hash THEN
        RAISE EXCEPTION 'DeliveryAttempt provider receipt hash is immutable'
            USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_delivery_receipt_hash_immutable
    ON public.journeys_deliveryattempt;
CREATE TRIGGER growth_delivery_receipt_hash_immutable
BEFORE UPDATE OF provider_receipt_hash ON public.journeys_deliveryattempt
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_delivery_receipt_hash_replacement();
"""

DROP_SQL = r"""
DROP TRIGGER IF EXISTS growth_delivery_receipt_hash_immutable
    ON public.journeys_deliveryattempt;
DROP FUNCTION IF EXISTS public.growth_reject_delivery_receipt_hash_replacement();
"""


def install_immutable_receipt_hash(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(IMMUTABLE_FUNCTION_SQL)


def remove_immutable_receipt_hash(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(DROP_SQL)


class Migration(migrations.Migration):
    dependencies = [("journeys", "0009_reservation_attempt_scope_guard")]

    operations = [
        migrations.AddField(
            model_name="deliveryattempt",
            name="provider_receipt_hash",
            field=models.CharField(
                blank=True,
                max_length=71,
                validators=[journeys.models.sha256_validator],
            ),
        ),
        migrations.RunPython(
            install_immutable_receipt_hash,
            remove_immutable_receipt_hash,
        ),
    ]
