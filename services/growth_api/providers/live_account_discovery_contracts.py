"""Versioned LIVE contracts for account-discovery metadata observations.

This boundary is deliberately separate from ``live-search-contract-v1``.
Evergreen corporate pages often have no trustworthy publication timestamp,
so they may be retained as captured search-metadata hints for later identity
resolution.  They are never buyer signals, verified legal entities, direct
accounts, channels, journeys, or delivery permission.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, StrictInt, field_validator, model_validator

from .contracts import (
    ContentHash,
    DataAuthorizationBasis,
    ExecutionMode,
    Identifier,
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
    OpaqueLocatorReceipt,
    OptionalHint,
    ProviderHmacReceipt,
    _has_corporate_legal_entity_designator,
    _reject_direct_contact_text,
    _reject_identifier_personal_data,
    _reject_query_id_personal_data,
)
from .pii_safety import is_valid_cn_unified_social_credit_code

LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION = "live-account-discovery-contract-v1"
LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE = "Public corporate identity metadata"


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
    """An opaque search-metadata pointer, never a fetched origin document."""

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
    def source_must_be_public_https_origin(cls, value: str) -> str:
        safe = require_safe_source_url(value)
        parsed = urlsplit(value)
        if safe is None or safe != value or parsed.path not in ("", "/") or parsed.query:
            raise ValueError("source_uri must be one canonical public HTTPS origin")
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
