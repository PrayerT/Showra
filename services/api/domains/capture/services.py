from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.conf import settings
from django.utils import timezone
from PIL import Image, ImageFilter, ImageStat, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

from domains.accounts.models import AuditLog
from domains.ai.models import GenerationJob
from domains.assets.storage.local import LocalStorageAdapter, resolve_private_path
from domains.common.state_machine import InvalidStateTransition

from .models import CaptureMedia, CaptureProfile, CaptureSession, CaptureSessionStatus
from .state_machines import CAPTURE_SESSION_STATE_MACHINE


def analyze_image_quality(media: CaptureMedia) -> dict:
    if media.media_type != "IMAGE":
        return {}
    try:
        with Image.open(resolve_private_path(media.storage_key)) as image:
            width, height = image.size
            image.thumbnail((512, 512))
            gray = image.convert("L")
            brightness = ImageStat.Stat(gray).mean[0]
            edge_variance = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).var[0]
    except (OSError, UnidentifiedImageError):
        return {"valid_image": False, "issues": ["文件无法解码为有效图片"], "retake": True}
    issues = []
    if min(width, height) < 480:
        issues.append("图片分辨率偏低")
    if brightness < 42:
        issues.append("画面偏暗")
    elif brightness > 222:
        issues.append("画面可能过曝")
    if edge_variance < 120:
        issues.append("画面可能模糊")
    return {
        "valid_image": True,
        "width": width,
        "height": height,
        "brightness": round(brightness, 1),
        "sharpness": round(edge_variance, 1),
        "issues": issues,
        "retake": bool(issues),
    }


def transition_capture(
    session: CaptureSession, target: CaptureSessionStatus, *, actor, action: str
) -> None:
    try:
        CAPTURE_SESSION_STATE_MACHINE.require_transition(session.status, target)
    except InvalidStateTransition as error:
        raise ValidationError({"status": str(error)}) from error
    before = session.status
    session.status = target
    update_fields = ["status", "updated_at"]
    if target == CaptureSessionStatus.PROCESSING:
        session.finalized_at = timezone.now()
        update_fields.append("finalized_at")
    session.save(update_fields=update_fields)
    AuditLog.objects.create(
        organization=session.organization,
        actor=actor,
        action=action,
        entity_type="CaptureSession",
        entity_id=session.id,
        before={"status": before},
        after={"status": target},
    )


def create_media_upload(
    session: CaptureSession,
    *,
    actor,
    media_type: str,
    filename: str,
    mime_type: str,
    checksum: str,
    capture_angle: str = "",
    subject_x: float | None = None,
    subject_y: float | None = None,
    subject_left: float | None = None,
    subject_top: float | None = None,
    subject_right: float | None = None,
    subject_bottom: float | None = None,
) -> tuple[CaptureMedia, dict]:
    if session.status == CaptureSessionStatus.DRAFT:
        transition_capture(
            session,
            CaptureSessionStatus.CAPTURING,
            actor=actor,
            action="capture.started",
        )
    elif session.status not in {
        CaptureSessionStatus.CAPTURING,
        CaptureSessionStatus.UPLOADING,
    }:
        raise ValidationError({"status": "当前采集会话不接受新素材。"})

    extension = Path(filename).suffix.lower()[:12]
    normalized_checksum = checksum.lower()
    if all(
        value is not None for value in (subject_left, subject_top, subject_right, subject_bottom)
    ):
        subject_hint = {
            "type": "box",
            "left": subject_left,
            "top": subject_top,
            "right": subject_right,
            "bottom": subject_bottom,
        }
    elif subject_x is not None and subject_y is not None:
        subject_hint = {"type": "crosshair", "x": subject_x, "y": subject_y}
    else:
        subject_hint = None
    media = session.media.filter(checksum=normalized_checksum).first()
    if media is not None:
        if media.media_type != media_type or media.mime_type != mime_type:
            raise ValidationError({"checksum": "相同文件校验值对应的素材类型不一致。"})
        metadata = dict(media.metadata)
        if capture_angle:
            metadata["capture_angle"] = capture_angle
        if subject_hint is not None:
            metadata["subject_hint"] = subject_hint
        if metadata != media.metadata:
            media.metadata = metadata
            media.save(update_fields=["metadata", "updated_at"])
    else:
        media = CaptureMedia(
            id=uuid4(),
            organization=session.organization,
            session=session,
            media_type=media_type,
            original_filename=filename,
            mime_type=mime_type,
            checksum=normalized_checksum,
            storage_key="pending",
            metadata={
                **({"capture_angle": capture_angle} if capture_angle else {}),
                **({"subject_hint": subject_hint} if subject_hint is not None else {}),
            },
        )
        media.storage_key = (
            f"org/{session.organization_id}/capture/{session.id}/original/{media.id}{extension}"
        )
        media.save(force_insert=True)

    if settings.SHOWRA_STORAGE_BACKEND != "local":
        raise NotImplementedError("OSS adapter is not configured in this milestone")
    policy = async_to_sync(LocalStorageAdapter().create_upload_policy)(
        organization_id=str(session.organization_id),
        storage_key=media.storage_key,
        mime_type=mime_type,
        expires_in=timedelta(minutes=15),
    )
    return media, policy.model_dump()


def complete_media_upload(
    session: CaptureSession, *, actor, media_id, size_bytes: int
) -> CaptureMedia:
    try:
        media = session.media.get(id=media_id, organization=session.organization)
    except CaptureMedia.DoesNotExist as error:
        raise ValidationError({"media_id": "素材不存在。"}) from error

    if media.upload_completed:
        return media
    if settings.SHOWRA_STORAGE_BACKEND == "local":
        exists = async_to_sync(LocalStorageAdapter().exists)(storage_key=media.storage_key)
        if not exists:
            raise ValidationError({"media_id": "尚未检测到已上传文件。"})

    media.upload_completed = True
    quality_feedback = (
        {"skipped": True, "issues": [], "retake": False}
        if session.profile == CaptureProfile.FAST
        else analyze_image_quality(media)
    )
    media.metadata = {
        **media.metadata,
        "size_bytes": size_bytes,
        "quality_feedback": quality_feedback,
    }
    media.save(update_fields=["upload_completed", "metadata", "updated_at"])
    if session.status == CaptureSessionStatus.CAPTURING:
        transition_capture(
            session,
            CaptureSessionStatus.UPLOADING,
            actor=actor,
            action="capture.uploading",
        )
    return media


def ensure_fast_intake_product(session: CaptureSession):
    from domains.assets.models import Asset, AssetType
    from domains.products.models import ConfirmationStatus, Product, ProductStatus

    def empty_fact():
        return {
            "value": None,
            "source_type": "inferred",
            "evidence_ids": [],
            "confidence": 0,
            "confirmation_status": ConfirmationStatus.UNCONFIRMED,
        }

    product, _ = Product.objects.get_or_create(
        organization=session.organization,
        capture_session=session,
        defaults={
            "capture_profile": CaptureProfile.FAST,
            "status": ProductStatus.PROCESSING,
            "name": empty_fact(),
            "model_number": empty_fact(),
            "description": empty_fact(),
            "completeness": {
                "fast_intake": True,
                "background_enrichment": "queued",
                "content_status": "PROCESSING",
                "risk_status": "NORMAL",
                "risk_reasons": [],
            },
        },
    )
    for media in session.media.filter(upload_completed=True):
        asset_type = {
            "IMAGE": AssetType.ORIGINAL_IMAGE,
            "VIDEO": AssetType.ORIGINAL_VIDEO,
            "AUDIO": AssetType.ORIGINAL_AUDIO,
        }[media.media_type]
        Asset.objects.get_or_create(
            organization=session.organization,
            storage_key=media.storage_key,
            defaults={
                "product": product,
                "type": asset_type,
                "source_asset_ids": [str(media.id)],
                "generated": False,
                "quality_level": "STANDARD",
                "qa_status": "NOT_REQUIRED",
                "mime_type": media.mime_type,
                "public_visibility": "PRIVATE",
            },
        )
    return product


def finalize_capture(session: CaptureSession, *, actor, idempotency_key: str) -> GenerationJob:
    if not session.media.exists():
        raise ValidationError({"media": "至少需要一个素材才能完成建档。"})
    if session.media.filter(upload_completed=False).exists():
        raise ValidationError({"media": "仍有素材未完成上传。"})
    if session.status != CaptureSessionStatus.UPLOADING:
        raise ValidationError({"status": "采集会话尚未进入可处理状态。"})

    transition_capture(
        session,
        CaptureSessionStatus.PROCESSING,
        actor=actor,
        action="capture.finalized",
    )
    output_payload = {}
    if session.profile == CaptureProfile.FAST:
        product = ensure_fast_intake_product(session)
        output_payload = {"product_id": str(product.id), "intake_complete": True}

    return GenerationJob.objects.create(
        organization=session.organization,
        logical_task="capture_pipeline",
        idempotency_key=idempotency_key,
        input_payload={"capture_session_id": str(session.id), "actor_id": actor.pk},
        output_payload=output_payload,
    )
