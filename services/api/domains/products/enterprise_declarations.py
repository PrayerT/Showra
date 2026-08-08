from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from domains.accounts.models import AuditLog, OrganizationMember, OrganizationRole
from domains.common.api import json_safe

from .catalog_portfolio import (
    SNAPSHOT_ELIGIBLE_STATUSES,
    canonical_json_bytes,
    canonicalize,
    ensure_catalog_product_snapshot,
)
from .models import Evidence, EvidenceType, Product, ProductStatus

ENTERPRISE_DECLARATION_SCHEMA_VERSION = "enterprise-declaration-v1"
MAX_CAPACITY_VALIDITY = timedelta(days=90)
SAFE_CTA_CAPABILITIES = {
    "DRAWING_UPLOAD",
    "INQUIRY_SUBMISSION",
    "SAMPLE_REQUEST",
    "SPEC_SELECTION",
    "TECHNICAL_CONFIRMATION",
}
SAFE_CAPACITY_PERIODS = {"DAY", "WEEK", "MONTH", "QUARTER"}
SAFE_REGION_RE = re.compile(r"^[A-Z]{2}(?:-[A-Z0-9]{1,3})?$")
SAFE_UNIT_RE = re.compile(r"^[A-Z][A-Z0-9_.\-/]{0,31}$")
CURRENCY_AMOUNT_RE = re.compile(
    r"(?:[$¥€£]|\b(?:USD|CNY|RMB|EUR|GBP)\b)\s*\d|"
    r"\d\s*(?:元|美元|人民币|欧元)",
    re.IGNORECASE,
)
PROHIBITED_TEXT_MARKERS = (
    # Price and quotation language.
    "价格",
    "报价",
    "单价",
    "含税价",
    "price quote",
    # Certifications are deliberately NO_CLAIM in this entry point.
    "认证",
    "证书",
    "certified",
    "certification",
    "iatf",
    "iso ",
    "ce ",
    "rohs",
    "reach",
    # Final engineering-fit assertions.
    "保证适配",
    "完全适配",
    "确认适配",
    "无需验证",
    "guaranteed fit",
    "fully compatible",
    # Order-delivery promises. A planning lead-time fact is stored separately.
    "保证交付",
    "承诺交付",
    "天内交付",
    "订单交期",
    "现货即发",
    "guaranteed delivery",
    "ships within",
)


class EnterpriseDeclarationError(ValueError):
    pass


class EnterpriseDeclarationValidationError(EnterpriseDeclarationError):
    pass


def _database_now() -> datetime:
    """Read the authoritative timestamp from the active database transaction."""

    with connection.cursor() as cursor:
        cursor.execute("SELECT CURRENT_TIMESTAMP")
        value = cursor.fetchone()[0]
    if isinstance(value, str):
        parsed = parse_datetime(value)
        if parsed is None:
            raise EnterpriseDeclarationError("数据库未返回可解析的当前时间。")
        value = parsed
    if timezone.is_naive(value):
        # SQLite CURRENT_TIMESTAMP is UTC; PostgreSQL returns an aware value when
        # USE_TZ is enabled.
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _as_aware_utc(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise EnterpriseDeclarationValidationError(f"{field_name} 必须是带时区时间。")
    if timezone.is_naive(value):
        raise EnterpriseDeclarationValidationError(f"{field_name} 必须包含时区。")
    return value.astimezone(UTC)


def validate_allowed_regions(values: Any) -> list[str]:
    if not isinstance(values, list) or not values:
        raise EnterpriseDeclarationValidationError("allowed_regions 必须是非空列表。")
    normalized = [str(value).strip() for value in values]
    if (
        any(not SAFE_REGION_RE.fullmatch(value) for value in normalized)
        or len(normalized) != len(set(normalized))
        or len(normalized) > 32
    ):
        raise EnterpriseDeclarationValidationError(
            "allowed_regions 必须是唯一的大写国家或 ISO 3166-2 风格地区代码。"
        )
    return sorted(normalized)


def validate_product_evidence_ids(
    *,
    organization,
    product: Product,
    evidence_ids: list[Any],
    require_non_empty: bool,
) -> list[str]:
    normalized: list[str] = []
    for raw_id in evidence_ids:
        try:
            normalized.append(str(uuid.UUID(str(raw_id))))
        except (TypeError, ValueError, AttributeError) as error:
            raise EnterpriseDeclarationValidationError("Evidence ID 无效。") from error
    if len(normalized) != len(set(normalized)):
        raise EnterpriseDeclarationValidationError("evidence_ids 不能重复。")
    if require_non_empty and not normalized:
        raise EnterpriseDeclarationValidationError("确认商业事实必须绑定 Evidence。")
    if not normalized:
        return []
    found = {
        str(item)
        for item in Evidence.objects.filter(
            organization=organization,
            product=product,
            id__in=normalized,
        ).values_list("id", flat=True)
    }
    if found != set(normalized):
        raise EnterpriseDeclarationValidationError("Evidence 必须全部属于当前组织和当前产品。")
    return normalized


def _safe_text_list(value: Any, *, field_name: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 24:
        raise EnterpriseDeclarationValidationError(f"{field_name} 必须是非空列表。")
    normalized: list[str] = []
    for raw_text in value:
        text = str(raw_text).strip()
        if not text or len(text) > 240 or any(ord(character) < 32 for character in text):
            raise EnterpriseDeclarationValidationError(f"{field_name} 包含无效文本。")
        lowered = text.casefold()
        if CURRENCY_AMOUNT_RE.search(text) or any(
            marker.casefold() in lowered for marker in PROHIBITED_TEXT_MARKERS
        ):
            raise EnterpriseDeclarationValidationError(
                f"{field_name} 不得夹带价格、认证、最终适配或订单交期承诺。"
            )
        normalized.append(text)
    if len(normalized) != len(set(normalized)):
        raise EnterpriseDeclarationValidationError(f"{field_name} 不能包含重复项。")
    return normalized


def _normalize_capacity(value: Any, *, db_now: datetime) -> dict[str, Any]:
    required = {"quantity", "unit", "period", "as_of", "valid_until"}
    if not isinstance(value, dict) or set(value) != required:
        raise EnterpriseDeclarationValidationError("available_capacity 字段不完整。")
    quantity = value["quantity"]
    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, (int, float, Decimal))
        or quantity <= 0
    ):
        raise EnterpriseDeclarationValidationError("available_capacity.quantity 必须大于 0。")
    unit = str(value["unit"]).strip()
    period = str(value["period"]).strip()
    if not SAFE_UNIT_RE.fullmatch(unit) or period not in SAFE_CAPACITY_PERIODS:
        raise EnterpriseDeclarationValidationError("available_capacity 的单位或周期无效。")
    as_of = _as_aware_utc(value["as_of"], field_name="available_capacity.as_of")
    valid_until = _as_aware_utc(
        value["valid_until"],
        field_name="available_capacity.valid_until",
    )
    if (
        as_of > db_now
        or valid_until <= db_now
        or valid_until <= as_of
        or db_now - as_of > MAX_CAPACITY_VALIDITY
        or valid_until - as_of > MAX_CAPACITY_VALIDITY
    ):
        raise EnterpriseDeclarationValidationError("产能时间窗无效、已过期或超过 90 天。")
    return {
        "quantity": quantity,
        "unit": unit,
        "period": period,
        "as_of": as_of,
        "valid_until": valid_until,
    }


def _normalize_declaration(value: dict[str, Any], *, db_now: datetime) -> dict[str, Any]:
    required = {
        "allowed_regions",
        "moq",
        "lead_time_days",
        "application_scope",
        "engineering_boundary",
        "available_capacity",
        "certification_claim_policy",
        "cta_capabilities",
        "price_claim_allowed",
        "delivery_commitment_allowed",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise EnterpriseDeclarationValidationError("企业声明字段不完整或包含未批准字段。")
    moq = value["moq"]
    lead_time_days = value["lead_time_days"]
    if isinstance(moq, bool) or not isinstance(moq, int) or not 1 <= moq <= 2_147_483_647:
        raise EnterpriseDeclarationValidationError("moq 必须是正整数。")
    if (
        isinstance(lead_time_days, bool)
        or not isinstance(lead_time_days, int)
        or not 1 <= lead_time_days <= 365
    ):
        raise EnterpriseDeclarationValidationError("lead_time_days 必须在 1 到 365 之间。")
    if value["certification_claim_policy"] != "NO_CLAIM":
        raise EnterpriseDeclarationValidationError("认证策略必须是 NO_CLAIM。")
    if value["price_claim_allowed"] is not False:
        raise EnterpriseDeclarationValidationError("该入口不允许批准价格 Claim。")
    if value["delivery_commitment_allowed"] is not False:
        raise EnterpriseDeclarationValidationError("该入口不允许订单交期承诺。")
    ctas = [str(item) for item in value["cta_capabilities"]]
    if (
        not ctas
        or len(ctas) != len(set(ctas))
        or any(item not in SAFE_CTA_CAPABILITIES for item in ctas)
    ):
        raise EnterpriseDeclarationValidationError("cta_capabilities 无效或重复。")
    return {
        "allowed_regions": validate_allowed_regions(value["allowed_regions"]),
        "moq": moq,
        "lead_time_days": lead_time_days,
        "application_scope": _safe_text_list(
            value["application_scope"],
            field_name="application_scope",
        ),
        "engineering_boundary": _safe_text_list(
            value["engineering_boundary"],
            field_name="engineering_boundary",
        ),
        "available_capacity": _normalize_capacity(value["available_capacity"], db_now=db_now),
        "certification_claim_policy": "NO_CLAIM",
        "cta_capabilities": sorted(ctas),
        "price_claim_allowed": False,
        "delivery_commitment_allowed": False,
    }


def create_enterprise_declaration(
    *,
    organization,
    product_id,
    actor,
    declaration: dict[str, Any],
    trace_id: str = "",
) -> dict[str, Any]:
    """Persist one evidence-bound factory declaration and its immutable snapshot."""

    with transaction.atomic():
        if (
            actor is None
            or not OrganizationMember.objects.filter(
                organization=organization,
                user=actor,
                is_active=True,
                role__in={OrganizationRole.OWNER, OrganizationRole.ADMIN},
            ).exists()
        ):
            raise EnterpriseDeclarationValidationError(
                "只有当前组织的 OWNER 或 ADMIN 可以创建企业声明。"
            )
        try:
            product = (
                Product.objects.select_for_update(of=("self",))
                .select_related("organization")
                .get(organization=organization, id=product_id)
            )
        except Product.DoesNotExist as error:
            raise EnterpriseDeclarationError("PRODUCT_NOT_FOUND") from error
        if product.status not in {ProductStatus.ACTIVE, ProductStatus.PAUSED}:
            raise EnterpriseDeclarationValidationError(
                "只有 ACTIVE 或 PAUSED 产品可以补充推广企业声明。"
            )
        if product.status not in SNAPSHOT_ELIGIBLE_STATUSES:
            raise EnterpriseDeclarationValidationError("产品当前不能生成 Catalog 快照。")

        db_now = _database_now()
        normalized = _normalize_declaration(declaration, db_now=db_now)
        before_terms = (
            product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        )
        before = {
            key: before_terms.get(key) for key in ("allowed_regions", "moq", "lead_time_days")
        }
        evidence_document = canonicalize(
            {
                "schema_version": ENTERPRISE_DECLARATION_SCHEMA_VERSION,
                "declaration_type": "PRODUCT_PROMOTION_BOUNDARY",
                "catalog_organization_id": organization.id,
                "catalog_product_id": product.id,
                "declared_at": db_now,
                **normalized,
                "available_capacity": {
                    "status": "AVAILABLE",
                    **normalized["available_capacity"],
                },
                "lead_time_semantics": "PLANNING_BOUNDARY_NOT_ORDER_COMMITMENT",
                "final_technical_fit_claim_allowed": False,
            }
        )
        evidence = Evidence.objects.create(
            organization=organization,
            product=product,
            type=EvidenceType.USER_DECLARATION,
            source_asset_id=None,
            raw_text=canonical_json_bytes(evidence_document).decode("utf-8"),
            created_by="USER",
            model_run_id=None,
        )
        # TimeStampedModel uses the application clock by default. Replace those
        # values inside this transaction with the database clock that also binds
        # the canonical declaration document.
        Evidence.objects.filter(id=evidence.id).update(
            created_at=db_now,
            updated_at=db_now,
        )
        evidence.created_at = db_now
        evidence.updated_at = db_now

        terms = dict(before_terms)
        terms.update(
            {
                "allowed_regions": normalized["allowed_regions"],
                "moq": normalized["moq"],
                "lead_time_days": normalized["lead_time_days"],
            }
        )
        confirmed_fields = {
            str(item) for item in terms.get("_confirmed_fields", []) if isinstance(item, str)
        }
        confirmed_fields.update({"allowed_regions", "moq", "lead_time_days"})
        terms["_confirmed_fields"] = sorted(confirmed_fields)
        metadata = terms.get("_fact_metadata", {})
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        for field_name in ("allowed_regions", "moq", "lead_time_days"):
            metadata[field_name] = {
                "confirmation_status": "confirmed",
                "source_type": "declared",
                "evidence_ids": [str(evidence.id)],
                "actor_id": actor.id,
                "confirmed_at": canonicalize(db_now),
                "scope": "ENTERPRISE_PROMOTION_BOUNDARY",
                "non_binding": field_name == "lead_time_days",
            }
        terms["_fact_metadata"] = metadata
        product.commercial_terms = terms
        product.save(update_fields=["commercial_terms", "updated_at"])

        snapshot, _, _ = ensure_catalog_product_snapshot(product_id=product.id)
        if snapshot is None:
            raise EnterpriseDeclarationError("企业声明未能生成 Catalog 快照。")
        evidence_snapshot = next(
            (
                item
                for item in snapshot.evidence_bundle
                if str(item.get("evidence_id")) == str(evidence.id)
            ),
            None,
        )
        if evidence_snapshot is None:
            raise EnterpriseDeclarationError("企业声明 Evidence 未进入 Catalog 快照。")

        response = canonicalize(
            {
                "evidence_id": evidence.id,
                "evidence_content_hash": evidence_snapshot["content_hash"],
                "snapshot": {
                    "id": snapshot.id,
                    "version": snapshot.snapshot_version,
                    "sequence": snapshot.product_sequence,
                    "content_hash": f"sha256:{snapshot.content_hash}",
                },
                "commercial_facts": {
                    "allowed_regions": normalized["allowed_regions"],
                    "moq": normalized["moq"],
                    "lead_time_days": normalized["lead_time_days"],
                    "lead_time_semantics": "PLANNING_BOUNDARY_NOT_ORDER_COMMITMENT",
                },
                "promotion_boundaries": {
                    "certification_claim_policy": "NO_CLAIM",
                    "price_claim_allowed": False,
                    "delivery_commitment_allowed": False,
                    "final_technical_fit_claim_allowed": False,
                    "cta_capabilities": normalized["cta_capabilities"],
                },
            }
        )
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="product.enterprise_declaration_created",
            entity_type="Evidence",
            entity_id=evidence.id,
            before=json_safe(before),
            after=json_safe(
                {
                    **response,
                    "catalog_product_id": product.id,
                    "declaration_schema_version": ENTERPRISE_DECLARATION_SCHEMA_VERSION,
                }
            ),
            trace_id=trace_id,
        )
        return response
