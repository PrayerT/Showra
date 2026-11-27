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


class CaptureRequestStatus(models.TextChoices):
    OPEN = "OPEN", "Open"
    IN_CAPTURE = "IN_CAPTURE", "In capture"
    RESOLVED = "RESOLVED", "Resolved"
    DISMISSED = "DISMISSED", "Dismissed"


class CaptureRequestGapReason(models.TextChoices):
    NO_ATTRIBUTE = "NO_ATTRIBUTE", "No attribute"
    MISSING_VALUE = "MISSING_VALUE", "Missing value"
    UNCONFIRMED = "UNCONFIRMED", "Unconfirmed"
    NO_EVIDENCE = "NO_EVIDENCE", "No evidence"
    INFERRED_ONLY = "INFERRED_ONLY", "Inferred only"


class WarehouseCaptureRequest(OrganizationScopedModel):
    """Buyer-driven request for a spec that has no verified evidence yet.

    The row records the gap. It does not store an inferred or unconfirmed value,
    so an agent reading the request cannot quote a guess.
    """

    product = models.ForeignKey(
        "products.Product",
        on_delete=models.CASCADE,
        related_name="capture_requests",
    )
    session = models.ForeignKey(
        CaptureSession,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="capture_requests",
    )
    attribute_key = models.SlugField(max_length=120)
    display_name = models.CharField(max_length=160)
    buyer_question = models.TextField(blank=True)
    buyer_label = models.CharField(max_length=255, blank=True)
    agent_id = models.CharField(max_length=120, blank=True)
    gap_reason = models.CharField(max_length=32, choices=CaptureRequestGapReason)
    status = models.CharField(
        max_length=16,
        choices=CaptureRequestStatus,
        default=CaptureRequestStatus.OPEN,
    )
    idempotency_key = models.CharField(max_length=255)
    request_hash = models.CharField(max_length=64)
    fact_snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                name="unique_org_capture_request_key",
            ),
            models.UniqueConstraint(
                fields=["organization", "product", "attribute_key"],
                condition=models.Q(status="OPEN"),
                name="unique_open_capture_request",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "product", "attribute_key", "status"],
                name="capture_req_lookup_idx",
            )
        ]


class McpToolReceipt(OrganizationScopedModel):
    """Whole-request idempotency receipt for an MCP tool call.

    Child capture rows keep their own keys. This receipt is the parent: the same
    idempotency key with a different request hash is a conflict, not a new task.
    """

    scope = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=120)
    request_hash = models.CharField(max_length=64)
    response_body = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "scope", "idempotency_key"],
                name="unique_mcp_tool_receipt",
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
