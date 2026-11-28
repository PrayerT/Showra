"""Organization-scoped product truth for external agents.

Caller-supplied organization ids are never an authorization source. Every query
is bound to the organization the MCP server was configured with. Unconfirmed,
inferred, or evidenceless values are returned as gaps with ``value`` null.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from domains.accounts.models import AuditLog, Notification, Organization
from domains.capture.models import (
    CaptureAnswer,
    CaptureProfile,
    CaptureRequestGapReason,
    CaptureRequestStatus,
    CaptureSession,
    CaptureSessionStatus,
    McpToolReceipt,
    WarehouseCaptureRequest,
)
from domains.common.api import json_safe
from domains.integrations.models import InventorySnapshot
from domains.integrations.services import public_inventory_for_product
from domains.pages.models import (
    ShareLink,
    ShareLinkSource,
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import Product, ProductStatus

COMMERCIAL_FIELDS = (
    "price",
    "moq",
    "lead_time_days",
    "currency",
    "trade_terms",
    "certifications",
    "selling_points",
)
COMMERCIAL_ALIASES = {
    "price": "price",
    "unit_price": "price",
    "quotation": "price",
    "quote": "price",
    "moq": "moq",
    "minimum_order": "moq",
    "minimum_order_quantity": "moq",
    "lead_time": "lead_time_days",
    "lead_time_days": "lead_time_days",
    "delivery_time": "lead_time_days",
    "currency": "currency",
    "trade_terms": "trade_terms",
    "incoterms": "trade_terms",
    "certifications": "certifications",
    "certification": "certifications",
    "selling_points": "selling_points",
}
CAPTURE_GAPS = {
    CaptureRequestGapReason.NO_ATTRIBUTE,
    CaptureRequestGapReason.MISSING_VALUE,
    CaptureRequestGapReason.UNCONFIRMED,
    CaptureRequestGapReason.NO_EVIDENCE,
    CaptureRequestGapReason.INFERRED_ONLY,
}
MAX_IDEMPOTENCY_KEY = 120
MAX_SPECS = 12
ANSWER_BUYER_SPEC_SCOPE = "answer_buyer_spec"
MCP_LINK_CAMPAIGN_PREFIX = "mcp:"


class McpSurfaceError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def list_verified_products(organization: Organization, *, query: str = "", limit: int = 20) -> dict:
    limit = _bounded_limit(limit)
    products = _product_queryset(organization)
    text = query.strip()
    if text:
        key = canonical_key(text)
        products = products.filter(
            Q(name__value__icontains=text)
            | Q(model_number__value__icontains=text)
            | Q(description__value__icontains=text)
            | Q(variants__sku__icontains=text)
            | Q(attributes__key__icontains=key)
            | Q(attributes__display_name__icontains=text)
        ).distinct()
    rows = []
    for product in products.order_by("-updated_at")[:limit]:
        fact = project_product_fact(product)
        rows.append(
            {
                "product_id": fact["product_id"],
                "name": fact["name"]["value"] if fact["name"]["buyer_quotable"] else None,
                "model_number": (
                    fact["model_number"]["value"]
                    if fact["model_number"]["buyer_quotable"]
                    else None
                ),
                "skus": fact["skus"],
                "buyer_catalog_eligible": fact["buyer_catalog_eligible"],
                "quotable_fact_count": len(fact["buyer_quotable_facts"]),
                "withheld_fact_count": len(fact["withheld_facts"]),
                "missing_fact_count": len(fact["missing_facts"]),
            }
        )
    return {
        "organization_slug": organization.slug,
        "query": text,
        "limit": limit,
        "products": rows,
        "policy": _policy(),
    }


def get_product_fact(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
) -> dict:
    product = resolve_product(
        organization,
        product_id=product_id,
        sku=sku,
        model_number=model_number,
    )
    return project_product_fact(product)


def get_inventory_snapshot(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
) -> dict:
    product = resolve_product(
        organization,
        product_id=product_id,
        sku=sku,
        model_number=model_number,
    )
    snapshots = InventorySnapshot.objects.filter(
        organization=organization,
        variant__product=product,
    ).select_related("connection", "variant")
    if sku.strip():
        snapshots = snapshots.filter(variant__sku=sku.strip())
    rows = []
    for snapshot in snapshots.order_by("variant__sku", "warehouse_id", "location_id"):
        rows.append(
            {
                "sku": snapshot.variant.sku,
                "variant_id": str(snapshot.variant_id),
                "external_sku_id": snapshot.external_sku_id,
                "warehouse_id": snapshot.warehouse_id,
                "warehouse_name": snapshot.warehouse_name,
                "location_id": snapshot.location_id,
                "location_name": snapshot.location_name,
                "on_hand_quantity": _decimal(snapshot.on_hand_quantity),
                "available_quantity": _decimal(snapshot.available_quantity),
                "reserved_quantity": _decimal(snapshot.reserved_quantity),
                "inventory_status": snapshot.inventory_status,
                "source": snapshot.connection.name,
                "source_kind": snapshot.connection.kind,
                "source_provider": snapshot.connection.provider_key,
                "connection_status": snapshot.connection.status,
                "source_updated_at": snapshot.source_updated_at.isoformat(),
                "synced_at": snapshot.synced_at.isoformat(),
            }
        )
    return {
        "product_id": str(product.id),
        "authority": "external_wms_or_erp",
        "read_only": True,
        "is_snapshot": True,
        "authoritative_live": False,
        "buyer_visible_inventory": json_safe(
            public_inventory_for_product(
                product=product,
                page_type=SharePageType.PUBLIC_CATALOG,
            )
        ),
        "snapshots": rows,
        "gap_reason": None if rows else "NO_SNAPSHOT",
        "message": (
            "Quantities are a read-only external snapshot with a source and timestamp. "
            "Showra is not the live inventory authority."
            if rows
            else "No inventory snapshot is on file. Do not guess availability."
        ),
    }


def get_buyer_showroom_url(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
    buyer_label: str = "",
    idempotency_key: str = "",
    language: str = "en",
    page_id: str = "",
) -> dict:
    if language != "en":
        raise McpSurfaceError(
            "LANGUAGE_NOT_SUPPORTED",
            "This MCP surface generates English buyer pages. Pass language='en'.",
        )
    product = resolve_product(
        organization,
        product_id=product_id,
        sku=sku,
        model_number=model_number,
    )
    _require_shareable(product)
    approved_page_id = page_id.strip()
    if approved_page_id:
        page = _approved_buyer_page(organization, product, approved_page_id)
    else:
        page = _mcp_buyer_page(organization, product)
    origin = settings.SHOWRA_PUBLIC_ORIGIN.rstrip("/")
    label = buyer_label.strip()
    link = None
    link_replayed = False
    if page.type == SharePageType.TARGETED:
        link, link_replayed = _get_or_create_mcp_link(
            organization,
            page,
            product,
            buyer_label=label,
            idempotency_key=idempotency_key,
            origin=origin,
        )
        share_url = f"{origin}/s/{link.token}?lang=en"
        product_url = f"{origin}/s/{link.token}/products/{product.id}?lang=en"
        catalog_url = None
    else:
        catalog_url = f"{origin}/p/{page.public_slug}?lang=en"
        product_url = f"{origin}/p/{page.public_slug}/products/{product.id}?lang=en"
        share_url = None
    payload = {
        "product_id": str(product.id),
        "language": "en",
        "page_id": str(page.id),
        "public_slug": page.public_slug,
        "seo_index": page.seo_index,
        "page_scope": "approved_page" if approved_page_id else "mcp_buyer_page",
        "catalog_url": catalog_url,
        "product_url": product_url,
        "share_url": share_url,
        "share_token": link.token if link else None,
        "recipient_name": link.recipient_name if link else "",
        "replayed": link_replayed,
        "inquiry_note": (
            "Buyers request a quotation on this page. This tool does not send email, "
            "messages, or forms."
        ),
    }
    if not label or link is not None:
        return payload
    link, link_replayed = _get_or_create_mcp_link(
        organization,
        page,
        product,
        buyer_label=label,
        idempotency_key=idempotency_key,
        origin=origin,
    )
    payload.update(_share_fields(origin, link, replayed=link_replayed))
    return payload


def request_warehouse_capture(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
    requested_spec: str,
    buyer_question: str = "",
    buyer_label: str = "",
    idempotency_key: str,
    agent_id: str = "",
) -> dict:
    product = resolve_product(
        organization,
        product_id=product_id,
        sku=sku,
        model_number=model_number,
    )
    return _capture_or_refuse(
        organization,
        product,
        requested_spec=requested_spec,
        buyer_question=buyer_question,
        buyer_label=buyer_label,
        idempotency_key=idempotency_key,
        agent_id=agent_id,
    )


def answer_buyer_spec(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
    requested_specs: list[str],
    buyer_question: str = "",
    buyer_label: str = "",
    idempotency_key: str,
    agent_id: str = "",
) -> dict:
    if not isinstance(requested_specs, list) or not requested_specs:
        raise McpSurfaceError("SPECS_REQUIRED", "Pass at least one requested specification.")
    if len(requested_specs) > MAX_SPECS:
        raise McpSurfaceError(
            "TOO_MANY_SPECS",
            f"Ask for at most {MAX_SPECS} specifications at once.",
        )
    product = resolve_product(
        organization,
        product_id=product_id,
        sku=sku,
        model_number=model_number,
    )
    parent_key = _require_idempotency_key(idempotency_key)
    normalized_specs = []
    for spec in requested_specs:
        if not isinstance(spec, str) or not spec.strip():
            raise McpSurfaceError("SPECS_REQUIRED", "Each requested specification must be text.")
        normalized_specs.append(spec.strip())
    digest = _request_hash(
        {
            "product_id": str(product.id),
            "requested_specs": normalized_specs,
            "buyer_question": buyer_question.strip(),
            "buyer_label": buyer_label.strip(),
        }
    )
    try:
        with transaction.atomic():
            existing = (
                McpToolReceipt.objects.select_for_update()
                .filter(
                    organization=organization,
                    scope=ANSWER_BUYER_SPEC_SCOPE,
                    idempotency_key=parent_key,
                )
                .first()
            )
            if existing:
                if existing.request_hash != digest:
                    raise McpSurfaceError(
                        "IDEMPOTENCY_CONFLICT",
                        "This Idempotency-Key was already used for a different buyer inquiry.",
                    )
                return _replay_receipt(existing)
            receipt = McpToolReceipt.objects.create(
                organization=organization,
                scope=ANSWER_BUYER_SPEC_SCOPE,
                idempotency_key=parent_key,
                request_hash=digest,
                response_body={},
            )
            answers = [
                _capture_or_refuse(
                    organization,
                    product,
                    requested_spec=spec,
                    buyer_question=buyer_question,
                    buyer_label=buyer_label,
                    idempotency_key=_child_key(parent_key, canonical_key(spec)),
                    agent_id=agent_id,
                )
                for spec in normalized_specs
            ]
            body = {
                "product_id": str(product.id),
                "organization_slug": organization.slug,
                "policy": _policy()["quote_rule"],
                "answers": answers,
                "replayed": False,
            }
            receipt.response_body = json_safe(body)
            receipt.save(update_fields=["response_body", "updated_at"])
            return body
    except IntegrityError:
        raced = McpToolReceipt.objects.get(
            organization=organization,
            scope=ANSWER_BUYER_SPEC_SCOPE,
            idempotency_key=parent_key,
        )
        if raced.request_hash != digest:
            raise McpSurfaceError(
                "IDEMPOTENCY_CONFLICT",
                "This Idempotency-Key was already used for a different buyer inquiry.",
            ) from None
        return _replay_receipt(raced)


def resolve_product(
    organization: Organization,
    *,
    product_id: str = "",
    sku: str = "",
    model_number: str = "",
) -> Product:
    queryset = _product_queryset(organization)
    if product_id.strip():
        try:
            product = queryset.filter(id=product_id.strip()).first()
        except ValidationError as error:
            raise McpSurfaceError(
                "INVALID_PRODUCT_ID",
                "product_id must be a UUID.",
            ) from error
        if product is None:
            raise McpSurfaceError(
                "PRODUCT_NOT_FOUND",
                "No product with that id exists in this organization.",
            )
        return product
    if sku.strip():
        product = queryset.filter(variants__sku=sku.strip()).distinct().first()
        if product is None:
            raise McpSurfaceError(
                "PRODUCT_NOT_FOUND",
                "No product with that SKU exists in this organization.",
            )
        return product
    if model_number.strip():
        matches = list(queryset.filter(model_number__value=model_number.strip()).distinct()[:2])
        if not matches:
            raise McpSurfaceError(
                "PRODUCT_NOT_FOUND",
                "No product with that model number exists in this organization.",
            )
        if len(matches) > 1:
            raise McpSurfaceError(
                "AMBIGUOUS_PRODUCT",
                "More than one product uses that model number. Pass product_id.",
            )
        return matches[0]
    raise McpSurfaceError(
        "PRODUCT_IDENTIFIER_REQUIRED",
        "Pass product_id, sku, or model_number.",
    )


def project_product_fact(product: Product) -> dict:
    evidence_by_id = {str(item.id): item for item in product.evidences.all()}
    assets_by_id = {str(item.id): item for item in product.assets.all()}
    attributes = list(product.attributes.all())
    quotable = []
    withheld = []
    missing = []
    for attribute in attributes:
        record = _attribute_record(attribute, evidence_by_id)
        if record["buyer_quotable"]:
            quotable.append(record)
        elif record["gap_reason"] == CaptureRequestGapReason.MISSING_VALUE:
            missing.append(record)
        else:
            withheld.append(record)
    known_keys = {item.key for item in attributes}
    if product.category_id:
        for binding in product.category.attribute_bindings.all():
            definition = binding.attribute_definition
            if (
                binding.required
                and binding.status == "ACTIVE"
                and definition.scope == "PRODUCT"
                and definition.key not in known_keys
            ):
                missing.append(
                    {
                        "key": definition.key,
                        "display_name": definition.display_name,
                        "unit": definition.canonical_unit,
                        "aliases": list(definition.aliases or []),
                        "value": None,
                        "value_recorded": False,
                        "buyer_quotable": False,
                        "required": True,
                        "gap_reason": CaptureRequestGapReason.NO_ATTRIBUTE,
                        "source_type": None,
                        "confidence": None,
                        "confirmation_status": "unknown",
                        "value_status": "MISSING",
                        "visibility": "PUBLIC",
                        "evidence_ids": [],
                    }
                )
    commercial_quotable, commercial_withheld = _commercial_records(product, evidence_by_id)
    name = _identity_record("name", "Name", product.name, evidence_by_id)
    model_number = _identity_record(
        "model_number",
        "Model number",
        product.model_number,
        evidence_by_id,
    )
    description = _identity_record(
        "description",
        "Description",
        product.description,
        evidence_by_id,
    )
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    return {
        "product_id": str(product.id),
        "organization_slug": product.organization.slug,
        "status": product.status,
        "category": product.category.display_name if product.category_id else None,
        "buyer_catalog_eligible": product.status == ProductStatus.ACTIVE
        and terms.get("_demo_data") is not True,
        "name": name,
        "model_number": model_number,
        "description": description,
        "buyer_quotable_facts": quotable,
        "withheld_facts": withheld,
        "missing_facts": missing,
        "commercial": {"quotable": commercial_quotable, "withheld": commercial_withheld},
        "evidence": _public_evidence(
            [
                name,
                model_number,
                description,
                *quotable,
                *withheld,
                *missing,
                *commercial_quotable,
                *commercial_withheld,
            ],
            evidence_by_id,
            assets_by_id,
        ),
        "skus": [variant.sku for variant in product.variants.all()],
        "policy": _policy(),
    }


def canonical_key(value: str) -> str:
    slug = slugify(value.strip().lower().replace("_", "-").replace("%", " percent "))
    if not slug:
        slug = "spec-" + hashlib.sha256(value.encode()).hexdigest()[:12]
    return slug.replace("-", "_")[:120]


def _product_queryset(organization: Organization):
    return (
        Product.objects.filter(organization=organization)
        .select_related("organization", "category")
        .prefetch_related(
            "attributes__attribute_definition",
            "evidences",
            "assets",
            "variants",
            "category__attribute_bindings__attribute_definition",
        )
    )


def _attribute_record(attribute, evidence_by_id: dict) -> dict:
    evidence_ids = _known_evidence_ids(attribute.evidence_ids, evidence_by_id)
    gap = _gap_reason(
        value=attribute.value,
        value_status=attribute.value_status,
        confirmation_status=attribute.confirmation_status,
        source_type=attribute.source_type,
        evidence_ids=evidence_ids,
        visibility=attribute.visibility,
    )
    aliases = []
    if attribute.attribute_definition_id:
        aliases = list(attribute.attribute_definition.aliases or [])
    return {
        "key": attribute.key,
        "display_name": attribute.display_name,
        "unit": attribute.unit,
        "aliases": aliases,
        "value": attribute.value if gap is None else None,
        "value_recorded": not _value_missing(attribute.value),
        "buyer_quotable": gap is None,
        "required": False,
        "gap_reason": gap,
        "source_type": attribute.source_type,
        "confidence": _confidence(attribute.confidence),
        "confirmation_status": attribute.confirmation_status,
        "value_status": attribute.value_status,
        "visibility": attribute.visibility,
        "evidence_ids": evidence_ids,
    }


def _identity_record(key: str, label: str, raw, evidence_by_id: dict) -> dict:
    fact = raw if isinstance(raw, dict) else {}
    evidence_ids = _known_evidence_ids(fact.get("evidence_ids"), evidence_by_id)
    gap = _gap_reason(
        value=fact.get("value"),
        value_status="PRESENT",
        confirmation_status=fact.get("confirmation_status") or "unconfirmed",
        source_type=fact.get("source_type") or "",
        evidence_ids=evidence_ids,
        visibility="PUBLIC",
    )
    return {
        "key": key,
        "display_name": label,
        "value": fact.get("value") if gap is None else None,
        "value_recorded": not _value_missing(fact.get("value")),
        "buyer_quotable": gap is None,
        "gap_reason": gap,
        "source_type": fact.get("source_type") or None,
        "confidence": _confidence(fact.get("confidence")),
        "confirmation_status": fact.get("confirmation_status") or "unknown",
        "evidence_ids": evidence_ids,
    }


def _commercial_records(product: Product, evidence_by_id: dict) -> tuple[list, list]:
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    confirmed = set(terms.get("_confirmed_fields") or [])
    metadata = terms.get("_fact_metadata") if isinstance(terms.get("_fact_metadata"), dict) else {}
    quotable = []
    withheld = []
    for key in COMMERCIAL_FIELDS:
        raw = _commercial_value(product, terms, key)
        meta = metadata.get(key) if isinstance(metadata.get(key), dict) else {}
        evidence_ids = _known_evidence_ids(meta.get("evidence_ids"), evidence_by_id)
        confirmation = meta.get("confirmation_status") or (
            "confirmed" if key in confirmed else "unconfirmed"
        )
        if key not in confirmed:
            confirmation = "unconfirmed"
        gap = _gap_reason(
            value=raw,
            value_status="PRESENT",
            confirmation_status=confirmation,
            source_type=meta.get("source_type") or "",
            evidence_ids=evidence_ids,
            visibility="PUBLIC",
        )
        record = {
            "key": key,
            "display_name": key.replace("_", " "),
            "aliases": [alias for alias, target in COMMERCIAL_ALIASES.items() if target == key],
            "value": raw if gap is None else None,
            "value_recorded": not _value_missing(raw),
            "buyer_quotable": gap is None,
            "gap_reason": gap,
            "source_type": meta.get("source_type") or None,
            "confidence": _confidence(meta.get("confidence", 1 if gap is None else None)),
            "confirmation_status": confirmation,
            "evidence_ids": evidence_ids,
            "unit": "",
        }
        if gap is None:
            quotable.append(record)
        else:
            withheld.append(record)
    return quotable, withheld


def _commercial_value(product: Product, terms: dict, key: str):
    if key == "certifications":
        return product.certifications or None
    if key == "selling_points":
        return product.selling_points or None
    return terms.get(key)


def _gap_reason(
    *,
    value,
    value_status: str,
    confirmation_status: str,
    source_type: str,
    evidence_ids: list[str],
    visibility: str,
) -> str | None:
    if value_status != "PRESENT" or _value_missing(value):
        return CaptureRequestGapReason.MISSING_VALUE
    if source_type == "inferred":
        return CaptureRequestGapReason.INFERRED_ONLY
    if confirmation_status != "confirmed":
        return CaptureRequestGapReason.UNCONFIRMED
    if not evidence_ids:
        return CaptureRequestGapReason.NO_EVIDENCE
    if visibility != "PUBLIC":
        return "NOT_BUYER_VISIBLE"
    return None


def _value_missing(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return bool(isinstance(value, (list, dict)) and len(value) == 0)


def _known_evidence_ids(raw_ids, evidence_by_id: dict) -> list[str]:
    if not isinstance(raw_ids, list):
        return []
    return [str(item) for item in raw_ids if str(item) in evidence_by_id]


def _public_evidence(records: list[dict], evidence_by_id: dict, assets_by_id: dict) -> list[dict]:
    """Evidence a buyer may cite: referenced by a quotable fact, with private text removed."""
    payloads = []
    seen: set[str] = set()
    for record in records:
        if not record.get("buyer_quotable"):
            record["evidence_ids"] = []
            continue
        for evidence_id in record.get("evidence_ids") or []:
            if evidence_id in seen:
                continue
            seen.add(evidence_id)
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                continue
            payload = _evidence_payload(evidence, assets_by_id)
            if payload.get("public_visibility") != "PUBLIC":
                payload["raw_text"] = None
            payloads.append(payload)
    return payloads


def _evidence_payload(evidence, assets_by_id: dict) -> dict:
    asset = None
    if evidence.source_asset_id:
        asset = assets_by_id.get(str(evidence.source_asset_id))
    return {
        "id": str(evidence.id),
        "type": evidence.type,
        "raw_text": evidence.raw_text,
        "source_asset_id": str(evidence.source_asset_id) if evidence.source_asset_id else None,
        "asset_type": asset.type if asset else None,
        "generated": asset.generated if asset else None,
        "public_visibility": asset.public_visibility if asset else None,
        "immutable_original": bool(asset and str(asset.type).startswith("ORIGINAL_")),
    }


def _capture_or_refuse(
    organization: Organization,
    product: Product,
    *,
    requested_spec: str,
    buyer_question: str,
    buyer_label: str,
    idempotency_key: str,
    agent_id: str,
) -> dict:
    if not requested_spec or not str(requested_spec).strip():
        raise McpSurfaceError("SPECS_REQUIRED", "Each requested specification must be text.")
    fact = project_product_fact(product)
    record, kind = _match_spec(fact, requested_spec)
    base = {
        "requested_spec": requested_spec.strip(),
        "product_id": str(product.id),
        "matched_key": record["key"] if record else canonical_key(requested_spec),
        "display_name": record["display_name"] if record else requested_spec.strip()[:160],
        "unit": (record or {}).get("unit") or "",
        "value": None,
        "source_type": (record or {}).get("source_type"),
        "confidence": (record or {}).get("confidence"),
        "confirmation_status": (record or {}).get("confirmation_status"),
        "evidence_ids": (record or {}).get("evidence_ids") or [],
        "gap_reason": (record or {}).get("gap_reason") or CaptureRequestGapReason.NO_ATTRIBUTE,
        "capture_request": None,
    }
    if record and record["buyer_quotable"]:
        evidence_ids = set(record["evidence_ids"])
        return {
            **base,
            "answer_policy": "QUOTE_VERIFIED",
            "value": record["value"],
            "gap_reason": None,
            "evidence": [item for item in fact["evidence"] if item["id"] in evidence_ids],
            "message": (
                "Quote this value only, and name its source_type. "
                "Do not add specifications that are not in this response."
            ),
        }
    if kind == "commercial" or canonical_key(requested_spec) in COMMERCIAL_ALIASES:
        return {
            **base,
            "answer_policy": "REFUSE_UNCONFIRMED_COMMERCIAL",
            "message": (
                "This commercial term is not a confirmed Showra fact. Do not invent a price, "
                "MOQ, or lead time. Send the buyer the showroom inquiry page."
            ),
        }
    if base["gap_reason"] == "NOT_BUYER_VISIBLE":
        return {
            **base,
            "answer_policy": "REFUSE_NOT_BUYER_VISIBLE",
            "message": (
                "This fact is confirmed inside the organization but is not approved for buyers. "
                "Do not quote it."
            ),
        }
    capture = _open_capture_request(
        organization,
        product,
        attribute_key=base["matched_key"],
        display_name=base["display_name"],
        gap_reason=base["gap_reason"],
        buyer_question=buyer_question,
        buyer_label=buyer_label,
        idempotency_key=idempotency_key,
        agent_id=agent_id,
        confirmation_status=base["confirmation_status"],
        source_type=base["source_type"],
        value_recorded=bool(record and record.get("value_recorded")),
    )
    return {
        **base,
        "answer_policy": "REFUSE_AND_REQUEST_CAPTURE",
        "capture_request": capture,
        "message": (
            "This specification has no verified evidence. The value is omitted on purpose. "
            "A warehouse capture request was logged. Do not guess a number or grade."
        ),
    }


def _match_spec(fact: dict, requested_spec: str) -> tuple[dict | None, str]:
    key = canonical_key(requested_spec)
    commercial_key = COMMERCIAL_ALIASES.get(key)
    if commercial_key:
        for record in fact["commercial"]["quotable"] + fact["commercial"]["withheld"]:
            if record["key"] == commercial_key:
                return record, "commercial"
        return None, "commercial"
    index: dict[str, tuple[str, dict]] = {}
    for kind, records in (
        ("attribute", fact["buyer_quotable_facts"]),
        ("attribute", fact["withheld_facts"]),
        ("attribute", fact["missing_facts"]),
    ):
        for record in records:
            keys = [record["key"], record["display_name"], *record.get("aliases", [])]
            for alias in keys:
                index.setdefault(canonical_key(str(alias)), (kind, record))
    for field in ("name", "model_number", "description"):
        record = fact[field]
        index.setdefault(canonical_key(field), ("identity", record))
        index.setdefault(canonical_key(record["display_name"]), ("identity", record))
    matched = index.get(key)
    if matched is None:
        return None, "attribute"
    return matched[1], matched[0]


def _open_capture_request(
    organization: Organization,
    product: Product,
    *,
    attribute_key: str,
    display_name: str,
    gap_reason: str,
    buyer_question: str,
    buyer_label: str,
    idempotency_key: str,
    agent_id: str,
    confirmation_status: str | None,
    source_type: str | None,
    value_recorded: bool,
) -> dict:
    key = _require_idempotency_key(idempotency_key)
    question = buyer_question.strip()[:4000]
    label = buyer_label.strip()[:255]
    digest = _request_hash(
        {
            "product_id": str(product.id),
            "attribute_key": attribute_key,
            "buyer_question": question,
            "buyer_label": label,
        }
    )
    existing = WarehouseCaptureRequest.objects.filter(
        organization=organization,
        idempotency_key=key,
    ).first()
    if existing:
        if existing.request_hash != digest:
            raise McpSurfaceError(
                "IDEMPOTENCY_CONFLICT",
                "This Idempotency-Key was already used for a different capture request.",
            )
        return _capture_payload(existing, replayed=True, deduped=False)
    open_row = WarehouseCaptureRequest.objects.filter(
        organization=organization,
        product=product,
        attribute_key=attribute_key,
        status=CaptureRequestStatus.OPEN,
    ).first()
    if open_row:
        return _capture_payload(open_row, replayed=False, deduped=True)
    snapshot = {
        "gap_reason": gap_reason,
        "confirmation_status": confirmation_status,
        "source_type": source_type,
        "value_recorded": value_recorded,
        "value": None,
    }
    try:
        with transaction.atomic():
            session = CaptureSession.objects.create(
                organization=organization,
                profile=CaptureProfile.QUALITY,
                status=CaptureSessionStatus.NEEDS_INPUT,
                candidate_category=display_name[:160],
            )
            CaptureAnswer.objects.create(
                organization=organization,
                session=session,
                question_key=attribute_key,
                question_text=question or f"Capture verified evidence for {display_name}.",
                answer_text="",
                marked_unknown=True,
            )
            row = WarehouseCaptureRequest.objects.create(
                organization=organization,
                product=product,
                session=session,
                attribute_key=attribute_key,
                display_name=display_name[:160],
                buyer_question=question,
                buyer_label=label,
                agent_id=(agent_id or "showra-mcp")[:120],
                gap_reason=gap_reason,
                status=CaptureRequestStatus.OPEN,
                idempotency_key=key,
                request_hash=digest,
                fact_snapshot=snapshot,
            )
            Notification.objects.create(
                organization=organization,
                type="warehouse_capture_requested",
                title=f"Warehouse capture needed: {display_name[:180]}",
                message=(
                    question
                    or f"A buyer asked for {display_name}. No verified evidence is on file."
                ),
                entity_type="WarehouseCaptureRequest",
                entity_id=row.id,
                action_url=f"/products/{product.id}",
            )
            AuditLog.objects.create(
                organization=organization,
                action="mcp.warehouse_capture_requested",
                entity_type="WarehouseCaptureRequest",
                entity_id=row.id,
                after={
                    "product_id": str(product.id),
                    "attribute_key": attribute_key,
                    "gap_reason": gap_reason,
                    "value": None,
                },
            )
    except IntegrityError:
        raced = WarehouseCaptureRequest.objects.filter(
            organization=organization,
            product=product,
            attribute_key=attribute_key,
            status=CaptureRequestStatus.OPEN,
        ).first()
        if raced is None:
            raise
        return _capture_payload(raced, replayed=False, deduped=True)
    return _capture_payload(row, replayed=False, deduped=False)


def _capture_payload(row: WarehouseCaptureRequest, *, replayed: bool, deduped: bool) -> dict:
    return {
        "capture_request_id": str(row.id),
        "status": row.status,
        "product_id": str(row.product_id),
        "attribute_key": row.attribute_key,
        "display_name": row.display_name,
        "gap_reason": row.gap_reason,
        "buyer_question": row.buyer_question,
        "session_id": str(row.session_id) if row.session_id else None,
        "replayed": replayed,
        "deduped": deduped,
        "value": None,
    }


def _page_is_live(page: SharePage) -> bool:
    if page.status != SharePageStatus.PUBLISHED:
        return False
    return page.expires_at is None or page.expires_at > timezone.now()


def _approved_buyer_page(organization: Organization, product: Product, page_id: str) -> SharePage:
    try:
        page = SharePage.objects.get(organization=organization, id=page_id)
    except (SharePage.DoesNotExist, ValidationError) as error:
        raise McpSurfaceError(
            "PAGE_NOT_FOUND",
            "No page with that id exists in this organization.",
        ) from error
    if page.language != "en" or not _page_is_live(page):
        raise McpSurfaceError(
            "PAGE_NOT_APPROVED",
            "Pass a published, unexpired English page, or omit page_id.",
        )
    listed = SharePageProduct.objects.filter(page=page, product=product, is_visible=True).exists()
    if not listed:
        raise McpSurfaceError(
            "PRODUCT_NOT_ON_PAGE",
            "That page does not already include this product. This tool will not add it.",
        )
    return page


def _mcp_buyer_page(organization: Organization, product: Product) -> SharePage:
    """Return a token-gated page containing only this product.

    The organization row serializes bootstrap calls on databases that support
    row locks. The unique SharePageProduct constraint remains the final guard
    for the product attachment itself.
    """
    with transaction.atomic():
        locked_organization = Organization.objects.select_for_update().get(pk=organization.pk)
        candidates = SharePage.objects.filter(
            organization=locked_organization,
            type=SharePageType.TARGETED,
            status=SharePageStatus.PUBLISHED,
            language="en",
            seo_index=False,
            configuration__mcp_buyer_page=True,
            configuration__mcp_product_id=str(product.id),
        ).order_by("-created_at")
        for page in candidates:
            if _page_is_live(page):
                _ensure_page_product(page, product)
                return page
        brand = locked_organization.brand_name or locked_organization.name
        page = SharePage.objects.create(
            organization=locked_organization,
            name=f"{brand} buyer page",
            type=SharePageType.TARGETED,
            status=SharePageStatus.PUBLISHED,
            public_slug=None,
            language="en",
            currency=locked_organization.default_currency or "USD",
            seo_index=False,
            published_at=timezone.now(),
            expires_at=None,
            configuration={
                "mcp_surface": True,
                "mcp_buyer_page": True,
                "mcp_product_id": str(product.id),
                "eyebrow": "Verified product facts",
                "hero_title": f"{brand} buyer showroom",
                "hero_description": (
                    "Published specifications include source and confirmation status. "
                    "Missing measurements are left blank."
                ),
                "cta_label": "Request a quotation",
                "response_promise": "Sales replies with confirmed facts only.",
                "response_hours": 24,
                "visible_commercial_fields": [
                    "currency",
                    "moq",
                    "lead_time_days",
                    "trade_terms",
                    "selling_points",
                    "certifications",
                    "inventory",
                    "variant_options",
                ],
                "downloads_allowed": True,
                "ai_labels_visible": True,
            },
        )
        _ensure_page_product(page, product)
        return page


def _ensure_page_product(page: SharePage, product: Product) -> None:
    position = SharePageProduct.objects.filter(page=page).count()
    SharePageProduct.objects.get_or_create(
        page=page,
        product=product,
        defaults={
            "organization": page.organization,
            "position": position,
            "is_visible": True,
        },
    )


def _require_shareable(product: Product) -> None:
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    if terms.get("_demo_data") is True:
        raise McpSurfaceError(
            "DEMO_PRODUCT_NOT_SHAREABLE",
            "Demo-flagged products cannot be shared as buyer showroom pages.",
        )
    if product.status != ProductStatus.ACTIVE:
        raise McpSurfaceError(
            "PRODUCT_NOT_PUBLISHED",
            "Only active products can be placed on a buyer showroom.",
        )


def _mcp_campaign(key: str, product_id) -> str:
    digest = hashlib.sha256(f"{key}:{product_id}".encode()).hexdigest()[:40]
    return f"{MCP_LINK_CAMPAIGN_PREFIX}{digest}"


def _get_or_create_mcp_link(
    organization: Organization,
    page: SharePage,
    product: Product,
    *,
    buyer_label: str,
    idempotency_key: str,
    origin: str,
) -> tuple[ShareLink, bool]:
    label = buyer_label.strip()
    key = _require_idempotency_key(idempotency_key) if label else f"anonymous:{page.id}"
    campaign = _mcp_campaign(key, product.id)
    existing = ShareLink.objects.filter(
        organization=organization,
        page=page,
        campaign=campaign,
    ).first()
    if existing:
        _share_link_payload(origin, existing, label)
        return existing, True
    try:
        with transaction.atomic():
            return ShareLink.objects.create(
                organization=organization,
                page=page,
                label="Buyer inquiry page",
                recipient_name=label,
                campaign=campaign,
                source=ShareLinkSource.OTHER,
                is_active=True,
            ), False
    except IntegrityError:
        raced = ShareLink.objects.filter(
            organization=organization,
            page=page,
            campaign=campaign,
        ).first()
        if raced is None:
            raise
        _share_link_payload(origin, raced, label)
        return raced, True


def _share_link_payload(origin: str, link: ShareLink, label: str) -> dict:
    if link.recipient_name != label:
        raise McpSurfaceError(
            "IDEMPOTENCY_CONFLICT",
            "This Idempotency-Key was already used for a different buyer showroom link.",
        )
    return _share_fields(origin, link, replayed=True)


def _replay_receipt(row: McpToolReceipt) -> dict:
    body = json.loads(json.dumps(row.response_body))
    body["replayed"] = True
    for answer in body.get("answers") or []:
        capture = answer.get("capture_request") if isinstance(answer, dict) else None
        if isinstance(capture, dict):
            capture["replayed"] = True
    return body


def _share_fields(origin: str, link: ShareLink, *, replayed: bool) -> dict:
    return {
        "share_url": f"{origin}/s/{link.token}?lang=en",
        "share_token": link.token,
        "recipient_name": link.recipient_name,
        "replayed": replayed,
    }


def _require_idempotency_key(value: str) -> str:
    key = value.strip()
    if not key:
        raise McpSurfaceError(
            "IDEMPOTENCY_KEY_REQUIRED",
            "Creating a capture request or buyer link requires an Idempotency-Key.",
        )
    if len(key) > MAX_IDEMPOTENCY_KEY:
        raise McpSurfaceError(
            "IDEMPOTENCY_KEY_TOO_LONG",
            f"Idempotency-Key must be {MAX_IDEMPOTENCY_KEY} characters or fewer.",
        )
    return key


def _child_key(parent: str, attribute_key: str) -> str:
    candidate = f"{parent}:{attribute_key}"
    if len(candidate) <= MAX_IDEMPOTENCY_KEY:
        return candidate
    digest = hashlib.sha256(candidate.encode()).hexdigest()[:24]
    return f"{parent[:90]}:{digest}"


def _request_hash(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _bounded_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError) as error:
        raise McpSurfaceError("INVALID_LIMIT", "limit must be an integer.") from error
    if value < 1 or value > 50:
        raise McpSurfaceError("INVALID_LIMIT", "limit must be between 1 and 50.")
    return value


def _confidence(value) -> str | None:
    if value is None or value == "":
        return None
    return format(Decimal(str(value)), "f")


def _decimal(value: Decimal) -> str:
    text = format(Decimal(value).normalize(), "f")
    if text in {"-0", "0E+0"}:
        return "0"
    return text


def _policy() -> dict:
    return {
        "quote_rule": (
            "Quote buyer_quotable facts only. Missing and withheld fields have value null "
            "and must not be filled in from memory, brochures, or model inference."
        ),
        "inventory_authority": "external_wms_or_erp_snapshot",
    }
