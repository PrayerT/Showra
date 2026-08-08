"""Strict Growth-side consumers for the versioned Catalog portfolio contracts.

The boundary models deliberately preserve UUID and RFC 3339 values as strings.  They
are part of the signed/hashable JSON document, so normalising them into Python objects
and serialising them again could silently change their lexical representation.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    field_validator,
    model_validator,
)

CONTRACT_VERSION_V1 = "1.0"
SHA256_PREFIX = "sha256:"

_AWARE_DATETIME_ADAPTER = TypeAdapter(AwareDatetime)


def _validate_uuid_text(value: str) -> str:
    try:
        UUID(value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("must be a valid UUID string") from exc
    return value


def _validate_rfc3339_text(value: str) -> str:
    try:
        _AWARE_DATETIME_ADAPTER.validate_python(value)
    except ValueError as exc:
        raise ValueError("must be an RFC 3339 date-time with an offset") from exc
    return value


UUIDText = Annotated[StrictStr, AfterValidator(_validate_uuid_text)]
RFC3339Text = Annotated[StrictStr, AfterValidator(_validate_rfc3339_text)]
HashValue = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
JsonObject = dict[StrictStr, JsonValue]


class StrictCatalogDTO(BaseModel):
    """Base class that rejects undeclared contract fields and mutation."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CatalogPublicationStatus(StrEnum):
    DRAFT = "DRAFT"
    PUBLISHED = "PUBLISHED"
    PAUSED = "PAUSED"
    ARCHIVED = "ARCHIVED"


class CapacityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    CONSTRAINED = "CONSTRAINED"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"


class EpistemicType(StrEnum):
    VERIFIED_FACT = "VERIFIED_FACT"
    SUPPORTED_INFERENCE = "SUPPORTED_INFERENCE"
    HYPOTHESIS = "HYPOTHESIS"
    UNKNOWN = "UNKNOWN"


class CatalogProductEventType(StrEnum):
    PRODUCT_PUBLISHED = "PRODUCT_PUBLISHED"
    PRODUCT_UPDATED = "PRODUCT_UPDATED"
    PRODUCT_ARCHIVED = "PRODUCT_ARCHIVED"
    PRODUCT_CAPACITY_CHANGED = "PRODUCT_CAPACITY_CHANGED"
    PRODUCT_CERTIFICATION_CHANGED = "PRODUCT_CERTIFICATION_CHANGED"


def _unique_text_items(values: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must contain unique items")
    return values


class CatalogAssetSummaryV1(StrictCatalogDTO):
    public_qa_passed_image_count: StrictInt = Field(ge=0)
    original_image_count: StrictInt = Field(ge=0)
    page_payload_ready: StrictBool


class CatalogClaimSummaryV1(StrictCatalogDTO):
    approved_count: StrictInt = Field(ge=0)
    critical_unknown_count: StrictInt = Field(ge=0)


class CatalogCommercialSummaryV1(StrictCatalogDTO):
    allowed_regions: tuple[StrictStr, ...]
    moq: StrictInt | None = Field(ge=0)
    lead_time_days: StrictInt | None = Field(ge=0)
    constraints_known: StrictBool

    @field_validator("allowed_regions")
    @classmethod
    def unique_allowed_regions(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="allowed_regions")


class CatalogPortfolioProductV1(StrictCatalogDTO):
    product_id: UUIDText
    snapshot_id: UUIDText
    snapshot_version: StrictInt = Field(ge=1)
    sequence: StrictInt = Field(ge=1)
    name: NonEmptyText
    model_number: StrictStr | None
    category: StrictStr | None
    status: CatalogPublicationStatus
    claim_summary: CatalogClaimSummaryV1
    commercial_summary: CatalogCommercialSummaryV1
    capacity_status: CapacityStatus
    certification_summary: tuple[StrictStr, ...]
    asset_summary: CatalogAssetSummaryV1
    content_hash: HashValue
    updated_at: RFC3339Text

    @field_validator("certification_summary")
    @classmethod
    def unique_certification_summary(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="certification_summary")


class CatalogPortfolioIndexV1(StrictCatalogDTO):
    contract_version: Literal["1.0"]
    catalog_organization_id: UUIDText
    portfolio_cursor: HashValue
    indexed_product_count: StrictInt = Field(ge=0)
    products: tuple[CatalogPortfolioProductV1, ...]
    next_cursor: StrictStr | None
    generated_at: RFC3339Text

    @model_validator(mode="after")
    def unique_page_products_and_snapshots(self) -> CatalogPortfolioIndexV1:
        product_ids = [item.product_id for item in self.products]
        snapshot_ids = [item.snapshot_id for item in self.products]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("products must contain unique product_id values")
        if len(snapshot_ids) != len(set(snapshot_ids)):
            raise ValueError("products must contain unique snapshot_id values")
        return self


class CatalogFactV1(StrictCatalogDTO):
    key: NonEmptyText
    value: JsonValue
    unit: StrictStr | None = None
    epistemic_type: EpistemicType
    evidence_ids: tuple[UUIDText, ...]

    @field_validator("evidence_ids")
    @classmethod
    def unique_evidence_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="evidence_ids")

    @model_validator(mode="after")
    def traceable_fact_has_evidence(self) -> CatalogFactV1:
        if (
            self.epistemic_type
            in {
                EpistemicType.VERIFIED_FACT,
                EpistemicType.SUPPORTED_INFERENCE,
            }
            and not self.evidence_ids
        ):
            raise ValueError("verified facts and supported inferences require evidence")
        return self


class CatalogApprovedClaimV1(StrictCatalogDTO):
    claim_id: NonEmptyText
    key: NonEmptyText
    text: NonEmptyText
    evidence_ids: tuple[UUIDText, ...] = Field(min_length=1)
    approval_scope: Literal["OUTBOUND"]

    @field_validator("evidence_ids")
    @classmethod
    def unique_evidence_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="evidence_ids")


class CatalogEvidenceRefV1(StrictCatalogDTO):
    evidence_id: UUIDText
    content_hash: HashValue


class CatalogProductSnapshotV1(StrictCatalogDTO):
    contract_version: Literal["1.0"]
    catalog_organization_id: UUIDText
    catalog_product_id: UUIDText
    snapshot_id: UUIDText
    snapshot_version: StrictInt = Field(ge=1)
    sequence: StrictInt = Field(ge=1)
    publication_status: CatalogPublicationStatus
    product_name: NonEmptyText
    model_number: StrictStr | None
    category: StrictStr | None
    facts: tuple[CatalogFactV1, ...]
    approved_claims: tuple[CatalogApprovedClaimV1, ...]
    applications: tuple[CatalogFactV1, ...]
    technical_constraints: tuple[CatalogFactV1, ...]
    commercial_constraints: JsonObject
    capacity_snapshot: JsonObject
    certification_snapshot: JsonObject
    asset_summary: CatalogAssetSummaryV1
    cta_capabilities: tuple[StrictStr, ...]
    evidence_refs: tuple[CatalogEvidenceRefV1, ...]
    content_hash: HashValue
    created_at: RFC3339Text

    @field_validator("capacity_snapshot")
    @classmethod
    def capacity_snapshot_has_known_status(cls, value: JsonObject) -> JsonObject:
        status = value.get("status")
        if status not in {item.value for item in CapacityStatus}:
            raise ValueError("capacity_snapshot.status is required and must be valid")
        return value

    @field_validator("cta_capabilities")
    @classmethod
    def unique_cta_capabilities(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="cta_capabilities")

    @model_validator(mode="after")
    def unique_evidence_refs(self) -> CatalogProductSnapshotV1:
        evidence_ids = [item.evidence_id for item in self.evidence_refs]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("evidence_refs must contain unique evidence_id values")
        return self


class CatalogEvidenceObjectV1(StrictCatalogDTO):
    evidence_id: UUIDText
    evidence_type: NonEmptyText
    source_asset_id: UUIDText | None
    raw_text: StrictStr
    content_hash: HashValue


class CatalogProductEvidenceV1(StrictCatalogDTO):
    contract_version: Literal["1.0"]
    catalog_organization_id: UUIDText
    snapshot_id: UUIDText
    product_id: UUIDText
    evidence: tuple[CatalogEvidenceObjectV1, ...]

    @model_validator(mode="after")
    def unique_evidence_objects(self) -> CatalogProductEvidenceV1:
        evidence_ids = [item.evidence_id for item in self.evidence]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("evidence must contain unique evidence_id values")
        return self


class CatalogProductEventV1(StrictCatalogDTO):
    contract_version: Literal["1.0"]
    event_id: UUIDText
    event_cursor: StrictInt = Field(ge=1)
    event_type: CatalogProductEventType
    organization_id: UUIDText
    product_id: UUIDText
    snapshot_id: UUIDText
    snapshot_version: StrictInt = Field(ge=1)
    sequence: StrictInt = Field(ge=1)
    occurred_at: RFC3339Text
    changed_fields: tuple[StrictStr, ...]
    payload: JsonObject

    @field_validator("changed_fields")
    @classmethod
    def unique_changed_fields(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_text_items(values, field_name="changed_fields")


class CatalogProductEventPageV1(StrictCatalogDTO):
    contract_version: Literal["1.0"]
    catalog_organization_id: UUIDText
    after_cursor: StrictInt = Field(ge=0)
    last_event_cursor: StrictInt = Field(ge=0)
    events: tuple[CatalogProductEventV1, ...]
    next_cursor: StrictInt | None = Field(default=None, ge=1)
    generated_at: RFC3339Text

    @model_validator(mode="after")
    def ordered_tenant_bound_page(self) -> CatalogProductEventPageV1:
        if self.after_cursor > self.last_event_cursor:
            raise ValueError("after_cursor cannot exceed last_event_cursor")
        cursors = [event.event_cursor for event in self.events]
        if cursors != sorted(cursors) or len(cursors) != len(set(cursors)):
            raise ValueError("events must have unique ascending cursors")
        if any(cursor <= self.after_cursor for cursor in cursors):
            raise ValueError("event cursors must be greater than after_cursor")
        if any(cursor > self.last_event_cursor for cursor in cursors):
            raise ValueError("event cursors cannot exceed the page high-water mark")
        if any(event.organization_id != self.catalog_organization_id for event in self.events):
            raise ValueError("all events must belong to the page organization")
        if self.next_cursor is not None:
            if not cursors or self.next_cursor != cursors[-1]:
                raise ValueError("next_cursor must equal the final returned event cursor")
            if self.next_cursor >= self.last_event_cursor:
                raise ValueError("next_cursor requires more events below the high-water mark")
        return self


def validate_catalog_contract[ContractModel: StrictCatalogDTO](
    model_type: type[ContractModel],
    payload: ContractModel | Mapping[str, Any] | str | bytes,
) -> ContractModel:
    """Validate one untrusted Catalog JSON document without type coercion."""

    if isinstance(payload, model_type):
        return payload
    if isinstance(payload, str | bytes):
        return model_type.model_validate_json(payload)
    return model_type.model_validate(payload)


def validate_catalog_portfolio_index(
    payload: CatalogPortfolioIndexV1 | Mapping[str, Any] | str | bytes,
) -> CatalogPortfolioIndexV1:
    return validate_catalog_contract(CatalogPortfolioIndexV1, payload)


def validate_catalog_product_snapshot(
    payload: CatalogProductSnapshotV1 | Mapping[str, Any] | str | bytes,
) -> CatalogProductSnapshotV1:
    return validate_catalog_contract(CatalogProductSnapshotV1, payload)


def validate_catalog_product_evidence(
    payload: CatalogProductEvidenceV1 | Mapping[str, Any] | str | bytes,
) -> CatalogProductEvidenceV1:
    return validate_catalog_contract(CatalogProductEvidenceV1, payload)


def validate_catalog_product_event(
    payload: CatalogProductEventV1 | Mapping[str, Any] | str | bytes,
) -> CatalogProductEventV1:
    return validate_catalog_contract(CatalogProductEventV1, payload)


def validate_catalog_product_event_page(
    payload: CatalogProductEventPageV1 | Mapping[str, Any] | str | bytes,
) -> CatalogProductEventPageV1:
    return validate_catalog_contract(CatalogProductEventPageV1, payload)


def _json_document(value: BaseModel | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        document = value.model_dump(mode="json")
    elif isinstance(value, Mapping):
        document = dict(value)
    else:
        raise TypeError("canonical JSON document must be a model or mapping")
    return document


def canonical_json_bytes(value: BaseModel | Mapping[str, Any]) -> bytes:
    """Encode a JSON document with the cross-service canonicalisation rules."""

    return json.dumps(
        _json_document(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def canonical_sha256(value: BaseModel | Mapping[str, Any]) -> str:
    digest = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    return f"{SHA256_PREFIX}{digest}"


def product_snapshot_hash_document(
    snapshot: CatalogProductSnapshotV1 | Mapping[str, Any],
) -> dict[str, Any]:
    """Return the hash input, excluding only the top-level declared hash."""

    document = _json_document(snapshot)
    if "content_hash" not in document:
        raise ValueError("ProductSnapshot document is missing top-level content_hash")
    document.pop("content_hash")
    return document


def recompute_product_snapshot_content_hash(
    snapshot: CatalogProductSnapshotV1 | Mapping[str, Any],
) -> str:
    return canonical_sha256(product_snapshot_hash_document(snapshot))
