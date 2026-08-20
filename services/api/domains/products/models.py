import hashlib
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from domains.capture.models import CaptureProfile, CaptureSession
from domains.common.models import OrganizationScopedModel


class ProductStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PROCESSING = "PROCESSING", "Processing"
    NEEDS_INPUT = "NEEDS_INPUT", "Needs input"
    NEEDS_REVIEW = "NEEDS_REVIEW", "Needs review"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    ARCHIVED = "ARCHIVED", "Archived"


class SourceType(models.TextChoices):
    OBSERVED = "observed", "Observed"
    DECLARED = "declared", "Declared"
    INFERRED = "inferred", "Inferred"
    CONFIRMED = "confirmed", "Confirmed"
    IMPORTED = "imported", "Imported"


class ConfirmationStatus(models.TextChoices):
    UNCONFIRMED = "unconfirmed", "Unconfirmed"
    CONFIRMED = "confirmed", "Confirmed"
    UNKNOWN = "unknown", "Unknown"


class AttributeScope(models.TextChoices):
    PRODUCT = "PRODUCT", "Product"
    VARIANT = "VARIANT", "Variant"


class AttributeDataType(models.TextChoices):
    TEXT = "TEXT", "Text"
    NUMBER = "NUMBER", "Number"
    BOOLEAN = "BOOLEAN", "Boolean"
    ENUM = "ENUM", "Enum"
    MULTI_ENUM = "MULTI_ENUM", "Multi enum"
    DATE = "DATE", "Date"


class AttributeDefinitionStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    DEPRECATED = "DEPRECATED", "Deprecated"
    MERGED = "MERGED", "Merged"


class CategoryAttributeStatus(models.TextChoices):
    CANDIDATE = "CANDIDATE", "Candidate"
    ACTIVE = "ACTIVE", "Active"
    DEPRECATED = "DEPRECATED", "Deprecated"


class AttributeOrigin(models.TextChoices):
    SYSTEM = "SYSTEM", "System"
    MODEL = "MODEL", "Model"
    USER = "USER", "User"
    IMPORT = "IMPORT", "Import"


class AttributeValueStatus(models.TextChoices):
    PROCESSING = "PROCESSING", "Processing"
    PRESENT = "PRESENT", "Present"
    MISSING = "MISSING", "Missing"
    NOT_APPLICABLE = "NOT_APPLICABLE", "Not applicable"
    FAILED = "FAILED", "Failed"


class SchemaAdaptationStatus(models.TextChoices):
    CURRENT = "CURRENT", "Current"
    QUEUED = "QUEUED", "Queued"
    PROCESSING = "PROCESSING", "Processing"
    PARTIAL = "PARTIAL", "Partial"
    FAILED = "FAILED", "Failed"


class CatalogPublicationStatus(models.TextChoices):
    PUBLISHED = "PUBLISHED", "Published"
    PAUSED = "PAUSED", "Paused"
    ARCHIVED = "ARCHIVED", "Archived"


class CatalogProductEventType(models.TextChoices):
    PRODUCT_PUBLISHED = "PRODUCT_PUBLISHED", "Product published"
    PRODUCT_UPDATED = "PRODUCT_UPDATED", "Product updated"
    PRODUCT_ARCHIVED = "PRODUCT_ARCHIVED", "Product archived"
    PRODUCT_CAPACITY_CHANGED = "PRODUCT_CAPACITY_CHANGED", "Product capacity changed"
    PRODUCT_CERTIFICATION_CHANGED = (
        "PRODUCT_CERTIFICATION_CHANGED",
        "Product certification changed",
    )


class CatalogProductEventStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    DELIVERED = "DELIVERED", "Delivered"
    FAILED = "FAILED", "Failed"


class ProductPromotionProfileStatus(models.TextChoices):
    AI_DRAFT = "AI_DRAFT", "AI draft"
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION", "Pending confirmation"
    CONFIRMED = "CONFIRMED", "Confirmed"
    PUBLISHED = "PUBLISHED", "Published"
    REJECTED = "REJECTED", "Rejected"
    SUPERSEDED = "SUPERSEDED", "Superseded"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"
    STALE = "STALE", "Stale"


class OutboundClaimStatus(models.TextChoices):
    AI_DRAFT = "AI_DRAFT", "AI draft"
    CONFIRMED = "CONFIRMED", "Confirmed"
    REJECTED = "REJECTED", "Rejected"
    PUBLISHED = "PUBLISHED", "Published"
    SUPERSEDED = "SUPERSEDED", "Superseded"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"
    STALE = "STALE", "Stale"


class OutboundClaimType(models.TextChoices):
    PRODUCT_FACT = "PRODUCT_FACT", "Product fact"
    APPLICATION = "APPLICATION", "Application"
    TECHNICAL_BOUNDARY = "TECHNICAL_BOUNDARY", "Technical boundary"
    CAPABILITY = "CAPABILITY", "Capability"
    CERTIFICATION = "CERTIFICATION", "Certification"


def _promotion_content_hash(value) -> str:
    encoded = json.dumps(
        value,
        cls=DjangoJSONEncoder,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class Category(OrganizationScopedModel):
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
    )
    key = models.SlugField(max_length=120)
    display_name = models.CharField(max_length=160)
    schema_version = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, default="ACTIVE")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "key"], name="unique_org_category_key")
        ]
        indexes = [models.Index(fields=["organization", "parent", "display_name"])]


class AttributeDefinition(OrganizationScopedModel):
    key = models.SlugField(max_length=120)
    display_name = models.CharField(max_length=160)
    scope = models.CharField(max_length=16, choices=AttributeScope)
    data_type = models.CharField(
        max_length=16, choices=AttributeDataType, default=AttributeDataType.TEXT
    )
    canonical_unit = models.CharField(max_length=32, blank=True)
    aliases = models.JSONField(default=list, blank=True)
    enum_options = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=16,
        choices=AttributeDefinitionStatus,
        default=AttributeDefinitionStatus.ACTIVE,
    )
    merged_into = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="merged_definitions",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "key", "scope"],
                name="unique_org_attribute_key_scope",
            )
        ]
        indexes = [models.Index(fields=["organization", "scope", "status"])]


class CategoryAttribute(OrganizationScopedModel):
    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, related_name="attribute_bindings"
    )
    attribute_definition = models.ForeignKey(
        AttributeDefinition, on_delete=models.PROTECT, related_name="category_bindings"
    )
    required = models.BooleanField(default=False)
    filterable = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)
    origin = models.CharField(max_length=16, choices=AttributeOrigin, default=AttributeOrigin.USER)
    confidence = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=1,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    status = models.CharField(
        max_length=16,
        choices=CategoryAttributeStatus,
        default=CategoryAttributeStatus.CANDIDATE,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "attribute_definition"],
                name="unique_category_attribute_definition",
            )
        ]
        indexes = [models.Index(fields=["organization", "category", "status"])]


class Product(OrganizationScopedModel):
    capture_session = models.OneToOneField(
        CaptureSession, null=True, blank=True, on_delete=models.SET_NULL, related_name="product"
    )
    capture_profile = models.CharField(max_length=16, choices=CaptureProfile)
    status = models.CharField(max_length=24, choices=ProductStatus, default=ProductStatus.DRAFT)
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="products",
    )
    category_confidence = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    category_source = models.CharField(max_length=16, blank=True)
    name = models.JSONField(default=dict, blank=True)
    model_number = models.JSONField(default=dict, blank=True)
    description = models.JSONField(default=dict, blank=True)
    selling_points = models.JSONField(default=list, blank=True)
    pending_attributes = models.JSONField(default=list, blank=True)
    completeness = models.JSONField(default=dict, blank=True)
    commercial_terms = models.JSONField(default=dict, blank=True)
    certifications = models.JSONField(default=list, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)


class ProductLocalizationStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    APPROVED = "APPROVED", "Approved"
    PUBLISHED = "PUBLISHED", "Published"


class ProductLocalizationGenerationStatus(models.TextChoices):
    NONE = "NONE", "Not generated"
    NEEDS_REVIEW = "NEEDS_REVIEW", "Machine draft needs review"
    SUCCEEDED = "SUCCEEDED", "Reviewed generation"
    FAILED = "FAILED", "Generation failed"


class ProductLocalization(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="localizations")
    language = models.CharField(max_length=16)
    name = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)
    selling_points = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=16,
        choices=ProductLocalizationStatus,
        default=ProductLocalizationStatus.DRAFT,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_product_localizations",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_product_localizations",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    generation_status = models.CharField(
        max_length=20,
        choices=ProductLocalizationGenerationStatus,
        default=ProductLocalizationGenerationStatus.NONE,
    )
    generation_error_code = models.CharField(max_length=80, blank=True)
    generation_failed_at = models.DateTimeField(null=True, blank=True)
    terminology_sources = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "language"], name="unique_product_localization"
            )
        ]


class EvidenceType(models.TextChoices):
    IMAGE_OCR = "IMAGE_OCR", "Image OCR"
    IMAGE_OBSERVATION = "IMAGE_OBSERVATION", "Image observation"
    AUDIO_SEGMENT = "AUDIO_SEGMENT", "Audio segment"
    USER_DECLARATION = "USER_DECLARATION", "User declaration"
    IMPORT = "IMPORT", "Import"


class Evidence(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="evidences")
    type = models.CharField(max_length=32, choices=EvidenceType)
    source_asset_id = models.UUIDField(null=True, blank=True)
    start_ms = models.PositiveIntegerField(null=True, blank=True)
    end_ms = models.PositiveIntegerField(null=True, blank=True)
    bounding_box = models.JSONField(null=True, blank=True)
    raw_text = models.TextField(blank=True)
    created_by = models.CharField(max_length=16, default="MODEL")
    model_run_id = models.UUIDField(null=True, blank=True)


class ProductAttribute(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="attributes")
    attribute_definition = models.ForeignKey(
        AttributeDefinition,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="product_values",
    )
    key = models.SlugField(max_length=120)
    display_name = models.CharField(max_length=160)
    value = models.JSONField(null=True, blank=True)
    unit = models.CharField(max_length=32, blank=True)
    source_type = models.CharField(max_length=16, choices=SourceType)
    evidence_ids = models.JSONField(default=list, blank=True)
    confidence = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    confirmation_status = models.CharField(
        max_length=16, choices=ConfirmationStatus, default=ConfirmationStatus.UNCONFIRMED
    )
    visibility = models.CharField(max_length=16, default="PRIVATE")
    value_status = models.CharField(
        max_length=20,
        choices=AttributeValueStatus,
        default=AttributeValueStatus.PRESENT,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "key"], name="unique_product_attribute"),
            models.UniqueConstraint(
                fields=["product", "attribute_definition"],
                name="unique_product_attribute_definition",
            ),
        ]


class ProductVariant(OrganizationScopedModel):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    sku = models.CharField(max_length=160)
    option_values = models.JSONField(default=dict)
    moq = models.PositiveIntegerField(null=True, blank=True)
    price_policy = models.CharField(max_length=32, default="HIDDEN")
    price = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    lead_time_days = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, default="ACTIVE")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "sku"], name="unique_org_sku")
        ]


class VariantAttributeValue(OrganizationScopedModel):
    variant = models.ForeignKey(
        ProductVariant, on_delete=models.CASCADE, related_name="attribute_values"
    )
    attribute_definition = models.ForeignKey(
        AttributeDefinition, on_delete=models.PROTECT, related_name="variant_values"
    )
    value = models.JSONField(null=True, blank=True)
    unit = models.CharField(max_length=32, blank=True)
    value_status = models.CharField(
        max_length=20,
        choices=AttributeValueStatus,
        default=AttributeValueStatus.PRESENT,
    )
    source_type = models.CharField(max_length=16, choices=SourceType, default=SourceType.IMPORTED)
    evidence_ids = models.JSONField(default=list, blank=True)
    confidence = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=1,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["variant", "attribute_definition"],
                name="unique_variant_attribute_definition",
            )
        ]
        indexes = [models.Index(fields=["organization", "attribute_definition"])]


class ProductSchemaState(OrganizationScopedModel):
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name="schema_state")
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="product_schema_states",
    )
    applied_schema_version = models.PositiveIntegerField(default=0)
    target_schema_version = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=16,
        choices=SchemaAdaptationStatus,
        default=SchemaAdaptationStatus.CURRENT,
    )
    last_enriched_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "category", "status", "target_schema_version"])
        ]


class TableViewColumn(OrganizationScopedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="table_view_columns",
    )
    attribute_definition = models.ForeignKey(
        AttributeDefinition, on_delete=models.CASCADE, related_name="table_view_columns"
    )
    visible = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)
    width = models.PositiveIntegerField(default=160)
    frozen = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user", "category", "attribute_definition"],
                name="unique_user_category_table_column",
            )
        ]
        indexes = [models.Index(fields=["organization", "user", "category", "position"])]


class CatalogPortfolioRevision(OrganizationScopedModel):
    revision = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                name="unique_catalog_portfolio_revision_org",
            )
        ]


class CatalogProductSnapshot(OrganizationScopedModel):
    """Immutable, normalized Catalog truth exported to downstream consumers."""

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="catalog_snapshots",
    )
    snapshot_version = models.PositiveBigIntegerField()
    product_sequence = models.PositiveBigIntegerField()
    publication_status = models.CharField(max_length=16, choices=CatalogPublicationStatus)
    material_hash = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64)
    content = models.JSONField()
    evidence_bundle = models.JSONField(default=list)
    snapshot_created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "snapshot_version"],
                name="unique_catalog_product_snapshot_version",
            )
        ]
        indexes = [
            models.Index(fields=["organization", "publication_status", "product"]),
            models.Index(fields=["organization", "material_hash"]),
            models.Index(fields=["organization", "content_hash"]),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("CatalogProductSnapshot is immutable.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("CatalogProductSnapshot is immutable.")


class CatalogProductSnapshotHead(OrganizationScopedModel):
    product = models.OneToOneField(
        Product,
        on_delete=models.CASCADE,
        related_name="catalog_snapshot_head",
    )
    snapshot = models.ForeignKey(
        CatalogProductSnapshot,
        on_delete=models.PROTECT,
        related_name="head_references",
    )
    snapshot_version = models.PositiveBigIntegerField()
    product_sequence = models.PositiveBigIntegerField()
    portfolio_revision = models.PositiveBigIntegerField()

    class Meta:
        indexes = [
            models.Index(fields=["organization", "product"]),
            models.Index(fields=["organization", "portfolio_revision"]),
        ]


class CatalogProductEventOutbox(OrganizationScopedModel):
    contract_version = models.CharField(max_length=16, default="1.0")
    event_type = models.CharField(max_length=48, choices=CatalogProductEventType)
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="catalog_event_outbox_entries",
    )
    snapshot = models.ForeignKey(
        CatalogProductSnapshot,
        on_delete=models.PROTECT,
        related_name="event_outbox_entries",
    )
    snapshot_version = models.PositiveBigIntegerField()
    product_sequence = models.PositiveBigIntegerField()
    portfolio_revision = models.PositiveBigIntegerField()
    changed_fields = models.JSONField(default=list)
    payload = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16,
        choices=CatalogProductEventStatus,
        default=CatalogProductEventStatus.PENDING,
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    available_at = models.DateTimeField()
    delivered_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "product_sequence"],
                name="unique_catalog_product_event_sequence",
            ),
            models.UniqueConstraint(
                fields=["organization", "portfolio_revision"],
                name="unique_catalog_event_portfolio_revision",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "available_at"]),
            models.Index(fields=["organization", "portfolio_revision"]),
        ]


class ProductPromotionProfile(OrganizationScopedModel):
    """One immutable, auditable version of a product's outbound promotion material."""

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="promotion_profiles",
    )
    version = models.PositiveBigIntegerField()
    supersedes = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="successors",
    )
    source_catalog_snapshot = models.ForeignKey(
        CatalogProductSnapshot,
        on_delete=models.PROTECT,
        related_name="promotion_profile_sources",
    )
    source_truth_hash = models.CharField(max_length=64)
    schema_version = models.CharField(max_length=32, default="promotion-profile-v1")
    draft_document = models.JSONField()
    draft_hash = models.CharField(max_length=64)
    confirmed_document = models.JSONField(null=True, blank=True)
    confirmed_hash = models.CharField(max_length=64, blank=True)
    status = models.CharField(
        max_length=32,
        choices=ProductPromotionProfileStatus,
        default=ProductPromotionProfileStatus.AI_DRAFT,
    )
    generation_job = models.ForeignKey(
        "ai.GenerationJob",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_promotion_profiles",
    )
    model_run = models.ForeignKey(
        "ai.ModelRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="product_promotion_profiles",
    )
    prompt_version = models.CharField(max_length=80, blank=True)
    idempotency_key = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_product_promotion_profiles",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="confirmed_product_promotion_profiles",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_product_promotion_profiles",
    )
    published_at = models.DateTimeField(null=True, blank=True)
    published_catalog_snapshot = models.ForeignKey(
        CatalogProductSnapshot,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="published_promotion_profiles",
    )
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="withdrawn_product_promotion_profiles",
    )
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    terminal_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "version"],
                name="unique_product_promotion_profile_version",
            ),
            models.UniqueConstraint(
                fields=["product"],
                condition=models.Q(status=ProductPromotionProfileStatus.PUBLISHED),
                name="unique_published_promotion_profile",
            ),
            models.UniqueConstraint(
                fields=["organization", "product", "idempotency_key"],
                condition=~models.Q(idempotency_key=""),
                name="unique_product_promotion_profile_idem",
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name="promotion_profile_version_positive",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "product", "status"]),
            models.Index(fields=["organization", "status", "-updated_at"]),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.product_id and self.product.organization_id != self.organization_id:
            errors["product"] = "Promotion profile product must belong to the organization."
        if self.source_catalog_snapshot_id:
            source = self.source_catalog_snapshot
            if (
                source.organization_id != self.organization_id
                or source.product_id != self.product_id
            ):
                errors["source_catalog_snapshot"] = (
                    "Source snapshot must belong to the profile product and organization."
                )
        if self.supersedes_id:
            previous = self.supersedes
            if (
                previous.organization_id != self.organization_id
                or previous.product_id != self.product_id
                or previous.version >= self.version
            ):
                errors["supersedes"] = "Superseded profile lineage is invalid."
        for field_name in ("generation_job", "model_run"):
            related = getattr(self, field_name, None)
            if related is not None and related.organization_id != self.organization_id:
                errors[field_name] = "AI provenance must belong to the organization."
        if not isinstance(self.draft_document, dict):
            errors["draft_document"] = "Draft document must be an object."
        elif _promotion_content_hash(self.draft_document) != self.draft_hash:
            errors["draft_hash"] = "Draft hash does not match the document."
        if self.confirmed_document is None:
            if self.confirmed_hash:
                errors["confirmed_hash"] = "Confirmed hash requires a confirmed document."
        elif (
            not isinstance(self.confirmed_document, dict)
            or _promotion_content_hash(self.confirmed_document) != self.confirmed_hash
        ):
            errors["confirmed_hash"] = "Confirmed hash does not match the document."
        if self.status in {
            ProductPromotionProfileStatus.CONFIRMED,
            ProductPromotionProfileStatus.PUBLISHED,
            ProductPromotionProfileStatus.SUPERSEDED,
            ProductPromotionProfileStatus.WITHDRAWN,
            ProductPromotionProfileStatus.STALE,
        } and (
            self.confirmed_document is None
            or not self.confirmed_hash
            or self.confirmed_by_id is None
            or self.confirmed_at is None
        ):
            errors["status"] = "Confirmed and later states require enterprise confirmation."
        if self.status == ProductPromotionProfileStatus.PUBLISHED and (
            self.published_by_id is None or self.published_at is None
        ):
            errors["status"] = "Published profiles require a publisher and timestamp."
        if self.published_catalog_snapshot_id:
            published_snapshot = self.published_catalog_snapshot
            if (
                published_snapshot.organization_id != self.organization_id
                or published_snapshot.product_id != self.product_id
            ):
                errors["published_catalog_snapshot"] = (
                    "Published snapshot must belong to the profile product and organization."
                )
        if self._state.adding is False:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous is not None:
                frozen_fields = (
                    "organization_id",
                    "product_id",
                    "version",
                    "supersedes_id",
                    "source_catalog_snapshot_id",
                    "source_truth_hash",
                    "schema_version",
                    "draft_document",
                    "draft_hash",
                    "generation_job_id",
                    "model_run_id",
                    "prompt_version",
                    "idempotency_key",
                    "created_by_id",
                )
                if any(getattr(previous, field) != getattr(self, field) for field in frozen_fields):
                    errors["draft_document"] = "Profile draft lineage is immutable."
                if previous.confirmed_hash and (
                    previous.confirmed_document != self.confirmed_document
                    or previous.confirmed_hash != self.confirmed_hash
                    or previous.confirmed_by_id != self.confirmed_by_id
                    or previous.confirmed_at != self.confirmed_at
                ):
                    errors["confirmed_document"] = "Confirmed profile content is immutable."
        if errors:
            raise ValidationError(errors)


class OutboundClaim(OrganizationScopedModel):
    """One evidence-bound outbound statement inside a promotion profile version."""

    profile = models.ForeignKey(
        ProductPromotionProfile,
        on_delete=models.PROTECT,
        related_name="outbound_claims",
    )
    ordinal = models.PositiveIntegerField()
    claim_key = models.SlugField(max_length=120)
    claim_type = models.CharField(max_length=32, choices=OutboundClaimType)
    language = models.CharField(max_length=16, default="zh-CN")
    draft_text = models.TextField()
    draft_hash = models.CharField(max_length=64)
    confirmed_text = models.TextField(blank=True)
    confirmed_hash = models.CharField(max_length=64, blank=True)
    evidence_refs = models.JSONField(default=list)
    approval_scope = models.CharField(max_length=16, default="OUTBOUND", editable=False)
    status = models.CharField(
        max_length=24,
        choices=OutboundClaimStatus,
        default=OutboundClaimStatus.AI_DRAFT,
    )
    model_run = models.ForeignKey(
        "ai.ModelRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="outbound_claims",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="confirmed_outbound_claims",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="rejected_outbound_claims",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=240, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "ordinal"],
                name="unique_profile_claim_ordinal",
            ),
            models.UniqueConstraint(
                fields=["profile", "claim_key", "language"],
                name="unique_profile_claim_key_language",
            ),
            models.CheckConstraint(
                condition=models.Q(ordinal__gte=1),
                name="outbound_claim_ordinal_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(approval_scope="OUTBOUND"),
                name="outbound_claim_scope_fixed",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "profile", "status"]),
        ]

    def clean(self) -> None:
        super().clean()
        errors: dict[str, str] = {}
        if self.profile_id and self.profile.organization_id != self.organization_id:
            errors["profile"] = "Claim profile must belong to the organization."
        if self.model_run_id and self.model_run.organization_id != self.organization_id:
            errors["model_run"] = "Claim model run must belong to the organization."
        if not self.draft_text.strip():
            errors["draft_text"] = "Draft claim text cannot be empty."
        elif _promotion_content_hash(self.draft_text) != self.draft_hash:
            errors["draft_hash"] = "Draft claim hash does not match its text."
        if self.confirmed_text:
            if _promotion_content_hash(self.confirmed_text) != self.confirmed_hash:
                errors["confirmed_hash"] = "Confirmed claim hash does not match its text."
        elif self.confirmed_hash:
            errors["confirmed_hash"] = "Confirmed hash requires confirmed text."
        if not isinstance(self.evidence_refs, list):
            errors["evidence_refs"] = "Evidence references must be a list."
        else:
            seen: set[str] = set()
            for item in self.evidence_refs:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"evidence_id", "content_hash"}
                    or not str(item.get("evidence_id") or "")
                    or not str(item.get("content_hash") or "").startswith("sha256:")
                    or item["evidence_id"] in seen
                ):
                    errors["evidence_refs"] = "Evidence references are invalid or duplicated."
                    break
                seen.add(item["evidence_id"])
        if self.status in {
            OutboundClaimStatus.CONFIRMED,
            OutboundClaimStatus.PUBLISHED,
            OutboundClaimStatus.SUPERSEDED,
            OutboundClaimStatus.WITHDRAWN,
            OutboundClaimStatus.STALE,
        } and (
            not self.confirmed_text
            or not self.confirmed_hash
            or not self.evidence_refs
            or self.confirmed_by_id is None
            or self.confirmed_at is None
        ):
            errors["status"] = "Confirmed and later claims require text, evidence, and actor."
        if self.status == OutboundClaimStatus.REJECTED and (
            self.rejected_by_id is None or self.rejected_at is None
        ):
            errors["status"] = "Rejected claims require an actor and timestamp."
        if self.status == OutboundClaimStatus.PUBLISHED and self.published_at is None:
            errors["published_at"] = "Published claims require a timestamp."
        if self._state.adding is False:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous is not None:
                frozen_fields = (
                    "organization_id",
                    "profile_id",
                    "ordinal",
                    "claim_key",
                    "claim_type",
                    "language",
                    "draft_text",
                    "draft_hash",
                    "evidence_refs",
                    "approval_scope",
                    "model_run_id",
                )
                if any(getattr(previous, field) != getattr(self, field) for field in frozen_fields):
                    errors["draft_text"] = "Claim draft and evidence lineage are immutable."
                if previous.confirmed_hash and (
                    previous.confirmed_text != self.confirmed_text
                    or previous.confirmed_hash != self.confirmed_hash
                    or previous.confirmed_by_id != self.confirmed_by_id
                    or previous.confirmed_at != self.confirmed_at
                ):
                    errors["confirmed_text"] = "Confirmed claim content is immutable."
        if errors:
            raise ValidationError(errors)
