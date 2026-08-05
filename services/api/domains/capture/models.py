from django.db import models

from domains.common.models import OrganizationScopedModel


class CaptureProfile(models.TextChoices):
    FAST = "FAST", "Fast"
    QUALITY = "QUALITY", "Quality"


class CaptureSessionStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    CAPTURING = "CAPTURING", "Capturing"
    UPLOADING = "UPLOADING", "Uploading"
    PROCESSING = "PROCESSING", "Processing"
    NEEDS_INPUT = "NEEDS_INPUT", "Needs input"
    REVIEW_READY = "REVIEW_READY", "Review ready"
    COMPLETED = "COMPLETED", "Completed"
    FAILED = "FAILED", "Failed"
    CANCELED = "CANCELED", "Canceled"


class CaptureSession(OrganizationScopedModel):
    profile = models.CharField(max_length=16, choices=CaptureProfile)
    status = models.CharField(
        max_length=24, choices=CaptureSessionStatus, default=CaptureSessionStatus.DRAFT
    )
    candidate_category = models.CharField(max_length=160, blank=True)
    blocking_questions_asked = models.PositiveSmallIntegerField(default=0)
    critical_fields_score = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    finalized_at = models.DateTimeField(null=True, blank=True)


class CaptureMedia(OrganizationScopedModel):
    session = models.ForeignKey(CaptureSession, on_delete=models.CASCADE, related_name="media")
    media_type = models.CharField(max_length=32)
    original_filename = models.CharField(max_length=255, default="")
    storage_key = models.CharField(max_length=1024)
    mime_type = models.CharField(max_length=120)
    checksum = models.CharField(max_length=128)
    upload_completed = models.BooleanField(default=False)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "checksum"], name="unique_session_media_checksum"
            )
        ]


class CaptureAnswer(OrganizationScopedModel):
    session = models.ForeignKey(CaptureSession, on_delete=models.CASCADE, related_name="answers")
    question_key = models.CharField(max_length=120)
    question_text = models.TextField()
    answer_text = models.TextField(blank=True)
    marked_unknown = models.BooleanField(default=False)
    answered_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "question_key"], name="unique_session_answer"
            )
        ]


class AudioTranscript(OrganizationScopedModel):
    session = models.ForeignKey(
        CaptureSession, on_delete=models.CASCADE, related_name="transcripts"
    )
    media = models.ForeignKey(
        CaptureMedia, null=True, blank=True, on_delete=models.SET_NULL, related_name="transcripts"
    )
    text = models.TextField(blank=True)
    language = models.CharField(max_length=16, default="zh-CN")
    is_final = models.BooleanField(default=False)
    segments = models.JSONField(default=list, blank=True)
    model_run_id = models.UUIDField(null=True, blank=True)
