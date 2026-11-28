from django.conf import settings
from django.db import models

from domains.common.models import OrganizationScopedModel, TimeStampedModel


class Organization(TimeStampedModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=120, unique=True)
    brand_name = models.CharField(max_length=255, blank=True)
    default_language = models.CharField(max_length=16, default="zh-CN")
    default_currency = models.CharField(max_length=3, default="CNY")
    description = models.TextField(blank=True)
    brand_settings = models.JSONField(default=dict, blank=True)
    contact_settings = models.JSONField(default=dict, blank=True)
    business_defaults = models.JSONField(default=dict, blank=True)
    notification_preferences = models.JSONField(default=dict, blank=True)
    privacy_settings = models.JSONField(default=dict, blank=True)


class OrganizationRole(models.TextChoices):
    OWNER = "OWNER", "Owner"
    ADMIN = "ADMIN", "Admin"
    EDITOR = "EDITOR", "Editor"
    SALES = "SALES", "Sales"
    VIEWER = "VIEWER", "Viewer"
    PLATFORM_OPERATOR = "PLATFORM_OPERATOR", "Platform operator"


class OrganizationMember(OrganizationScopedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(
        max_length=32, choices=OrganizationRole, default=OrganizationRole.VIEWER
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user"], name="unique_organization_member"
            )
        ]


class ExternalIdentity(TimeStampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="external_identities",
    )
    provider = models.CharField(max_length=64)
    subject = models.CharField(max_length=255)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "subject"],
                name="unique_external_identity_subject",
            ),
            models.UniqueConstraint(
                fields=["provider", "user"],
                name="unique_external_identity_user",
            ),
        ]


class PersonalAgentCredential(TimeStampedModel):
    """Credential storage for the in-repo Personal Agent identity boundary."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="personal_agent_credential",
    )
    password_hash = models.CharField(max_length=255)


class AuditLog(OrganizationScopedModel):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    action = models.CharField(max_length=120)
    entity_type = models.CharField(max_length=80)
    entity_id = models.UUIDField(null=True, blank=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    trace_id = models.CharField(max_length=64, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]


class IdempotencyRecord(TimeStampedModel):
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.CASCADE)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE
    )
    actor_key = models.CharField(max_length=80, default="legacy")
    scope_key = models.CharField(max_length=80, default="global")
    key = models.CharField(max_length=255)
    method = models.CharField(max_length=12)
    path = models.CharField(max_length=512)
    request_hash = models.CharField(max_length=64)
    status_code = models.PositiveSmallIntegerField()
    response_body = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["actor_key", "scope_key", "method", "path", "key"],
                name="unique_idempotency_scope",
            )
        ]
        indexes = [models.Index(fields=["created_at"])]


class Notification(OrganizationScopedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE
    )
    type = models.CharField(max_length=80)
    title = models.CharField(max_length=255)
    message = models.TextField(blank=True)
    entity_type = models.CharField(max_length=80, blank=True)
    entity_id = models.UUIDField(null=True, blank=True)
    action_url = models.CharField(max_length=512, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "user", "read_at", "-created_at"])]


class NotificationReadReceipt(OrganizationScopedModel):
    notification = models.ForeignKey(
        Notification,
        on_delete=models.CASCADE,
        related_name="read_receipts",
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    read_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["notification", "user"],
                name="unique_notification_user_read_receipt",
            )
        ]
        indexes = [models.Index(fields=["organization", "user", "-read_at"])]
