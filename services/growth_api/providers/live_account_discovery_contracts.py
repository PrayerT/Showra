"""Versioned LIVE contracts for account-discovery metadata observations.

This boundary is deliberately separate from ``live-search-contract-v1``.
Evergreen corporate pages often have no trustworthy publication timestamp,
so they may be retained as captured search-metadata hints for later identity
resolution.  They are never buyer signals, verified legal entities, direct
accounts, channels, journeys, or delivery permission.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from typing import Annotated, Literal, Protocol, runtime_checkable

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
    ProviderDescriptor,
    ProviderKind,
    ReasonCode,
    StrictProviderDTO,
    canonical_sha256,
)
from .http_safety import require_safe_source_url
from .live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveSearchCapabilitiesV1,
    LiveSourceAccessMethod,
    LiveSourcePolicyV1,
    OpaqueLocatorReceipt,
    OptionalHint,
    ProviderHmacReceipt,
    _has_corporate_legal_entity_designator,
    _reject_direct_contact_text,
    _reject_identifier_personal_data,
    _reject_query_id_personal_data,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    is_valid_cn_unified_social_credit_code,
)

LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION = "live-account-discovery-contract-v1"
LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE = "Public corporate identity metadata"
LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2 = "live-account-discovery-contract-v2"
LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2 = "live-account-discovery-query-v2"
LIVE_ACCOUNT_DISCOVERY_EXECUTION_VERSION_V2 = "live-account-discovery-execution-v2"
LIVE_ACCOUNT_DISCOVERY_CAPABILITIES_VERSION_V2 = "live-account-discovery-capabilities-v2"

AgentContentHashV2 = Annotated[
    StrictStr,
    Field(pattern=r"^[a-f0-9]{64}$"),
]
AccountDiscoveryQueryTermV2 = Annotated[
    StrictStr,
    Field(min_length=1, max_length=80),
]
AccountDiscoveryRegionV2 = Annotated[
    StrictStr,
    Field(min_length=2, max_length=16, pattern=r"^[A-Z]{2}(?:-[A-Z0-9]{1,8})?$"),
]

_URL_OR_HOST = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)", re.IGNORECASE)
_CREDENTIAL_TOKEN = re.compile(
    r"(?:api[_ -]?key|apikey|authorization\s*:\s*bearer|password|private[_ -]?key|"
    r"access[_ -]?token|secret[_ -]?key)",
    re.IGNORECASE,
)


class LiveAccountDiscoverySourceTypeV2(StrEnum):
    OFFICIAL_REGISTRY = "OFFICIAL_REGISTRY"
    OFFICIAL_WEBSITE = "OFFICIAL_WEBSITE"
    REGULATORY_DISCLOSURE = "REGULATORY_DISCLOSURE"
    PUBLIC_PROCUREMENT = "PUBLIC_PROCUREMENT"
    INDUSTRY_STANDARD = "INDUSTRY_STANDARD"


class LiveAccountDiscoveryCursorStrategyV2(StrEnum):
    FIRST_PAGE_ONLY = "FIRST_PAGE_ONLY"
    FOLLOW_PROVIDER_CURSOR = "FOLLOW_PROVIDER_CURSOR"


def _reject_v2_query_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized or any(
        unicodedata.category(character).startswith("C") for character in normalized
    ):
        raise ValueError("account discovery query text must be non-empty printable text")
    if contains_personal_data(normalized):
        raise ValueError("account discovery query cannot contain personal contact data")
    if _URL_OR_HOST.search(normalized):
        raise ValueError("account discovery query cannot contain a URL")
    if _CREDENTIAL_TOKEN.search(normalized):
        raise ValueError("account discovery query cannot contain credentials")
    if _has_corporate_legal_entity_designator(normalized):
        raise ValueError("account discovery query cannot contain a corporate account seed")
    return normalized


def _reject_v2_query_identifier(value: str) -> str:
    if contains_personal_data_in_identifier(value):
        raise ValueError("account discovery query identifiers cannot contain personal data")
    if _URL_OR_HOST.search(value):
        raise ValueError("account discovery query identifiers cannot contain a URL")
    if _CREDENTIAL_TOKEN.search(value):
        raise ValueError("account discovery query identifiers cannot contain credentials")
    return value


class LiveAccountDiscoveryQueryV2(StrictProviderDTO):
    """One lossless, Agent-owned query variant at the Provider boundary.

    The adapter executes these exact fields.  It cannot accept a company seed,
    source URL, contact detail, credential, or an undeclared prompt extension.
    Agent hashes intentionally retain their unprefixed 64-hex representation;
    ``query_hash`` on the execution envelope is the Provider's prefixed
    canonical hash of this complete DTO.
    """

    contract_version: Literal["live-account-discovery-query-v2"] = (
        LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
    )
    operation_kind: Literal["ACCOUNT_DISCOVERY"] = "ACCOUNT_DISCOVERY"
    query_id: Identifier
    execution_mode: Literal[ExecutionMode.LIVE] = ExecutionMode.LIVE
    scenario_id: Literal[None] = None
    query_plan_ref: Identifier
    query_plan_hash: AgentContentHashV2
    query_plan_artifact_ref: Identifier
    query_plan_artifact_hash: AgentContentHashV2
    variant_id: Identifier
    intent_code: ReasonCode
    product_snapshot_ref: Identifier
    product_snapshot_hash: AgentContentHashV2
    source_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=8)
    product_terms: tuple[AccountDiscoveryQueryTermV2, ...] = Field(min_length=1, max_length=8)
    application_terms: tuple[AccountDiscoveryQueryTermV2, ...] = Field(
        min_length=1,
        max_length=8,
    )
    direct_account_role_terms: tuple[AccountDiscoveryQueryTermV2, ...] = Field(
        min_length=1,
        max_length=8,
    )
    negative_terms: tuple[AccountDiscoveryQueryTermV2, ...] = Field(default=(), max_length=16)
    regions: tuple[AccountDiscoveryRegionV2, ...] = Field(min_length=1, max_length=8)
    language: Literal["zh-CN", "en"]
    source_types: tuple[LiveAccountDiscoverySourceTypeV2, ...] = Field(
        min_length=1,
        max_length=5,
    )
    page_size: StrictInt = Field(ge=1, le=100)
    max_pages: StrictInt = Field(ge=1, le=10)
    max_calls: StrictInt = Field(ge=1, le=20)
    max_cost_micros: StrictInt = Field(ge=1, le=100_000_000)
    cursor_strategy: LiveAccountDiscoveryCursorStrategyV2
    cursor: Identifier | None = None
    evidence_goal_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    stop_condition_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @field_validator(
        "product_terms",
        "application_terms",
        "direct_account_role_terms",
        "negative_terms",
    )
    @classmethod
    def query_terms_are_safe_and_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("account discovery query term groups must contain unique values")
        return tuple(_reject_v2_query_text(value) for value in values)

    @field_validator(
        "query_id",
        "query_plan_ref",
        "query_plan_artifact_ref",
        "variant_id",
        "product_snapshot_ref",
        "source_ids",
        "regions",
        "cursor",
    )
    @classmethod
    def query_identifiers_have_no_personal_data(cls, value: object) -> object:
        values = value if isinstance(value, tuple) else (value,)
        for item in values:
            if isinstance(item, str):
                _reject_v2_query_identifier(item)
        return value

    @model_validator(mode="after")
    def exact_variant_semantics(self) -> LiveAccountDiscoveryQueryV2:
        groups = (
            self.source_ids,
            self.regions,
            self.source_types,
            self.evidence_goal_codes,
            self.stop_condition_codes,
        )
        if any(len(values) != len(set(values)) for values in groups):
            raise ValueError("account discovery query sets must contain unique values")
        if self.cursor_strategy is LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY:
            if self.cursor is not None or self.max_pages != 1 or self.max_calls != 1:
                raise ValueError("FIRST_PAGE_ONLY requires no cursor and one page/call budget")
        elif self.cursor is None and self.max_pages > 1:
            # The first call may begin without a cursor; subsequent calls must
            # be materialized as a new exact request carrying the returned one.
            pass
        return self

    @property
    def geographic_regions(self) -> tuple[str, ...]:
        """Compatibility view used only by shared metadata normalization."""

        return self.regions


class LiveAccountDiscoveryCapabilitiesV2(StrictProviderDTO):
    contract_version: Literal["live-account-discovery-capabilities-v2"] = (
        LIVE_ACCOUNT_DISCOVERY_CAPABILITIES_VERSION_V2
    )
    descriptor: ProviderDescriptor
    source_policies: tuple[LiveSourcePolicyV1, ...] = Field(min_length=1, max_length=8)
    supported_source_types: tuple[LiveAccountDiscoverySourceTypeV2, ...] = Field(
        min_length=1,
        max_length=5,
    )
    supported_languages: tuple[Literal["zh-CN", "en"], ...] = Field(
        min_length=1,
        max_length=2,
    )
    supports_provider_cursor: Literal[False] = False
    max_page_size: StrictInt = Field(ge=1, le=100)
    max_pages_per_execution: Literal[1] = 1
    max_calls_per_execution: Literal[1] = 1
    max_cost_micros_per_execution: StrictInt = Field(ge=1, le=100_000_000)
    allowed_purposes: tuple[Literal["account-discovery-research"], ...] = (
        "account-discovery-research",
    )
    persisted_personal_data: Literal[False] = False
    customer_write_operations: Literal[False] = False
    response_receipt_key_id: Identifier
    response_receipt_key_version: Identifier

    @model_validator(mode="after")
    def read_only_live_capability(self) -> LiveAccountDiscoveryCapabilitiesV2:
        descriptor = self.descriptor
        if (
            descriptor.provider_kind is not ProviderKind.SEARCH
            or descriptor.supported_modes != (ExecutionMode.LIVE,)
            or descriptor.simulation
            or not descriptor.network_access
            or descriptor.customer_side_effects
        ):
            raise ValueError("account discovery V2 requires one read-only LIVE Search provider")
        for values in (
            self.supported_source_types,
            self.supported_languages,
            self.allowed_purposes,
        ):
            if len(values) != len(set(values)):
                raise ValueError("account discovery V2 capability sets must be unique")
        if tuple(policy.source_id for policy in self.source_policies) != tuple(
            dict.fromkeys(policy.source_id for policy in self.source_policies)
        ):
            raise ValueError("account discovery V2 source policies must be unique")
        if any(
            "account-discovery-research" not in policy.allowed_purposes
            or "account-discovery-research" in policy.prohibited_purposes
            for policy in self.source_policies
        ):
            raise ValueError("every V2 source policy must authorize account discovery research")
        return self


class LiveAccountDiscoveryExecutionRequestV2(StrictProviderDTO):
    contract_version: Literal["live-account-discovery-execution-v2"] = (
        LIVE_ACCOUNT_DISCOVERY_EXECUTION_VERSION_V2
    )
    search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    request_nonce: ContentHash
    provider_capabilities_hash: ContentHash
    query_hash: ContentHash
    query: LiveAccountDiscoveryQueryV2

    @model_validator(mode="after")
    def exact_agent_owned_attempt(self) -> LiveAccountDiscoveryExecutionRequestV2:
        _reject_identifier_personal_data(self.search_attempt_ref)
        _reject_identifier_personal_data(self.provider_binding_ref)
        if self.query_hash != canonical_sha256(self.query):
            raise ValueError("account discovery V2 query hash does not match the frozen query")
        return self


class LiveAccountDiscoveryExecutionRequestV1(StrictProviderDTO):
    """Exact operation discriminator for account discovery.

    The nested query remains the frozen V1 research scope so existing Studies
    do not silently change.  A distinct outer contract prevents one
    SearchAttempt from being ambiguously executed as buyer-evidence search or
    evergreen account discovery.
    """

    contract_version: Literal["live-account-discovery-execution-v1"] = (
        "live-account-discovery-execution-v1"
    )
    search_attempt_ref: Identifier
    provider_binding_ref: Identifier
    request_nonce: ContentHash
    provider_capabilities_hash: ContentHash
    query_hash: ContentHash
    query: LiveBuyerEvidenceSearchQueryV1

    @model_validator(mode="after")
    def exact_live_attempt_boundary(self) -> LiveAccountDiscoveryExecutionRequestV1:
        _reject_identifier_personal_data(self.search_attempt_ref)
        _reject_identifier_personal_data(self.provider_binding_ref)
        if self.query_hash != canonical_sha256(self.query):
            raise ValueError("account discovery query hash does not match the frozen query")
        return self


class LiveAccountDiscoverySourceRefV1(StrictProviderDTO):
    """A search-metadata pointer carrying the canonical public source URL.

    The URL is still only an unverified discovery observation.  Persisting it
    makes an independent SourceFetch possible without an opaque side channel;
    no fact is upgraded until that fetch produces its own verified receipt.
    """

    source_ref: Identifier
    source_id: Identifier
    document_id: Identifier
    source_uri: str = Field(min_length=9, max_length=2048)
    source_locator_receipt: OpaqueLocatorReceipt
    authorization_basis: Literal[
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
    ]
    access_method: LiveSourceAccessMethod
    terms_content_hash: ContentHash
    published_at: AwareDatetime | None
    expires_at: AwareDatetime | None
    captured_at: AwareDatetime
    evidence_level: Literal[LiveEvidenceLevel.SEARCH_METADATA_HINT] = (
        LiveEvidenceLevel.SEARCH_METADATA_HINT
    )
    search_metadata_hash: ContentHash

    @field_validator("source_uri")
    @classmethod
    def source_must_be_canonical_public_https_url(cls, value: str) -> str:
        safe = require_safe_source_url(value)
        if safe is None or safe != value:
            raise ValueError("source_uri must be one canonical public HTTPS URL")
        return safe

    @field_validator("source_ref", "source_id", "document_id")
    @classmethod
    def source_identifiers_have_no_personal_data(cls, value: str) -> str:
        return _reject_identifier_personal_data(value)

    @model_validator(mode="after")
    def timestamps_are_observations_not_invented_facts(
        self,
    ) -> LiveAccountDiscoverySourceRefV1:
        if self.published_at is None:
            if self.expires_at is not None:
                raise ValueError("undated account discovery metadata cannot carry expires_at")
        else:
            if self.captured_at < self.published_at:
                raise ValueError("captured_at cannot predate published_at")
            if self.expires_at is not None and self.expires_at <= self.published_at:
                raise ValueError("expires_at must be after published_at")
        return self


class LiveAccountDiscoveryCandidateObservationV1(StrictProviderDTO):
    """One unverified corporate-identity candidate from search metadata.

    A full legal-entity name is mandatory.  A registration number alone is
    insufficient because this path exists specifically to surface named
    corporate candidates from evergreen pages.  The output is permanently
    pinned to ``UNKNOWN`` buyer intent and zero downstream authority.
    """

    candidate_ref: Identifier
    source_id: Identifier
    legal_name_hint: OptionalHint
    jurisdiction_hint: Identifier | None
    registration_identifier_hint: Identifier | None
    official_domain_hint: Literal[None] = None
    notice_identifier: Identifier
    notice_title: Literal["Public corporate identity metadata"] = (
        LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE
    )
    buyer_signal_type_hint: Literal[LiveBuyerSignalType.UNKNOWN] = LiveBuyerSignalType.UNKNOWN
    published_at: AwareDatetime | None
    expires_at: AwareDatetime | None
    sanitized_snippet: Literal[None] = None
    source_refs: tuple[LiveAccountDiscoverySourceRefV1, ...] = Field(
        min_length=1,
        max_length=8,
    )
    simulation: Literal[False] = False

    @field_validator("legal_name_hint")
    @classmethod
    def legal_name_is_complete_corporate_identity(cls, value: str) -> str:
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
    def remains_unverified_account_discovery(
        self,
    ) -> LiveAccountDiscoveryCandidateObservationV1:
        refs = tuple(item.source_ref for item in self.source_refs)
        if len(refs) != len(set(refs)):
            raise ValueError("source_refs must contain unique values")
        if any(item.source_id != self.source_id for item in self.source_refs):
            raise ValueError("candidate source_refs must belong to candidate source_id")
        if any(item.published_at != self.published_at for item in self.source_refs):
            raise ValueError("candidate publication time must match every source_ref")
        if any(item.expires_at != self.expires_at for item in self.source_refs):
            raise ValueError("candidate expiry must match every source_ref")
        if self.published_at is None:
            if self.expires_at is not None:
                raise ValueError("undated account discovery metadata cannot carry expires_at")
        elif self.expires_at is not None and self.expires_at <= self.published_at:
            raise ValueError("expires_at must be after published_at")
        return self


class LiveAccountDiscoveryRejectionReasonCountV1(StrictProviderDTO):
    reason_code: ReasonCode
    count: StrictInt = Field(ge=1, le=10_000)


class LiveAccountDiscoveryResultPageV1(StrictProviderDTO):
    """Signed candidate page with no qualification or delivery authority."""

    contract_version: Literal["live-account-discovery-contract-v1"] = (
        LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
    )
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
    observations: tuple[LiveAccountDiscoveryCandidateObservationV1, ...]
    next_cursor: Identifier | None
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejection_reason_counts: tuple[LiveAccountDiscoveryRejectionReasonCountV1, ...]
    provider_response_hash: ContentHash
    result_set_hash: ContentHash
    provider_receipt_payload_hash: ContentHash
    provider_receipt_hmac: ProviderHmacReceipt

    @model_validator(mode="after")
    def exact_discovery_page(self) -> LiveAccountDiscoveryResultPageV1:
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


class LiveAccountDiscoveryResultPageV2(StrictProviderDTO):
    """Signed, lineage-complete V2 page with permanently unverified observations.

    Source refs retain the safe public source URL for later independently
    admitted SourceFetch.  The discovery result itself remains unverified and
    grants no fetch, qualification, channel, Journey, or delivery authority.
    """

    contract_version: Literal["live-account-discovery-contract-v2"] = (
        LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    )
    query_id: Identifier
    query_plan_ref: Identifier
    query_plan_hash: AgentContentHashV2
    query_plan_artifact_ref: Identifier
    query_plan_artifact_hash: AgentContentHashV2
    variant_id: Identifier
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
    buyer_signal_type: Literal[LiveBuyerSignalType.UNKNOWN] = LiveBuyerSignalType.UNKNOWN
    qualification_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    observations: tuple[LiveAccountDiscoveryCandidateObservationV1, ...]
    next_cursor: Identifier | None
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejection_reason_counts: tuple[LiveAccountDiscoveryRejectionReasonCountV1, ...]
    provider_response_hash: ContentHash
    result_set_hash: ContentHash
    provider_receipt_payload_hash: ContentHash
    provider_receipt_hmac: ProviderHmacReceipt

    @model_validator(mode="after")
    def exact_agent_owned_page(self) -> LiveAccountDiscoveryResultPageV2:
        for value in (
            self.query_id,
            self.query_plan_ref,
            self.query_plan_artifact_ref,
            self.variant_id,
            self.provider_id,
            self.search_attempt_ref,
            self.provider_binding_ref,
            self.response_receipt_key_id,
            self.response_receipt_key_version,
            self.next_cursor or "cursor-none",
        ):
            _reject_identifier_personal_data(value)
        candidate_refs = tuple(item.candidate_ref for item in self.observations)
        if len(candidate_refs) != len(set(candidate_refs)):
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
        if len(reason_codes) != len(set(reason_codes)) or reason_codes != tuple(
            sorted(reason_codes)
        ):
            raise ValueError("rejection reason counts must be unique and sorted")
        if sum(item.count for item in self.rejection_reason_counts) != self.rejected_hit_count:
            raise ValueError("rejection reason counts must sum to rejected_hit_count")
        expected_hash = canonical_sha256(
            {
                "contract_version": self.contract_version,
                "query_id": self.query_id,
                "query_plan_ref": self.query_plan_ref,
                "query_plan_hash": self.query_plan_hash,
                "query_plan_artifact_ref": self.query_plan_artifact_ref,
                "query_plan_artifact_hash": self.query_plan_artifact_hash,
                "variant_id": self.variant_id,
                "provider_id": self.provider_id,
                "execution_mode": self.execution_mode.value,
                "scenario_id": self.scenario_id,
                "buyer_signal_type": self.buyer_signal_type.value,
                "qualification_status": self.qualification_status,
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
            raise ValueError("result_set_hash does not match the V2 result page")
        receipt_projection = self.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        if self.provider_receipt_payload_hash != canonical_sha256(receipt_projection):
            raise ValueError("provider receipt payload hash does not match V2 result page")
        return self


@runtime_checkable
class LiveAccountDiscoveryProviderV1(Protocol):
    def capabilities(self) -> LiveSearchCapabilitiesV1: ...

    def discover_accounts(
        self,
        request: LiveAccountDiscoveryExecutionRequestV1,
    ) -> LiveAccountDiscoveryResultPageV1: ...

    def verify_account_discovery_receipt(
        self,
        page: LiveAccountDiscoveryResultPageV1,
    ) -> bool: ...


@runtime_checkable
class LiveAccountDiscoveryProviderV2(Protocol):
    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2: ...

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2: ...

    def verify_account_discovery_receipt_v2(
        self,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> bool: ...
