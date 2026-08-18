"""Typed proposal contracts for the Agent-led LIVE research front half.

These DTOs carry bounded business semantics needed by a model, while keeping
credentials, personal data, source URLs, VERIFIED grants, and customer-side
actions structurally outside the Agent boundary.  Every proposal still needs
an immutable ``AgentArtifact`` and deterministic application service.
"""

from __future__ import annotations

import hashlib
import json
import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from market_research.research_source_directory import ResearchSourceProposalV1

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
QueryTerm = Annotated[str, Field(min_length=1, max_length=80)]
RegionCode = Annotated[
    str,
    Field(min_length=2, max_length=16, pattern=r"^[A-Z]{2}(?:-[A-Z0-9]{1,8})?$"),
]

_URL_PATTERN = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b")
_PHONE_PATTERN = re.compile(r"(?:\+\d[\d\s()-]{7,}\d|\b\d{2,4}(?:[ -]\d{2,4}){2,}\b)")
_FORBIDDEN_TOKENS = (
    "api_key",
    "apikey",
    "authorization: bearer",
    "password",
    "private_key",
    "verified_",
)
_FREE_TEXT_FIELD_NAMES = frozenset(
    {
        "application_scenario",
        "application_terms",
        "conversion_action",
        "direct_account_role_terms",
        "downstream_industry",
        "exclusion_terms",
        "negative_terms",
        "product_category",
        "product_name",
        "product_terms",
        "recommended_target_account_type",
        "reviewed_application_scenario",
        "reviewed_downstream_industry",
        "reviewed_exclusion_terms",
        "reviewed_value_chain_position",
        "target_account_type",
        "value_chain_position",
        "value_proposition",
        "verified_application_facts",
        "supported_application_inferences",
    }
)
_GRANT_SENSITIVE_FIELD_NAMES = frozenset({"evidence_goal_codes"})


class StrictLiveResearchAgentDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def canonical_live_research_agent_hash(value: BaseModel | dict[str, object]) -> str:
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _reject_unsafe_model_text(value: BaseModel) -> None:
    payload = value.model_dump(mode="json")
    free_text_values: list[str] = []
    grant_sensitive_values: list[str] = []

    def collect_free_text(node: object, *, field_name: str | None = None) -> None:
        if isinstance(node, dict):
            for name, child in node.items():
                collect_free_text(child, field_name=name)
        elif isinstance(node, list):
            for child in node:
                collect_free_text(child, field_name=field_name)
        elif isinstance(node, str) and field_name in _FREE_TEXT_FIELD_NAMES:
            free_text_values.append(node)
        elif isinstance(node, str) and field_name in _GRANT_SENSITIVE_FIELD_NAMES:
            grant_sensitive_values.append(node)

    collect_free_text(payload)
    text = json.dumps(free_text_values, ensure_ascii=False, sort_keys=True)
    lowered = json.dumps(
        (*free_text_values, *grant_sensitive_values),
        ensure_ascii=False,
        sort_keys=True,
    ).lower()
    if _URL_PATTERN.search(text):
        raise ValueError("Agent proposal cannot contain source URLs")
    if _EMAIL_PATTERN.search(text) or _PHONE_PATTERN.search(text):
        raise ValueError("Agent proposal cannot contain personal contact data")
    if any(token in lowered for token in _FORBIDDEN_TOKENS):
        raise ValueError("Agent proposal contains a forbidden grant or credential token")


class LiveResearchAgentLineageV2(StrictLiveResearchAgentDTO):
    organization_id: Reference
    team_run_id: Reference
    work_item_ref: Reference
    mandate_ref: Reference
    mandate_content_hash: ContentHash
    subject_ref: Reference
    subject_content_hash: ContentHash
    prompt_bundle_version: Reference
    model_bundle_version: Reference
    toolset_version: Reference
    policy_bundle_version: Reference


class SafeProductCandidateProjectionV2(StrictLiveResearchAgentDTO):
    """Bounded projection loaded from deterministic Catalog truth services."""

    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    product_name: BoundedText
    product_category: BoundedText
    verified_application_facts: tuple[BoundedText, ...] = Field(default=(), max_length=8)
    supported_application_inferences: tuple[BoundedText, ...] = Field(
        default=(),
        max_length=8,
    )
    approved_claim_refs: tuple[Reference, ...] = Field(default=(), max_length=16)
    evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    readiness_status: Literal["READY"] = "READY"

    @model_validator(mode="after")
    def application_knowledge_is_typed_and_bounded(self) -> SafeProductCandidateProjectionV2:
        verified = self.verified_application_facts
        inferred = self.supported_application_inferences
        if not verified and not inferred:
            raise ValueError("candidate requires verified or supported application knowledge")
        if len(verified) + len(inferred) > 8:
            raise ValueError("candidate application knowledge cannot exceed eight items")
        if len(verified) != len(set(verified)) or len(inferred) != len(set(inferred)):
            raise ValueError("candidate application knowledge must be unique within each type")
        if set(verified).intersection(inferred):
            raise ValueError("verified facts and supported inferences must not overlap")
        return self


class LiveHypothesisProposalV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.live-hypothesis-proposal.v2"] = (
        "showra.growth.live-hypothesis-proposal.v2"
    )
    lineage: LiveResearchAgentLineageV2
    proposal_ref: Reference
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash
    application_scenario: BoundedText
    downstream_industry: BoundedText
    target_account_type: BoundedText
    geographic_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    value_chain_position: BoundedText
    value_proposition: BoundedText
    conversion_action: BoundedText
    supporting_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=16)
    assumption_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    risk_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    exclusion_terms: tuple[QueryTerm, ...] = Field(default=(), max_length=16)
    requires_application_service: Literal[True] = True
    domain_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def safe_unique_proposal(self) -> LiveHypothesisProposalV2:
        if len(self.geographic_regions) != len(set(self.geographic_regions)):
            raise ValueError("hypothesis regions must be unique")
        _reject_unsafe_model_text(self)
        return self


class DirectAccountGateV2(StrEnum):
    """Deprecated qualification-shaped enum retained only for payload migration."""

    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class MarketResearchFitV2(StrEnum):
    """Plausibility of a research direction, never an account qualification."""

    PROCEED = "PROCEED"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


class MarketResearchSemanticDecisionV2(StrictLiveResearchAgentDTO):
    """Transient model-owned semantics for a market-research review.

    Mechanical lineage, refs, hashes, policy codes, and zero-side-effect
    counters deliberately stay outside this model output.  The TeamRun
    workflow hydrates the durable ``MarketResearchReviewV2`` from its frozen
    input after applying the deterministic policy ceiling.
    """

    research_fit: MarketResearchFitV2


class MarketResearchReviewV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.market-research-review.v2"] = (
        "showra.growth.market-research-review.v2"
    )
    lineage: LiveResearchAgentLineageV2
    hypothesis_proposal_ref: Reference
    hypothesis_proposal_hash: ContentHash
    research_fit: MarketResearchFitV2
    reviewed_application_scenario: BoundedText
    reviewed_downstream_industry: BoundedText
    recommended_target_account_type: BoundedText
    reviewed_value_chain_position: BoundedText
    reviewed_exclusion_terms: tuple[QueryTerm, ...] = Field(default=(), max_length=16)
    evidence_refs: tuple[Reference, ...] = Field(default=(), max_length=16)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    requires_application_service: Literal[True] = True
    domain_write_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    direct_account_qualification_grant_count: Literal[0] = 0

    @model_validator(mode="after")
    def research_fit_is_not_account_qualification(self) -> MarketResearchReviewV2:
        if len(self.reviewed_exclusion_terms) != len(set(self.reviewed_exclusion_terms)):
            raise ValueError("market-review exclusion terms must be unique")
        _reject_unsafe_model_text(self)
        return self


class GrowthLeadDecisionV2(StrEnum):
    SELECT = "SELECT"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


class GrowthLeadSelectionV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.growth-lead-selection.v2"] = (
        "showra.growth.growth-lead-selection.v2"
    )
    lineage: LiveResearchAgentLineageV2
    decision: GrowthLeadDecisionV2
    selected_hypothesis_proposal_ref: Reference | None = None
    selected_hypothesis_proposal_hash: ContentHash | None = None
    source_artifact_refs: tuple[Reference, ...] = Field(min_length=2, max_length=8)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    requires_application_service: Literal[True] = True
    hypothesis_write_count: Literal[0] = 0
    budget_mutation_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    direct_account_qualification_grant_count: Literal[0] = 0

    @model_validator(mode="after")
    def selected_ref_matches_decision(self) -> GrowthLeadSelectionV2:
        selected = self.selected_hypothesis_proposal_ref is not None
        if selected != (self.selected_hypothesis_proposal_hash is not None):
            raise ValueError("selected hypothesis ref and hash must appear together")
        if (self.decision == GrowthLeadDecisionV2.SELECT) != selected:
            raise ValueError("only SELECT may carry one selected hypothesis")
        _reject_unsafe_model_text(self)
        return self


class AccountDiscoverySourceTypeV2(StrEnum):
    OFFICIAL_REGISTRY = "OFFICIAL_REGISTRY"
    OFFICIAL_WEBSITE = "OFFICIAL_WEBSITE"
    REGULATORY_DISCLOSURE = "REGULATORY_DISCLOSURE"
    PUBLIC_PROCUREMENT = "PUBLIC_PROCUREMENT"
    INDUSTRY_STANDARD = "INDUSTRY_STANDARD"


class AccountResearchStrategyV2(StrEnum):
    """Model-owned choice of one already approved read-only search policy."""

    OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT = "OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT"
    APPROVED_BOUNDED_DISCOVERY = "APPROVED_BOUNDED_DISCOVERY"


class AccountResearchSemanticDecisionV2(StrictLiveResearchAgentDTO):
    """Transient AccountResearcher output with no mechanical query-plan fields."""

    research_strategy: AccountResearchStrategyV2
    source_proposals: tuple[ResearchSourceProposalV1, ...] = Field(default=(), max_length=8)
    selected_source_ids: tuple[Reference, ...] = Field(default=(), max_length=8)


class AccountDiscoveryQueryVariantV2(StrictLiveResearchAgentDTO):
    variant_id: Reference
    intent_code: ReasonCode
    product_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    application_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    direct_account_role_terms: tuple[QueryTerm, ...] = Field(min_length=1, max_length=8)
    negative_terms: tuple[QueryTerm, ...] = Field(default=(), max_length=16)
    regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    language: Literal["zh-CN", "en"]
    source_types: tuple[AccountDiscoverySourceTypeV2, ...] = Field(
        min_length=1,
        max_length=5,
    )
    source_ids: tuple[Reference, ...] = Field(default=(), max_length=8)
    max_pages: int = Field(ge=1, le=10)
    max_calls: int = Field(ge=1, le=20)
    # Public official disclosure endpoints have no per-request monetary
    # charge.  Zero is therefore a real frozen Provider ceiling, not an
    # unbounded sentinel.  Paid adapters must still reject a zero ceiling.
    max_cost_micros: int = Field(ge=0, le=100_000_000)
    cursor_strategy: Literal["FIRST_PAGE_ONLY", "FOLLOW_PROVIDER_CURSOR"]
    evidence_goal_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    stop_condition_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def unique_terms_and_safe_text(self) -> AccountDiscoveryQueryVariantV2:
        groups = (
            self.product_terms,
            self.application_terms,
            self.direct_account_role_terms,
            self.negative_terms,
            self.regions,
            self.source_types,
        )
        if any(len(group) != len(set(group)) for group in groups):
            raise ValueError("query variant terms, regions, and source types must be unique")
        _reject_unsafe_model_text(self)
        return self


class AccountDiscoveryQueryPlanV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.account-discovery-query-plan.v2"] = (
        "showra.growth.account-discovery-query-plan.v2"
    )
    lineage: LiveResearchAgentLineageV2
    plan_ref: Reference
    selected_hypothesis_ref: Reference
    selected_hypothesis_hash: ContentHash
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    allowed_regions: tuple[RegionCode, ...] = Field(min_length=1, max_length=8)
    allowed_account_types: tuple[BoundedText, ...] = Field(min_length=1, max_length=8)
    variants: tuple[AccountDiscoveryQueryVariantV2, ...] = Field(
        min_length=1,
        max_length=8,
    )
    total_max_pages: int = Field(ge=1, le=80)
    total_max_calls: int = Field(ge=1, le=64)
    total_max_cost_micros: int = Field(ge=0, le=200_000_000)
    deduplication_key_version: Reference
    expected_unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    source_proposals: tuple[ResearchSourceProposalV1, ...] = Field(default=(), max_length=8)
    requires_application_service: Literal[True] = True
    customer_side_effects: Literal[False] = False
    provider_send_count: Literal[0] = 0
    domain_write_count: Literal[0] = 0

    @model_validator(mode="after")
    def variants_stay_inside_frozen_plan(self) -> AccountDiscoveryQueryPlanV2:
        variant_ids = tuple(variant.variant_id for variant in self.variants)
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("query plan variant ids must be unique")
        proposal_ids = tuple(
            proposal.proposed_source_id for proposal in self.source_proposals
        )
        if len(proposal_ids) != len(set(proposal_ids)):
            raise ValueError("source proposal ids must be unique")
        allowed_regions = set(self.allowed_regions)
        if any(not set(variant.regions).issubset(allowed_regions) for variant in self.variants):
            raise ValueError("query variant regions must stay within the plan")
        if self.total_max_pages != sum(variant.max_pages for variant in self.variants):
            raise ValueError("query plan page budget does not reconcile")
        if self.total_max_calls != sum(variant.max_calls for variant in self.variants):
            raise ValueError("query plan call budget does not reconcile")
        if self.total_max_cost_micros != sum(variant.max_cost_micros for variant in self.variants):
            raise ValueError("query plan cost budget does not reconcile")
        _reject_unsafe_model_text(self)
        return self


class QueryPlanRiskDecisionV2(StrEnum):
    ALLOW = "ALLOW"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


class QueryPlanRiskSemanticDecisionV2(StrictLiveResearchAgentDTO):
    """The model-owned part of a query-plan risk review.

    Query-plan refs, hashes, variant ids, and deterministic reason codes are
    server-owned mechanical fields.  Keeping them out of the model schema
    prevents a copied identifier from being shortened or otherwise changed.
    """

    decision: QueryPlanRiskDecisionV2


class QueryPlanRiskReviewV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.query-plan-risk-review.v2"] = (
        "showra.growth.query-plan-risk-review.v2"
    )
    lineage: LiveResearchAgentLineageV2
    query_plan_ref: Reference
    query_plan_hash: ContentHash
    decision: QueryPlanRiskDecisionV2
    reviewed_variant_ids: tuple[Reference, ...] = Field(min_length=1, max_length=8)
    blocked_variant_ids: tuple[Reference, ...] = Field(default=(), max_length=8)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    requires_application_service: Literal[True] = True
    policy_override_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def blocked_variants_match_decision(self) -> QueryPlanRiskReviewV2:
        if len(self.reviewed_variant_ids) != len(set(self.reviewed_variant_ids)):
            raise ValueError("reviewed variants must be unique")
        if len(self.blocked_variant_ids) != len(set(self.blocked_variant_ids)):
            raise ValueError("blocked variants must be unique")
        if not set(self.blocked_variant_ids).issubset(self.reviewed_variant_ids):
            raise ValueError("blocked variants must be part of the reviewed set")
        if self.decision == QueryPlanRiskDecisionV2.ALLOW and self.blocked_variant_ids:
            raise ValueError("ALLOW cannot contain blocked variants")
        _reject_unsafe_model_text(self)
        return self


class RoundStrategyActionV2(StrEnum):
    ITERATE = "ITERATE"
    STOP = "STOP"
    INCONCLUSIVE = "INCONCLUSIVE"


class RoundStrategySemanticDecisionV2(StrictLiveResearchAgentDTO):
    """Transient ExperimentManager output with no mechanical strategy fields."""

    action: RoundStrategyActionV2


class RoundMetricsProjectionV2(StrictLiveResearchAgentDTO):
    metrics_ref: Reference
    metrics_hash: ContentHash
    round_number: int = Field(ge=1, le=100)
    raw_candidate_count: int = Field(ge=0, le=100_000)
    accepted_candidate_count: int = Field(ge=0, le=100_000)
    new_candidate_count: int = Field(ge=0, le=100_000)
    duplicate_candidate_count: int = Field(ge=0, le=100_000)
    verifier_terminal_count: int = Field(ge=0, le=100_000)
    verified_direct_account_count: int = Field(ge=0, le=100_000)
    active_buyer_signal_count: int = Field(ge=0, le=100_000)
    charged_cost_micros: int = Field(ge=0, le=1_000_000_000_000)
    provider_has_more: bool
    unresolved_gap_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def counts_reconcile(self) -> RoundMetricsProjectionV2:
        if self.accepted_candidate_count > self.raw_candidate_count:
            raise ValueError("accepted candidates cannot exceed raw candidates")
        if (
            self.new_candidate_count + self.duplicate_candidate_count
            > self.accepted_candidate_count
        ):
            raise ValueError("new plus duplicate candidates cannot exceed accepted candidates")
        if self.verified_direct_account_count > self.verifier_terminal_count:
            raise ValueError("verified accounts cannot exceed terminal verifier work")
        if self.active_buyer_signal_count > self.verified_direct_account_count:
            raise ValueError("active buyer signals cannot exceed verified direct accounts")
        return self


class RoundStrategyProposalV2(StrictLiveResearchAgentDTO):
    schema_version: Literal["showra.growth.round-strategy-proposal.v2"] = (
        "showra.growth.round-strategy-proposal.v2"
    )
    lineage: LiveResearchAgentLineageV2
    action: RoundStrategyActionV2
    metrics_ref: Reference
    metrics_hash: ContentHash
    source_artifact_refs: tuple[Reference, ...] = Field(min_length=2, max_length=16)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    next_query_plan_ref: Reference | None = None
    next_query_plan_hash: ContentHash | None = None
    next_scheduled_window_ref: Reference | None = None
    requires_application_service: Literal[True] = True
    strategy_write_count: Literal[0] = 0
    budget_mutation_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def next_plan_matches_action(self) -> RoundStrategyProposalV2:
        next_values = (
            self.next_query_plan_ref,
            self.next_query_plan_hash,
            self.next_scheduled_window_ref,
        )
        if self.action == RoundStrategyActionV2.ITERATE:
            if any(value is None for value in next_values):
                raise ValueError("ITERATE requires the next query plan and schedule")
        elif any(value is not None for value in next_values):
            raise ValueError("terminal round strategy cannot carry a next plan")
        _reject_unsafe_model_text(self)
        return self


__all__ = [
    "AccountDiscoveryQueryPlanV2",
    "AccountDiscoveryQueryVariantV2",
    "AccountDiscoverySourceTypeV2",
    "AccountResearchSemanticDecisionV2",
    "AccountResearchStrategyV2",
    "DirectAccountGateV2",
    "GrowthLeadDecisionV2",
    "GrowthLeadSelectionV2",
    "LiveHypothesisProposalV2",
    "LiveResearchAgentLineageV2",
    "MarketResearchFitV2",
    "MarketResearchSemanticDecisionV2",
    "MarketResearchReviewV2",
    "QueryPlanRiskDecisionV2",
    "QueryPlanRiskReviewV2",
    "QueryPlanRiskSemanticDecisionV2",
    "RoundMetricsProjectionV2",
    "RoundStrategyActionV2",
    "RoundStrategySemanticDecisionV2",
    "RoundStrategyProposalV2",
    "SafeProductCandidateProjectionV2",
    "canonical_live_research_agent_hash",
]
