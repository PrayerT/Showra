from django.db import migrations

INSTALL_GUARD_SQL = r"""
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
AS $$
DECLARE
    frozen record;
    link_row record;
    sync_row record;
    current_row record;
BEGIN
    SELECT product.catalog_product_id,
           product.catalog_snapshot_id,
           product.catalog_snapshot_version,
           product.sequence,
           product.contract_version,
           product.publication_status,
           product.catalog_content_hash,
           portfolio.catalog_organization_link_id
      INTO frozen
      FROM public.portfolio_productsnapshot AS product
      JOIN public.portfolio_portfoliosnapshot AS portfolio
        ON portfolio.id = product.portfolio_snapshot_id
       AND portfolio.organization_id = expected_organization_id
       AND portfolio.execution_mode = 'LIVE'
       AND NOT portfolio.simulation
     WHERE product.id = expected_product_snapshot_id
       AND product.organization_id = expected_organization_id
       AND product.execution_mode = 'LIVE'
       AND NOT product.simulation
       AND product.scenario_id IS NULL
       AND portfolio.catalog_organization_link_id = expected_catalog_link_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_SNAPSHOT_SCOPE_MISMATCH'
        );
    END IF;

    -- Use the same link -> sync state -> product row order as Catalog reconciliation.
    SELECT id, organization_id, contract_version, status
      INTO link_row
      FROM public.portfolio_catalogorganizationlink
     WHERE id = expected_catalog_link_id
       AND organization_id = expected_organization_id
     FOR UPDATE;
    IF NOT FOUND
       OR link_row.status <> 'ACTIVE'
       OR link_row.contract_version <> frozen.contract_version THEN
        RETURN jsonb_build_object('reason_code', 'CATALOG_LINK_NOT_CURRENT');
    END IF;

    SELECT id,
           catalog_organization_link_id,
           contract_version,
           status,
           last_synced_at,
           last_reconciled_at,
           last_error_code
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
        RETURN jsonb_build_object('reason_code', 'CATALOG_SYNC_NOT_HEALTHY');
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
    IF NOT FOUND THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_PROJECTION_MISSING'
        );
    END IF;
    IF current_row.catalog_organization_link_id <> link_row.id THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_PROJECTION_SCOPE_MISMATCH'
        );
    END IF;
    IF current_row.reconcile_required THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_RECONCILIATION_REQUIRED'
        );
    END IF;
    IF current_row.catalog_snapshot_id <> frozen.catalog_snapshot_id
       OR current_row.catalog_snapshot_version <> frozen.catalog_snapshot_version
       OR current_row.sequence <> frozen.sequence
       OR current_row.contract_version <> frozen.contract_version
       OR current_row.publication_status <> frozen.publication_status
       OR current_row.content_hash <> frozen.catalog_content_hash THEN
        RETURN jsonb_build_object(
            'reason_code', 'CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT'
        );
    END IF;
    IF current_row.publication_status <> 'PUBLISHED' THEN
        RETURN jsonb_build_object('reason_code', 'CATALOG_PRODUCT_NOT_PUBLISHED');
    END IF;

    RETURN jsonb_build_object(
        'reason_code', 'CATALOG_CURRENT_SNAPSHOT_CONFIRMED',
        'catalog_product_id', current_row.catalog_product_id,
        'catalog_snapshot_id', current_row.catalog_snapshot_id,
        'catalog_snapshot_version', current_row.catalog_snapshot_version,
        'sequence', current_row.sequence,
        'content_hash', current_row.content_hash,
        'publication_status', current_row.publication_status,
        'sync_state_id', sync_row.id,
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

REMOVE_GUARD_SQL = r"""
REVOKE ALL ON FUNCTION public.growth_current_product_snapshot_guard(uuid, uuid, uuid)
    FROM showra_growth_live;
DROP FUNCTION IF EXISTS public.growth_current_product_snapshot_guard(uuid, uuid, uuid);
"""


def install_current_snapshot_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(INSTALL_GUARD_SQL)


def remove_current_snapshot_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REMOVE_GUARD_SQL)


class Migration(migrations.Migration):
    dependencies = [("portfolio", "0003_hypothesis_content_uniqueness")]

    operations = [
        migrations.RunPython(
            install_current_snapshot_guard,
            remove_current_snapshot_guard,
        )
    ]
