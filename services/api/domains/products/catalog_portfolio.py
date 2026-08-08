import hashlib
import json
import logging
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from domains.accounts.models import Organization

from .models import (
    CatalogPortfolioRevision,
    CatalogProductEventOutbox,
    CatalogProductEventType,
    CatalogProductSnapshot,
    CatalogProductSnapshotHead,
    CatalogPublicationStatus,
    Product,
    ProductStatus,
)

logger = logging.getLogger(__name__)

CATALOG_PORTFOLIO_CONTRACT_VERSION = "1.0"
SNAPSHOT_ELIGIBLE_STATUSES = {
    ProductStatus.ACTIVE,
    ProductStatus.PAUSED,
    ProductStatus.ARCHIVED,
}


class CatalogProductContractError(ValueError):
    """A published Catalog product cannot be represented by the frozen v1 contract."""


def canonicalize(value):
    if isinstance(value, dict):
        return {str(key): canonicalize(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [canonicalize(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = value.astimezone(UTC)
        rendered = value.isoformat(timespec="microseconds")
        return rendered.replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    return value


def canonical_json_bytes(value) -> bytes:
    return json.dumps(
        canonicalize(value),
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def normalized_content_hash(value) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def prefixed_content_hash(value) -> str:
    return f"sha256:{normalized_content_hash(value)}"


def snapshot_contract_document(
    *,
    snapshot_id,
    snapshot_version: int,
    product_sequence: int,
    created_at: datetime,
    content: dict,
) -> dict:
    """Build the exact public v1 snapshot document, excluding content_hash."""

    return canonicalize(
        {
            **content,
            "snapshot_id": snapshot_id,
            "snapshot_version": snapshot_version,
            "sequence": product_sequence,
            "created_at": created_at,
        }
    )


def catalog_product_event_document(event: CatalogProductEventOutbox) -> dict:
    """Project an outbox row to the exact public v1 event envelope."""

    return canonicalize(
        {
            "contract_version": event.contract_version,
            "event_id": event.id,
            "event_cursor": event.portfolio_revision,
            "event_type": event.event_type,
            "organization_id": event.organization_id,
            "product_id": event.product_id,
            "snapshot_id": event.snapshot_id,
            "snapshot_version": event.snapshot_version,
            "sequence": event.product_sequence,
            "occurred_at": event.created_at,
            "changed_fields": event.changed_fields,
            "payload": event.payload,
        }
    )


def _publication_status(product: Product) -> str:
    return {
        ProductStatus.ACTIVE: CatalogPublicationStatus.PUBLISHED,
        ProductStatus.PAUSED: CatalogPublicationStatus.PAUSED,
        ProductStatus.ARCHIVED: CatalogPublicationStatus.ARCHIVED,
    }[product.status]


def _fact_value(raw):
    if not isinstance(raw, dict):
        return None
    value = raw.get("value")
    return value if value not in ("", [], {}) else None


def _text_fact_value(raw) -> str | None:
    value = _fact_value(raw)
    if value is None:
        return None
    rendered = str(value).strip()
    return rendered or None


def _evidence_ids(raw_ids, valid_evidence_ids: set[str]) -> list[str]:
    if not isinstance(raw_ids, list):
        return []
    return sorted({str(item) for item in raw_ids if str(item) in valid_evidence_ids})


def _contract_fact(*, key: str, value, evidence_ids: list[str], confirmed: bool, unit=None):
    """Return only fields permitted by catalog-product-snapshot.v1.

    A value without evidence is deliberately UNKNOWN, including legacy values marked
    confirmed. Evidence-backed but not explicitly confirmed values remain an inference.
    """

    if evidence_ids and confirmed:
        epistemic_type = "VERIFIED_FACT"
    elif evidence_ids:
        epistemic_type = "SUPPORTED_INFERENCE"
    else:
        epistemic_type = "UNKNOWN"
    return canonicalize(
        {
            "key": key,
            "value": value,
            "unit": unit or None,
            "epistemic_type": epistemic_type,
            "evidence_ids": evidence_ids,
        }
    )


def _internal_fact(
    *,
    key: str,
    value,
    valid_evidence_ids: set[str],
    raw_evidence_ids=None,
    confirmation_status: str = "unconfirmed",
    source_type: str = "inferred",
    unit=None,
) -> dict:
    evidence_ids = _evidence_ids(raw_evidence_ids or [], valid_evidence_ids)
    return {
        "contract_fact": _contract_fact(
            key=key,
            value=value,
            unit=unit,
            evidence_ids=evidence_ids,
            confirmed=confirmation_status == "confirmed",
        ),
        # Internal provenance is intentionally not included in the public contract.
        "source_type": source_type,
        "confirmation_status": confirmation_status,
    }


def _evidence_payload(evidence) -> dict:
    payload = canonicalize(
        {
            "evidence_id": evidence.id,
            "evidence_type": evidence.type,
            "source_asset_id": evidence.source_asset_id,
            "raw_text": evidence.raw_text,
        }
    )
    return {**payload, "content_hash": prefixed_content_hash(payload)}


def _build_evidence_bundle(product: Product) -> list[dict]:
    return [
        _evidence_payload(item)
        for item in sorted(product.evidences.all(), key=lambda item: str(item.id))
    ]


def _base_internal_fact(product: Product, key: str, valid_evidence_ids: set[str]) -> dict:
    raw = getattr(product, key)
    fact = raw if isinstance(raw, dict) else {}
    return _internal_fact(
        key=key,
        value=_fact_value(fact),
        valid_evidence_ids=valid_evidence_ids,
        raw_evidence_ids=fact.get("evidence_ids"),
        source_type=str(fact.get("source_type") or "inferred"),
        confirmation_status=str(fact.get("confirmation_status") or "unconfirmed"),
    )


def _attribute_internal_facts(product: Product, valid_evidence_ids: set[str]) -> list[dict]:
    result = []
    for attribute in sorted(product.attributes.all(), key=lambda item: (item.key, str(item.id))):
        result.append(
            _internal_fact(
                key=attribute.key,
                value=attribute.value,
                unit=attribute.unit,
                valid_evidence_ids=valid_evidence_ids,
                raw_evidence_ids=attribute.evidence_ids,
                source_type=attribute.source_type,
                confirmation_status=attribute.confirmation_status,
            )
        )
    return result


def _commercial_internal_facts(product: Product, valid_evidence_ids: set[str]) -> dict[str, dict]:
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    confirmed_fields = {
        str(item) for item in terms.get("_confirmed_fields", []) if isinstance(item, str)
    }
    metadata = terms.get("_fact_metadata", {})
    metadata = metadata if isinstance(metadata, dict) else {}
    values = {
        "allowed_regions": terms.get("allowed_regions"),
        "moq": terms.get("moq"),
        "lead_time_days": terms.get("lead_time_days"),
        "certifications": product.certifications,
    }
    result = {}
    for key, value in values.items():
        fact_metadata = metadata.get(key, {})
        fact_metadata = fact_metadata if isinstance(fact_metadata, dict) else {}
        result[key] = _internal_fact(
            key=key,
            value=value,
            valid_evidence_ids=valid_evidence_ids,
            raw_evidence_ids=fact_metadata.get("evidence_ids", []),
            source_type=str(fact_metadata.get("source_type") or "declared"),
            confirmation_status="confirmed" if key in confirmed_fields else "unconfirmed",
        )
    return result


def _asset_summary(product: Product) -> dict:
    assets = list(product.assets.all())
    public_qa_passed_image_count = sum(
        1
        for asset in assets
        if asset.public_visibility == "PUBLIC"
        and asset.qa_status == "PASSED"
        and asset.mime_type.startswith("image/")
    )
    original_image_count = sum(1 for asset in assets if asset.type == "ORIGINAL_IMAGE")
    return {
        "public_qa_passed_image_count": public_qa_passed_image_count,
        "original_image_count": original_image_count,
        "page_payload_ready": public_qa_passed_image_count > 0,
    }


def build_core_product_material(product: Product) -> dict:
    """Collect product truth without importing any promotion-profile output.

    This is the stable source used to bind an enterprise confirmation to the exact
    Catalog facts, evidence and public assets it reviewed.  Keeping promotion data
    out of this document prevents publishing a profile from invalidating its own
    source hash.
    """

    evidence_bundle = _build_evidence_bundle(product)
    valid_evidence_ids = {item["evidence_id"] for item in evidence_bundle}
    fact_records = [
        _base_internal_fact(product, "name", valid_evidence_ids),
        _base_internal_fact(product, "model_number", valid_evidence_ids),
        _base_internal_fact(product, "description", valid_evidence_ids),
        *_attribute_internal_facts(product, valid_evidence_ids),
    ]
    return canonicalize(
        {
            "catalog_organization_id": str(product.organization_id),
            "catalog_product_id": str(product.id),
            "publication_status": _publication_status(product),
            "product_name": _text_fact_value(product.name),
            "model_number": _text_fact_value(product.model_number),
            "category": product.category.key if product.category_id else None,
            "fact_records": fact_records,
            "commercial_fact_records": _commercial_internal_facts(
                product,
                valid_evidence_ids,
            ),
            "asset_summary": _asset_summary(product),
            "evidence_bundle": evidence_bundle,
        }
    )


def product_truth_hash(product: Product) -> str:
    """Hash only current Catalog truth, never snapshot metadata or promotion output."""

    return normalized_content_hash(build_core_product_material(product))


def build_internal_product_material(product: Product) -> dict:
    """Collect rich Catalog-side provenance before projecting the strict public schema."""

    # Promotion authoring lives behind an internal Catalog workflow.  Only the
    # fail-closed projection of its single PUBLISHED version may cross the v1
    # boundary; drafts and merely confirmed material are deliberately invisible
    # to Growth.
    from .promotion_profiles import published_profile_projection

    core = build_core_product_material(product)
    return {
        **core,
        "promotion_projection": published_profile_projection(
            product,
            evidence_bundle=core["evidence_bundle"],
        ),
    }


def _verified_contract_value(record: dict):
    fact = record["contract_fact"]
    if fact["epistemic_type"] != "VERIFIED_FACT":
        return None
    return fact["value"]


def _commercial_constraints(internal: dict) -> dict:
    records = internal["commercial_fact_records"]
    allowed_regions = _verified_contract_value(records["allowed_regions"])
    if not isinstance(allowed_regions, list):
        allowed_regions = []
    allowed_regions = sorted({str(item).strip() for item in allowed_regions if str(item).strip()})
    moq = _verified_contract_value(records["moq"])
    lead_time_days = _verified_contract_value(records["lead_time_days"])
    moq = moq if isinstance(moq, int) and not isinstance(moq, bool) and moq >= 0 else None
    lead_time_days = (
        lead_time_days
        if isinstance(lead_time_days, int)
        and not isinstance(lead_time_days, bool)
        and lead_time_days >= 0
        else None
    )
    return {
        "allowed_regions": allowed_regions,
        "moq": moq,
        "lead_time_days": lead_time_days,
        "constraints_known": (
            bool(allowed_regions) and moq is not None and lead_time_days is not None
        ),
    }


def _verified_certifications(internal: dict) -> list[str]:
    value = _verified_contract_value(internal["commercial_fact_records"]["certifications"])
    if not isinstance(value, list):
        return []
    return sorted({str(item).strip() for item in value if str(item).strip()})


def build_product_snapshot_content(internal: dict) -> dict:
    """Project internal material to exactly catalog-product-snapshot.v1 (without metadata/hash)."""

    product_name = internal["product_name"]
    if not product_name:
        raise CatalogProductContractError("A published product requires a non-empty product name.")
    facts = [record["contract_fact"] for record in internal["fact_records"]]
    commercial_constraints = _commercial_constraints(internal)
    certifications = _verified_certifications(internal)
    promotion = internal.get("promotion_projection")
    if not isinstance(promotion, dict):
        promotion = None
    return canonicalize(
        {
            "contract_version": CATALOG_PORTFOLIO_CONTRACT_VERSION,
            "catalog_organization_id": internal["catalog_organization_id"],
            "catalog_product_id": internal["catalog_product_id"],
            "publication_status": internal["publication_status"],
            "product_name": product_name,
            "model_number": internal["model_number"],
            "category": internal["category"],
            "facts": facts,
            # Legacy Product fields are never auto-promoted.  These values exist
            # only after a separate evidence-bound enterprise confirmation and
            # immutable promotion-profile publication.
            "approved_claims": promotion["approved_claims"] if promotion else [],
            "applications": promotion["applications"] if promotion else [],
            "technical_constraints": (promotion["technical_constraints"] if promotion else []),
            "commercial_constraints": commercial_constraints,
            "capacity_snapshot": (
                promotion["capacity_snapshot"] if promotion else {"status": "UNKNOWN"}
            ),
            "certification_snapshot": (
                promotion["certification_snapshot"]
                if promotion
                else {
                    "certifications": certifications,
                    "external_claim_allowed": False,
                }
            ),
            "asset_summary": internal["asset_summary"],
            "cta_capabilities": promotion["cta_capabilities"] if promotion else [],
            "evidence_refs": [
                {
                    "evidence_id": item["evidence_id"],
                    "content_hash": item["content_hash"],
                }
                for item in internal["evidence_bundle"]
            ],
        }
    )


def build_normalized_product_content(product: Product) -> tuple[dict, list[dict]]:
    internal = build_internal_product_material(product)
    return build_product_snapshot_content(internal), internal["evidence_bundle"]


def _changed_fields(previous: dict | None, current: dict) -> list[str]:
    if previous is None:
        return sorted(current)
    return sorted(
        key for key in set(previous) | set(current) if previous.get(key) != current.get(key)
    )


def _event_type(previous: dict | None, current: dict) -> str:
    current_status = current["publication_status"]
    previous_status = previous.get("publication_status") if previous else None
    if current_status == CatalogPublicationStatus.ARCHIVED and previous_status != current_status:
        return CatalogProductEventType.PRODUCT_ARCHIVED
    if current_status == CatalogPublicationStatus.PUBLISHED and previous_status != current_status:
        return CatalogProductEventType.PRODUCT_PUBLISHED
    if previous and previous.get("capacity_snapshot") != current.get("capacity_snapshot"):
        return CatalogProductEventType.PRODUCT_CAPACITY_CHANGED
    if previous and previous.get("certification_snapshot") != current.get("certification_snapshot"):
        return CatalogProductEventType.PRODUCT_CERTIFICATION_CHANGED
    return CatalogProductEventType.PRODUCT_UPDATED


def ensure_catalog_product_snapshot(
    *,
    product_id,
) -> tuple[CatalogProductSnapshot | None, bool, CatalogProductEventOutbox | None]:
    """Create a new immutable snapshot and event iff normalized contract material changed."""

    with transaction.atomic():
        product = (
            # Lock only Product. PostgreSQL rejects FOR UPDATE applied to the
            # nullable side of the category LEFT JOIN.
            Product.objects.select_for_update(of=("self",))
            .select_related("organization", "category")
            .prefetch_related(
                "evidences",
                "attributes",
                "assets",
                "promotion_profiles__outbound_claims",
            )
            .get(id=product_id)
        )
        if product.status not in SNAPSHOT_ELIGIBLE_STATUSES:
            return None, False, None

        # Serializing on the organization row gives the portfolio a total revision order
        # even when different products are refreshed concurrently.
        Organization.objects.select_for_update().get(id=product.organization_id)
        revision_state, _ = CatalogPortfolioRevision.objects.select_for_update().get_or_create(
            organization=product.organization,
            defaults={"revision": 0},
        )
        head = (
            CatalogProductSnapshotHead.objects.select_for_update()
            .select_related("snapshot")
            .filter(product=product)
            .first()
        )
        content, evidence_bundle = build_normalized_product_content(product)
        material_hash = normalized_content_hash(content)
        if head is not None and head.snapshot.material_hash == material_hash:
            return head.snapshot, False, None

        previous_content = head.snapshot.content if head is not None else None
        snapshot_version = head.snapshot_version + 1 if head is not None else 1
        product_sequence = head.product_sequence + 1 if head is not None else 1
        portfolio_revision = revision_state.revision + 1
        publication_status = content["publication_status"]
        snapshot_id = uuid.uuid4()
        snapshot_created_at = timezone.now()
        contract_document = snapshot_contract_document(
            snapshot_id=snapshot_id,
            snapshot_version=snapshot_version,
            product_sequence=product_sequence,
            created_at=snapshot_created_at,
            content=content,
        )
        content_hash = normalized_content_hash(contract_document)
        snapshot = CatalogProductSnapshot.objects.create(
            id=snapshot_id,
            organization=product.organization,
            product=product,
            snapshot_version=snapshot_version,
            product_sequence=product_sequence,
            publication_status=publication_status,
            material_hash=material_hash,
            content_hash=content_hash,
            content=content,
            evidence_bundle=evidence_bundle,
            snapshot_created_at=snapshot_created_at,
        )
        event = CatalogProductEventOutbox.objects.create(
            organization=product.organization,
            event_type=_event_type(previous_content, content),
            product=product,
            snapshot=snapshot,
            snapshot_version=snapshot_version,
            product_sequence=product_sequence,
            portfolio_revision=portfolio_revision,
            changed_fields=_changed_fields(previous_content, content),
            payload={
                "snapshot_id": str(snapshot.id),
                "content_hash": f"sha256:{content_hash}",
                "publication_status": publication_status,
            },
            available_at=timezone.now(),
        )
        if head is None:
            CatalogProductSnapshotHead.objects.create(
                organization=product.organization,
                product=product,
                snapshot=snapshot,
                snapshot_version=snapshot_version,
                product_sequence=product_sequence,
                portfolio_revision=portfolio_revision,
            )
        else:
            head.snapshot = snapshot
            head.snapshot_version = snapshot_version
            head.product_sequence = product_sequence
            head.portfolio_revision = portfolio_revision
            head.save(
                update_fields=[
                    "snapshot",
                    "snapshot_version",
                    "product_sequence",
                    "portfolio_revision",
                    "updated_at",
                ]
            )
        revision_state.revision = portfolio_revision
        revision_state.save(update_fields=["revision", "updated_at"])
        return snapshot, True, event


def refresh_catalog_product_snapshot_safely(product_id) -> None:
    try:
        ensure_catalog_product_snapshot(product_id=product_id)
    except Product.DoesNotExist:
        return
    except Exception:
        logger.exception("Failed to refresh immutable Catalog snapshot for product %s", product_id)
