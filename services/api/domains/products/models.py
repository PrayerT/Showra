from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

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
