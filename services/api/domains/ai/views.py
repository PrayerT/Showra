from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.common.api import OrganizationContextMixin, PlatformOperatorMixin
from domains.common.state_machine import InvalidStateTransition

from .models import GenerationJob, GenerationJobStatus, ModelRun
from .serializers import GenerationJobSerializer
from .state_machines import GENERATION_JOB_STATE_MACHINE
from .types import LogicalTask

PRODUCT_GENERATION_TASKS = frozenset(
    {
        LogicalTask.WHITE_BACKGROUND_EDIT.value,
        LogicalTask.SCENE_GENERATION.value,
        LogicalTask.COPY_GENERATION.value,
        LogicalTask.THREE_D_PREVIEW.value,
        LogicalTask.THREE_D_HIGH_QUALITY.value,
    }
)


def _retry_task(logical_task: str):
    """Resolve a job to its one worker and fail closed for unknown task types."""
    if logical_task == "capture_pipeline":
        from domains.capture.tasks import process_capture_session

        return process_capture_session
    if logical_task == LogicalTask.ATTRIBUTE_BACKFILL.value:
        from domains.products.tasks import process_attribute_backfill

        return process_attribute_backfill
    if logical_task == "category_schema_backfill":
        from domains.products.tasks import process_category_schema_backfill

        return process_category_schema_backfill
    if logical_task == LogicalTask.CATEGORY_CLASSIFICATION.value:
        from domains.products.tasks import process_product_classification

        return process_product_classification
    if logical_task == LogicalTask.PROMOTION_PROFILE_DRAFT.value:
        from domains.products.promotion_profile_tasks import (
            process_promotion_profile_draft,
        )

        return process_promotion_profile_draft
    if logical_task in PRODUCT_GENERATION_TASKS:
        from domains.products.tasks import process_product_generation

        return process_product_generation
    raise ValidationError({"logical_task": "该任务类型没有安全的重试处理器，任务未重新排队。"})


def _dispatch_retry(task, job_id: str) -> None:
    """Restore retryability when the broker rejects the post-commit enqueue."""
    try:
        task.delay(job_id)
    except Exception as error:
        GenerationJob.objects.filter(
            id=job_id,
            status=GenerationJobStatus.QUEUED,
        ).update(
            status=GenerationJobStatus.FAILED_RETRYABLE,
            last_error_code=str(getattr(error, "code", type(error).__name__))[:80],
            failure_type="task_dispatch_failed",
            retryable=True,
            progress_message="任务重新排队失败，可安全重试",
            updated_at=timezone.now(),
        )


class GenerationJobListView(OrganizationContextMixin, APIView):
    def get(self, request):
        jobs = GenerationJob.objects.filter(organization=request.organization).order_by(
            "-created_at"
        )
        if request.query_params.get("status"):
            jobs = jobs.filter(status=request.query_params["status"])
        return Response(GenerationJobSerializer(jobs, many=True).data)


class GenerationJobDetailView(OrganizationContextMixin, APIView):
    def get(self, request, pk):
        job = get_object_or_404(GenerationJob, id=pk, organization=request.organization)
        return Response(GenerationJobSerializer(job).data)


class GenerationJobActionView(OrganizationContextMixin, APIView):
    required_roles = {"OWNER", "ADMIN", "EDITOR"}

    def post(self, request, pk, action):
        if action not in {"retry", "cancel"}:
            raise ValidationError({"action": "未知任务操作。"})

        with transaction.atomic():
            job = get_object_or_404(
                GenerationJob.objects.select_for_update(),
                id=pk,
                organization=request.organization,
            )
            before = job.status

            if action == "retry":
                task = _retry_task(job.logical_task)
                target = GenerationJobStatus.QUEUED
                if job.status == GenerationJobStatus.QUEUED:
                    # A concurrent/repeated request must not enqueue a second message.
                    return Response(GenerationJobSerializer(job).data)
                if job.status == GenerationJobStatus.FAILED_FINAL:
                    # Preserve the existing explicit manual retry behavior without
                    # mutating the observed/audited source state to a synthetic one.
                    if job.attempt >= job.max_attempts:
                        job.max_attempts = job.attempt + 1
                else:
                    try:
                        GENERATION_JOB_STATE_MACHINE.require_transition(job.status, target)
                    except InvalidStateTransition as error:
                        raise ValidationError({"status": str(error)}) from error
            else:
                target = GenerationJobStatus.CANCELED
                if job.status == target:
                    return Response(GenerationJobSerializer(job).data)
                try:
                    GENERATION_JOB_STATE_MACHINE.require_transition(job.status, target)
                except InvalidStateTransition as error:
                    raise ValidationError({"status": str(error)}) from error

            job.status = target
            job.last_error_code = ""
            if action == "retry":
                job.progress = 0
                job.progress_message = "等待重试"
                job.provider_task_id = ""
                job.failure_type = ""
                job.retryable = False
            job.save(
                update_fields=[
                    "status",
                    "max_attempts",
                    "last_error_code",
                    "progress",
                    "progress_message",
                    "provider_task_id",
                    "failure_type",
                    "retryable",
                    "updated_at",
                ]
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action=f"job.{action}",
                entity_type="GenerationJob",
                entity_id=job.id,
                before={"status": before},
                after={"status": target},
            )
            if action == "retry":
                job_id = str(job.id)
                transaction.on_commit(
                    lambda task=task, job_id=job_id: _dispatch_retry(task, job_id)
                )
        # Post-commit dispatch failure can restore FAILED_RETRYABLE. Return that
        # durable state instead of the pre-callback in-memory QUEUED value.
        job.refresh_from_db()
        return Response(GenerationJobSerializer(job).data)


def _run_payload(run):
    return {
        "id": str(run.id),
        "organization_id": str(run.organization_id),
        "organization_name": run.organization.name,
        "job_id": str(run.job_id) if run.job_id else None,
        "job_attempt": run.job.attempt if run.job else None,
        "job_max_attempts": run.job.max_attempts if run.job else None,
        "job_status": run.job.status if run.job else None,
        "logical_task": run.logical_task,
        "provider": run.provider,
        "model_id": run.model_id,
        "model_snapshot": run.model_snapshot,
        "region": run.region,
        "prompt_version": run.prompt_version,
        "request_metadata": run.request_metadata,
        "raw_response": run.raw_response,
        "parsed_response": run.parsed_response,
        "schema_valid": run.schema_valid,
        "usage": {
            "input_tokens": run.input_tokens,
            "output_tokens": run.output_tokens,
            "image_count": run.image_count,
            "audio_duration_seconds": run.audio_duration_seconds,
            "generated_image_count": run.generated_image_count,
            "three_d_job_count": run.three_d_job_count,
        },
        "latency_ms": run.latency_ms,
        "estimated_cost": run.estimated_cost,
        "actual_cost": run.actual_cost,
        "created_at": run.created_at,
    }


class OperatorModelRunListView(PlatformOperatorMixin, APIView):
    def get(self, request):
        runs = ModelRun.objects.select_related("organization", "job").order_by("-created_at")
        if request.query_params.get("schema_valid") == "false":
            runs = runs.filter(schema_valid=False)
        return Response([_run_payload(run) for run in runs[:200]])


class OperatorModelRunDetailView(PlatformOperatorMixin, APIView):
    def get(self, request, run_id):
        run = get_object_or_404(ModelRun.objects.select_related("organization", "job"), id=run_id)
        AuditLog.objects.create(
            organization=run.organization,
            actor=request.user,
            action="operator.model_run_viewed",
            entity_type="ModelRun",
            entity_id=run.id,
            after={"reason": request.headers.get("X-Operator-Reason", "unspecified")},
        )
        return Response(_run_payload(run))


class OperatorCostView(PlatformOperatorMixin, APIView):
    def get(self, request):
        summary = ModelRun.objects.aggregate(
            estimated_cost=Sum("estimated_cost"),
            actual_cost=Sum("actual_cost"),
            avg_latency_ms=Avg("latency_ms"),
            total_runs=Count("id"),
            successful_runs=Count("id", filter=Q(schema_valid=True)),
        )
        by_organization = list(
            ModelRun.objects.values("organization_id", "organization__name")
            .annotate(
                runs=Count("id"),
                estimated_cost=Sum("estimated_cost"),
                input_tokens=Sum("input_tokens"),
                output_tokens=Sum("output_tokens"),
            )
            .order_by("-estimated_cost")[:100]
        )
        return Response({"summary": summary, "organizations": by_organization})
