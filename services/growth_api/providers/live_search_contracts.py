"""Versioned, read-only contracts for LIVE buyer-evidence search.

These DTOs intentionally describe observations and source evidence, not a
qualified account.  A search provider can suggest an identity or a buying
signal, but it cannot turn either into a verified legal entity, direct account,
or delivery permission.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AliasChoices,
    AwareDatetime,
    Field,
    StrictBool,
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
    NonEmptyText,
    ProviderDescriptor,
    ProviderKind,
    ReasonCode,
    StrictProviderDTO,
    canonical_sha256,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    contains_personal_data_in_url,
    is_valid_cn_unified_social_credit_code,
)

LIVE_SEARCH_CONTRACT_VERSION = "live-search-contract-v1"
LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1 = "live-related-target-search-query-v1"
LIVE_SEARCH_METADATA_NOTICE_TITLE = "Public corporate procurement metadata"

_CANONICAL_PRODUCTION_SEARCH_QUERY_ID_PATTERN = re.compile(
    r"^live-search-query:"
    r"(?P<study_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r":round:(?P<round_number>[1-9][0-9]*)$"
)

HttpsUrlText = Annotated[StrictStr, Field(min_length=9, max_length=2048)]
OpaqueLocatorReceipt = Annotated[
    StrictStr,
    Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
]
ProviderHmacReceipt = Annotated[
    StrictStr,
    Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
]
OptionalHint = Annotated[StrictStr, Field(min_length=1, max_length=500)]
SanitizedText = Annotated[StrictStr, Field(min_length=1, max_length=100_000)]

_CN_CORPORATE_DESIGNATORS = (
    "股份有限公司",
    "有限责任公司",
    "集团有限公司",
    "专业合作社",
    "有限合伙企业",
    "普通合伙企业",
    "有限公司",
    "集团公司",
    "分公司",
    "总公司",
    "合作社",
    "联合社",
    "研究院",
    "研究所",
    "事务所",
    "总厂",
    "工厂",
    "公司",
    "集团",
    "企业",
    "厂",
)
_EN_CORPORATE_NAME = re.compile(
    r"""
    ^(?P<stem>.+?)[\s,，]+
    (?:
        co\.?\s*,?\s*(?:ltd\.?|limited)
        | pty\.?\s+(?:ltd\.?|limited)
        | pte\.?\s+(?:ltd\.?|limited)
        | gmbh(?:\s*&\s*co\.?\s*kg)?
        | s\.?\s*p\.?\s*a\.?
        | s\.?\s*r\.?\s*l\.?
        | sp\.?\s*z\s*o\.?\s*o\.?
        | corporation
        | corp\.?
        | incorporated
        | inc\.?
        | limited
        | ltd\.?
        | l\.?\s*l\.?\s*c\.?
        | l\.?\s*l\.?\s*p\.?
        | p\.?\s*l\.?\s*c\.?
        | kgaa
        | kg
        | gmbh
        | s\.?\s*a\.?\s*s\.?
        | s\.?\s*a\.?
        | b\.?\s*v\.?
        | n\.?\s*v\.?
        | a\s*/\s*s
        | ag
        | se
        | oy
        | ab
        | as
    )$
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _has_corporate_legal_entity_designator(value: str) -> bool:
    """Accept only names that visibly identify an organization, never a bare person."""

    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized or any(
        unicodedata.category(character).startswith("C") for character in normalized
    ):
        return False
    for designator in _CN_CORPORATE_DESIGNATORS:
        if not normalized.endswith(designator):
            continue
        stem = normalized[: -len(designator)].strip(" ,，.。·-—–()（）")
        if len(stem) >= 2 and any(character.isalnum() for character in stem):
            return True
    match = _EN_CORPORATE_NAME.fullmatch(normalized)
    if match is None:
        return False
    stem = match.group("stem").strip(" ,，.。·-—–()（）")
    return len(stem) >= 2 and any(character.isalnum() for character in stem)


def _validate_https_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError("source URLs must be HTTPS origins without credentials or fragments")
    if contains_personal_data_in_url(value):
        raise ValueError("source URLs cannot contain personal data")
    return value


def _validate_public_origin_url(value: str) -> str:
    value = _validate_https_url(value)
    parsed = urlsplit(value)
    if parsed.path not in ("", "/") or parsed.query:
        raise ValueError("search metadata may persist only a public HTTPS origin")
    return value


def _reject_direct_contact_text(value: str) -> str:
    if contains_personal_data(value):
        raise ValueError("LIVE Shadow text cannot contain personal or direct-contact data")
    return value


def _reject_identifier_personal_data(value: str) -> str:
    """Reject embedded PII while allowing harmless identifier words such as contact-search."""

    if contains_personal_data_in_identifier(value):
        raise ValueError("LIVE Shadow identifiers cannot contain personal data")
    return value


def _reject_query_id_personal_data(value: str) -> str:
    """Allow only the exact server-owned query grammar to exempt UUID digit runs."""

    if value.startswith("live-search-query:"):
        match = _CANONICAL_PRODUCTION_SEARCH_QUERY_ID_PATTERN.fullmatch(value)
        if match is None:
            raise ValueError("LIVE Shadow query_id is not canonical")
        try:
            study_id = UUID(match.group("study_id"))
            round_number = int(match.group("round_number"))
        except (TypeError, ValueError) as error:
            raise ValueError("LIVE Shadow query_id is not canonical") from error
        canonical = f"live-search-query:{study_id}:round:{round_number}"
        if canonical != value:
            raise ValueError("LIVE Shadow query_id is not canonical")
        return value
    return _reject_identifier_personal_data(value)


class LiveSourceAccessMethod(StrEnum):
    OFFICIAL_PUBLIC_API = "OFFICIAL_PUBLIC_API"
    AUTHORIZED_COMMERCIAL_API = "AUTHORIZED_COMMERCIAL_API"
    PUBLIC_WEB = "PUBLIC_WEB"


def authorization_basis_for_access_method(
    access_method: LiveSourceAccessMethod,
) -> DataAuthorizationBasis:
    """Canonical authorization basis for an access method (trust tier).

    OFFICIAL_PUBLIC_API and PUBLIC_WEB both read public corporate data, so both
    map to PUBLIC_CORPORATE; AUTHORIZED_COMMERCIAL_API requires an authorized
    commercial license.
    """
    if access_method in (
        LiveSourceAccessMethod.OFFICIAL_PUBLIC_API,
        LiveSourceAccessMethod.PUBLIC_WEB,
    ):
        return DataAuthorizationBasis.PUBLIC_CORPORATE
    return DataAuthorizationBasis.AUTHORIZED_COMMERCIAL


class LiveBuyerSignalType(StrEnum):
    PUBLIC_RFQ = "PUBLIC_RFQ"
    PUBLIC_TENDER = "PUBLIC_TENDER"
    SUPPLIER_RECRUITMENT = "SUPPLIER_RECRUITMENT"
    PROCUREMENT_NOTICE = "PROCUREMENT_NOTICE"
    UNKNOWN = "UNKNOWN"


class LiveEvidenceLevel(StrEnum):
    """Trust level of a LIVE research artifact.

    Search metadata is a discovery hint only.  It is deliberately distinct
    from content fetched from an origin and from an official registry record.
    """

    SEARCH_METADATA_HINT = "SEARCH_METADATA_HINT"
    FETCHED_ORIGIN_SNAPSHOT = "FETCHED_ORIGIN_SNAPSHOT"
    OFFICIAL_REGISTRY_RECORD = "OFFICIAL_REGISTRY_RECORD"


class LiveSourcePolicyV1(StrictProviderDTO):
    source_id: Identifier
    policy_version: Identifier
    access_method: LiveSourceAccessMethod
    authorization_basis: Literal[
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
    ]
    official_or_authorized_interface: Literal[True] = True
    terms_uri: HttpsUrlText
    terms_content_hash: ContentHash
    allowed_purposes: tuple[Identifier, ...] = Field(min_length=1, max_length=12)
    prohibited_purposes: tuple[Identifier, ...] = Field(min_length=1, max_length=12)
    regions: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    languages: tuple[Identifier, ...] = Field(min_length=1, max_length=8)
    retention_days: StrictInt = Field(ge=0, le=3650)
    max_requests_per_minute: StrictInt = Field(ge=1, le=600)
    max_page_size: StrictInt = Field(ge=1, le=100)
    max_response_bytes: StrictInt = Field(ge=1_024, le=10_000_000)
    requires_login: Literal[False] = False
    requires_captcha: Literal[False] = False
    upstream_may_return_personal_data: StrictBool
    persisted_personal_data: Literal[False] = False
    redaction_policy_version: Identifier = "direct-contact-redaction-v1"
    allowed_evidence_levels: tuple[LiveEvidenceLevel, ...] = (
        LiveEvidenceLevel.SEARCH_METADATA_HINT,
    )

    @field_validator("terms_uri")
    @classmethod
    def terms_must_be_https(cls, value: str) -> str:
        return _validate_https_url(value)

    @field_validator("source_id", "policy_version", "redaction_policy_version")
    @classmethod
    def policy_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator(
        "allowed_purposes",
        "prohibited_purposes",
        "regions",
        "languages",
    )
    @classmethod
    def policy_identifier_sets_have_no_personal_data(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        for value in values:
            _reject_identifier_personal_data(value)
        return values

    @model_validator(mode="after")
    def unique_policy_sets(self) -> LiveSourcePolicyV1:
        for field_name in (
            "allowed_purposes",
            "prohibited_purposes",
            "regions",
            "languages",
            "allowed_evidence_levels",
        ):
            values = getattr(self, field_name)
            if len(values) != len(set(values)):
                raise ValueError(f"{field_name} must contain unique values")
        if set(self.allowed_purposes) & set(self.prohibited_purposes):
            raise ValueError("allowed and prohibited purposes must be disjoint")
        expected_basis = authorization_basis_for_access_method(self.access_method)
        if self.authorization_basis is not expected_basis:
            raise ValueError("authorization_basis must match access_method")
        return self


class LiveSearchCapabilitiesV1(StrictProviderDTO):
    contract_version: Literal["live-search-contract-v1"] = LIVE_SEARCH_CONTRACT_VERSION
    descriptor: ProviderDescriptor
    source_policies: tuple[LiveSourcePolicyV1, ...] = Field(min_length=1, max_length=8)
    supports_fetch: StrictBool
    customer_write_operations: Literal[False] = False
    response_receipt_key_id: Identifier
    response_receipt_key_version: Identifier

    @model_validator(mode="after")
    def live_read_only_provider(self) -> LiveSearchCapabilitiesV1:
        descriptor = self.descriptor
        if descriptor.provider_kind is not ProviderKind.SEARCH:
            raise ValueError("LIVE search capabilities require a SEARCH descriptor")
        if descriptor.supported_modes != (ExecutionMode.LIVE,):
            raise ValueError("LIVE search provider must advertise LIVE mode only")
        if descriptor.simulation:
            raise ValueError("LIVE search provider cannot be a simulation provider")
        if not descriptor.network_access:
            raise ValueError("LIVE search provider must declare network access")
        if descriptor.customer_side_effects:
            raise ValueError("LIVE Shadow providers must have zero customer-side effects")
        source_ids = tuple(item.source_id for item in self.source_policies)
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("source_policies must have unique source IDs")
        if self.supports_fetch and not any(
            {
                LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
                LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
            }
            & set(policy.allowed_evidence_levels)
            for policy in self.source_policies
        ):
            raise ValueError("supports_fetch requires a fetchable evidence level")
        _reject_identifier_personal_data(self.response_receipt_key_id)
        _reject_identifier_personal_data(self.response_receipt_key_version)
        return self


class LiveBuyerEvidenceSearchQueryV1(StrictProviderDTO):
    contract_version: Literal["live-search-contract-v1"] = LIVE_SEARCH_CONTRACT_VERSION
    query_id: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    source_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=8)
    geographic_regions: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    product_snapshot_ref: Identifier
    product_terms: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=12)
    application_terms: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=12)
    target_account_type_hypothesis: NonEmptyText
    published_after: AwareDatetime
    published_before: AwareDatetime
    page_size: StrictInt = Field(ge=1, le=100)
    cursor: Identifier | None = None

    @field_validator("product_terms", "application_terms")
    @classmethod
    def no_direct_contacts_in_terms(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("search terms must be unique")
        for value in values:
            _reject_direct_contact_text(value)
        return values

    @field_validator("application_terms")
    @classmethod
    def application_terms_are_not_legal_entity_names(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        if any(_has_corporate_legal_entity_designator(value) for value in values):
            raise ValueError("application_terms cannot carry a corporate legal-entity name")
        return values

    @model_validator(mode="after")
    def valid_window_and_sources(self) -> LiveBuyerEvidenceSearchQueryV1:
        if self.published_after >= self.published_before:
            raise ValueError("published_after must be before published_before")
        if len(self.source_ids) != len(set(self.source_ids)):
            raise ValueError("source_ids must contain unique values")
        if len(self.geographic_regions) != len(set(self.geographic_regions)):
            raise ValueError("geographic_regions must contain unique values")
        _reject_query_id_personal_data(self.query_id)
        for value in (
            *self.source_ids,
            *self.geographic_regions,
            self.product_snapshot_ref,
            self.cursor or "cursor-none",
        ):
            _reject_identifier_personal_data(value)
        _reject_direct_contact_text(self.target_account_type_hypothesis)
        return self


class LiveRelatedTargetSearchQueryV1(StrictProviderDTO):
    """One observation-bound corporate-entity lookup query.

    This is deliberately not an application-fit query.  The target company
    name has its own field and is hash-bound to a committed related-entity
    observation so it cannot be smuggled through ``application_terms``.
    """

    contract_version: Literal["live-related-target-search-query-v1"] = (
        LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1
    )
    query_id: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    source_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=8)
    geographic_regions: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    product_snapshot_ref: Identifier
    product_terms: tuple[NonEmptyText, ...] = Field(min_length=1, max_length=7)
    target_entity_terms: tuple[NonEmptyText] = Field(min_length=1, max_length=1)
    related_entity_observation_ref: Identifier
    related_entity_observation_result_hash: ContentHash
    published_after: AwareDatetime
    published_before: AwareDatetime
    page_size: StrictInt = Field(ge=1, le=100)
    cursor: Identifier | None = None

    @field_validator("product_terms", "target_entity_terms")
    @classmethod
    def unique_non_contact_terms(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("search terms must be unique")
        for value in values:
            _reject_direct_contact_text(value)
        return values

    @model_validator(mode="after")
    def exact_observation_bound_scope(self) -> LiveRelatedTargetSearchQueryV1:
        if self.published_after >= self.published_before:
            raise ValueError("published_after must be before published_before")
        if len(self.source_ids) != len(set(self.source_ids)):
            raise ValueError("source_ids must contain unique values")
        if len(self.geographic_regions) != len(set(self.geographic_regions)):
            raise ValueError("geographic_regions must contain unique values")
        _reject_query_id_personal_data(self.query_id)
        for value in (
            *self.source_ids,
            *self.geographic_regions,
            self.product_snapshot_ref,
            self.related_entity_observation_ref,
            self.cursor or "cursor-none",
        ):
            _reject_identifier_personal_data(value)
        return self


class LiveSearchExecutionRequestV1(StrictProviderDTO):
    contract_version: Literal["live-search-execution-v1"] = "live-search-execution-v1"
    search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    request_nonce: ContentHash
    provider_capabilities_hash: ContentHash
    query_hash: ContentHash
    query: LiveBuyerEvidenceSearchQueryV1 | LiveRelatedTargetSearchQueryV1

    @model_validator(mode="after")
    def exact_live_attempt_boundary(self) -> LiveSearchExecutionRequestV1:
        _reject_identifier_personal_data(self.search_attempt_ref)
        _reject_identifier_personal_data(self.provider_binding_ref)
        if self.query_hash != canonical_sha256(self.query):
            raise ValueError("search execution query hash does not match the frozen query")
        return self


class LiveSearchSourceRefV1(StrictProviderDTO):
    source_ref: Identifier
    source_id: Identifier
    document_id: Identifier
    source_uri: HttpsUrlText
    source_locator_receipt: OpaqueLocatorReceipt
    authorization_basis: Literal[
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
    ]
    access_method: LiveSourceAccessMethod
    terms_content_hash: ContentHash
    published_at: AwareDatetime
    expires_at: AwareDatetime | None
    captured_at: AwareDatetime
    evidence_level: Literal[LiveEvidenceLevel.SEARCH_METADATA_HINT] = (
        LiveEvidenceLevel.SEARCH_METADATA_HINT
    )
    search_metadata_hash: ContentHash

    @field_validator("source_uri")
    @classmethod
    def source_must_be_https(cls, value: str) -> str:
        return _validate_public_origin_url(value)

    @field_validator("source_ref", "source_id", "document_id")
    @classmethod
    def source_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @model_validator(mode="after")
    def valid_source_times(self) -> LiveSearchSourceRefV1:
        if self.expires_at is not None and self.expires_at <= self.published_at:
            raise ValueError("expires_at must be after published_at")
        if self.captured_at < self.published_at:
            raise ValueError("captured_at cannot predate published_at")
        return self


class LiveSearchCandidateObservationV1(StrictProviderDTO):
    candidate_ref: Identifier
    source_id: Identifier
    legal_name_hint: OptionalHint | None
    jurisdiction_hint: Identifier | None
    registration_identifier_hint: Identifier | None
    official_domain_hint: Literal[None] = None
    notice_identifier: Identifier
    notice_title: Literal["Public corporate procurement metadata"] = (
        LIVE_SEARCH_METADATA_NOTICE_TITLE
    )
    buyer_signal_type_hint: LiveBuyerSignalType
    published_at: AwareDatetime
    expires_at: AwareDatetime | None
    sanitized_snippet: Literal[None] = None
    source_refs: tuple[LiveSearchSourceRefV1, ...] = Field(min_length=1, max_length=8)
    simulation: Literal[False] = False

    @field_validator("legal_name_hint")
    @classmethod
    def legal_name_is_corporate_not_personal(cls, value: str | None) -> str | None:
        if value is None:
            return None
        _reject_direct_contact_text(value)
        if not _has_corporate_legal_entity_designator(value):
            raise ValueError("legal_name_hint requires a corporate legal-entity designator")
        return value

    @field_validator("registration_identifier_hint")
    @classmethod
    def registration_identifier_is_valid_cn_uscc(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value != value.strip().upper() or not is_valid_cn_unified_social_credit_code(value):
            raise ValueError("registration_identifier_hint must be a canonical valid CN USCC")
        return value

    @field_validator(
        "candidate_ref",
        "source_id",
        "jurisdiction_hint",
        "notice_identifier",
    )
    @classmethod
    def candidate_identifiers_have_no_personal_data(
        cls,
        value: str | None,
    ) -> str | None:
        return None if value is None else _reject_identifier_personal_data(value)

    @model_validator(mode="after")
    def observation_is_not_a_qualified_account(self) -> LiveSearchCandidateObservationV1:
        if not self.legal_name_hint and not self.registration_identifier_hint:
            raise ValueError("candidate requires a corporate legal name or valid CN USCC")
        refs = tuple(item.source_ref for item in self.source_refs)
        if len(refs) != len(set(refs)):
            raise ValueError("source_refs must contain unique values")
        if any(item.source_id != self.source_id for item in self.source_refs):
            raise ValueError("candidate source_refs must belong to candidate source_id")
        if self.expires_at is not None and self.expires_at <= self.published_at:
            raise ValueError("expires_at must be after published_at")
        return self


class LiveSearchRejectionReasonCountV1(StrictProviderDTO):
    reason_code: ReasonCode
    count: StrictInt = Field(ge=1, le=10_000)


class LiveSearchResultPageV1(StrictProviderDTO):
    contract_version: Literal["live-search-contract-v1"] = LIVE_SEARCH_CONTRACT_VERSION
    query_id: Identifier
    provider_id: Identifier
    search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    request_nonce: ContentHash
    provider_capabilities_hash: ContentHash
    query_hash: ContentHash
    captured_at: AwareDatetime
    response_receipt_key_id: Identifier
    response_receipt_key_version: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    observations: tuple[LiveSearchCandidateObservationV1, ...]
    next_cursor: Identifier | None
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejection_reason_counts: tuple[LiveSearchRejectionReasonCountV1, ...]
    provider_response_hash: ContentHash
    result_set_hash: ContentHash
    provider_receipt_payload_hash: ContentHash
    provider_receipt_hmac: ProviderHmacReceipt

    @model_validator(mode="after")
    def unique_observations(self) -> LiveSearchResultPageV1:
        _reject_query_id_personal_data(self.query_id)
        for value in (
            self.provider_id,
            self.search_attempt_ref,
            self.provider_binding_ref,
            self.response_receipt_key_id,
            self.response_receipt_key_version,
            self.next_cursor or "cursor-none",
        ):
            _reject_identifier_personal_data(value)
        refs = tuple(item.candidate_ref for item in self.observations)
        if len(refs) != len(set(refs)):
            raise ValueError("observations must contain unique candidate refs")
        if any(
            source_ref.captured_at != self.captured_at
            for observation in self.observations
            for source_ref in observation.source_refs
        ):
            raise ValueError("all observation source refs must match page captured_at")
        if self.accepted_hit_count != len(self.observations):
            raise ValueError("accepted_hit_count must match observations")
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("raw_hit_count must equal accepted plus rejected hits")
        reason_codes = tuple(item.reason_code for item in self.rejection_reason_counts)
        if len(reason_codes) != len(set(reason_codes)):
            raise ValueError("rejection_reason_counts must contain unique reason codes")
        if reason_codes != tuple(sorted(reason_codes)):
            raise ValueError("rejection_reason_counts must be sorted by reason code")
        if sum(item.count for item in self.rejection_reason_counts) != self.rejected_hit_count:
            raise ValueError("rejection reason counts must sum to rejected_hit_count")
        expected_hash = canonical_sha256(
            {
                "contract_version": self.contract_version,
                "query_id": self.query_id,
                "provider_id": self.provider_id,
                "execution_mode": self.execution_mode.value,
                "scenario_id": self.scenario_id,
                "observations": [item.model_dump(mode="json") for item in self.observations],
                "next_cursor": self.next_cursor,
                "raw_hit_count": self.raw_hit_count,
                "accepted_hit_count": self.accepted_hit_count,
                "rejected_hit_count": self.rejected_hit_count,
                "rejection_reason_counts": [
                    item.model_dump(mode="json") for item in self.rejection_reason_counts
                ],
                "provider_response_hash": self.provider_response_hash,
            }
        )
        if self.result_set_hash != expected_hash:
            raise ValueError("result_set_hash does not match the result page")
        receipt_projection = self.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        if self.provider_receipt_payload_hash != canonical_sha256(receipt_projection):
            raise ValueError("provider receipt payload hash does not match result page")
        return self


class LiveSourceDocumentV1(StrictProviderDTO):
    contract_version: Literal["live-search-contract-v1"] = LIVE_SEARCH_CONTRACT_VERSION
    source_ref: Identifier
    source_id: Identifier
    document_id: Identifier
    source_uri: HttpsUrlText
    evidence_level: Literal[
        LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        LiveEvidenceLevel.OFFICIAL_REGISTRY_RECORD,
    ]
    media_type: Literal["text/plain", "application/json"]
    sanitized_content: SanitizedText
    source_content_hash: ContentHash
    sanitized_content_hash: ContentHash
    published_at: AwareDatetime
    expires_at: AwareDatetime | None
    captured_at: AwareDatetime
    authorization_basis: Literal[
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
    ]
    access_method: LiveSourceAccessMethod
    terms_content_hash: ContentHash
    persisted_personal_data: Literal[False] = Field(
        default=False,
        validation_alias=AliasChoices("persisted_personal_data", "personal_data_present"),
    )
    redaction_policy_version: Identifier = "direct-contact-redaction-v1"
    removed_contact_count: StrictInt = Field(ge=0)
    simulation: Literal[False] = False

    @property
    def personal_data_present(self) -> bool:
        return self.persisted_personal_data

    @field_validator("source_uri")
    @classmethod
    def document_source_must_be_https(cls, value: str) -> str:
        return _validate_https_url(value)

    @field_validator("source_ref", "source_id", "document_id", "redaction_policy_version")
    @classmethod
    def document_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @field_validator("sanitized_content")
    @classmethod
    def document_has_no_direct_contacts(cls, value: str) -> str:
        return _reject_direct_contact_text(value)

    @model_validator(mode="after")
    def sanitized_hash_matches_content(self) -> LiveSourceDocumentV1:
        actual = f"sha256:{hashlib.sha256(self.sanitized_content.encode()).hexdigest()}"
        if self.sanitized_content_hash != actual:
            raise ValueError("sanitized_content_hash does not match sanitized_content")
        expected_basis = authorization_basis_for_access_method(self.access_method)
        if self.authorization_basis is not expected_basis:
            raise ValueError("authorization_basis must match access_method")
        if self.expires_at is not None and self.expires_at <= self.published_at:
            raise ValueError("expires_at must be after published_at")
        if self.captured_at < self.published_at:
            raise ValueError("captured_at cannot predate published_at")
        return self


@runtime_checkable
class LiveSearchProviderV1(Protocol):
    def capabilities(self) -> LiveSearchCapabilitiesV1: ...

    def search(self, request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1: ...

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool: ...

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1: ...


def aware_datetime(value: datetime) -> datetime:
    """Keep adapters honest when they construct DTOs without Django helpers."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value
