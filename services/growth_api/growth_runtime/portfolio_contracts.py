"""Small, versioned DTOs for the Slice 2 portfolio TeamRun.

Application-owned Temporal inputs contain only immutable identifiers, refs,
hashes, versions, reason codes, and bounded counters. Product documents,
images, ORM objects, credentials, and provider payloads are deliberately not
representable here.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .portfolio_names import (
    GROWTH_LEAD_OUTPUT_SCHEMA_V1,
    MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
    PORTFOLIO_ARTIFACT_REF_SCHEMA_V1,
    PORTFOLIO_ARTIFACT_WRITE_SCHEMA_V1,
    PORTFOLIO_RUN_ADMISSION_SCHEMA_V1,
    PORTFOLIO_RUN_INPUT_SCHEMA_V1,
    PORTFOLIO_RUN_RESULT_SCHEMA_V1,
    PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
    RISK_REVIEW_OUTPUT_SCHEMA_V1,
)

Reference = Annotated[
    str,
    Field(
        min_length=1,
        max_length=160,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
        description=(
            "内部资源引用标识符，例如 product-snapshot:sintered-pm-gear:v1。"
            "必须从输入 JSON 中逐字原样复制现有的引用值，禁止改写、翻译、"
            "添加空格或发明新值；引用未出现在输入中时留空字符串。"
        ),
    ),
]
ContentHash = Annotated[
    str,
    Field(
        pattern=r"^[a-f0-9]{64}$",
        description=(
            "64 位小写十六进制内容指纹（SHA-256）。必须从输入 JSON 中逐字原样"
            "复制现有的哈希值，禁止计算、缩写或发明；输入中不存在时使用"
            "64 个连续的小写字母 f。"
        ),
    ),
]
ReasonCode = Annotated[
    str,
    Field(
        min_length=1,
        max_length=80,
        pattern=r"^[A-Z][A-Z0-9_]*$",
        description=(
            "全大写下划线分隔的原因代码，例如 READY_PRODUCT_CANDIDATE。"
            "只能从输入中已有的代码或提示给定的候选代码中选择，禁止发明新代码。"
        ),
    ),
]


class StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class PortfolioAgentRole(StrEnum):
    PORTFOLIO_STRATEGIST = "PORTFOLIO_STRATEGIST"
    MARKET_RESEARCHER = "MARKET_RESEARCHER"
    RISK_REVIEWER = "RISK_REVIEWER"
    GROWTH_LEAD = "GROWTH_LEAD"


PORTFOLIO_AGENT_ORDER = (
    PortfolioAgentRole.PORTFOLIO_STRATEGIST,
    PortfolioAgentRole.MARKET_RESEARCHER,
    PortfolioAgentRole.RISK_REVIEWER,
    PortfolioAgentRole.GROWTH_LEAD,
)


class PortfolioArtifactType(StrEnum):
    HYPOTHESIS_PROPOSAL = "HYPOTHESIS_PROPOSAL"
    MARKET_RESEARCH = "MARKET_RESEARCH"
    RISK_REVIEW = "RISK_REVIEW"
    NEXT_ACTION_PROPOSAL = "NEXT_ACTION_PROPOSAL"


class DirectCustomerGate(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class RiskDecision(StrEnum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    REVIEW = "REVIEW"


class PortfolioSelectionDecision(StrEnum):
    SELECT = "SELECT"
    BLOCK = "BLOCK"
    REVIEW = "REVIEW"


class PortfolioCandidateRefV1(StrictDTO):
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    product_snapshot_hash: ContentHash
    promotion_assessment_ref: Reference
    promotion_assessment_hash: ContentHash


class PortfolioWorkItemRefsV1(StrictDTO):
    portfolio_strategist: Reference
    market_researcher: Reference
    risk_reviewer: Reference
    growth_lead: Reference

    @model_validator(mode="after")
    def unique_work_items(self) -> PortfolioWorkItemRefsV1:
        refs = (
            self.portfolio_strategist,
            self.market_researcher,
            self.risk_reviewer,
            self.growth_lead,
        )
        if len(set(refs)) != len(refs):
            raise ValueError("portfolio role work item refs must be unique")
        return self


class PortfolioRunLimitsV1(StrictDTO):
    max_work_items: Literal[4] = 4
    max_agent_turns: Literal[4] = 4
    max_model_requests: Literal[4] = 4
    max_tool_calls: Literal[0] = 0
    max_parallel_agents: Literal[1] = 1
    per_agent_input_tokens: int = Field(default=4096, ge=256, le=4096)
    per_agent_output_tokens: int = Field(default=4096, ge=256, le=4096)
    total_tokens: int = Field(default=16384, ge=1024, le=16384)
    deadline_seconds: int = Field(default=120, ge=30, le=120)
    model_activity_attempts: Literal[2] = 2
    persistence_activity_attempts: Literal[3] = 3


class PortfolioRunInputV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-run-input.v1"] = PORTFOLIO_RUN_INPUT_SCHEMA_V1
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: ContentHash
    assessment_set_ref: Reference
    assessment_set_hash: ContentHash
    assessed_product_count: Literal[50] = 50
    eligible_candidate_set_ref: Reference
    eligible_candidate_set_hash: ContentHash
    eligible_candidates: tuple[PortfolioCandidateRefV1, ...] = Field(
        min_length=1,
        max_length=10,
    )
    market_brief_ref: Reference
    market_brief_hash: ContentHash
    evidence_bundle_ref: Reference
    evidence_bundle_hash: ContentHash
    policy_bundle_ref: Reference
    policy_bundle_hash: ContentHash
    work_items: PortfolioWorkItemRefsV1
    agent_roster_version: Literal["portfolio-roster-v1"] = "portfolio-roster-v1"
    prompt_bundle_version: Reference = "portfolio-prompts-v1"
    model_bundle_version: Reference = "offline-local-models-v1"
    toolset_version: Literal["no-tools-v1"] = "no-tools-v1"
    limits: PortfolioRunLimitsV1 = Field(default_factory=PortfolioRunLimitsV1)

    @model_validator(mode="after")
    def unique_candidate_refs(self) -> PortfolioRunInputV1:
        snapshot_refs = [candidate.product_snapshot_ref for candidate in self.eligible_candidates]
        assessment_refs = [
            candidate.promotion_assessment_ref for candidate in self.eligible_candidates
        ]
        if len(snapshot_refs) != len(set(snapshot_refs)):
            raise ValueError("eligible product snapshot refs must be unique")
        if len(assessment_refs) != len(set(assessment_refs)):
            raise ValueError("eligible promotion assessment refs must be unique")
        return self


class PortfolioRunAdmissionV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-run-admission.v1"] = (
        PORTFOLIO_RUN_ADMISSION_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    provider_names: tuple[str, ...] = Field(default=(), max_length=0)
    external_side_effect_count: Literal[0] = 0


class PortfolioStrategistInputV1(StrictDTO):
    work_item_ref: Reference
    mandate_ref: Reference
    mandate_content_hash: ContentHash
    portfolio_snapshot_ref: Reference
    portfolio_snapshot_hash: ContentHash
    assessment_set_ref: Reference
    assessment_set_hash: ContentHash
    eligible_candidate_set_ref: Reference
    eligible_candidate_set_hash: ContentHash
    eligible_candidates: tuple[PortfolioCandidateRefV1, ...] = Field(
        min_length=1,
        max_length=10,
    )
    market_brief_ref: Reference
    market_brief_hash: ContentHash


class PortfolioProposalRefV1(StrictDTO):
    proposal_key: Reference
    catalog_product_ref: Reference
    product_snapshot_ref: Reference
    promotion_assessment_ref: Reference
    market_definition_ref: Reference
    market_definition_hash: ContentHash
    supporting_evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=8)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    assumption_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)


class PortfolioStrategistOutputV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-strategist-output.v1"] = (
        PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1
    )
    proposal_set_ref: Reference
    artifact_payload_ref: Reference = Field(
        description=(
            "本 Artifact 的载荷引用，固定使用模板值 hypothesis-proposal-set:sintera-ready:v1"
        )
    )
    artifact_payload_hash: ContentHash = Field(
        description="本 Artifact 载荷的 64 位十六进制内容指纹占位值"
    )
    proposals: tuple[PortfolioProposalRefV1, ...] = Field(min_length=1, max_length=10)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def unique_proposal_lineage(self) -> PortfolioStrategistOutputV1:
        for values, label in (
            ([item.proposal_key for item in self.proposals], "proposal keys"),
            ([item.product_snapshot_ref for item in self.proposals], "product refs"),
            ([item.promotion_assessment_ref for item in self.proposals], "assessment refs"),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"portfolio proposal set contains duplicate {label}")
        return self


class MarketResearcherInputV1(StrictDTO):
    work_item_ref: Reference
    proposal_set_ref: Reference
    proposals: tuple[PortfolioProposalRefV1, ...] = Field(min_length=1, max_length=10)
    proposal_artifact_ref: Reference
    proposal_content_hash: ContentHash
    evidence_bundle_ref: Reference
    evidence_bundle_hash: ContentHash
    market_brief_ref: Reference
    market_brief_hash: ContentHash


class MarketProposalReviewV1(StrictDTO):
    proposal_key: Reference
    direct_customer_gate: DirectCustomerGate
    evidence_refs: tuple[Reference, ...] = Field(min_length=1, max_length=8)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    unknown_codes: tuple[ReasonCode, ...] = Field(default=(), max_length=8)


class MarketResearchOutputV1(StrictDTO):
    schema_version: Literal["showra.growth.market-research-output.v1"] = (
        MARKET_RESEARCH_OUTPUT_SCHEMA_V1
    )
    proposal_set_ref: Reference
    artifact_payload_ref: Reference
    artifact_payload_hash: ContentHash
    direct_customer_gate: DirectCustomerGate
    proposal_reviews: tuple[MarketProposalReviewV1, ...] = Field(min_length=1, max_length=10)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    account_research_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0

    @model_validator(mode="after")
    def aggregate_matches_reviews(self) -> MarketResearchOutputV1:
        keys = [item.proposal_key for item in self.proposal_reviews]
        if len(keys) != len(set(keys)):
            raise ValueError("market proposal review keys must be unique")
        outcomes = {item.direct_customer_gate for item in self.proposal_reviews}
        aggregate = (
            DirectCustomerGate.PASS
            if DirectCustomerGate.PASS in outcomes
            else (
                DirectCustomerGate.UNKNOWN
                if DirectCustomerGate.UNKNOWN in outcomes
                else DirectCustomerGate.FAIL
            )
        )
        if self.direct_customer_gate != aggregate:
            raise ValueError("market aggregate gate must match proposal reviews")
        return self


class RiskReviewerInputV1(StrictDTO):
    work_item_ref: Reference
    proposal_set_ref: Reference
    proposal_keys: tuple[Reference, ...] = Field(min_length=1, max_length=10)
    proposal_artifact_ref: Reference
    proposal_content_hash: ContentHash
    research_artifact_ref: Reference
    research_content_hash: ContentHash
    policy_bundle_ref: Reference
    policy_bundle_hash: ContentHash


class ProposalRiskReviewV1(StrictDTO):
    proposal_key: Reference
    decision: RiskDecision
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)


class RiskReviewOutputV1(StrictDTO):
    schema_version: Literal["showra.growth.risk-review-output.v1"] = RISK_REVIEW_OUTPUT_SCHEMA_V1
    proposal_set_ref: Reference
    artifact_payload_ref: Reference
    artifact_payload_hash: ContentHash
    decision: RiskDecision
    proposal_reviews: tuple[ProposalRiskReviewV1, ...] = Field(min_length=1, max_length=10)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    prohibited_claim_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def aggregate_matches_reviews(self) -> RiskReviewOutputV1:
        keys = [item.proposal_key for item in self.proposal_reviews]
        if len(keys) != len(set(keys)):
            raise ValueError("risk proposal review keys must be unique")
        decisions = {item.decision for item in self.proposal_reviews}
        aggregate = (
            RiskDecision.ALLOW
            if RiskDecision.ALLOW in decisions
            else RiskDecision.REVIEW
            if RiskDecision.REVIEW in decisions
            else RiskDecision.BLOCK
        )
        if self.decision != aggregate:
            raise ValueError("risk aggregate decision must match proposal reviews")
        return self


class GrowthLeadInputV1(StrictDTO):
    work_item_ref: Reference
    proposal_set_ref: Reference
    proposal_keys: tuple[Reference, ...] = Field(min_length=1, max_length=10)
    proposal_artifact_ref: Reference
    proposal_content_hash: ContentHash
    research_artifact_ref: Reference
    research_content_hash: ContentHash
    risk_artifact_ref: Reference
    risk_content_hash: ContentHash
    eligible_candidate_set_ref: Reference
    eligible_candidate_set_hash: ContentHash


class GrowthLeadOutputV1(StrictDTO):
    schema_version: Literal["showra.growth.growth-lead-output.v1"] = GROWTH_LEAD_OUTPUT_SCHEMA_V1
    artifact_payload_ref: Reference
    artifact_payload_hash: ContentHash
    decision: PortfolioSelectionDecision
    selected_proposal_key: Reference | None = None
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    requires_application_service: Literal[True] = True
    hypothesis_write_count: Literal[0] = 0
    state_transition_count: Literal[0] = 0
    budget_mutation_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def selection_requires_key(self) -> GrowthLeadOutputV1:
        if self.decision == PortfolioSelectionDecision.SELECT:
            if self.selected_proposal_key is None:
                raise ValueError("SELECT requires selected_proposal_key")
        elif self.selected_proposal_key is not None:
            raise ValueError("non-SELECT decisions cannot carry a selected proposal")
        return self


class PortfolioArtifactWriteV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-artifact-write.v1"] = (
        PORTFOLIO_ARTIFACT_WRITE_SCHEMA_V1
    )
    organization_id: Reference
    team_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    work_item_ref: Reference
    producer_role: PortfolioAgentRole
    artifact_type: PortfolioArtifactType
    payload_schema_version: Reference
    payload_ref: Reference
    payload_content_hash: ContentHash
    structured_output: (
        PortfolioStrategistOutputV1
        | MarketResearchOutputV1
        | RiskReviewOutputV1
        | GrowthLeadOutputV1
    )
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=4)
    content_hash: ContentHash
    idempotency_key: Reference
    hypothesis_write_count: Literal[0] = 0
    state_transition_count: Literal[0] = 0
    budget_mutation_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def structured_output_matches_envelope(self) -> PortfolioArtifactWriteV1:
        expected_types = {
            (
                PortfolioAgentRole.PORTFOLIO_STRATEGIST,
                PortfolioArtifactType.HYPOTHESIS_PROPOSAL,
            ): PortfolioStrategistOutputV1,
            (
                PortfolioAgentRole.MARKET_RESEARCHER,
                PortfolioArtifactType.MARKET_RESEARCH,
            ): MarketResearchOutputV1,
            (
                PortfolioAgentRole.RISK_REVIEWER,
                PortfolioArtifactType.RISK_REVIEW,
            ): RiskReviewOutputV1,
            (
                PortfolioAgentRole.GROWTH_LEAD,
                PortfolioArtifactType.NEXT_ACTION_PROPOSAL,
            ): GrowthLeadOutputV1,
        }
        expected_type = expected_types.get((self.producer_role, self.artifact_type))
        if expected_type is None or not isinstance(self.structured_output, expected_type):
            raise ValueError("structured output does not match producer role/artifact type")
        output = self.structured_output
        if (
            self.payload_schema_version != output.schema_version
            or self.payload_ref != output.artifact_payload_ref
            or self.payload_content_hash != output.artifact_payload_hash
            or self.content_hash != canonical_payload_hash(output)
        ):
            raise ValueError("structured output refs/hash do not match the write envelope")
        return self


class PortfolioArtifactRefV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-artifact-ref.v1"] = (
        PORTFOLIO_ARTIFACT_REF_SCHEMA_V1
    )
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    artifact_ref: Reference
    producer_role: PortfolioAgentRole
    artifact_type: PortfolioArtifactType
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=4)
    payload_ref: Reference
    payload_content_hash: ContentHash
    content_hash: ContentHash
    persisted: Literal[True] = True
    external_side_effect_count: Literal[0] = 0


class PortfolioAgentUsageV1(StrictDTO):
    role: PortfolioAgentRole
    requests: int = Field(ge=0, le=1)
    input_tokens: int = Field(ge=0, le=4096)
    output_tokens: int = Field(ge=0, le=4096)
    tool_calls: Literal[0] = 0


class PortfolioRunDecisionV1(StrictDTO):
    decision: PortfolioSelectionDecision
    selected_proposal_key: Reference | None = None
    selected_product_snapshot_ref: Reference | None = None
    selected_promotion_assessment_ref: Reference | None = None
    selected_proposal_artifact_ref: Reference | None = None
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    requires_application_service: bool
    domain_application_performed: Literal[False] = False

    @model_validator(mode="after")
    def selected_refs_are_all_or_none(self) -> PortfolioRunDecisionV1:
        selected = (
            self.selected_proposal_key,
            self.selected_product_snapshot_ref,
            self.selected_promotion_assessment_ref,
            self.selected_proposal_artifact_ref,
        )
        if self.decision == PortfolioSelectionDecision.SELECT:
            if any(value is None for value in selected):
                raise ValueError("SELECT requires complete selected refs")
            if not self.requires_application_service:
                raise ValueError("SELECT must require the deterministic application service")
        elif any(value is not None for value in selected):
            raise ValueError("BLOCK/REVIEW cannot carry selected refs")
        return self


class PortfolioRunResultV1(StrictDTO):
    schema_version: Literal["showra.growth.portfolio-run-result.v1"] = (
        PORTFOLIO_RUN_RESULT_SCHEMA_V1
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    decision: PortfolioRunDecisionV1
    artifact_refs: tuple[PortfolioArtifactRefV1, ...] = Field(default=(), max_length=4)
    agent_execution_order: tuple[PortfolioAgentRole, ...] = Field(default=(), max_length=4)
    usage: tuple[PortfolioAgentUsageV1, ...] = Field(default=(), max_length=4)
    hypothesis_write_count: Literal[0] = 0
    state_transition_count: Literal[0] = 0
    budget_mutation_count: Literal[0] = 0
    provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def execution_lineage_is_consistent(self) -> PortfolioRunResultV1:
        if len(self.artifact_refs) != len(self.agent_execution_order):
            raise ValueError("every executed role must return exactly one artifact ref")
        if len(self.usage) != len(self.agent_execution_order):
            raise ValueError("every executed role must return exactly one usage record")
        if tuple(artifact.producer_role for artifact in self.artifact_refs) != (
            self.agent_execution_order
        ):
            raise ValueError("artifact lineage must match agent execution order")
        if tuple(record.role for record in self.usage) != self.agent_execution_order:
            raise ValueError("usage lineage must match agent execution order")
        if (
            self.decision.decision == PortfolioSelectionDecision.SELECT
            and self.agent_execution_order != PORTFOLIO_AGENT_ORDER
        ):
            raise ValueError("SELECT requires the complete fixed four-role execution order")
        return self


def canonical_payload_hash(payload: BaseModel | dict[str, Any]) -> str:
    """Return the deterministic hash used for immutable AgentArtifact payloads."""

    value = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
