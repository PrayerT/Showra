import logging

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.ai.models import GenerationJob, GenerationJobStatus
from domains.ai.serializers import GenerationJobSerializer
from domains.assets.storage.local import _save_private, decode_upload_token, resolve_private_path
from domains.common.api import OrganizationContextMixin, idempotent_create

from .asr_ticket import issue_realtime_asr_ticket
from .batch_localization import group_batch_image_exact, localize_batch_image
from .models import (
    CaptureAnswer,
    CaptureMedia,
    CaptureProfile,
    CaptureSession,
    CaptureSessionStatus,
)
from .serializers import (
    CAPTURE_ANGLES,
    BatchExactGroupingSerializer,
    BatchObjectLocalizationSerializer,
    CaptureAnswerInputSerializer,
    CaptureAnswerSerializer,
    CaptureSessionCreateSerializer,
    CaptureSessionSerializer,
    MediaCompleteSerializer,
    MediaPresignSerializer,
)
from .services import (
    complete_media_upload,
    create_media_upload,
    finalize_capture,
    transition_capture,
)
from .tasks import process_capture_session

CAPTURE_WRITE_ROLES = {"OWNER", "ADMIN", "EDITOR"}

logger = logging.getLogger(__name__)


def _session_for_request(request, session_id):
    return get_object_or_404(
        CaptureSession.objects.select_related("organization").prefetch_related("media"),
        id=session_id,
        organization=request.organization,
    )


class BatchObjectLocalizationView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request):
        idempotency_key = request.headers.get("Idempotency-Key", "").strip()
        if not idempotency_key:
            raise ValidationError({"idempotency_key": "识别请求必须提供 Idempotency-Key。"})
        if len(idempotency_key) > 255:
            raise ValidationError({"idempotency_key": "Idempotency-Key 不能超过 255 个字符。"})
        serializer = BatchObjectLocalizationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = localize_batch_image(
            organization=request.organization,
            actor=request.user,
            idempotency_key=idempotency_key,
            **serializer.validated_data,
        )
        return Response(result, status=status.HTTP_200_OK)


class BatchExactGroupingView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request):
        idempotency_key = request.headers.get("Idempotency-Key", "").strip()
        if not idempotency_key:
            raise ValidationError({"idempotency_key": "同款核对必须提供 Idempotency-Key。"})
        if len(idempotency_key) > 255:
            raise ValidationError({"idempotency_key": "Idempotency-Key 不能超过 255 个字符。"})
        serializer = BatchExactGroupingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = group_batch_image_exact(
            organization=request.organization,
            actor=request.user,
            idempotency_key=idempotency_key,
            **serializer.validated_data,
        )
        return Response(result, status=status.HTTP_200_OK)


class CaptureSessionListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": CAPTURE_WRITE_ROLES}

    def get(self, request):
        sessions = CaptureSession.objects.filter(organization=request.organization).order_by(
            "-created_at"
        )
        return Response(CaptureSessionSerializer(sessions, many=True).data)

    def post(self, request):
        def create() -> Response:
            serializer = CaptureSessionCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            session = CaptureSession.objects.create(
                organization=request.organization,
                profile=serializer.validated_data["profile"],
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="capture.created",
                entity_type="CaptureSession",
                entity_id=session.id,
                after={"profile": session.profile, "status": session.status},
            )
            return Response(CaptureSessionSerializer(session).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class CaptureSessionDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": CAPTURE_WRITE_ROLES}

    def get(self, request, session_id):
        return Response(CaptureSessionSerializer(_session_for_request(request, session_id)).data)

    def patch(self, request, session_id):
        session = _session_for_request(request, session_id)
        allowed = {"candidate_category"}
        for key in allowed:
            if key in request.data:
                setattr(session, key, request.data[key])
        session.save()
        return Response(CaptureSessionSerializer(session).data)


class CaptureRealtimeASRTicketView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)
        ticket = issue_realtime_asr_ticket(
            user_id=request.user.pk,
            organization_id=request.organization.id,
            session_id=session.id,
        )
        return Response(
            {
                "ticket": ticket,
                "expires_in": settings.SHOWRA_ASR_TICKET_TTL_SECONDS,
            },
            headers={"Cache-Control": "no-store"},
        )


class CaptureMediaPresignView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)

        def create() -> Response:
            serializer = MediaPresignSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            media, policy = create_media_upload(
                session, actor=request.user, **serializer.validated_data
            )
            policy["upload_url"] = request.build_absolute_uri(
                reverse("local-upload", args=[policy["upload_url"].rsplit("/", 1)[-1]])
            )
            return Response(
                {"media_id": str(media.id), "upload": policy},
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class CaptureMediaCompleteView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)

        def complete() -> Response:
            serializer = MediaCompleteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            media = complete_media_upload(session, actor=request.user, **serializer.validated_data)
            completed_count = session.media.filter(upload_completed=True).count()
            captured_angles = {
                item.metadata.get("capture_angle")
                for item in session.media.filter(upload_completed=True)
                if item.metadata.get("capture_angle")
            }
            next_angle = None
            if session.profile != CaptureProfile.FAST:
                next_angle = next(
                    (angle for angle in CAPTURE_ANGLES if angle not in captured_angles),
                    CAPTURE_ANGLES[-1],
                )
                if not captured_angles:
                    next_angle = CAPTURE_ANGLES[min(completed_count, len(CAPTURE_ANGLES) - 1)]
            return Response(
                {
                    "media_id": str(media.id),
                    "upload_completed": True,
                    "quality_feedback": media.metadata.get("quality_feedback", {}),
                    "next_angle": next_angle,
                }
            )

        return idempotent_create(request, complete, organization=request.organization)


class CaptureMediaContentView(OrganizationContextMixin, APIView):
    def get(self, request, session_id, media_id):
        media = get_object_or_404(
            CaptureMedia,
            id=media_id,
            session_id=session_id,
            organization=request.organization,
            upload_completed=True,
        )
        target = resolve_private_path(media.storage_key)
        if not target.is_file():
            raise ValidationError({"media": "素材文件不存在。"})
        response = FileResponse(target.open("rb"), content_type=media.mime_type)
        response["Content-Length"] = target.stat().st_size
        response["Content-Disposition"] = f'inline; filename="{media.original_filename}"'
        return response


class CaptureFinalizeView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)

        def finalize() -> Response:
            with transaction.atomic():
                locked = CaptureSession.objects.select_for_update().get(
                    id=session.id, organization=request.organization
                )
                job = finalize_capture(
                    locked,
                    actor=request.user,
                    idempotency_key=request.headers["Idempotency-Key"],
                )

                def dispatch_background_work():
                    try:
                        process_capture_session.delay(str(job.id))
                    except Exception as error:
                        job.status = GenerationJobStatus.FAILED_RETRYABLE
                        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
                        job.save(update_fields=["status", "last_error_code", "updated_at"])
                        logger.exception("Failed to dispatch capture job %s", job.id)

                transaction.on_commit(dispatch_background_work)
            return Response(GenerationJobSerializer(job).data, status=status.HTTP_202_ACCEPTED)

        return idempotent_create(request, finalize, organization=request.organization)


class CaptureAnswerView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)
        if session.status not in {
            CaptureSessionStatus.CAPTURING,
            CaptureSessionStatus.UPLOADING,
            CaptureSessionStatus.NEEDS_INPUT,
        }:
            raise ValidationError({"status": "当前会话不接受补充回答。"})

        def create():
            serializer = CaptureAnswerInputSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            resumes_processing = session.status == CaptureSessionStatus.NEEDS_INPUT
            answer, _ = CaptureAnswer.objects.update_or_create(
                organization=request.organization,
                session=session,
                question_key=serializer.validated_data["question_key"],
                defaults={
                    "question_text": serializer.validated_data["question_text"],
                    "answer_text": serializer.validated_data.get("answer_text", ""),
                    "marked_unknown": serializer.validated_data.get("marked_unknown", False),
                    "answered_by": request.user,
                },
            )
            if resumes_processing:
                transition_capture(
                    session,
                    CaptureSessionStatus.PROCESSING,
                    actor=request.user,
                    action="capture.answer_submitted",
                )
                job = GenerationJob.objects.create(
                    organization=request.organization,
                    logical_task="capture_pipeline",
                    idempotency_key=f"capture-answer-{answer.id}",
                    input_payload={
                        "capture_session_id": str(session.id),
                        "actor_id": request.user.pk,
                    },
                )

                def dispatch_resumed_processing():
                    try:
                        process_capture_session.delay(str(job.id))
                    except Exception as error:
                        job.status = GenerationJobStatus.FAILED_RETRYABLE
                        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
                        job.save(update_fields=["status", "last_error_code", "updated_at"])
                        logger.exception("Failed to resume capture job %s", job.id)

                transaction.on_commit(dispatch_resumed_processing)
            return Response(CaptureAnswerSerializer(answer).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class CaptureNextQuestionView(OrganizationContextMixin, APIView):
    def get(self, request, session_id):
        session = _session_for_request(request, session_id)
        if session.profile == CaptureProfile.FAST:
            return Response({"question": None, "stop_reason": "fast_intake_no_questions"})
        answered = set(session.answers.values_list("question_key", flat=True))
        questions = [
            ("product_identity", "产品的正式名称和型号是什么？", True),
            ("material_dimensions", "主要材质和产品尺寸是多少？", True),
            ("commercial_terms", "最小起订量、参考价格和交期分别是多少？", True),
            ("customization", "支持哪些 LOGO、包装或规格定制？", False),
            ("target_market", "主要应用场景和目标市场是什么？", False),
        ]
        for key, text, blocking in questions:
            if key not in answered:
                return Response({"question_key": key, "question_text": text, "blocking": blocking})
        return Response({"question": None, "stop_reason": "capture_complete"})


class CaptureCancelView(OrganizationContextMixin, APIView):
    required_roles = CAPTURE_WRITE_ROLES

    def post(self, request, session_id):
        session = _session_for_request(request, session_id)
        transition_capture(
            session,
            CaptureSessionStatus.CANCELED,
            actor=request.user,
            action="capture.canceled",
        )
        return Response(CaptureSessionSerializer(session).data)


@api_view(["PUT"])
@authentication_classes([])
@permission_classes([AllowAny])
def local_upload(request, token: str):
    if settings.SHOWRA_STORAGE_BACKEND != "local":
        return Response(status=status.HTTP_404_NOT_FOUND)
    try:
        payload = decode_upload_token(token)
    except signing.BadSignature as error:
        raise ValidationError({"upload_token": "上传令牌无效或已过期。"}) from error

    supplied_mime = request.content_type.split(";", 1)[0].strip().lower()
    if supplied_mime != payload["mime_type"].lower():
        raise ValidationError({"content_type": "Content-Type 与上传策略不一致。"})
    content_length = int(request.META.get("CONTENT_LENGTH") or 0)
    if content_length > settings.SHOWRA_MAX_UPLOAD_BYTES:
        raise ValidationError({"file": "文件超过允许大小。"})

    media = get_object_or_404(
        CaptureMedia,
        organization_id=payload["organization_id"],
        storage_key=payload["storage_key"],
    )
    try:
        stored = _save_private(payload["storage_key"], request.stream, supplied_mime)
    except ValueError as error:
        raise ValidationError({"file": "文件超过允许大小。"}) from error
    if stored.checksum != media.checksum:
        resolve_private_path(payload["storage_key"]).unlink(missing_ok=True)
        raise ValidationError({"checksum": "上传文件校验值与预签名请求不一致。"})
    return Response(stored.model_dump(), status=status.HTTP_201_CREATED)
