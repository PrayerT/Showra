from django.conf import settings
from django.db import models

from domains.common.models import OrganizationScopedModel
from domains.pages.models import SharePage
from domains.products.models import Product


class ChannelConnectionStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    ERROR = "ERROR", "Error"


class ChannelPublicationStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHING = "PUBLISHING", "Publishing"
    PUBLISHED = "PUBLISHED", "Published"
    UPDATE_PENDING = "UPDATE_PENDING", "Update pending"
    OUTDATED = "OUTDATED", "Outdated"
    REVIEW_PENDING = "REVIEW_PENDING", "Review pending"
    UNPUBLISHING = "UNPUBLISHING", "Unpublishing"
    UNPUBLISHED = "UNPUBLISHED", "Unpublished"
    FAILED = "FAILED", "Failed"


class ChannelItemStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PUBLISHING = "PUBLISHING", "Publishing"
    PUBLISHED = "PUBLISHED", "Published"
    OUTDATED = "OUTDATED", "Outdated"
    REVIEW_PENDING = "REVIEW_PENDING", "Review pending"
    UNPUBLISHED = "UNPUBLISHED", "Unpublished"
    FAILED = "FAILED", "Failed"


class ChannelRunOperation(models.TextChoices):
    TEST = "TEST", "Test"
    PUBLISH = "PUBLISH", "Publish"
    UPDATE = "UPDATE", "Update"
    UNPUBLISH = "UNPUBLISH", "Unpublish"
    CALLBACK = "CALLBACK", "Callback"


class ChannelRunStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    RUNNING = "RUNNING", "Running"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    RETRYING = "RETRYING", "Retrying"
    REVIEW_PENDING = "REVIEW_PENDING", "Review pending"
    FAILED = "FAILED", "Failed"


class CallbackInboxStatus(models.TextChoices):
    RECEIVED = "RECEIVED", "Received"
    PROCESSING = "PROCESSING", "Processing"
    PROCESSED = "PROCESSED", "Processed"
    IGNORED = "IGNORED", "Ignored"
    FAILED = "FAILED", "Failed"


class ChannelConnection(OrganizationScopedModel):
    name = models.CharField(max_length=160)
    provider_key = models.SlugField(max_length=120, default="mock_channel")
    status = models.CharField(
        max_length=16,
        choices=ChannelConnectionStatus,
        default=ChannelConnectionStatus.DRAFT,
    )
    config = models.JSONField(default=dict, blank=True)
    secret_ref = models.CharField(max_length=160, blank=True)
    last_health = models.JSONField(default=dict, blank=True)
    tested_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)
    last_error_message = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                name="unique_org_channel_connection_name",
            )
        ]
        indexes = [models.Index(fields=["organization", "status", "provider_key"])]


class ChannelPublication(OrganizationScopedModel):
    connection = models.ForeignKey(
        ChannelConnection,
        on_delete=models.CASCADE,
        related_name="publications",
    )
    page = models.ForeignKey(
        SharePage,
        on_delete=models.CASCADE,
        related_name="channel_publications",
    )
    language = models.CharField(max_length=16)
    external_id = models.CharField(max_length=255, blank=True)
    status = models.CharField(
        max_length=24,
        choices=ChannelPublicationStatus,
        default=ChannelPublicationStatus.DRAFT,
    )
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    content_hash = models.CharField(max_length=64, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    channel_updated_at = models.DateTimeField(null=True, blank=True)
    unpublished_at = models.DateTimeField(null=True, blank=True)
    last_callback_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_channel_publications",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_channel_publications",
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_channel_publications",
    )
    unpublished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="unpublished_channel_publications",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "page", "language"],
                name="unique_channel_page_language_publication",
            )
        ]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["connection", "external_id"]),
        ]


class ChannelPublicationItem(OrganizationScopedModel):
    publication = models.ForeignKey(
        ChannelPublication,
        on_delete=models.CASCADE,
        related_name="items",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="channel_publication_items",
    )
    language = models.CharField(max_length=16)
    external_id = models.CharField(max_length=255, blank=True)
    status = models.CharField(
        max_length=24,
        choices=ChannelItemStatus,
        default=ChannelItemStatus.PENDING,
    )
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    content_hash = models.CharField(max_length=64, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    channel_updated_at = models.DateTimeField(null=True, blank=True)
    unpublished_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="published_channel_items",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_channel_items",
    )
    unpublished_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="unpublished_channel_items",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["publication", "product", "language"],
                name="unique_channel_publication_product_language",
            )
        ]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["publication", "external_id"]),
        ]


class ChannelPublicationRun(OrganizationScopedModel):
    connection = models.ForeignKey(
        ChannelConnection,
        on_delete=models.CASCADE,
        related_name="publication_runs",
    )
    publication = models.ForeignKey(
        ChannelPublication,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="runs",
    )
    page = models.ForeignKey(
        SharePage,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="channel_publication_runs",
    )
    product = models.ForeignKey(
        Product,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="channel_publication_runs",
    )
    language = models.CharField(max_length=16, blank=True)
    external_id = models.CharField(max_length=255, blank=True)
    operation = models.CharField(max_length=16, choices=ChannelRunOperation)
    status = models.CharField(
        max_length=20,
        choices=ChannelRunStatus,
        default=ChannelRunStatus.PENDING,
    )
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.TextField(blank=True)
    version = models.PositiveIntegerField(default=1)
    content_hash = models.CharField(max_length=64, blank=True)
    result = models.JSONField(default=dict, blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="channel_publication_runs",
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["organization", "status", "created_at"]),
            models.Index(fields=["connection", "operation", "created_at"]),
        ]


class ChannelCallbackInbox(OrganizationScopedModel):
    connection = models.ForeignKey(
        ChannelConnection,
        on_delete=models.CASCADE,
        related_name="callback_events",
    )
    publication = models.ForeignKey(
        ChannelPublication,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="callback_events",
    )
    event_id = models.CharField(max_length=255)
    event_type = models.CharField(max_length=80, blank=True)
    payload_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField()
    status = models.CharField(
        max_length=16,
        choices=CallbackInboxStatus,
        default=CallbackInboxStatus.RECEIVED,
    )
    error_code = models.CharField(max_length=80, blank=True)
    error_message = models.TextField(blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "event_id"],
                name="unique_channel_connection_callback_event",
            )
        ]
        indexes = [
            models.Index(fields=["organization", "status", "occurred_at"]),
            models.Index(fields=["connection", "occurred_at"]),
        ]
