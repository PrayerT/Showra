import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import (
    AuditLog,
    Notification,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from domains.integrations.models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationMappingError,
    IntegrationSecret,
    IntegrationSyncRun,
    IntegrationWebhookInbox,
    InventoryAlert,
    InventoryDisplayPolicy,
    InventorySnapshot,
    SyncRunStatus,
    SyncRunType,
)
from domains.integrations.services import public_inventory_for_product
from domains.integrations.tasks import (
    process_inventory_webhook,
    run_scheduled_inventory_syncs,
    sync_inventory_connection,
)
from domains.products.models import Product, ProductStatus, ProductVariant

User = get_user_model()


def _fact(value):
    return {"value": value, "confirmation_status": "confirmed"}


@pytest.fixture
def wms_context(db):
    organization = Organization.objects.create(name="WMS Factory", slug="wms-factory")
    owner = User.objects.create_user(username="wms-owner")
    viewer = User.objects.create_user(username="wms-viewer")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    OrganizationMember.objects.create(
        organization=organization, user=viewer, role=OrganizationRole.VIEWER
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=_fact("Fixture product"),
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="SKU-1",
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return organization, owner, viewer, variant, client, headers


def _create_connection(context, *, available="2", source_time=None):
    organization, _, _, variant, client, headers = context
    source_time = source_time or timezone.now()
    response = client.post(
        reverse("integration-list"),
        {
            "name": "Fixture WMS",
            "provider_key": "fixture_wms",
            "kind": "WMS",
            "direction": "IMPORT_ONLY",
            "capabilities": ["INVENTORY_PULL"],
            "config": {
                "require_token": True,
                "fixture_inventory": [
                    {
                        "cursor": 1,
                        "external_sku_id": "EXT-1",
                        "warehouse_id": "WH-1",
                        "warehouse_name": "Main",
                        "location_id": "A-1",
                        "location_name": "Shelf A",
                        "on_hand_quantity": "10",
                        "available_quantity": available,
                        "reserved_quantity": "1",
                        "source_updated_at": source_time.isoformat(),
                    },
                    {
                        "cursor": 2,
                        "external_sku_id": "UNMAPPED",
                        "warehouse_id": "WH-1",
                        "location_id": "A-2",
                        "on_hand_quantity": "4",
                        "available_quantity": "4",
                        "source_updated_at": source_time.isoformat(),
                    },
                ],
            },
            "credentials": {
                "token": "showra-sandbox-token",
                "webhook_secret": "hook-key",
            },
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="fixture-wms",
        **headers,
    )
    assert response.status_code == 201
    assert "secret_ref" not in response.data
    assert "credentials" not in response.data
    assert response.data["credentials_configured"] is True
    connection = ExternalSystemConnection.objects.get(id=response.data["id"])
    secret = IntegrationSecret.objects.get(organization=organization, ref=connection.secret_ref)
    assert "showra-sandbox-token" not in secret.protected_payload
    ExternalSkuMapping.objects.create(
        organization=organization,
        connection=connection,
        variant=variant,
        external_sku_id="EXT-1",
        sync_status="SYNCED",
    )
    return connection


@pytest.mark.django_db
def test_fixture_wms_connection_incremental_sync_secrets_and_tenant_roles(wms_context):
    organization, _, viewer, _, client, headers = wms_context
    connection = _create_connection(wms_context)

    tested = client.post(reverse("integration-test", args=[connection.id]), {}, **headers)
    assert tested.status_code == 200
    warehouses = client.get(reverse("integration-warehouses", args=[connection.id]), **headers)
    assert warehouses.status_code == 200
    assert warehouses.data["warehouses"][0]["locations"][0]["location_id"] == "A-1"
    activated = client.post(reverse("integration-activate", args=[connection.id]), {}, **headers)
    assert activated.status_code == 200

    with patch("domains.integrations.views.sync_inventory_connection.delay"):
        queued = client.post(
            reverse("integration-sync", args=[connection.id]),
            {},
            HTTP_IDEMPOTENCY_KEY="manual-sync-1",
            **headers,
        )
    assert queued.status_code == 202
    sync_inventory_connection.run(queued.data["id"])
    queued_run = IntegrationSyncRun.objects.get(id=queued.data["id"])
    assert queued_run.status == SyncRunStatus.SUCCEEDED, queued_run.error_summary
    connection.refresh_from_db()
    assert connection.cursor == "2"
    assert connection.last_sync_at is not None
    assert connection.last_success_at is not None
    assert InventorySnapshot.objects.get(connection=connection).available_quantity == 2
    assert IntegrationMappingError.objects.filter(connection=connection).count() == 1

    run = IntegrationSyncRun.objects.create(
        organization=organization,
        connection=connection,
        type=SyncRunType.PROVIDER_PULL,
    )
    sync_inventory_connection.run(str(run.id))
    run.refresh_from_db()
    assert run.status == SyncRunStatus.SUCCEEDED
    assert run.result["imported"] == 0
    assert InventorySnapshot.objects.filter(connection=connection).count() == 1

    scheduled = client.patch(
        reverse("integration-schedule", args=[connection.id]),
        {"enabled": True, "interval_minutes": 15},
        format="json",
        **headers,
    )
    assert scheduled.status_code == 200
    assert scheduled.data["next_scheduled_at"] is not None
    runs_before_schedule = IntegrationSyncRun.objects.filter(connection=connection).count()
    with patch("domains.integrations.tasks.sync_inventory_connection.delay") as delay:
        assert run_scheduled_inventory_syncs.run() == 1
        assert run_scheduled_inventory_syncs.run() == 0
        assert delay.call_count == 0  # on_commit is deferred by the test transaction
    assert IntegrationSyncRun.objects.filter(connection=connection).count() == (
        runs_before_schedule + 1
    )

    viewer_client = APIClient()
    viewer_client.force_authenticate(viewer)
    assert (
        viewer_client.post(
            reverse("integration-sync", args=[connection.id]),
            {},
            HTTP_IDEMPOTENCY_KEY="viewer-sync",
            **headers,
        ).status_code
        == 403
    )
    other = Organization.objects.create(name="Other", slug="other-wms")
    other_owner = User.objects.create_user(username="other-wms-owner")
    OrganizationMember.objects.create(
        organization=other, user=other_owner, role=OrganizationRole.OWNER
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    assert (
        other_client.get(
            reverse("integration-detail", args=[connection.id]),
            HTTP_X_ORGANIZATION_ID=str(other.id),
        ).status_code
        == 404
    )


def _signed_webhook(client, connection, event_id, payload, secret="hook-key", timestamp=None):
    timestamp = timestamp or int(time.time())
    body = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(
        secret.encode(),
        str(timestamp).encode() + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        reverse("public-inventory-webhook", args=[connection.id]),
        data=body,
        content_type="application/json",
        HTTP_X_SHOWRA_TIMESTAMP=str(timestamp),
        HTTP_X_SHOWRA_EVENT_ID=event_id,
        HTTP_X_SHOWRA_SIGNATURE=f"sha256={signature}",
    )


@pytest.mark.django_db
def test_webhook_signature_duplicate_expiry_and_out_of_order(wms_context):
    _, _, _, _, client, headers = wms_context
    connection = _create_connection(
        wms_context,
        source_time=timezone.now() - timedelta(minutes=2),
    )
    client.post(reverse("integration-activate", args=[connection.id]), {}, **headers)
    occurred = timezone.now()
    payload = {
        "occurred_at": occurred.isoformat(),
        "cursor": "5",
        "inventory": [
            {
                "external_sku_id": "EXT-1",
                "warehouse_id": "WH-1",
                "location_id": "A-1",
                "on_hand_quantity": "8",
                "available_quantity": "7",
                "reserved_quantity": "1",
                "source_updated_at": occurred.isoformat(),
            }
        ],
    }
    with patch("domains.integrations.views.process_inventory_webhook.delay"):
        accepted = _signed_webhook(client, connection, "evt-1", payload)
    assert accepted.status_code == 202
    inbox = IntegrationWebhookInbox.objects.get(event_id="evt-1")
    process_inventory_webhook.run(str(inbox.id))
    inbox.refresh_from_db()
    assert inbox.status == "PROCESSED", inbox.error_code
    connection.refresh_from_db()
    assert connection.cursor == "5"
    assert InventorySnapshot.objects.get(connection=connection).available_quantity == 7

    duplicate = _signed_webhook(client, connection, "evt-1", payload)
    assert duplicate.status_code == 202
    assert duplicate.data["classification"] == "DUPLICATE"
    assert IntegrationWebhookInbox.objects.filter(event_id="evt-1").count() == 1

    conflict_payload = {
        **payload,
        "inventory": [{**payload["inventory"][0], "available_quantity": "6"}],
    }
    conflict = _signed_webhook(client, connection, "evt-1", conflict_payload)
    assert conflict.status_code == 409
    assert conflict.data["classification"] == "EVENT_ID_CONFLICT"
    assert AuditLog.objects.filter(
        action="integration.webhook_event_id_conflict",
        entity_id=inbox.id,
    ).exists()

    older = {**payload, "occurred_at": (occurred - timedelta(seconds=1)).isoformat()}
    out_of_order = _signed_webhook(client, connection, "evt-2", older)
    assert out_of_order.status_code == 409
    assert out_of_order.data["classification"] == "OUT_OF_ORDER"
    assert IntegrationWebhookInbox.objects.get(event_id="evt-2").status == "OUT_OF_ORDER"

    expired_payload = {
        **payload,
        "occurred_at": (timezone.now() - timedelta(minutes=10)).isoformat(),
    }
    expired = _signed_webhook(client, connection, "evt-3", expired_payload)
    assert expired.status_code == 409
    assert expired.data["classification"] == "EXPIRED"
    assert IntegrationWebhookInbox.objects.get(event_id="evt-3").status == "EXPIRED"

    bad = _signed_webhook(client, connection, "evt-bad", payload, secret="wrong")
    assert bad.status_code == 401
    assert bad.data["code"] == "BAD_SIGNATURE"
    rejected = IntegrationWebhookInbox.objects.get(event_id="evt-bad")
    assert rejected.status == "REJECTED"
    assert rejected.error_code == "BAD_SIGNATURE"
    assert rejected.payload == {}
    assert "wrong" not in str(rejected.payload)


@pytest.mark.django_db
def test_alert_dedup_ack_recovery_and_provider_retry(wms_context):
    organization, _, viewer, _, client, headers = wms_context
    connection = _create_connection(wms_context, available="1")
    client.post(reverse("integration-activate", args=[connection.id]), {}, **headers)
    low_rule = client.post(
        reverse("inventory-alert-rule-list"),
        {"name": "Low", "type": "LOW_STOCK", "connection": str(connection.id), "threshold": 2},
        format="json",
        **headers,
    )
    assert low_rule.status_code == 201
    run = IntegrationSyncRun.objects.create(
        organization=organization, connection=connection, type=SyncRunType.PROVIDER_PULL
    )
    sync_inventory_connection.run(str(run.id))
    run.refresh_from_db()
    assert run.status == SyncRunStatus.SUCCEEDED, run.error_summary
    alert = InventoryAlert.objects.get(rule_id=low_rule.data["id"])
    assert Notification.objects.filter(entity_id=alert.id).count() == 1
    assigned = client.post(
        reverse("inventory-alert-assign", args=[alert.id]),
        {"assigned_to_id": viewer.id},
        format="json",
        **headers,
    )
    assert assigned.status_code == 200
    assert assigned.data["assigned_to"] == viewer.id
    viewer_client = APIClient()
    viewer_client.force_authenticate(viewer)
    viewer_alerts = viewer_client.get(reverse("inventory-alert-list"), **headers)
    assert viewer_alerts.status_code == 200
    assert {item["id"] for item in viewer_alerts.data} == {str(alert.id)}
    assert (
        viewer_client.post(
            reverse("inventory-alert-assign", args=[alert.id]),
            {"assigned_to_id": viewer.id},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    ack = viewer_client.post(reverse("inventory-alert-acknowledge", args=[alert.id]), {}, **headers)
    assert ack.status_code == 200
    assert ack.data["acknowledged_at"] is not None

    connection.config["fixture_inventory"][0].update(
        {
            "cursor": 3,
            "available_quantity": "8",
            "source_updated_at": (timezone.now() + timedelta(seconds=1)).isoformat(),
        }
    )
    connection.save(update_fields=["config", "updated_at"])
    recovery = IntegrationSyncRun.objects.create(
        organization=organization, connection=connection, type=SyncRunType.PROVIDER_PULL
    )
    sync_inventory_connection.run(str(recovery.id))
    alert.refresh_from_db()
    assert alert.status == "RESOLVED"
    assert alert.resolved_at is not None

    client.post(
        reverse("inventory-alert-rule-list"),
        {
            "name": "Connection down",
            "type": "CONNECTION_FAILURE",
            "connection": str(connection.id),
        },
        format="json",
        **headers,
    )
    connection.config["force_failure"] = True
    connection.save(update_fields=["config", "updated_at"])
    failed_run = IntegrationSyncRun.objects.create(
        organization=organization, connection=connection, type=SyncRunType.PROVIDER_PULL
    )
    with patch("domains.integrations.tasks.sync_inventory_connection.apply_async") as retry:
        sync_inventory_connection.run(str(failed_run.id))
        failed_run.refresh_from_db()
        assert failed_run.status == SyncRunStatus.RETRYING
        sync_inventory_connection.run(str(failed_run.id))
        sync_inventory_connection.run(str(failed_run.id))
        assert retry.call_count == 2
    failed_run.refresh_from_db()
    connection.refresh_from_db()
    assert failed_run.status == SyncRunStatus.FAILED
    assert connection.status == "ERROR"
    assert connection.last_health["healthy"] is False
    assert (
        InventoryAlert.objects.filter(
            connection=connection, dedupe_key="connection-failure", status="OPEN"
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_fixture_wms_authenticated_demo_scenarios(wms_context):
    organization, _, viewer, variant, client, headers = wms_context
    connection = _create_connection(
        wms_context,
        source_time=timezone.now() - timedelta(minutes=2),
    )
    client.post(reverse("integration-activate", args=[connection.id]), {}, **headers)
    inventory = {
        "external_sku_id": "EXT-1",
        "warehouse_id": "WH-1",
        "warehouse_name": "Main",
        "location_id": "A-1",
        "location_name": "Shelf A",
        "on_hand_quantity": "100",
        "available_quantity": "8",
        "reserved_quantity": "2",
    }
    with patch("domains.integrations.views.process_inventory_webhook.delay"):
        update = client.post(
            reverse("integration-fixture-event", args=[connection.id]),
            {"scenario": "update", "event_id": "demo-stock-8", "inventory": inventory},
            format="json",
            **headers,
        )
    assert update.status_code == 202
    assert update.data["simulated"] is True
    inbox = IntegrationWebhookInbox.objects.get(event_id="demo-stock-8")
    process_inventory_webhook.run(str(inbox.id))
    assert InventorySnapshot.objects.get(connection=connection).available_quantity == 8

    duplicate = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {"scenario": "duplicate", "event_id": "demo-stock-8"},
        format="json",
        **headers,
    )
    assert duplicate.status_code == 202
    assert duplicate.data["classification"] == "DUPLICATE"
    out_of_order = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {
            "scenario": "out_of_order",
            "event_id": "demo-old",
            "occurred_at": (timezone.now() - timedelta(seconds=2)).isoformat(),
            "inventory": {**inventory, "available_quantity": "1"},
        },
        format="json",
        **headers,
    )
    assert out_of_order.status_code == 409
    assert out_of_order.data["classification"] == "OUT_OF_ORDER"
    assert InventorySnapshot.objects.get(connection=connection).available_quantity == 8

    fixture_bad = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {"scenario": "bad_signature", "event_id": "demo-bad-signature"},
        format="json",
        **headers,
    )
    assert fixture_bad.status_code == 401
    fixture_rejection = IntegrationWebhookInbox.objects.get(
        connection=connection, event_id="demo-bad-signature"
    )
    assert fixture_rejection.payload == {}
    assert fixture_rejection.error_code == "BAD_SIGNATURE"
    rate_limited = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {"scenario": "rate_limited"},
        format="json",
        **headers,
    )
    assert rate_limited.status_code == 429
    assert IntegrationSyncRun.objects.filter(id=rate_limited.data["run_id"]).exists()
    timeout = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {"scenario": "timeout"},
        format="json",
        **headers,
    )
    assert timeout.status_code == 504
    assert IntegrationSyncRun.objects.filter(id=timeout.data["run_id"]).exists()
    with patch("domains.integrations.views.sync_inventory_connection.delay"):
        down = client.post(
            reverse("integration-fixture-event", args=[connection.id]),
            {"scenario": "provider_down"},
            format="json",
            **headers,
        )
    assert down.status_code == 202
    connection.refresh_from_db()
    assert connection.config["force_failure"] is True
    with patch("domains.integrations.views.process_inventory_webhook.delay"):
        recovered = client.post(
            reverse("integration-fixture-event", args=[connection.id]),
            {"scenario": "recover", "event_id": "demo-recover"},
            format="json",
            **headers,
        )
    assert recovered.status_code == 202
    connection.refresh_from_db()
    assert "force_failure" not in connection.config
    assert connection.status == "ACTIVE"

    policy = InventoryDisplayPolicy.objects.create(
        organization=organization,
        mode="EXACT_AVAILABLE",
        hide_when_stale=False,
    )
    stale_response = client.post(
        reverse("integration-fixture-event", args=[connection.id]),
        {"scenario": "stale"},
        format="json",
        **headers,
    )
    assert stale_response.status_code == 200
    stale_inventory = public_inventory_for_product(
        product=variant.product,
        page_type="PUBLIC_CATALOG",
    )
    assert stale_inventory["stale"] is True
    assert stale_inventory["connection_status"] == "ACTIVE"
    policy.hide_when_stale = True
    policy.save(update_fields=["hide_when_stale", "updated_at"])
    assert (
        public_inventory_for_product(
            product=variant.product,
            page_type="PUBLIC_CATALOG",
        )
        is None
    )
    policy.hide_when_stale = False
    policy.save(update_fields=["hide_when_stale", "updated_at"])
    with patch("domains.integrations.views.process_inventory_webhook.delay"):
        fresh_recovery = client.post(
            reverse("integration-fixture-event", args=[connection.id]),
            {"scenario": "recover", "event_id": "demo-fresh-recovery"},
            format="json",
            **headers,
        )
    assert fresh_recovery.status_code == 202
    recovery_inbox = IntegrationWebhookInbox.objects.get(event_id="demo-fresh-recovery")
    process_inventory_webhook.run(str(recovery_inbox.id))
    recovered_inventory = public_inventory_for_product(
        product=variant.product,
        page_type="PUBLIC_CATALOG",
    )
    assert recovered_inventory["stale"] is False

    viewer_client = APIClient()
    viewer_client.force_authenticate(viewer)
    assert (
        viewer_client.post(
            reverse("integration-fixture-event", args=[connection.id]),
            {"scenario": "bad_signature"},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    csv_connection = ExternalSystemConnection.objects.create(
        organization=connection.organization,
        name="Production-like WMS",
        provider_key="csv",
        kind="WMS",
    )
    assert (
        client.post(
            reverse("integration-fixture-event", args=[csv_connection.id]),
            {"scenario": "bad_signature"},
            format="json",
            **headers,
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_fixture_wms_default_100_skus_selected_warehouse_and_token(wms_context):
    organization, _, _, variant, client, headers = wms_context

    def create(name, config, token, key):
        response = client.post(
            reverse("integration-list"),
            {
                "name": name,
                "provider_key": "fixture_wms",
                "kind": "WMS",
                "direction": "IMPORT_ONLY",
                "config": {"require_token": True, **config},
                "credentials": {"token": token},
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
            **headers,
        )
        assert response.status_code == 201
        return ExternalSystemConnection.objects.get(id=response.data["id"])

    all_connection = create(
        "Default 100",
        {},
        "showra-sandbox-token",
        "fixture-default-100",
    )
    ExternalSkuMapping.objects.create(
        organization=organization,
        connection=all_connection,
        variant=variant,
        external_sku_id="FIX-001",
        sync_status="SYNCED",
    )
    health = client.post(reverse("integration-test", args=[all_connection.id]), {}, **headers)
    assert health.status_code == 200
    assert health.data["health"]["inventory_count"] == 100
    client.post(reverse("integration-activate", args=[all_connection.id]), {}, **headers)
    run = IntegrationSyncRun.objects.create(
        organization=organization,
        connection=all_connection,
        type=SyncRunType.PROVIDER_PULL,
    )
    sync_inventory_connection.run(str(run.id))
    run.refresh_from_db()
    assert run.status == SyncRunStatus.SUCCEEDED
    assert run.total_rows == 100
    assert run.result["mapping_errors"] == 99
    assert IntegrationMappingError.objects.filter(connection=all_connection).count() == 99
    first_snapshot = InventorySnapshot.objects.get(connection=all_connection)
    assert first_snapshot.available_quantity == Decimal("100")
    assert first_snapshot.on_hand_quantity == Decimal("100")
    assert first_snapshot.source_updated_at >= timezone.now() - timedelta(minutes=1)

    selected = create(
        "Selected warehouse",
        {"selected_warehouse_ids": ["WH-2"]},
        "showra-sandbox-token",
        "fixture-selected-wh2",
    )
    ExternalSkuMapping.objects.create(
        organization=organization,
        connection=selected,
        variant=variant,
        external_sku_id="FIX-026",
        sync_status="SYNCED",
    )
    client.post(reverse("integration-activate", args=[selected.id]), {}, **headers)
    selected_run = IntegrationSyncRun.objects.create(
        organization=organization,
        connection=selected,
        type=SyncRunType.PROVIDER_PULL,
    )
    sync_inventory_connection.run(str(selected_run.id))
    selected_run.refresh_from_db()
    assert selected_run.total_rows == 25
    assert InventorySnapshot.objects.filter(connection=selected).count() == 1
    assert InventorySnapshot.objects.get(connection=selected).warehouse_id == "WH-2"

    invalid = create(
        "Invalid credential",
        {},
        "wrong-sandbox-token",
        "fixture-invalid-token",
    )
    invalid_test = client.post(reverse("integration-test", args=[invalid.id]), {}, **headers)
    assert invalid_test.status_code == 400
    assert invalid_test.data["details"]["error_code"] == "AUTH_FAILED"
    sensitive = client.post(
        reverse("integration-list"),
        {
            "name": "Sensitive config forbidden",
            "provider_key": "fixture_wms",
            "kind": "WMS",
            "config": {"nested": {"client_secret": "must-not-save"}},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="fixture-sensitive-config",
        **headers,
    )
    assert sensitive.status_code == 400
    legacy = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Legacy secret config",
        provider_key="fixture_wms",
        kind="WMS",
        config={"nested": {"token": "legacy-leak", "safe": "visible"}},
    )
    legacy_get = client.get(reverse("integration-detail", args=[legacy.id]), **headers)
    assert legacy_get.status_code == 200
    assert legacy_get.data["config"] == {"nested": {"safe": "visible"}}
    assert "legacy-leak" not in str(legacy_get.data)
