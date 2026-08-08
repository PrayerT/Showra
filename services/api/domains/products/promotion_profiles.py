"""Evidence-bound authoring and publication of outbound product material.

This module deliberately separates Catalog publication from promotion publication.
An ACTIVE ``Product`` can be shown in a catalog while still exporting no approved
outbound claims.  AI may create a review draft; only an authenticated enterprise
actor can confirm and publish it.  Growth sees only the immutable v1 ProductSnapshot
produced after publication.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from domains.accounts.models import (
    AuditLog,
    OrganizationMember,
    OrganizationRole,
)
from domains.ai.models import GenerationJob, ModelRun
from domains.common.api import json_safe

from .models import (
    CatalogProductSnapshot,
    CatalogProductSnapshotHead,
    Evidence,
    OutboundClaim,
    OutboundClaimStatus,
    OutboundClaimType,
    Product,
    ProductPromotionProfile,
    ProductPromotionProfileStatus,
    ProductStatus,
    _promotion_content_hash,
)

PROFILE_DOCUMENT_KEYS = {
    "applications",
    "technical_constraints",
    "capacity_snapshot",
    "certification_snapshot",
    "cta_capabilities",
}
FACT_KEYS = {"key", "value", "unit", "epistemic_type", "evidence_ids"}
TRACEABLE_EPISTEMIC_TYPES = {"VERIFIED_FACT", "SUPPORTED_INFERENCE"}
DRAFT_EPISTEMIC_TYPES = {"HYPOTHESIS", "UNKNOWN"}
SAFE_CTA_CAPABILITIES = {
    "DRAWING_UPLOAD",
    "INQUIRY_SUBMISSION",
    "SAMPLE_REQUEST",
    "SPEC_SELECTION",
    "TECHNICAL_CONFIRMATION",
}
PROMOTION_PROFILE_SCHEMA_VERSION = "promotion-profile-v1"
MAX_CAPACITY_VALIDITY = timedelta(days=90)
PROFILE_AUTHOR_ROLES = {
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.EDITOR,
}
PROFILE_APPROVER_ROLES = {
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
}
PROHIBITED_COMMITMENT_MARKERS = (
    "报价",
    "价格",
    "单价",
    "元/",
    "美元",
    "交期",
    "天内交付",
    "保证交付",
    "承诺交付",
)


class PromotionProfileError(ValueError):
    pass


class PromotionProfileConflict(PromotionProfileError):
    pass


class PromotionProfileValidationError(PromotionProfileError):
    pass


def _validation_error(error: DjangoValidationError) -> PromotionProfileValidationError:
    if hasattr(error, "message_dict"):
        return PromotionProfileValidationError(str(error.message_dict))
    return PromotionProfileValidationError(str(error))


def _evidence_map(snapshot: CatalogProductSnapshot) -> dict[str, str]:
    return _validated_evidence_bundle_map(snapshot.evidence_bundle)


def _validated_evidence_bundle_map(bundle: Any) -> dict[str, str]:
    """Validate both the envelope and each immutable Evidence payload hash."""

    from .catalog_portfolio import prefixed_content_hash

    if not isinstance(bundle, list):
        raise PromotionProfileValidationError("Evidence bundle 必须是列表。")
    result: dict[str, str] = {}
    for item in bundle:
        if not isinstance(item, dict) or set(item) != {
            "evidence_id",
            "evidence_type",
            "source_asset_id",
            "raw_text",
            "content_hash",
        }:
            raise PromotionProfileValidationError("Evidence bundle 条目结构无效。")
        evidence_id = str(item.get("evidence_id") or "")
        content_hash = str(item.get("content_hash") or "")
        if not evidence_id or evidence_id in result:
            raise PromotionProfileValidationError("Evidence bundle ID 缺失或重复。")
        payload = {key: value for key, value in item.items() if key != "content_hash"}
        if content_hash != prefixed_content_hash(payload):
            raise PromotionProfileValidationError("Evidence bundle 内容哈希不匹配。")
        result[evidence_id] = content_hash
    return result


def _normalized_evidence_refs(raw_refs: Any, evidence: dict[str, str]) -> list[dict[str, str]]:
    if not isinstance(raw_refs, list):
        raise PromotionProfileValidationError("evidence_refs 必须是列表。")
    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in raw_refs:
        if isinstance(raw, dict):
            if set(raw) != {"evidence_id", "content_hash"}:
                raise PromotionProfileValidationError("Evidence 引用字段不完整。")
            evidence_id = str(raw.get("evidence_id") or "")
            claimed_hash = str(raw.get("content_hash") or "")
        else:
            evidence_id = str(raw)
            claimed_hash = evidence.get(evidence_id, "")
        if evidence_id in seen:
            raise PromotionProfileValidationError("Evidence 引用不能重复。")
        if evidence.get(evidence_id) != claimed_hash or not claimed_hash.startswith("sha256:"):
            raise PromotionProfileValidationError(
                "Evidence 不属于固定产品快照，或其内容哈希已经变化。"
            )
        seen.add(evidence_id)
        normalized.append({"evidence_id": evidence_id, "content_hash": claimed_hash})
    return normalized


def _document_evidence_ids(document: dict[str, Any]) -> set[str]:
    evidence_ids = {
        str(evidence_id)
        for fact in [
            *document.get("applications", []),
            *document.get("technical_constraints", []),
        ]
        for evidence_id in fact.get("evidence_ids", [])
    }
    capacity = document.get("capacity_snapshot", {})
    source_ref = capacity.get("source_ref") if isinstance(capacity, dict) else None
    if isinstance(source_ref, str) and source_ref.startswith("evidence:"):
        evidence_ids.add(source_ref.removeprefix("evidence:"))
    certification = document.get("certification_snapshot", {})
    if isinstance(certification, dict):
        evidence_ids.update(str(item) for item in certification.get("evidence_ids", []))
    return evidence_ids


def _require_enterprise_actor(*, organization, actor, allowed_roles: set[str]) -> None:
    if actor is None or not getattr(actor, "pk", None):
        raise PromotionProfileValidationError("此操作必须由企业成员执行。")
    if not OrganizationMember.objects.filter(
        organization=organization,
        user=actor,
        is_active=True,
        role__in=allowed_roles,
    ).exists():
        raise PromotionProfileValidationError("操作者不属于当前组织或角色无权执行此操作。")


def _require_valid_evidence_provenance(product: Product, evidence_ids: set[str]) -> None:
    if not evidence_ids:
        return
    evidence_rows = list(
        Evidence.objects.filter(product=product, id__in=evidence_ids).only(
            "id",
            "created_by",
            "model_run_id",
        )
    )
    if {str(item.id) for item in evidence_rows} != evidence_ids:
        raise PromotionProfileValidationError("推广档案引用了其他产品的 Evidence。")
    model_run_ids = {
        item.model_run_id
        for item in evidence_rows
        if item.created_by == "MODEL" and item.model_run_id is not None
    }
    valid_model_run_ids = set(
        ModelRun.objects.filter(
            organization=product.organization,
            id__in=model_run_ids,
            schema_valid=True,
        ).values_list("id", flat=True)
    )
    for item in evidence_rows:
        if item.created_by == "MODEL" and (
            item.model_run_id is None or item.model_run_id not in valid_model_run_ids
        ):
            raise PromotionProfileValidationError(
                "模型 Evidence 缺少可验证且 Schema 有效的 ModelRun。"
            )


def _validate_fact_list(
    value: Any,
    *,
    field_name: str,
    evidence: dict[str, str],
    allowed_epistemic_types: set[str],
    require_non_empty: bool,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise PromotionProfileValidationError(f"{field_name} 必须是列表。")
    if require_non_empty and not value:
        raise PromotionProfileValidationError(f"{field_name} 不能为空。")
    keys: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != FACT_KEYS:
            raise PromotionProfileValidationError(f"{field_name} 中的事实结构无效。")
        key = str(item.get("key") or "").strip()
        if not key or key in keys:
            raise PromotionProfileValidationError(f"{field_name} 的 key 不能为空或重复。")
        epistemic_type = item.get("epistemic_type")
        if epistemic_type not in allowed_epistemic_types:
            raise PromotionProfileValidationError(
                f"{field_name}.{key} 的事实等级不能用于当前阶段。"
            )
        raw_ids = item.get("evidence_ids")
        if not isinstance(raw_ids, list) or len(raw_ids) != len(set(map(str, raw_ids))):
            raise PromotionProfileValidationError(f"{field_name}.{key} 的 Evidence 无效。")
        evidence_ids = [str(item_id) for item_id in raw_ids]
        if any(item_id not in evidence for item_id in evidence_ids):
            raise PromotionProfileValidationError(
                f"{field_name}.{key} 引用了固定快照之外的 Evidence。"
            )
        if epistemic_type in TRACEABLE_EPISTEMIC_TYPES and not evidence_ids:
            raise PromotionProfileValidationError(
                f"{field_name}.{key} 的已验证事实或有据推断必须有 Evidence。"
            )
        keys.add(key)
        normalized.append(
            {
                "key": key,
                "value": item.get("value"),
                "unit": item.get("unit") or None,
                "epistemic_type": epistemic_type,
                "evidence_ids": evidence_ids,
            }
        )
    return normalized


def _parse_time(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise PromotionProfileValidationError(f"{field_name} 必须是带时区的时间。")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise PromotionProfileValidationError(f"{field_name} 格式无效。") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PromotionProfileValidationError(f"{field_name} 必须带时区。")
    return parsed


def _validate_capacity(
    value: Any,
    *,
    evidence: dict[str, str],
    confirmed: bool,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PromotionProfileValidationError("capacity_snapshot 必须是对象。")
    status = value.get("status")
    if status not in {"AVAILABLE", "CONSTRAINED", "UNAVAILABLE", "UNKNOWN"}:
        raise PromotionProfileValidationError("capacity_snapshot.status 无效。")
    if not confirmed:
        if value != {"status": "UNKNOWN"}:
            raise PromotionProfileValidationError("AI 草稿不得声明产能。")
        return {"status": "UNKNOWN"}
    if status in {"UNKNOWN", "CONSTRAINED", "UNAVAILABLE"}:
        if value != {"status": status}:
            raise PromotionProfileValidationError(
                "UNKNOWN、CONSTRAINED 或 UNAVAILABLE 产能不得夹带未取证字段。"
            )
        return dict(value)

    allowed_keys = {
        "status",
        "quantity",
        "unit",
        "period",
        "horizon_days",
        "source_ref",
        "as_of",
        "valid_until",
    }
    if not set(value).issubset(allowed_keys):
        raise PromotionProfileValidationError("AVAILABLE 产能包含未批准字段。")

    quantity = value.get("quantity")
    unit = value.get("unit")
    period = value.get("period")
    horizon_days = value.get("horizon_days")
    if (
        not isinstance(quantity, (int, float))
        or isinstance(quantity, bool)
        or quantity <= 0
        or not isinstance(unit, str)
        or not unit.strip()
        or not (
            (isinstance(period, str) and period.strip())
            or (isinstance(horizon_days, (int, float)) and horizon_days > 0)
        )
    ):
        raise PromotionProfileValidationError("AVAILABLE 产能必须包含数量、单位和周期。")
    source_ref = value.get("source_ref")
    if not isinstance(source_ref, str) or not source_ref.startswith("evidence:"):
        raise PromotionProfileValidationError("产能源必须绑定固定 Evidence。")
    source_evidence_id = source_ref.removeprefix("evidence:")
    if source_evidence_id not in evidence:
        raise PromotionProfileValidationError("产能源 Evidence 不属于固定快照。")
    as_of = _parse_time(value.get("as_of"), field_name="capacity_snapshot.as_of")
    valid_until = _parse_time(
        value.get("valid_until"),
        field_name="capacity_snapshot.valid_until",
    )
    now = timezone.now()
    if (
        as_of > now
        or valid_until <= now
        or valid_until <= as_of
        or now - as_of > MAX_CAPACITY_VALIDITY
        or valid_until - as_of > MAX_CAPACITY_VALIDITY
    ):
        raise PromotionProfileValidationError("产能时间窗无效或超过 90 天。")
    return dict(value)


def _validate_certification(
    value: Any,
    *,
    evidence: dict[str, str],
    confirmed: bool,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PromotionProfileValidationError("certification_snapshot 必须是对象。")
    if not confirmed:
        expected = {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
            "external_claim_allowed": False,
        }
        if value != expected:
            raise PromotionProfileValidationError("AI 草稿不得声明认证外发许可。")
        return dict(value)
    if value.get("scope_known") is not True:
        raise PromotionProfileValidationError("认证范围必须明确。")
    outbound_allowed = value.get("external_claim_allowed")
    if value.get("claim_policy") == "NO_CLAIM":
        if value != {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
            "external_claim_allowed": False,
        }:
            raise PromotionProfileValidationError("NO_CLAIM 认证策略不得包含认证声明或矛盾许可。")
        return dict(value)
    if outbound_allowed is False:
        raise PromotionProfileValidationError("禁用认证外发时必须使用 NO_CLAIM。")
    if outbound_allowed is not True:
        raise PromotionProfileValidationError("认证外发策略必须明确允许或禁止。")
    if set(value) != {
        "scope_known",
        "claim_policy",
        "external_claim_allowed",
        "outbound_scopes",
        "evidence_ids",
    }:
        raise PromotionProfileValidationError("认证外发对象包含缺失或未批准字段。")
    scopes = value.get("outbound_scopes")
    if not (
        (isinstance(scopes, list) and scopes and all(str(item).strip() for item in scopes))
        or (isinstance(scopes, dict) and bool(scopes))
    ):
        raise PromotionProfileValidationError("认证外发必须明确适用范围。")
    evidence_ids = value.get("evidence_ids")
    if (
        not isinstance(evidence_ids, list)
        or not evidence_ids
        or len(evidence_ids) != len(set(map(str, evidence_ids)))
        or any(str(item) not in evidence for item in evidence_ids)
    ):
        raise PromotionProfileValidationError("认证外发必须绑定固定 Evidence。")
    return dict(value)


def _validate_profile_document(
    document: Any,
    *,
    source_snapshot: CatalogProductSnapshot,
    confirmed: bool,
) -> dict[str, Any]:
    if not isinstance(document, dict) or set(document) != PROFILE_DOCUMENT_KEYS:
        raise PromotionProfileValidationError(
            "推广档案必须且只能包含 applications、technical_constraints、capacity_snapshot、"
            "certification_snapshot 和 cta_capabilities。"
        )
    evidence = _evidence_map(source_snapshot)
    allowed_types = TRACEABLE_EPISTEMIC_TYPES if confirmed else DRAFT_EPISTEMIC_TYPES
    applications = _validate_fact_list(
        document["applications"],
        field_name="applications",
        evidence=evidence,
        allowed_epistemic_types=allowed_types,
        require_non_empty=confirmed,
    )
    technical = _validate_fact_list(
        document["technical_constraints"],
        field_name="technical_constraints",
        evidence=evidence,
        allowed_epistemic_types=allowed_types,
        require_non_empty=confirmed,
    )
    ctas = document["cta_capabilities"]
    if not isinstance(ctas, list) or len(ctas) != len(set(ctas)):
        raise PromotionProfileValidationError("cta_capabilities 必须是无重复列表。")
    if any(item not in SAFE_CTA_CAPABILITIES for item in ctas):
        raise PromotionProfileValidationError("包含未批准的 CTA 类型。")
    if confirmed and not ctas:
        raise PromotionProfileValidationError("至少需要一种安全 CTA。")
    return {
        "applications": applications,
        "technical_constraints": technical,
        "capacity_snapshot": _validate_capacity(
            document["capacity_snapshot"],
            evidence=evidence,
            confirmed=confirmed,
        ),
        "certification_snapshot": _validate_certification(
            document["certification_snapshot"],
            evidence=evidence,
            confirmed=confirmed,
        ),
        "cta_capabilities": list(ctas),
    }


def _load_ai_lineage(
    *,
    organization,
    generation_job_id,
    model_run_id,
) -> tuple[GenerationJob | None, ModelRun | None]:
    generation_job = None
    model_run = None
    if generation_job_id is not None:
        generation_job = GenerationJob.objects.filter(
            organization=organization,
            id=generation_job_id,
        ).first()
        if generation_job is None:
            raise PromotionProfileValidationError("AI GenerationJob 不属于当前组织。")
    if model_run_id is not None:
        model_run = ModelRun.objects.filter(
            organization=organization,
            id=model_run_id,
        ).first()
        if model_run is None:
            raise PromotionProfileValidationError("AI ModelRun 不属于当前组织。")
    if (
        generation_job is not None
        and model_run is not None
        and model_run.job_id != generation_job.id
    ):
        raise PromotionProfileValidationError("ModelRun 与 GenerationJob 谱系不一致。")
    return generation_job, model_run


def _current_head(product: Product) -> CatalogProductSnapshot | None:
    head = (
        CatalogProductSnapshotHead.objects.select_related("snapshot")
        .filter(product=product)
        .first()
    )
    return head.snapshot if head is not None else None


def current_product_truth_hash(product: Product) -> str | None:
    from .catalog_portfolio import product_truth_hash

    current = (
        Product.objects.select_related("organization", "category")
        .prefetch_related("evidences", "attributes", "assets")
        .filter(id=product.id, organization_id=product.organization_id)
        .first()
    )
    return product_truth_hash(current) if current is not None else None


def _source_has_not_drifted(profile: ProductPromotionProfile) -> bool:
    head = _current_head(profile.product)
    allowed_snapshot_ids = {profile.source_catalog_snapshot_id}
    if profile.published_catalog_snapshot_id:
        allowed_snapshot_ids.add(profile.published_catalog_snapshot_id)
    if head is None or head.id not in allowed_snapshot_ids:
        return False
    return current_product_truth_hash(profile.product) == profile.source_truth_hash


def create_profile_draft(
    *,
    organization,
    product_id,
    draft_document,
    claims,
    actor,
    generation_job_id=None,
    model_run_id=None,
    prompt_version="",
    idempotency_key="",
    expected_source_snapshot_id=None,
    expected_source_truth_hash="",
) -> ProductPromotionProfile:
    from .catalog_portfolio import ensure_catalog_product_snapshot

    if actor is not None:
        _require_enterprise_actor(
            organization=organization,
            actor=actor,
            allowed_roles=PROFILE_AUTHOR_ROLES,
        )
    with transaction.atomic():
        product = (
            Product.objects.select_for_update()
            .select_related("organization")
            .get(organization=organization, id=product_id)
        )
        if product.status not in {ProductStatus.ACTIVE, ProductStatus.PAUSED}:
            raise PromotionProfileConflict("只有已发布或暂停的产品可以生成推广档案。")
        generation_job, model_run = _load_ai_lineage(
            organization=organization,
            generation_job_id=generation_job_id,
            model_run_id=model_run_id,
        )
        if (generation_job is None) != (model_run is None):
            raise PromotionProfileValidationError("AI 草稿必须同时绑定 GenerationJob 与 ModelRun。")
        if generation_job is not None and (
            generation_job.logical_task != "promotion_profile_draft"
            or model_run.logical_task != "promotion_profile_draft"
            or model_run.schema_valid is not True
            or generation_job.status != "RUNNING"
            or str(generation_job.input_payload.get("product_id")) != str(product.id)
            or str(model_run.request_metadata.get("product_id")) != str(product.id)
            or model_run.prompt_version != prompt_version
            or (idempotency_key and generation_job.idempotency_key != idempotency_key)
        ):
            raise PromotionProfileValidationError(
                "AI 谱系任务、产品或 Schema 校验结果与推广草稿不一致。"
            )
        if actor is None and (generation_job is None or model_run is None):
            raise PromotionProfileValidationError("无人工 actor 的草稿必须绑定完整 AI 谱系。")
        if actor is None and (
            expected_source_snapshot_id is None or not expected_source_truth_hash
        ):
            raise PromotionProfileValidationError("AI 草稿必须绑定模型读取前冻结的产品快照。")
        if idempotency_key:
            existing = ProductPromotionProfile.objects.filter(
                organization=organization,
                product=product,
                idempotency_key=idempotency_key,
            ).first()
            if existing is not None:
                return existing

        source_snapshot, _, _ = ensure_catalog_product_snapshot(product_id=product.id)
        if source_snapshot is None:
            raise PromotionProfileConflict("产品尚无可冻结的 Catalog ProductSnapshot。")
        source_truth_hash = current_product_truth_hash(product)
        if not source_truth_hash:
            raise PromotionProfileConflict("无法计算当前产品事实哈希。")
        if expected_source_snapshot_id is not None and str(source_snapshot.id) != str(
            expected_source_snapshot_id
        ):
            raise PromotionProfileConflict("模型读取后产品快照已变化，必须重新生成草稿。")
        if expected_source_truth_hash and source_truth_hash != expected_source_truth_hash:
            raise PromotionProfileConflict("模型读取后产品事实或 Evidence 已变化。")
        if generation_job is not None and (
            str(model_run.request_metadata.get("source_snapshot_id") or "")
            != str(source_snapshot.id)
            or model_run.request_metadata.get("source_snapshot_content_hash")
            != source_snapshot.content_hash
            or model_run.request_metadata.get("source_truth_hash") != source_truth_hash
        ):
            raise PromotionProfileValidationError("ModelRun 未绑定当前冻结产品事实。")
        if generation_job is not None:
            expected_evidence_refs = sorted(
                (
                    {
                        "evidence_id": evidence_id,
                        "content_hash": content_hash,
                    }
                    for evidence_id, content_hash in _evidence_map(source_snapshot).items()
                ),
                key=lambda item: item["evidence_id"],
            )
            request_evidence_refs = sorted(
                model_run.request_metadata.get("evidence_refs") or [],
                key=lambda item: (
                    str(item.get("evidence_id") or "") if isinstance(item, dict) else ""
                ),
            )
            if request_evidence_refs != expected_evidence_refs:
                raise PromotionProfileValidationError("ModelRun Evidence 哈希谱系不完整。")
        normalized_document = _validate_profile_document(
            draft_document,
            source_snapshot=source_snapshot,
            confirmed=False,
        )
        evidence = _evidence_map(source_snapshot)
        if not isinstance(claims, list):
            raise PromotionProfileValidationError("claims 必须是列表。")
        seen_claims: set[tuple[str, str]] = set()
        normalized_claims = []
        referenced_evidence_ids = _document_evidence_ids(normalized_document)
        for ordinal, item in enumerate(claims, start=1):
            if not isinstance(item, dict):
                raise PromotionProfileValidationError("Claim 草稿结构无效。")
            claim_key = str(item.get("claim_key") or "").strip()
            language = str(item.get("language") or "zh-CN").strip()
            claim_type = item.get("claim_type")
            draft_text = str(item.get("draft_text") or "").strip()
            identity = (claim_key, language)
            if (
                not claim_key
                or identity in seen_claims
                or claim_type not in OutboundClaimType.values
                or not draft_text
            ):
                raise PromotionProfileValidationError("Claim key、类型、语言或文本无效。")
            evidence_refs = _normalized_evidence_refs(item.get("evidence_refs"), evidence)
            if not evidence_refs:
                raise PromotionProfileValidationError("每条 Claim 候选必须绑定 Evidence。")
            seen_claims.add(identity)
            referenced_evidence_ids.update(reference["evidence_id"] for reference in evidence_refs)
            normalized_claims.append(
                {
                    "ordinal": ordinal,
                    "claim_key": claim_key,
                    "claim_type": claim_type,
                    "language": language,
                    "draft_text": draft_text,
                    "evidence_refs": evidence_refs,
                }
            )
        _require_valid_evidence_provenance(product, referenced_evidence_ids)

        latest = (
            ProductPromotionProfile.objects.filter(product=product).order_by("-version").first()
        )
        profile = ProductPromotionProfile(
            organization=organization,
            product=product,
            version=(latest.version + 1 if latest else 1),
            supersedes=latest,
            source_catalog_snapshot=source_snapshot,
            source_truth_hash=source_truth_hash,
            schema_version=PROMOTION_PROFILE_SCHEMA_VERSION,
            draft_document=normalized_document,
            draft_hash=_promotion_content_hash(normalized_document),
            status=ProductPromotionProfileStatus.AI_DRAFT,
            generation_job=generation_job,
            model_run=model_run,
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            created_by=actor,
        )
        try:
            profile.full_clean()
            profile.save()
            for item in normalized_claims:
                claim = OutboundClaim(
                    organization=organization,
                    profile=profile,
                    draft_hash=_promotion_content_hash(item["draft_text"]),
                    status=OutboundClaimStatus.AI_DRAFT,
                    model_run=model_run,
                    **item,
                )
                claim.full_clean()
                claim.save()
        except DjangoValidationError as error:
            raise _validation_error(error) from error
        except IntegrityError as error:
            raise PromotionProfileConflict("并发创建了相同推广档案版本，请重试。") from error
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.promotion_profile_draft_created",
            entity_type="ProductPromotionProfile",
            entity_id=profile.id,
            after=json_safe(
                {
                    "product_id": product.id,
                    "version": profile.version,
                    "source_snapshot_id": source_snapshot.id,
                    "source_truth_hash": source_truth_hash,
                    "claim_count": len(normalized_claims),
                    "ai_generated": actor is None,
                }
            ),
        )
        return profile


def submit_profile(*, organization, profile_id, actor) -> ProductPromotionProfile:
    _require_enterprise_actor(
        organization=organization,
        actor=actor,
        allowed_roles=PROFILE_AUTHOR_ROLES,
    )
    with transaction.atomic():
        identity = ProductPromotionProfile.objects.only("product_id").get(
            organization=organization,
            id=profile_id,
        )
        Product.objects.select_for_update().get(
            organization=organization,
            id=identity.product_id,
        )
        profile = (
            ProductPromotionProfile.objects.select_for_update(of=("self",))
            .select_related("product", "source_catalog_snapshot")
            .get(organization=organization, id=profile_id)
        )
        if profile.status == ProductPromotionProfileStatus.PENDING_CONFIRMATION:
            return profile
        if profile.status != ProductPromotionProfileStatus.AI_DRAFT:
            raise PromotionProfileConflict("只有 AI_DRAFT 可以提交确认。")
        if not _source_has_not_drifted(profile):
            raise PromotionProfileConflict("产品事实已变化，必须重新生成推广草稿。")
        if not profile.outbound_claims.exists():
            raise PromotionProfileValidationError("没有可确认 Claim；请先补充企业事实和 Evidence。")
        profile.status = ProductPromotionProfileStatus.PENDING_CONFIRMATION
        profile.submitted_at = timezone.now()
        try:
            profile.full_clean()
            profile.save(update_fields=["status", "submitted_at", "updated_at"])
        except DjangoValidationError as error:
            raise _validation_error(error) from error
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.promotion_profile_submitted",
            entity_type="ProductPromotionProfile",
            entity_id=profile.id,
            after={"status": profile.status},
        )
        return profile


def _claim_text_allowed(
    *,
    claim: OutboundClaim,
    text: str,
    certification: dict[str, Any],
) -> bool:
    if any(marker in text for marker in PROHIBITED_COMMITMENT_MARKERS):
        return False
    if claim.claim_type == OutboundClaimType.CERTIFICATION:
        outbound_allowed = certification.get(
            "external_claim_allowed",
            certification.get("outbound_claim_allowed"),
        )
        return outbound_allowed is True and certification.get("claim_policy") != "NO_CLAIM"
    return True


def confirm_profile(
    *,
    organization,
    profile_id,
    confirmed_document,
    claim_decisions,
    actor,
) -> ProductPromotionProfile:
    _require_enterprise_actor(
        organization=organization,
        actor=actor,
        allowed_roles=PROFILE_APPROVER_ROLES,
    )
    with transaction.atomic():
        identity = ProductPromotionProfile.objects.only("product_id").get(
            organization=organization,
            id=profile_id,
        )
        Product.objects.select_for_update().get(
            organization=organization,
            id=identity.product_id,
        )
        profile = (
            ProductPromotionProfile.objects.select_for_update(of=("self",))
            .select_related("product", "source_catalog_snapshot")
            .get(organization=organization, id=profile_id)
        )
        if profile.status == ProductPromotionProfileStatus.CONFIRMED:
            raise PromotionProfileConflict("推广档案已经确认，不能用新请求覆盖确认结果。")
        if profile.status != ProductPromotionProfileStatus.PENDING_CONFIRMATION:
            raise PromotionProfileConflict("只有待确认推广档案可以确认。")
        if not _source_has_not_drifted(profile):
            raise PromotionProfileConflict("产品事实已变化，必须重新生成推广草稿。")
        document = _validate_profile_document(
            confirmed_document,
            source_snapshot=profile.source_catalog_snapshot,
            confirmed=True,
        )
        _require_valid_evidence_provenance(
            profile.product,
            _document_evidence_ids(document)
            | {
                str(reference["evidence_id"])
                for claim in profile.outbound_claims.all()
                for reference in claim.evidence_refs
            },
        )
        if not isinstance(claim_decisions, list):
            raise PromotionProfileValidationError("claim_decisions 必须是列表。")
        claims = list(profile.outbound_claims.select_for_update().order_by("ordinal"))
        decisions: dict[str, dict[str, Any]] = {}
        for decision in claim_decisions:
            if not isinstance(decision, dict):
                raise PromotionProfileValidationError("Claim 决议结构无效。")
            claim_id = str(decision.get("claim_id") or "")
            if not claim_id or claim_id in decisions:
                raise PromotionProfileValidationError("Claim 决议缺失或重复。")
            decisions[claim_id] = decision
        if set(decisions) != {str(claim.id) for claim in claims}:
            raise PromotionProfileValidationError("必须对每一条 Claim 明确批准或拒绝。")

        now = timezone.now()
        approved = 0
        for claim in claims:
            decision = decisions[str(claim.id)]
            action = decision.get("decision")
            if action == "APPROVE":
                text = str(decision.get("confirmed_text") or "").strip()
                if not text:
                    raise PromotionProfileValidationError("批准 Claim 必须提交最终外发表述。")
                if not _claim_text_allowed(
                    claim=claim,
                    text=text,
                    certification=document["certification_snapshot"],
                ):
                    raise PromotionProfileValidationError(
                        "Claim 包含价格、交期承诺或未经授权的认证表述。"
                    )
                claim.status = OutboundClaimStatus.CONFIRMED
                claim.confirmed_text = text
                claim.confirmed_hash = _promotion_content_hash(text)
                claim.confirmed_by = actor
                claim.confirmed_at = now
                approved += 1
                fields = [
                    "status",
                    "confirmed_text",
                    "confirmed_hash",
                    "confirmed_by",
                    "confirmed_at",
                    "updated_at",
                ]
            elif action == "REJECT":
                claim.status = OutboundClaimStatus.REJECTED
                claim.rejected_by = actor
                claim.rejected_at = now
                claim.rejection_reason = str(decision.get("reason") or "")[:240]
                fields = [
                    "status",
                    "rejected_by",
                    "rejected_at",
                    "rejection_reason",
                    "updated_at",
                ]
            else:
                raise PromotionProfileValidationError("Claim 决议必须为 APPROVE 或 REJECT。")
            try:
                claim.full_clean()
                claim.save(update_fields=fields)
            except DjangoValidationError as error:
                raise _validation_error(error) from error
        if approved < 1:
            raise PromotionProfileValidationError("至少需要批准一条有 Evidence 的 Claim。")

        profile.confirmed_document = document
        profile.confirmed_hash = _promotion_content_hash(document)
        profile.confirmed_by = actor
        profile.confirmed_at = now
        profile.status = ProductPromotionProfileStatus.CONFIRMED
        try:
            profile.full_clean()
            profile.save(
                update_fields=[
                    "confirmed_document",
                    "confirmed_hash",
                    "confirmed_by",
                    "confirmed_at",
                    "status",
                    "updated_at",
                ]
            )
        except DjangoValidationError as error:
            raise _validation_error(error) from error
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.promotion_profile_confirmed",
            entity_type="ProductPromotionProfile",
            entity_id=profile.id,
            after={"status": profile.status, "approved_claim_count": approved},
        )
        return profile


def _publish_gate(profile: ProductPromotionProfile) -> None:
    source = profile.source_catalog_snapshot.content
    commercial = source.get("commercial_constraints", {})
    asset_summary = source.get("asset_summary", {})
    if commercial.get("constraints_known") is not True:
        raise PromotionProfileValidationError("MOQ、交期和允许地区尚未形成可追溯商业边界。")
    if (
        asset_summary.get("page_payload_ready") is not True
        or asset_summary.get("public_qa_passed_image_count", 0) < 1
    ):
        raise PromotionProfileValidationError("没有可用于客户页面的已审核公开图片。")
    claims = list(profile.outbound_claims.all())
    if not claims or any(
        claim.status not in {OutboundClaimStatus.CONFIRMED, OutboundClaimStatus.REJECTED}
        for claim in claims
    ):
        raise PromotionProfileValidationError("所有 Claim 必须已明确批准或拒绝。")
    if not any(claim.status == OutboundClaimStatus.CONFIRMED for claim in claims):
        raise PromotionProfileValidationError("至少需要一条批准 Claim。")


def publish_profile(*, organization, profile_id, actor) -> ProductPromotionProfile:
    from .catalog_portfolio import ensure_catalog_product_snapshot

    _require_enterprise_actor(
        organization=organization,
        actor=actor,
        allowed_roles=PROFILE_APPROVER_ROLES,
    )
    with transaction.atomic():
        identity = ProductPromotionProfile.objects.only("product_id").get(
            organization=organization,
            id=profile_id,
        )
        product = Product.objects.select_for_update().get(
            organization=organization,
            id=identity.product_id,
        )
        profile = (
            ProductPromotionProfile.objects.select_for_update(of=("self",))
            .select_related("product", "source_catalog_snapshot", "published_catalog_snapshot")
            .prefetch_related("outbound_claims")
            .get(organization=organization, id=profile_id)
        )
        profile.product = product
        if profile.status == ProductPromotionProfileStatus.PUBLISHED:
            head = _current_head(product)
            if (
                profile.published_by_id != actor.id
                or profile.published_catalog_snapshot_id is None
                or head is None
                or head.id != profile.published_catalog_snapshot_id
                or not _source_has_not_drifted(profile)
            ):
                raise PromotionProfileConflict("已发布结果不再满足当前快照与幂等条件。")
            return profile
        if profile.status != ProductPromotionProfileStatus.CONFIRMED:
            raise PromotionProfileConflict("只有已确认推广档案可以发布。")
        if product.status != ProductStatus.ACTIVE:
            raise PromotionProfileConflict("产品必须处于 ACTIVE 才能发布推广档案。")

        current_snapshot, _, _ = ensure_catalog_product_snapshot(product_id=product.id)
        if (
            current_snapshot is None
            or current_snapshot.id != profile.source_catalog_snapshot_id
            or not _source_has_not_drifted(profile)
        ):
            raise PromotionProfileConflict("产品事实或 Evidence 已变化，必须重新确认推广档案。")
        _validate_profile_document(
            profile.confirmed_document,
            source_snapshot=profile.source_catalog_snapshot,
            confirmed=True,
        )
        _publish_gate(profile)

        now = timezone.now()
        old_profiles = list(
            ProductPromotionProfile.objects.select_for_update()
            .filter(product=product, status=ProductPromotionProfileStatus.PUBLISHED)
            .exclude(id=profile.id)
            .order_by("id")
        )
        for old in old_profiles:
            old.status = ProductPromotionProfileStatus.SUPERSEDED
            old.terminal_reason = f"superseded_by:{profile.id}"
            old.full_clean()
            old.save(update_fields=["status", "terminal_reason", "updated_at"])
            old.outbound_claims.filter(status=OutboundClaimStatus.PUBLISHED).update(
                status=OutboundClaimStatus.SUPERSEDED,
                updated_at=now,
            )

        profile.status = ProductPromotionProfileStatus.PUBLISHED
        profile.published_by = actor
        profile.published_at = now
        profile.full_clean()
        profile.save(update_fields=["status", "published_by", "published_at", "updated_at"])
        profile.outbound_claims.filter(status=OutboundClaimStatus.CONFIRMED).update(
            status=OutboundClaimStatus.PUBLISHED,
            published_at=now,
            updated_at=now,
        )
        snapshot, created, _ = ensure_catalog_product_snapshot(product_id=product.id)
        if snapshot is None or not created:
            raise PromotionProfileConflict("推广档案未能形成新的不可变 ProductSnapshot。")
        if not snapshot.content.get("approved_claims"):
            raise PromotionProfileConflict("推广档案投影失败，已回滚发布。")
        profile.published_catalog_snapshot = snapshot
        profile.full_clean()
        profile.save(update_fields=["published_catalog_snapshot", "updated_at"])
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.promotion_profile_published",
            entity_type="ProductPromotionProfile",
            entity_id=profile.id,
            after=json_safe(
                {
                    "status": profile.status,
                    "published_catalog_snapshot_id": snapshot.id,
                    "snapshot_version": snapshot.snapshot_version,
                }
            ),
        )
        # The profile was loaded with prefetched claims before the bulk status
        # transition above. Refreshing clears that cache so the API response
        # cannot report a PUBLISHED profile with stale CONFIRMED claims.
        profile.refresh_from_db()
        return profile


def withdraw_profile(
    *,
    organization,
    profile_id,
    actor,
    reason="",
) -> ProductPromotionProfile:
    from .catalog_portfolio import ensure_catalog_product_snapshot

    _require_enterprise_actor(
        organization=organization,
        actor=actor,
        allowed_roles=PROFILE_APPROVER_ROLES,
    )
    with transaction.atomic():
        identity = ProductPromotionProfile.objects.only("product_id").get(
            organization=organization,
            id=profile_id,
        )
        product = Product.objects.select_for_update().get(
            organization=organization,
            id=identity.product_id,
        )
        profile = (
            ProductPromotionProfile.objects.select_for_update(of=("self",))
            .select_related("product", "source_catalog_snapshot", "published_catalog_snapshot")
            .get(organization=organization, id=profile_id)
        )
        profile.product = product
        if profile.status == ProductPromotionProfileStatus.WITHDRAWN:
            if (
                profile.withdrawn_by_id != actor.id
                or profile.terminal_reason != str(reason or "")[:240]
            ):
                raise PromotionProfileConflict("推广档案已被不同请求撤回。")
            return profile
        if profile.status != ProductPromotionProfileStatus.PUBLISHED:
            raise PromotionProfileConflict("只有已发布推广档案可以撤回。")
        now = timezone.now()
        profile.status = ProductPromotionProfileStatus.WITHDRAWN
        profile.withdrawn_by = actor
        profile.withdrawn_at = now
        profile.terminal_reason = str(reason or "")[:240]
        profile.full_clean()
        profile.save(
            update_fields=[
                "status",
                "withdrawn_by",
                "withdrawn_at",
                "terminal_reason",
                "updated_at",
            ]
        )
        profile.outbound_claims.filter(status=OutboundClaimStatus.PUBLISHED).update(
            status=OutboundClaimStatus.WITHDRAWN,
            updated_at=now,
        )
        snapshot, created, _ = ensure_catalog_product_snapshot(product_id=profile.product_id)
        if snapshot is None or not created or snapshot.content.get("approved_claims"):
            raise PromotionProfileConflict("撤回未能形成 fail-closed ProductSnapshot。")
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.promotion_profile_withdrawn",
            entity_type="ProductPromotionProfile",
            entity_id=profile.id,
            after=json_safe(
                {
                    "status": profile.status,
                    "reason": profile.terminal_reason,
                    "catalog_snapshot_id": snapshot.id,
                }
            ),
        )
        return profile


def published_profile_projection(
    product: Product,
    *,
    evidence_bundle: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return the only promotion material permitted to cross the v1 boundary."""

    profile = (
        ProductPromotionProfile.objects.filter(
            organization=product.organization,
            product=product,
            status=ProductPromotionProfileStatus.PUBLISHED,
        )
        .select_related("product", "source_catalog_snapshot", "published_catalog_snapshot")
        .prefetch_related("outbound_claims")
        .first()
    )
    if profile is None or not _source_has_not_drifted(profile):
        return None
    if profile.confirmed_document is None:
        return None
    if profile.confirmed_hash != _promotion_content_hash(profile.confirmed_document):
        return None
    if evidence_bundle is None:
        from .catalog_portfolio import _build_evidence_bundle

        evidence_bundle = _build_evidence_bundle(product)
    try:
        current_evidence = _validated_evidence_bundle_map(evidence_bundle)
        source_evidence = _evidence_map(profile.source_catalog_snapshot)
        document = _validate_profile_document(
            profile.confirmed_document,
            source_snapshot=profile.source_catalog_snapshot,
            confirmed=True,
        )
    except PromotionProfileValidationError:
        return None
    if any(
        current_evidence.get(evidence_id) != source_evidence.get(evidence_id)
        for evidence_id in _document_evidence_ids(document)
    ):
        return None
    claims = []
    for claim in profile.outbound_claims.all():
        if claim.status != OutboundClaimStatus.PUBLISHED:
            continue
        if (
            not claim.confirmed_text
            or claim.confirmed_hash != _promotion_content_hash(claim.confirmed_text)
            or claim.draft_hash != _promotion_content_hash(claim.draft_text)
        ):
            return None
        for reference in claim.evidence_refs:
            evidence_id = str(reference.get("evidence_id") or "")
            reference_hash = str(reference.get("content_hash") or "")
            if (
                source_evidence.get(evidence_id) != reference_hash
                or current_evidence.get(evidence_id) != reference_hash
            ):
                return None
        claims.append(
            {
                "claim_id": str(claim.id),
                "key": claim.claim_key,
                "text": claim.confirmed_text,
                "evidence_ids": [str(item["evidence_id"]) for item in claim.evidence_refs],
                "approval_scope": "OUTBOUND",
            }
        )
    if not claims:
        return None
    return {
        "approved_claims": claims,
        "applications": document["applications"],
        "technical_constraints": document["technical_constraints"],
        "capacity_snapshot": document["capacity_snapshot"],
        "certification_snapshot": document["certification_snapshot"],
        "cta_capabilities": document["cta_capabilities"],
    }
