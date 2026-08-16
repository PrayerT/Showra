"""Production-equivalent Growth managed Showra pages.

The Catalog owns the immutable product truth and the public page renderer.  Growth
may ask it to materialize a controlled, tenant-bound page, but it may not mutate
Catalog facts.  This module therefore freezes the exact approved Claim projection
used by a page version and keeps the opaque access link outside that content hash.
"""

from __future__ import annotations

import secrets
import uuid
from copy import deepcopy
from enum import StrEnum
from typing import Any

from django.db import models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.assets.models import Asset
from domains.common.api import idempotent_create
from domains.products.catalog_auth import (
    CatalogGrowthPageWritePermission,
    CatalogServiceTokenAuthentication,
)
from domains.products.catalog_portfolio import (
    canonicalize,
    normalized_content_hash,
    prefixed_content_hash,
    snapshot_contract_document,
)
from domains.products.models import (
    CatalogProductSnapshot,
    CatalogPublicationStatus,
    ProductStatus,
)

from .access import public_page_state
from .models import (
    ShareLink,
    ShareLinkSource,
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)

GROWTH_PAGE_CONFIGURATION_KEY = "_growth_managed"
GROWTH_PAGE_CONTRACT_VERSION = "1.0"
CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION = "2.0"
CONTROLLED_PRIVATE_PAGE_SUBJECT_TYPE = "CONTROLLED_PRIVATE_PAGE_CASE"
CONTROLLED_PRIVATE_PAGE_VARIANT = "CONTROLLED_PRIVATE_PAGE_CASE_V1"
GROWTH_PAGE_VARIANT = "GROWTH_PERSONALIZED_V1"
GROWTH_PAGE_PROVIDER_ID = "showra-catalog-pages-v1"
SUPPORTED_GROWTH_PAGE_TEMPLATES = {"sintera-pm-dfm-v1"}
GROWTH_PRODUCT_CATALOG_CONTRACT_VERSION = "3.0"
GROWTH_PRODUCT_CATALOG_TEMPLATE = "sintera-pm-product-catalog-v1"
GROWTH_PRODUCT_CATALOG_VARIANT = "PRODUCT_CATALOG_V1"


class GrowthPageCtaIntent(StrEnum):
    TECHNICAL_REQUIREMENTS = "TECHNICAL_REQUIREMENTS"
    DRAWING_REVIEW = "DRAWING_REVIEW"
    SAMPLE_REQUEST = "SAMPLE_REQUEST"


_GROWTH_PAGE_CTA_CAPABILITY = {
    GrowthPageCtaIntent.DRAWING_REVIEW: "DRAWING_UPLOAD",
    GrowthPageCtaIntent.SAMPLE_REQUEST: "SAMPLE_REQUEST",
}


class GrowthPageIntegrityError(APIException):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code = "GROWTH_PAGE_INTEGRITY_ERROR"
    default_detail = "Growth 页面版本完整性校验失败。"


class GrowthPageConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "GROWTH_PAGE_STATE_CONFLICT"
    default_detail = "Growth 页面当前状态不允许执行该操作。"


class GrowthPageScopeMismatch(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "GROWTH_PAGE_SCOPE_MISMATCH"
    default_detail = "Growth 页面不属于请求声明的组织或执行模式。"


class GrowthManagedPageMutationDenied(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "GROWTH_PAGE_MANAGED_EXTERNALLY"
    default_detail = "该页面由 Growth 管理，只能通过 Growth 页面接口变更。"


class GrowthPageModuleSerializer(serializers.Serializer):
    module_key = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    heading = serializers.CharField(min_length=1, max_length=500)
    body = serializers.CharField(min_length=1, max_length=4000)
    evidence_refs = serializers.ListField(
        child=serializers.CharField(min_length=1, max_length=160),
        min_length=1,
        max_length=16,
    )

    def validate_evidence_refs(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("evidence_refs 不能重复。")
        return values


class GrowthPageCreateSerializer(serializers.Serializer):
    contract_version = serializers.ChoiceField(
        choices=[GROWTH_PAGE_CONTRACT_VERSION],
        default=GROWTH_PAGE_CONTRACT_VERSION,
    )
    execution_mode = serializers.ChoiceField(choices=["SANDBOX", "LIVE"])
    scenario_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
        max_length=160,
        required=False,
        allow_null=True,
    )
    growth_organization_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    journey_id = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    campaign_id = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=120)
    product_snapshot_id = serializers.UUIDField()
    template_version = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    approved_claim_refs = serializers.ListField(
        child=serializers.CharField(min_length=1, max_length=160),
        min_length=1,
        max_length=32,
    )
    modules = GrowthPageModuleSerializer(many=True, min_length=1, max_length=16)
    logical_operation_id = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    action_version = serializers.IntegerField(min_value=1)
    recipient_name = serializers.CharField(min_length=1, max_length=255)
    recipient_label = serializers.CharField(required=False, allow_blank=True, max_length=255)
    language = serializers.ChoiceField(choices=["zh-CN", "en"], default="zh-CN")
    cta_intent = serializers.ChoiceField(
        choices=[item.value for item in GrowthPageCtaIntent],
        required=False,
        allow_null=True,
    )
    expires_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate_approved_claim_refs(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("approved_claim_refs 不能重复。")
        return values

    def validate_modules(self, values):
        keys = [item["module_key"] for item in values]
        if len(keys) != len(set(keys)):
            raise serializers.ValidationError("module_key 不能重复。")
        return values

    def validate(self, attrs):
        mode = attrs["execution_mode"]
        scenario_id = attrs.get("scenario_id")
        if mode == "LIVE" and scenario_id is not None:
            raise serializers.ValidationError({"scenario_id": "LIVE 页面不能携带场景标识。"})
        if mode == "SANDBOX" and scenario_id is None:
            raise serializers.ValidationError({"scenario_id": "SANDBOX 页面必须携带场景标识。"})
        if attrs["template_version"] not in SUPPORTED_GROWTH_PAGE_TEMPLATES:
            raise serializers.ValidationError(
                {"template_version": "当前 Showra 页面模板不受支持。"}
            )
        expires_at = attrs.get("expires_at")
        if expires_at is not None and expires_at <= timezone.now():
            raise serializers.ValidationError({"expires_at": "页面过期时间必须晚于当前时间。"})
        return attrs


class GrowthProductCatalogCreateSerializer(serializers.Serializer):
    """S2S body for a multi-product 产品图册 (product catalog) page.

    Unlike the personalized/controlled-private pages, this is a Catalog-native
    product brochure: it carries several frozen product snapshots and a
    deterministic catalog configuration (hero/CTA/trust), never Growth-authored
    modules or qualification disclaimers.
    """

    contract_version = serializers.ChoiceField(
        choices=[GROWTH_PRODUCT_CATALOG_CONTRACT_VERSION]
    )
    execution_mode = serializers.ChoiceField(choices=["LIVE"])
    growth_organization_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    journey_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    campaign_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=120
    )
    recipient_name = serializers.CharField(min_length=1, max_length=255)
    recipient_label = serializers.CharField(
        max_length=255, required=False, default="", allow_blank=True
    )
    product_snapshot_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=60
    )
    title_hint = serializers.CharField(
        max_length=255, required=False, default="", allow_blank=True
    )
    language = serializers.ChoiceField(choices=["zh-CN", "en"], default="zh-CN")
    expires_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate_product_snapshot_ids(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("产品快照不能重复。")
        return values

    def validate(self, attrs):
        expires_at = attrs.get("expires_at")
        if expires_at is not None and expires_at <= timezone.now():
            raise serializers.ValidationError({"expires_at": "页面过期时间必须晚于当前时间。"})
        return attrs


class ControlledPrivatePageCreateSerializer(serializers.Serializer):
    """Closed v2 S2S body for a private page-case, never a Journey."""

    contract_version = serializers.ChoiceField(
        choices=[CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION],
    )
    execution_mode = serializers.ChoiceField(choices=["LIVE"])
    scenario_id = serializers.JSONField(required=True, allow_null=True)
    growth_organization_id = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    subject_type = serializers.ChoiceField(choices=[CONTROLLED_PRIVATE_PAGE_SUBJECT_TYPE])
    subject_id = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    subject_version = serializers.IntegerField(min_value=1)
    subject_content_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    authority_ref = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    authority_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    study_ref = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    study_research_scope_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    qualification_supplement_ref = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    qualification_supplement_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    content_plan_artifact_ref = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    content_plan_artifact_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    content_plan_application_ref = serializers.RegexField(
        r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160
    )
    content_plan_application_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")
    admission_class = serializers.ChoiceField(choices=["RESEARCH_REVIEW", "EVIDENCE_REVIEW"])
    unknown_gate_codes = serializers.ListField(
        child=serializers.ChoiceField(
            choices=["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"]
        ),
        min_length=1,
        max_length=3,
    )
    review_intent = serializers.ChoiceField(choices=["DRAWING_REVIEW"])
    application_fit_gate_outcome = serializers.ChoiceField(choices=["UNKNOWN"])
    product_snapshot_id = serializers.UUIDField()
    template_version = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    approved_claim_refs = serializers.ListField(
        child=serializers.CharField(min_length=1, max_length=160),
        min_length=1,
        max_length=32,
    )
    modules = GrowthPageModuleSerializer(many=True, min_length=1, max_length=16)
    logical_operation_id = serializers.RegexField(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=160)
    action_version = serializers.IntegerField(min_value=1)
    recipient_name = serializers.CharField(min_length=1, max_length=255)
    recipient_label = serializers.CharField(required=False, allow_blank=True, max_length=255)
    language = serializers.ChoiceField(choices=["zh-CN", "en"], default="zh-CN")
    public_access = serializers.BooleanField()
    delivery_authorization = serializers.ChoiceField(choices=["NONE"])
    buyer_label_authorization = serializers.ChoiceField(choices=["NONE"])
    customer_side_effects = serializers.BooleanField()
    interaction_authorization = serializers.ChoiceField(choices=["NONE"])
    expires_at = serializers.DateTimeField()

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: "私有页面契约不接受此字段。" for field in unknown_fields}
                )
        return super().to_internal_value(data)

    def validate_approved_claim_refs(self, values):
        if values != sorted(set(values)):
            raise serializers.ValidationError("approved_claim_refs 必须排序且不能重复。")
        return values

    def validate_modules(self, values):
        keys = [item["module_key"] for item in values]
        if len(keys) != len(set(keys)):
            raise serializers.ValidationError("module_key 不能重复。")
        return values

    def validate(self, attrs):
        if attrs["scenario_id"] is not None:
            raise serializers.ValidationError({"scenario_id": "LIVE 页面不能携带场景标识。"})
        if attrs["public_access"] is not False:
            raise serializers.ValidationError({"public_access": "私有页面不能公开访问。"})
        if attrs["customer_side_effects"] is not False:
            raise serializers.ValidationError(
                {"customer_side_effects": "页面生成不能产生客户侧副作用。"}
            )
        if attrs.get("recipient_label", "") != "":
            raise serializers.ValidationError(
                {"recipient_label": "受控私页不能携带买家或收件人标签。"}
            )
        expected_unknowns = (
            ["APPLICATION_TECHNICAL_FIT"]
            if attrs["admission_class"] == "RESEARCH_REVIEW"
            else ["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"]
        )
        if attrs["unknown_gate_codes"] != expected_unknowns:
            raise serializers.ValidationError(
                {"unknown_gate_codes": "未知 Gate 必须与 admission_class 精确匹配。"}
            )
        if attrs["template_version"] not in SUPPORTED_GROWTH_PAGE_TEMPLATES:
            raise serializers.ValidationError(
                {"template_version": "当前 Showra 页面模板不受支持。"}
            )
        if attrs["expires_at"] <= timezone.now():
            raise serializers.ValidationError({"expires_at": "页面过期时间必须晚于当前时间。"})
        return attrs


class GrowthPageBoundOperationSerializer(serializers.Serializer):
    catalog_organization_id = serializers.UUIDField()
    execution_mode = serializers.ChoiceField(choices=["SANDBOX", "LIVE"])


class GrowthPageDisableSerializer(GrowthPageBoundOperationSerializer):
    reason = serializers.CharField(min_length=1, max_length=500)


def growth_page_envelope(page: SharePage) -> dict[str, Any] | None:
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    envelope = configuration.get(GROWTH_PAGE_CONFIGURATION_KEY)
    if not isinstance(envelope, dict):
        return None
    if envelope.get("contract_version") not in {
        GROWTH_PAGE_CONTRACT_VERSION,
        CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION,
    }:
        return None
    return envelope


def is_growth_managed_page(page: SharePage) -> bool:
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    # Presence of the reserved marker is enough to keep normal user mutation and
    # live projection fail closed, even when the envelope itself is corrupted.
    return GROWTH_PAGE_CONFIGURATION_KEY in configuration


def is_controlled_private_growth_page(page: SharePage) -> bool:
    """Fail closed for both the signed contract and its public renderer marker."""

    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    envelope = configuration.get(GROWTH_PAGE_CONFIGURATION_KEY)
    return configuration.get("page_variant") == CONTROLLED_PRIVATE_PAGE_VARIANT or (
        isinstance(envelope, dict)
        and envelope.get("contract_version") == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION
    )


def public_configuration_for_growth_page(page: SharePage) -> dict[str, Any]:
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    return {
        key: deepcopy(value)
        for key, value in configuration.items()
        if key != GROWTH_PAGE_CONFIGURATION_KEY
    }


def verified_growth_page_material(page: SharePage) -> tuple[dict[str, Any], str]:
    envelope = growth_page_envelope(page)
    if envelope is None:
        raise ValueError("page is not Growth managed")
    material = envelope.get("version_material")
    claimed_hash = envelope.get("content_hash")
    if not isinstance(material, dict) or not isinstance(claimed_hash, str):
        raise ValueError("Growth page version material is unavailable")
    actual_hash = prefixed_content_hash(material)
    if actual_hash != claimed_hash:
        raise ValueError("Growth page version material failed integrity verification")
    return deepcopy(material), claimed_hash


def frozen_public_payload_for_growth_page(page: SharePage) -> dict[str, Any]:
    material, _ = verified_growth_page_material(page)
    payload = material.get("public_payload")
    if not isinstance(payload, dict):
        raise ValueError("Growth page public payload is unavailable")
    return deepcopy(payload)


def require_growth_managed_page(page: SharePage) -> dict[str, Any]:
    try:
        material, content_hash = verified_growth_page_material(page)
        envelope = growth_page_envelope(page)
        controlled_preview_ref = _controlled_preview_ref(page)
        expected_preview_ref_hash = (
            envelope.get("controlled_preview_ref_hash") if envelope is not None else None
        )
        actual_preview_ref_hash = prefixed_content_hash(
            {"controlled_preview_ref": controlled_preview_ref}
        )
        if expected_preview_ref_hash != actual_preview_ref_hash:
            raise ValueError("Growth page controlled preview reference changed")
    except ValueError as error:
        raise GrowthPageIntegrityError() from error
    return {
        "material": material,
        "content_hash": content_hash,
        "controlled_preview_ref": controlled_preview_ref,
    }


def approved_claim_projection(
    snapshot: CatalogProductSnapshot,
    approved_claim_refs: list[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    content = snapshot.content if isinstance(snapshot.content, dict) else {}
    claims = content.get("approved_claims")
    if not isinstance(claims, list):
        raise serializers.ValidationError(
            {"product_snapshot_id": "ProductSnapshot 的 Claim 结构无效。"}
        )
    by_id: dict[str, dict[str, Any]] = {}
    duplicate_ids: set[str] = set()
    for item in claims:
        if not isinstance(item, dict) or item.get("approval_scope") != "OUTBOUND":
            continue
        claim_id = str(item.get("claim_id") or "").strip()
        claim_key = str(item.get("key") or "").strip()
        text = str(item.get("text") or "").strip()
        raw_evidence_ids = item.get("evidence_ids")
        if (
            not claim_id
            or not claim_key
            or not text
            or not isinstance(raw_evidence_ids, list)
            or not raw_evidence_ids
        ):
            continue
        evidence_ids = [str(value) for value in raw_evidence_ids]
        if len(evidence_ids) != len(set(evidence_ids)):
            continue
        if claim_id in by_id or claim_id in duplicate_ids:
            by_id.pop(claim_id, None)
            duplicate_ids.add(claim_id)
            continue
        by_id[claim_id] = {
            "claim_id": claim_id,
            "key": claim_key,
            "text": text,
            "evidence_ids": evidence_ids,
            "approval_scope": "OUTBOUND",
        }
    missing = sorted(set(approved_claim_refs) - set(by_id))
    if missing:
        raise serializers.ValidationError(
            {"approved_claim_refs": f"包含未批准或不存在的 Claim：{', '.join(missing)}。"}
        )
    selected = [deepcopy(by_id[claim_id]) for claim_id in approved_claim_refs]
    evidence_ids = {
        str(evidence_id) for claim in selected for evidence_id in claim.get("evidence_ids", [])
    }
    return selected, evidence_ids


def validate_module_evidence(
    *,
    modules: list[dict[str, Any]],
    approved_claims: list[dict[str, Any]],
    approved_evidence_ids: set[str],
) -> None:
    allowed = approved_evidence_ids | {str(claim["claim_id"]) for claim in approved_claims}
    invalid = sorted(
        {
            str(reference)
            for module in modules
            for reference in module["evidence_refs"]
            if str(reference) not in allowed
        }
    )
    if invalid:
        raise serializers.ValidationError(
            {"modules": (f"模块只能引用已批准 Claim 及其证据；无效引用：{', '.join(invalid)}。")}
        )


def _verified_snapshot_document(snapshot: CatalogProductSnapshot) -> dict[str, Any]:
    document = snapshot_contract_document(
        snapshot_id=snapshot.id,
        snapshot_version=snapshot.snapshot_version,
        product_sequence=snapshot.product_sequence,
        created_at=snapshot.snapshot_created_at,
        content=snapshot.content,
    )
    if normalized_content_hash(document) != snapshot.content_hash:
        raise GrowthPageIntegrityError("ProductSnapshot 完整性校验失败。")
    content = snapshot.content if isinstance(snapshot.content, dict) else {}
    if (
        content.get("contract_version") != "1.0"
        or content.get("catalog_organization_id") != str(snapshot.organization_id)
        or content.get("catalog_product_id") != str(snapshot.product_id)
        or content.get("publication_status") != CatalogPublicationStatus.PUBLISHED
        or snapshot.publication_status != CatalogPublicationStatus.PUBLISHED
    ):
        raise ValidationError(
            {"product_snapshot_id": "ProductSnapshot 不是可发布的 Catalog v1 快照。"}
        )
    return document


def _verified_evidence_projection(
    snapshot: CatalogProductSnapshot,
    selected_evidence_ids: set[str],
) -> list[dict[str, str]]:
    bundle = snapshot.evidence_bundle
    references = snapshot.content.get("evidence_refs")
    if not isinstance(bundle, list) or not isinstance(references, list):
        raise GrowthPageIntegrityError("ProductSnapshot 证据结构无效。")

    bundle_by_id: dict[str, dict[str, Any]] = {}
    for item in bundle:
        if not isinstance(item, dict):
            raise GrowthPageIntegrityError("ProductSnapshot 证据包结构无效。")
        evidence_id = str(item.get("evidence_id") or "")
        content_hash = item.get("content_hash")
        material = {key: value for key, value in item.items() if key != "content_hash"}
        if (
            not evidence_id
            or evidence_id in bundle_by_id
            or not isinstance(content_hash, str)
            or prefixed_content_hash(material) != content_hash
        ):
            raise GrowthPageIntegrityError("ProductSnapshot 证据包完整性校验失败。")
        bundle_by_id[evidence_id] = item

    refs_by_id: dict[str, str] = {}
    for item in references:
        if not isinstance(item, dict):
            raise GrowthPageIntegrityError("ProductSnapshot 证据引用结构无效。")
        evidence_id = str(item.get("evidence_id") or "")
        content_hash = item.get("content_hash")
        if not evidence_id or evidence_id in refs_by_id or not isinstance(content_hash, str):
            raise GrowthPageIntegrityError("ProductSnapshot 证据引用结构无效。")
        refs_by_id[evidence_id] = content_hash

    missing = sorted(selected_evidence_ids - set(bundle_by_id))
    mismatched = sorted(
        evidence_id
        for evidence_id in selected_evidence_ids & set(bundle_by_id)
        if refs_by_id.get(evidence_id) != bundle_by_id[evidence_id]["content_hash"]
    )
    if missing or mismatched:
        raise ValidationError(
            {
                "approved_claim_refs": (
                    f"批准 Claim 的证据不可验证。 missing={missing}; mismatched={mismatched}"
                )
            }
        )
    return [
        {
            "evidence_id": evidence_id,
            "content_hash": str(bundle_by_id[evidence_id]["content_hash"]),
        }
        for evidence_id in sorted(selected_evidence_ids)
    ]


def _frozen_assets(snapshot: CatalogProductSnapshot) -> list[dict[str, Any]]:
    summary = snapshot.content.get("asset_summary")
    if not isinstance(summary, dict) or summary.get("page_payload_ready") is not True:
        raise ValidationError(
            {"product_snapshot_id": "ProductSnapshot 没有通过 QA 的公开页面素材。"}
        )
    assets = list(
        snapshot.product.assets.filter(public_visibility="PUBLIC")
        .exclude(type="ORIGINAL_IMAGE")
        .exclude(qa_status="FAILED")
        .filter(
            models.Q(mime_type__istartswith="image/", qa_status="PASSED")
            | ~models.Q(mime_type__istartswith="image/")
        )
        .order_by("created_at", "id")
    )
    if not any(asset.mime_type.startswith("image/") for asset in assets):
        raise ValidationError({"product_snapshot_id": "当前产品没有可访问的已通过 QA 公开图片。"})
    return [
        {
            "id": str(asset.id),
            "type": asset.type,
            "mime_type": asset.mime_type,
            "generated": asset.generated,
            "qa_status": asset.qa_status,
            "public_visibility": asset.public_visibility,
            "width": asset.width,
            "height": asset.height,
        }
        for asset in assets
    ]


def _cta_label(
    snapshot: CatalogProductSnapshot,
    *,
    language: str,
    cta_intent: str | None,
) -> str:
    capabilities = snapshot.content.get("cta_capabilities")
    values = set(capabilities) if isinstance(capabilities, list) else set()
    if cta_intent is not None:
        intent = GrowthPageCtaIntent(cta_intent)
        required_capability = _GROWTH_PAGE_CTA_CAPABILITY.get(intent)
        if required_capability is not None and required_capability not in values:
            raise serializers.ValidationError(
                {
                    "cta_intent": (
                        f"{intent.value} requires ProductSnapshot capability {required_capability}."
                    )
                }
            )
        if intent is GrowthPageCtaIntent.DRAWING_REVIEW:
            return "上传图纸进行技术确认" if language == "zh-CN" else "Upload drawing for review"
        if intent is GrowthPageCtaIntent.SAMPLE_REQUEST:
            return "申请样品" if language == "zh-CN" else "Request a sample"
        return "提交技术需求" if language == "zh-CN" else "Discuss your requirements"
    if "DRAWING_UPLOAD" in values:
        return "上传图纸进行技术确认" if language == "zh-CN" else "Upload drawing for review"
    if "SAMPLE_REQUEST" in values:
        return "申请样品" if language == "zh-CN" else "Request a sample"
    return "提交技术需求" if language == "zh-CN" else "Discuss your requirements"


def _organization_projection(organization) -> dict[str, Any]:
    brand = organization.brand_settings if isinstance(organization.brand_settings, dict) else {}
    contact = (
        organization.contact_settings if isinstance(organization.contact_settings, dict) else {}
    )
    return {
        "id": str(organization.id),
        "name": organization.name,
        "brand_name": organization.brand_name,
        "description": organization.description,
        "brand_settings": {
            key: brand[key]
            for key in {"logo_url", "primary_color", "secondary_color"}
            if key in brand
        },
        "contact_settings": {
            key: contact[key]
            for key in {"sales_email", "email", "phone", "whatsapp", "website"}
            if key in contact
        },
    }


def _public_product_projection(
    *,
    snapshot: CatalogProductSnapshot,
    approved_claims: list[dict[str, Any]],
    evidence_refs: list[dict[str, str]],
    assets: list[dict[str, Any]],
    language: str,
) -> dict[str, Any]:
    claim_texts = [claim["text"] for claim in approved_claims]
    return {
        "id": str(snapshot.product_id),
        "name": {
            "value": snapshot.content["product_name"],
            "confirmation_status": "confirmed",
        },
        "model_number": {
            "value": snapshot.content.get("model_number"),
            "confirmation_status": (
                "confirmed" if snapshot.content.get("model_number") else "unconfirmed"
            ),
        },
        # No current Product description, commercial field, certification or variant is
        # projected.  Customer-visible copy is restricted to the explicitly selected
        # outbound Claims frozen in this page version.
        "description": {
            "value": claim_texts[0],
            "confirmation_status": "confirmed",
        },
        "selling_points": claim_texts,
        "commercial_terms": {},
        "certifications": [],
        "published_at": canonicalize(snapshot.snapshot_created_at),
        "updated_at": canonicalize(snapshot.snapshot_created_at),
        "attributes": [
            {
                "id": claim["claim_id"],
                "key": claim["key"],
                "display_name": claim["key"],
                "value": claim["text"],
                "unit": "",
                "confirmation_status": "confirmed",
            }
            for claim in approved_claims
        ],
        "variants": [],
        "assets": assets,
        "approved_claims": approved_claims,
        "evidence_refs": evidence_refs,
        "snapshot_ref": {
            "snapshot_id": str(snapshot.id),
            "snapshot_version": snapshot.snapshot_version,
            "content_hash": f"sha256:{snapshot.content_hash}",
        },
        "localization_status": {
            "requested_language": language,
            "resolved_status": "FALLBACK_BASE",
            "field_sources": {
                "name": "base",
                "description": "approved_claim",
                "selling_points": "approved_claim",
            },
            "available_languages": [],
        },
        "recipient_override": {},
    }


def _build_growth_page_material(
    *,
    page_id,
    snapshot: CatalogProductSnapshot,
    values: dict[str, Any],
    approved_claims: list[dict[str, Any]],
    evidence_refs: list[dict[str, str]],
    assets: list[dict[str, Any]],
    created_at,
) -> dict[str, Any]:
    language = values["language"]
    first_module = values["modules"][0]
    controlled_private = values["contract_version"] == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION
    public_configuration = {
        "page_variant": (
            CONTROLLED_PRIVATE_PAGE_VARIANT if controlled_private else GROWTH_PAGE_VARIANT
        ),
        "template_version": values["template_version"],
        "eyebrow": "SHOWRA · VERIFIED PRODUCT",
        "hero_title": first_module["heading"],
        "hero_description": first_module["body"],
        "cta_label": (
            "内部预览 · 不可发送"
            if controlled_private and language == "zh-CN"
            else (
                "Internal preview · no delivery authority"
                if controlled_private
                else _cta_label(
                    snapshot,
                    language=language,
                    cta_intent=values.get("cta_intent"),
                )
            )
        ),
        "response_promise": (
            (
                "仅供内部研究，不构成真实买家判断或联系授权"
                if language == "zh-CN"
                else "Internal research only; no buyer label or contact authority"
            )
            if controlled_private
            else (
                "提交后由供应商确认技术与商务条件"
                if language == "zh-CN"
                else "Technical and commercial terms are confirmed by the supplier"
            )
        ),
        **(
            {
                "admission_class": values["admission_class"],
                "unknown_gate_codes": values["unknown_gate_codes"],
                "review_intent": "DRAWING_REVIEW",
                "application_fit_gate_outcome": values["application_fit_gate_outcome"],
                "unknown_disclosure": (
                    (
                        "应用适配尚未确认；必须基于泵体、介质、图纸与寿命要求完成工程评审。"
                        if language == "zh-CN"
                        else (
                            "Application fit is unconfirmed and requires engineering "
                            "review of the pump body, medium, drawings, and lifetime "
                            "requirements."
                        )
                    )
                    if values["admission_class"] == "RESEARCH_REVIEW"
                    else (
                        "企业账户类型、应用技术适配与排除项均尚未核实；仅可继续内部证据与图纸评审。"
                        if language == "zh-CN"
                        else (
                            "Account type, application fit, and exclusion remain "
                            "unverified; only internal evidence and drawing review is allowed."
                        )
                    )
                ),
                "interaction_authorization": "NONE",
            }
            if controlled_private
            else {}
        ),
        "trust_items": [
            "产品事实来自冻结的 Catalog 快照"
            if language == "zh-CN"
            else "Product facts are pinned to a Catalog snapshot",
            "对外表述仅来自批准 Claim"
            if language == "zh-CN"
            else "Outbound statements use approved Claims only",
        ],
        "downloads_allowed": False,
        "ai_labels_visible": True,
        "modules": deepcopy(values["modules"]),
    }
    product = _public_product_projection(
        snapshot=snapshot,
        approved_claims=approved_claims,
        evidence_refs=evidence_refs,
        assets=assets,
        language=language,
    )
    public_payload = {
        "id": str(page_id),
        "name": f"{values['recipient_name']} · {snapshot.content['product_name']}",
        "type": SharePageType.TARGETED,
        "status": SharePageStatus.PUBLISHED,
        "public_slug": None,
        "language": language,
        "currency": snapshot.organization.default_currency,
        "tracking_level": "OFF" if controlled_private else "BASIC",
        "seo_index": False,
        "configuration": public_configuration,
        "expires_at": canonicalize(values.get("expires_at")),
        "organization": _organization_projection(snapshot.organization),
        "products": [product],
        "access": {
            "generated_at": canonicalize(created_at),
            "downloads_allowed": False,
            "ai_labels_visible": True,
        },
        "response_hours": 24,
        "seo": {
            "requested_language": language,
            "canonical_language": language,
            "available_languages": [language],
            "alternate_refs": [],
        },
        "page_localization": {
            "requested_language": language,
            "source_language": language,
            "status": "LOCALIZED",
        },
    }
    material = {
        "contract_version": values["contract_version"],
        "provider_id": GROWTH_PAGE_PROVIDER_ID,
        "page_version_id": str(page_id),
        "catalog_organization_id": str(snapshot.organization_id),
        "growth_organization_id": values["growth_organization_id"],
        "execution_mode": values["execution_mode"],
        "scenario_id": values.get("scenario_id"),
        "product_snapshot_id": str(snapshot.id),
        "product_snapshot_content_hash": f"sha256:{snapshot.content_hash}",
        "template_version": values["template_version"],
        "approved_claim_refs": values["approved_claim_refs"],
        "logical_operation_id": values["logical_operation_id"],
        "action_version": values["action_version"],
        "version_created_at": created_at,
        "public_payload": public_payload,
    }
    if controlled_private:
        material.update(
            {
                "subject_type": values["subject_type"],
                "subject_id": values["subject_id"],
                "subject_version": values["subject_version"],
                "subject_content_hash": values["subject_content_hash"],
                "authority_ref": values["authority_ref"],
                "authority_hash": values["authority_hash"],
                "study_ref": values["study_ref"],
                "study_research_scope_hash": values["study_research_scope_hash"],
                "qualification_supplement_ref": values["qualification_supplement_ref"],
                "qualification_supplement_hash": values["qualification_supplement_hash"],
                "content_plan_artifact_ref": values["content_plan_artifact_ref"],
                "content_plan_artifact_hash": values["content_plan_artifact_hash"],
                "content_plan_application_ref": values["content_plan_application_ref"],
                "content_plan_application_hash": values["content_plan_application_hash"],
                "admission_class": values["admission_class"],
                "unknown_gate_codes": values["unknown_gate_codes"],
                "review_intent": values["review_intent"],
                "application_fit_gate_outcome": values["application_fit_gate_outcome"],
                "public_access": False,
                "delivery_authorization": "NONE",
                "buyer_label_authorization": "NONE",
                "customer_side_effects": False,
                "interaction_authorization": "NONE",
            }
        )
    else:
        material.update(
            {
                "journey_id": values["journey_id"],
                "campaign_id": values["campaign_id"],
                **(
                    {"cta_intent": values["cta_intent"]}
                    if values.get("cta_intent") is not None
                    else {}
                ),
            }
        )
    return canonicalize(material)


def _single_growth_page_link(page: SharePage) -> ShareLink:
    links = list(page.share_links.all())
    if len(links) != 1:
        raise GrowthPageIntegrityError("Growth 页面必须且只能绑定一个受控链接。")
    return links[0]


def _controlled_preview_ref(page: SharePage) -> str:
    return f"/s/{_single_growth_page_link(page).token}"


def _growth_page_response(page: SharePage, *, provider_status: str) -> dict[str, Any]:
    verified = require_growth_managed_page(page)
    material = verified["material"]
    payload = {
        "page_version_id": str(page.id),
        "provider_id": GROWTH_PAGE_PROVIDER_ID,
        "catalog_organization_id": material["catalog_organization_id"],
        "execution_mode": material["execution_mode"],
        "status": provider_status,
        "template_version": material["template_version"],
        "content_hash": verified["content_hash"],
        "public_access": False,
        "controlled_preview_ref": verified["controlled_preview_ref"],
        "simulation": material["execution_mode"] != "LIVE",
        "created_at": page.created_at,
    }
    if material["contract_version"] == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION:
        payload.update(
            {
                "subject_type": material["subject_type"],
                "subject_id": material["subject_id"],
                "subject_version": material["subject_version"],
                "subject_content_hash": material["subject_content_hash"],
                "authority_hash": material["authority_hash"],
                "study_research_scope_hash": material["study_research_scope_hash"],
                "qualification_supplement_hash": material["qualification_supplement_hash"],
                "content_plan_artifact_ref": material["content_plan_artifact_ref"],
                "content_plan_artifact_hash": material["content_plan_artifact_hash"],
                "content_plan_application_ref": material["content_plan_application_ref"],
                "content_plan_application_hash": material["content_plan_application_hash"],
                "admission_class": material["admission_class"],
                "unknown_gate_codes": material["unknown_gate_codes"],
                "review_intent": material["review_intent"],
                "application_fit_gate_outcome": material["application_fit_gate_outcome"],
                "delivery_authorization": "NONE",
                "buyer_label_authorization": "NONE",
                "customer_side_effects": False,
                "interaction_authorization": "NONE",
            }
        )
    else:
        payload["journey_id"] = material["journey_id"]
    return payload


class GrowthPageBaseView(APIView):
    authentication_classes = [CatalogServiceTokenAuthentication]
    permission_classes = [CatalogGrowthPageWritePermission]

    def get_page(self, request, page_version_id, *, for_update=False) -> SharePage:
        pages = SharePage.objects
        if for_update:
            pages = pages.select_for_update()
        page = get_object_or_404(
            pages.prefetch_related("share_links", "page_products__product"),
            id=page_version_id,
            organization=request.catalog_organization,
        )
        require_growth_managed_page(page)
        return page

    def validate_operation_scope(
        self,
        request,
        page: SharePage,
        serializer_class=GrowthPageBoundOperationSerializer,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        verified = require_growth_managed_page(page)
        material = verified["material"]
        catalog_organization_id = str(serializer.validated_data["catalog_organization_id"])
        execution_mode = serializer.validated_data["execution_mode"]
        expected_organization_id = str(request.catalog_organization.id)
        if (
            catalog_organization_id != expected_organization_id
            or material.get("catalog_organization_id") != expected_organization_id
            or material.get("execution_mode") != execution_mode
        ):
            raise GrowthPageScopeMismatch()
        return verified, serializer.validated_data


class GrowthPageCreateView(GrowthPageBaseView):
    def post(self, request):
        organization = request.catalog_organization

        def create():
            serializer_class = (
                ControlledPrivatePageCreateSerializer
                if request.data.get("contract_version") == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION
                else GrowthPageCreateSerializer
            )
            serializer = serializer_class(data=request.data)
            serializer.is_valid(raise_exception=True)
            values = serializer.validated_data
            snapshot = get_object_or_404(
                CatalogProductSnapshot.objects.select_related(
                    "organization", "product"
                ).prefetch_related("product__assets"),
                id=values["product_snapshot_id"],
                organization=organization,
            )
            _verified_snapshot_document(snapshot)
            if snapshot.product.status != ProductStatus.ACTIVE:
                raise ValidationError(
                    {"product_snapshot_id": "只有当前仍为 ACTIVE 的产品可以创建页面。"}
                )
            if (snapshot.product.commercial_terms or {}).get("_demo_data") is True:
                raise ValidationError({"product_snapshot_id": "演示产品不能创建 Growth 正式页面。"})
            approved_claims, evidence_ids = approved_claim_projection(
                snapshot,
                values["approved_claim_refs"],
            )
            evidence_refs = _verified_evidence_projection(snapshot, evidence_ids)
            validate_module_evidence(
                modules=values["modules"],
                approved_claims=approved_claims,
                approved_evidence_ids=evidence_ids,
            )
            assets = _frozen_assets(snapshot)
            page_id = uuid.uuid4()
            created_at = timezone.now()
            material = _build_growth_page_material(
                page_id=page_id,
                snapshot=snapshot,
                values=values,
                approved_claims=approved_claims,
                evidence_refs=evidence_refs,
                assets=assets,
                created_at=created_at,
            )
            content_hash = prefixed_content_hash(material)
            link_token = secrets.token_urlsafe()
            controlled_preview_ref_hash = prefixed_content_hash(
                {"controlled_preview_ref": f"/s/{link_token}"}
            )
            public_configuration = deepcopy(material["public_payload"]["configuration"])
            public_configuration[GROWTH_PAGE_CONFIGURATION_KEY] = {
                "contract_version": values["contract_version"],
                "content_hash": content_hash,
                "controlled_preview_ref_hash": controlled_preview_ref_hash,
                "version_material": material,
            }
            with transaction.atomic():
                page = SharePage.objects.create(
                    id=page_id,
                    organization=organization,
                    name=material["public_payload"]["name"],
                    type=SharePageType.TARGETED,
                    status=SharePageStatus.DRAFT,
                    language=values["language"],
                    currency=organization.default_currency,
                    tracking_level=material["public_payload"]["tracking_level"],
                    seo_index=False,
                    configuration=public_configuration,
                    expires_at=values.get("expires_at"),
                )
                SharePageProduct.objects.create(
                    organization=organization,
                    page=page,
                    product=snapshot.product,
                    position=0,
                    is_visible=True,
                    recipient_override={"display_name": values["recipient_name"]},
                )
                ShareLink.objects.create(
                    organization=organization,
                    page=page,
                    token=link_token,
                    label=values.get("recipient_label", ""),
                    recipient_name=values["recipient_name"],
                    campaign=values.get("campaign_id", ""),
                    source=(
                        ShareLinkSource.DIRECT
                        if values["contract_version"] == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION
                        else ShareLinkSource.EMAIL
                    ),
                    expires_at=values.get("expires_at"),
                    is_active=True,
                )
                AuditLog.objects.create(
                    organization=organization,
                    actor=None,
                    action="growth_page.created",
                    entity_type="SharePage",
                    entity_id=page.id,
                    after={
                        "provider_id": GROWTH_PAGE_PROVIDER_ID,
                        "growth_organization_id": values["growth_organization_id"],
                        **(
                            {
                                "subject_type": values["subject_type"],
                                "subject_id": values["subject_id"],
                                "subject_version": values["subject_version"],
                                "authority_hash": values["authority_hash"],
                                "delivery_authorization": "NONE",
                                "buyer_label_authorization": "NONE",
                            }
                            if values["contract_version"]
                            == CONTROLLED_PRIVATE_PAGE_CONTRACT_VERSION
                            else {
                                "journey_id": values["journey_id"],
                                "campaign_id": values["campaign_id"],
                            }
                        ),
                        "product_snapshot_id": str(snapshot.id),
                        "content_hash": content_hash,
                        "service_subject": request.user.subject,
                    },
                    trace_id=getattr(request, "trace_id", ""),
                )
            page = SharePage.objects.prefetch_related("share_links").get(id=page.id)
            return Response(
                _growth_page_response(page, provider_status="GENERATED"),
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=organization)


def _product_catalog_configuration(*, title: str, language: str) -> dict[str, Any]:
    zh = language == "zh-CN"
    return {
        "eyebrow": "SHOWRA · VERIFIED PRODUCT",
        "hero_title": title,
        "hero_description": (
            "粉末冶金零部件协同制造产品选集：内外转子组件、传动齿轮、滑动轴承与轴套、齿轮泵与转子等样件，按客户泵体、介质、图纸与寿命目标适配。"
            if zh
            else "Curated powder-metallurgy parts: rotors, gears, bearings, and pump "
            "assemblies, adapted to the customer's drawings and life targets."
        ),
        "cta_label": "浏览推荐产品" if zh else "Browse recommended products",
        "trust_items": [
            (
                "产品事实来自冻结的 Catalog 快照"
                if zh
                else "Product facts are pinned to a Catalog snapshot"
            ),
            (
                "对外表述仅来自批准 Claim"
                if zh
                else "Outbound statements use approved Claims only"
            ),
        ],
        "response_promise": (
            "提交后由供应商确认技术与商务条件"
            if zh
            else "The supplier confirms technical and commercial terms after submission"
        ),
        "response_hours": 24,
        "downloads_allowed": False,
        "ai_labels_visible": True,
    }


class GrowthProductCatalogCreateView(GrowthPageBaseView):
    """Create one Catalog-native multi-product 产品图册 for a recipient company.

    This is the outbound product-catalog lane (zero send / zero customer write):
    it freezes several Catalog product snapshots into a single TARGETED SharePage
    and returns a ready controlled-preview link.  It never creates a message,
    channel, Journey, or send capability.
    """

    def post(self, request):
        organization = request.catalog_organization

        def create():
            serializer = GrowthProductCatalogCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            values = serializer.validated_data
            requested_ids = [str(item) for item in values["product_snapshot_ids"]]
            snapshots = {
                str(item.id): item
                for item in CatalogProductSnapshot.objects.select_related(
                    "product"
                ).filter(id__in=values["product_snapshot_ids"], organization=organization)
            }
            ordered: list[CatalogProductSnapshot] = []
            for snapshot_id in requested_ids:
                snapshot = snapshots.get(snapshot_id)
                if snapshot is None:
                    raise ValidationError(
                        {"product_snapshot_ids": "包含不存在或不属于该组织的产品快照。"}
                    )
                _verified_snapshot_document(snapshot)
                if snapshot.product.status != ProductStatus.ACTIVE:
                    raise ValidationError(
                        {"product_snapshot_ids": "只有 ACTIVE 产品可以进入产品图册。"}
                    )
                if (snapshot.product.commercial_terms or {}).get("_demo_data") is True:
                    raise ValidationError(
                        {"product_snapshot_ids": "演示产品不能进入正式产品图册。"}
                    )
                ordered.append(snapshot)

            language = values["language"]
            title = (values["title_hint"] or "").strip() or (
                "粉末冶金零部件协同制造产品选集"
                if language == "zh-CN"
                else "Curated powder-metallurgy parts selection"
            )
            configuration = _product_catalog_configuration(
                title=title, language=language
            )
            link_token = secrets.token_urlsafe()
            page_id = uuid.uuid4()
            created_at = timezone.now()
            material = {
                "contract_version": GROWTH_PRODUCT_CATALOG_CONTRACT_VERSION,
                "variant": GROWTH_PRODUCT_CATALOG_VARIANT,
                "catalog_organization_id": str(organization.id),
                "execution_mode": "LIVE",
                "template_version": GROWTH_PRODUCT_CATALOG_TEMPLATE,
                "journey_id": values["journey_id"],
                "campaign_id": values["campaign_id"],
                "growth_organization_id": values["growth_organization_id"],
                "recipient_name": values["recipient_name"],
                "product_snapshot_ids": requested_ids,
                "configuration": configuration,
            }
            content_hash = prefixed_content_hash(material)
            name = (
                f"{values['recipient_name']} · 产品图册"
                if language == "zh-CN"
                else f"{values['recipient_name']} · Product Catalog"
            )
            with transaction.atomic():
                page = SharePage.objects.create(
                    id=page_id,
                    organization=organization,
                    name=name,
                    type=SharePageType.TARGETED,
                    status=SharePageStatus.PUBLISHED,
                    published_at=created_at,
                    language=language,
                    currency=organization.default_currency,
                    tracking_level="BASIC",
                    seo_index=False,
                    configuration=configuration,
                    expires_at=values.get("expires_at"),
                )
                for position, snapshot in enumerate(ordered):
                    SharePageProduct.objects.create(
                        organization=organization,
                        page=page,
                        product=snapshot.product,
                        position=position,
                        is_visible=True,
                        recipient_override={"display_name": values["recipient_name"]},
                    )
                ShareLink.objects.create(
                    organization=organization,
                    page=page,
                    token=link_token,
                    label=values.get("recipient_label", ""),
                    recipient_name=values["recipient_name"],
                    campaign=values.get("campaign_id", ""),
                    source=ShareLinkSource.DIRECT,
                    expires_at=values.get("expires_at"),
                    is_active=True,
                )
                AuditLog.objects.create(
                    organization=organization,
                    actor=None,
                    action="growth_product_catalog.created",
                    entity_type="SharePage",
                    entity_id=page.id,
                    after={
                        "provider_id": GROWTH_PAGE_PROVIDER_ID,
                        "growth_organization_id": values["growth_organization_id"],
                        "journey_id": values["journey_id"],
                        "product_snapshot_ids": requested_ids,
                        "content_hash": content_hash,
                        "service_subject": request.user.subject,
                    },
                    trace_id=getattr(request, "trace_id", ""),
                )
            return Response(
                {
                    "page_version_id": str(page.id),
                    "provider_id": GROWTH_PAGE_PROVIDER_ID,
                    "catalog_organization_id": str(organization.id),
                    "execution_mode": "LIVE",
                    "status": "READY",
                    "template_version": GROWTH_PRODUCT_CATALOG_TEMPLATE,
                    "content_hash": content_hash,
                    "public_access": False,
                    "controlled_preview_ref": f"/s/{link_token}",
                    "simulation": False,
                    "created_at": created_at,
                    "journey_id": values["journey_id"],
                    "product_count": len(ordered),
                },
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=organization)


class GrowthPagePublishView(GrowthPageBaseView):
    @transaction.atomic
    def post(self, request, page_version_id):
        page = self.get_page(request, page_version_id, for_update=True)
        self.validate_operation_scope(request, page)
        if page.status == SharePageStatus.DRAFT:
            before = page.status
            page.status = SharePageStatus.PUBLISHED
            page.published_at = timezone.now()
            page.save(update_fields=["status", "published_at", "updated_at"])
            AuditLog.objects.create(
                organization=page.organization,
                actor=None,
                action="growth_page.published",
                entity_type="SharePage",
                entity_id=page.id,
                before={"status": before},
                after={
                    "status": page.status,
                    "service_subject": request.user.subject,
                },
                trace_id=getattr(request, "trace_id", ""),
            )
        elif page.status != SharePageStatus.PUBLISHED:
            raise GrowthPageConflict("已停用或终止的 Growth 页面不能重新发布。")
        payload = _growth_page_response(page, provider_status="VALIDATING")
        for field_name in ("journey_id", "subject_type", "subject_id", "subject_version"):
            payload.pop(field_name, None)
        payload.pop("template_version")
        payload.pop("created_at")
        payload["published_at"] = page.published_at
        return Response(payload)


class GrowthPageValidateView(GrowthPageBaseView):
    def post(self, request, page_version_id):
        page = self.get_page(request, page_version_id)
        verified, _values = self.validate_operation_scope(request, page)
        link = _single_growth_page_link(page)
        now = timezone.now()
        state = public_page_state(page, link=link)
        if state == "expired" or (page.expires_at and page.expires_at <= now):
            provider_status = "EXPIRED"
            reachable = False
            reason_codes = ["PAGE_EXPIRED"]
        elif (
            page.status in {SharePageStatus.PAUSED, SharePageStatus.ARCHIVED} or not link.is_active
        ):
            provider_status = "DISABLED"
            reachable = False
            reason_codes = ["PAGE_DISABLED"]
        elif page.status != SharePageStatus.PUBLISHED:
            provider_status = "BLOCKED"
            reachable = False
            reason_codes = ["PAGE_NOT_PUBLISHED"]
        else:
            frozen_payload = verified["material"].get("public_payload", {})
            frozen_products = frozen_payload.get("products", [])
            asset_ids = {
                str(asset.get("id"))
                for product in frozen_products
                if isinstance(product, dict)
                for asset in product.get("assets", [])
                if isinstance(asset, dict) and asset.get("id")
            }
            product_ids = {
                str(product.get("id"))
                for product in frozen_products
                if isinstance(product, dict) and product.get("id")
            }
            current_asset_ids = {
                str(asset_id)
                for asset_id in Asset.objects.filter(
                    id__in=asset_ids,
                    product_id__in=product_ids,
                    product__status=ProductStatus.ACTIVE,
                    public_visibility="PUBLIC",
                )
                .filter(
                    models.Q(
                        mime_type__istartswith="image/",
                        qa_status="PASSED",
                    )
                    | ~models.Q(mime_type__istartswith="image/")
                )
                .values_list("id", flat=True)
            }
            if not frozen_products or not asset_ids or current_asset_ids != asset_ids:
                provider_status = "BLOCKED"
                reachable = False
                reason_codes = ["PAGE_ASSET_UNAVAILABLE"]
            else:
                provider_status = "READY"
                reachable = True
                reason_codes = ["CONTROLLED_PAGE_READY"]
        payload = _growth_page_response(page, provider_status=provider_status)
        for field_name in ("journey_id", "subject_type", "subject_id", "subject_version"):
            payload.pop(field_name, None)
        payload.pop("template_version")
        payload.pop("created_at")
        payload.update(
            {
                "reachable": reachable,
                "reason_codes": reason_codes,
                "validated_at": now,
                "content_hash": verified["content_hash"],
            }
        )
        return Response(payload)


class GrowthPageDisableView(GrowthPageBaseView):
    @transaction.atomic
    def post(self, request, page_version_id):
        page = self.get_page(request, page_version_id, for_update=True)
        _verified, values = self.validate_operation_scope(
            request,
            page,
            GrowthPageDisableSerializer,
        )
        before = page.status
        target = (
            SharePageStatus.PAUSED
            if page.status in {SharePageStatus.PUBLISHED, SharePageStatus.PAUSED}
            else SharePageStatus.ARCHIVED
        )
        changed = before != target or page.share_links.filter(is_active=True).exists()
        if changed:
            page.status = target
            page.save(update_fields=["status", "updated_at"])
            page.share_links.filter(is_active=True).update(
                is_active=False,
                updated_at=timezone.now(),
            )
            AuditLog.objects.create(
                organization=page.organization,
                actor=None,
                action="growth_page.disabled",
                entity_type="SharePage",
                entity_id=page.id,
                before={"status": before},
                after={
                    "status": target,
                    "reason": values["reason"],
                    "execution_mode": values["execution_mode"],
                    "service_subject": request.user.subject,
                },
                trace_id=getattr(request, "trace_id", ""),
            )
        return Response(status=status.HTTP_204_NO_CONTENT)
