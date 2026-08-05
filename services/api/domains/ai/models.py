from django.db import models

from domains.common.models import OrganizationScopedModel


class GenerationJobStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    RUNNING = "RUNNING", "Running"
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    FAILED_RETRYABLE = "FAILED_RETRYABLE", "Failed retryable"
    FAILED_FINAL = "FAILED_FINAL", "Failed final"
    CANCELED = "CANCELED", "Canceled"


class GenerationJob(OrganizationScopedModel):
    logical_task = models.CharField(max_length=80)
    idempotency_key = models.CharField(max_length=255)
    status = models.CharField(
        max_length=24, choices=GenerationJobStatus, default=GenerationJobStatus.QUEUED
    )
    attempt = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    input_payload = models.JSONField(default=dict)
    output_payload = models.JSONField(null=True, blank=True)
    last_error_code = models.CharField(max_length=80, blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    progress_message = models.CharField(max_length=160, blank=True)
    provider_task_id = models.CharField(max_length=160, blank=True)
    failure_type = models.CharField(max_length=80, blank=True)
    retryable = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "logical_task", "idempotency_key"],
                name="unique_generation_job_idempotency",
            )
        ]


class ModelRun(OrganizationScopedModel):
    job = models.ForeignKey(
        GenerationJob, null=True, blank=True, on_delete=models.SET_NULL, related_name="model_runs"
    )
    logical_task = models.CharField(max_length=80)
    provider = models.CharField(max_length=40)
    model_id = models.CharField(max_length=160)
    model_snapshot = models.CharField(max_length=160, blank=True)
    region = models.CharField(max_length=40)
    workspace_id = models.CharField(max_length=160, blank=True)
    prompt_version = models.CharField(max_length=80)
    request_metadata = models.JSONField(default=dict)
    raw_response = models.JSONField(null=True, blank=True)
    parsed_response = models.JSONField(null=True, blank=True)
    schema_valid = models.BooleanField(null=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    image_count = models.PositiveIntegerField(default=0)
    audio_duration_seconds = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    generated_image_count = models.PositiveIntegerField(default=0)
    three_d_job_count = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    estimated_cost = models.DecimalField(max_digits=16, decimal_places=6, default=0)
    actual_cost = models.DecimalField(max_digits=16, decimal_places=6, null=True, blank=True)


class UsageLedger(OrganizationScopedModel):
    period = models.DateField()
    logical_task = models.CharField(max_length=80)
    usage = models.JSONField(default=dict)
    estimated_cost = models.DecimalField(max_digits=16, decimal_places=6, default=0)
    actual_cost = models.DecimalField(max_digits=16, decimal_places=6, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "period", "logical_task"],
                name="unique_org_usage_period_task",
            )
        ]
