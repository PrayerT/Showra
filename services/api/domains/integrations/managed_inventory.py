from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from domains.accounts.models import AuditLog, Organization
from domains.common.api import json_safe

from .automation import (
    complete_inventory_sync,
    connection_credentials,
    pull_provider_inventory,
)
from .models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationMappingError,
    IntegrationSyncRun,
    InventorySnapshot,
    SyncRunStatus,
    SyncRunType,
)
from .providers import get_inventory_provider
from .providers.base import InventoryProviderError
from .secret_store import SecretStoreError, get_secret_store
from .services import auto_map_exact_skus

MANAGED_PROVIDER_KEY = "inventree"
MANAGED_CONNECTION_NAME = "Showra 托管仓库"


@dataclass(frozen=True)
class ManagedInventoryError(Exception):
    code: str
    http_status: int
    run: IntegrationSyncRun | None = None


def _connection_queryset(organization, *, for_update=False):
    queryset = ExternalSystemConnection.objects.filter(
        organization=organization,
        provider_key=MANAGED_PROVIDER_KEY,
    ).annotate(
        managed_priority=Case(
            When(status="ACTIVE", then=Value(0)),
            When(status="ERROR", then=Value(1)),
            When(status="DRAFT", then=Value(2)),
            default=Value(3),
            output_field=IntegerField(),
        )
    )
    if for_update:
        queryset = queryset.select_for_update()
    return queryset.order_by("managed_priority", "created_at", "id")


def get_managed_inventory_connection(organization, *, for_update=False):
    return _connection_queryset(organization, for_update=for_update).first()


def _server_runtime_is_bound_to(organization):
    binding = str(settings.SHOWRA_MANAGED_INVENTORY_ORGANIZATION or "").strip()
    return binding in {str(organization.id), organization.slug}


def _server_runtime_values(organization):
    if not _server_runtime_is_bound_to(organization):
        raise ManagedInventoryError("MANAGED_INVENTORY_UNAVAILABLE", 503)
    base_url = str(settings.SHOWRA_MANAGED_INVENTORY_BASE_URL or "").strip()
    token = str(settings.SHOWRA_MANAGED_INVENTORY_API_TOKEN or "").strip()
    if not base_url or not token:
        raise ManagedInventoryError("MANAGED_INVENTORY_UNAVAILABLE", 503)
    return {
        "base_url": base_url,
        "token": token,
        "source_timezone": str(
            settings.SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE or "Asia/Shanghai"
        ).strip(),
        "verify_ssl": bool(settings.SHOWRA_MANAGED_INVENTORY_VERIFY_SSL),
    }


def _next_connection_name(organization):
    used = set(
        ExternalSystemConnection.objects.filter(organization=organization).values_list(
            "name", flat=True
        )
    )
    if MANAGED_CONNECTION_NAME not in used:
        return MANAGED_CONNECTION_NAME
    suffix = 2
    while f"{MANAGED_CONNECTION_NAME} {suffix}" in used:
        suffix += 1
    return f"{MANAGED_CONNECTION_NAME} {suffix}"


def _create_managed_connection(organization):
    runtime = _server_runtime_values(organization)
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name=_next_connection_name(organization),
        provider_key=MANAGED_PROVIDER_KEY,
        kind="WMS",
        direction="IMPORT_ONLY",
        status="DRAFT",
        capabilities=["INVENTORY_IMPORT"],
        config={
            "base_url": runtime["base_url"],
            "sku_field": "ipn",
            "source_timezone": runtime["source_timezone"],
            "timeout_seconds": 10,
            "page_size": 100,
            "verify_ssl": runtime["verify_ssl"],
            "selected_warehouse_ids": [],
        },
    )
    connection.secret_ref = get_secret_store().put(
        organization=organization,
        payload={"token": runtime["token"]},
    )
    connection.save(update_fields=["secret_ref", "updated_at"])
    return connection


def _complete_existing_connection_configuration(connection):
    config = dict(connection.config or {})
    credentials_available = bool(connection.secret_ref)
    if credentials_available:
        try:
            credentials_available = bool(
                str(connection_credentials(connection).get("token", "")).strip()
            )
        except SecretStoreError:
            credentials_available = False

    if config.get("base_url") and credentials_available:
        config.setdefault("sku_field", "ipn")
        if config != (connection.config or {}):
            connection.config = config
            connection.cursor = ""
            connection.save(update_fields=["config", "cursor", "updated_at"])
        return connection

    runtime = _server_runtime_values(connection.organization)
    if not config.get("base_url"):
        config.update(
            {
                "base_url": runtime["base_url"],
                "source_timezone": runtime["source_timezone"],
                "timeout_seconds": 10,
                "page_size": 100,
                "verify_ssl": runtime["verify_ssl"],
            }
        )
    config.setdefault("sku_field", "ipn")
    connection.config = config
    connection.cursor = ""
    if not credentials_available:
        connection.secret_ref = get_secret_store().put(
            organization=connection.organization,
            payload={"token": runtime["token"]},
            ref=connection.secret_ref or None,
        )
    connection.save(update_fields=["config", "cursor", "secret_ref", "updated_at"])
    return connection


def _record_connection_failure(connection, *, code):
    now = timezone.now()
    connection.status = "ERROR"
    connection.last_error_at = now
    connection.last_error_code = str(code)[:80]
    connection.last_health = {
        "healthy": False,
        "checked_at": now.isoformat(),
    }
    connection.save(
        update_fields=[
            "status",
            "last_error_at",
            "last_error_code",
            "last_health",
            "updated_at",
        ]
    )


def _raise_provider_error(connection, error, *, run=None):
    code = str(getattr(error, "code", type(error).__name__))[:80]
    _record_connection_failure(connection, code=code)
    if run is not None:
        run.status = SyncRunStatus.FAILED
        run.error_summary = {
            "code": code,
            "message": "托管仓库同步失败。",
        }
        run.finished_at = timezone.now()
        run.save(
            update_fields=[
                "status",
                "error_summary",
                "finished_at",
                "updated_at",
            ]
        )
    raise ManagedInventoryError(
        "MANAGED_INVENTORY_UNAVAILABLE",
        502 if isinstance(error, InventoryProviderError) and error.retryable else 503,
        run=run,
    ) from error


def _activate_connection(connection):
    provider = get_inventory_provider(MANAGED_PROVIDER_KEY)
    try:
        credentials = connection_credentials(connection)
        health = provider.health(config=connection.config or {}, credentials=credentials)
        all_warehouses_config = {
            **(connection.config or {}),
            "selected_warehouse_ids": [],
        }
        warehouses = provider.list_warehouses(
            config=all_warehouses_config,
            credentials=credentials,
        )
    except (InventoryProviderError, SecretStoreError) as error:
        _raise_provider_error(connection, error)

    available = {
        str(item.get("warehouse_id")): item
        for item in warehouses
        if isinstance(item, dict) and str(item.get("warehouse_id", "")).strip()
    }
    if not available:
        _record_connection_failure(connection, code="WAREHOUSE_UNAVAILABLE")
        raise ManagedInventoryError("MANAGED_INVENTORY_UNAVAILABLE", 503)

    configured = [
        str(value)
        for value in (connection.config or {}).get("selected_warehouse_ids", [])
        if str(value) in available
    ]
    selected_warehouse_ids = configured or sorted(available)
    previous_selection = list((connection.config or {}).get("selected_warehouse_ids", []))
    connection.config = {
        **(connection.config or {}),
        "selected_warehouse_ids": selected_warehouse_ids,
    }
    if previous_selection != selected_warehouse_ids:
        connection.cursor = ""
    now = timezone.now()
    connection.status = "ACTIVE"
    connection.activated_at = now
    connection.tested_at = now
    connection.last_health = health
    connection.last_error_at = None
    connection.last_error_code = ""
    connection.save(
        update_fields=[
            "config",
            "cursor",
            "status",
            "activated_at",
            "tested_at",
            "last_health",
            "last_error_at",
            "last_error_code",
            "updated_at",
        ]
    )
    return connection


def enable_managed_inventory(*, organization, actor):
    Organization.objects.select_for_update().get(id=organization.id)
    connection = get_managed_inventory_connection(organization, for_update=True)
    if connection is None:
        connection = _create_managed_connection(organization)
    else:
        connection = _complete_existing_connection_configuration(connection)
    connection = _activate_connection(connection)
    AuditLog.objects.create(
        organization=organization,
        actor=actor,
        action="managed_inventory.enabled",
        entity_type="ExternalSystemConnection",
        entity_id=connection.id,
        after={"status": "ACTIVE", "warehouse_configured": True},
    )
    run = run_managed_inventory_sync(
        organization=organization,
        actor=actor,
        connection=connection,
    )
    return connection, run


def run_managed_inventory_sync(*, organization, actor, connection=None):
    if connection is None:
        connection = get_managed_inventory_connection(organization, for_update=True)
    else:
        connection = ExternalSystemConnection.objects.select_for_update().get(
            id=connection.id,
            organization=organization,
            provider_key=MANAGED_PROVIDER_KEY,
        )
    if connection is None or connection.status not in {"ACTIVE", "ERROR"}:
        raise ManagedInventoryError("MANAGED_INVENTORY_NOT_ENABLED", 409)
    if connection.sync_runs.filter(
        status__in=[SyncRunStatus.RUNNING, SyncRunStatus.RETRYING]
    ).exists():
        raise ManagedInventoryError("MANAGED_INVENTORY_SYNC_BUSY", 409)

    run = IntegrationSyncRun.objects.create(
        organization=organization,
        connection=connection,
        type=SyncRunType.PROVIDER_PULL,
        status=SyncRunStatus.RUNNING,
        initiated_by=actor,
    )
    try:
        pulled = pull_provider_inventory(connection)
        if not isinstance(pulled, dict) or not isinstance(pulled.get("records"), list):
            raise InventoryProviderError(
                "Managed inventory returned an invalid pull response",
                retryable=True,
                code="INVALID_RESPONSE",
            )
        records = pulled["records"]
        auto_mappings_created = auto_map_exact_skus(
            connection=connection,
            records=records,
        )
        result = complete_inventory_sync(
            run=run,
            payloads=records,
            next_cursor=pulled.get("next_cursor"),
            replace_existing=bool(pulled.get("full_snapshot", False)),
        )
    except (InventoryProviderError, SecretStoreError) as error:
        _raise_provider_error(connection, error, run=run)

    run.result = json_safe(
        {
            **result,
            "auto_mappings_created": auto_mappings_created,
            "snapshot_count": InventorySnapshot.objects.filter(
                organization=organization,
                connection=connection,
            ).count(),
        }
    )
    run.save(update_fields=["result", "updated_at"])
    AuditLog.objects.create(
        organization=organization,
        actor=actor,
        action="managed_inventory.synced",
        entity_type="IntegrationSyncRun",
        entity_id=run.id,
        after={
            "status": "SUCCEEDED",
            "received_rows": run.total_rows,
            "processed_rows": run.processed_rows,
            "snapshot_count": run.result["snapshot_count"],
        },
    )
    return run


def managed_inventory_status(organization):
    connection = get_managed_inventory_connection(organization)
    if connection is None:
        return {
            "enabled": False,
            "status": "NOT_ENABLED",
            "connection_id": None,
            "snapshot_count": 0,
            "mapped_sku_count": 0,
            "unmapped_sku_count": 0,
            "last_sync_at": None,
            "last_success_at": None,
            "error_summary": None,
        }

    has_error = bool(connection.last_error_code) or connection.status == "ERROR"
    if connection.status not in {"ACTIVE", "ERROR"}:
        status_value = "NOT_ENABLED"
    elif connection.status == "ACTIVE" and not has_error:
        status_value = "READY"
    else:
        status_value = "NEEDS_ATTENTION"
    error_summary = None
    if status_value == "NEEDS_ATTENTION":
        error_summary = {
            "code": "MANAGED_INVENTORY_UNAVAILABLE",
            "message": "托管仓库暂时不可用，请重试或联系平台服务人员。",
        }
    return {
        "enabled": connection.status in {"ACTIVE", "ERROR"},
        "status": status_value,
        "connection_id": str(connection.id),
        "snapshot_count": InventorySnapshot.objects.filter(
            organization=organization,
            connection=connection,
        ).count(),
        "mapped_sku_count": ExternalSkuMapping.objects.filter(
            organization=organization,
            connection=connection,
        ).count(),
        "unmapped_sku_count": IntegrationMappingError.objects.filter(
            organization=organization,
            connection=connection,
            resolved_at__isnull=True,
        ).count(),
        "last_sync_at": connection.last_sync_at,
        "last_success_at": connection.last_success_at,
        "error_summary": error_summary,
    }


def managed_inventory_sync_payload(run):
    result = run.result or {}
    return {
        "status": run.status,
        "received_rows": run.total_rows,
        "processed_rows": run.processed_rows,
        "auto_mapped_skus": int(result.get("auto_mappings_created", 0)),
        "snapshot_count": int(result.get("snapshot_count", 0)),
    }
