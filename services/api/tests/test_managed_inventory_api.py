import json

import httpx
import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.integrations.models import (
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


def _managed_transport(*, stock_items=None, fail_sync=False):
    calls = []
    if stock_items is None:
        stock_items = [
            {
                "pk": 101,
                "part": 7,
                "part_detail": {"IPN": "PM-001"},
                "location": 2,
                "quantity": 12,
                "allocated": 2,
                "updated": "2026-08-12T02:00:00Z",
            }
        ]

    def handler(request):
        calls.append(request)
        if request.url.path == "/api/":
            return _response(
                request,
                {
                    "version": "1.5.0",
                    "apiVersion": "1",
                    "system_health": True,
                },
            )
        if request.url.path == "/api/stock/location/":
            return _response(
                request,
                {
                    "count": 4,
                    "next": None,
                    "results": [
                        {"pk": 1, "name": "Main", "parent": None, "pathstring": "Main"},
                        {"pk": 2, "name": "A-01", "parent": 1, "pathstring": "Main / A-01"},
                        {"pk": 3, "name": "Overflow", "parent": None, "pathstring": "Overflow"},
                        {
                            "pk": 4,
                            "name": "B-01",
                            "parent": 3,
                            "pathstring": "Overflow / B-01",
                        },
                    ],
                },
            )
        if request.url.path == "/api/stock/" and "ordering" not in request.url.params:
            return _response(
                request,
                {"count": len(stock_items), "next": None, "results": stock_items[:1]},
            )
        if request.url.path == "/api/stock/":
            if fail_sync:
                return _response(request, {"detail": "unavailable"}, status_code=503)
            return _response(
                request,
                {"count": len(stock_items), "next": None, "results": list(stock_items)},
            )
        raise AssertionError(request.url)

    return httpx.MockTransport(handler), calls


def _add_variant(organization, sku="PM-001"):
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
def managed_context(db):
    organization = Organization.objects.create(name="Managed Factory", slug="managed-factory")
    owner = User.objects.create_user(username="managed-owner")
    admin = User.objects.create_user(username="managed-admin")
    viewer = User.objects.create_user(username="managed-viewer")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=admin,
        role=OrganizationRole.ADMIN,
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=viewer,
        role=OrganizationRole.VIEWER,
    )
    variant = _add_variant(organization)
    owner_client = APIClient()
    owner_client.force_authenticate(owner)
    return {
        "organization": organization,
        "owner": owner,
        "admin": admin,
        "viewer": viewer,
        "variant": variant,
        "client": owner_client,
        "headers": {"HTTP_X_ORGANIZATION_ID": str(organization.id)},
    }


@pytest.mark.django_db
def test_owner_enables_managed_inventory_without_implementation_details(
    managed_context,
    monkeypatch,
):
    organization = managed_context["organization"]
    transport, calls = _managed_transport()
    monkeypatch.setitem(PROVIDERS, "inventree", InvenTreeProvider(transport=transport))

    with override_settings(
        SHOWRA_MANAGED_INVENTORY_ORGANIZATION=organization.slug,
        SHOWRA_MANAGED_INVENTORY_BASE_URL="https://inventory.internal.example",
        SHOWRA_MANAGED_INVENTORY_API_TOKEN="managed-secret-token",
        SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE="Asia/Shanghai",
        SHOWRA_MANAGED_INVENTORY_VERIFY_SSL=True,
    ):
        response = managed_context["client"].post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="enable-managed-inventory",
            **managed_context["headers"],
        )
        replay = managed_context["client"].post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="enable-managed-inventory",
            **managed_context["headers"],
        )

    assert response.status_code == 200
    assert response.data["enabled"] is True
    assert response.data["status"] == "READY"
    assert response.data["snapshot_count"] == 1
    assert response.data["mapped_sku_count"] == 1
    assert response.data["unmapped_sku_count"] == 0
    assert response.data["sync"] == {
        "status": "SUCCEEDED",
        "received_rows": 1,
        "processed_rows": 1,
        "auto_mapped_skus": 1,
        "snapshot_count": 1,
    }
    assert replay.status_code == 200
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == response.data
    assert len(calls) == 5

    public_payload = json.dumps(response.data, ensure_ascii=False).lower()
    for hidden_value in (
        "inventree",
        "inventory.internal.example",
        "managed-secret-token",
        "base_url",
        "secret_ref",
        "provider_key",
        "warehouse_id",
    ):
        assert hidden_value not in public_payload

    assert ExternalSystemConnection.objects.filter(organization=organization).count() == 1
    connection = ExternalSystemConnection.objects.get(organization=organization)
    assert connection.status == "ACTIVE"
    assert connection.config["sku_field"] == "ipn"
    assert connection.config["selected_warehouse_ids"] == ["1", "3"]
    assert get_secret_store().get(
        organization=organization,
        ref=connection.secret_ref,
    ) == {"token": "managed-secret-token"}
    snapshot = InventorySnapshot.objects.get(connection=connection)
    assert snapshot.variant == managed_context["variant"]
    assert str(snapshot.on_hand_quantity) == "12.0000"
    assert str(snapshot.available_quantity) == "10.0000"
    assert IntegrationSyncRun.objects.filter(connection=connection).count() == 1

    managed_audits = AuditLog.objects.filter(
        organization=organization,
        action__startswith="managed_inventory.",
    )
    assert managed_audits.count() == 2
    audit_payload = json.dumps(
        [item.after for item in managed_audits],
        ensure_ascii=False,
    ).lower()
    assert "inventree" not in audit_payload
    assert "inventory.internal.example" not in audit_payload
    assert "managed-secret-token" not in audit_payload


@pytest.mark.django_db
def test_managed_status_is_tenant_readable_but_only_owner_can_mutate(
    managed_context,
):
    organization = managed_context["organization"]
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Existing Warehouse",
        provider_key="inventree",
        kind="WMS",
        direction="IMPORT_ONLY",
        status="ACTIVE",
        config={"base_url": "https://private.internal", "sku_field": "ipn"},
    )

    for user in (managed_context["admin"], managed_context["viewer"]):
        client = APIClient()
        client.force_authenticate(user)
        readable = client.get(
            reverse("managed-inventory-status"),
            **managed_context["headers"],
        )
        assert readable.status_code == 200
        assert readable.data["connection_id"] == str(connection.id)
        forbidden = client.post(
            reverse("managed-inventory-sync"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"forbidden-{user.username}",
            **managed_context["headers"],
        )
        assert forbidden.status_code == 403

    anonymous = APIClient().get(
        reverse("managed-inventory-status"),
        **managed_context["headers"],
    )
    assert anonymous.status_code == 401

    other = Organization.objects.create(name="Other Managed Factory", slug="other-managed")
    other_owner = User.objects.create_user(username="other-managed-owner")
    OrganizationMember.objects.create(
        organization=other,
        user=other_owner,
        role=OrganizationRole.OWNER,
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    isolated = other_client.get(
        reverse("managed-inventory-status"),
        HTTP_X_ORGANIZATION_ID=str(other.id),
    )
    assert isolated.status_code == 200
    assert isolated.data["status"] == "NOT_ENABLED"
    assert isolated.data["connection_id"] is None
    assert str(connection.id) not in json.dumps(isolated.data)


@pytest.mark.django_db
def test_global_managed_runtime_is_bound_to_one_organization(managed_context, monkeypatch):
    bound_organization = managed_context["organization"]
    other = Organization.objects.create(name="Unbound Factory", slug="unbound-factory")
    other_owner = User.objects.create_user(username="unbound-owner")
    OrganizationMember.objects.create(
        organization=other,
        user=other_owner,
        role=OrganizationRole.OWNER,
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    transport, _ = _managed_transport()
    monkeypatch.setitem(PROVIDERS, "inventree", InvenTreeProvider(transport=transport))

    with override_settings(
        SHOWRA_MANAGED_INVENTORY_ORGANIZATION=str(bound_organization.id),
        SHOWRA_MANAGED_INVENTORY_BASE_URL="https://bound.internal",
        SHOWRA_MANAGED_INVENTORY_API_TOKEN="bound-secret",
    ):
        response = other_client.post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="unbound-enable",
            HTTP_X_ORGANIZATION_ID=str(other.id),
        )

    assert response.status_code == 503
    assert response.data["code"] == "MANAGED_INVENTORY_UNAVAILABLE"
    assert response.data["status"] == "NOT_ENABLED"
    assert not ExternalSystemConnection.objects.filter(organization=other).exists()
    payload = json.dumps(response.data, ensure_ascii=False).lower()
    assert "bound.internal" not in payload
    assert "bound-secret" not in payload
    assert str(bound_organization.id) not in payload


@pytest.mark.django_db
def test_existing_connection_is_reused_without_server_runtime_and_preserves_scope(
    managed_context,
    monkeypatch,
):
    organization = managed_context["organization"]
    existing = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Factory-Owned Warehouse",
        provider_key="inventree",
        kind="WMS",
        direction="IMPORT_ONLY",
        status="DRAFT",
        config={
            "base_url": "https://factory-owned.internal",
            "sku_field": "ipn",
            "source_timezone": "UTC",
            "selected_warehouse_ids": ["3"],
        },
    )
    existing.secret_ref = get_secret_store().put(
        organization=organization,
        payload={"token": "factory-owned-token"},
    )
    existing.save(update_fields=["secret_ref", "updated_at"])
    transport, _ = _managed_transport(stock_items=[])
    monkeypatch.setitem(PROVIDERS, "inventree", InvenTreeProvider(transport=transport))

    before = managed_context["client"].get(
        reverse("managed-inventory-status"),
        **managed_context["headers"],
    )
    assert before.status_code == 200
    assert before.data["enabled"] is False
    assert before.data["status"] == "NOT_ENABLED"
    assert before.data["connection_id"] == str(existing.id)

    with override_settings(
        SHOWRA_MANAGED_INVENTORY_ORGANIZATION="",
        SHOWRA_MANAGED_INVENTORY_BASE_URL="",
        SHOWRA_MANAGED_INVENTORY_API_TOKEN="",
    ):
        response = managed_context["client"].post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="reuse-existing-managed",
            **managed_context["headers"],
        )

    assert response.status_code == 200
    assert response.data["connection_id"] == str(existing.id)
    assert response.data["snapshot_count"] == 0
    assert ExternalSystemConnection.objects.filter(organization=organization).count() == 1
    existing.refresh_from_db()
    assert existing.name == "Factory-Owned Warehouse"
    assert existing.config["selected_warehouse_ids"] == ["3"]
    assert existing.config["source_timezone"] == "UTC"


@pytest.mark.django_db
def test_empty_catalog_can_enable_and_reports_unmapped_inventory(monkeypatch):
    organization = Organization.objects.create(name="Empty Catalog", slug="empty-catalog")
    owner = User.objects.create_user(username="empty-catalog-owner")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    client = APIClient()
    client.force_authenticate(owner)
    transport, _ = _managed_transport()
    monkeypatch.setitem(PROVIDERS, "inventree", InvenTreeProvider(transport=transport))

    with override_settings(
        SHOWRA_MANAGED_INVENTORY_ORGANIZATION=organization.slug,
        SHOWRA_MANAGED_INVENTORY_BASE_URL="https://empty-catalog.internal",
        SHOWRA_MANAGED_INVENTORY_API_TOKEN="empty-catalog-token",
    ):
        response = client.post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="empty-catalog-enable",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
        )

    assert response.status_code == 200
    assert response.data["enabled"] is True
    assert response.data["status"] == "READY"
    assert response.data["sync"]["received_rows"] == 1
    assert response.data["sync"]["processed_rows"] == 0
    assert response.data["snapshot_count"] == 0
    assert response.data["mapped_sku_count"] == 0
    assert response.data["unmapped_sku_count"] == 1


@pytest.mark.django_db
def test_failed_sync_persists_one_retryable_connection_and_sync_recovers(
    managed_context,
    monkeypatch,
):
    organization = managed_context["organization"]
    failed_transport, _ = _managed_transport(fail_sync=True)
    monkeypatch.setitem(
        PROVIDERS,
        "inventree",
        InvenTreeProvider(transport=failed_transport),
    )

    managed_settings = override_settings(
        SHOWRA_MANAGED_INVENTORY_ORGANIZATION=organization.slug,
        SHOWRA_MANAGED_INVENTORY_BASE_URL="https://retry.internal",
        SHOWRA_MANAGED_INVENTORY_API_TOKEN="retry-secret",
    )
    with managed_settings:
        failed = managed_context["client"].post(
            reverse("managed-inventory-enable"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="managed-failed-enable",
            **managed_context["headers"],
        )

        assert failed.status_code == 502
        assert failed.data["enabled"] is True
        assert failed.data["status"] == "NEEDS_ATTENTION"
        assert ExternalSystemConnection.objects.filter(organization=organization).count() == 1
        connection = ExternalSystemConnection.objects.get(organization=organization)
        assert connection.status == "ERROR"
        assert IntegrationSyncRun.objects.get(connection=connection).status == "FAILED"

        successful_transport, _ = _managed_transport()
        monkeypatch.setitem(
            PROVIDERS,
            "inventree",
            InvenTreeProvider(transport=successful_transport),
        )
        recovered = managed_context["client"].post(
            reverse("managed-inventory-sync"),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="managed-retry-sync",
            **managed_context["headers"],
        )

    assert recovered.status_code == 200
    assert recovered.data["enabled"] is True
    assert recovered.data["status"] == "READY"
    assert recovered.data["sync"]["status"] == "SUCCEEDED"
    assert ExternalSystemConnection.objects.filter(organization=organization).count() == 1
    connection.refresh_from_db()
    assert connection.status == "ACTIVE"
    assert IntegrationSyncRun.objects.filter(connection=connection).count() == 2
    payload = json.dumps(failed.data, ensure_ascii=False).lower()
    assert "inventree" not in payload
    assert "retry.internal" not in payload
    assert "retry-secret" not in payload
