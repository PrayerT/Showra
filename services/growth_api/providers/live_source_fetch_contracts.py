"""Versioned contracts for origin-document fetching in LIVE Shadow.

The search and origin-fetch boundaries are intentionally separate.  Search
metadata can only suggest a source URI; this contract can represent primary
source evidence only after a source-specific adapter has fetched, bounded,
parsed, and redacted the origin document under a frozen policy.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .contracts import (
    ContentHash,
    DataAuthorizationBasis,
    ExecutionMode,
    Identifier,
    ReasonCode,
    StrictProviderDTO,
    canonical_sha256,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    contains_personal_data_in_url,
)

LIVE_SOURCE_FETCH_CONTRACT_VERSION = "live-source-fetch-contract-v1"
ORIGIN_FETCH_RECEIPT = "ORIGIN_FETCH_RECEIPT"
REGISTRY_RECORD = "REGISTRY_RECORD"

HttpsUrlText = Annotated[StrictStr, Field(min_length=9, max_length=2048)]
SanitizedDocumentText = Annotated[StrictStr, Field(min_length=1, max_length=100_000)]
StructuredFieldText = Annotated[StrictStr, Field(min_length=1, max_length=500)]
HmacReceipt = Annotated[StrictStr, Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$")]


class SourcePolicyState(StrEnum):
    SOURCE_POLICY_UNFROZEN = "SOURCE_POLICY_UNFROZEN"
    SOURCE_POLICY_FROZEN = "SOURCE_POLICY_FROZEN"


class SourcePublicationTimeStatus(StrEnum):
    VERIFIED_BODY_TEXT = "VERIFIED_BODY_TEXT"
    UNKNOWN = "UNKNOWN"


class SourceExpiryStatus(StrEnum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"


class ManufacturingProcessStatus(StrEnum):
    EXPLICIT_POWDER_METALLURGY = "EXPLICIT_POWDER_METALLURGY"
    UNKNOWN = "UNKNOWN"


def _validate_https_url(value: str) -> str:
    if not value.startswith("https://") or any(ord(character) <= 32 for character in value):
        raise ValueError("URL must use canonical HTTPS")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL authority is invalid") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in (None, 443)
    ):
        raise ValueError("URL must be canonical HTTPS without credentials or fragments")
    if contains_personal_data_in_url(value):
        raise ValueError("URL cannot contain personal data")
    return value


def _reject_personal_data(value: str) -> str:
    if contains_personal_data(value):
        raise ValueError("source snapshot cannot contain personal or direct-contact data")
    return value


def _reject_identifier_personal_data(value: str) -> str:
    if contains_personal_data_in_identifier(value):
        raise ValueError("source-fetch identifier cannot contain personal data")
    return value


class SourceFetchProviderConfigV1(StrictProviderDTO):
    """Immutable source-policy inputs exposed by a fetch adapter.

    A frozen enum value is not, by itself, an approval mechanism.  The caller
    must inject policy hashes issued by the policy/configuration control plane;
    this DTO merely makes those exact inputs visible and hashable.
    """

    contract_version: Literal["live-source-fetch-contract-v1"] = LIVE_SOURCE_FETCH_CONTRACT_VERSION
    provider_id: Identifier
    provider_version: Identifier
    origin_source_id: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    authorization_basis: Literal[DataAuthorizationBasis.PUBLIC_CORPORATE] = (
        DataAuthorizationBasis.PUBLIC_CORPORATE
    )
    terms_uri: HttpsUrlText
    terms_content_hash: ContentHash
    source_policy_version: Identifier
    source_policy_hash: ContentHash
    network_policy_version: Identifier
    network_policy_hash: ContentHash
    policy_state: SourcePolicyState
    allowed_host: Identifier
    allowed_path: StrictStr = Field(min_length=1, max_length=512)
    allowed_file_types: tuple[Literal["2", "3"], ...]
    requires_login: Literal[False] = False
    requires_captcha: Literal[False] = False
    accepts_cookies: Literal[False] = False
    follows_redirects: Literal[False] = False
    internal_retries: Literal[0] = 0
    customer_side_effects: Literal[False] = False
    persisted_personal_data: Literal[False] = False
    persists_raw_pdf: Literal[False] = False
    redaction_policy_version: Identifier
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    max_response_bytes: StrictInt = Field(ge=1_024, le=10_000_000)
    max_pdf_pages: StrictInt = Field(ge=1, le=200)
    max_extracted_text_bytes: StrictInt = Field(ge=1_024, le=2_000_000)
    timeout_seconds: StrictInt = Field(ge=1, le=120)
    retention_days: StrictInt = Field(ge=0, le=3650)

    @field_validator("terms_uri")
    @classmethod
    def terms_uri_is_https(cls, value: str) -> str:
        return _validate_https_url(value)

    @field_validator(
        "provider_id",
        "provider_version",
        "origin_source_id",
        "source_policy_version",
        "network_policy_version",
        "allowed_host",
        "redaction_policy_version",
        "receipt_key_id",
        "receipt_key_version",
    )
    @classmethod
    def config_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator("allowed_path")
    @classmethod
    def path_is_literal_absolute_path(cls, value: str) -> str:
        if not value.startswith("/") or any(item in value for item in ("%", "?", "#")):
            raise ValueError("allowed_path must be a literal absolute path")
        return value

    @model_validator(mode="after")
    def unique_file_types(self) -> SourceFetchProviderConfigV1:
        if not self.allowed_file_types:
            raise ValueError("allowed_file_types cannot be empty")
        if len(self.allowed_file_types) != len(set(self.allowed_file_types)):
            raise ValueError("allowed_file_types must be unique")
        return self

    @property
    def config_hash(self) -> str:
        return canonical_sha256(self)


class SourceFetchRequestV1(StrictProviderDTO):
    contract_version: Literal["live-source-fetch-contract-v1"] = LIVE_SOURCE_FETCH_CONTRACT_VERSION
    request_id: Identifier
    fetch_attempt_ref: Identifier
    provider_binding_ref: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    discovery_source_id: Identifier
    origin_source_id: Identifier
    source_ref: Identifier
    source_ref_document_hash: ContentHash
    source_uri: HttpsUrlText
    purpose: Literal["buyer-evidence-research"] = "buyer-evidence-research"

    @field_validator("source_uri")
    @classmethod
    def source_uri_is_https(cls, value: str) -> str:
        return _validate_https_url(value)

    @field_validator(
        "request_id",
        "fetch_attempt_ref",
        "provider_binding_ref",
        "discovery_source_id",
        "origin_source_id",
        "source_ref",
    )
    @classmethod
    def request_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)


class SourceDocumentFieldsV1(StrictProviderDTO):
    notice_title: StructuredFieldText | None
    buyer_organization: StructuredFieldText | None
    procurement_subject: StructuredFieldText | None
    published_at: AwareDatetime | None
    publication_time_status: SourcePublicationTimeStatus
    expires_at: AwareDatetime | None
    expiry_status: SourceExpiryStatus
    manufacturing_process_status: ManufacturingProcessStatus

    @field_validator("notice_title", "buyer_organization", "procurement_subject")
    @classmethod
    def structured_fields_are_redacted(cls, value: str | None) -> str | None:
        return None if value is None else _reject_personal_data(value)

    @model_validator(mode="after")
    def statuses_match_values(self) -> SourceDocumentFieldsV1:
        if self.publication_time_status is SourcePublicationTimeStatus.UNKNOWN:
            if self.published_at is not None:
                raise ValueError("UNKNOWN publication time cannot carry published_at")
        elif self.published_at is None:
            raise ValueError("verified publication time requires published_at")

        if self.expiry_status is SourceExpiryStatus.UNKNOWN:
            if self.expires_at is not None:
                raise ValueError("UNKNOWN expiry cannot carry expires_at")
        elif self.expires_at is None:
            raise ValueError("known expiry status requires expires_at")
        return self


class SourceFetchSnapshotV1(StrictProviderDTO):
    contract_version: Literal["live-source-fetch-contract-v1"] = LIVE_SOURCE_FETCH_CONTRACT_VERSION
    provider_id: Identifier
    provider_version: Identifier
    provider_config_hash: ContentHash
    request_id: Identifier
    fetch_attempt_ref: Identifier
    provider_binding_ref: Identifier
    discovery_source_id: Identifier
    origin_source_id: Identifier
    source_ref: Identifier
    source_ref_document_hash: ContentHash
    document_id: Identifier
    source_uri: HttpsUrlText
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    evidence_level: Literal["ORIGIN_FETCH_RECEIPT", "REGISTRY_RECORD"] = ORIGIN_FETCH_RECEIPT
    media_type: Literal["application/pdf"] = "application/pdf"
    authorization_basis: Literal[DataAuthorizationBasis.PUBLIC_CORPORATE] = (
        DataAuthorizationBasis.PUBLIC_CORPORATE
    )
    terms_content_hash: ContentHash
    source_policy_hash: ContentHash
    network_policy_hash: ContentHash
    policy_state: Literal[SourcePolicyState.SOURCE_POLICY_FROZEN] = (
        SourcePolicyState.SOURCE_POLICY_FROZEN
    )
    captured_at: AwareDatetime
    page_count: StrictInt = Field(ge=1, le=200)
    raw_content_receipt: HmacReceipt
    raw_pdf_persisted: Literal[False] = False
    sanitized_text: SanitizedDocumentText
    sanitized_text_hash: ContentHash
    persisted_personal_data: Literal[False] = False
    removed_personal_data_count: StrictInt = Field(ge=0)
    redaction_policy_version: Identifier
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    semantic_extraction_verified: Literal[False] = False
    fields: SourceDocumentFieldsV1
    reason_codes: tuple[ReasonCode, ...]
    provider_receipt_payload_hash: ContentHash
    provider_receipt_hmac: HmacReceipt
    snapshot_hash: ContentHash

    @field_validator("source_uri")
    @classmethod
    def source_uri_is_https(cls, value: str) -> str:
        return _validate_https_url(value)

    @field_validator(
        "provider_id",
        "provider_version",
        "request_id",
        "fetch_attempt_ref",
        "provider_binding_ref",
        "discovery_source_id",
        "origin_source_id",
        "source_ref",
        "document_id",
        "redaction_policy_version",
        "receipt_key_id",
        "receipt_key_version",
    )
    @classmethod
    def snapshot_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator("sanitized_text")
    @classmethod
    def document_text_is_redacted(cls, value: str) -> str:
        return _reject_personal_data(value)

    @model_validator(mode="after")
    def hashes_and_reasons_match(self) -> SourceFetchSnapshotV1:
        actual_text_hash = f"sha256:{hashlib.sha256(self.sanitized_text.encode()).hexdigest()}"
        if self.sanitized_text_hash != actual_text_hash:
            raise ValueError("sanitized_text_hash does not match sanitized_text")
        if len(self.reason_codes) != len(set(self.reason_codes)):
            raise ValueError("reason_codes must be unique")
        if self.reason_codes != tuple(sorted(self.reason_codes)):
            raise ValueError("reason_codes must be sorted")
        if "SEMANTIC_EXTRACTION_UNVERIFIED" not in self.reason_codes:
            raise ValueError("unverified parser requires SEMANTIC_EXTRACTION_UNVERIFIED")
        if any(
            value is not None
            for value in (
                self.fields.notice_title,
                self.fields.buyer_organization,
                self.fields.procurement_subject,
                self.fields.published_at,
                self.fields.expires_at,
            )
        ) or (
            self.fields.publication_time_status is not SourcePublicationTimeStatus.UNKNOWN
            or self.fields.expiry_status is not SourceExpiryStatus.UNKNOWN
            or self.fields.manufacturing_process_status is not ManufacturingProcessStatus.UNKNOWN
        ):
            raise ValueError("unverified semantic extraction cannot carry business facts")
        if (
            self.fields.publication_time_status is SourcePublicationTimeStatus.UNKNOWN
            and "PUBLISHED_AT_NOT_EXPLICIT_IN_BODY" not in self.reason_codes
            and "PUBLISHED_AT_INVALID_OR_CONFLICTING" not in self.reason_codes
        ):
            raise ValueError("unknown publication time requires a reason code")
        if (
            self.fields.expiry_status is SourceExpiryStatus.EXPIRED
            and "SOURCE_NOTICE_EXPIRED" not in self.reason_codes
        ):
            raise ValueError("expired source requires SOURCE_NOTICE_EXPIRED")
        if (
            self.fields.manufacturing_process_status is ManufacturingProcessStatus.UNKNOWN
            and "POWDER_METALLURGY_PROCESS_UNKNOWN" not in self.reason_codes
        ):
            raise ValueError("unknown manufacturing process requires a reason code")
        receipt_projection = self.model_dump(
            mode="json",
            exclude={
                "provider_receipt_payload_hash",
                "provider_receipt_hmac",
                "snapshot_hash",
            },
        )
        if self.provider_receipt_payload_hash != canonical_sha256(receipt_projection):
            raise ValueError("provider receipt payload hash does not match receipt projection")
        projection = self.model_dump(mode="json", exclude={"snapshot_hash"})
        if self.snapshot_hash != canonical_sha256(projection):
            raise ValueError("snapshot_hash does not match snapshot projection")
        return self


@runtime_checkable
class LiveSourceFetchProviderV1(Protocol):
    def capabilities(self) -> SourceFetchProviderConfigV1: ...

    def fetch(self, request: SourceFetchRequestV1) -> SourceFetchSnapshotV1: ...

    def verify_receipt(self, snapshot: SourceFetchSnapshotV1) -> bool: ...


def aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value
