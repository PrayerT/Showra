import json
from collections.abc import Iterable
from typing import Any

from asgiref.sync import async_to_sync
from celery import shared_task
from django.conf import settings
from django.db import transaction
from jsonschema import Draft202012Validator

from domains.ai.factory import build_model_gateway
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.base import ModelProviderError, ProviderResponseError
from domains.ai.resources import load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, QualityMode

from .models import AttributeValueStatus, Product

PROMOTION_PROFILE_PROMPT_VERSION = "promotion_profile_draft/v1"
PROMOTION_PROFILE_SCHEMA_NAME = "promotion-profile-draft"


class PromotionProfileDraftValidationError(ProviderResponseError):
    code = "promotion_profile_draft_invalid"


def _record_model_run(
    job: GenerationJob,
    request: ModelRequest,
    response: ModelResponse,
) -> ModelRun:
    return ModelRun.objects.create(
        organization=job.organization,
        job=job,
        logical_task=request.logical_task.value,
        provider=response.provider,
        model_id=response.model_id,
        region=response.region,
        workspace_id=settings.DASHSCOPE_WORKSPACE_ID if response.provider == "dashscope" else "",
        prompt_version=request.prompt_version,
        request_metadata={
            "trace_id": request.trace_id,
            "product_id": request.metadata["product_id"],
            "source_snapshot_id": request.metadata["source_snapshot_id"],
            "source_snapshot_content_hash": request.metadata["source_snapshot_content_hash"],
            "source_truth_hash": request.metadata["source_truth_hash"],
            "evidence_ids": request.payload["allowed_evidence_ids"],
            "evidence_refs": request.metadata["evidence_refs"],
            "output_is_review_only": True,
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


def _non_empty_value(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _valid_refs(raw_refs: Any, valid_evidence_ids: set[str]) -> list[str]:
    if not isinstance(raw_refs, list):
        return []
    return sorted({str(item) for item in raw_refs if str(item) in valid_evidence_ids})


def _append_fact(
    facts: list[dict[str, Any]],
    *,
    key: str,
    value: Any,
    evidence_refs: Any,
    valid_evidence_ids: set[str],
    source_type: str,
    confirmation_status: str,
    unit: str | None = None,
) -> None:
    refs = _valid_refs(evidence_refs, valid_evidence_ids)
    if not refs or not _non_empty_value(value):
        return
    facts.append(
        {
            "key": key,
            "value": value,
            "unit": unit or None,
            "source_type": source_type,
            "confirmation_status": confirmation_status,
            "evidence_refs": refs,
        }
    )


def _build_model_payload(product: Product) -> dict[str, Any]:
    evidence = sorted(product.evidences.all(), key=lambda item: str(item.id))
    valid_evidence_ids = {str(item.id) for item in evidence}
    facts: list[dict[str, Any]] = []

    for key in ("name", "model_number", "description"):
        raw = getattr(product, key)
        fact = raw if isinstance(raw, dict) else {}
        _append_fact(
            facts,
            key=key,
            value=fact.get("value"),
            evidence_refs=fact.get("evidence_ids"),
            valid_evidence_ids=valid_evidence_ids,
            source_type=str(fact.get("source_type") or "inferred"),
            confirmation_status=str(fact.get("confirmation_status") or "unconfirmed"),
        )

    for attribute in product.attributes.all().order_by("key", "id"):
        if attribute.value_status != AttributeValueStatus.PRESENT:
            continue
        _append_fact(
            facts,
            key=attribute.key,
            value=attribute.value,
            unit=attribute.unit,
            evidence_refs=attribute.evidence_ids,
            valid_evidence_ids=valid_evidence_ids,
            source_type=attribute.source_type,
            confirmation_status=attribute.confirmation_status,
        )

    commercial_terms = (
        product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    )
    commercial_metadata = commercial_terms.get("_fact_metadata", {})
    commercial_metadata = commercial_metadata if isinstance(commercial_metadata, dict) else {}
    confirmed_commercial = {
        str(item) for item in commercial_terms.get("_confirmed_fields", []) if isinstance(item, str)
    }
    for key, value in (
        ("allowed_regions", commercial_terms.get("allowed_regions")),
        ("moq", commercial_terms.get("moq")),
        ("lead_time_days", commercial_terms.get("lead_time_days")),
        ("certifications", product.certifications),
    ):
        metadata = commercial_metadata.get(key, {})
        metadata = metadata if isinstance(metadata, dict) else {}
        _append_fact(
            facts,
            key=key,
            value=value,
            evidence_refs=metadata.get("evidence_ids"),
            valid_evidence_ids=valid_evidence_ids,
            source_type=str(metadata.get("source_type") or "declared"),
            confirmation_status="confirmed" if key in confirmed_commercial else "unconfirmed",
        )

    payload = {
        "product_id": str(product.id),
        "facts": facts,
        "evidence": [
            {
                "evidence_id": str(item.id),
                "evidence_type": item.type,
                "raw_text": item.raw_text,
            }
            for item in evidence
        ],
        "allowed_evidence_ids": sorted(valid_evidence_ids),
    }
    return {**payload, "text": json.dumps(payload, ensure_ascii=False, default=str)}


def _build_snapshot_model_payload(source_snapshot) -> dict[str, Any]:
    """Build model context only from the snapshot frozen before inference."""

    evidence = [
        {
            "evidence_id": str(item["evidence_id"]),
            "evidence_type": item["evidence_type"],
            "raw_text": item["raw_text"],
            "content_hash": item["content_hash"],
        }
        for item in source_snapshot.evidence_bundle
    ]
    valid_evidence_ids = {item["evidence_id"] for item in evidence}
    facts = []
    for fact in source_snapshot.content.get("facts", []):
        refs = _valid_refs(fact.get("evidence_ids"), valid_evidence_ids)
        if not refs or not _non_empty_value(fact.get("value")):
            continue
        facts.append(
            {
                "key": fact["key"],
                "value": fact["value"],
                "unit": fact.get("unit"),
                "source_type": "catalog_snapshot",
                "confirmation_status": (
                    "confirmed" if fact.get("epistemic_type") == "VERIFIED_FACT" else "unconfirmed"
                ),
                "evidence_refs": refs,
            }
        )
    payload = {
        "product_id": str(source_snapshot.product_id),
        "facts": facts,
        "evidence": evidence,
        "allowed_evidence_ids": sorted(valid_evidence_ids),
    }
    return {**payload, "text": json.dumps(payload, ensure_ascii=False, default=str)}


def _iter_evidence_refs(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "evidence_refs" and isinstance(item, list):
                yield from (str(ref) for ref in item)
            else:
                yield from _iter_evidence_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_evidence_refs(item)


def _validated_draft(
    parsed: Any,
    *,
    response_schema: dict[str, Any],
    allowed_evidence_ids: set[str],
) -> dict[str, Any]:
    if not isinstance(parsed, dict) or not Draft202012Validator(response_schema).is_valid(parsed):
        raise PromotionProfileDraftValidationError(
            "Promotion profile draft does not satisfy the response schema"
        )
    unknown_refs = sorted(set(_iter_evidence_refs(parsed)) - allowed_evidence_ids)
    if unknown_refs:
        raise PromotionProfileDraftValidationError(
            "Promotion profile draft references evidence outside the product"
        )
    return parsed


def _create_profile_draft(**kwargs):
    # Import lazily so the model task remains a consumer of the domain service and
    # never writes promotion profile or claim rows directly.
    from .promotion_profiles import create_profile_draft

    return create_profile_draft(**kwargs)


def _claim_documents(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "claim_key": item["claim_key"],
            "claim_type": item["claim_type"],
            "language": item["language"],
            "draft_text": item["draft_text"],
            "evidence_refs": item["evidence_refs"],
        }
        for item in parsed["claim_candidates"]
    ]


def _draft_document(parsed: dict[str, Any]) -> dict[str, Any]:
    def hypothesis_fact(item: dict[str, Any], key_field: str) -> dict[str, Any]:
        return {
            "key": item[key_field],
            "value": item["hypothesis"],
            "unit": None,
            "epistemic_type": "HYPOTHESIS",
            "evidence_ids": item["evidence_refs"],
        }

    cta_mapping = {
        "TECHNICAL_CONFIRMATION": "TECHNICAL_CONFIRMATION",
        "SAMPLE_REQUEST": "SAMPLE_REQUEST",
        "INQUIRY": "INQUIRY_SUBMISSION",
    }
    cta_capabilities = list(
        dict.fromkeys(
            cta_mapping[item["cta_type"]]
            for item in parsed["cta_candidates"]
            if item["cta_type"] in cta_mapping
        )
    )
    return {
        "applications": [
            hypothesis_fact(item, "application_key") for item in parsed["applications"]
        ],
        "technical_constraints": [
            hypothesis_fact(item, "constraint_key") for item in parsed["technical_constraints"]
        ],
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
            "external_claim_allowed": False,
        },
        # CONTACT is deliberately omitted: it is too broad to be a delivery-safe
        # capability. INQUIRY is normalized to the frozen Growth contract name.
        "cta_capabilities": cta_capabilities,
    }


@shared_task
def process_promotion_profile_draft(job_id: str) -> str:
    with transaction.atomic():
        job = (
            GenerationJob.objects.select_for_update().select_related("organization").get(id=job_id)
        )
        if job.status != GenerationJobStatus.QUEUED:
            return str(job.id)
        if job.logical_task != LogicalTask.PROMOTION_PROFILE_DRAFT.value:
            job.status = GenerationJobStatus.FAILED_FINAL
            job.last_error_code = "invalid_logical_task"
            job.retryable = False
            job.save(update_fields=["status", "last_error_code", "retryable", "updated_at"])
            return str(job.id)
        job.status = GenerationJobStatus.RUNNING
        job.attempt += 1
        job.progress = 10
        job.progress_message = "正在整理可追溯产品事实"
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

    try:
        # Freeze exactly the facts read by the model while Product is locked.
        # The lock is released before the provider call; create_profile_draft
        # later performs the optimistic snapshot/hash comparison and rejects any
        # intervening Catalog mutation.
        from .catalog_portfolio import ensure_catalog_product_snapshot, product_truth_hash

        with transaction.atomic():
            product = (
                Product.objects.select_for_update(of=("self",))
                .select_related("organization", "category")
                .prefetch_related(
                    "evidences",
                    "attributes",
                    "assets",
                    "promotion_profiles__outbound_claims",
                )
                .get(id=job.input_payload["product_id"], organization=job.organization)
            )
            source_snapshot, _, _ = ensure_catalog_product_snapshot(product_id=product.id)
            if source_snapshot is None:
                raise PromotionProfileDraftValidationError(
                    "Product has no eligible Catalog snapshot"
                )
            source_truth_hash = product_truth_hash(product)
            model_payload = _build_snapshot_model_payload(source_snapshot)
        response_schema = load_response_schema(PROMOTION_PROFILE_SCHEMA_NAME)
        quality_mode = (
            QualityMode.QUALITY if product.capture_profile == "QUALITY" else QualityMode.FAST
        )
        request = ModelRequest(
            logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT,
            quality_mode=quality_mode,
            payload=model_payload,
            prompt_version=PROMOTION_PROFILE_PROMPT_VERSION,
            organization_id=str(job.organization_id),
            trace_id=str(job.id),
            response_schema=response_schema,
            metadata={
                "product_id": str(product.id),
                "source_snapshot_id": str(source_snapshot.id),
                "source_snapshot_content_hash": source_snapshot.content_hash,
                "source_truth_hash": source_truth_hash,
                "evidence_refs": [
                    {
                        "evidence_id": item["evidence_id"],
                        "content_hash": item["content_hash"],
                    }
                    for item in source_snapshot.evidence_bundle
                ],
                "output_is_review_only": True,
            },
        )
        response = async_to_sync(build_model_gateway().invoke)(request)
        model_run = _record_model_run(job, request, response)
        parsed = _validated_draft(
            response.parsed,
            response_schema=response_schema,
            allowed_evidence_ids=set(model_payload["allowed_evidence_ids"]),
        )
        # Cancellation may commit while the provider request is in flight. Lock
        # the job again and make profile persistence + success one transaction so
        # a canceled task cannot create an orphan review draft or overwrite its
        # terminal state. A concurrent cancel either wins before this lock or is
        # rejected after this success commits.
        with transaction.atomic():
            job = (
                GenerationJob.objects.select_for_update()
                .select_related("organization")
                .get(id=job_id)
            )
            if job.status == GenerationJobStatus.CANCELED:
                return str(job.id)
            if job.status != GenerationJobStatus.RUNNING:
                return str(job.id)
            profile = _create_profile_draft(
                organization=job.organization,
                product_id=product.id,
                draft_document=_draft_document(parsed),
                claims=_claim_documents(parsed),
                actor=None,
                generation_job_id=job.id,
                model_run_id=model_run.id,
                prompt_version=PROMOTION_PROFILE_PROMPT_VERSION,
                idempotency_key=job.idempotency_key,
                expected_source_snapshot_id=source_snapshot.id,
                expected_source_truth_hash=source_truth_hash,
            )
            job.status = GenerationJobStatus.SUCCEEDED
            job.output_payload = {
                "product_id": str(product.id),
                "promotion_profile_id": str(profile.id),
                "promotion_profile_status": str(profile.status),
                "review_required": True,
                "published": False,
                "confirmation_questions": parsed["confirmation_questions"],
            }
            job.last_error_code = ""
            job.progress = 100
            job.progress_message = "AI 草稿已生成，等待企业确认"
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
    except Exception as error:
        with transaction.atomic():
            job = GenerationJob.objects.select_for_update().get(id=job_id)
            if job.status == GenerationJobStatus.CANCELED:
                return str(job.id)
            if job.status != GenerationJobStatus.RUNNING:
                return str(job.id)
            retryable = isinstance(error, ModelProviderError) and error.retryable
            job.status = (
                GenerationJobStatus.FAILED_RETRYABLE
                if retryable and job.attempt < job.max_attempts
                else GenerationJobStatus.FAILED_FINAL
            )
            job.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
            job.failure_type = job.last_error_code
            job.retryable = retryable
            job.progress_message = "推广资料草稿生成失败，请检查证据或模型输出"
            job.save(
                update_fields=[
                    "status",
                    "last_error_code",
                    "failure_type",
                    "retryable",
                    "progress_message",
                    "updated_at",
                ]
            )
    return str(job.id)
