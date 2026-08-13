from decimal import Decimal
from unittest.mock import patch

import httpx
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.integrations.models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationSyncRun,
    InventorySnapshot,
)
from domains.integrations.providers.inventree import InvenTreeProvider
from domains.integrations.providers.registry import PROVIDERS
from domains.integrations.secret_store import get_secret_store
from domains.products.models import Product, ProductStatus, ProductVariant

User = get_user_model()


def _response(request, payload, status_code=200):
    return httpx.Response(status_code, json=payload, request=request)


def _product_variant(organization, sku):
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name={"value": sku, "confirmation_status": "confirmed"},
    )
    return ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku=sku,
    )


@pytest.fixture
def inventree_api_context(db):
    organization = Organization.objects.create(
        name="InvenTree API Factory",
        slug="inventree-api-factory",
    )
    owner = User.objects.create_user(username="inventree-api-owner")
    viewer = User.objects.create_user(username="inventree-api-viewer")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=viewer,
        role=OrganizationRole.VIEWER,
    )
    variant = _product_variant(organization, "PM-001")
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Browser InvenTree",
        provider_key="inventree",
        kind="WMS",
        direction="IMPORT_ONLY",
        status="ACTIVE",
        config={
            "base_url": "https://inventory.example",
            "sku_field": "ipn",
            "source_timezone": "UTC",
        },
    )
    connection.secret_ref = get_secret_store().put(
        organization=organization,
        payload={"token": "read-only-token"},
    )
    connection.save(update_fields=["secret_ref", "updated_at"])
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return organization, owner, viewer, variant, connection, client, headers


def _successful_transport(stock_items=None):
    calls = []
    if stock_items is None:
        stock_items = [
            {
                "pk": 101,
                "part": 7,
                "part_detail": {"IPN": "PM-001"},
                "location": 2,
                "quantity": 10,
                "allocated": 3,
                "updated": "2026-08-12T02:00:00Z",
            }
        ]

    def handler(request):
        calls.append(request)
        if request.url.path == "/api/stock/location/":
            return _response(
                request,
                {
                    "count": 2,
                    "next": None,
                    "results": [
                        {"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"},
                        {
                            "pk": 2,
                            "name": "A-01",
                            "parent": 1,
                            "pathstring": "Main / A-01",
                        },
                    ],
                },
            )
        if request.url.path == "/api/stock/":
            return _response(
                request,
                {
                    "count": len(stock_items),
                    "next": None,
                    "results": list(stock_items),
                },
            )
        raise AssertionError(request.url)

    return httpx.MockTransport(handler), calls


@pytest.mark.django_db
def test_inventree_immediate_sync_auto_maps_returns_final_run_and_replays(
    inventree_api_context,
):
    organization, _, _, variant, connection, client, headers = inventree_api_context
    other_organization = Organization.objects.create(name="Other Factory", slug="other-factory")
    other_variant = _product_variant(other_organization, variant.sku)
    transport, calls = _successful_transport()
    original_provider = PROVIDERS["inventree"]
    PROVIDERS["inventree"] = InvenTreeProvider(transport=transport)
    try:
        with patch("domains.integrations.views.sync_inventory_connection.delay") as delay:
            response = client.post(
                reverse("integration-sync", args=[connection.id]),
                {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
                format="json",
                HTTP_IDEMPOTENCY_KEY="immediate-sync-1",
                **headers,
            )
            replay = client.post(
                reverse("integration-sync", args=[connection.id]),
                {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
                format="json",
                HTTP_IDEMPOTENCY_KEY="immediate-sync-1",
                **headers,
            )
    finally:
        PROVIDERS["inventree"] = original_provider

    assert response.status_code == 200
    assert response.data["status"] == "SUCCEEDED"
    assert response.data["total_rows"] == 1
    assert response.data["processed_rows"] == 1
    assert response.data["result"]["auto_mappings_created"] == 1
    assert response.data["result"]["mapping_errors"] == 0
    assert response.data["result"]["snapshot_count"] == 1
    assert replay.status_code == 200
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == response.data
    assert len(calls) == 2
    assert delay.call_count == 0
    assert IntegrationSyncRun.objects.filter(connection=connection).count() == 1

    mapping = ExternalSkuMapping.objects.get(connection=connection)
    assert mapping.organization == organization
    assert mapping.variant == variant
    assert mapping.external_sku_id == variant.sku
    assert mapping.external_product_id == "7"
    assert not ExternalSkuMapping.objects.filter(variant=other_variant).exists()
    snapshot = InventorySnapshot.objects.get(connection=connection, variant=variant)
    assert snapshot.on_hand_quantity == Decimal("10")
    assert snapshot.reserved_quantity == Decimal("3")
    assert snapshot.available_quantity == Decimal("7")


@pytest.mark.django_db
def test_inventree_immediate_sync_repeated_pull_is_safe(inventree_api_context):
    _, _, _, _, connection, client, headers = inventree_api_context
    transport, _ = _successful_transport()
    original_provider = PROVIDERS["inventree"]
    PROVIDERS["inventree"] = InvenTreeProvider(transport=transport)
    try:
        first = client.post(
            reverse("integration-sync", args=[connection.id]),
            {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY="immediate-repeat-1",
            **headers,
        )
        second = client.post(
            reverse("integration-sync", args=[connection.id]),
            {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY="immediate-repeat-2",
            **headers,
        )
    finally:
        PROVIDERS["inventree"] = original_provider

    assert first.status_code == second.status_code == 200
    assert first.data["result"]["imported"] == 1
    assert second.data["result"]["imported"] == 0
    assert second.data["result"]["skipped_older"] == 1
    assert second.data["result"]["auto_mappings_created"] == 0
    assert InventorySnapshot.objects.filter(connection=connection).count() == 1


@pytest.mark.django_db
def test_inventree_full_pull_removes_snapshot_deleted_upstream(inventree_api_context):
    _, _, _, _, connection, client, headers = inventree_api_context
    stock_items = [
        {
            "pk": 101,
            "part": 7,
            "part_detail": {"IPN": "PM-001"},
            "location": 2,
            "quantity": 10,
            "allocated": 3,
            "updated": "2026-08-12T02:00:00Z",
        }
    ]
    transport, _ = _successful_transport(stock_items)
    original_provider = PROVIDERS["inventree"]
    PROVIDERS["inventree"] = InvenTreeProvider(transport=transport)
    try:
        first = client.post(
            reverse("integration-sync", args=[connection.id]),
            {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY="full-snapshot-before-delete",
            **headers,
        )
        stock_items.clear()
        second = client.post(
            reverse("integration-sync", args=[connection.id]),
            {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY="full-snapshot-after-delete",
            **headers,
        )
    finally:
        PROVIDERS["inventree"] = original_provider

    assert first.status_code == second.status_code == 200
    assert first.data["result"]["snapshot_count"] == 1
    assert second.data["total_rows"] == 0
    assert second.data["processed_rows"] == 0
    assert second.data["result"]["deleted_snapshots"] == 1
    assert second.data["result"]["snapshot_count"] == 0
    assert not InventorySnapshot.objects.filter(connection=connection).exists()


@pytest.mark.django_db
def test_inventree_immediate_sync_permissions_and_tenant_isolation(
    inventree_api_context,
):
    organization, _, viewer, _, connection, _, headers = inventree_api_context
    path = reverse("integration-sync", args=[connection.id])
    payload = {"mode": "IMMEDIATE", "auto_map_exact_skus": True}

    anonymous = APIClient().post(
        path,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="anonymous-immediate",
        **headers,
    )
    assert anonymous.status_code == 401

    viewer_client = APIClient()
    viewer_client.force_authenticate(viewer)
    viewer_response = viewer_client.post(
        path,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="viewer-immediate",
        **headers,
    )
    assert viewer_response.status_code == 403

    other_organization = Organization.objects.create(name="Tenant B", slug="tenant-b")
    other_owner = User.objects.create_user(username="tenant-b-owner")
    OrganizationMember.objects.create(
        organization=other_organization,
        user=other_owner,
        role=OrganizationRole.OWNER,
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    hidden = other_client.post(
        path,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="other-tenant-immediate",
        HTTP_X_ORGANIZATION_ID=str(other_organization.id),
    )
    assert hidden.status_code == 404
    assert not IntegrationSyncRun.objects.filter(organization=organization).exists()


@pytest.mark.django_db
def test_immediate_sync_rejects_non_inventree_and_async_auto_mapping(
    inventree_api_context,
):
    organization, _, _, _, _, client, headers = inventree_api_context
    fixture_connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Fixture",
        provider_key="fixture_wms",
        kind="WMS",
        direction="IMPORT_ONLY",
        status="ACTIVE",
    )
    unsupported = client.post(
        reverse("integration-sync", args=[fixture_connection.id]),
        {"mode": "IMMEDIATE"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="fixture-immediate",
        **headers,
    )
    assert unsupported.status_code == 400
    assert not IntegrationSyncRun.objects.filter(connection=fixture_connection).exists()

    async_auto_map = client.post(
        reverse("integration-sync", args=[fixture_connection.id]),
        {"auto_map_exact_skus": True},
        format="json",
        HTTP_IDEMPOTENCY_KEY="async-auto-map",
        **headers,
    )
    assert async_auto_map.status_code == 400


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:password@inventory.example",
        "https://inventory.example?token=secret-in-url",
        "https://inventory.example#token=secret-in-url",
    ],
)
@pytest.mark.django_db
def test_inventree_connection_api_rejects_secrets_in_base_url(
    inventree_api_context,
    base_url,
):
    _, _, _, _, _, client, headers = inventree_api_context
    response = client.post(
        reverse("integration-list"),
        {
            "name": "Unsafe InvenTree URL",
            "provider_key": "inventree",
            "kind": "WMS",
            "direction": "IMPORT_ONLY",
            "config": {"base_url": base_url},
            "credentials": {"token": "read-only-token"},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="unsafe-inventree-url",
        **headers,
    )

    assert response.status_code == 400
    assert "password@" not in str(response.data)
    assert "secret-in-url" not in str(response.data)
    assert not ExternalSystemConnection.objects.filter(name="Unsafe InvenTree URL").exists()


@pytest.mark.django_db
def test_inventree_immediate_sync_records_provider_failure_without_celery(
    inventree_api_context,
):
    _, _, _, _, connection, client, headers = inventree_api_context

    def handler(request):
        return _response(request, {"detail": "unavailable"}, status_code=503)

    original_provider = PROVIDERS["inventree"]
    PROVIDERS["inventree"] = InvenTreeProvider(transport=httpx.MockTransport(handler))
    try:
        with patch("domains.integrations.views.sync_inventory_connection.delay") as delay:
            response = client.post(
                reverse("integration-sync", args=[connection.id]),
                {"mode": "IMMEDIATE", "auto_map_exact_skus": True},
                format="json",
                HTTP_IDEMPOTENCY_KEY="immediate-provider-error",
                **headers,
            )
    finally:
        PROVIDERS["inventree"] = original_provider

    assert response.status_code == 502
    assert response.data["message"] == "InvenTree 同步失败，请检查连接配置或服务状态后重试。"
    assert response.data["error_code"] == "PROVIDER_UNAVAILABLE"
    assert response.data["run"]["status"] == "FAILED"
    assert response.data["run"]["error_summary"]["code"] == "PROVIDER_UNAVAILABLE"
    assert delay.call_count == 0
    run = IntegrationSyncRun.objects.get(connection=connection)
    assert run.finished_at is not None
    connection.refresh_from_db()
    assert connection.status == "ACTIVE"
    assert connection.last_error_code == "PROVIDER_UNAVAILABLE"
