from django.db import migrations, models

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)


INSTALL_FENCE_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_delivery_authorization_fence_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'PREPARED'
           OR NEW.authorization_fence <> ''
           OR NEW.authorization_fence_version <> 0
           OR NEW.authorization_fence_document <> '{}'::jsonb THEN
            RAISE EXCEPTION 'DeliveryAttempt must start PREPARED without authorization evidence'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'PREPARED' AND NEW.status = 'SUBMITTED' THEN
        IF OLD.authorization_fence <> ''
           OR OLD.authorization_fence_version <> 0
           OR OLD.authorization_fence_document <> '{}'::jsonb
           OR NEW.authorization_fence_version <> 2
           OR jsonb_typeof(NEW.authorization_fence_document) <> 'object'
           OR NEW.authorization_fence_document = '{}'::jsonb
           OR NEW.authorization_fence_document->>'schema_version'
                IS DISTINCT FROM 'showra.growth.delivery-authorization-fence.v2'
           OR NEW.authorization_fence_document->>'attempt_id'
                IS DISTINCT FROM NEW.id::text
           OR NEW.authorization_fence_document->>'organization_id'
                IS DISTINCT FROM NEW.organization_id::text
           OR NEW.authorization_fence_document->>'execution_mode'
                IS DISTINCT FROM NEW.execution_mode
           OR NEW.authorization_fence !~ '^sha256:[0-9a-f]{64}$' THEN
            RAISE EXCEPTION 'PREPARED to SUBMITTED requires one complete authorization fence v2'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF ROW(
        OLD.authorization_fence,
        OLD.authorization_fence_version,
        OLD.authorization_fence_document
    ) IS DISTINCT FROM ROW(
        NEW.authorization_fence,
        NEW.authorization_fence_version,
        NEW.authorization_fence_document
    ) THEN
        RAISE EXCEPTION 'Delivery authorization fence is immutable after first submission'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_delivery_authorization_fence_v2
    ON public.journeys_deliveryattempt;
CREATE TRIGGER growth_delivery_authorization_fence_v2
BEFORE INSERT OR UPDATE ON public.journeys_deliveryattempt
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_delivery_authorization_fence_v2();
"""


REMOVE_FENCE_GUARD_SQL = r"""
DROP TRIGGER IF EXISTS growth_delivery_authorization_fence_v2
    ON public.journeys_deliveryattempt;
DROP FUNCTION IF EXISTS public.growth_enforce_delivery_authorization_fence_v2();
"""


def install_fence_guard_and_permissions(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(INSTALL_FENCE_GUARD_SQL)
        cursor.execute(
            f"GRANT UPDATE ({quote('authorization_fence_version')}, "
            f"{quote('authorization_fence_document')}) "
            f"ON TABLE {quote('journeys_deliveryattempt')} TO {roles}"
        )


def remove_fence_guard_and_permissions(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    roles = ", ".join(quote(role) for role in MODE_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"REVOKE UPDATE ({quote('authorization_fence_version')}, "
            f"{quote('authorization_fence_document')}) "
            f"ON TABLE {quote('journeys_deliveryattempt')} FROM {roles}"
        )
        cursor.execute(REMOVE_FENCE_GUARD_SQL)


class Migration(migrations.Migration):
    dependencies = [("journeys", "0012_scope_provider_event_id_to_organization")]

    operations = [
        migrations.AddField(
            model_name="deliveryattempt",
            name="authorization_fence_version",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="deliveryattempt",
            name="authorization_fence_document",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(
            install_fence_guard_and_permissions,
            remove_fence_guard_and_permissions,
        ),
    ]
