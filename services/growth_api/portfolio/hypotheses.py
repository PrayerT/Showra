"""Typed product-market proposals and deterministic eligibility/selection rules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .contracts import EpistemicType, UUIDText, canonical_sha256
from .readiness import GateOutcome, GateResult, PromotionReadinessStatus

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]


class HypothesisStatus(StrEnum):
    PROPOSED = "PROPOSED"
    ELIGIBLE = "ELIGIBLE"
    SELECTED = "SELECTED"
    REJECTED = "REJECTED"
    REVIEW = "REVIEW"


class StrictProposalDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EpistemicStatementV1(StrictProposalDTO):
    text: NonEmptyText
    epistemic_type: EpistemicType
    evidence_refs: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def traceable_statement_has_evidence(self) -> EpistemicStatementV1:
        if (
            self.epistemic_type
            in {
                EpistemicType.VERIFIED_FACT,
                EpistemicType.SUPPORTED_INFERENCE,
            }
            and not self.evidence_refs
        ):
            raise ValueError("traceable statements require evidence")
        return self


class ProductMarketGateInputsV1(StrictProposalDTO):
    application_fit: GateOutcome
    direct_procurement_chain: GateOutcome
    region_deliverability: GateOutcome
    account_population_identifiable: GateOutcome
    channel_feasibility: GateOutcome
    value_proposition_verifiable: GateOutcome


class ProductMarketScoreSignalsV1(StrictProposalDTO):
    product_application_fit: StrictInt = Field(ge=0, le=25)
    direct_procurement_chain_confidence: StrictInt = Field(ge=0, le=20)
    region_deliverability: StrictInt = Field(ge=0, le=15)
    identifiable_accounts: StrictInt = Field(ge=0, le=15)
    channel_feasibility: StrictInt = Field(ge=0, le=10)
    verifiable_value_proposition: StrictInt = Field(ge=0, le=10)
    evidence_completeness: StrictInt = Field(ge=0, le=5)

    @property
    def total(self) -> int:
        return sum(
            (
                self.product_application_fit,
                self.direct_procurement_chain_confidence,
                self.region_deliverability,
                self.identifiable_accounts,
                self.channel_feasibility,
                self.verifiable_value_proposition,
                self.evidence_completeness,
            )
        )


class ProductMarketHypothesisProposalV1(StrictProposalDTO):
    schema_version: Literal["1.0"]
    catalog_product_id: UUIDText
    growth_product_snapshot_id: UUIDText
    application_scenario: EpistemicStatementV1
    downstream_industry: EpistemicStatementV1
    target_account_type: EpistemicStatementV1
    geographic_region: EpistemicStatementV1
    preferred_channel: EpistemicStatementV1
    value_proposition: EpistemicStatementV1
    conversion_action: EpistemicStatementV1
    supporting_evidence: tuple[NonEmptyText, ...]
    assumptions: tuple[NonEmptyText, ...]
    unknowns: tuple[NonEmptyText, ...]
    risks: tuple[NonEmptyText, ...]
    gate_inputs: ProductMarketGateInputsV1
    score_signals: ProductMarketScoreSignalsV1
    confidence: StrictFloat = Field(ge=0, le=1)
    reason_codes: tuple[NonEmptyText, ...]

    @field_validator(
        "supporting_evidence",
        "assumptions",
        "unknowns",
        "risks",
        "reason_codes",
    )
    @classmethod
    def unique_text_items(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("items must be unique")
        return values


@dataclass(frozen=True, slots=True)
class ProductMarketDecision:
    proposal: ProductMarketHypothesisProposalV1
    status: HypothesisStatus
    gates: tuple[GateResult, ...]
    score: int
    score_version: str
    rule_bundle_version: str
    proposal_fingerprint: str

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return tuple(code for gate in self.gates for code in gate.reason_codes)


def _as_gate(code: str, outcome: GateOutcome, reason: str) -> GateResult:
    return GateResult(
        gate_code=code,
        outcome=outcome,
        reason_codes=() if outcome == GateOutcome.PASS else (reason,),
    )


def _normalized_account_type(value: str) -> str:
    """Ignore formatting-only drift in human-facing account labels."""

    return "".join(value.split()).casefold()


def evaluate_product_market_proposal(
    proposal: ProductMarketHypothesisProposalV1,
    *,
    product_readiness: PromotionReadinessStatus,
    mandate_regions: frozenset[str],
    mandate_channels: frozenset[str],
    mandate_account_types: frozenset[str] = frozenset(),
    direct_account_type_allowlist: frozenset[str] = frozenset(),
    blocked_regions: frozenset[str] = frozenset(),
    blocked_industries: frozenset[str] = frozenset(),
    proposal_risk_outcome: GateOutcome = GateOutcome.PASS,
    score_version: str = "product-market-score-v1",
    rule_bundle_version: str = "product-market-gates-v1",
) -> ProductMarketDecision:
    inputs = proposal.gate_inputs
    readiness_outcome = (
        GateOutcome.PASS
        if product_readiness == PromotionReadinessStatus.READY
        else (
            GateOutcome.UNKNOWN
            if product_readiness == PromotionReadinessStatus.REVIEW_REQUIRED
            else GateOutcome.FAIL
        )
    )
    region_code = proposal.geographic_region.text
    channel_code = proposal.preferred_channel.text
    region_scope = (
        GateOutcome.PASS
        if not mandate_regions or region_code in mandate_regions
        else GateOutcome.FAIL
    )
    channel_scope = (
        GateOutcome.PASS
        if not mandate_channels or channel_code in mandate_channels
        else GateOutcome.FAIL
    )
    account_type = proposal.target_account_type.text
    industry = proposal.downstream_industry.text
    normalized_account_type = _normalized_account_type(account_type)
    normalized_mandate_account_types = {
        _normalized_account_type(value) for value in mandate_account_types
    }
    normalized_direct_account_types = {
        _normalized_account_type(value) for value in direct_account_type_allowlist
    }
    account_scope = (
        GateOutcome.PASS
        if not normalized_mandate_account_types
        or normalized_account_type in normalized_mandate_account_types
        else GateOutcome.FAIL
    )
    deterministic_chain = (
        GateOutcome.FAIL
        if normalized_direct_account_types
        and normalized_account_type not in normalized_direct_account_types
        else inputs.direct_procurement_chain
    )
    gates = (
        _as_gate("PRODUCT_READINESS", readiness_outcome, "PRODUCT_NOT_READY"),
        _as_gate("APPLICATION_FIT", inputs.application_fit, "APPLICATION_FIT_BLOCKED"),
        _as_gate(
            "DIRECT_PROCUREMENT_CHAIN",
            deterministic_chain,
            (
                "TARGET_ACCOUNT_NOT_DIRECT_BUYER"
                if deterministic_chain == GateOutcome.FAIL
                and normalized_direct_account_types
                and normalized_account_type not in normalized_direct_account_types
                else "DIRECT_PROCUREMENT_CHAIN_NOT_PROVEN"
            ),
        ),
        _as_gate(
            "REGION_DELIVERABILITY",
            inputs.region_deliverability,
            "REGION_DELIVERABILITY_NOT_PROVEN",
        ),
        _as_gate("MANDATE_REGION", region_scope, "REGION_OUTSIDE_MANDATE"),
        _as_gate(
            "MANDATE_REGION_BLOCKLIST",
            GateOutcome.FAIL if region_code in blocked_regions else GateOutcome.PASS,
            "REGION_BLOCKED_BY_MANDATE",
        ),
        _as_gate(
            "ACCOUNT_POPULATION",
            inputs.account_population_identifiable,
            "ACCOUNT_POPULATION_NOT_IDENTIFIABLE",
        ),
        _as_gate("MANDATE_ACCOUNT_TYPE", account_scope, "ACCOUNT_TYPE_OUTSIDE_MANDATE"),
        _as_gate(
            "MANDATE_INDUSTRY_BLOCKLIST",
            GateOutcome.FAIL if industry in blocked_industries else GateOutcome.PASS,
            "INDUSTRY_BLOCKED_BY_MANDATE",
        ),
        _as_gate(
            "CHANNEL_FEASIBILITY",
            inputs.channel_feasibility,
            "CHANNEL_NOT_FEASIBLE",
        ),
        _as_gate("MANDATE_CHANNEL", channel_scope, "CHANNEL_OUTSIDE_MANDATE"),
        _as_gate(
            "VALUE_PROPOSITION",
            inputs.value_proposition_verifiable,
            "VALUE_PROPOSITION_NOT_VERIFIABLE",
        ),
        _as_gate(
            "AGENT_RISK_REVIEW",
            proposal_risk_outcome,
            "AGENT_RISK_REVIEW_NOT_ALLOWED",
        ),
    )
    if any(gate.outcome == GateOutcome.FAIL for gate in gates):
        status = HypothesisStatus.REJECTED
    elif any(gate.outcome == GateOutcome.UNKNOWN for gate in gates):
        status = HypothesisStatus.REVIEW
    else:
        status = HypothesisStatus.ELIGIBLE
    return ProductMarketDecision(
        proposal=proposal,
        status=status,
        gates=gates,
        score=proposal.score_signals.total,
        score_version=score_version,
        rule_bundle_version=rule_bundle_version,
        proposal_fingerprint=canonical_sha256(proposal),
    )


def select_one_hypothesis(
    decisions: tuple[ProductMarketDecision, ...],
) -> ProductMarketDecision:
    eligible = [item for item in decisions if item.status == HypothesisStatus.ELIGIBLE]
    if not eligible:
        raise ValueError("no eligible product-market hypothesis is available")
    return sorted(
        eligible,
        key=lambda item: (
            -item.score,
            -item.proposal.confidence,
            item.proposal_fingerprint,
        ),
    )[0]
