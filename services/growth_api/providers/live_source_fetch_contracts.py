"""Versioned contracts for origin-document fetching in LIVE Shadow.

The search and origin-fetch boundaries are intentionally separate.  Search
metadata can only suggest a source URI; this contract can represent primary
source evidence only after a source-specific adapter has fetched, bounded,
parsed, and redacted the origin document under a frozen policy.
"""

from __future__ import annotations

import hashlib
import ipaddress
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
LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2 = "live-source-fetch-contract-v2"
ORIGIN_FETCH_RECEIPT = "ORIGIN_FETCH_RECEIPT"
REGISTRY_RECORD = "REGISTRY_RECORD"
ADAPTER_FETCH_PROVENANCE_ONLY = "ADAPTER_FETCH_PROVENANCE_ONLY"

HttpsUrlText = Annotated[StrictStr, Field(min_length=9, max_length=2048)]
SanitizedDocumentText = Annotated[StrictStr, Field(min_length=1, max_length=100_000)]
StructuredFieldText = Annotated[StrictStr, Field(min_length=1, max_length=500)]
HmacReceipt = Annotated[StrictStr, Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$")]
ExactHostnameText = Annotated[
    StrictStr,
    Field(
        min_length=1,
        max_length=253,
        pattern=(
            r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
            r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
        ),
    ),
]
PathPrefixText = Annotated[StrictStr, Field(min_length=1, max_length=512)]
QueryKeyText = Annotated[
    StrictStr,
    Field(min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$"),
]
SanitizedDocumentTextV2 = Annotated[StrictStr, Field(min_length=1, max_length=200_000)]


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


class SourceProjectionStorageV2(StrEnum):
    INLINE_SANITIZED_TEXT = "INLINE_SANITIZED_TEXT"
    SANITIZED_BLOB_REF = "SANITIZED_BLOB_REF"


class SourceSpanPageStatusV2(StrEnum):
    SINGLE_PAGE_DOCUMENT = "SINGLE_PAGE_DOCUMENT"
    EXACT_PAGE = "EXACT_PAGE"
    UNKNOWN = "UNKNOWN"


def _validate_https_url(value: str) -> str:
    if not value.startswith("https://") or any(
        ord(character) <= 32 or ord(character) == 0x7F for character in value
    ):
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


class SourceFetchRoutePolicyV2(StrictProviderDTO):
    """One exact host with only the paths and query keys admitted for it."""

    host: ExactHostnameText
    allowed_path_prefixes: tuple[PathPrefixText, ...] = Field(min_length=1, max_length=64)
    allowed_query_keys: tuple[QueryKeyText, ...] = Field(max_length=32)

    @field_validator("host")
    @classmethod
    def host_is_public_name(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value.strip("[]"))
        except ValueError:
            pass
        else:
            raise ValueError("route host cannot be an IP literal")
        if value == "localhost" or value.endswith(".localhost"):
            raise ValueError("route host cannot contain localhost")
        return value

    @field_validator("allowed_path_prefixes")
    @classmethod
    def path_prefixes_are_literal_and_canonical(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        for value in values:
            if (
                not value.startswith("/")
                or "//" in value
                or "\\" in value
                or any(item in value for item in ("%", "?", "#", ";"))
                or any(ord(character) <= 32 or ord(character) == 0x7F for character in value)
                or any(segment in {".", ".."} for segment in value.split("/"))
            ):
                raise ValueError("route paths must contain literal absolute prefixes")
        if values != tuple(sorted(set(values))):
            raise ValueError("route paths must be unique and sorted")
        return values

    @field_validator("allowed_query_keys")
    @classmethod
    def query_keys_are_unique_and_sorted(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if values != tuple(sorted(set(values))):
            raise ValueError("route query keys must be unique and sorted")
        return values


class SourceFetchProviderConfigV2(StrictProviderDTO):
    """Transport/provenance-only capabilities for allowlisted public documents.

    The allowlist proves which network route the adapter was configured to
    use.  It does not prove that the host owns a business, that a PDF was
    issued by the claimed publisher, or that text in the PDF is true.
    """

    contract_version: Literal["live-source-fetch-contract-v2"] = (
        LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2
    )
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
    routes: tuple[SourceFetchRoutePolicyV2, ...] = Field(min_length=1, max_length=32)
    allowed_media_types: tuple[Literal["application/pdf", "text/html"], ...] = ("application/pdf",)
    requires_login: Literal[False] = False
    requires_captcha: Literal[False] = False
    accepts_cookies: Literal[False] = False
    follows_redirects: Literal[False] = False
    uses_ambient_proxy: Literal[False] = False
    internal_retries: Literal[0] = 0
    customer_side_effects: Literal[False] = False
    persists_raw_content: Literal[False] = False
    persisted_personal_data: Literal[False] = False
    projection_storage: Literal[SourceProjectionStorageV2.INLINE_SANITIZED_TEXT] = (
        SourceProjectionStorageV2.INLINE_SANITIZED_TEXT
    )
    redaction_policy_version: Identifier
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    max_response_bytes: StrictInt = Field(ge=1_024, le=10_000_000)
    max_pdf_pages: StrictInt = Field(ge=1, le=200)
    max_projection_pages: StrictInt = Field(ge=1, le=100)
    max_sanitized_text_bytes: StrictInt = Field(ge=1_024, le=200_000)
    timeout_seconds: StrictInt = Field(ge=1, le=120)
    retention_days: StrictInt = Field(ge=0, le=3650)
    receipt_scope: Literal["ADAPTER_FETCH_AND_PROVENANCE_ONLY"] = (
        "ADAPTER_FETCH_AND_PROVENANCE_ONLY"
    )
    publisher_identity_verified: Literal[False] = False
    upstream_signature_verified: Literal[False] = False
    semantic_extraction_verified: Literal[False] = False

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
        "redaction_policy_version",
        "receipt_key_id",
        "receipt_key_version",
    )
    @classmethod
    def config_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator("routes")
    @classmethod
    def routes_are_unique_and_sorted(
        cls,
        values: tuple[SourceFetchRoutePolicyV2, ...],
    ) -> tuple[SourceFetchRoutePolicyV2, ...]:
        hosts = tuple(item.host for item in values)
        if hosts != tuple(sorted(set(hosts))):
            raise ValueError("route hosts must be unique and sorted")
        return values

    @model_validator(mode="after")
    def bounded_documents_and_no_semantic_capability(self) -> SourceFetchProviderConfigV2:
        if not self.allowed_media_types or self.allowed_media_types != tuple(
            sorted(set(self.allowed_media_types))
        ):
            raise ValueError("V2 document media types must be unique and sorted")
        if self.max_projection_pages > self.max_pdf_pages:
            raise ValueError("projection page limit cannot exceed the PDF page limit")
        return self

    @property
    def config_hash(self) -> str:
        return canonical_sha256(self)


class SourceFetchRequestV2(StrictProviderDTO):
    contract_version: Literal["live-source-fetch-contract-v2"] = (
        LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2
    )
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


class SourceTextSpanV2(StrictProviderDTO):
    """A hash-bound location in the sanitized projection, not a fact grant."""

    span_ref: Identifier
    page_status: SourceSpanPageStatusV2
    page_number: StrictInt | None = Field(default=None, ge=1, le=200)
    start_char_offset: StrictInt = Field(ge=0, le=200_000)
    end_char_offset: StrictInt = Field(gt=0, le=200_000)
    text_hash: ContentHash

    @model_validator(mode="after")
    def offsets_and_page_status_match(self) -> SourceTextSpanV2:
        if self.end_char_offset <= self.start_char_offset:
            raise ValueError("span end must be after span start")
        if self.page_status is SourceSpanPageStatusV2.SINGLE_PAGE_DOCUMENT:
            if self.page_number != 1:
                raise ValueError("single-page span requires page_number=1")
        elif self.page_status is SourceSpanPageStatusV2.EXACT_PAGE:
            if self.page_number is None:
                raise ValueError("exact-page span requires page_number")
        elif self.page_number is not None:
            raise ValueError("unknown page location cannot carry page_number")
        return self


class SourceFetchSnapshotV2(StrictProviderDTO):
    """Signed adapter provenance with no publisher, authenticity, or fact grant."""

    contract_version: Literal["live-source-fetch-contract-v2"] = (
        LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2
    )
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
    source_uri: HttpsUrlText
    source_host: ExactHostnameText
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    evidence_level: Literal["ADAPTER_FETCH_PROVENANCE_ONLY"] = ADAPTER_FETCH_PROVENANCE_ONLY
    media_type: Literal["application/pdf", "text/html"] = "application/pdf"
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
    http_method: Literal["GET"] = "GET"
    http_status_code: Literal[200] = 200
    redirect_count: Literal[0] = 0
    response_bytes: StrictInt = Field(ge=1, le=10_000_000)
    page_count: StrictInt = Field(ge=1, le=200)
    projected_page_count: StrictInt = Field(ge=1, le=100)
    content_hash: ContentHash
    raw_content_persisted: Literal[False] = False
    projection_storage: Literal[SourceProjectionStorageV2.INLINE_SANITIZED_TEXT]
    projection_parser_version: Identifier
    projection_truncated: bool
    sanitized_text: SanitizedDocumentTextV2 | None = None
    sanitized_blob_ref: Identifier | None = None
    sanitized_text_hash: ContentHash
    text_spans: tuple[SourceTextSpanV2, ...] = Field(min_length=1, max_length=256)
    persisted_personal_data: Literal[False] = False
    removed_personal_data_count: StrictInt = Field(ge=0)
    redaction_policy_version: Identifier
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    receipt_scope: Literal["ADAPTER_FETCH_AND_PROVENANCE_ONLY"] = (
        "ADAPTER_FETCH_AND_PROVENANCE_ONLY"
    )
    publisher_identity_verified: Literal[False] = False
    upstream_signature_verified: Literal[False] = False
    semantic_extraction_verified: Literal[False] = False
    semantic_grants: tuple[ReasonCode, ...] = ()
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
        "projection_parser_version",
        "redaction_policy_version",
        "receipt_key_id",
        "receipt_key_version",
    )
    @classmethod
    def snapshot_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator("sanitized_text")
    @classmethod
    def document_text_is_redacted(cls, value: str | None) -> str | None:
        return None if value is None else _reject_personal_data(value)

    @model_validator(mode="after")
    def projection_receipt_and_non_grants_match(self) -> SourceFetchSnapshotV2:
        parsed = urlsplit(self.source_uri)
        if parsed.hostname != self.source_host:
            raise ValueError("source_host does not match source_uri")
        if self.projected_page_count > self.page_count:
            raise ValueError("projected page count cannot exceed document page count")
        if self.projected_page_count < self.page_count and not self.projection_truncated:
            raise ValueError("partial page projection must be marked truncated")
        if self.sanitized_text is None or self.sanitized_blob_ref is not None:
            raise ValueError("V2 inline projection requires sanitized_text only")
        actual_text_hash = f"sha256:{hashlib.sha256(self.sanitized_text.encode()).hexdigest()}"
        if self.sanitized_text_hash != actual_text_hash:
            raise ValueError("sanitized_text_hash does not match sanitized_text")

        if self.semantic_grants:
            raise ValueError("transport/provenance receipts cannot grant semantic facts")
        required_reasons = {
            "ADAPTER_RECEIPT_NOT_UPSTREAM_SIGNATURE",
            "PUBLISHER_IDENTITY_UNVERIFIED",
            "SEMANTIC_EXTRACTION_UNVERIFIED",
            "TRANSPORT_PROVENANCE_ONLY",
        }
        projection_reason = (
            "PDF_TEXT_PROJECTION_NOT_RENDER_VERIFIED"
            if self.media_type == "application/pdf"
            else "HTML_TEXT_PROJECTION_NOT_RENDER_VERIFIED"
        )
        required_reasons.add(projection_reason)
        if not required_reasons.issubset(self.reason_codes):
            raise ValueError("transport/provenance receipt is missing non-grant reasons")
        truncated_reason = (
            "PDF_TEXT_PROJECTION_TRUNCATED"
            if self.media_type == "application/pdf"
            else "HTML_TEXT_PROJECTION_TRUNCATED"
        )
        if self.projection_truncated != (truncated_reason in self.reason_codes):
            raise ValueError("projection truncation flag and reason code disagree")
        exact_reasons = required_reasons | (
            {truncated_reason} if self.projection_truncated else set()
        )
        if set(self.reason_codes) != exact_reasons:
            raise ValueError("transport/provenance receipt contains an unsupported reason")
        if self.reason_codes != tuple(sorted(set(self.reason_codes))):
            raise ValueError("reason_codes must be unique and sorted")

        previous_end = -1
        previous_page = 0
        seen_span_refs: set[str] = set()
        for index, span in enumerate(self.text_spans):
            if span.span_ref in seen_span_refs:
                raise ValueError("text span refs must be unique")
            if span.start_char_offset < previous_end:
                raise ValueError("text spans must be ordered and non-overlapping")
            if index == 0 and span.start_char_offset != 0:
                raise ValueError("the first text span must start at offset zero")
            if index > 0 and self.sanitized_text[previous_end : span.start_char_offset] != "\n":
                raise ValueError("adjacent text spans must be separated by one newline")
            if span.page_number is not None and span.page_number > self.page_count:
                raise ValueError("text span page exceeds page_count")
            if (
                span.page_status is SourceSpanPageStatusV2.SINGLE_PAGE_DOCUMENT
                and self.page_count != 1
            ):
                raise ValueError("single-page span requires a single-page snapshot")
            if span.page_number is not None:
                if span.page_number <= previous_page:
                    raise ValueError("exact page spans must have strictly increasing pages")
                previous_page = span.page_number
            if self.sanitized_text is not None:
                if span.end_char_offset > len(self.sanitized_text):
                    raise ValueError("text span exceeds sanitized_text")
                projection = self.sanitized_text[span.start_char_offset : span.end_char_offset]
                actual_span_hash = f"sha256:{hashlib.sha256(projection.encode()).hexdigest()}"
                if span.text_hash != actual_span_hash:
                    raise ValueError("text span hash does not match sanitized_text")
            previous_end = span.end_char_offset
            seen_span_refs.add(span.span_ref)
        if previous_end != len(self.sanitized_text):
            raise ValueError("text spans must cover the complete sanitized projection")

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
        snapshot_projection = self.model_dump(mode="json", exclude={"snapshot_hash"})
        if self.snapshot_hash != canonical_sha256(snapshot_projection):
            raise ValueError("snapshot_hash does not match snapshot projection")
        return self


@runtime_checkable
class LiveSourceFetchProviderV2(Protocol):
    def capabilities(self) -> SourceFetchProviderConfigV2: ...

    def fetch(self, request: SourceFetchRequestV2) -> SourceFetchSnapshotV2: ...

    def verify_receipt(self, snapshot: SourceFetchSnapshotV2) -> bool: ...


def aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value
