from django.db import models

from common.models import TimeStampedUUIDModel


class ActorType(models.TextChoices):
    USER = "USER", "User"
    SYSTEM = "SYSTEM", "System"
    AI = "AI", "AI"


class AuditExecutionMode(models.TextChoices):
    DRY_RUN = "DRY_RUN", "Dry run"
    SANDBOX = "SANDBOX", "Sandbox"
    LIVE = "LIVE", "Live"


class AuditEvent(TimeStampedUUIDModel):
    organization = models.ForeignKey("organizations.Organization", on_delete=models.PROTECT)
    execution_mode = models.CharField(
        max_length=16,
        choices=AuditExecutionMode,
        blank=True,
        default="",
    )
    actor_type = models.CharField(max_length=16, choices=ActorType)
    actor_id = models.CharField(max_length=255, blank=True)
    action = models.CharField(max_length=120)
    entity_type = models.CharField(max_length=80)
    entity_id = models.UUIDField()
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "created_at"])]
