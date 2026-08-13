import io
import json
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from domains.accounts.models import Organization
from domains.integrations.models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationSyncRun,
    InventorySnapshot,
)
from domains.products.models import Product, ProductStatus, ProductVariant


def _fact(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


@pytest.fixture
def inventree_command_context(db):
    organization = Organization.objects.create(name="Command Factory", slug="command-factory")
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=_fact("烧结齿轮"),
        model_number=_fact("PM-100"),
        description=_fact("库存同步命令测试"),
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="PM-100-A",
    )
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="InvenTree Local",
        provider_key="inventree",
        kind="WMS",
        status="ACTIVE",
        config={"base_url": "http://inventree.test"},
    )
    return organization, variant, connection


def _provider_record(source_updated_at):
    return {
        "external_sku_id": "PM-100-A",
        "inventree_part_id": 17,
        "warehouse_id": "1",
        "warehouse_name": "Main",
        "location_id": "2",
        "location_name": "A-01",
        "on_hand_quantity": "12",
        "available_quantity": "9",
        "reserved_quantity": "3",
        "source_updated_at": source_updated_at.isoformat(),
    }


def _provider(source_updated_at):
    provider = MagicMock()
    provider.health.return_value = {
        "healthy": True,
        "provider": "inventree",
        "server_version": "0.18",
    }
    provider.list_warehouses.return_value = [
        {"warehouse_id": "1", "warehouse_name": "Main", "locations": []}
    ]
    provider.pull_inventory.return_value = {
        "records": [_provider_record(source_updated_at)],
        "next_cursor": "2026-08-12T00:00:00Z|17",
        "has_more": False,
        "full_snapshot": True,
    }
    return provider


@pytest.mark.django_db
def test_check_only_calls_health_and_lists_warehouses_without_pulling(
    inventree_command_context,
):
    organization, _, connection = inventree_command_context
    provider = _provider(timezone.now())
    stdout = io.StringIO()

    with patch(
        "domains.integrations.management.commands.sync_inventree_inventory.get_inventory_provider",
        return_value=provider,
    ):
        call_command(
            "sync_inventree_inventory",
            organization=organization.slug,
            connection=str(connection.id),
            check_only=True,
            stdout=stdout,
        )

    result = json.loads(stdout.getvalue())
    assert result["mode"] == "CHECK_ONLY"
    assert result["health"]["healthy"] is True
    assert result["warehouses"][0]["warehouse_id"] == "1"
    provider.pull_inventory.assert_not_called()
    assert not IntegrationSyncRun.objects.filter(connection=connection).exists()


@pytest.mark.django_db
def test_dry_run_auto_maps_exact_sku_and_rolls_back_every_database_change(
    inventree_command_context,
):
    organization, _, connection = inventree_command_context
    provider = _provider(timezone.now())
    stdout = io.StringIO()

    with patch(
        "domains.integrations.management.commands.sync_inventree_inventory.get_inventory_provider",
        return_value=provider,
    ):
        call_command(
            "sync_inventree_inventory",
            organization=str(organization.id),
            connection=connection.name,
            dry_run=True,
            auto_map_sku=True,
            stdout=stdout,
        )

    result = json.loads(stdout.getvalue())
    assert result["mode"] == "DRY_RUN"
    assert result["pulled_records"] == 1
    assert result["auto_mappings_created"] == 1
    assert result["result"]["imported"] == 1
    assert not ExternalSkuMapping.objects.filter(connection=connection).exists()
    assert not InventorySnapshot.objects.filter(connection=connection).exists()
    assert not IntegrationSyncRun.objects.filter(connection=connection).exists()
    connection.refresh_from_db()
    assert connection.cursor == ""


@pytest.mark.django_db
def test_sync_auto_maps_exact_sku_and_persists_snapshot(inventree_command_context):
    organization, variant, connection = inventree_command_context
    source_updated_at = timezone.now()
    provider = _provider(source_updated_at)
    stdout = io.StringIO()

    with patch(
        "domains.integrations.management.commands.sync_inventree_inventory.get_inventory_provider",
        return_value=provider,
    ):
        call_command(
            "sync_inventree_inventory",
            organization=organization.slug,
            connection=connection.name,
            auto_map_sku=True,
            stdout=stdout,
        )

    result = json.loads(stdout.getvalue())
    assert result["mode"] == "SYNC"
    assert result["auto_mappings_created"] == 1
    assert result["result"]["mapping_errors"] == 0
    mapping = ExternalSkuMapping.objects.get(connection=connection)
    assert mapping.variant == variant
    assert mapping.external_sku_id == variant.sku
    assert mapping.external_product_id == "17"
    snapshot = InventorySnapshot.objects.get(connection=connection)
    assert snapshot.variant == variant
    assert snapshot.available_quantity == 9
    assert snapshot.source_updated_at == source_updated_at
    run = IntegrationSyncRun.objects.get(connection=connection)
    assert run.status == "SUCCEEDED"
    connection.refresh_from_db()
    assert connection.cursor == "2026-08-12T00:00:00Z|17"


@pytest.mark.django_db
def test_sync_command_removes_snapshot_deleted_upstream(inventree_command_context):
    organization, _, connection = inventree_command_context
    provider = _provider(timezone.now())

    with patch(
        "domains.integrations.management.commands.sync_inventree_inventory.get_inventory_provider",
        return_value=provider,
    ):
        call_command(
            "sync_inventree_inventory",
            organization=organization.slug,
            connection=connection.name,
            auto_map_sku=True,
            stdout=io.StringIO(),
        )
        assert InventorySnapshot.objects.filter(connection=connection).count() == 1

        provider.pull_inventory.return_value = {
            "records": [],
            "next_cursor": "2026-08-12T00:00:00Z|17",
            "has_more": False,
            "full_snapshot": True,
        }
        stdout = io.StringIO()
        call_command(
            "sync_inventree_inventory",
            organization=organization.slug,
            connection=connection.name,
            stdout=stdout,
        )

    result = json.loads(stdout.getvalue())
    assert result["result"]["deleted_snapshots"] == 1
    assert not InventorySnapshot.objects.filter(connection=connection).exists()


@pytest.mark.django_db
def test_command_rejects_a_non_inventree_connection(inventree_command_context):
    organization, _, connection = inventree_command_context
    connection.provider_key = "csv"
    connection.save(update_fields=["provider_key", "updated_at"])

    with pytest.raises(CommandError, match="不是 inventree"):
        call_command(
            "sync_inventree_inventory",
            organization=organization.slug,
            connection=connection.name,
        )
