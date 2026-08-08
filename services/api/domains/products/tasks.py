import base64
import html
import json
import struct
from decimal import Decimal
from io import BytesIO
from typing import Any
from urllib.parse import urlparse

import httpx
from asgiref.sync import async_to_sync
from celery import shared_task
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from jsonschema import Draft202012Validator

from domains.accounts.models import AuditLog, Notification
from domains.ai.factory import build_model_gateway
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.base import ModelProviderError, ProviderResponseError
from domains.ai.resources import load_prompt, load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, QualityMode
from domains.assets.models import Asset, AssetType
from domains.assets.storage.local import _save_private, resolve_private_path
from domains.capture.models import CaptureMedia

# Imported for Celery autodiscovery; the implementation is kept separate from
# model-generation tasks so its no-Provider boundary stays explicit.
from .catalog_tasks import (  # noqa: F401
    dispatch_catalog_product_snapshot_repairs,
    refresh_catalog_product_snapshot,
)
from .image_normalization import (
    WHITE_BACKGROUND_NORMALIZATION_VERSION,
    normalize_white_background,
)
from .models import (
    AttributeScope,
    AttributeValueStatus,
    Category,
    ConfirmationStatus,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductSchemaState,
    SchemaAdaptationStatus,
    SourceType,
    VariantAttributeValue,
)

# Imported for Celery autodiscovery; promotion drafts stay in a separate task
# module because they can only call the promotion domain service, never publish.
from .promotion_profile_tasks import process_promotion_profile_draft  # noqa: F401
from .providers import Fixture3DProvider, FixtureTranslationProvider
from .services import (
    category_lineage,
    descendant_category_ids,
    effective_category_bindings,
    ensure_product_schema_state,
    queue_product_schema_backfill,
)

User = get_user_model()

SCENE_PLAN_MAX_ATTEMPTS = 2


class ScenePlanValidationError(ProviderResponseError):
    code = "scene_plan_schema_invalid"

    def __init__(self, diagnostics: list[dict[str, Any]]) -> None:
        super().__init__("Scene plan does not satisfy its response schema")
        self.diagnostics = diagnostics


TASKS = {
    LogicalTask.WHITE_BACKGROUND_EDIT.value: LogicalTask.WHITE_BACKGROUND_EDIT,
    LogicalTask.SCENE_GENERATION.value: LogicalTask.SCENE_GENERATION,
    LogicalTask.COPY_GENERATION.value: LogicalTask.COPY_GENERATION,
    LogicalTask.THREE_D_PREVIEW.value: LogicalTask.THREE_D_PREVIEW,
    LogicalTask.THREE_D_HIGH_QUALITY.value: LogicalTask.THREE_D_HIGH_QUALITY,
}


def _record_run(job: GenerationJob, request: ModelRequest, response: ModelResponse) -> ModelRun:
    return ModelRun.objects.create(
        organization=job.organization,
        job=job,
        logical_task=request.logical_task,
        provider=response.provider,
        model_id=response.model_id,
        region=response.region,
        workspace_id=settings.DASHSCOPE_WORKSPACE_ID if response.provider == "dashscope" else "",
        prompt_version=request.prompt_version,
        request_metadata={"trace_id": request.trace_id, **request.metadata},
        raw_response=response.raw,
        parsed_response=response.parsed,
        schema_valid=response.schema_valid,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        image_count=response.usage.image_count,
        generated_image_count=response.usage.generated_image_count,
        three_d_job_count=response.usage.three_d_job_count,
        latency_ms=response.latency_ms,
    )


def _image_inputs(product: Product, logical_task: LogicalTask) -> list[dict[str, Any]]:
    inputs: list[dict[str, Any]] = []
    if logical_task == LogicalTask.SCENE_GENERATION:
        preferred_assets = (
            product.assets.filter(
                type=AssetType.WHITE_BACKGROUND,
                generated=True,
            )
            .exclude(qa_status="FAILED")
            .order_by("-created_at")[:1]
        )
    else:
        limit = (
            4
            if logical_task
            in {
                LogicalTask.THREE_D_PREVIEW,
                LogicalTask.THREE_D_HIGH_QUALITY,
            }
            else 3
        )
        preferred_assets = (
            product.assets.filter(
                type=AssetType.ORIGINAL_IMAGE,
                generated=False,
            )
            .exclude(qa_status="FAILED")
            .order_by("created_at")[:limit]
        )

    for asset in preferred_assets:
        path = resolve_private_path(asset.storage_key)
        if path.is_file():
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            item = {
                "id": str(asset.id),
                "data_url": f"data:{asset.mime_type};base64,{encoded}",
            }
            if asset.type == AssetType.ORIGINAL_IMAGE:
                source_id = next(iter(asset.source_asset_ids or []), None)
                source_media = (
                    CaptureMedia.objects.filter(id=source_id).only("metadata").first()
                    if source_id
                    else None
                )
                subject_hint = (
                    source_media.metadata.get("subject_hint") if source_media is not None else None
                )
                if isinstance(subject_hint, dict):
                    item["subject_hint"] = subject_hint
            inputs.append(item)
    if not inputs:
        source_name = (
            "usable white-background image"
            if logical_task == LogicalTask.SCENE_GENERATION
            else "original image"
        )
        raise ProviderResponseError(f"Product has no {source_name} for generation")
    return inputs


def _product_payload(product: Product) -> dict:
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    confirmed_fields = set(terms.get("_confirmed_fields", []))

    def confirmed_fact(field):
        fact = field if isinstance(field, dict) else {}
        return fact.get("value") if fact.get("confirmation_status") == "confirmed" else None

    return {
        "organization_name": product.organization.name,
        "product": {
            "id": str(product.id),
            "name": confirmed_fact(product.name),
            "model_number": confirmed_fact(product.model_number),
            "description": confirmed_fact(product.description),
            "selling_points": (
                product.selling_points if "selling_points" in confirmed_fields else []
            ),
            "commercial_terms": {
                key: terms[key]
                for key in (
                    "price",
                    "price_min",
                    "price_max",
                    "moq",
                    "lead_time_days",
                    "trade_terms",
                )
                if key in confirmed_fields and key in terms
            },
            "certifications": (
                product.certifications if "certifications" in confirmed_fields else []
            ),
            "attributes": [
                {
                    "name": item.display_name,
                    "value": item.value,
                    "unit": item.unit,
                    "confirmation_status": item.confirmation_status,
                }
                for item in product.attributes.all()
                if item.confirmation_status == "confirmed"
            ],
        },
        "target_language": "English",
    }


def _request_for(
    job: GenerationJob,
    product: Product,
    *,
    scene_plan: dict[str, Any] | None = None,
) -> ModelRequest:
    logical_task = TASKS.get(job.logical_task)
    if logical_task is None:
        raise ProviderResponseError(f"Unsupported product generation task: {job.logical_task}")
    quality = QualityMode.QUALITY if product.capture_profile == "QUALITY" else QualityMode.FAST
    payload = _product_payload(product)
    if logical_task == LogicalTask.COPY_GENERATION:
        payload["target_language"] = job.input_payload.get("target_language", "en")
    if logical_task in {
        LogicalTask.WHITE_BACKGROUND_EDIT,
        LogicalTask.SCENE_GENERATION,
        LogicalTask.THREE_D_PREVIEW,
        LogicalTask.THREE_D_HIGH_QUALITY,
    }:
        media = _image_inputs(product, logical_task)
        payload["media"] = media
        subject_hint = next(
            (item.get("subject_hint") for item in media if item.get("subject_hint")),
            None,
        )
        x = subject_hint.get("x") if isinstance(subject_hint, dict) else None
        y = subject_hint.get("y") if isinstance(subject_hint, dict) else None
        focus_instruction = ""
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            focus_instruction = (
                " The intended product is the object beneath the capture crosshair at normalized "
                f"coordinate ({x}, {y}). Ignore surrounding objects."
            )
        product_name = str(payload["product"].get("name") or "the target product")
        if logical_task == LogicalTask.WHITE_BACKGROUND_EDIT:
            repair_instruction = ""
            if job.input_payload.get("trigger") == "subject_isolation_repair":
                repair_instruction = (
                    " A previous isolation attempt placed detected foreground at the canvas edge. "
                    "Retry from the original reference: keep the complete target product, "
                    "including every real protrusion, inside the frame with clear white margin on "
                    "all four sides. Remove cast shadows, background gradients, wires, neighboring "
                    "parts, and low-contrast edge artifacts that do not belong to the target "
                    "product."
                )
            payload["prompt"] = (
                f"{load_prompt('white_background/v2').strip()}\n\n"
                f"The target product is {product_name}. Remove containers, pots, packaging, hands, "
                "tables, tools, clutter, and every other non-target object. Do not retain or "
                f"recreate anything except the target product.{focus_instruction}"
                f"{repair_instruction}"
            )
        elif logical_task == LogicalTask.SCENE_GENERATION:
            if scene_plan is None:
                raise ProviderResponseError("Scene generation requires a product-specific plan")
            payload["prompt"] = (
                f"{load_prompt('scene_generation/v4').strip()}\n\n"
                "Product-specific art direction (mandatory):\n"
                f"{json.dumps(scene_plan, ensure_ascii=False, default=str)}\n\n"
                f"The supplied identity reference is the already isolated {product_name}. "
                "Use it as the only product in the final image. Preserve its exact shape, "
                "proportions, colors, materials, markings, controls, and logo."
            )
    prompt_version = {
        LogicalTask.COPY_GENERATION: "copy_generation/v1",
        LogicalTask.WHITE_BACKGROUND_EDIT: "white_background/v2",
        LogicalTask.SCENE_GENERATION: "scene_generation/v4",
        LogicalTask.THREE_D_PREVIEW: "three_d_preview/v1",
        LogicalTask.THREE_D_HIGH_QUALITY: "three_d_high_quality/v1",
    }[logical_task]
    return ModelRequest(
        logical_task=logical_task,
        quality_mode=quality,
        payload=payload,
        prompt_version=prompt_version,
        organization_id=str(job.organization_id),
        trace_id=str(job.id),
    )


def _compact_scene_text(value: str, max_length: int) -> str:
    compact = " ".join(value.split())
    if len(compact) <= max_length:
        return compact
    clipped = compact[: max_length + 1]
    boundary = clipped.rfind(" ", 0, max_length + 1)
    clipped = clipped[:boundary] if boundary >= round(max_length * 0.75) else clipped[:max_length]
    return clipped.rstrip(" ,;:-")


def _repair_scene_plan(
    candidate: dict[str, Any], schema: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    properties = schema.get("properties", {})
    repaired: dict[str, Any] = {}
    changes: list[dict[str, Any]] = []
    for key, field_schema in properties.items():
        if key not in candidate:
            continue
        value = candidate[key]
        if field_schema.get("type") == "string" and isinstance(value, str):
            normalized = _compact_scene_text(value, int(field_schema.get("maxLength", len(value))))
            repaired[key] = normalized
            if normalized != value:
                changes.append(
                    {
                        "path": key,
                        "operation": "compact_and_clip",
                        "before_length": len(value),
                        "after_length": len(normalized),
                    }
                )
            continue
        if field_schema.get("type") == "array" and isinstance(value, list):
            item_schema = field_schema.get("items", {})
            max_items = int(field_schema.get("maxItems", len(value)))
            max_item_length = int(item_schema.get("maxLength", 10_000))
            normalized_items = []
            for item in value:
                if not isinstance(item, str):
                    normalized_items.append(item)
                    continue
                normalized = _compact_scene_text(item, max_item_length)
                if normalized not in normalized_items:
                    normalized_items.append(normalized)
            normalized_items = normalized_items[:max_items]
            repaired[key] = normalized_items
            if normalized_items != value:
                changes.append(
                    {
                        "path": key,
                        "operation": "normalize_deduplicate_and_clip",
                        "before_items": len(value),
                        "after_items": len(normalized_items),
                    }
                )
            continue
        repaired[key] = value
    return repaired, changes


def _scene_plan_diagnostics(candidate: Any, schema: dict[str, Any]) -> list[dict[str, Any]]:
    diagnostics = []
    for error in Draft202012Validator(schema).iter_errors(candidate):
        actual_length = (
            len(error.instance) if isinstance(error.instance, (str, list, dict)) else None
        )
        diagnostics.append(
            {
                "path": "/".join(str(item) for item in error.absolute_path) or "$",
                "validator": error.validator,
                "expected": error.validator_value,
                "actual_length": actual_length,
            }
        )
    return diagnostics


def _plan_scene(job: GenerationJob, product: Product) -> dict[str, Any]:
    quality = QualityMode.QUALITY if product.capture_profile == "QUALITY" else QualityMode.FAST
    schema = load_response_schema("scene-plan")
    gateway = build_model_gateway()
    validation_feedback: list[dict[str, Any]] = []
    for attempt in range(1, SCENE_PLAN_MAX_ATTEMPTS + 1):
        payload = _product_payload(product)
        payload["media"] = _image_inputs(product, LogicalTask.SCENE_GENERATION)
        if validation_feedback:
            payload["validation_feedback"] = validation_feedback
        request = ModelRequest(
            logical_task=LogicalTask.SCENE_PLANNING,
            quality_mode=quality,
            payload=payload,
            prompt_version="scene_planning/v1",
            organization_id=str(job.organization_id),
            trace_id=str(job.id),
            response_schema=schema,
            metadata={"scene_plan_attempt": attempt},
        )
        response = async_to_sync(gateway.invoke)(request)
        model_run = _record_run(job, request, response)
        if isinstance(response.parsed, dict):
            repaired, repairs = _repair_scene_plan(response.parsed, schema)
            validation_feedback = _scene_plan_diagnostics(repaired, schema)
            model_run.request_metadata = {
                **model_run.request_metadata,
                "scene_plan_repairs": repairs,
                "repaired_schema_valid": not validation_feedback,
                "validation_errors": validation_feedback,
            }
            model_run.save(update_fields=["request_metadata", "updated_at"])
            if not validation_feedback:
                return repaired
        else:
            validation_feedback = [
                {
                    "path": "$",
                    "validator": "type",
                    "expected": "object",
                    "actual_length": None,
                }
            ]
    raise ScenePlanValidationError(validation_feedback)


def _mock_svg(product: Product, kind: str) -> bytes:
    title = html.escape(str((product.name or {}).get("value") or "Product"))
    subtitle = "White background preview" if kind == "white_background_edit" else "Scene preview"
    background = "#ffffff" if kind == "white_background_edit" else "#dceee9"
    if kind == "white_background_edit":
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="1600" '
            'viewBox="0 0 1600 1600">'
            '<rect width="1600" height="1600" fill="#ffffff"/>'
            '<ellipse cx="800" cy="1190" rx="500" ry="65" fill="#d8dfdf" opacity=".55"/>'
            '<rect x="160" y="475" width="1280" height="650" rx="60" fill="#173a3a"/>'
            '<circle cx="800" cy="800" r="190" fill="#d7f06b" opacity=".82"/>'
            '<text x="800" y="735" text-anchor="middle" font-family="sans-serif" '
            f'font-size="58" fill="#163333">{title}</text>'
            '<text x="800" y="815" text-anchor="middle" font-family="sans-serif" '
            f'font-size="34" fill="#50706d">{subtitle}</text>'
            "</svg>"
        ).encode()
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="960" viewBox="0 0 1280 960">'
        f'<rect width="1280" height="960" fill="{background}"/>'
        '<rect x="340" y="260" width="600" height="390" rx="42" fill="#173a3a"/>'
        '<circle cx="640" cy="455" r="115" fill="#d7f06b" opacity=".82"/>'
        '<text x="640" y="760" text-anchor="middle" font-family="sans-serif" '
        f'font-size="44" fill="#163333">{title}</text>'
        '<text x="640" y="812" text-anchor="middle" font-family="sans-serif" '
        f'font-size="24" fill="#50706d">{subtitle}</text>'
        "</svg>"
    ).encode()


def _mock_glb() -> bytes:
    json_chunk = b'{"asset":{"version":"2.0","generator":"showra-mock"}}'
    json_chunk += b" " * ((4 - len(json_chunk) % 4) % 4)
    total_length = 12 + 8 + len(json_chunk)
    return (
        struct.pack("<4sII", b"glTF", 2, total_length)
        + struct.pack("<II", len(json_chunk), 0x4E4F534A)
        + json_chunk
    )


def _download_image(url: str) -> tuple[bytes, str]:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not (
            parsed.hostname.endswith(".aliyuncs.com") or parsed.hostname.endswith(".alicdn.com")
        )
    ):
        raise ProviderResponseError("Generated image URL is not from an allowed host")
    with httpx.Client(follow_redirects=True, trust_env=False, timeout=60) as client:
        response = client.get(url)
        response.raise_for_status()
    if len(response.content) > settings.SHOWRA_MAX_UPLOAD_BYTES:
        raise ProviderResponseError("Generated image exceeds the storage limit")
    mime_type = response.headers.get("content-type", "image/png").split(";", 1)[0]
    if mime_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise ProviderResponseError("Generated file is not a supported image")
    return response.content, mime_type


def _download_3d(url: str) -> bytes:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    allowed_hosts = [item.lower() for item in settings.TRIPO_ALLOWED_DOWNLOAD_HOSTS]
    allowed = any(hostname == item or hostname.endswith(f".{item}") for item in allowed_hosts)
    if parsed.scheme != "https" or not allowed or parsed.username or parsed.password:
        raise ProviderResponseError("3D model URL is not from an allowed HTTPS host")
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=120) as client:
        response = client.get(url)
        response.raise_for_status()
    content = response.content
    if len(content) < 20 or len(content) > settings.SHOWRA_MAX_UPLOAD_BYTES:
        raise ProviderResponseError("Generated 3D model size is invalid")
    magic, version, declared_length = struct.unpack("<4sII", content[:12])
    if magic != b"glTF" or version != 2 or declared_length != len(content):
        raise ProviderResponseError("Generated 3D file is not a valid GLB")
    return content


def _validate_3d_content(content: bytes) -> bytes:
    if len(content) < 20 or len(content) > settings.SHOWRA_MAX_UPLOAD_BYTES:
        raise ProviderResponseError("Generated 3D model size is invalid")
    magic, version, declared_length = struct.unpack("<4sII", content[:12])
    if magic != b"glTF" or version != 2 or declared_length != len(content):
        raise ProviderResponseError("Generated 3D file is not a valid GLB")
    return content


def _persist_result(
    job: GenerationJob,
    product: Product,
    request: ModelRequest,
    response: ModelResponse,
    model_run: ModelRun,
    fixture_content: bytes | None = None,
) -> dict:
    if job.logical_task == LogicalTask.COPY_GENERATION.value:
        parsed = response.parsed if isinstance(response.parsed, dict) else {}
        points = parsed.get("selling_points")
        if not isinstance(points, list):
            points = []
        localization, _ = ProductLocalization.objects.update_or_create(
            organization=job.organization,
            product=product,
            language=job.input_payload.get("target_language", "en"),
            defaults={
                "name": str(parsed.get("name") or (product.name or {}).get("value") or ""),
                "description": str(parsed.get("description") or ""),
                "selling_points": [str(item) for item in points[:5]],
                "status": "DRAFT",
                "generation_status": "NEEDS_REVIEW",
                "generation_error_code": "",
                "generation_failed_at": None,
                "terminology_sources": parsed.get("terminology_sources", {}),
                "reviewed_by": None,
                "reviewed_at": None,
                "published_by": None,
                "published_at": None,
            },
        )
        channel_publication = apps.get_model("showra_channels", "ChannelPublication")
        channel_item = apps.get_model("showra_channels", "ChannelPublicationItem")
        publication_ids = list(
            channel_item.objects.filter(
                product=product,
                language=localization.language,
                publication__organization=job.organization,
            ).values_list("publication_id", flat=True)
        )
        channel_publication.objects.filter(id__in=publication_ids).exclude(
            status__in=["UNPUBLISHED", "DRAFT"]
        ).update(status="OUTDATED")
        channel_item.objects.filter(
            publication_id__in=publication_ids,
            product=product,
            language=localization.language,
        ).exclude(status="UNPUBLISHED").update(status="OUTDATED")
        return {"product_id": str(product.id), "localization_id": str(localization.id)}

    if job.logical_task in {
        LogicalTask.THREE_D_PREVIEW.value,
        LogicalTask.THREE_D_HIGH_QUALITY.value,
    }:
        if response.provider == "fixture_3d":
            content = _validate_3d_content(fixture_content or b"")
        elif response.provider == "mock":
            content = _mock_glb()
        else:
            parsed = response.parsed if isinstance(response.parsed, dict) else {}
            model_url = parsed.get("model_url")
            if not model_url:
                raise ProviderResponseError("3D provider returned no model URL")
            content = _download_3d(str(model_url))
        storage_key = f"org/{job.organization_id}/products/{product.id}/generated/{job.id}.glb"
        _save_private(storage_key, BytesIO(content), "model/gltf-binary")
        asset_type = (
            AssetType.THREE_D_HIGH_QUALITY
            if job.logical_task == LogicalTask.THREE_D_HIGH_QUALITY.value
            else AssetType.THREE_D_PREVIEW
        )
        asset = Asset.objects.create(
            organization=job.organization,
            product=product,
            type=asset_type,
            source_asset_ids=[str(item["id"]) for item in request.payload.get("media", [])],
            generated=True,
            model_run_id=model_run.id,
            quality_level=(
                "QUALITY"
                if job.logical_task == LogicalTask.THREE_D_HIGH_QUALITY.value
                else "STANDARD"
            ),
            qa_status="NEEDS_REVIEW",
            mime_type="model/gltf-binary",
            storage_key=storage_key,
            public_visibility="PRIVATE",
            review_metadata={
                "automatic": {
                    "glb_valid": True,
                    "bounded": True,
                    "product_match": bool(
                        (response.parsed or {}).get("product_match", True)
                        if isinstance(response.parsed, dict)
                        else True
                    ),
                },
                "human": {},
                "all_passed": False,
            },
        )
        return {"product_id": str(product.id), "asset_id": str(asset.id)}

    if response.provider == "mock":
        content = _mock_svg(product, job.logical_task)
        mime_type = "image/svg+xml"
        extension = "svg"
    else:
        parsed = response.parsed if isinstance(response.parsed, dict) else {}
        urls = parsed.get("image_urls")
        if not isinstance(urls, list) or not urls:
            raise ProviderResponseError("Image provider returned no result URL")
        content, mime_type = _download_image(str(urls[0]))
        extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[mime_type]
    width = None
    height = None
    review_metadata = {}
    framing_applied = None
    if job.logical_task == LogicalTask.WHITE_BACKGROUND_EDIT.value:
        raw_storage_key = (
            f"org/{job.organization_id}/products/{product.id}/generated/raw/{job.id}.{extension}"
        )
        _save_private(raw_storage_key, BytesIO(content), mime_type)
        if mime_type in {"image/png", "image/jpeg", "image/webp"}:
            normalized = normalize_white_background(content)
            content = normalized.content
            mime_type = "image/png"
            extension = "png"
            width = normalized.width
            height = normalized.height
            framing = {
                **normalized.framing,
                "raw_storage_key": raw_storage_key,
            }
            framing_applied = normalized.applied
        else:
            width = 1600
            height = 1600
            framing = {
                "normalization_version": WHITE_BACKGROUND_NORMALIZATION_VERSION,
                "applied": True,
                "fallback_reason": "",
                "provider_size": [1600, 1600],
                "output_size": [1600, 1600],
                "subject_long_side_ratio": 0.8,
                "raw_storage_key": raw_storage_key,
                "fixture": True,
            }
            framing_applied = True
        review_metadata = {"automatic": {"framing": framing}}
    storage_key = f"org/{job.organization_id}/products/{product.id}/generated/{job.id}.{extension}"
    _save_private(storage_key, BytesIO(content), mime_type)
    asset_type = (
        AssetType.WHITE_BACKGROUND
        if job.logical_task == LogicalTask.WHITE_BACKGROUND_EDIT.value
        else AssetType.SCENE_IMAGE
    )
    asset = Asset.objects.create(
        organization=job.organization,
        product=product,
        type=asset_type,
        source_asset_ids=[str(item["id"]) for item in request.payload.get("media", [])],
        generated=True,
        model_run_id=model_run.id,
        quality_level="QUALITY" if product.capture_profile == "QUALITY" else "STANDARD",
        qa_status="NEEDS_REVIEW",
        width=width,
        height=height,
        mime_type=mime_type,
        storage_key=storage_key,
        public_visibility="PRIVATE",
        review_metadata=review_metadata,
    )
    output = {"product_id": str(product.id), "asset_id": str(asset.id)}
    if framing_applied is not None:
        output["framing_applied"] = framing_applied
    if framing_applied is False:
        output["framing_failure_reason"] = (
            review_metadata.get("automatic", {})
            .get("framing", {})
            .get("fallback_reason", "unknown")
        )
    return output


def _enqueue_scene_after_white_background(
    white_job: GenerationJob,
    product: Product,
    actor,
) -> None:
    if product.capture_profile != "FAST":
        return
    if white_job.input_payload.get("trigger") not in {
        "fast_intake",
        "subject_isolation_repair",
    }:
        return
    output = white_job.output_payload if isinstance(white_job.output_payload, dict) else {}
    if output.get("framing_applied") is not True:
        if white_job.input_payload.get("trigger") == "fast_intake":
            repair_job, created = GenerationJob.objects.get_or_create(
                organization=product.organization,
                logical_task=LogicalTask.WHITE_BACKGROUND_EDIT.value,
                idempotency_key=f"white-framing-repair-{white_job.id}",
                defaults={
                    "input_payload": {
                        "product_id": str(product.id),
                        "actor_id": actor.pk if actor else None,
                        "trigger": "subject_isolation_repair",
                        "source_job_id": str(white_job.id),
                        "failure_reason": output.get("framing_failure_reason", "unknown"),
                    }
                },
            )
            if created:
                try:
                    process_product_generation.delay(str(repair_job.id))
                except Exception as error:
                    repair_job.status = GenerationJobStatus.FAILED_RETRYABLE
                    repair_job.last_error_code = str(getattr(error, "code", type(error).__name__))[
                        :80
                    ]
                    repair_job.save(update_fields=["status", "last_error_code", "updated_at"])
            return
        Notification.objects.create(
            organization=product.organization,
            type="PRODUCT_ATTENTION_REQUIRED",
            title="白底图主体隔离需要审核",
            message=("自动隔离修复后仍无法确认产品完整边界，场景图生成已安全停止。"),
            entity_type="Product",
            entity_id=product.id,
            action_url=f"/products/{product.id}",
        )
        return

    scene_job, created = GenerationJob.objects.get_or_create(
        organization=product.organization,
        logical_task=LogicalTask.SCENE_GENERATION.value,
        idempotency_key=f"white-success-{white_job.id}-scene_generation",
        defaults={
            "input_payload": {
                "product_id": str(product.id),
                "actor_id": actor.pk if actor else None,
                "trigger": "white_background_succeeded",
                "source_job_id": str(white_job.id),
            }
        },
    )
    if not created:
        return
    try:
        process_product_generation.delay(str(scene_job.id))
    except Exception as error:
        scene_job.status = GenerationJobStatus.FAILED_RETRYABLE
        scene_job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        scene_job.save(update_fields=["status", "last_error_code", "updated_at"])


@shared_task
def process_product_generation(job_id: str) -> str:
    job = GenerationJob.objects.select_related("organization").get(id=job_id)
    if job.status != GenerationJobStatus.QUEUED:
        return str(job.id)
    job.status = GenerationJobStatus.RUNNING
    job.attempt += 1
    job.progress = 10
    job.progress_message = "正在准备生成输入"
    job.failure_type = ""
    job.retryable = False
    job.save(
        update_fields=[
            "status",
            "attempt",
            "progress",
            "progress_message",
            "failure_type",
            "retryable",
            "updated_at",
        ]
    )
    actor = User.objects.filter(pk=job.input_payload.get("actor_id")).first()
    try:
        product = (
            Product.objects.select_related("organization")
            .prefetch_related("attributes", "assets")
            .get(id=job.input_payload["product_id"], organization=job.organization)
        )
        scene_plan = (
            _plan_scene(job, product)
            if job.logical_task == LogicalTask.SCENE_GENERATION.value
            else None
        )
        request = _request_for(job, product, scene_plan=scene_plan)
        fixture_content = None
        if (
            job.logical_task == LogicalTask.COPY_GENERATION.value
            and job.input_payload.get("provider_key") == "fixture_translation"
        ):
            request.metadata["fixture_behavior"] = job.input_payload.get(
                "fixture_behavior", "success"
            )
            request.metadata["fixture_glossary"] = job.input_payload.get("glossary", {})
            response = FixtureTranslationProvider.invoke(request)
        elif (
            job.logical_task
            in {LogicalTask.THREE_D_PREVIEW.value, LogicalTask.THREE_D_HIGH_QUALITY.value}
            and job.input_payload.get("provider_key") == "fixture_3d"
        ):
            job.progress = 35
            job.progress_message = "Fixture3D 正在生成模型"
            job.save(update_fields=["progress", "progress_message", "updated_at"])
            response, fixture_content = Fixture3DProvider.invoke(
                request, scenario=job.input_payload.get("fixture_scenario", "success")
            )
            job.provider_task_id = str((response.parsed or {}).get("provider_task_id", ""))
            job.progress = 75
            job.progress_message = "正在校验 GLB"
            job.save(
                update_fields=[
                    "provider_task_id",
                    "progress",
                    "progress_message",
                    "updated_at",
                ]
            )
        else:
            response = async_to_sync(build_model_gateway().invoke)(request)
        if job.logical_task in {
            LogicalTask.THREE_D_PREVIEW.value,
            LogicalTask.THREE_D_HIGH_QUALITY.value,
        }:
            parsed_response = response.parsed if isinstance(response.parsed, dict) else {}
            job.provider_task_id = str(
                parsed_response.get("provider_task_id") or parsed_response.get("task_id") or ""
            )
            job.progress = 75
            job.progress_message = "正在校验 GLB"
            job.save(
                update_fields=[
                    "provider_task_id",
                    "progress",
                    "progress_message",
                    "updated_at",
                ]
            )
        run = _record_run(job, request, response)
        output = _persist_result(
            job, product, request, response, run, fixture_content=fixture_content
        )
        job.status = GenerationJobStatus.SUCCEEDED
        job.output_payload = output
        job.last_error_code = ""
        job.progress = 100
        job.progress_message = "生成完成，等待人工质检"
        job.failure_type = ""
        job.retryable = False
        job.save(
            update_fields=[
                "status",
                "output_payload",
                "last_error_code",
                "progress",
                "progress_message",
                "failure_type",
                "retryable",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=job.organization,
            actor=actor,
            action="product.asset_generated",
            entity_type="Product",
            entity_id=product.id,
            after={"logical_task": job.logical_task, **output},
            trace_id=str(job.id),
        )
        Notification.objects.create(
            organization=job.organization,
            type="GENERATION_COMPLETED",
            title="产品生成任务已完成",
            message="生成结果已保存，可在产品详情中查看或重新生成。",
            entity_type="Product",
            entity_id=product.id,
            action_url=f"/products/{product.id}",
        )
        if job.logical_task == LogicalTask.WHITE_BACKGROUND_EDIT.value:
            _enqueue_scene_after_white_background(job, product, actor)
    except Exception as error:
        retryable = isinstance(error, ModelProviderError) and error.retryable
        diagnostics = getattr(error, "diagnostics", None)
        job.status = (
            GenerationJobStatus.FAILED_RETRYABLE
            if retryable and job.attempt < job.max_attempts
            else GenerationJobStatus.FAILED_FINAL
        )
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.failure_type = job.last_error_code
        job.retryable = retryable
        if isinstance(diagnostics, list):
            job.output_payload = {"validation_errors": diagnostics}
        job.progress_message = (
            "场景规划格式校验失败，请根据字段诊断重试"
            if job.last_error_code == ScenePlanValidationError.code
            else "生成失败，请检查失败类型后重试"
        )
        job.save(
            update_fields=[
                "status",
                "output_payload",
                "last_error_code",
                "failure_type",
                "retryable",
                "progress_message",
                "updated_at",
            ]
        )
        if (
            job.logical_task == LogicalTask.COPY_GENERATION.value
            and job.input_payload.get("target_language")
            and job.input_payload.get("product_id")
        ):
            localization, _ = ProductLocalization.objects.get_or_create(
                organization=job.organization,
                product_id=job.input_payload["product_id"],
                language=job.input_payload["target_language"],
            )
            localization.generation_status = "FAILED"
            localization.generation_error_code = job.last_error_code
            localization.generation_failed_at = timezone.now()
            localization.save(
                update_fields=[
                    "generation_status",
                    "generation_error_code",
                    "generation_failed_at",
                    "updated_at",
                ]
            )
        Notification.objects.create(
            organization=job.organization,
            type="PROCESSING_FAILED",
            title="产品生成任务失败",
            message=f"生成任务 {job.id} 失败，可在任务中心查看并重试。",
            entity_type="GenerationJob",
            entity_id=job.id,
            action_url="/jobs",
        )
    return str(job.id)


def _backfill_image_inputs(product: Product) -> list[dict[str, Any]]:
    inputs = []
    evidences = {
        str(item.source_asset_id): item for item in product.evidences.exclude(source_asset_id=None)
    }
    assets = product.assets.filter(type=AssetType.ORIGINAL_IMAGE, generated=False).order_by(
        "created_at"
    )[:3]
    for asset in assets:
        path = resolve_private_path(asset.storage_key)
        if not path.is_file():
            continue
        source_id = next(iter(asset.source_asset_ids or []), None)
        evidence = evidences.get(str(source_id))
        if evidence is None:
            continue
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        inputs.append(
            {
                "id": str(evidence.id),
                "data_url": f"data:{asset.mime_type};base64,{encoded}",
            }
        )
    return inputs


def _attribute_context(product: Product, *, sku: str | None = None) -> dict[str, Any]:
    return {
        "id": str(product.id),
        "sku": sku,
        "name": (product.name or {}).get("value"),
        "model_number": (product.model_number or {}).get("value"),
        "description": (product.description or {}).get("value"),
        "existing_attributes": {
            item.key: {"value": item.value, "unit": item.unit}
            for item in product.attributes.all()
            if item.value_status == AttributeValueStatus.PRESENT
        },
    }


def _target_payload(bindings) -> list[dict[str, Any]]:
    return [
        {
            "id": str(binding.attribute_definition_id),
            "key": binding.attribute_definition.key,
            "display_name": binding.attribute_definition.display_name,
            "data_type": binding.attribute_definition.data_type,
            "canonical_unit": binding.attribute_definition.canonical_unit,
            "enum_options": binding.attribute_definition.enum_options,
            "scope": binding.attribute_definition.scope,
        }
        for binding in bindings
    ]


def _invoke_attribute_backfill(
    *,
    job: GenerationJob,
    product: Product,
    targets: list[dict[str, Any]],
    sku: str | None = None,
    media: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    evidence = [
        {"id": str(item.id), "type": item.type, "text": item.raw_text}
        for item in product.evidences.all()
        if item.raw_text
    ]
    context = {
        "product": _attribute_context(product, sku=sku),
        "target_attributes": targets,
        "evidence": evidence,
    }
    payload: dict[str, Any] = {
        **context,
        "text": json.dumps(context, ensure_ascii=False, default=str),
    }
    if media:
        payload["media"] = media
    quality = QualityMode.QUALITY if product.capture_profile == "QUALITY" else QualityMode.FAST
    request = ModelRequest(
        logical_task=LogicalTask.ATTRIBUTE_BACKFILL,
        quality_mode=quality,
        payload=payload,
        prompt_version="attribute_backfill/v1",
        organization_id=str(job.organization_id),
        trace_id=str(job.id),
        response_schema=load_response_schema("attribute-backfill"),
    )
    response = async_to_sync(build_model_gateway().invoke)(request)
    _record_run(job, request, response)
    if not response.schema_valid or not isinstance(response.parsed, dict):
        raise ProviderResponseError("Attribute backfill returned an invalid response")
    results = response.parsed.get("results")
    if not isinstance(results, list):
        raise ProviderResponseError("Attribute backfill result list is missing")
    expected_ids = {str(item["id"]) for item in targets}
    evidence_ids = {str(item["id"]) for item in evidence}
    if media:
        evidence_ids.update(str(item["id"]) for item in media)
    indexed: dict[str, dict[str, Any]] = {}
    for result in results:
        definition_id = str(result.get("attribute_definition_id"))
        refs = {str(item) for item in result.get("evidence_refs", [])}
        if definition_id not in expected_ids or definition_id in indexed:
            raise ProviderResponseError("Attribute backfill referenced an unexpected definition")
        if not refs.issubset(evidence_ids):
            raise ProviderResponseError("Attribute backfill referenced unknown evidence")
        indexed[definition_id] = result
    if set(indexed) != expected_ids:
        raise ProviderResponseError("Attribute backfill did not return every target definition")
    return indexed


def _backfill_results_with_visual_fallback(
    *,
    job: GenerationJob,
    product: Product,
    targets: list[dict[str, Any]],
    sku: str | None = None,
) -> dict[str, dict[str, Any]]:
    results = _invoke_attribute_backfill(
        job=job,
        product=product,
        targets=targets,
        sku=sku,
    )
    missing_targets = [
        target for target in targets if results[str(target["id"])]["status"] == "MISSING"
    ]
    media = _backfill_image_inputs(product)
    if missing_targets and media:
        visual = _invoke_attribute_backfill(
            job=job,
            product=product,
            targets=missing_targets,
            sku=sku,
            media=media,
        )
        for definition_id, result in visual.items():
            if result["status"] != "MISSING":
                results[definition_id] = result
    return results


def _value_status(model_status: str) -> str:
    return {
        "FOUND": AttributeValueStatus.PRESENT,
        "MISSING": AttributeValueStatus.MISSING,
        "NOT_APPLICABLE": AttributeValueStatus.NOT_APPLICABLE,
    }[model_status]


def _persist_product_backfill(product: Product, bindings, results) -> None:
    for binding in bindings:
        definition = binding.attribute_definition
        result = results[str(definition.id)]
        status = _value_status(result["status"])
        ProductAttribute.objects.update_or_create(
            organization=product.organization,
            product=product,
            attribute_definition=definition,
            defaults={
                "key": definition.key,
                "display_name": definition.display_name,
                "value": result["value"] if status == AttributeValueStatus.PRESENT else None,
                "unit": str(result.get("unit") or definition.canonical_unit or "")[:32],
                "source_type": (
                    SourceType.OBSERVED if result.get("evidence_refs") else SourceType.INFERRED
                ),
                "evidence_ids": result.get("evidence_refs", []),
                "confidence": Decimal(str(result.get("confidence", 0))),
                "confirmation_status": ConfirmationStatus.UNCONFIRMED,
                "visibility": "PRIVATE",
                "value_status": status,
            },
        )


def _persist_variant_backfill(variant, bindings, results) -> None:
    for binding in bindings:
        definition = binding.attribute_definition
        result = results[str(definition.id)]
        status = _value_status(result["status"])
        VariantAttributeValue.objects.update_or_create(
            organization=variant.organization,
            variant=variant,
            attribute_definition=definition,
            defaults={
                "value": result["value"] if status == AttributeValueStatus.PRESENT else None,
                "unit": str(result.get("unit") or definition.canonical_unit or "")[:32],
                "value_status": status,
                "source_type": (
                    SourceType.OBSERVED if result.get("evidence_refs") else SourceType.INFERRED
                ),
                "evidence_ids": result.get("evidence_refs", []),
                "confidence": Decimal(str(result.get("confidence", 0))),
            },
        )


@shared_task
def process_category_schema_backfill(job_id: str) -> str:
    job = GenerationJob.objects.select_related("organization").get(id=job_id)
    if job.status != GenerationJobStatus.QUEUED:
        return str(job.id)
    job.status = GenerationJobStatus.RUNNING
    job.attempt += 1
    job.save(update_fields=["status", "attempt", "updated_at"])
    try:
        category = Category.objects.get(
            id=job.input_payload["category_id"], organization=job.organization
        )
        affected_ids = descendant_category_ids(category)
        products = Product.objects.filter(
            organization=job.organization,
            category_id__in=affected_ids,
        ).select_related("category")
        child_ids = []
        queued = 0
        for product in products.iterator():
            target_version = product.category.schema_version
            state, _ = ProductSchemaState.objects.get_or_create(
                organization=product.organization,
                product=product,
                defaults={"category": product.category},
            )
            state.category = product.category
            state.target_schema_version = target_version
            state.status = SchemaAdaptationStatus.QUEUED
            state.last_error_code = ""
            state.save(
                update_fields=[
                    "category",
                    "target_schema_version",
                    "status",
                    "last_error_code",
                    "updated_at",
                ]
            )
            child, created = GenerationJob.objects.get_or_create(
                organization=job.organization,
                logical_task=LogicalTask.ATTRIBUTE_BACKFILL.value,
                idempotency_key=f"product:{product.id}:schema:{target_version}",
                defaults={
                    "input_payload": {
                        "product_id": str(product.id),
                        "category_id": str(product.category_id),
                        "schema_version": target_version,
                        "actor_id": job.input_payload.get("actor_id"),
                        "parent_job_id": str(job.id),
                    }
                },
            )
            child_ids.append(str(child.id))
            if created or child.status == GenerationJobStatus.QUEUED:
                process_attribute_backfill.delay(str(child.id))
                queued += 1
        job.status = GenerationJobStatus.SUCCEEDED
        job.output_payload = {
            "category_id": str(category.id),
            "affected_product_count": products.count(),
            "queued_product_count": queued,
            "child_job_ids": child_ids,
        }
        job.last_error_code = ""
        job.save(update_fields=["status", "output_payload", "last_error_code", "updated_at"])
    except Exception as error:
        job.status = GenerationJobStatus.FAILED_FINAL
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.save(update_fields=["status", "last_error_code", "updated_at"])
    return str(job.id)


@shared_task
def process_attribute_backfill(job_id: str) -> str:
    job = GenerationJob.objects.select_related("organization").get(id=job_id)
    if job.status != GenerationJobStatus.QUEUED:
        return str(job.id)
    job.status = GenerationJobStatus.RUNNING
    job.attempt += 1
    job.save(update_fields=["status", "attempt", "updated_at"])
    actor = User.objects.filter(pk=job.input_payload.get("actor_id")).first()
    state = None
    try:
        product = (
            Product.objects.select_related("organization", "category")
            .prefetch_related(
                "attributes",
                "evidences",
                "assets",
                "variants__attribute_values",
            )
            .get(id=job.input_payload["product_id"], organization=job.organization)
        )
        if product.category_id is None:
            raise ProviderResponseError("Product has no category schema to backfill")
        requested_version = int(job.input_payload["schema_version"])
        state, _ = ProductSchemaState.objects.get_or_create(
            organization=product.organization,
            product=product,
            defaults={"category": product.category},
        )
        if requested_version < product.category.schema_version:
            job.status = GenerationJobStatus.SUCCEEDED
            job.output_payload = {"product_id": str(product.id), "superseded": True}
            job.save(update_fields=["status", "output_payload", "updated_at"])
            return str(job.id)
        state.status = SchemaAdaptationStatus.PROCESSING
        state.target_schema_version = requested_version
        state.last_error_code = ""
        state.save(
            update_fields=["status", "target_schema_version", "last_error_code", "updated_at"]
        )

        bindings = effective_category_bindings(product.category)
        product_bindings = [
            item
            for item in bindings
            if item.attribute_definition.scope == AttributeScope.PRODUCT
            and not product.attributes.filter(
                attribute_definition=item.attribute_definition,
                value_status=AttributeValueStatus.PRESENT,
            ).exists()
        ]
        variant_bindings = [
            item for item in bindings if item.attribute_definition.scope == AttributeScope.VARIANT
        ]
        calls = 0
        if product_bindings:
            targets = _target_payload(product_bindings)
            results = _backfill_results_with_visual_fallback(
                job=job,
                product=product,
                targets=targets,
            )
            calls += 1
            _persist_product_backfill(product, product_bindings, results)
        variant_count = 0
        for variant in product.variants.all():
            missing_bindings = [
                item
                for item in variant_bindings
                if not variant.attribute_values.filter(
                    attribute_definition=item.attribute_definition,
                    value_status=AttributeValueStatus.PRESENT,
                ).exists()
            ]
            if not missing_bindings:
                continue
            targets = _target_payload(missing_bindings)
            results = _backfill_results_with_visual_fallback(
                job=job,
                product=product,
                targets=targets,
                sku=variant.sku,
            )
            calls += 1
            variant_count += 1
            _persist_variant_backfill(variant, missing_bindings, results)

        state.applied_schema_version = requested_version
        state.target_schema_version = product.category.schema_version
        state.status = (
            SchemaAdaptationStatus.CURRENT
            if requested_version == product.category.schema_version
            else SchemaAdaptationStatus.QUEUED
        )
        state.last_enriched_at = timezone.now()
        state.last_error_code = ""
        state.save(
            update_fields=[
                "applied_schema_version",
                "target_schema_version",
                "status",
                "last_enriched_at",
                "last_error_code",
                "updated_at",
            ]
        )
        job.status = GenerationJobStatus.SUCCEEDED
        job.output_payload = {
            "product_id": str(product.id),
            "schema_version": requested_version,
            "product_attribute_count": len(product_bindings),
            "variant_count": variant_count,
            "model_call_groups": calls,
        }
        job.last_error_code = ""
        job.save(update_fields=["status", "output_payload", "last_error_code", "updated_at"])
        AuditLog.objects.create(
            organization=product.organization,
            actor=actor,
            action="product.schema_adapted",
            entity_type="Product",
            entity_id=product.id,
            after=job.output_payload,
            trace_id=str(job.id),
        )
    except Exception as error:
        retryable = isinstance(error, ModelProviderError) and error.retryable
        job.status = (
            GenerationJobStatus.FAILED_RETRYABLE
            if retryable and job.attempt < job.max_attempts
            else GenerationJobStatus.FAILED_FINAL
        )
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.save(update_fields=["status", "last_error_code", "updated_at"])
        if state is not None:
            state.status = SchemaAdaptationStatus.FAILED
            state.last_error_code = job.last_error_code
            state.save(update_fields=["status", "last_error_code", "updated_at"])
    return str(job.id)


def _classification_category_payload(category: Category) -> dict[str, str]:
    return {
        "id": str(category.id),
        "key": category.key,
        "path": "/".join(item.display_name for item in category_lineage(category)),
    }


@shared_task
def process_product_classification(job_id: str) -> str:
    job = GenerationJob.objects.select_related("organization").get(id=job_id)
    if job.status != GenerationJobStatus.QUEUED:
        return str(job.id)
    job.status = GenerationJobStatus.RUNNING
    job.attempt += 1
    job.save(update_fields=["status", "attempt", "updated_at"])
    actor = User.objects.filter(pk=job.input_payload.get("actor_id")).first()
    try:
        product = (
            Product.objects.select_related("organization", "category")
            .prefetch_related("attributes", "evidences")
            .get(id=job.input_payload["product_id"], organization=job.organization)
        )
        categories = list(
            Category.objects.filter(organization=job.organization, status="ACTIVE")
            .select_related("parent__parent__parent")
            .order_by("display_name")[:50]
        )
        if not categories:
            job.status = GenerationJobStatus.SUCCEEDED
            job.output_payload = {"product_id": str(product.id), "category_id": None}
            job.save(update_fields=["status", "output_payload", "updated_at"])
            return str(job.id)
        context = {
            "product": {
                "id": str(product.id),
                "name": (product.name or {}).get("value"),
                "model_number": (product.model_number or {}).get("value"),
                "current_category_id": (str(product.category_id) if product.category_id else None),
                "attributes": [
                    {
                        "key": item.key,
                        "display_name": item.display_name,
                        "value": item.value,
                        "unit": item.unit,
                    }
                    for item in product.attributes.all()
                    if item.value_status == AttributeValueStatus.PRESENT
                ],
            },
            "evidence": [
                {"id": str(item.id), "type": item.type, "text": item.raw_text}
                for item in product.evidences.all()
                if item.raw_text
            ],
            "allowed_categories": [_classification_category_payload(item) for item in categories],
        }
        quality = QualityMode.QUALITY if product.capture_profile == "QUALITY" else QualityMode.FAST
        request = ModelRequest(
            logical_task=LogicalTask.CATEGORY_CLASSIFICATION,
            quality_mode=quality,
            payload={**context, "text": json.dumps(context, ensure_ascii=False, default=str)},
            prompt_version="category_classification/v1",
            organization_id=str(job.organization_id),
            trace_id=str(job.id),
            response_schema=load_response_schema("category-classification"),
        )
        response = async_to_sync(build_model_gateway().invoke)(request)
        _record_run(job, request, response)
        if not response.schema_valid or not isinstance(response.parsed, dict):
            raise ProviderResponseError("Category classification returned an invalid response")
        category_id = response.parsed.get("category_id")
        confidence = Decimal(str(response.parsed.get("confidence") or 0))
        allowed = {str(item.id): item for item in categories}
        if category_id is not None and str(category_id) not in allowed:
            raise ProviderResponseError("Category classification referenced an unknown category")
        selected = allowed.get(str(category_id)) if confidence >= Decimal("0.7") else None
        previous_category_id = product.category_id
        if selected is not None:
            product.category = selected
            product.category_confidence = confidence
            product.category_source = "MODEL"
            product.save(
                update_fields=[
                    "category",
                    "category_confidence",
                    "category_source",
                    "updated_at",
                ]
            )
            ensure_product_schema_state(product)
            queue_product_schema_backfill(
                product=product,
                actor_id=actor.id if actor else None,
            )
        job.status = GenerationJobStatus.SUCCEEDED
        job.output_payload = {
            "product_id": str(product.id),
            "category_id": str(selected.id) if selected else None,
            "confidence": float(confidence),
        }
        job.last_error_code = ""
        job.save(update_fields=["status", "output_payload", "last_error_code", "updated_at"])
        AuditLog.objects.create(
            organization=product.organization,
            actor=actor,
            action="product.category_classified",
            entity_type="Product",
            entity_id=product.id,
            before={"category_id": str(previous_category_id) if previous_category_id else None},
            after=job.output_payload,
            trace_id=str(job.id),
        )
    except Exception as error:
        retryable = isinstance(error, ModelProviderError) and error.retryable
        job.status = (
            GenerationJobStatus.FAILED_RETRYABLE
            if retryable and job.attempt < job.max_attempts
            else GenerationJobStatus.FAILED_FINAL
        )
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.save(update_fields=["status", "last_error_code", "updated_at"])
    return str(job.id)
