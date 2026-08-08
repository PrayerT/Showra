from importlib import import_module

from django.db import migrations, models

INSTALL_GUARD_V2_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_current_product_snapshot_guard(
    expected_product_snapshot_id uuid,
    expected_organization_id uuid,
    expected_catalog_link_id uuid
)
RETURNS jsonb
LANGUAGE plpgsql
VOLATILE
STRICT
SECURITY DEFINER
SET search_path = pg_catalog, public
SET lock_timeout = '2s'
SET statement_timeout = '5s'
AS $$
DECLARE
    guard_version constant text := 'growth-current-product-snapshot-guard.v2';
    checked_at timestamptz := clock_timestamp();
    tenant_context text;
    capacity_valid_until timestamptz;
    frozen record;
    link_row record;
    sync_row record;
    current_row record;
BEGIN
    tenant_context := current_setting('showra.organization_id', true);
    IF tenant_context IS NULL OR tenant_context = '' THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_TENANT_CONTEXT_MISSING',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF tenant_context <> expected_organization_id::text THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_TENANT_CONTEXT_MISMATCH',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;

    SELECT product.catalog_product_id,
           product.catalog_snapshot_id,
           product.catalog_snapshot_version,
           product.sequence,
           product.contract_version,
           product.publication_status,
           product.catalog_content_hash,
           product.capacity_snapshot,
           portfolio.catalog_organization_link_id
      INTO frozen
      FROM public.portfolio_productsnapshot AS product
      JOIN public.portfolio_portfoliosnapshot AS portfolio
        ON portfolio.id = product.portfolio_snapshot_id
       AND portfolio.organization_id = expected_organization_id
       AND portfolio.execution_mode = 'LIVE'
       AND NOT portfolio.simulation
       AND portfolio.scenario_id IS NULL
     WHERE product.id = expected_product_snapshot_id
       AND product.organization_id = expected_organization_id
       AND product.execution_mode = 'LIVE'
       AND NOT product.simulation
       AND product.scenario_id IS NULL
       AND portfolio.catalog_organization_link_id = expected_catalog_link_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_SNAPSHOT_SCOPE_MISMATCH',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;

    -- Global ordering for all LIVE delivery claims and Catalog mutations:
    -- Catalog link -> sync state -> current product projection -> runtime graph.
    SELECT id, organization_id, contract_version, status
      INTO link_row
      FROM public.portfolio_catalogorganizationlink
     WHERE id = expected_catalog_link_id
       AND organization_id = expected_organization_id
     FOR UPDATE;
    IF NOT FOUND
       OR link_row.status <> 'ACTIVE'
       OR link_row.contract_version <> frozen.contract_version THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_LINK_NOT_CURRENT',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;

    SELECT id,
           catalog_organization_link_id,
           contract_version,
           status,
           last_synced_at,
           last_reconciled_at,
           last_error_code,
           last_event_cursor,
           observed_high_water_cursor,
           poll_generation,
           last_polled_at
      INTO sync_row
      FROM public.portfolio_catalogportfoliosyncstate
     WHERE organization_id = expected_organization_id
     FOR UPDATE;
    IF NOT FOUND
       OR sync_row.catalog_organization_link_id <> link_row.id
       OR sync_row.contract_version <> frozen.contract_version
       OR sync_row.status <> 'IDLE'
       OR sync_row.last_synced_at IS NULL
       OR sync_row.last_reconciled_at IS NULL
       OR sync_row.last_error_code <> '' THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_SYNC_NOT_HEALTHY',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    SELECT id,
           catalog_organization_link_id,
           catalog_product_id,
           catalog_snapshot_id,
           catalog_snapshot_version,
           sequence,
           contract_version,
           publication_status,
           content_hash,
           reconcile_required
      INTO current_row
      FROM public.portfolio_portfolioreadmodel
     WHERE organization_id = expected_organization_id
       AND catalog_product_id = frozen.catalog_product_id
     FOR UPDATE;
    -- This is the guard's linearization time: all Catalog currentness rows are
    -- now locked in the global order and remain locked through caller commit.
    checked_at := clock_timestamp();
    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_PROJECTION_MISSING',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF sync_row.observed_high_water_cursor <> sync_row.last_event_cursor THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_EVENT_HIGH_WATER_NOT_CURRENT',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at,
            'sync_state_id', sync_row.id,
            'last_event_cursor', sync_row.last_event_cursor,
            'observed_high_water_cursor', sync_row.observed_high_water_cursor,
            'poll_generation', sync_row.poll_generation
        );
    END IF;
    IF sync_row.last_polled_at IS NULL THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_EVENT_POLL_LEASE_MISSING',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at,
            'sync_state_id', sync_row.id,
            'poll_generation', sync_row.poll_generation
        );
    END IF;
    IF sync_row.last_polled_at > checked_at
       OR sync_row.last_polled_at < checked_at - interval '5 minutes' THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_EVENT_POLL_LEASE_EXPIRED',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at,
            'sync_state_id', sync_row.id,
            'last_polled_at', sync_row.last_polled_at,
            'poll_generation', sync_row.poll_generation
        );
    END IF;
    IF current_row.catalog_organization_link_id <> link_row.id THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_PROJECTION_SCOPE_MISMATCH',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF current_row.reconcile_required THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_RECONCILIATION_REQUIRED',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF current_row.catalog_snapshot_id <> frozen.catalog_snapshot_id
       OR current_row.catalog_snapshot_version <> frozen.catalog_snapshot_version
       OR current_row.sequence <> frozen.sequence
       OR current_row.contract_version <> frozen.contract_version
       OR current_row.publication_status <> frozen.publication_status
       OR current_row.content_hash <> frozen.catalog_content_hash THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF current_row.publication_status <> 'PUBLISHED' THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_NOT_PUBLISHED',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    IF frozen.capacity_snapshot->>'status' <> 'AVAILABLE' THEN
        RETURN jsonb_build_object(
            'reason_code', 'LIVE_CAPACITY_NOT_AVAILABLE',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END IF;
    BEGIN
        capacity_valid_until := (frozen.capacity_snapshot->>'valid_until')::timestamptz;
    EXCEPTION WHEN OTHERS THEN
        RETURN jsonb_build_object(
            'reason_code', 'LIVE_CAPACITY_VALID_UNTIL_INVALID',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at
        );
    END;
    IF capacity_valid_until IS NULL OR capacity_valid_until <= checked_at THEN
        RETURN jsonb_build_object(
            'reason_code', 'LIVE_CAPACITY_VALIDITY_EXPIRED',
            'guard_function_version', guard_version,
            'database_checked_at', checked_at,
            'capacity_valid_until', capacity_valid_until
        );
    END IF;

    RETURN jsonb_build_object(
        'reason_code', 'CATALOG_CURRENT_SNAPSHOT_CONFIRMED',
        'guard_function_version', guard_version,
        'database_checked_at', checked_at,
        'catalog_link_row_id', link_row.id,
        'sync_state_id', sync_row.id,
        'projection_row_id', current_row.id,
        'last_event_cursor', sync_row.last_event_cursor,
        'observed_high_water_cursor', sync_row.observed_high_water_cursor,
        'poll_generation', sync_row.poll_generation,
        'last_polled_at', sync_row.last_polled_at,
        'capacity_valid_until', capacity_valid_until,
        'catalog_product_id', current_row.catalog_product_id,
        'catalog_snapshot_id', current_row.catalog_snapshot_id,
        'catalog_snapshot_version', current_row.catalog_snapshot_version,
        'sequence', current_row.sequence,
        'content_hash', current_row.content_hash,
        'publication_status', current_row.publication_status,
        'sync_last_synced_at', sync_row.last_synced_at,
        'sync_last_reconciled_at', sync_row.last_reconciled_at
    );
END;
$$;

REVOKE ALL ON FUNCTION public.growth_current_product_snapshot_guard(uuid, uuid, uuid)
    FROM PUBLIC, showra_growth_dry_run, showra_growth_sandbox;
GRANT EXECUTE
    ON FUNCTION public.growth_current_product_snapshot_guard(uuid, uuid, uuid)
    TO showra_growth_live;
"""


def install_guard_v2(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(INSTALL_GUARD_V2_SQL)


def restore_guard_v1(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    previous = import_module("portfolio.migrations.0004_current_product_snapshot_guard")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(previous.INSTALL_GUARD_SQL)


class Migration(migrations.Migration):
    dependencies = [("portfolio", "0004_current_product_snapshot_guard")]

    operations = [
        migrations.AddField(
            model_name="catalogportfoliosyncstate",
            name="observed_high_water_cursor",
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="catalogportfoliosyncstate",
            name="poll_generation",
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="catalogportfoliosyncstate",
            name="last_polled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(install_guard_v2, restore_guard_v1),
    ]
