from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.common.api import OrganizationContextMixin, PlatformOperatorMixin
from domains.common.state_machine import InvalidStateTransition

from .models import GenerationJob, GenerationJobStatus, ModelRun
from .serializers import GenerationJobSerializer
from .state_machines import GENERATION_JOB_STATE_MACHINE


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
        job = get_object_or_404(GenerationJob, id=pk, organization=request.organization)
        if action == "retry":
            target = GenerationJobStatus.QUEUED
            if job.status == GenerationJobStatus.FAILED_FINAL:
                if job.attempt >= job.max_attempts:
                    job.max_attempts = job.attempt + 1
                    job.save(update_fields=["max_attempts", "updated_at"])
                job.status = GenerationJobStatus.FAILED_RETRYABLE
            try:
                GENERATION_JOB_STATE_MACHINE.require_transition(job.status, target)
            except InvalidStateTransition as error:
                raise ValidationError({"status": str(error)}) from error
        elif action == "cancel":
            target = GenerationJobStatus.CANCELED
            try:
                GENERATION_JOB_STATE_MACHINE.require_transition(job.status, target)
            except InvalidStateTransition as error:
                raise ValidationError({"status": str(error)}) from error
        else:
            raise ValidationError({"action": "未知任务操作。"})
        before = job.status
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
                "last_error_code",
                "progress",
                "progress_message",
                "provider_task_id",
                "failure_type",
                "retryable",
                "updated_at",
            ]
        )
        if action == "retry":
            if job.logical_task == "capture_pipeline":
                from domains.capture.tasks import process_capture_session

                transaction.on_commit(lambda: process_capture_session.delay(str(job.id)))
            elif job.logical_task == "attribute_backfill":
                from domains.products.tasks import process_attribute_backfill

                transaction.on_commit(lambda: process_attribute_backfill.delay(str(job.id)))
            elif job.logical_task == "category_schema_backfill":
                from domains.products.tasks import process_category_schema_backfill

                transaction.on_commit(lambda: process_category_schema_backfill.delay(str(job.id)))
            elif job.logical_task == "category_classification":
                from domains.products.tasks import process_product_classification

                transaction.on_commit(lambda: process_product_classification.delay(str(job.id)))
            else:
                from domains.products.tasks import process_product_generation

                transaction.on_commit(lambda: process_product_generation.delay(str(job.id)))
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action=f"job.{action}",
            entity_type="GenerationJob",
            entity_id=job.id,
            before={"status": before},
            after={"status": target},
        )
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
