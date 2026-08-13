from decimal import Decimal

import httpx
import pytest

from domains.accounts.models import Organization
from domains.integrations.models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationSyncRun,
    InventorySnapshot,
    SyncRunStatus,
    SyncRunType,
)
from domains.integrations.providers.base import InventoryProviderError
from domains.integrations.providers.inventree import InvenTreeProvider
from domains.integrations.providers.registry import PROVIDERS
from domains.integrations.secret_store import get_secret_store
from domains.integrations.tasks import sync_inventory_connection
from domains.products.models import Product, ProductStatus, ProductVariant


def _response(request, payload, status_code=200):
    return httpx.Response(status_code, json=payload, request=request)


def test_inventree_health_uses_token_auth_and_normalizes_api_base_url():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/":
            return _response(
                request,
                {
                    "version": "0.18.2",
                    "apiVersion": 530,
                    "system_health": False,
                },
            )
        if request.url.path == "/api/stock/":
            return _response(request, {"count": 42, "next": None, "results": []})
        raise AssertionError(request.url)

    provider = InvenTreeProvider(transport=httpx.MockTransport(handler))
    result = provider.health(
        config={"base_url": "https://inventory.example/api", "timeout_seconds": 4},
        credentials={"token": "read-only-token"},
    )

    assert result == {
        "healthy": True,
        "provider": "inventree",
        "server_version": "0.18.2",
        "api_version": 530,
        "system_health": False,
        "inventory_count": 42,
    }
    assert {request.url.host for request in requests} == {"inventory.example"}
    assert all(request.headers["authorization"] == "Token read-only-token" for request in requests)


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:password@inventory.example",
        "https://inventory.example?token=secret-token",
        "https://inventory.example#token=secret-token",
    ],
)
def test_inventree_rejects_secrets_embedded_in_base_url(base_url):
    provider = InvenTreeProvider(
        transport=httpx.MockTransport(lambda request: _response(request, {}))
    )

    with pytest.raises(InventoryProviderError) as caught:
        provider.health(
            config={"base_url": base_url},
            credentials={"token": "read-only-token"},
        )

    assert caught.value.code == "CONFIGURATION_ERROR"
    assert "password" not in str(caught.value)
    assert "secret-token" not in str(caught.value)


def test_inventree_lists_top_level_locations_as_warehouses_with_pagination():
    offsets = []
    locations = [
        {"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"},
        {"pk": 2, "name": "A-01", "parent": 1, "pathstring": "Main / A-01"},
        {"pk": 3, "name": "Overflow", "parent": None, "pathstring": "Overflow"},
        {"pk": 4, "name": "B-01", "parent": 3, "pathstring": "Overflow / B-01"},
    ]

    def handler(request):
        assert request.url.path == "/api/stock/location/"
        assert request.url.params["ordering"] == "pathstring"
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        offsets.append(offset)
        page = locations[offset : offset + limit]
        return _response(
            request,
            {
                "count": len(locations),
                "next": "next" if offset + len(page) < len(locations) else None,
                "results": page,
            },
        )

    provider = InvenTreeProvider(transport=httpx.MockTransport(handler))
    config = {
        "base_url": "https://inventory.example",
        "page_size": 2,
        "selected_warehouse_ids": ["1"],
    }
    warehouses = provider.list_warehouses(config=config, credentials={"token": "token"})
    child_locations = provider.list_locations(
        config=config,
        credentials={"token": "token"},
        warehouse_id="1",
    )

    assert warehouses == [
        {
            "warehouse_id": "1",
            "warehouse_name": "Main",
            "locations": [
                {
                    "location_id": "2",
                    "location_name": "A-01",
                    "parent_location_id": "1",
                    "path": "Main / A-01",
                }
            ],
        }
    ]
    assert child_locations == warehouses[0]["locations"]
    assert offsets == [0, 2, 0, 2]


def test_inventree_full_pull_aggregates_stock_items_and_filters_warehouse():
    stock_offsets = []
    locations = [
        {"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"},
        {"pk": 2, "name": "A-01", "parent": 1, "pathstring": "Main / A-01"},
        {"pk": 3, "name": "Overflow", "parent": None, "pathstring": "Overflow"},
    ]
    stock_items = [
        {
            "pk": 101,
            "part": 7,
            "part_detail": {"IPN": "PM-001"},
            "location": 2,
            "quantity": 6,
            "allocated": 2,
            "batch": "B1",
            "updated": "2026-08-12T01:00:00Z",
        },
        {
            "pk": 102,
            "part": 7,
            "part_detail": {"IPN": "PM-001"},
            "location": 2,
            "quantity": 4,
            "allocated": 1,
            "batch": "B2",
            "updated": "2026-08-12 10:00",
        },
        {
            "pk": 103,
            "part": 8,
            "part_detail": {"IPN": "PM-002"},
            "location": 3,
            "quantity": 9,
            "allocated": 0,
            "updated": "2026-08-12T03:00:00Z",
        },
    ]

    def paginated(request, items):
        offset = int(request.url.params["offset"])
        limit = int(request.url.params["limit"])
        page = items[offset : offset + limit]
        return _response(
            request,
            {
                "count": len(items),
                "next": "next" if offset + len(page) < len(items) else None,
                "results": page,
            },
        )

    def handler(request):
        if request.url.path == "/api/stock/location/":
            return paginated(request, locations)
        if request.url.path == "/api/stock/":
            stock_offsets.append(int(request.url.params["offset"]))
            assert "updated_after" not in request.url.params
            assert request.url.params["ordering"] == "updated"
            return paginated(request, stock_items)
        raise AssertionError(request.url)

    provider = InvenTreeProvider(transport=httpx.MockTransport(handler))
    result = provider.pull_inventory(
        config={
            "base_url": "https://inventory.example",
            "page_size": 2,
            "selected_warehouse_ids": ["1"],
            "source_timezone": "Asia/Shanghai",
        },
        credentials={"token": "token"},
        cursor="existing-full-pull-cursor",
    )

    assert result["has_more"] is False
    assert result["full_snapshot"] is True
    assert result["next_cursor"] == "existing-full-pull-cursor"
    assert stock_offsets == [0, 2]
    assert result["records"] == [
        {
            "external_sku_id": "7",
            "inventree_part_id": "7",
            "warehouse_id": "1",
            "warehouse_name": "Main",
            "location_id": "2",
            "location_name": "Main / A-01",
            "on_hand_quantity": "10",
            "available_quantity": "7",
            "reserved_quantity": "3",
            "source_updated_at": "2026-08-12T10:00:00+08:00",
            "raw_payload": {
                "provider": "inventree",
                "sku_field": "part_id",
                "inventree_part_id": "7",
                "inventree_stock_item_ids": ["101", "102"],
                "batch_codes": ["B1", "B2"],
            },
        }
    ]


def test_inventree_ipn_mode_batch_loads_parts_when_stock_detail_is_missing():
    def handler(request):
        if request.url.path == "/api/stock/location/":
            return _response(
                request,
                {
                    "count": 1,
                    "next": None,
                    "results": [{"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"}],
                },
            )
        if request.url.path == "/api/stock/":
            return _response(
                request,
                {
                    "count": 1,
                    "next": None,
                    "results": [
                        {
                            "pk": 101,
                            "part": 7,
                            "part_detail": None,
                            "location": 1,
                            "quantity": 5,
                            "allocated": 1,
                            "updated": "2026-08-12T02:00:00Z",
                        }
                    ],
                },
            )
        if request.url.path == "/api/part/":
            assert request.url.params["ordering"] == "id"
            return _response(
                request,
                {
                    "count": 1,
                    "next": None,
                    "results": [{"pk": 7, "IPN": "PM-001"}],
                },
            )
        raise AssertionError(request.url)

    provider = InvenTreeProvider(transport=httpx.MockTransport(handler))
    result = provider.pull_inventory(
        config={"base_url": "https://inventory.example", "sku_field": "ipn"},
        credentials={"token": "token"},
        cursor=None,
    )

    assert result["records"][0]["external_sku_id"] == "PM-001"
    assert result["records"][0]["available_quantity"] == "4"


@pytest.mark.parametrize(
    ("status_code", "expected_code", "retryable"),
    [(401, "AUTH_FAILED", False), (429, "RATE_LIMITED", True), (503, "PROVIDER_UNAVAILABLE", True)],
)
def test_inventree_maps_http_failures(status_code, expected_code, retryable):
    def handler(request):
        return _response(request, {"detail": "not exposed"}, status_code=status_code)

    provider = InvenTreeProvider(transport=httpx.MockTransport(handler))
    with pytest.raises(InventoryProviderError) as caught:
        provider.health(
            config={"base_url": "https://inventory.example"},
            credentials={"token": "secret-token"},
        )
    assert caught.value.code == expected_code
    assert caught.value.retryable is retryable
    assert "secret-token" not in str(caught.value)


@pytest.mark.django_db
def test_inventree_provider_syncs_through_existing_inventory_snapshot_service():
    organization = Organization.objects.create(name="InvenTree Factory", slug="inventree-factory")
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name={"value": "Adapter product", "confirmation_status": "confirmed"},
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="PM-001",
    )
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Production InvenTree",
        provider_key="inventree",
        kind="WMS",
        direction="IMPORT_ONLY",
        status="ACTIVE",
        config={"base_url": "https://inventory.example", "sku_field": "ipn"},
    )
    connection.secret_ref = get_secret_store().put(
        organization=organization,
        payload={"token": "read-only-token"},
    )
    connection.save(update_fields=["secret_ref", "updated_at"])
    ExternalSkuMapping.objects.create(
        organization=organization,
        connection=connection,
        variant=variant,
        external_sku_id="PM-001",
        sync_status="SYNCED",
    )

    def handler(request):
        if request.url.path == "/api/stock/location/":
            return _response(
                request,
                {
                    "count": 1,
                    "next": None,
                    "results": [{"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"}],
                },
            )
        if request.url.path == "/api/stock/":
            return _response(
                request,
                {
                    "count": 1,
                    "next": None,
                    "results": [
                        {
                            "pk": 101,
                            "part": 7,
                            "part_detail": {"IPN": "PM-001"},
                            "location": 1,
                            "quantity": 10,
                            "allocated": 3,
                            "updated": "2026-08-12T02:00:00Z",
                        }
                    ],
                },
            )
        raise AssertionError(request.url)

    run = IntegrationSyncRun.objects.create(
        organization=organization,
        connection=connection,
        type=SyncRunType.PROVIDER_PULL,
    )
    original_provider = PROVIDERS["inventree"]
    PROVIDERS["inventree"] = InvenTreeProvider(transport=httpx.MockTransport(handler))
    try:
        sync_inventory_connection.run(str(run.id))
    finally:
        PROVIDERS["inventree"] = original_provider

    run.refresh_from_db()
    snapshot = InventorySnapshot.objects.get(connection=connection, variant=variant)
    assert run.status == SyncRunStatus.SUCCEEDED
    assert snapshot.on_hand_quantity == Decimal("10")
    assert snapshot.reserved_quantity == Decimal("3")
    assert snapshot.available_quantity == Decimal("7")
    assert snapshot.raw_payload["raw_payload"]["inventree_stock_item_ids"] == ["101"]
