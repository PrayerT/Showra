import base64
import hashlib
from io import BytesIO
from typing import Any

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import transaction
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import APIException, ValidationError

from domains.accounts.models import AuditLog
from domains.ai.factory import build_model_gateway
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.base import ProviderResponseError
from domains.ai.resources import load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, QualityMode

EXACT_MATCH_CONFIDENCE = 0.98
MAX_LOCALIZED_OBJECTS = 20
UNKNOWN_SIGNATURES = {"", "unknown", "unclear", "unreadable", "not visible", "无法确认", "未知"}

ENGLISH_HINT_LABELS = (
    (("keyboard",), "机械键盘"),
    (("mouse",), "鼠标"),
    (("controller", "gamepad"), "游戏手柄"),
    (("speaker",), "音箱"),
    (("pump",), "泵"),
    (("motor",), "电机"),
    (("gear",), "齿轮"),
    (("bottle",), "瓶装产品"),
    (("box", "carton"), "盒装产品"),
    (("bag", "pouch"), "袋装产品"),
)


class BatchLocalizationUnavailable(APIException):
    status_code = 503
    default_code = "batch_localization_unavailable"
    default_detail = "视觉识别服务暂时不可用，请重试。"


class BatchGroupingUnavailable(APIException):
    status_code = 503
    default_code = "batch_grouping_unavailable"
    default_detail = "同款严格核对服务暂时不可用，已保持每件产品独立。"


def _valid_image_signature(data: bytes, mime_type: str) -> bool:
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def _read_and_validate_image(image, mime_type: str, checksum: str) -> tuple[bytes, str]:
    data = image.read()
    if not data or len(data) > settings.SHOWRA_MODEL_IMAGE_MAX_BYTES:
        raise ValidationError({"image": "图片大小超出视觉模型允许范围。"})
    normalized_checksum = checksum.lower()
    if hashlib.sha256(data).hexdigest() != normalized_checksum:
        raise ValidationError({"checksum": "图片校验值不一致。"})
    if not _valid_image_signature(data, mime_type):
        raise ValidationError({"mime_type": "图片内容与 MIME 类型不一致。"})
    return data, normalized_checksum


def _group_name(index: int) -> str:
    value = index
    name = ""
    while True:
        name = chr(ord("A") + (value % 26)) + name
        value = value // 26 - 1
        if value < 0:
            return name


def _localized_hint_label(value: Any) -> str:
    label = str(value or "").strip()
    if any("\u4e00" <= character <= "\u9fff" for character in label):
        return label[:120]
    normalized = label.casefold()
    for keywords, chinese_label in ENGLISH_HINT_LABELS:
        if any(keyword in normalized for keyword in keywords):
            return chinese_label
    return "待确认产品"


def normalize_localization_result(parsed: dict[str, Any], *, auto_merge: bool) -> dict[str, Any]:
    normalized: list[dict[str, Any]] = []

    objects = parsed.get("objects")
    if not isinstance(objects, list):
        raise ProviderResponseError("Batch localization response contains no object list")

    for index, item in enumerate(objects[:MAX_LOCALIZED_OBJECTS]):
        if not isinstance(item, dict):
            continue
        box = item.get("box_2d")
        if not isinstance(box, list) or len(box) != 4:
            continue
        try:
            left, top, right, bottom = [float(value) / 1000 for value in box]
        except (TypeError, ValueError):
            continue
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            continue
        normalized.append(
            {
                "object_id": str(item.get("object_id") or f"object-{index + 1}")[:80],
                "hint_label": _localized_hint_label(item.get("label")),
                "box": {"left": left, "top": top, "right": right, "bottom": bottom},
                "group_confidence": 0.0,
                "group_id": _group_name(len(normalized)),
                "exact_match_status": "PENDING" if auto_merge else "NOT_REQUESTED",
            }
        )

    warnings = parsed.get("warnings")
    return {
        "objects": normalized,
        "warnings": (
            [str(item)[:240] for item in warnings[:20]] if isinstance(warnings, list) else []
        ),
        "auto_merge_applied": False,
        "group_count": len({item["group_id"] for item in normalized}),
        "source_type": "inferred",
    }


def _normalized_signature(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def apply_strict_exact_groups(
    detected_objects: list[dict[str, Any]], grouping: dict[str, Any]
) -> list[dict[str, Any]]:
    assessments = grouping.get("objects")
    if not isinstance(assessments, list):
        return detected_objects

    detected_ids = {item["object_id"] for item in detected_objects}
    by_id: dict[str, dict[str, Any]] = {}
    duplicated_ids: set[str] = set()
    for item in assessments:
        if not isinstance(item, dict):
            continue
        object_id = str(item.get("object_id") or "")
        if object_id not in detected_ids:
            continue
        if object_id in by_id:
            duplicated_ids.add(object_id)
        by_id[object_id] = item
    for object_id in duplicated_ids:
        by_id.pop(object_id, None)

    fingerprint_fields = (
        "product_type",
        "outline_signature",
        "size_signature",
        "interface_signature",
        "marking_signature",
        "variant_signature",
    )
    candidates: dict[str, list[str]] = {}
    safe_assessments: set[str] = set()
    for object_id, item in by_id.items():
        fingerprint = tuple(_normalized_signature(item.get(field)) for field in fingerprint_fields)
        try:
            confidence = float(item.get("exact_match_confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0
        conflicts = item.get("conflicts")
        checks = item.get("exact_match_checks")
        safe = (
            item.get("evidence_quality") == "GOOD"
            and confidence >= EXACT_MATCH_CONFIDENCE
            and isinstance(conflicts, list)
            and not conflicts
            and all(value not in UNKNOWN_SIGNATURES for value in fingerprint)
            and isinstance(checks, dict)
            and len(checks) == 8
            and all(value is True for value in checks.values())
        )
        if not safe:
            continue
        key = _normalized_signature(item.get("exact_group_key"))
        if key in UNKNOWN_SIGNATURES:
            continue
        safe_assessments.add(object_id)
        candidates.setdefault(key, []).append(object_id)

    accepted_groups: dict[str, str] = {}
    for key, member_ids in candidates.items():
        if len(member_ids) < 2:
            continue
        if not all(object_id in safe_assessments for object_id in member_ids):
            continue
        for object_id in member_ids:
            accepted_groups[object_id] = key

    canonical_indexes: dict[str, int] = {}
    result: list[dict[str, Any]] = []
    for item in detected_objects:
        object_id = item["object_id"]
        grouping_key = accepted_groups.get(object_id, object_id)
        if grouping_key not in canonical_indexes:
            canonical_indexes[grouping_key] = len(canonical_indexes)
        assessment = by_id.get(object_id, {})
        result.append(
            {
                **item,
                "group_id": _group_name(canonical_indexes[grouping_key]),
                "group_confidence": (
                    float(assessment.get("exact_match_confidence") or 0)
                    if object_id in accepted_groups
                    else 0.0
                ),
                "exact_match_status": ("CONFIRMED" if object_id in accepted_groups else "SEPARATE"),
            }
        )
    return result


def _prepare_grouping_media(
    data: bytes, mime_type: str, objects: list[dict[str, Any]], checksum: str
) -> list[dict[str, Any]]:
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            width, height = image.size
            prepared = [
                {
                    "id": f"full-scene:{checksum}",
                    "mime_type": mime_type,
                    "data_url": f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}",
                }
            ]
            for item in objects:
                box = item["box"]
                left = int(box["left"] * width)
                top = int(box["top"] * height)
                right = int(box["right"] * width)
                bottom = int(box["bottom"] * height)
                pad_x = max(4, round((right - left) * 0.12))
                pad_y = max(4, round((bottom - top) * 0.12))
                crop = image.crop(
                    (
                        max(0, left - pad_x),
                        max(0, top - pad_y),
                        min(width, right + pad_x),
                        min(height, bottom + pad_y),
                    )
                ).convert("RGB")
                if max(crop.size) < 640:
                    scale = 640 / max(crop.size)
                    crop = crop.resize(
                        (round(crop.width * scale), round(crop.height * scale)),
                        Image.Resampling.LANCZOS,
                    )
                crop.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                buffer = BytesIO()
                crop.save(buffer, format="JPEG", quality=92, optimize=True)
                prepared.append(
                    {
                        "id": item["object_id"],
                        "mime_type": "image/jpeg",
                        "data_url": (
                            "data:image/jpeg;base64,"
                            f"{base64.b64encode(buffer.getvalue()).decode('ascii')}"
                        ),
                    }
                )
            return prepared
    except (OSError, UnidentifiedImageError) as error:
        raise ProviderResponseError("Batch image could not be cropped for grouping") from error


def _record_model_run(
    *, job: GenerationJob, request: ModelRequest, response: ModelResponse
) -> ModelRun:
    return ModelRun.objects.create(
        organization=job.organization,
        job=job,
        logical_task=request.logical_task,
        provider=response.provider,
        model_id=response.model_id,
        region=response.region,
        workspace_id=settings.DASHSCOPE_WORKSPACE_ID if response.provider == "dashscope" else "",
        prompt_version=request.prompt_version,
        request_metadata={
            "trace_id": request.trace_id,
            "checksum": request.payload["media"][0]["id"],
        },
        raw_response=response.raw,
        parsed_response=response.parsed,
        schema_valid=response.schema_valid,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        image_count=response.usage.image_count,
        latency_ms=response.latency_ms,
    )


def localize_batch_image(
    *,
    organization,
    actor,
    image,
    mime_type: str,
    checksum: str,
    auto_merge: bool,
    idempotency_key: str,
) -> dict[str, Any]:
    data, normalized_checksum = _read_and_validate_image(image, mime_type, checksum)

    job_defaults = {
        "status": GenerationJobStatus.RUNNING,
        "attempt": 1,
        "input_payload": {
            "checksum": normalized_checksum,
            "mime_type": mime_type,
            "auto_merge": auto_merge,
        },
        "progress": 20,
        "progress_message": "正在识别画面中的产品",
    }
    with transaction.atomic():
        job, created = GenerationJob.objects.select_for_update().get_or_create(
            organization=organization,
            logical_task=LogicalTask.BATCH_OBJECT_LOCALIZATION,
            idempotency_key=idempotency_key,
            defaults=job_defaults,
        )
        if not created:
            if job.input_payload != job_defaults["input_payload"]:
                raise ValidationError({"idempotency_key": "该幂等键已用于另一张图片。"})
            if job.status == GenerationJobStatus.SUCCEEDED and isinstance(job.output_payload, dict):
                return {"job_id": str(job.id), **job.output_payload}
            if job.status == GenerationJobStatus.RUNNING:
                raise ValidationError({"idempotency_key": "该识别请求仍在处理中。"})
            job.status = GenerationJobStatus.RUNNING
            job.attempt += 1
            job.retryable = False
            job.failure_type = ""
            job.last_error_code = ""
            job.progress = 20
            job.progress_message = "正在重试识别"
            job.save(
                update_fields=[
                    "status",
                    "attempt",
                    "retryable",
                    "failure_type",
                    "last_error_code",
                    "progress",
                    "progress_message",
                    "updated_at",
                ]
            )

    schema = load_response_schema("batch-object-localization")
    request = ModelRequest(
        logical_task=LogicalTask.BATCH_OBJECT_LOCALIZATION,
        quality_mode=QualityMode.FAST,
        payload={
            "media": [
                {
                    "id": normalized_checksum,
                    "mime_type": mime_type,
                    "data_url": f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}",
                }
            ],
            "target_language": "zh-CN",
        },
        prompt_version="batch_object_localization/v2",
        organization_id=str(organization.id),
        trace_id=str(job.id),
        response_schema=schema,
    )

    try:
        gateway = build_model_gateway()
        response = async_to_sync(gateway.invoke)(request)
        _record_model_run(job=job, request=request, response=response)
        if not response.schema_valid or not isinstance(response.parsed, dict):
            raise ProviderResponseError("Batch localization response failed schema validation")
        result = normalize_localization_result(response.parsed, auto_merge=auto_merge)
        if not result["objects"]:
            result["warnings"].append("画面中未识别到可独立入库的完整产品")
        elif auto_merge and len(result["objects"]) == 1:
            for item in result["objects"]:
                item["exact_match_status"] = "SINGLE"
        result["group_count"] = len({item["group_id"] for item in result["objects"]})
        result["grouping_policy"] = "strict_exact_match_v2"
        result["strict_grouping_available"] = auto_merge and len(result["objects"]) > 1
        job.status = GenerationJobStatus.SUCCEEDED
        job.progress = 100
        job.progress_message = "识别完成"
        job.output_payload = result
        job.save(
            update_fields=["status", "progress", "progress_message", "output_payload", "updated_at"]
        )
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="capture.batch_localized",
            entity_type="GenerationJob",
            entity_id=job.id,
            after={
                "object_count": len(result["objects"]),
                "group_count": result["group_count"],
                "auto_merge": auto_merge,
                "source_type": "inferred",
            },
        )
        return {"job_id": str(job.id), **result}
    except Exception as error:
        job.status = GenerationJobStatus.FAILED_RETRYABLE
        job.retryable = True
        job.failure_type = "MODEL_LOCALIZATION_FAILED"
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.progress_message = "识别失败，可重试"
        job.save(
            update_fields=[
                "status",
                "retryable",
                "failure_type",
                "last_error_code",
                "progress_message",
                "updated_at",
            ]
        )
        raise BatchLocalizationUnavailable() from error


def group_batch_image_exact(
    *,
    organization,
    actor,
    image,
    mime_type: str,
    checksum: str,
    localization_job_id,
    idempotency_key: str,
) -> dict[str, Any]:
    data, normalized_checksum = _read_and_validate_image(image, mime_type, checksum)
    try:
        localization_job = GenerationJob.objects.get(
            id=localization_job_id,
            organization=organization,
            logical_task=LogicalTask.BATCH_OBJECT_LOCALIZATION,
            status=GenerationJobStatus.SUCCEEDED,
        )
    except GenerationJob.DoesNotExist as error:
        raise ValidationError({"localization_job_id": "找不到已完成的对应框选任务。"}) from error

    if localization_job.input_payload.get("checksum") != normalized_checksum:
        raise ValidationError({"checksum": "图片与框选任务不一致。"})
    if not localization_job.input_payload.get("auto_merge"):
        raise ValidationError({"localization_job_id": "该框选任务未启用自动合并。"})
    localization_output = localization_job.output_payload
    detected_objects = (
        localization_output.get("objects") if isinstance(localization_output, dict) else None
    )
    if not isinstance(detected_objects, list) or len(detected_objects) < 2:
        raise ValidationError({"localization_job_id": "该框选任务无需执行同款核对。"})

    job_defaults = {
        "status": GenerationJobStatus.RUNNING,
        "attempt": 1,
        "input_payload": {
            "checksum": normalized_checksum,
            "mime_type": mime_type,
            "localization_job_id": str(localization_job.id),
            "object_ids": [item["object_id"] for item in detected_objects],
        },
        "progress": 20,
        "progress_message": "正在严格核对同款产品",
    }
    with transaction.atomic():
        job, created = GenerationJob.objects.select_for_update().get_or_create(
            organization=organization,
            logical_task=LogicalTask.BATCH_EXACT_GROUPING,
            idempotency_key=idempotency_key,
            defaults=job_defaults,
        )
        if not created:
            if job.input_payload != job_defaults["input_payload"]:
                raise ValidationError({"idempotency_key": "该幂等键已用于另一项同款核对。"})
            if job.status == GenerationJobStatus.SUCCEEDED and isinstance(job.output_payload, dict):
                return {"job_id": str(job.id), **job.output_payload}
            if job.status == GenerationJobStatus.RUNNING:
                raise ValidationError({"idempotency_key": "该同款核对仍在处理中。"})
            job.status = GenerationJobStatus.RUNNING
            job.attempt += 1
            job.retryable = False
            job.failure_type = ""
            job.last_error_code = ""
            job.progress = 20
            job.progress_message = "正在重试同款核对"
            job.save(
                update_fields=[
                    "status",
                    "attempt",
                    "retryable",
                    "failure_type",
                    "last_error_code",
                    "progress",
                    "progress_message",
                    "updated_at",
                ]
            )

    request = ModelRequest(
        logical_task=LogicalTask.BATCH_EXACT_GROUPING,
        quality_mode=QualityMode.QUALITY,
        payload={
            "media": _prepare_grouping_media(
                data,
                mime_type,
                detected_objects,
                normalized_checksum,
            ),
            "object_ids": [item["object_id"] for item in detected_objects],
            "target_language": "zh-CN",
        },
        prompt_version="batch_exact_grouping/v1",
        organization_id=str(organization.id),
        trace_id=str(job.id),
        response_schema=load_response_schema("batch-exact-grouping"),
    )

    try:
        response = async_to_sync(build_model_gateway().invoke)(request)
        _record_model_run(job=job, request=request, response=response)
        if not response.schema_valid or not isinstance(response.parsed, dict):
            raise ProviderResponseError("Batch exact grouping response failed schema validation")
        grouped_objects = apply_strict_exact_groups(detected_objects, response.parsed)
        result = {
            "objects": grouped_objects,
            "warnings": [str(item)[:240] for item in response.parsed.get("warnings", [])[:20]],
            "auto_merge_applied": len({item["group_id"] for item in grouped_objects})
            < len(grouped_objects),
            "group_count": len({item["group_id"] for item in grouped_objects}),
            "grouping_policy": "strict_exact_match_v2",
            "source_type": "inferred",
            "localization_job_id": str(localization_job.id),
        }
        job.status = GenerationJobStatus.SUCCEEDED
        job.progress = 100
        job.progress_message = "同款核对完成"
        job.output_payload = result
        job.save(
            update_fields=["status", "progress", "progress_message", "output_payload", "updated_at"]
        )
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="capture.batch_exact_grouped",
            entity_type="GenerationJob",
            entity_id=job.id,
            after={
                "localization_job_id": str(localization_job.id),
                "object_count": len(grouped_objects),
                "group_count": result["group_count"],
                "auto_merge_applied": result["auto_merge_applied"],
                "source_type": "inferred",
            },
        )
        return {"job_id": str(job.id), **result}
    except Exception as error:
        job.status = GenerationJobStatus.FAILED_RETRYABLE
        job.retryable = True
        job.failure_type = "MODEL_GROUPING_FAILED"
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.progress_message = "同款核对失败，可重试"
        job.save(
            update_fields=[
                "status",
                "retryable",
                "failure_type",
                "last_error_code",
                "progress_message",
                "updated_at",
            ]
        )
        raise BatchGroupingUnavailable() from error
