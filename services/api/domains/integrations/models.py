from django.conf import settings
from django.db import models
from django.utils import timezone

from domains.common.models import OrganizationScopedModel
from domains.products.models import ProductVariant


class ExternalSystemKind(models.TextChoices):
    WMS = "WMS", "WMS"
    ERP = "ERP", "ERP"
    INVENTORY = "INVENTORY", "Inventory system"
    CUSTOM = "CUSTOM", "Custom system"


class ConnectionDirection(models.TextChoices):
    IMPORT_ONLY = "IMPORT_ONLY", "Import only"
    EXPORT_ONLY = "EXPORT_ONLY", "Export only"
    BIDIRECTIONAL = "BIDIRECTIONAL", "Bidirectional"


class ConnectionStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    ERROR = "ERROR", "Error"


class MappingSyncStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    SYNCED = "SYNCED", "Synced"
    ERROR = "ERROR", "Error"


class InventoryStatus(models.TextChoices):
    IN_STOCK = "IN_STOCK", "In stock"
    LOW_STOCK = "LOW_STOCK", "Low stock"
    OUT_OF_STOCK = "OUT_OF_STOCK", "Out of stock"
    BACKORDER = "BACKORDER", "Backorder"
    UNKNOWN = "UNKNOWN", "Unknown"


class InventoryDisplayMode(models.TextChoices):
    HIDDEN = "HIDDEN", "Hidden"
    STATUS_ONLY = "STATUS_ONLY", "Status only"
    EXACT_AVAILABLE = "EXACT_AVAILABLE", "Exact available quantity"


class SyncRunType(models.TextChoices):
    PRODUCT_IMPORT = "PRODUCT_IMPORT", "Product import"
    PRODUCT_EXPORT = "PRODUCT_EXPORT", "Product export"
    INVENTORY_IMPORT = "INVENTORY_IMPORT", "Inventory import"
    PROVIDER_PULL = "PROVIDER_PULL", "Provider pull"
    WEBHOOK = "WEBHOOK", "Webhook"


class SyncRunStatus(models.TextChoices):
    RUNNING = "RUNNING", "Running"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED = "FAILED", "Failed"
    RETRYING = "RETRYING", "Retrying"


class ExternalSystemConnection(OrganizationScopedModel):
    name = models.CharField(max_length=160)
    provider_key = models.SlugField(max_length=120, default="csv")
    kind = models.CharField(max_length=16, choices=ExternalSystemKind)
    direction = models.CharField(
        max_length=20,
        choices=ConnectionDirection,
        default=ConnectionDirection.BIDIRECTIONAL,
    )
    status = models.CharField(
        max_length=16,
        choices=ConnectionStatus,
        default=ConnectionStatus.DRAFT,
    )
    capabilities = models.JSONField(default=list, blank=True)
    config = models.JSONField(default=dict, blank=True)
    secret_ref = models.CharField(max_length=160, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)
    tested_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    cursor = models.CharField(max_length=255, blank=True)
    retry_count = models.PositiveSmallIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    last_health = models.JSONField(default=dict, blank=True)
    schedule_enabled = models.BooleanField(default=False)
    schedule_interval_minutes = models.PositiveIntegerField(default=15)
    next_scheduled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_org_external_connection_name",
            )
        ]
        indexes = [models.Index(fields=["organization", "status", "kind"])]


class ExternalSkuMapping(OrganizationScopedModel):
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="sku_mappings",
    )
    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        related_name="external_mappings",
    )
    external_sku_id = models.CharField(max_length=255)
    external_product_id = models.CharField(max_length=255, blank=True)
    sync_status = models.CharField(
        max_length=16,
        choices=MappingSyncStatus,
        default=MappingSyncStatus.PENDING,
    )
    last_exported_at = models.DateTimeField(null=True, blank=True)
    last_imported_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)
    sync_metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "external_sku_id"],
                name="unique_connection_external_sku",
            ),
            models.UniqueConstraint(
                fields=["connection", "variant"],
                name="unique_connection_variant_mapping",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "connection", "sync_status"]),
            models.Index(fields=["organization", "variant"]),
        ]


class InventorySnapshot(OrganizationScopedModel):
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="inventory_snapshots",
    )
    sku_mapping = models.ForeignKey(
        ExternalSkuMapping,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inventory_snapshots",
    )
    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        related_name="inventory_snapshots",
    )
    external_sku_id = models.CharField(max_length=255)
    warehouse_id = models.CharField(max_length=160, blank=True)
    warehouse_name = models.CharField(max_length=255, blank=True)
    location_id = models.CharField(max_length=160, blank=True)
    location_name = models.CharField(max_length=255, blank=True)
    on_hand_quantity = models.DecimalField(max_digits=18, decimal_places=4)
    available_quantity = models.DecimalField(max_digits=18, decimal_places=4)
    reserved_quantity = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    inventory_status = models.CharField(
        max_length=20,
        choices=InventoryStatus,
        default=InventoryStatus.UNKNOWN,
    )
    source_updated_at = models.DateTimeField()
    synced_at = models.DateTimeField(default=timezone.now)
    raw_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "connection",
                    "external_sku_id",
                    "warehouse_id",
                    "location_id",
                ],
                name="unique_inventory_snapshot_location",
            ),
            models.CheckConstraint(
                condition=models.Q(on_hand_quantity__gte=0),
                name="inventory_on_hand_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(available_quantity__gte=0),
                name="inventory_available_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(reserved_quantity__gte=0),
                name="inventory_reserved_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(available_quantity__lte=models.F("on_hand_quantity")),
                name="inventory_available_lte_on_hand",
            ),
            models.CheckConstraint(
                condition=models.Q(reserved_quantity__lte=models.F("on_hand_quantity")),
                name="inventory_reserved_lte_on_hand",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "variant", "inventory_status"]),
            models.Index(fields=["organization", "connection", "-source_updated_at"]),
        ]


class InventoryDisplayPolicy(OrganizationScopedModel):
    mode = models.CharField(
        max_length=24,
        choices=InventoryDisplayMode,
        default=InventoryDisplayMode.HIDDEN,
    )
    targeted_only = models.BooleanField(default=False)
    stale_after_minutes = models.PositiveIntegerField(default=60)
    hide_when_stale = models.BooleanField(default=True)
    allow_inquiry_when_unavailable = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization"], name="unique_inventory_display_policy")
        ]


class IntegrationSyncRun(OrganizationScopedModel):
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="sync_runs",
    )
    type = models.CharField(max_length=24, choices=SyncRunType)
    status = models.CharField(
        max_length=16,
        choices=SyncRunStatus,
        default=SyncRunStatus.RUNNING,
    )
    conflict_policy = models.CharField(max_length=32, blank=True)
    source_filename = models.CharField(max_length=255, blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="integration_sync_runs",
    )
    total_rows = models.PositiveIntegerField(default=0)
    processed_rows = models.PositiveIntegerField(default=0)
    result = models.JSONField(default=dict, blank=True)
    error_summary = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "connection", "-started_at"]),
            models.Index(fields=["organization", "status", "-started_at"]),
        ]


class IntegrationSecret(OrganizationScopedModel):
    ref = models.CharField(max_length=160, unique=True)
    protected_payload = models.TextField()


class IntegrationWebhookInbox(OrganizationScopedModel):
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="webhook_events",
    )
    event_id = models.CharField(max_length=160)
    event_type = models.CharField(max_length=80, default="inventory.updated")
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    payload_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=24, default="QUEUED")
    run = models.OneToOneField(
        IntegrationSyncRun,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="webhook_event",
    )
    error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "event_id"],
                name="unique_connection_webhook_event",
            )
        ]
        indexes = [models.Index(fields=["organization", "connection", "-received_at"])]


class IntegrationMappingError(OrganizationScopedModel):
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="mapping_errors",
    )
    external_sku_id = models.CharField(max_length=255)
    error_code = models.CharField(max_length=80)
    message = models.CharField(max_length=500)
    payload = models.JSONField(default=dict, blank=True)
    occurrence_count = models.PositiveIntegerField(default=1)
    last_seen_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "external_sku_id", "error_code"],
                name="unique_connection_mapping_error",
            )
        ]
        indexes = [models.Index(fields=["organization", "connection", "resolved_at"])]


class InventoryAlertType(models.TextChoices):
    LOW_STOCK = "LOW_STOCK", "Low stock"
    CONNECTION_FAILURE = "CONNECTION_FAILURE", "Connection failure"
    STALE = "STALE", "Stale inventory"


class InventoryAlertRule(OrganizationScopedModel):
    name = models.CharField(max_length=160)
    type = models.CharField(max_length=32, choices=InventoryAlertType)
    connection = models.ForeignKey(
        ExternalSystemConnection,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="alert_rules",
    )
    threshold = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    stale_after_minutes = models.PositiveIntegerField(default=60)
    enabled = models.BooleanField(default=True)


class InventoryAlert(OrganizationScopedModel):
    rule = models.ForeignKey(
        InventoryAlertRule,
        on_delete=models.CASCADE,
        related_name="alerts",
    )
    connection = models.ForeignKey(
        ExternalSystemConnection,
        on_delete=models.CASCADE,
        related_name="inventory_alerts",
    )
    variant = models.ForeignKey(
        ProductVariant,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    snapshot = models.ForeignKey(
        InventorySnapshot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    dedupe_key = models.CharField(max_length=500)
    status = models.CharField(max_length=16, default="OPEN")
    opened_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="acknowledged_inventory_alerts",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_inventory_alerts",
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="inventory_alert_assignments",
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    last_observed_at = models.DateTimeField(default=timezone.now)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["rule", "dedupe_key"],
                name="unique_inventory_alert_dedupe",
            )
        ]
        indexes = [models.Index(fields=["organization", "status", "-opened_at"])]
