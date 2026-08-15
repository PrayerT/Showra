"""Bounded, read-only lookup of official corporate disclosure PDF targets.

This adapter searches the public CNInfo disclosure title endpoint for a
server-discovered legal entity name.  It returns only official PDF targets and
transport lineage.  It does not fetch the PDF, verify publisher/legal-entity
identity, interpret document semantics, grant a buyer predicate, or perform a
customer-side write.

The endpoint, host, path, query shape, result count, response size and receipt
key are frozen at construction.  CNInfo may set an anonymous session cookie;
the client deliberately discards it after every request and never sends it on
the next request.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from enum import StrEnum
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import (
    AwareDatetime,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from .contracts import ContentHash, Identifier, StrictProviderDTO, canonical_sha256
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .pii_safety import contains_personal_data

OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION = "official-disclosure-lookup-contract-v1"
OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION = "official-disclosure-discovery-contract-v1"
OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION = (
    "official-disclosure-target-discovery-contract-v1"
)
OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_ID = "cninfo-official-disclosure-lookup"
OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_VERSION = "cninfo-public-title-search-v1"
OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT = "https://www.cninfo.com.cn/new/fulltextSearch/full"
OFFICIAL_DISCLOSURE_PDF_ORIGIN = "https://static.cninfo.com.cn"
OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_VERSION = "cninfo-exact-report-title-query-v1"
OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH = canonical_sha256(
    {
        "version": OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_VERSION,
        "strategy": "legal_name + reporting_year + exact_full_report_title",
        "allowed_document_kinds": ("ANNUAL_REPORT", "HALF_YEAR_REPORT"),
        "summary_documents": "EXCLUDED",
        "semantic_grants": (),
    }
)
OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_VERSION = "cninfo-agent-keywords-fulltext-query-v1"
OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY = "CNINFO_RELEVANCE_NOTHING_V1"
OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH = canonical_sha256(
    {
        "version": OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_VERSION,
        "strategy": "join exact agent query terms and use CNInfo public full-text search",
        "sort_strategy": OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY,
        "sort_name": "nothing",
        "sort_type": "desc",
        "legal_entity_seed": "NOT_REQUIRED",
        "identity_status": "UNVERIFIED",
        "semantic_grants": (),
    }
)
OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_VERSION = (
    "cninfo-observation-bound-target-fulltext-query-v1"
)
OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH = canonical_sha256(
    {
        "version": OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_VERSION,
        "strategy": (
            "join frozen product terms with exactly one observation-bound target entity term"
        ),
        "sort_strategy": OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY,
        "sort_name": "nothing",
        "sort_type": "desc",
        "target_authority": "COMMITTED_RELATED_ENTITY_OBSERVATION",
        "identity_status": "UNVERIFIED",
        "semantic_grants": (),
    }
)

_LEGAL_NAME = re.compile(r"^[\u3400-\u9fffA-Za-z0-9（）()·&＆.\- ]{4,128}$")
_CORPORATE_DESIGNATOR = re.compile(
    r"(?:公司|企业|集团|有限责任|股份|Corporation|Company|Limited|Ltd\.?|Inc\.?)$",
    re.IGNORECASE,
)
_CREDENTIAL_OR_URL = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|www\.|api[_ -]?key|authorization|password|secret|token)",
    re.IGNORECASE,
)
_ALLOWED_EM_TAG = re.compile(r"</?em>", re.IGNORECASE)
_OFFICIAL_PDF_PATH = re.compile(
    r"^finalpage/(?P<year>20\d{2})-(?P<month>0[1-9]|1[0-2])-"
    r"(?P<day>0[1-9]|[12]\d|3[01])/(?P<announcement_id>[0-9]{8,16})\.[Pp][Dd][Ff]$"
)
_LOGIN_OR_CAPTCHA = re.compile(
    rb"(?:captcha|login|sign[ -]?in|\xe7\x99\xbb\xe5\xbd\x95|\xe9\xaa\x8c\xe8\xaf\x81\xe7\xa0\x81)",
    re.IGNORECASE,
)

LegalEntityName = Annotated[StrictStr, Field(min_length=4, max_length=128)]
OfficialPdfUrl = Annotated[
    StrictStr,
    Field(
        min_length=32,
        max_length=512,
        pattern=(
            r"^https://static\.cninfo\.com\.cn/finalpage/20\d{2}-"
            r"(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])/[0-9]{8,16}\.[Pp][Dd][Ff]$"
        ),
    ),
]
DiscoveryQueryTerm = Annotated[StrictStr, Field(min_length=1, max_length=48)]


class OfficialDisclosureProviderKind(StrEnum):
    OFFICIAL_DISCLOSURE_SEARCH = "OFFICIAL_DISCLOSURE_SEARCH"


class OfficialDisclosureDocumentKind(StrEnum):
    ANNUAL_REPORT = "ANNUAL_REPORT"
    HALF_YEAR_REPORT = "HALF_YEAR_REPORT"

    def exact_title(self, reporting_year: int) -> str:
        if self is OfficialDisclosureDocumentKind.ANNUAL_REPORT:
            return f"{reporting_year}年年度报告"
        return f"{reporting_year}年半年度报告"


def _validated_legal_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    if (
        not _LEGAL_NAME.fullmatch(normalized)
        or not _CORPORATE_DESIGNATOR.search(normalized)
        or _CREDENTIAL_OR_URL.search(normalized)
        or contains_personal_data(normalized)
        or any(unicodedata.category(character).startswith("C") for character in normalized)
    ):
        raise ValueError("legal_name must be a public corporate legal entity name")
    return normalized


def exact_source_locator_hash(url: str) -> str:
    """Hash the exact canonical official PDF URL, not a normalized derivative."""

    return f"sha256:{hashlib.sha256(url.encode('utf-8')).hexdigest()}"


class OfficialDisclosureLookupRequestV1(StrictProviderDTO):
    """Lookup request whose only business input may be a legal entity name."""

    contract_version: Literal["official-disclosure-lookup-contract-v1"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION
    )
    legal_name: LegalEntityName
    reporting_year: StrictInt | None = Field(default=None, ge=2000, le=2100)
    document_kinds: tuple[OfficialDisclosureDocumentKind, ...] = (
        OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,
        OfficialDisclosureDocumentKind.ANNUAL_REPORT,
    )
    max_results: StrictInt = Field(default=2, ge=1, le=4)

    @field_validator("legal_name")
    @classmethod
    def legal_name_is_public_corporate_data(cls, value: str) -> str:
        return _validated_legal_name(value)

    @field_validator("document_kinds")
    @classmethod
    def document_kinds_are_bounded_and_unique(
        cls,
        values: tuple[OfficialDisclosureDocumentKind, ...],
    ) -> tuple[OfficialDisclosureDocumentKind, ...]:
        if not values or len(values) > 2 or len(values) != len(set(values)):
            raise ValueError("document_kinds must contain one or two unique report kinds")
        return values


class OfficialDisclosureDiscoveryRequestV1(StrictProviderDTO):
    """Agent-owned keyword discovery without a preselected legal entity."""

    contract_version: Literal["official-disclosure-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
    )
    query_terms: tuple[DiscoveryQueryTerm, ...] = Field(min_length=2, max_length=8)
    date_from: date
    date_to: date
    max_results: StrictInt = Field(default=10, ge=1, le=10)

    @field_validator("query_terms")
    @classmethod
    def query_terms_are_agent_owned_and_safe(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            clean = " ".join(unicodedata.normalize("NFKC", value).split())
            if (
                not clean
                or len(clean) > 48
                or _CREDENTIAL_OR_URL.search(clean)
                or contains_personal_data(clean)
                or any(unicodedata.category(character).startswith("C") for character in clean)
                or "<" in clean
                or ">" in clean
                or "\\" in clean
                or _CORPORATE_DESIGNATOR.search(clean)
            ):
                raise ValueError(
                    "discovery query terms cannot contain a company seed, URL, "
                    "credential, markup, or personal data"
                )
            normalized.append(clean)
        if len(normalized) != len(set(normalized)) or len(" ".join(normalized)) > 200:
            raise ValueError("discovery query terms must be unique and bounded")
        return tuple(normalized)

    @model_validator(mode="after")
    def lookup_window_is_bounded(self) -> OfficialDisclosureDiscoveryRequestV1:
        if self.date_to < self.date_from:
            raise ValueError("discovery date_to must not precede date_from")
        if (self.date_to - self.date_from).days > 1096:
            raise ValueError("discovery publication window cannot exceed three years")
        if not 2000 <= self.date_from.year <= 2100 or not 2000 <= self.date_to.year <= 2100:
            raise ValueError("discovery publication window is outside the admitted range")
        return self


class OfficialDisclosureTargetDiscoveryRequestV1(StrictProviderDTO):
    """Observation-bound target lookup with an explicit entity-term field.

    This contract is intentionally separate from agent-owned generic discovery:
    a corporate seed is admitted only in ``target_entity_terms`` and only when
    the request freezes the committed related-entity observation authority.
    """

    contract_version: Literal["official-disclosure-target-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
    )
    product_terms: tuple[DiscoveryQueryTerm, ...] = Field(min_length=1, max_length=7)
    target_entity_terms: tuple[DiscoveryQueryTerm] = Field(min_length=1, max_length=1)
    related_entity_observation_ref: Identifier
    related_entity_observation_result_hash: ContentHash
    date_from: date
    date_to: date
    max_results: StrictInt = Field(default=10, ge=1, le=10)

    @field_validator("product_terms")
    @classmethod
    def product_terms_are_generic_and_safe(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        return OfficialDisclosureDiscoveryRequestV1.query_terms_are_agent_owned_and_safe(values)

    @field_validator("target_entity_terms")
    @classmethod
    def target_entity_term_is_public_and_bounded(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            clean = " ".join(unicodedata.normalize("NFKC", value).split())
            if (
                len(clean) < 2
                or len(clean) > 48
                or _CREDENTIAL_OR_URL.search(clean)
                or contains_personal_data(clean)
                or any(unicodedata.category(character).startswith("C") for character in clean)
                or "<" in clean
                or ">" in clean
                or "\\" in clean
            ):
                raise ValueError("target entity term must be bounded public corporate data")
            normalized.append(clean)
        return tuple(normalized)

    @model_validator(mode="after")
    def target_lookup_is_exact_and_bounded(
        self,
    ) -> OfficialDisclosureTargetDiscoveryRequestV1:
        terms = (*self.product_terms, *self.target_entity_terms)
        if len(terms) != len(set(terms)) or len(" ".join(terms)) > 200:
            raise ValueError("target discovery terms must be unique and bounded")
        if self.date_to < self.date_from:
            raise ValueError("target discovery date_to must not precede date_from")
        if (self.date_to - self.date_from).days > 1096:
            raise ValueError("target discovery publication window cannot exceed three years")
        if not 2000 <= self.date_from.year <= 2100 or not 2000 <= self.date_to.year <= 2100:
            raise ValueError("target discovery publication window is outside the admitted range")
        return self


class OfficialDisclosureTargetV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-lookup-contract-v1"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION
    )
    provider_id: Identifier
    provider_version: Identifier
    legal_name: LegalEntityName
    title: Annotated[StrictStr, Field(min_length=6, max_length=160)]
    published_at: AwareDatetime
    official_pdf_url: OfficialPdfUrl
    announcement_id: Annotated[StrictStr, Field(pattern=r"^[0-9]{8,16}$")]
    document_kind: OfficialDisclosureDocumentKind
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    lookup_receipt_ref: Identifier
    lookup_receipt_payload_hash: ContentHash
    source_locator_hash: ContentHash
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @field_validator("legal_name")
    @classmethod
    def legal_name_is_public_corporate_data(cls, value: str) -> str:
        return _validated_legal_name(value)

    @model_validator(mode="after")
    def exact_locator_is_hash_bound(self) -> OfficialDisclosureTargetV1:
        if self.source_locator_hash != exact_source_locator_hash(self.official_pdf_url):
            raise ValueError("source_locator_hash must bind the exact official PDF URL")
        return self


class OfficialDisclosureDiscoveryTargetV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
    )
    candidate_ref: Identifier
    provider_id: Identifier
    provider_version: Identifier
    provider_kind: Literal[OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH] = (
        OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH
    )
    issuer_name_hint: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    security_code: Annotated[
        StrictStr,
        Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9]+$"),
    ]
    cninfo_organization_id: Annotated[
        StrictStr,
        Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9]+$"),
    ]
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    title: Annotated[StrictStr, Field(min_length=1, max_length=160)]
    published_at: AwareDatetime
    official_pdf_url: OfficialPdfUrl
    announcement_id: Annotated[StrictStr, Field(pattern=r"^[0-9]{8,16}$")]
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    lookup_receipt_ref: Identifier
    lookup_receipt_payload_hash: ContentHash
    source_locator_hash: ContentHash
    semantic_grants: tuple[()] = ()
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def discovery_target_is_unverified_and_hash_bound(
        self,
    ) -> OfficialDisclosureDiscoveryTargetV1:
        if self.source_locator_hash != exact_source_locator_hash(self.official_pdf_url):
            raise ValueError("source_locator_hash must bind the exact official PDF URL")
        expected_ref = _discovery_candidate_ref(
            _discovery_target_core_projection(self, include_candidate_ref=False)
        )
        if self.candidate_ref != expected_ref:
            raise ValueError("discovery candidate_ref is invalid")
        return self


class OfficialDisclosureTargetDiscoveryTargetV1(OfficialDisclosureDiscoveryTargetV1):
    contract_version: Literal["official-disclosure-target-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
    )


class OfficialDisclosureLookupReceiptV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-lookup-contract-v1"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION
    )
    provider_id: Identifier
    provider_version: Identifier
    endpoint: Literal["https://www.cninfo.com.cn/new/fulltextSearch/full"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT
    )
    legal_name: LegalEntityName
    reporting_year: StrictInt = Field(ge=2000, le=2100)
    queried_document_kinds: tuple[OfficialDisclosureDocumentKind, ...] = Field(
        min_length=1,
        max_length=2,
    )
    request_count: StrictInt = Field(ge=1, le=2)
    response_payload_hashes: tuple[ContentHash, ...] = Field(min_length=1, max_length=2)
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    targets_content_hash: ContentHash
    target_count: StrictInt = Field(ge=0, le=4)
    looked_up_at: AwareDatetime
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    cookies_persisted: Literal[False] = False
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0
    lookup_receipt_payload_hash: ContentHash
    lookup_receipt_hmac: Annotated[
        StrictStr,
        Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
    ]
    lookup_receipt_ref: Identifier

    @field_validator("legal_name")
    @classmethod
    def legal_name_is_public_corporate_data(cls, value: str) -> str:
        return _validated_legal_name(value)

    @model_validator(mode="after")
    def receipt_hash_and_ref_are_self_consistent(self) -> OfficialDisclosureLookupReceiptV1:
        expected_hash = canonical_sha256(_unsigned_receipt_payload(self))
        if self.lookup_receipt_payload_hash != expected_hash:
            raise ValueError("lookup receipt payload hash is invalid")
        expected_ref = _receipt_ref(expected_hash)
        if self.lookup_receipt_ref != expected_ref:
            raise ValueError("lookup receipt ref is invalid")
        if self.request_count != len(self.response_payload_hashes):
            raise ValueError("receipt request count does not match response hashes")
        if self.request_count != len(self.queried_document_kinds):
            raise ValueError("receipt request count does not match query kinds")
        return self


class OfficialDisclosureLookupResultV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-lookup-contract-v1"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION
    )
    provider_id: Identifier
    provider_version: Identifier
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    lookup_receipt_ref: Identifier
    lookup_receipt_payload_hash: ContentHash
    targets: tuple[OfficialDisclosureTargetV1, ...] = Field(max_length=4)
    receipt: OfficialDisclosureLookupReceiptV1
    result_hash: ContentHash
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def result_lineage_is_closed(self) -> OfficialDisclosureLookupResultV1:
        receipt = self.receipt
        common = (
            self.provider_id,
            self.provider_version,
            self.lookup_query_hash,
            self.lookup_prompt_hash,
            self.lookup_receipt_ref,
            self.lookup_receipt_payload_hash,
        )
        receipt_common = (
            receipt.provider_id,
            receipt.provider_version,
            receipt.lookup_query_hash,
            receipt.lookup_prompt_hash,
            receipt.lookup_receipt_ref,
            receipt.lookup_receipt_payload_hash,
        )
        if common != receipt_common or receipt.target_count != len(self.targets):
            raise ValueError("lookup result crossed its signed receipt lineage")
        for target in self.targets:
            target_common = (
                target.provider_id,
                target.provider_version,
                target.lookup_query_hash,
                target.lookup_prompt_hash,
                target.lookup_receipt_ref,
                target.lookup_receipt_payload_hash,
            )
            if target_common != common or target.legal_name != receipt.legal_name:
                raise ValueError("lookup target crossed its signed receipt lineage")
        if receipt.targets_content_hash != _targets_content_hash(self.targets):
            raise ValueError("lookup targets do not match the signed target hash")
        expected_result_hash = canonical_sha256(
            {
                key: value
                for key, value in self.model_dump(mode="json").items()
                if key != "result_hash"
            }
        )
        if self.result_hash != expected_result_hash:
            raise ValueError("lookup result hash is invalid")
        return self


class OfficialDisclosureDiscoveryReceiptV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
    )
    provider_id: Identifier
    provider_version: Identifier
    endpoint: Literal["https://www.cninfo.com.cn/new/fulltextSearch/full"] = (
        OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT
    )
    provider_kind: Literal[OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH] = (
        OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH
    )
    query_terms: tuple[DiscoveryQueryTerm, ...] = Field(min_length=2, max_length=8)
    date_from: date
    date_to: date
    request_count: Literal[1] = 1
    response_payload_hash: ContentHash
    upstream_total_record_count: StrictInt = Field(ge=0, le=1_000_000)
    returned_announcement_count: StrictInt = Field(ge=0, le=30)
    sort_strategy: Literal["CNINFO_RELEVANCE_NOTHING_V1"] = (
        OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY
    )
    sort_name: Literal["nothing"] = "nothing"
    sort_type: Literal["desc"] = "desc"
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    targets_content_hash: ContentHash
    target_count: StrictInt = Field(ge=0, le=10)
    looked_up_at: AwareDatetime
    receipt_key_id: Identifier
    receipt_key_version: Identifier
    cookies_persisted: Literal[False] = False
    identity_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    semantic_grants: tuple[()] = ()
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0
    lookup_receipt_payload_hash: ContentHash
    lookup_receipt_hmac: Annotated[
        StrictStr,
        Field(pattern=r"^hmac-sha256:[a-f0-9]{64}$"),
    ]
    lookup_receipt_ref: Identifier

    @model_validator(mode="after")
    def discovery_receipt_is_self_consistent(
        self,
    ) -> OfficialDisclosureDiscoveryReceiptV1:
        expected_hash = canonical_sha256(_unsigned_discovery_receipt_payload(self))
        if self.lookup_receipt_payload_hash != expected_hash:
            raise ValueError("discovery receipt payload hash is invalid")
        if self.lookup_receipt_ref != _discovery_receipt_ref(expected_hash):
            raise ValueError("discovery receipt ref is invalid")
        return self


class OfficialDisclosureTargetDiscoveryReceiptV1(OfficialDisclosureDiscoveryReceiptV1):
    contract_version: Literal["official-disclosure-target-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
    )
    product_terms: tuple[DiscoveryQueryTerm, ...] = Field(min_length=1, max_length=7)
    target_entity_terms: tuple[DiscoveryQueryTerm] = Field(min_length=1, max_length=1)
    related_entity_observation_ref: Identifier
    related_entity_observation_result_hash: ContentHash


class OfficialDisclosureDiscoveryResultV1(StrictProviderDTO):
    contract_version: Literal["official-disclosure-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
    )
    provider_id: Identifier
    provider_version: Identifier
    provider_kind: Literal[OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH] = (
        OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH
    )
    lookup_query_hash: ContentHash
    lookup_prompt_hash: ContentHash
    lookup_receipt_ref: Identifier
    lookup_receipt_payload_hash: ContentHash
    targets: tuple[OfficialDisclosureDiscoveryTargetV1, ...] = Field(max_length=10)
    receipt: OfficialDisclosureDiscoveryReceiptV1
    result_hash: ContentHash
    simulation: Literal[False] = False
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def discovery_result_lineage_is_closed(
        self,
    ) -> OfficialDisclosureDiscoveryResultV1:
        receipt = self.receipt
        common = (
            self.provider_id,
            self.provider_version,
            self.provider_kind,
            self.lookup_query_hash,
            self.lookup_prompt_hash,
            self.lookup_receipt_ref,
            self.lookup_receipt_payload_hash,
        )
        receipt_common = (
            receipt.provider_id,
            receipt.provider_version,
            receipt.provider_kind,
            receipt.lookup_query_hash,
            receipt.lookup_prompt_hash,
            receipt.lookup_receipt_ref,
            receipt.lookup_receipt_payload_hash,
        )
        if common != receipt_common or receipt.target_count != len(self.targets):
            raise ValueError("discovery result crossed its signed receipt lineage")
        for target in self.targets:
            target_common = (
                target.provider_id,
                target.provider_version,
                target.provider_kind,
                target.lookup_query_hash,
                target.lookup_prompt_hash,
                target.lookup_receipt_ref,
                target.lookup_receipt_payload_hash,
            )
            if target_common != common:
                raise ValueError("discovery target crossed its signed receipt lineage")
        if receipt.targets_content_hash != _discovery_targets_content_hash(self.targets):
            raise ValueError("discovery targets do not match the signed target hash")
        expected_result_hash = canonical_sha256(
            {
                key: value
                for key, value in self.model_dump(mode="json").items()
                if key != "result_hash"
            }
        )
        if self.result_hash != expected_result_hash:
            raise ValueError("discovery result hash is invalid")
        return self


class OfficialDisclosureTargetDiscoveryResultV1(OfficialDisclosureDiscoveryResultV1):
    contract_version: Literal["official-disclosure-target-discovery-contract-v1"] = (
        OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
    )
    targets: tuple[OfficialDisclosureTargetDiscoveryTargetV1, ...] = Field(max_length=10)
    receipt: OfficialDisclosureTargetDiscoveryReceiptV1


class _CninfoAnnouncement(StrictProviderDTO):
    sec_code: Annotated[StrictStr, Field(min_length=1, max_length=16)]
    sec_name: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    organization_id: Annotated[
        StrictStr,
        Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9]+$"),
    ]
    announcement_id: Annotated[StrictStr, Field(pattern=r"^[0-9]{8,16}$")]
    short_title: Annotated[StrictStr, Field(min_length=1, max_length=512)]
    announcement_time_ms: StrictInt = Field(ge=946684800000, le=4133980800000)
    adjunct_url: Annotated[StrictStr, Field(min_length=20, max_length=256)]
    adjunct_type: Literal["PDF"]


class _TargetCore(StrictProviderDTO):
    legal_name: LegalEntityName
    title: Annotated[StrictStr, Field(min_length=6, max_length=160)]
    published_at: AwareDatetime
    official_pdf_url: OfficialPdfUrl
    announcement_id: Annotated[StrictStr, Field(pattern=r"^[0-9]{8,16}$")]
    document_kind: OfficialDisclosureDocumentKind
    source_locator_hash: ContentHash


class _DiscoveryTargetCore(StrictProviderDTO):
    issuer_name_hint: Annotated[StrictStr, Field(min_length=1, max_length=80)]
    security_code: Annotated[
        StrictStr,
        Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9]+$"),
    ]
    cninfo_organization_id: Annotated[
        StrictStr,
        Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9]+$"),
    ]
    title: Annotated[StrictStr, Field(min_length=1, max_length=160)]
    published_at: AwareDatetime
    official_pdf_url: OfficialPdfUrl
    announcement_id: Annotated[StrictStr, Field(pattern=r"^[0-9]{8,16}$")]
    source_locator_hash: ContentHash


def _unsigned_receipt_payload(
    receipt: OfficialDisclosureLookupReceiptV1 | Mapping[str, object],
) -> dict[str, object]:
    payload = (
        receipt.model_dump(mode="json")
        if isinstance(receipt, OfficialDisclosureLookupReceiptV1)
        else dict(receipt)
    )
    for field in (
        "lookup_receipt_payload_hash",
        "lookup_receipt_hmac",
        "lookup_receipt_ref",
    ):
        payload.pop(field, None)
    return payload


def _receipt_ref(payload_hash: str) -> str:
    return f"official-disclosure-receipt:{payload_hash.removeprefix('sha256:')}"


def _target_core_projection(target: OfficialDisclosureTargetV1 | _TargetCore) -> dict[str, object]:
    fields = (
        "legal_name",
        "title",
        "published_at",
        "official_pdf_url",
        "announcement_id",
        "document_kind",
        "source_locator_hash",
    )
    dumped = target.model_dump(mode="json")
    return {field: dumped[field] for field in fields}


def _targets_content_hash(
    targets: tuple[OfficialDisclosureTargetV1 | _TargetCore, ...],
) -> str:
    return canonical_sha256(
        {"targets": tuple(_target_core_projection(target) for target in targets)}
    )


def _unsigned_discovery_receipt_payload(
    receipt: OfficialDisclosureDiscoveryReceiptV1 | Mapping[str, object],
) -> dict[str, object]:
    payload = (
        receipt.model_dump(mode="json")
        if isinstance(receipt, OfficialDisclosureDiscoveryReceiptV1)
        else dict(receipt)
    )
    for field in (
        "lookup_receipt_payload_hash",
        "lookup_receipt_hmac",
        "lookup_receipt_ref",
    ):
        payload.pop(field, None)
    for field in ("date_from", "date_to"):
        value = payload.get(field)
        if isinstance(value, date):
            payload[field] = value.isoformat()
    return payload


def _discovery_receipt_ref(payload_hash: str) -> str:
    return f"official-discovery-receipt:{payload_hash.removeprefix('sha256:')}"


def _discovery_target_core_projection(
    target: OfficialDisclosureDiscoveryTargetV1 | _DiscoveryTargetCore,
    *,
    include_candidate_ref: bool,
) -> dict[str, object]:
    fields = (
        "issuer_name_hint",
        "security_code",
        "cninfo_organization_id",
        "title",
        "published_at",
        "official_pdf_url",
        "announcement_id",
        "source_locator_hash",
    )
    dumped = target.model_dump(mode="json")
    projection = {field: dumped[field] for field in fields}
    if include_candidate_ref:
        projection["candidate_ref"] = dumped["candidate_ref"]
    return projection


def _discovery_candidate_ref(core_projection: Mapping[str, object]) -> str:
    content_hash = canonical_sha256(dict(core_projection))
    return f"official-disclosure-candidate:{content_hash.removeprefix('sha256:')}"


def _discovery_targets_content_hash(
    targets: tuple[OfficialDisclosureDiscoveryTargetV1 | _DiscoveryTargetCore, ...],
) -> str:
    projections: list[dict[str, object]] = []
    for target in targets:
        projection = _discovery_target_core_projection(
            target,
            include_candidate_ref=isinstance(target, OfficialDisclosureDiscoveryTargetV1),
        )
        if isinstance(target, _DiscoveryTargetCore):
            projection["candidate_ref"] = _discovery_candidate_ref(projection)
        projections.append(projection)
    return canonical_sha256({"targets": tuple(projections)})


class OfficialDisclosureLookup:
    """Public CNInfo exact-title lookup with a locally verifiable receipt."""

    _SECURITY_BINDING_ATTRIBUTES = frozenset(
        {
            "_provider_id",
            "_provider_version",
            "_receipt_hmac_key",
            "_receipt_key_id",
            "_receipt_key_version",
            "_client",
            "_now",
            "_max_response_bytes",
            "_timeout_seconds",
        }
    )

    def __setattr__(self, name: str, value: object) -> None:
        if (
            getattr(self, "_security_binding_sealed", False)
            and name in self._SECURITY_BINDING_ATTRIBUTES
        ):
            raise AttributeError(f"{name} is immutable after lookup construction")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        *,
        receipt_hmac_key: bytes | str,
        receipt_key_id: str,
        receipt_key_version: str,
        provider_id: str = OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_ID,
        provider_version: str = OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_VERSION,
        max_response_bytes: int = 256_000,
        timeout_seconds: int = 20,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        object.__setattr__(self, "_security_binding_sealed", False)
        resolved_key = (
            receipt_hmac_key.encode("utf-8")
            if isinstance(receipt_hmac_key, str)
            else receipt_hmac_key
        )
        if not isinstance(resolved_key, bytes) or len(resolved_key) < 32:
            raise ValueError("receipt_hmac_key must contain at least 32 bytes")
        if not (1 <= max_response_bytes <= 1_000_000):
            raise ValueError("max_response_bytes must be between 1 and 1,000,000")
        if not (1 <= timeout_seconds <= 60):
            raise ValueError("timeout_seconds must be between 1 and 60")
        for identifier in (provider_id, provider_version, receipt_key_id, receipt_key_version):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", identifier):
                raise ValueError("provider and receipt identifiers must be canonical")

        self._provider_id = provider_id
        self._provider_version = provider_version
        self._receipt_hmac_key = resolved_key
        self._receipt_key_id = receipt_key_id
        self._receipt_key_version = receipt_key_version
        self._max_response_bytes = max_response_bytes
        self._timeout_seconds = timeout_seconds
        self._now = now or (lambda: datetime.now(UTC))
        timeout = httpx.Timeout(
            float(timeout_seconds),
            connect=min(float(timeout_seconds), 10.0),
            read=float(timeout_seconds),
            write=min(float(timeout_seconds), 10.0),
            pool=min(float(timeout_seconds), 10.0),
        )
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "ShowraGrowth-OfficialDisclosureLookup/1.0",
            },
        )
        object.__setattr__(self, "_security_binding_sealed", True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OfficialDisclosureLookup:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def lookup(
        self,
        request: OfficialDisclosureLookupRequestV1,
    ) -> OfficialDisclosureLookupResultV1:
        request = self._fully_validated_request(request)
        looked_up_at = self._aware_now()
        reporting_year = request.reporting_year or looked_up_at.year - 1
        if not 2000 <= reporting_year <= 2100:
            raise input_error(
                "OFFICIAL_DISCLOSURE_REPORTING_YEAR_INVALID",
                "resolved reporting year is outside the admitted range",
            )
        query_specs = tuple(
            self._query_spec(
                legal_name=request.legal_name,
                reporting_year=reporting_year,
                kind=kind,
                looked_up_on=looked_up_at.date(),
            )
            for kind in request.document_kinds
        )
        lookup_query_hash = canonical_sha256(
            {
                "request": request.model_dump(mode="json"),
                "effective_reporting_year": reporting_year,
                "provider_id": self._provider_id,
                "provider_version": self._provider_version,
                "queries": query_specs,
            }
        )

        response_hashes: list[str] = []
        cores: list[_TargetCore] = []
        seen_urls: set[str] = set()
        for kind, spec in zip(request.document_kinds, query_specs, strict=True):
            raw = self._get_json_once(spec["params"])
            response_hashes.append(f"sha256:{hashlib.sha256(raw).hexdigest()}")
            for item in self._parse_announcements(raw):
                core = self._to_target_core(
                    request=request,
                    reporting_year=reporting_year,
                    document_kind=kind,
                    announcement=item,
                    date_from=date.fromisoformat(spec["params"]["sdate"]),
                    date_to=date.fromisoformat(spec["params"]["edate"]),
                )
                if core is None or core.official_pdf_url in seen_urls:
                    continue
                seen_urls.add(core.official_pdf_url)
                cores.append(core)

        cores.sort(
            key=lambda item: (
                request.document_kinds.index(item.document_kind),
                -int(item.published_at.timestamp()),
                item.announcement_id,
            )
        )
        bounded_cores = tuple(cores[: request.max_results])
        targets_hash = _targets_content_hash(bounded_cores)
        unsigned_receipt: dict[str, object] = {
            "contract_version": OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION,
            "provider_id": self._provider_id,
            "provider_version": self._provider_version,
            "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
            "legal_name": request.legal_name,
            "reporting_year": reporting_year,
            "queried_document_kinds": request.document_kinds,
            "request_count": len(query_specs),
            "response_payload_hashes": tuple(response_hashes),
            "lookup_query_hash": lookup_query_hash,
            "lookup_prompt_hash": OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH,
            "targets_content_hash": targets_hash,
            "target_count": len(bounded_cores),
            "looked_up_at": looked_up_at,
            "receipt_key_id": self._receipt_key_id,
            "receipt_key_version": self._receipt_key_version,
            "cookies_persisted": False,
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        receipt_payload_hash = canonical_sha256(unsigned_receipt)
        receipt_hmac = self._sign_receipt_hash(receipt_payload_hash)
        receipt_ref = _receipt_ref(receipt_payload_hash)
        receipt = OfficialDisclosureLookupReceiptV1(
            **unsigned_receipt,
            lookup_receipt_payload_hash=receipt_payload_hash,
            lookup_receipt_hmac=receipt_hmac,
            lookup_receipt_ref=receipt_ref,
        )
        targets = tuple(
            OfficialDisclosureTargetV1(
                provider_id=self._provider_id,
                provider_version=self._provider_version,
                **core.model_dump(mode="python"),
                lookup_query_hash=lookup_query_hash,
                lookup_prompt_hash=OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH,
                lookup_receipt_ref=receipt_ref,
                lookup_receipt_payload_hash=receipt_payload_hash,
                simulation=False,
                customer_side_effect_count=0,
            )
            for core in bounded_cores
        )
        result_payload = {
            "contract_version": OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION,
            "provider_id": self._provider_id,
            "provider_version": self._provider_version,
            "lookup_query_hash": lookup_query_hash,
            "lookup_prompt_hash": OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH,
            "lookup_receipt_ref": receipt_ref,
            "lookup_receipt_payload_hash": receipt_payload_hash,
            "targets": targets,
            "receipt": receipt,
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        return OfficialDisclosureLookupResultV1(
            **result_payload,
            result_hash=canonical_sha256(result_payload),
        )

    def discover(
        self,
        request: (
            OfficialDisclosureDiscoveryRequestV1 | OfficialDisclosureTargetDiscoveryRequestV1
        ),
    ) -> OfficialDisclosureDiscoveryResultV1 | OfficialDisclosureTargetDiscoveryResultV1:
        """Run one bounded public full-text query using an explicit request lane."""

        request = self._fully_validated_discovery_request(request)
        looked_up_at = self._aware_now()
        if request.date_to > looked_up_at.date():
            raise input_error(
                "OFFICIAL_DISCLOSURE_DISCOVERY_FUTURE_WINDOW",
                "discovery publication window cannot extend beyond lookup time",
            )
        is_target_discovery = isinstance(
            request,
            OfficialDisclosureTargetDiscoveryRequestV1,
        )
        query_terms = (
            (*request.product_terms, *request.target_entity_terms)
            if is_target_discovery
            else request.query_terms
        )
        prompt_hash = (
            OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH
            if is_target_discovery
            else OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH
        )
        params = {
            "searchkey": " ".join(query_terms),
            "sdate": request.date_from.isoformat(),
            "edate": request.date_to.isoformat(),
            "isfulltext": "true",
            "sortName": "nothing",
            "sortType": "desc",
            "pageNum": "1",
            "pageSize": "30",
            "type": "",
        }
        lookup_query_hash = canonical_sha256(
            {
                "request": request.model_dump(mode="json"),
                "provider_id": self._provider_id,
                "provider_version": self._provider_version,
                "method": "GET",
                "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
                "params": params,
            }
        )
        raw = self._get_json_once(params)
        response_hash = f"sha256:{hashlib.sha256(raw).hexdigest()}"
        cores: list[_DiscoveryTargetCore] = []
        seen_urls: set[str] = set()
        announcements = self._parse_announcements(raw, max_announcements=30)
        upstream_total_record_count = self._upstream_total_record_count(
            raw,
            returned_announcement_count=len(announcements),
        )
        for announcement in announcements:
            core = self._to_discovery_target_core(
                announcement=announcement,
                date_from=request.date_from,
                date_to=request.date_to,
            )
            if core is None or core.official_pdf_url in seen_urls:
                continue
            seen_urls.add(core.official_pdf_url)
            cores.append(core)
            if len(cores) >= request.max_results:
                break
        bounded_cores = tuple(cores)
        targets_hash = _discovery_targets_content_hash(bounded_cores)
        unsigned_receipt: dict[str, object] = {
            "contract_version": (
                OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
                if is_target_discovery
                else OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
            ),
            "provider_id": self._provider_id,
            "provider_version": self._provider_version,
            "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
            "provider_kind": OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH,
            "query_terms": query_terms,
            "date_from": request.date_from,
            "date_to": request.date_to,
            "request_count": 1,
            "response_payload_hash": response_hash,
            "upstream_total_record_count": upstream_total_record_count,
            "returned_announcement_count": len(announcements),
            "sort_strategy": OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY,
            "sort_name": "nothing",
            "sort_type": "desc",
            "lookup_query_hash": lookup_query_hash,
            "lookup_prompt_hash": prompt_hash,
            "targets_content_hash": targets_hash,
            "target_count": len(bounded_cores),
            "looked_up_at": looked_up_at,
            "receipt_key_id": self._receipt_key_id,
            "receipt_key_version": self._receipt_key_version,
            "cookies_persisted": False,
            "identity_status": "UNVERIFIED",
            "semantic_grants": (),
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        if is_target_discovery:
            assert isinstance(request, OfficialDisclosureTargetDiscoveryRequestV1)
            unsigned_receipt.update(
                {
                    "product_terms": request.product_terms,
                    "target_entity_terms": request.target_entity_terms,
                    "related_entity_observation_ref": (request.related_entity_observation_ref),
                    "related_entity_observation_result_hash": (
                        request.related_entity_observation_result_hash
                    ),
                }
            )
        receipt_payload_hash = canonical_sha256(
            _unsigned_discovery_receipt_payload(unsigned_receipt)
        )
        receipt_hmac = self._sign_discovery_receipt_hash(receipt_payload_hash)
        receipt_ref = _discovery_receipt_ref(receipt_payload_hash)
        receipt_type = (
            OfficialDisclosureTargetDiscoveryReceiptV1
            if is_target_discovery
            else OfficialDisclosureDiscoveryReceiptV1
        )
        receipt = receipt_type(
            **unsigned_receipt,
            lookup_receipt_payload_hash=receipt_payload_hash,
            lookup_receipt_hmac=receipt_hmac,
            lookup_receipt_ref=receipt_ref,
        )
        target_type = (
            OfficialDisclosureTargetDiscoveryTargetV1
            if is_target_discovery
            else OfficialDisclosureDiscoveryTargetV1
        )
        targets = tuple(
            target_type(
                candidate_ref=_discovery_candidate_ref(
                    _discovery_target_core_projection(
                        core,
                        include_candidate_ref=False,
                    )
                ),
                provider_id=self._provider_id,
                provider_version=self._provider_version,
                provider_kind=OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH,
                **core.model_dump(mode="python"),
                identity_status="UNVERIFIED",
                lookup_query_hash=lookup_query_hash,
                lookup_prompt_hash=prompt_hash,
                lookup_receipt_ref=receipt_ref,
                lookup_receipt_payload_hash=receipt_payload_hash,
                semantic_grants=(),
                simulation=False,
                customer_side_effect_count=0,
            )
            for core in bounded_cores
        )
        result_payload = {
            "contract_version": (
                OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
                if is_target_discovery
                else OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION
            ),
            "provider_id": self._provider_id,
            "provider_version": self._provider_version,
            "provider_kind": OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH,
            "lookup_query_hash": lookup_query_hash,
            "lookup_prompt_hash": prompt_hash,
            "lookup_receipt_ref": receipt_ref,
            "lookup_receipt_payload_hash": receipt_payload_hash,
            "targets": targets,
            "receipt": receipt,
            "simulation": False,
            "customer_side_effect_count": 0,
        }
        result_type = (
            OfficialDisclosureTargetDiscoveryResultV1
            if is_target_discovery
            else OfficialDisclosureDiscoveryResultV1
        )
        return result_type(
            **result_payload,
            result_hash=canonical_sha256(result_payload),
        )

    def verify_receipt(self, receipt: OfficialDisclosureLookupReceiptV1) -> bool:
        try:
            validated = OfficialDisclosureLookupReceiptV1.model_validate_json(
                receipt.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            validated.provider_id != self._provider_id
            or validated.provider_version != self._provider_version
            or validated.receipt_key_id != self._receipt_key_id
            or validated.receipt_key_version != self._receipt_key_version
            or validated.lookup_prompt_hash != OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH
            or validated.simulation
            or validated.customer_side_effect_count != 0
            or validated.cookies_persisted
        ):
            return False
        expected_hash = canonical_sha256(_unsigned_receipt_payload(validated))
        if not hmac.compare_digest(expected_hash, validated.lookup_receipt_payload_hash):
            return False
        return hmac.compare_digest(
            self._sign_receipt_hash(expected_hash),
            validated.lookup_receipt_hmac,
        )

    def verify_discovery_receipt(
        self,
        receipt: OfficialDisclosureDiscoveryReceiptV1,
    ) -> bool:
        try:
            validated = OfficialDisclosureDiscoveryReceiptV1.model_validate_json(
                receipt.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            validated.provider_id != self._provider_id
            or validated.provider_version != self._provider_version
            or validated.receipt_key_id != self._receipt_key_id
            or validated.receipt_key_version != self._receipt_key_version
            or validated.lookup_prompt_hash != OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH
            or validated.provider_kind
            is not OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH
            or validated.identity_status != "UNVERIFIED"
            or validated.semantic_grants
            or validated.simulation
            or validated.customer_side_effect_count != 0
            or validated.cookies_persisted
        ):
            return False
        expected_hash = canonical_sha256(_unsigned_discovery_receipt_payload(validated))
        if not hmac.compare_digest(expected_hash, validated.lookup_receipt_payload_hash):
            return False
        return hmac.compare_digest(
            self._sign_discovery_receipt_hash(expected_hash),
            validated.lookup_receipt_hmac,
        )

    def verify_target_discovery_receipt(
        self,
        receipt: OfficialDisclosureTargetDiscoveryReceiptV1,
    ) -> bool:
        try:
            validated = OfficialDisclosureTargetDiscoveryReceiptV1.model_validate_json(
                receipt.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            validated.provider_id != self._provider_id
            or validated.provider_version != self._provider_version
            or validated.receipt_key_id != self._receipt_key_id
            or validated.receipt_key_version != self._receipt_key_version
            or validated.lookup_prompt_hash != OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH
            or validated.provider_kind
            is not OfficialDisclosureProviderKind.OFFICIAL_DISCLOSURE_SEARCH
            or validated.identity_status != "UNVERIFIED"
            or validated.semantic_grants
            or validated.simulation
            or validated.customer_side_effect_count != 0
            or validated.cookies_persisted
        ):
            return False
        expected_hash = canonical_sha256(_unsigned_discovery_receipt_payload(validated))
        if not hmac.compare_digest(expected_hash, validated.lookup_receipt_payload_hash):
            return False
        return hmac.compare_digest(
            self._sign_discovery_receipt_hash(expected_hash),
            validated.lookup_receipt_hmac,
        )

    @staticmethod
    def _fully_validated_request(
        request: object,
    ) -> OfficialDisclosureLookupRequestV1:
        try:
            if isinstance(request, OfficialDisclosureLookupRequestV1):
                payload: object = dict(request.__dict__)
            elif isinstance(request, Mapping):
                payload = dict(request)
            else:
                raise TypeError
            return OfficialDisclosureLookupRequestV1.model_validate(payload)
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "OFFICIAL_DISCLOSURE_LOOKUP_REQUEST_INVALID",
                "official disclosure lookup request failed boundary validation",
            ) from None

    @staticmethod
    def _fully_validated_discovery_request(
        request: object,
    ) -> OfficialDisclosureDiscoveryRequestV1 | OfficialDisclosureTargetDiscoveryRequestV1:
        try:
            if isinstance(
                request,
                (
                    OfficialDisclosureDiscoveryRequestV1,
                    OfficialDisclosureTargetDiscoveryRequestV1,
                ),
            ):
                payload: object = dict(request.__dict__)
            elif isinstance(request, Mapping):
                payload = dict(request)
            else:
                raise TypeError
            if payload.get("contract_version") == (
                OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION
            ):
                return OfficialDisclosureTargetDiscoveryRequestV1.model_validate(payload)
            return OfficialDisclosureDiscoveryRequestV1.model_validate(payload)
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "OFFICIAL_DISCLOSURE_DISCOVERY_REQUEST_INVALID",
                "official disclosure discovery request failed boundary validation",
            ) from None

    @staticmethod
    def _query_spec(
        *,
        legal_name: str,
        reporting_year: int,
        kind: OfficialDisclosureDocumentKind,
        looked_up_on: date,
    ) -> dict[str, object]:
        date_from = date(reporting_year, 1, 1)
        latest_admitted = date(min(reporting_year + 2, 2100), 12, 31)
        date_to = min(looked_up_on, latest_admitted)
        if date_to < date_from:
            raise input_error(
                "OFFICIAL_DISCLOSURE_REPORT_NOT_YET_SEARCHABLE",
                "reporting year begins after the lookup date",
            )
        params = {
            "searchkey": f"{legal_name} {kind.exact_title(reporting_year)}",
            "sdate": date_from.isoformat(),
            "edate": date_to.isoformat(),
            "isfulltext": "false",
            "sortName": "pubdate",
            "sortType": "desc",
            "pageNum": "1",
            "pageSize": "10",
            "type": "",
        }
        return {
            "method": "GET",
            "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
            "document_kind": kind,
            "params": params,
        }

    def _get_json_once(self, params: object) -> bytes:
        if not isinstance(params, Mapping):
            raise RuntimeError("lookup query params lost their deterministic shape")
        self._client.cookies.clear()
        deadline = monotonic() + self._timeout_seconds
        try:
            with self._client.stream(
                "GET",
                OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
                params=dict(params),
            ) as response:
                return self._read_json_response(response, deadline=deadline)
        except LiveProviderError:
            raise
        except httpx.InvalidURL:
            raise safety_error(
                "OFFICIAL_DISCLOSURE_LOOKUP_URL_INVALID",
                "lookup endpoint failed URL boundary validation",
            ) from None
        except httpx.TimeoutException:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_TIMEOUT",
                "official disclosure lookup timed out",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        except httpx.TransportError:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_TRANSPORT_ERROR",
                "official disclosure lookup transport failed",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        finally:
            self._client.cookies.clear()

    def _read_json_response(self, response: httpx.Response, *, deadline: float) -> bytes:
        status = response.status_code
        if 300 <= status < 400 or response.headers.get("location"):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_LOOKUP_REDIRECT_BLOCKED",
                "official disclosure lookup redirect is forbidden",
            )
        if status in {401, 403} or response.headers.get("www-authenticate"):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_AUTH_REQUIRED",
                "official disclosure lookup requires login or authorization",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
                status_code=status,
            )
        if status == 429:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_RATE_LIMITED",
                "official disclosure lookup was rate limited",
                category=LiveProviderErrorCategory.RATE_LIMIT,
                retryable=True,
                status_code=status,
            )
        if status >= 500:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_UPSTREAM_TRANSIENT",
                "official disclosure lookup returned a transient failure",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
                status_code=status,
            )
        if status != 200:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_UPSTREAM_REJECTED",
                "official disclosure lookup rejected the request",
                category=LiveProviderErrorCategory.UPSTREAM_PERMANENT,
                retryable=False,
                status_code=status,
            )
        if any(
            value.lower() != "identity" for value in response.headers.get_list("content-encoding")
        ):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_LOOKUP_ENCODING_BLOCKED",
                "encoded lookup response is forbidden",
            )
        content_types = response.headers.get_list("content-type")
        if len(content_types) != 1:
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_CONTENT_TYPE_INVALID",
                "lookup response must declare one JSON media type",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        media_type = content_types[0].split(";", 1)[0].strip().lower()
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                announced = int(content_length)
            except ValueError:
                raise LiveProviderError(
                    "OFFICIAL_DISCLOSURE_LOOKUP_CONTENT_LENGTH_INVALID",
                    "lookup content length is invalid",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                ) from None
            if announced < 0 or announced > self._max_response_bytes:
                raise safety_error(
                    "OFFICIAL_DISCLOSURE_LOOKUP_RESPONSE_TOO_LARGE",
                    "lookup response exceeds the byte limit",
                )
        raw = bytearray()
        for chunk in response.iter_bytes():
            if monotonic() >= deadline:
                raise LiveProviderError(
                    "OFFICIAL_DISCLOSURE_LOOKUP_DEADLINE_EXCEEDED",
                    "official disclosure lookup exceeded its wall-clock deadline",
                    category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                    retryable=True,
                )
            raw.extend(chunk)
            if len(raw) > self._max_response_bytes:
                raise safety_error(
                    "OFFICIAL_DISCLOSURE_LOOKUP_RESPONSE_TOO_LARGE",
                    "lookup response exceeds the byte limit",
                )
        raw_bytes = bytes(raw)
        if media_type != "application/json":
            if media_type == "text/html" and _LOGIN_OR_CAPTCHA.search(raw_bytes[:4096]):
                raise safety_error(
                    "OFFICIAL_DISCLOSURE_LOOKUP_LOGIN_OR_CAPTCHA_BLOCKED",
                    "lookup returned a login or captcha page",
                )
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_CONTENT_TYPE_INVALID",
                "lookup response is not JSON",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return raw_bytes

    @staticmethod
    def _parse_announcements(
        raw: bytes,
        *,
        max_announcements: int = 10,
    ) -> tuple[_CninfoAnnouncement, ...]:
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_JSON_INVALID",
                "lookup response is not valid JSON",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from None
        if not isinstance(payload, dict):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                "lookup response root is invalid",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        announcements = payload.get("announcements")
        if announcements is None:
            return ()
        if (
            not isinstance(announcements, list)
            or max_announcements not in {10, 30}
            or len(announcements) > max_announcements
        ):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                "lookup announcements exceed the admitted shape",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        projected: list[_CninfoAnnouncement] = []
        for item in announcements:
            if not isinstance(item, dict):
                raise LiveProviderError(
                    "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                    "lookup announcement is invalid",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                )
            try:
                projected.append(
                    _CninfoAnnouncement(
                        sec_code=item.get("secCode"),
                        sec_name=item.get("secName"),
                        organization_id=item.get("orgId"),
                        announcement_id=item.get("announcementId"),
                        short_title=item.get("shortTitle"),
                        announcement_time_ms=item.get("announcementTime"),
                        adjunct_url=item.get("adjunctUrl"),
                        adjunct_type=item.get("adjunctType"),
                    )
                )
            except (TypeError, ValueError, ValidationError):
                raise LiveProviderError(
                    "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                    "lookup announcement failed strict schema validation",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                ) from None
        return tuple(projected)

    @staticmethod
    def _upstream_total_record_count(
        raw: bytes,
        *,
        returned_announcement_count: int,
    ) -> int:
        try:
            payload = json.loads(raw)
            total = payload["totalRecordNum"]
        except (KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                "lookup total record count is missing",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from None
        if (
            isinstance(total, bool)
            or not isinstance(total, int)
            or not returned_announcement_count <= total <= 1_000_000
        ):
            raise LiveProviderError(
                "OFFICIAL_DISCLOSURE_LOOKUP_SCHEMA_INVALID",
                "lookup total record count is invalid",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return total

    def _to_discovery_target_core(
        self,
        *,
        announcement: _CninfoAnnouncement,
        date_from: date,
        date_to: date,
    ) -> _DiscoveryTargetCore | None:
        try:
            title = self._clean_title(announcement.short_title)
            issuer_name_hint = self._clean_issuer_name_hint(announcement.sec_name)
        except LiveProviderError:
            # A single unsafe title/hint is not retained and cannot poison the
            # rest of the bounded public result page.
            return None
        if self._is_summary_title(title):
            return None
        path_match = _OFFICIAL_PDF_PATH.fullmatch(announcement.adjunct_url)
        if (
            path_match is None
            or path_match.group("announcement_id") != announcement.announcement_id
        ):
            return None
        published_at = datetime.fromtimestamp(
            announcement.announcement_time_ms / 1000,
            tz=UTC,
        )
        # CNInfo timestamps represent China-local disclosure dates as UTC
        # instants.  One-day slack admits that representation while preserving
        # the original instant and the bounded server-requested date range.
        if not (
            date_from.toordinal() - 1 <= published_at.date().toordinal() <= date_to.toordinal()
        ):
            return None
        official_pdf_url = f"{OFFICIAL_DISCLOSURE_PDF_ORIGIN}/{announcement.adjunct_url}"
        if not self._is_exact_official_pdf_url(official_pdf_url):
            return None
        return _DiscoveryTargetCore(
            issuer_name_hint=issuer_name_hint,
            security_code=announcement.sec_code,
            cninfo_organization_id=announcement.organization_id,
            title=title,
            published_at=published_at,
            official_pdf_url=official_pdf_url,
            announcement_id=announcement.announcement_id,
            source_locator_hash=exact_source_locator_hash(official_pdf_url),
        )

    def _to_target_core(
        self,
        *,
        request: OfficialDisclosureLookupRequestV1,
        reporting_year: int,
        document_kind: OfficialDisclosureDocumentKind,
        announcement: _CninfoAnnouncement,
        date_from: date,
        date_to: date,
    ) -> _TargetCore | None:
        title = self._clean_title(announcement.short_title)
        exact_title = document_kind.exact_title(reporting_year)
        # CNInfo `shortTitle` carries a company-name prefix (for example
        # "贵州茅台2025年半年度报告"), so require the canonical kind title as a
        # substring rather than an exact whole-string match, while still
        # rejecting summary titles ("...摘要") explicitly.
        if self._is_summary_title(title) or exact_title not in title:
            return None
        path_match = _OFFICIAL_PDF_PATH.fullmatch(announcement.adjunct_url)
        if (
            path_match is None
            or path_match.group("announcement_id") != announcement.announcement_id
        ):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_PDF_PATH_INVALID",
                "lookup returned a non-canonical official PDF path",
            )
        published_at = datetime.fromtimestamp(
            announcement.announcement_time_ms / 1000,
            tz=UTC,
        )
        if not date_from <= published_at.date() <= date_to:
            raise safety_error(
                "OFFICIAL_DISCLOSURE_PUBLISHED_AT_OUT_OF_RANGE",
                "lookup result crossed the admitted publication window",
            )
        official_pdf_url = f"{OFFICIAL_DISCLOSURE_PDF_ORIGIN}/{announcement.adjunct_url}"
        if not self._is_exact_official_pdf_url(official_pdf_url):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_PDF_URL_INVALID",
                "lookup returned a non-canonical official PDF URL",
            )
        return _TargetCore(
            legal_name=request.legal_name,
            title=title,
            published_at=published_at,
            official_pdf_url=official_pdf_url,
            announcement_id=announcement.announcement_id,
            document_kind=document_kind,
            source_locator_hash=exact_source_locator_hash(official_pdf_url),
        )

    @staticmethod
    def _is_exact_official_pdf_url(value: str) -> bool:
        try:
            parsed = urlsplit(value)
        except ValueError:
            return False
        return bool(
            parsed.scheme == "https"
            and parsed.hostname == "static.cninfo.com.cn"
            and parsed.netloc == "static.cninfo.com.cn"
            and not parsed.query
            and not parsed.fragment
            and "%" not in parsed.path
            and "//" not in parsed.path
            and not any(segment in {".", ".."} for segment in parsed.path.split("/"))
            and _OFFICIAL_PDF_PATH.fullmatch(parsed.path.removeprefix("/"))
        )

    @staticmethod
    def _clean_issuer_name_hint(value: str) -> str:
        cleaned = " ".join(unicodedata.normalize("NFKC", value).split())
        if (
            not cleaned
            or len(cleaned) > 80
            or contains_personal_data(cleaned)
            or "<" in cleaned
            or ">" in cleaned
            or any(unicodedata.category(character).startswith("C") for character in cleaned)
        ):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_ISSUER_HINT_INVALID",
                "lookup issuer hint is invalid or contains personal data",
            )
        return cleaned

    @staticmethod
    def _is_summary_title(title: str) -> bool:
        compact = "".join(title.split())
        return compact.endswith("摘要")

    @staticmethod
    def _clean_title(value: str) -> str:
        cleaned = _ALLOWED_EM_TAG.sub("", value)
        cleaned = html.unescape(cleaned)
        if "<" in cleaned or ">" in cleaned:
            raise safety_error(
                "OFFICIAL_DISCLOSURE_TITLE_MARKUP_INVALID",
                "lookup title contains unsupported markup",
            )
        cleaned = " ".join(unicodedata.normalize("NFKC", cleaned).split())
        if not cleaned or len(cleaned) > 160 or contains_personal_data(cleaned):
            raise safety_error(
                "OFFICIAL_DISCLOSURE_TITLE_INVALID",
                "lookup title is invalid or contains personal data",
            )
        return cleaned

    def _sign_receipt_hash(self, payload_hash: str) -> str:
        return (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-official-disclosure-lookup-v1\0" + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )

    def _sign_discovery_receipt_hash(self, payload_hash: str) -> str:
        return (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-official-disclosure-discovery-v1\0" + payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )

    def _aware_now(self) -> datetime:
        value = self._now()
        if value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("official disclosure lookup clock must be timezone-aware")
        return value.astimezone(UTC)


__all__ = [
    "OFFICIAL_DISCLOSURE_DISCOVERY_CONTRACT_VERSION",
    "OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH",
    "OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_VERSION",
    "OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY",
    "OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_CONTRACT_VERSION",
    "OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH",
    "OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_VERSION",
    "OFFICIAL_DISCLOSURE_LOOKUP_CONTRACT_VERSION",
    "OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT",
    "OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH",
    "OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_VERSION",
    "OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_ID",
    "OFFICIAL_DISCLOSURE_LOOKUP_PROVIDER_VERSION",
    "OfficialDisclosureDiscoveryReceiptV1",
    "OfficialDisclosureDiscoveryRequestV1",
    "OfficialDisclosureDiscoveryResultV1",
    "OfficialDisclosureDiscoveryTargetV1",
    "OfficialDisclosureDocumentKind",
    "OfficialDisclosureLookup",
    "OfficialDisclosureLookupReceiptV1",
    "OfficialDisclosureLookupRequestV1",
    "OfficialDisclosureLookupResultV1",
    "OfficialDisclosureProviderKind",
    "OfficialDisclosureTargetV1",
    "OfficialDisclosureTargetDiscoveryReceiptV1",
    "OfficialDisclosureTargetDiscoveryRequestV1",
    "OfficialDisclosureTargetDiscoveryResultV1",
    "OfficialDisclosureTargetDiscoveryTargetV1",
    "exact_source_locator_hash",
]
