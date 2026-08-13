"""Strict contracts for one proposal-only LIVE landing-content research call.

The model-owned decision is intentionally tiny: it may select only claim
ordinals and three allowlisted presentation semantics.  Catalog, Journey,
qualification, Claim, evidence, and lineage identifiers stay in the frozen
input and are copied into the durable proposal only by deterministic code.
"""

from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .live_research_agent_contracts import LiveResearchAgentLineageV2

Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReasonCode = Annotated[
    str,
    Field(min_length=1, max_length=120, pattern=r"^[A-Z][A-Z0-9_]*$"),
]
BoundedText = Annotated[str, Field(min_length=1, max_length=240)]
ClaimText = Annotated[str, Field(min_length=1, max_length=500)]
RegionCode = Annotated[
    str,
    Field(min_length=2, max_length=16, pattern=r"^[A-Z]{2}(?:-[A-Z0-9]{1,8})?$"),
]
ClaimOrdinal = Annotated[int, Field(ge=1, le=4)]

_URL_PATTERN = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b")
_PHONE_PATTERN = re.compile(r"(?:\+\d[\d\s()-]{7,}\d|\b\d{2,4}(?:[ -]\d{2,4}){2,}\b)")
_FORBIDDEN_TEXT_TOKENS = (
    "api_key",
    "apikey",
    "authorization: bearer",
    "password",
    "private_key",
)
_NON_VERIFIED_MARKER_PATTERN = re.compile(
    r"(?:\b(?:UNKNOWN|HYPOTHESIS|SUPPORTED_INFERENCE)\b|未知|假设|推断)",
    re.IGNORECASE,
)


class StrictLivePageContentDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def canonical_live_page_content_hash(value: BaseModel | dict[str, object]) -> str:
    """Return a stable unprefixed SHA-256 digest for one strict DTO."""

    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _assert_unique(values: tuple[object, ...], *, field_name: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must be unique")


def _reject_unsafe_research_text(values: tuple[str, ...]) -> None:
    text = json.dumps(values, ensure_ascii=False, sort_keys=True)
    lowered = text.casefold()
    if _URL_PATTERN.search(text):
        raise ValueError("content research input cannot contain URLs")
    if _EMAIL_PATTERN.search(text) or _PHONE_PATTERN.search(text):
        raise ValueError("content research input cannot contain contact data")
    if any(token in lowered for token in _FORBIDDEN_TEXT_TOKENS):
        raise ValueError("content research input cannot contain credentials")


def _reject_non_verified_markers(values: tuple[str, ...], *, field_name: str) -> None:
    if any(_NON_VERIFIED_MARKER_PATTERN.search(value) for value in values):
        raise ValueError(f"{field_name} cannot contain UNKNOWN or HYPOTHESIS knowledge")


class PageEmphasisV1(StrEnum):
    APPLICATION_FIT = "APPLICATION_FIT"
    DFM_REVIEW = "DFM_REVIEW"
    EVIDENCE_TRACEABILITY = "EVIDENCE_TRACEABILITY"


class LandingCTAIntentV1(StrEnum):
    TECHNICAL_REQUIREMENTS = "TECHNICAL_REQUIREMENTS"
    DRAWING_REVIEW = "DRAWING_REVIEW"
    SAMPLE_REQUEST = "SAMPLE_REQUEST"


class LandingCTACapabilityCodeV1(StrEnum):
    TECHNICAL_REQUIREMENTS_INTAKE = "TECHNICAL_REQUIREMENTS_INTAKE"
    DRAWING_REVIEW_SUPPORTED = "DRAWING_REVIEW_SUPPORTED"
    SAMPLE_REQUEST_SUPPORTED = "SAMPLE_REQUEST_SUPPORTED"


CTA_CAPABILITY_BY_INTENT_V1 = MappingProxyType(
    {
        LandingCTAIntentV1.TECHNICAL_REQUIREMENTS: (
            LandingCTACapabilityCodeV1.TECHNICAL_REQUIREMENTS_INTAKE
        ),
        LandingCTAIntentV1.DRAWING_REVIEW: (LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED),
        LandingCTAIntentV1.SAMPLE_REQUEST: (LandingCTACapabilityCodeV1.SAMPLE_REQUEST_SUPPORTED),
    }
)


class ProductCapacityStatusV1(StrEnum):
    VERIFIED_AVAILABLE = "VERIFIED_AVAILABLE"
    VERIFIED_CONSTRAINED = "VERIFIED_CONSTRAINED"
    UNKNOWN = "UNKNOWN"


class UnknownDisclosureV1(StrEnum):
    EXPLICIT_BEFORE_CTA = "EXPLICIT_BEFORE_CTA"
    EXPLICIT_IN_FIT_SECTION = "EXPLICIT_IN_FIT_SECTION"
    EXPLICIT_BOTH = "EXPLICIT_BOTH"


class ApprovedLandingClaimProjectionV1(StrictLivePageContentDTO):
    """One deterministic OUTBOUND Claim card exposed to the model by ordinal."""

    ordinal: ClaimOrdinal
    claim_ref: Reference
    claim_content_hash: ContentHash
    text: ClaimText
    evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def safe_evidence_bound_claim(self) -> ApprovedLandingClaimProjectionV1:
        _assert_unique(self.evidence_refs, field_name="claim evidence refs")
        _reject_unsafe_research_text((self.text,))
        return self


class ContentResearchInputV1(StrictLivePageContentDTO):
    """Frozen, page-safe truth projection for one qualified Journey.

    This DTO may contain bounded public corporate and Catalog text because the
    model must compare the verified application context with approved Claims.
    It deliberately excludes URLs, contact data, source excerpts, credentials,
    arbitrary documents, and any channel or delivery state.
    """

    schema_version: Literal["showra.growth.content-research-input.v1"] = (
        "showra.growth.content-research-input.v1"
    )
    lineage: LiveResearchAgentLineageV2
    journey_ref: Reference
    journey_version: int = Field(ge=1)
    journey_content_hash: ContentHash
    qualification_snapshot_ref: Reference
    qualification_snapshot_hash: ContentHash
    recipient_legal_name: BoundedText
    recipient_account_type: BoundedText
    recipient_region: RegionCode
    verified_account_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    supported_account_inferences: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    account_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    product_name: BoundedText
    product_category: BoundedText
    verified_product_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    supported_product_inferences: tuple[BoundedText, ...] = Field(
        default=(),
        max_length=8,
    )
    technical_constraint_facts: tuple[BoundedText, ...] = Field(
        default=(),
        max_length=8,
    )
    commercial_constraint_codes: tuple[ReasonCode, ...] = Field(
        default=(),
        max_length=8,
    )
    capacity_status: ProductCapacityStatusV1
    certification_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    verified_application_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    supported_application_inferences: tuple[BoundedText, ...] = Field(
        default=(),
        max_length=8,
    )
    approved_claims: tuple[ApprovedLandingClaimProjectionV1, ...] = Field(
        min_length=1,
        max_length=4,
    )
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    risk_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    allowed_page_emphases: tuple[PageEmphasisV1, ...] = Field(min_length=1, max_length=3)
    allowed_cta_intents: tuple[LandingCTAIntentV1, ...] = Field(min_length=1, max_length=3)
    allowed_cta_capability_codes: tuple[LandingCTACapabilityCodeV1, ...] = Field(
        min_length=1,
        max_length=8,
    )
    allowed_unknown_disclosures: tuple[UnknownDisclosureV1, ...] = Field(
        min_length=1,
        max_length=3,
    )

    @model_validator(mode="after")
    def frozen_truth_is_bounded_and_canonical(self) -> ContentResearchInputV1:
        groups: tuple[tuple[object, ...], ...] = (
            self.verified_account_facts,
            self.supported_account_inferences,
            self.account_evidence_refs,
            self.verified_product_facts,
            self.supported_product_inferences,
            self.technical_constraint_facts,
            self.commercial_constraint_codes,
            self.certification_facts,
            self.verified_application_facts,
            self.supported_application_inferences,
            self.unknown_codes,
            self.risk_codes,
            self.allowed_page_emphases,
            self.allowed_cta_intents,
            self.allowed_cta_capability_codes,
            self.allowed_unknown_disclosures,
        )
        for index, values in enumerate(groups):
            _assert_unique(values, field_name=f"content research group {index}")
        if set(self.verified_account_facts).intersection(self.supported_account_inferences):
            raise ValueError("verified and inferred account knowledge must not overlap")
        if set(self.verified_application_facts).intersection(self.supported_application_inferences):
            raise ValueError("verified and inferred application knowledge must not overlap")
        if set(self.verified_product_facts).intersection(self.supported_product_inferences):
            raise ValueError("verified and inferred product knowledge must not overlap")
        if not self.verified_application_facts and not self.supported_application_inferences:
            raise ValueError("content research requires bounded application knowledge")

        expected_capabilities = tuple(
            CTA_CAPABILITY_BY_INTENT_V1[intent] for intent in self.allowed_cta_intents
        )
        if set(expected_capabilities) != set(self.allowed_cta_capability_codes):
            raise ValueError("allowed CTA intents and capability codes must correspond exactly")

        _reject_non_verified_markers(
            self.verified_account_facts,
            field_name="verified account facts",
        )
        _reject_non_verified_markers(
            self.verified_product_facts,
            field_name="verified product facts",
        )
        _reject_non_verified_markers(
            self.technical_constraint_facts,
            field_name="technical constraint facts",
        )
        _reject_non_verified_markers(
            self.certification_facts,
            field_name="certification facts",
        )
        _reject_non_verified_markers(
            self.verified_application_facts,
            field_name="verified application facts",
        )

        expected_ordinals = tuple(range(1, len(self.approved_claims) + 1))
        actual_ordinals = tuple(item.ordinal for item in self.approved_claims)
        if actual_ordinals != expected_ordinals:
            raise ValueError("approved Claim ordinals must be contiguous and start at one")
        _assert_unique(
            tuple(item.claim_ref for item in self.approved_claims),
            field_name="approved Claim refs",
        )
        _assert_unique(
            tuple(item.claim_content_hash for item in self.approved_claims),
            field_name="approved Claim hashes",
        )
        combined_evidence = tuple(
            dict.fromkeys(
                (
                    *self.account_evidence_refs,
                    *(ref for claim in self.approved_claims for ref in claim.evidence_refs),
                )
            )
        )
        if len(combined_evidence) > 16:
            raise ValueError("content research evidence exceeds the controlled page budget")

        _reject_unsafe_research_text(
            (
                self.recipient_legal_name,
                self.recipient_account_type,
                *self.verified_account_facts,
                *self.supported_account_inferences,
                self.product_name,
                self.product_category,
                *self.verified_product_facts,
                *self.supported_product_inferences,
                *self.technical_constraint_facts,
                *self.certification_facts,
                *self.verified_application_facts,
                *self.supported_application_inferences,
            )
        )
        return self


class LandingSemanticDecisionV1(StrictLivePageContentDTO):
    """The entire model-owned output surface; no free text or identifiers."""

    selected_claim_ordinals: tuple[ClaimOrdinal, ...] = Field(min_length=1, max_length=4)
    page_emphasis: PageEmphasisV1
    cta_intent: LandingCTAIntentV1
    unknown_disclosure: UnknownDisclosureV1

    @model_validator(mode="after")
    def selected_claims_are_canonical(self) -> LandingSemanticDecisionV1:
        if tuple(sorted(set(self.selected_claim_ordinals))) != self.selected_claim_ordinals:
            raise ValueError("selected Claim ordinals must be unique and strictly increasing")
        return self


class LandingSemanticProposalV1(StrictLivePageContentDTO):
    """Durable proposal hydrated only from frozen truth and bounded semantics."""

    schema_version: Literal["showra.growth.landing-semantic-proposal.v1"] = (
        "showra.growth.landing-semantic-proposal.v1"
    )
    lineage: LiveResearchAgentLineageV2
    proposal_ref: Reference
    content_research_input_hash: ContentHash
    journey_ref: Reference
    journey_version: int = Field(ge=1)
    journey_content_hash: ContentHash
    qualification_snapshot_ref: Reference
    qualification_snapshot_hash: ContentHash
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    selected_claim_refs: tuple[Reference, ...] = Field(min_length=1, max_length=4)
    selected_claim_content_hashes: tuple[ContentHash, ...] = Field(min_length=1, max_length=4)
    selected_claim_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    account_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    page_emphasis: PageEmphasisV1
    cta_intent: LandingCTAIntentV1
    selected_cta_capability_code: LandingCTACapabilityCodeV1
    unknown_disclosure: UnknownDisclosureV1
    capacity_status: ProductCapacityStatusV1
    commercial_constraint_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    risk_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    requires_application_service: Literal[True] = True
    domain_write_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def durable_proposal_is_canonical(self) -> LandingSemanticProposalV1:
        if len(self.selected_claim_refs) != len(self.selected_claim_content_hashes):
            raise ValueError("selected Claim refs and hashes must align")
        groups: tuple[tuple[object, ...], ...] = (
            self.selected_claim_refs,
            self.selected_claim_content_hashes,
            self.selected_claim_evidence_refs,
            self.account_evidence_refs,
            self.commercial_constraint_codes,
            self.unknown_codes,
            self.risk_codes,
        )
        for index, values in enumerate(groups):
            _assert_unique(values, field_name=f"landing proposal group {index}")
        if self.selected_cta_capability_code != CTA_CAPABILITY_BY_INTENT_V1[self.cta_intent]:
            raise ValueError("selected CTA capability must match the selected CTA intent")
        if len(set(self.selected_claim_evidence_refs).union(self.account_evidence_refs)) > 16:
            raise ValueError("landing proposal evidence exceeds the controlled page budget")
        return self


__all__ = [
    "ApprovedLandingClaimProjectionV1",
    "CTA_CAPABILITY_BY_INTENT_V1",
    "ContentResearchInputV1",
    "LandingCTACapabilityCodeV1",
    "LandingCTAIntentV1",
    "LandingSemanticDecisionV1",
    "LandingSemanticProposalV1",
    "PageEmphasisV1",
    "ProductCapacityStatusV1",
    "UnknownDisclosureV1",
    "canonical_live_page_content_hash",
]
