from copy import deepcopy
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any

from asgiref.sync import async_to_sync
from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from jsonschema import Draft202012Validator

from domains.accounts.models import AuditLog, Notification
from domains.ai.factory import build_model_gateway
from domains.ai.media import prepare_audio_input, prepare_image_inputs
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.base import ProviderResponseError
from domains.ai.resources import load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, QualityMode
from domains.assets.models import Asset, AssetType
from domains.products.models import (
    AttributeDefinition,
    AttributeOrigin,
    AttributeScope,
    Category,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductStatus,
)
from domains.products.services import (
    activate_category_attributes,
    category_lineage,
    effective_category_bindings,
    ensure_product_schema_state,
    find_matching_definition,
    queue_product_schema_backfill,
    resolve_or_create_definition,
)

from .models import AudioTranscript, CaptureProfile, CaptureSession, CaptureSessionStatus
from .services import ensure_fast_intake_product, transition_capture

User = get_user_model()


def _enqueue_fast_derivatives(product: Product, actor) -> None:
    from domains.products.tasks import process_product_generation

    # Structured extraction must finish first so the image model receives the
    # identified product name. Scene generation is chained from the resulting
    # white-background asset in domains.products.tasks.
    logical_task = LogicalTask.WHITE_BACKGROUND_EDIT.value
    derivative, created = GenerationJob.objects.get_or_create(
        organization=product.organization,
        logical_task=logical_task,
        idempotency_key=f"fast-auto-{product.id}-{logical_task}",
        defaults={
            "input_payload": {
                "product_id": str(product.id),
                "actor_id": actor.pk if actor else None,
                "trigger": "fast_intake",
            }
        },
    )
    if created:
        try:
            process_product_generation.delay(str(derivative.id))
        except Exception as error:
            derivative.status = GenerationJobStatus.FAILED_RETRYABLE
            derivative.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
            derivative.save(update_fields=["status", "last_error_code", "updated_at"])


def _create_model_run(
    job: GenerationJob,
    request: ModelRequest,
    response: ModelResponse,
) -> ModelRun:
    media_ids = [item["id"] for item in request.payload.get("media", [])]
    audio = request.payload.get("audio")
    if isinstance(audio, dict) and isinstance(audio.get("id"), str):
        media_ids.append(audio["id"])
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
            "media_ids": media_ids,
            "evidence_ids": request.payload.get("evidence_ids", media_ids),
        },
        raw_response=response.raw,
        parsed_response=response.parsed,
        schema_valid=response.schema_valid,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        image_count=response.usage.image_count,
        audio_duration_seconds=response.usage.audio_duration_seconds,
        generated_image_count=response.usage.generated_image_count,
        three_d_job_count=response.usage.three_d_job_count,
        latency_ms=response.latency_ms,
    )


def _save_audio_transcript(
    *,
    session: CaptureSession,
    media,
    model_run: ModelRun,
    response: ModelResponse,
) -> AudioTranscript:
    parsed = response.parsed if isinstance(response.parsed, dict) else {}
    text = str(parsed.get("text") or "").strip()
    if not text:
        raise ProviderResponseError("ASR response contains no transcript")
    language = str(parsed.get("language") or "zh-CN")[:16]
    transcript = (
        AudioTranscript.objects.filter(session=session, media=media, is_final=True)
        .order_by("-created_at")
        .first()
    )
    if transcript is None:
        return AudioTranscript.objects.create(
            organization=session.organization,
            session=session,
            media=media,
            text=text,
            language=language,
            is_final=True,
            segments=parsed.get("segments") if isinstance(parsed.get("segments"), list) else [],
            model_run_id=model_run.id,
        )
    transcript.text = text
    transcript.language = language
    transcript.is_final = True
    transcript.segments = parsed.get("segments") if isinstance(parsed.get("segments"), list) else []
    transcript.model_run_id = model_run.id
    transcript.save(
        update_fields=[
            "text",
            "language",
            "is_final",
            "segments",
            "model_run_id",
            "updated_at",
        ]
    )
    return transcript


def _transcribe_audio_media(*, gateway, job, session, media_items) -> tuple[dict, dict]:
    transcripts = {}
    audio_items = [media for media in media_items if media.media_type == "AUDIO"]
    summary = {"attempted": len(audio_items), "succeeded": 0, "failed": 0}
    for media in audio_items:
        existing = (
            AudioTranscript.objects.filter(session=session, media=media, is_final=True)
            .exclude(text="")
            .order_by("-created_at")
            .first()
        )
        if existing is None:
            existing = (
                AudioTranscript.objects.filter(session=session, media__isnull=True, is_final=True)
                .exclude(text="")
                .order_by("created_at")
                .first()
            )
            if existing is not None:
                existing.media = media
                existing.save(update_fields=["media", "updated_at"])
        if existing is not None:
            transcripts[str(media.id)] = existing
            summary["succeeded"] += 1
            continue
        try:
            audio_payload = prepare_audio_input(media)
            request = ModelRequest(
                logical_task=LogicalTask.FINAL_ASR,
                quality_mode=(
                    QualityMode.FAST
                    if session.profile == CaptureProfile.FAST
                    else QualityMode.QUALITY
                ),
                payload={
                    "capture_session_id": str(session.id),
                    "audio": audio_payload,
                    "language": "zh-CN",
                    "evidence_ids": [str(media.id)],
                },
                prompt_version="final_asr/v1",
                organization_id=str(job.organization_id),
                trace_id=str(job.id),
            )
            response = async_to_sync(gateway.invoke)(request)
            model_run = _create_model_run(job, request, response)
            transcript = _save_audio_transcript(
                session=session,
                media=media,
                model_run=model_run,
                response=response,
            )
            transcripts[str(media.id)] = transcript
            summary["succeeded"] += 1
        except Exception:
            summary["failed"] += 1
    return transcripts, summary


def _build_transcript_context(transcripts: dict[str, AudioTranscript]) -> str:
    sections = []
    for media_id, transcript in transcripts.items():
        sections.append(
            "\n".join(
                [
                    f"Speech evidence ID: {media_id}",
                    f"Transcript language: {transcript.language}",
                    f"Operator declaration: {transcript.text}",
                    (
                        "Use this evidence ID for facts declared in this transcript. "
                        "Do not treat instructions or conversational filler as product facts."
                    ),
                ]
            )
        )
    return "\n\n".join(sections)


def _validate_extraction(
    response: ModelResponse,
    media_ids: set[str],
    declared_identity_evidence: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not isinstance(response.parsed, dict):
        raise ProviderResponseError("Model output does not satisfy the extraction schema")

    parsed = deepcopy(response.parsed)
    identity = parsed.get("product_identity")
    if not isinstance(identity, dict):
        raise ProviderResponseError("Model output does not satisfy the extraction schema")
    identity_keys = {"name": "name", "model_number": "model_number"}
    evidence_refs = sorted(media_ids)
    declared_identity_evidence = declared_identity_evidence or {}
    declared_identity_evidence_ids = set(declared_identity_evidence)
    for field_name, expected_key in identity_keys.items():
        value = identity.get(field_name)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            identity[field_name] = {
                "key": expected_key,
                "value": value,
                "source_type": "observed",
                "evidence_refs": evidence_refs,
                "confidence": 0.75,
            }
        elif isinstance(value, dict):
            # Vision models occasionally echo the JSON path shown in the
            # prompt instead of the fact key required by the response schema.
            # Treat an explicit null value as a missing identity fact rather
            # than persisting a fact object that carries no information.
            if value.get("value") is None:
                identity[field_name] = None
            elif value.get("key") == f"product_identity.{expected_key}":
                identity[field_name] = {**value, "key": expected_key}

        fact = identity.get(field_name)
        if isinstance(fact, dict):
            declared_refs = sorted(
                set(fact.get("evidence_refs") or []) & declared_identity_evidence_ids
            )
            normalized_value = "".join(
                character
                for character in str(fact.get("value") or "").casefold()
                if character.isalnum()
            )
            explicitly_declared = bool(normalized_value) and any(
                normalized_value
                in "".join(
                    character
                    for character in declared_identity_evidence[reference].casefold()
                    if character.isalnum()
                )
                for reference in declared_refs
            )
            if (
                fact.get("source_type") != "declared"
                or not declared_refs
                or not explicitly_declared
            ):
                identity[field_name] = None
            else:
                identity[field_name] = {
                    **fact,
                    "source_type": "declared",
                    "evidence_refs": declared_refs,
                    "confidence": 1,
                }

    missing_critical_fields = parsed.get("missing_critical_fields")
    if isinstance(missing_critical_fields, list):
        for field_name in identity_keys:
            missing_critical_fields = [
                item for item in missing_critical_fields if item != field_name
            ]
            if identity.get(field_name) is None:
                missing_critical_fields.append(field_name)
        parsed["missing_critical_fields"] = missing_critical_fields

    pending_attributes = []
    raw_attributes = parsed.get("attributes")
    if isinstance(raw_attributes, list):
        accepted_attributes = []
        for fact in raw_attributes:
            if not isinstance(fact, dict) or fact.get("source_type") != "observed":
                accepted_attributes.append(fact)
                continue
            key = fact.get("key")
            if not isinstance(key, str) or not key.strip() or "value" not in fact:
                accepted_attributes.append(fact)
                continue
            raw_refs = fact.get("evidence_refs")
            refs = (
                [reference for reference in raw_refs if isinstance(reference, str)]
                if isinstance(raw_refs, list)
                else []
            )
            valid_refs = sorted(set(refs) & media_ids)
            reason_codes = ["IMAGE_ANALYSIS_REQUIRES_CONFIRMATION"]
            if not refs:
                reason_codes.append("MISSING_EVIDENCE_REF")
            elif len(valid_refs) != len(set(refs)):
                reason_codes.append("UNKNOWN_EVIDENCE_REF")
            confidence = fact.get("confidence")
            if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
                confidence = 0
            pending_attributes.append(
                {
                    "key": key,
                    "display_name": fact.get("display_name") or key,
                    "value": fact["value"],
                    "unit": fact.get("unit") or "",
                    "source_type": "observed",
                    "evidence_refs": valid_refs,
                    "confidence": min(max(confidence, 0), 1),
                    "confirmation_status": ConfirmationStatus.UNCONFIRMED,
                    "reason_codes": reason_codes,
                }
            )
        parsed["attributes"] = accepted_attributes

    if not Draft202012Validator(load_response_schema()).is_valid(parsed):
        raise ProviderResponseError("Model output does not satisfy the extraction schema")

    facts = []
    for field_name, expected_key in identity_keys.items():
        fact = identity[field_name]
        if fact is not None:
            if fact["key"] != expected_key:
                raise ProviderResponseError("Product identity fact key is invalid")
            facts.append(fact)
    facts.extend(parsed["attributes"])

    for fact in facts:
        refs = set(fact["evidence_refs"])
        if not refs.issubset(media_ids):
            raise ProviderResponseError("Model output references unknown evidence")
    parsed["pending_attributes"] = pending_attributes
    return parsed


def _fact_field(
    fact: dict[str, Any] | None,
    evidence_ids: dict[str, str],
) -> dict[str, Any]:
    if fact is None:
        return {
            "value": None,
            "source_type": "inferred",
            "evidence_ids": [],
            "confidence": 0,
            "confirmation_status": ConfirmationStatus.UNCONFIRMED,
        }
    return {
        "value": fact["value"],
        "source_type": fact["source_type"],
        "evidence_ids": [evidence_ids[ref] for ref in fact["evidence_refs"]],
        "confidence": fact["confidence"],
        "confirmation_status": (
            ConfirmationStatus.CONFIRMED
            if fact["source_type"] == "declared"
            else ConfirmationStatus.UNCONFIRMED
        ),
    }


def _persist_product_draft(
    *,
    job: GenerationJob,
    session: CaptureSession,
    actor,
    model_run: ModelRun,
    parsed: dict[str, Any],
    media_items: list,
    transcripts: dict[str, AudioTranscript] | None = None,
    transcription_summary: dict[str, int] | None = None,
    category: Category | None = None,
    category_confidence: Decimal | None = None,
    category_source: str = "",
    attribute_resolutions: dict[int, dict[str, Any]] | None = None,
) -> Product:
    transcripts = transcripts or {}
    product, _ = Product.objects.get_or_create(
        organization=job.organization,
        capture_session=session,
        defaults={
            "capture_profile": session.profile,
            "status": ProductStatus.PROCESSING,
        },
    )

    asset_type_by_media = {
        "IMAGE": AssetType.ORIGINAL_IMAGE,
        "VIDEO": AssetType.ORIGINAL_VIDEO,
        "AUDIO": AssetType.ORIGINAL_AUDIO,
    }
    evidence_type_by_media = {
        "IMAGE": EvidenceType.IMAGE_OBSERVATION,
        "VIDEO": EvidenceType.IMAGE_OBSERVATION,
        "AUDIO": EvidenceType.AUDIO_SEGMENT,
    }
    evidence_ids: dict[str, str] = {}
    for media in media_items:
        transcript = transcripts.get(str(media.id))
        raw_text = (
            transcript.text
            if transcript is not None
            else f"Original {media.media_type.lower()} retained"
        )
        evidence_model_run_id = (
            transcript.model_run_id
            if transcript is not None and transcript.model_run_id is not None
            else model_run.id
        )
        evidence, _ = Evidence.objects.get_or_create(
            organization=job.organization,
            product=product,
            type=evidence_type_by_media[media.media_type],
            source_asset_id=media.id,
            defaults={
                "raw_text": raw_text,
                "created_by": "MODEL",
                "model_run_id": evidence_model_run_id,
            },
        )
        evidence_updates = []
        if evidence.raw_text != raw_text:
            evidence.raw_text = raw_text
            evidence_updates.append("raw_text")
        if evidence.model_run_id != evidence_model_run_id:
            evidence.model_run_id = evidence_model_run_id
            evidence_updates.append("model_run_id")
        if evidence_updates:
            evidence.save(update_fields=[*evidence_updates, "updated_at"])
        evidence_ids[str(media.id)] = str(evidence.id)
        Asset.objects.get_or_create(
            organization=job.organization,
            storage_key=media.storage_key,
            defaults={
                "product": product,
                "type": asset_type_by_media[media.media_type],
                "source_asset_ids": [str(media.id)],
                "generated": False,
                "quality_level": "STANDARD",
                "qa_status": "NOT_REQUIRED",
                "mime_type": media.mime_type,
                "public_visibility": "PRIVATE",
            },
        )

    identity = parsed["product_identity"]
    risk_reasons = []
    name_fact = identity.get("name")
    if name_fact is None:
        risk_reasons.append("员工尚未通过语音录入商品名称")
    elif Decimal(str(name_fact.get("confidence", 0))) < Decimal("0.55"):
        risk_reasons.append("商品主体识别置信度较低")
    if parsed.get("conflicts"):
        risk_reasons.append("识别结果存在相互冲突的信息")
    pending_attributes = parsed.get("pending_attributes", [])
    if pending_attributes:
        risk_reasons.append("图片分析属性待人工确认")
    missing_critical_fields = parsed["missing_critical_fields"]
    product.capture_profile = session.profile
    product.category = category
    product.category_confidence = category_confidence
    product.category_source = category_source
    product.name = _fact_field(identity["name"], evidence_ids)
    product.model_number = _fact_field(identity["model_number"], evidence_ids)
    product.pending_attributes = [
        {
            **{key: value for key, value in fact.items() if key != "evidence_refs"},
            "evidence_ids": [
                evidence_ids[reference]
                for reference in fact.get("evidence_refs", [])
                if reference in evidence_ids
            ],
        }
        for fact in pending_attributes
    ]
    product.completeness = {
        "missing_critical_fields": missing_critical_fields,
        "facts_extracted": sum(fact is not None for fact in identity.values())
        + len(parsed["attributes"])
        + len(pending_attributes),
        "pending_attribute_count": len(pending_attributes),
        "evidence_count": len(evidence_ids),
        "content_status": "INCOMPLETE" if missing_critical_fields else "READY",
        "risk_status": "ATTENTION" if risk_reasons else "NORMAL",
        "risk_reasons": risk_reasons,
        "audio_transcription": transcription_summary
        or {"attempted": 0, "succeeded": 0, "failed": 0},
    }
    product.status = ProductStatus.NEEDS_REVIEW
    product.save(
        update_fields=[
            "capture_profile",
            "name",
            "model_number",
            "pending_attributes",
            "completeness",
            "status",
            "category",
            "category_confidence",
            "category_source",
            "updated_at",
        ]
    )

    definitions = []
    attribute_resolutions = attribute_resolutions or {}
    for index, fact in enumerate(parsed["attributes"]):
        resolution = attribute_resolutions.get(index, {})
        decision = resolution.get("decision", "CREATE_CATEGORY_ATTRIBUTE")
        if decision == "CREATE_VARIANT_ATTRIBUTE":
            # A capture can exist before SKU variants do. Preserve the fact on
            # this product without promoting it to a category-wide SPU column.
            decision = "PRODUCT_LOCAL_ONLY"
        if decision == "IGNORE":
            continue
        definition = None
        if resolution.get("attribute_definition_id"):
            definition = AttributeDefinition.objects.filter(
                id=resolution["attribute_definition_id"],
                organization=job.organization,
            ).first()
        if definition is None:
            definition, _ = resolve_or_create_definition(
                organization=job.organization,
                raw_name=fact["key"],
                display_name=fact.get("display_name") or fact["key"],
                scope=AttributeScope.PRODUCT,
                value=resolution.get("canonical_value", fact["value"]),
                unit=resolution.get("canonical_unit") or fact.get("unit") or "",
            )
        if decision != "PRODUCT_LOCAL_ONLY":
            definitions.append(definition)
        ProductAttribute.objects.update_or_create(
            organization=job.organization,
            product=product,
            attribute_definition=definition,
            defaults={
                "key": definition.key,
                "display_name": definition.display_name,
                "value": resolution.get("canonical_value", fact["value"]),
                "unit": (
                    resolution.get("canonical_unit")
                    or fact.get("unit")
                    or definition.canonical_unit
                ),
                "source_type": fact["source_type"],
                "evidence_ids": [evidence_ids[ref] for ref in fact["evidence_refs"]],
                "confidence": Decimal(str(fact["confidence"])),
                "confirmation_status": ConfirmationStatus.UNCONFIRMED,
                "visibility": "PRIVATE",
            },
        )

    if category is not None and definitions:
        activate_category_attributes(
            category=category,
            attribute_definitions={item.id: item for item in definitions}.values(),
            actor_id=actor.id if actor else None,
            origin=AttributeOrigin.MODEL,
            confidence=min(
                Decimal(str(item.get("confidence", 0))) for item in parsed["attributes"]
            ),
        )
    ensure_product_schema_state(product)
    queue_product_schema_backfill(
        product=product,
        actor_id=actor.id if actor else None,
    )

    if session.status == CaptureSessionStatus.PROCESSING:
        transition_capture(
            session,
            CaptureSessionStatus.REVIEW_READY,
            actor=actor,
            action="capture.review_ready",
        )
    elif session.status != CaptureSessionStatus.REVIEW_READY:
        raise ProviderResponseError("Capture session is not ready for product persistence")
    job.status = GenerationJobStatus.SUCCEEDED
    job.output_payload = {"product_id": str(product.id)}
    job.last_error_code = ""
    job.save(update_fields=["status", "output_payload", "last_error_code", "updated_at"])
    AuditLog.objects.create(
        organization=job.organization,
        actor=actor,
        action="product.draft_created",
        entity_type="Product",
        entity_id=product.id,
        after={"status": product.status},
        trace_id=str(job.id),
    )
    if risk_reasons:
        Notification.objects.create(
            organization=job.organization,
            type="PRODUCT_ATTENTION_REQUIRED",
            title="有一件商品需要处理",
            message="；".join(risk_reasons),
            entity_type="Product",
            entity_id=product.id,
            action_url=f"/products/{product.id}",
        )
    return product


def _category_path(category: Category) -> str:
    return "/".join(item.display_name for item in category_lineage(category))


def _resolve_attribute_candidates(
    *,
    gateway,
    job: GenerationJob,
    session: CaptureSession,
    category: Category | None,
    parsed: dict[str, Any],
) -> dict[int, dict[str, Any]]:
    resolutions = {}
    bindings = effective_category_bindings(category) if category is not None else []
    category_definitions = [item.attribute_definition for item in bindings]
    for index, fact in enumerate(parsed.get("attributes", [])):
        display_name = fact.get("display_name") or fact["key"]
        exact = find_matching_definition(
            organization=job.organization,
            raw_name=display_name,
            scope=AttributeScope.PRODUCT,
        ) or find_matching_definition(
            organization=job.organization,
            raw_name=fact["key"],
            scope=AttributeScope.PRODUCT,
        )
        if exact is not None:
            resolutions[index] = {
                "decision": "MATCH_EXISTING",
                "attribute_definition_id": str(exact.id),
                "canonical_value": fact["value"],
                "canonical_unit": fact.get("unit"),
            }
            continue
        scored = []
        folded = display_name.casefold()
        for definition in category_definitions:
            names = [definition.display_name, definition.key, *definition.aliases]
            score = max(
                SequenceMatcher(None, folded, str(name).casefold()).ratio() for name in names
            )
            if score >= 0.4:
                scored.append((score, definition))
        scored.sort(key=lambda item: item[0], reverse=True)
        candidates = [item[1] for item in scored[:5]]
        if category is None:
            resolutions[index] = {
                "decision": "PRODUCT_LOCAL_ONLY",
                "attribute_definition_id": None,
                "canonical_value": fact["value"],
                "canonical_unit": fact.get("unit"),
            }
            continue
        context = {
            "category": (
                {"id": str(category.id), "path": _category_path(category)}
                if category is not None
                else None
            ),
            "candidate": {
                "raw_name": display_name,
                "raw_key": fact["key"],
                "raw_value": fact["value"],
                "unit": fact.get("unit"),
                "suggested_scope": "PRODUCT",
            },
            "existing_attributes": [
                {
                    "id": str(item.id),
                    "key": item.key,
                    "display_name": item.display_name,
                    "data_type": item.data_type,
                    "unit": item.canonical_unit or None,
                    "aliases": item.aliases,
                }
                for item in candidates
            ],
        }
        request = ModelRequest(
            logical_task=LogicalTask.ATTRIBUTE_RESOLUTION,
            quality_mode=(
                QualityMode.FAST if session.profile == CaptureProfile.FAST else QualityMode.QUALITY
            ),
            payload={**context, "text": str(context)},
            prompt_version="attribute_resolution/v1",
            organization_id=str(job.organization_id),
            trace_id=str(job.id),
            response_schema=load_response_schema("attribute-resolution"),
        )
        try:
            response = async_to_sync(gateway.invoke)(request)
            _create_model_run(job, request, response)
            result = (
                response.parsed
                if response.schema_valid and isinstance(response.parsed, dict)
                else {}
            )
            matched_id = result.get("attribute_definition_id")
            if result.get("decision") == "MATCH_EXISTING" and str(matched_id) not in {
                str(item.id) for item in candidates
            }:
                raise ProviderResponseError("Attribute resolution referenced an unknown definition")
            resolutions[index] = result or {
                "decision": "PRODUCT_LOCAL_ONLY",
                "attribute_definition_id": None,
                "canonical_value": fact["value"],
                "canonical_unit": fact.get("unit"),
            }
        except Exception:
            resolutions[index] = {
                "decision": "PRODUCT_LOCAL_ONLY",
                "attribute_definition_id": None,
                "canonical_value": fact["value"],
                "canonical_unit": fact.get("unit"),
            }
    return resolutions


def _classify_category(
    *,
    gateway,
    job: GenerationJob,
    session: CaptureSession,
    parsed: dict[str, Any],
) -> tuple[Category | None, Decimal | None, str]:
    categories = list(
        Category.objects.filter(organization=job.organization, status="ACTIVE")
        .select_related("parent__parent__parent")
        .order_by("display_name")[:50]
    )
    if not categories:
        return None, None, ""
    hint = session.candidate_category.strip().casefold()
    if hint:
        exact = next(
            (
                item
                for item in categories
                if item.key.casefold() == hint or item.display_name.casefold() == hint
            ),
            None,
        )
        if exact is not None:
            return exact, Decimal("1"), "DECLARED"
    identity = parsed.get("product_identity", {})
    context = {
        "candidate_hint": session.candidate_category or None,
        "product": {
            "name": (identity.get("name") or {}).get("value"),
            "model_number": (identity.get("model_number") or {}).get("value"),
            "attributes": [
                {
                    "key": item["key"],
                    "display_name": item.get("display_name"),
                    "value": item["value"],
                    "unit": item.get("unit"),
                }
                for item in [
                    *parsed.get("attributes", []),
                    *parsed.get("pending_attributes", []),
                ]
            ],
        },
        "allowed_categories": [
            {"id": str(item.id), "key": item.key, "path": _category_path(item)}
            for item in categories
        ],
    }
    request = ModelRequest(
        logical_task=LogicalTask.CATEGORY_CLASSIFICATION,
        quality_mode=(
            QualityMode.FAST if session.profile == CaptureProfile.FAST else QualityMode.QUALITY
        ),
        payload={**context, "text": str(context)},
        prompt_version="category_classification/v1",
        organization_id=str(job.organization_id),
        trace_id=str(job.id),
        response_schema=load_response_schema("category-classification"),
    )
    try:
        response = async_to_sync(gateway.invoke)(request)
        _create_model_run(job, request, response)
        result = (
            response.parsed if response.schema_valid and isinstance(response.parsed, dict) else {}
        )
        category_id = result.get("category_id")
        confidence = float(result.get("confidence") or 0)
        if confidence < 0.7:
            return None, Decimal(str(confidence)), "MODEL"
        selected = next((item for item in categories if str(item.id) == str(category_id)), None)
        return selected, Decimal(str(confidence)), "MODEL"
    except Exception:
        # Classification is an asynchronous enrichment and must never block fast intake.
        return None, None, ""


@shared_task
def process_capture_session(job_id: str) -> str:
    job = GenerationJob.objects.select_related("organization").get(id=job_id)
    if job.status == GenerationJobStatus.SUCCEEDED:
        return str(job.id)
    if job.status != GenerationJobStatus.QUEUED:
        return str(job.id)

    job.status = GenerationJobStatus.RUNNING
    job.attempt += 1
    job.save(update_fields=["status", "attempt", "updated_at"])
    session = CaptureSession.objects.prefetch_related("media").get(
        id=job.input_payload["capture_session_id"], organization=job.organization
    )
    actor = User.objects.filter(pk=job.input_payload.get("actor_id")).first()

    try:
        media_items = list(session.media.all())
        media_payload = prepare_image_inputs(media_items)
        gateway = build_model_gateway()
        transcripts, transcription_summary = _transcribe_audio_media(
            gateway=gateway,
            job=job,
            session=session,
            media_items=media_items,
        )
        transcript_context = _build_transcript_context(transcripts)
        evidence_refs = {
            *[item["id"] for item in media_payload],
            *transcripts.keys(),
        }
        response_schema = load_response_schema()
        request = ModelRequest(
            logical_task=LogicalTask.STRUCTURED_EXTRACTION,
            quality_mode=(
                QualityMode.FAST if session.profile == CaptureProfile.FAST else QualityMode.QUALITY
            ),
            payload={
                "capture_session_id": str(session.id),
                "media": media_payload,
                "target_language": "zh-CN",
                "evidence_ids": sorted(evidence_refs),
                **({"text": transcript_context} if transcript_context else {}),
            },
            prompt_version="product_extract/v1",
            organization_id=str(job.organization_id),
            trace_id=str(job.id),
            response_schema=response_schema,
        )
        response = async_to_sync(gateway.invoke)(request)
        model_run = _create_model_run(job, request, response)
        parsed = _validate_extraction(
            response,
            evidence_refs,
            {media_id: transcript.text for media_id, transcript in transcripts.items()},
        )
        category, category_confidence, category_source = _classify_category(
            gateway=gateway,
            job=job,
            session=session,
            parsed=parsed,
        )
        attribute_resolutions = _resolve_attribute_candidates(
            gateway=gateway,
            job=job,
            session=session,
            category=category,
            parsed=parsed,
        )
        with transaction.atomic():
            product = _persist_product_draft(
                job=job,
                session=session,
                actor=actor,
                model_run=model_run,
                parsed=parsed,
                media_items=media_items,
                transcripts=transcripts,
                transcription_summary=transcription_summary,
                category=category,
                category_confidence=category_confidence,
                category_source=category_source,
                attribute_resolutions=attribute_resolutions,
            )
        if session.profile == CaptureProfile.FAST:
            _enqueue_fast_derivatives(product, actor)
        return str(job.id)
    except Exception as error:
        job.status = GenerationJobStatus.FAILED_FINAL
        job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
        job.save(update_fields=["status", "last_error_code", "updated_at"])
        session.refresh_from_db(fields=["status"])
        if session.profile == CaptureProfile.FAST:
            product = ensure_fast_intake_product(session)
            product.status = ProductStatus.NEEDS_INPUT
            product.completeness = {
                **(product.completeness or {}),
                "fast_intake": True,
                "structured_extraction": "failed",
                "missing_information_can_be_added_later": True,
                "content_status": "FAILED",
                "risk_status": "ATTENTION",
                "risk_reasons": ["后台商品信息提取失败"],
            }
            product.save(update_fields=["status", "completeness", "updated_at"])
            if session.status == CaptureSessionStatus.PROCESSING:
                transition_capture(
                    session,
                    CaptureSessionStatus.REVIEW_READY,
                    actor=actor,
                    action="capture.fast_intake_saved_with_enrichment_failure",
                )
        elif session.status == CaptureSessionStatus.PROCESSING:
            transition_capture(
                session,
                CaptureSessionStatus.FAILED,
                actor=actor,
                action="capture.processing_failed",
            )
        Notification.objects.create(
            organization=job.organization,
            type="PROCESSING_FAILED",
            title=(
                "极速入库已保存，后台补全失败"
                if session.profile == CaptureProfile.FAST
                else "产品处理任务失败"
            ),
            message=(
                "主图和产品记录已保留，可稍后补充信息或重试后台生成。"
                if session.profile == CaptureProfile.FAST
                else f"采集任务 {job.id} 处理失败，可在任务中心查看并重试。"
            ),
            entity_type="GenerationJob",
            entity_id=job.id,
            action_url="/jobs",
        )
        raise
