from django.conf import settings
from django.db import models

from domains.common.models import OrganizationScopedModel
from domains.products.models import Product


class AssetType(models.TextChoices):
    ORIGINAL_IMAGE = "ORIGINAL_IMAGE", "Original image"
    ORIGINAL_VIDEO = "ORIGINAL_VIDEO", "Original video"
    ORIGINAL_AUDIO = "ORIGINAL_AUDIO", "Original audio"
    WHITE_BACKGROUND = "WHITE_BACKGROUND", "White background"
    SCENE_IMAGE = "SCENE_IMAGE", "Scene image"
    DETAIL_IMAGE = "DETAIL_IMAGE", "Detail image"
    DIMENSION_IMAGE = "DIMENSION_IMAGE", "Dimension image"
    PACKAGING_IMAGE = "PACKAGING_IMAGE", "Packaging image"
    GENERATED_COPY = "GENERATED_COPY", "Generated copy"
    PDF_EXPORT = "PDF_EXPORT", "PDF export"
    THREE_D_PREVIEW = "THREE_D_PREVIEW", "3D preview"
    THREE_D_HIGH_QUALITY = "THREE_D_HIGH_QUALITY", "3D high quality"
    CHANNEL_PACK_IMAGE = "CHANNEL_PACK_IMAGE", "Channel pack image"
    CERTIFICATE = "CERTIFICATE", "Certificate"
    MANUAL_UPLOAD = "MANUAL_UPLOAD", "Manual upload"


class Asset(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="assets")
    type = models.CharField(max_length=32, choices=AssetType)
    source_asset_ids = models.JSONField(default=list, blank=True)
    generated = models.BooleanField(default=False)
    model_run_id = models.UUIDField(null=True, blank=True)
    quality_level = models.CharField(max_length=16, default="STANDARD")
    qa_status = models.CharField(max_length=24, default="PENDING")
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    mime_type = models.CharField(max_length=120)
    storage_key = models.CharField(max_length=1024)
    public_visibility = models.CharField(max_length=16, default="PRIVATE")
    review_metadata = models.JSONField(default=dict, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_assets",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "storage_key"], name="unique_org_storage_key"
            )
        ]


class AssetPackStatus(models.TextChoices):
    IN_REVIEW = "IN_REVIEW", "In review"
    APPROVED = "APPROVED", "Approved"


class AssetPack(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="asset_packs")
    template_key = models.CharField(max_length=80, default="OVERSEAS_BASIC_V1")
    source_asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name="source_packs")
    idempotency_key = models.CharField(max_length=255)
    status = models.CharField(
        max_length=24, choices=AssetPackStatus, default=AssetPackStatus.IN_REVIEW
    )
    generation_label = models.CharField(max_length=160, default="规则模板生成（非 AI）")
    generated_with_ai = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_asset_packs",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="unique_org_asset_pack_idempotency",
            )
        ]


class AssetPackItemStatus(models.TextChoices):
    NEEDS_REVIEW = "NEEDS_REVIEW", "Needs review"
    APPROVED = "APPROVED", "Approved"
    FAILED = "FAILED", "Failed"


class AssetPackItem(OrganizationScopedModel):
    pack = models.ForeignKey(AssetPack, on_delete=models.CASCADE, related_name="items")
    asset = models.OneToOneField(
        Asset, on_delete=models.CASCADE, related_name="asset_pack_item"
    )
    ratio = models.CharField(max_length=16)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    filename = models.CharField(max_length=255)
    template_key = models.CharField(max_length=80)
    source_asset = models.ForeignKey(
        Asset, on_delete=models.PROTECT, related_name="derived_pack_items"
    )
    generation_label = models.CharField(max_length=160)
    generated_with_ai = models.BooleanField(default=False)
    safe_area = models.JSONField(default=dict)
    safe_area_valid = models.BooleanField(default=False)
    status = models.CharField(
        max_length=24, choices=AssetPackItemStatus, default=AssetPackItemStatus.NEEDS_REVIEW
    )
    retry_count = models.PositiveSmallIntegerField(default=0)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_pack_items",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["pack", "ratio"], name="unique_asset_pack_ratio")
        ]
