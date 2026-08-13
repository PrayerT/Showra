from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import models, transaction
from django.db.models import F, Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from domains.accounts.models import Notification
from domains.common.api import json_safe

from .models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationMappingError,
    InventoryAlert,
    InventoryAlertRule,
    InventoryAlertType,
    InventorySnapshot,
    InventoryStatus,
    SyncRunStatus,
)
from .providers import get_inventory_provider
from .providers.base import InventoryProviderError
from .secret_store import get_secret_store
from .services import import_inventory_records


def connection_credentials(connection):
    if not connection.secret_ref:
        return {}
    return get_secret_store().get(
        organization=connection.organization,
        ref=connection.secret_ref,
    )


def test_provider_connection(connection):
    provider = get_inventory_provider(connection.provider_key)
    return provider.health(
        config=connection.config or {},
        credentials=connection_credentials(connection),
    )


def _decimal(value, field):
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise InventoryProviderError(f"{field} is invalid", code="INVALID_PAYLOAD") from error
    if parsed < 0:
        raise InventoryProviderError(f"{field} is negative", code="INVALID_PAYLOAD")
    return parsed


def _source_time(value):
    parsed = parse_datetime(str(value))
    if parsed is None or timezone.is_naive(parsed):
        raise InventoryProviderError(
            "source_updated_at must be timezone-aware ISO 8601",
            code="INVALID_PAYLOAD",
        )
    return parsed


def _inventory_status(value, available):
    normalized = str(value or "").upper()
    if normalized in InventoryStatus.values:
        return normalized
    return InventoryStatus.OUT_OF_STOCK if available == 0 else InventoryStatus.IN_STOCK


def normalize_provider_records(*, connection, payloads):
    mappings = {
        item.external_sku_id: item
        for item in ExternalSkuMapping.objects.filter(
            organization=connection.organization,
            connection=connection,
        ).select_related("variant")
    }
    records = []
    mapping_error_count = 0
    now = timezone.now()
    for payload in payloads:
        external_sku_id = str(payload.get("external_sku_id", "")).strip()
        mapping = mappings.get(external_sku_id)
        if mapping is None:
            mapping_error, created = IntegrationMappingError.objects.update_or_create(
                organization=connection.organization,
                connection=connection,
                external_sku_id=external_sku_id or "(missing)",
                error_code="MAPPING_NOT_FOUND",
                defaults={
                    "message": "外部 SKU 尚未映射到 Showra SKU。",
                    "payload": payload,
                    "last_seen_at": now,
                    "resolved_at": None,
                },
            )
            if not created:
                IntegrationMappingError.objects.filter(id=mapping_error.id).update(
                    occurrence_count=F("occurrence_count") + 1
                )
            mapping_error_count += 1
            continue
        on_hand = _decimal(payload.get("on_hand_quantity"), "on_hand_quantity")
        available = _decimal(payload.get("available_quantity"), "available_quantity")
        reserved = _decimal(payload.get("reserved_quantity", 0), "reserved_quantity")
        if available > on_hand or reserved > on_hand:
            raise InventoryProviderError(
                "available/reserved quantity exceeds on-hand quantity",
                code="INVALID_PAYLOAD",
            )
        records.append(
            {
                "variant": mapping.variant,
                "external_sku_id": external_sku_id,
                "external_product_id": mapping.external_product_id,
                "warehouse_id": str(payload.get("warehouse_id", "")),
                "warehouse_name": str(payload.get("warehouse_name", "")),
                "location_id": str(payload.get("location_id", "")),
                "location_name": str(payload.get("location_name", "")),
                "on_hand_quantity": on_hand,
                "available_quantity": available,
                "reserved_quantity": reserved,
                "inventory_status": _inventory_status(payload.get("inventory_status"), available),
                "source_updated_at": _source_time(payload.get("source_updated_at")),
                "raw_payload": payload,
            }
        )
        IntegrationMappingError.objects.filter(
            connection=connection,
            external_sku_id=external_sku_id,
            resolved_at__isnull=True,
        ).update(resolved_at=now)
    return records, mapping_error_count


def _notify_alert(alert, title):
    Notification.objects.create(
        organization=alert.organization,
        type="INVENTORY_ALERT",
        title=title,
        message=str(alert.details),
        entity_type="InventoryAlert",
        entity_id=alert.id,
        action_url="/integrations",
    )


def _reconcile_rule(rule, connection, active):
    now = timezone.now()
    active_keys = set(active)
    existing = {
        item.dedupe_key: item
        for item in InventoryAlert.objects.filter(rule=rule, connection=connection)
    }
    for key, detail in active.items():
        alert = existing.get(key)
        created_or_reopened = False
        if alert is None:
            alert = InventoryAlert.objects.create(
                organization=connection.organization,
                rule=rule,
                connection=connection,
                variant=detail.get("variant"),
                snapshot=detail.get("snapshot"),
                dedupe_key=key,
                details=detail.get("details", {}),
            )
            created_or_reopened = True
        elif alert.status != "OPEN":
            alert.status = "OPEN"
            alert.opened_at = now
            alert.resolved_at = None
            alert.acknowledged_by = None
            alert.acknowledged_at = None
            alert.details = detail.get("details", {})
            alert.save(
                update_fields=[
                    "status",
                    "opened_at",
                    "resolved_at",
                    "acknowledged_by",
                    "acknowledged_at",
                    "details",
                    "updated_at",
                ]
            )
            created_or_reopened = True
        else:
            alert.last_observed_at = now
            alert.details = detail.get("details", {})
            alert.save(update_fields=["last_observed_at", "details", "updated_at"])
        if created_or_reopened:
            _notify_alert(alert, f"库存告警：{rule.name}")
    InventoryAlert.objects.filter(
        rule=rule,
        connection=connection,
        status="OPEN",
    ).exclude(dedupe_key__in=active_keys).update(
        status="RESOLVED",
        resolved_at=now,
        last_observed_at=now,
    )


def evaluate_inventory_alerts(connection, *, connection_failed=False):
    rules = InventoryAlertRule.objects.filter(
        organization=connection.organization,
        enabled=True,
    ).filter(models.Q(connection__isnull=True) | models.Q(connection=connection))
    for rule in rules:
        active = {}
        if rule.type == InventoryAlertType.LOW_STOCK:
            snapshots = InventorySnapshot.objects.filter(
                organization=connection.organization,
                connection=connection,
                available_quantity__lte=rule.threshold,
            ).select_related("variant")
            for snapshot in snapshots:
                key = (
                    f"low:{snapshot.external_sku_id}:{snapshot.warehouse_id}:{snapshot.location_id}"
                )
                active[key] = {
                    "variant": snapshot.variant,
                    "snapshot": snapshot,
                    "details": {
                        "available_quantity": str(snapshot.available_quantity),
                        "threshold": str(rule.threshold),
                    },
                }
        elif rule.type == InventoryAlertType.CONNECTION_FAILURE and connection_failed:
            active["connection-failure"] = {
                "details": {"last_error_code": connection.last_error_code}
            }
        elif rule.type == InventoryAlertType.STALE:
            latest = InventorySnapshot.objects.filter(connection=connection).aggregate(
                value=Max("source_updated_at")
            )["value"]
            cutoff = timezone.now() - timedelta(minutes=rule.stale_after_minutes)
            if latest is None or latest < cutoff:
                active["stale"] = {"details": {"latest_source_updated_at": latest}}
        _reconcile_rule(rule, connection, active)


@transaction.atomic
def complete_inventory_sync(*, run, payloads, next_cursor, replace_existing=False):
    connection = ExternalSystemConnection.objects.select_for_update().get(id=run.connection_id)
    records, mapping_errors = normalize_provider_records(
        connection=connection,
        payloads=payloads,
    )
    result = import_inventory_records(
        organization=connection.organization,
        connection=connection,
        records=records,
    )
    deleted_snapshots = 0
    if replace_existing:
        current_identities = {
            (
                record["external_sku_id"],
                record["warehouse_id"],
                record["location_id"],
            )
            for record in records
        }
        stale_snapshot_ids = [
            snapshot_id
            for snapshot_id, external_sku_id, warehouse_id, location_id in (
                InventorySnapshot.objects.filter(
                    organization=connection.organization,
                    connection=connection,
                ).values_list(
                    "id",
                    "external_sku_id",
                    "warehouse_id",
                    "location_id",
                )
            )
            if (external_sku_id, warehouse_id, location_id) not in current_identities
        ]
        if stale_snapshot_ids:
            deleted_snapshots = len(stale_snapshot_ids)
            InventorySnapshot.objects.filter(id__in=stale_snapshot_ids).delete()
    now = timezone.now()
    proposed_cursor = str(next_cursor or "")
    if proposed_cursor:
        try:
            if not connection.cursor or int(proposed_cursor) >= int(connection.cursor):
                connection.cursor = proposed_cursor
        except ValueError:
            connection.cursor = proposed_cursor
    connection.last_sync_at = now
    connection.last_success_at = now
    connection.last_error_at = None
    connection.last_error_code = ""
    connection.last_health = {
        "healthy": True,
        "provider": connection.provider_key,
        "checked_at": now.isoformat(),
    }
    connection.retry_count = 0
    connection.next_retry_at = None
    if connection.status == "ERROR":
        connection.status = "ACTIVE"
    connection.save(
        update_fields=[
            "cursor",
            "last_sync_at",
            "last_success_at",
            "last_error_at",
            "last_error_code",
            "last_health",
            "retry_count",
            "next_retry_at",
            "status",
            "updated_at",
        ]
    )
    run.status = SyncRunStatus.SUCCEEDED
    run.total_rows = len(payloads)
    run.processed_rows = len(records)
    run.result = json_safe(
        {
            **result,
            "mapping_errors": mapping_errors,
            "deleted_snapshots": deleted_snapshots,
            "cursor": connection.cursor,
        }
    )
    run.finished_at = now
    run.save(
        update_fields=[
            "status",
            "total_rows",
            "processed_rows",
            "result",
            "finished_at",
            "updated_at",
        ]
    )
    evaluate_inventory_alerts(connection, connection_failed=False)
    return run.result


def pull_provider_inventory(connection):
    provider = get_inventory_provider(connection.provider_key)
    return provider.pull_inventory(
        config=connection.config or {},
        credentials=connection_credentials(connection),
        cursor=connection.cursor,
    )
