"""Deterministic application of accepted Agent proposals to the opportunity pool.

The service is deliberately narrower than the Agent runtime.  Agents can only
produce immutable proposals; this transaction re-resolves every Growth-owned
reference, re-applies the pinned mandate and direct-buyer rules, and is the sole
writer of ``ProductMarketHypothesis`` selection state for Slice 2.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from growth_runtime.portfolio_contracts import (
    GrowthLeadOutputV1,
    MarketResearchOutputV1,
    PortfolioStrategistOutputV1,
    RiskReviewOutputV1,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    ExecutionProfile,
    TeamRun,
    TeamRunStatus,
    TeamWorkItemStatus,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
)

from .contracts import EpistemicType, canonical_sha256
from .hypotheses import (
    EpistemicStatementV1,
    ProductMarketDecision,
    ProductMarketGateInputsV1,
    ProductMarketHypothesisProposalV1,
    ProductMarketScoreSignalsV1,
    evaluate_product_market_proposal,
    select_one_hypothesis,
)
from .models import (
    OpportunityBacklogItem,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from .readiness import GateOutcome, PromotionReadinessStatus

EXPECTED_READY_PROPOSAL_COUNT = 6
HYPOTHESIS_APPLICATION_SERVICE_VERSION = "hypothesis-application-v1"
HYPOTHESIS_POLICY_VERSION = "product-market-gates-v1"
HYPOTHESIS_LINEAGE_APPLICATION = "PRODUCT_MARKET_HYPOTHESIS_LINEAGE"
HYPOTHESIS_TARGET_ENTITY = "PRODUCT_MARKET_HYPOTHESIS"

PROPOSAL_ARTIFACT_TYPE = "HYPOTHESIS_PROPOSAL"
MARKET_RESEARCH_ARTIFACT_TYPE = "MARKET_RESEARCH"
RISK_REVIEW_ARTIFACT_TYPE = "RISK_REVIEW"
GROWTH_LEAD_ARTIFACT_TYPE = "NEXT_ACTION_PROPOSAL"


class HypothesisApplicationError(ValueError):
    """Fail-closed application error with a stable machine reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class HypothesisDecisionSummary:
    hypothesis_id: UUID
    product_snapshot_id: UUID
    model_number: str | None
    status: str
    score: int
    proposal_fingerprint: str
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HypothesisApplicationResult:
    team_run_id: UUID
    portfolio_snapshot_id: UUID
    hypothesis_ids: tuple[UUID, ...]
    selected_hypothesis_id: UUID
    opportunity_backlog_item_id: UUID
    decisions: tuple[HypothesisDecisionSummary, ...]
    created_hypothesis_count: int
    created_artifact_application_count: int
    created_backlog_item: bool
    agent_recommendation: str | None


@dataclass(frozen=True, slots=True)
class _SinteraProposalProfile:
    application: str
    industry: str
    account_type: str
    value_proposition: str
    conversion_action: str
    score_signals: tuple[int, int, int, int, int, int, int]
    confidence: float


@dataclass(frozen=True, slots=True)
class _ArtifactProposalReview:
    proposal_key: str
    market_gate: GateOutcome
    risk_outcome: GateOutcome


_SINTERA_PROPOSAL_PROFILES: Mapping[str, _SinteraProposalProfile] = {
    "PM-BATCH-G-01": _SinteraProposalProfile(
        application="无刷电钻传动",
        industry="电动工具",
        account_type="电动工具 OEM",
        value_proposition="基于已批准能力进行齿轮 DFM 与量产降本验证",
        conversion_action="上传图纸进行技术确认",
        score_signals=(24, 19, 14, 14, 9, 9, 5),
        confidence=0.91,
    ),
    "PM-BATCH-G-02": _SinteraProposalProfile(
        application="电动工具减速箱传动",
        industry="电动工具",
        account_type="电动工具 OEM",
        value_proposition="验证烧结齿轮的可制造性与批量一致性",
        conversion_action="提交图纸申请 DFM",
        score_signals=(23, 18, 14, 14, 9, 9, 5),
        confidence=0.88,
    ),
    "PM-BATCH-B-01": _SinteraProposalProfile(
        application="工业设备滑动支承",
        industry="工业设备",
        account_type="工业设备 OEM",
        value_proposition="验证自润滑轴套的寿命与量产成本边界",
        conversion_action="提交工况参数进行选型确认",
        score_signals=(22, 18, 14, 13, 9, 8, 5),
        confidence=0.86,
    ),
    "PM-BATCH-B-02": _SinteraProposalProfile(
        application="工业传动轴套",
        industry="工业设备",
        account_type="工业设备 OEM",
        value_proposition="以可追溯参数验证轴套替代与批量供应能力",
        conversion_action="提交尺寸与载荷参数",
        score_signals=(21, 18, 14, 13, 9, 8, 5),
        confidence=0.84,
    ),
    "PM-BATCH-P-01": _SinteraProposalProfile(
        application="液压齿轮泵转子组件",
        industry="液压设备",
        account_type="液压设备 OEM",
        value_proposition="验证泵转子几何与稳定量产能力",
        conversion_action="上传图纸进行技术评估",
        score_signals=(21, 17, 14, 13, 8, 8, 5),
        confidence=0.82,
    ),
    "PM-BATCH-P-02": _SinteraProposalProfile(
        application="工业液压泵转子",
        industry="液压设备",
        account_type="液压设备 OEM",
        value_proposition="验证粉末冶金转子的批量一致性边界",
        conversion_action="提交关键尺寸进行适配确认",
        score_signals=(20, 17, 14, 13, 8, 8, 5),
        confidence=0.80,
    ),
}


def _fail(reason_code: str, message: str) -> None:
    raise HypothesisApplicationError(reason_code, message)


def _artifact_payload_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _strict_string_set(value: Any, *, field: str, allow_empty: bool) -> frozenset[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() or item != item.strip() for item in value
    ):
        _fail("MANDATE_SCOPE_INVALID", f"{field} must be a list of canonical strings")
    if len(value) != len(set(value)):
        _fail("MANDATE_SCOPE_INVALID", f"{field} contains duplicate values")
    if not allow_empty and not value:
        _fail("MANDATE_SCOPE_UNCONFIGURED", f"{field} cannot be empty")
    return frozenset(value)


def proposal_lineage_refs(assessment: ProductPromotionAssessment) -> tuple[str, ...]:
    """Return the exact refs an Agent proposal must carry for one READY product."""

    if assessment.product_snapshot_id is None:
        _fail("PRODUCT_SNAPSHOT_REQUIRED", "proposal assessment has no ProductSnapshot")
    return (
        f"catalog-product:{assessment.catalog_product_id}",
        f"growth-product-snapshot:{assessment.product_snapshot_id}",
        f"product-promotion-assessment:{assessment.id}",
        f"growth-mandate:{assessment.mandate_id}:v{assessment.mandate_version}",
    )


def _supported_statement(text: str, refs: tuple[str, ...]) -> EpistemicStatementV1:
    return EpistemicStatementV1(
        text=text,
        epistemic_type=EpistemicType.SUPPORTED_INFERENCE,
        evidence_refs=refs,
    )


def build_reproducible_sintera_ready_proposal(
    assessment: ProductPromotionAssessment,
) -> ProductMarketHypothesisProposalV1:
    """Build one frozen proposal for each of the six SINTERA READY fixtures."""

    if assessment.status != ProductPromotionStatus.READY or assessment.product_snapshot_id is None:
        _fail("ASSESSMENT_NOT_READY", "only a READY assessment can produce a proposal")
    snapshot = assessment.product_snapshot
    profile = _SINTERA_PROPOSAL_PROFILES.get(snapshot.model_number or "")
    if profile is None:
        _fail(
            "UNSUPPORTED_REPRODUCIBLE_PRODUCT",
            "product is not one of the six frozen SINTERA READY models",
        )
    allowed_regions = _strict_string_set(
        assessment.mandate.allowed_regions,
        field="allowed_regions",
        allow_empty=False,
    )
    allowed_channels = _strict_string_set(
        assessment.mandate.allowed_channels,
        field="allowed_channels",
        allow_empty=False,
    )
    region = "CN-JS" if "CN-JS" in allowed_regions else sorted(allowed_regions)[0]
    channel = (
        "CORPORATE_EMAIL" if "CORPORATE_EMAIL" in allowed_channels else sorted(allowed_channels)[0]
    )
    refs = proposal_lineage_refs(assessment)
    signals = profile.score_signals
    return ProductMarketHypothesisProposalV1(
        schema_version="1.0",
        catalog_product_id=str(snapshot.catalog_product_id),
        growth_product_snapshot_id=str(snapshot.id),
        application_scenario=_supported_statement(profile.application, refs[:3]),
        downstream_industry=_supported_statement(profile.industry, refs[:3]),
        target_account_type=_supported_statement(profile.account_type, refs[:3]),
        geographic_region=_supported_statement(region, (refs[3],)),
        preferred_channel=_supported_statement(channel, (refs[3],)),
        value_proposition=_supported_statement(profile.value_proposition, refs[:3]),
        conversion_action=_supported_statement(profile.conversion_action, refs[:3]),
        supporting_evidence=refs,
        assumptions=("目标企业可能存在与该应用相符的在研或量产需求",),
        unknowns=("具体图纸、公差、工况和采购计划尚待目标企业确认",),
        risks=("不得在客户技术确认前承诺最终适配、价格或交期",),
        gate_inputs=ProductMarketGateInputsV1(
            application_fit=GateOutcome.PASS,
            direct_procurement_chain=GateOutcome.PASS,
            region_deliverability=GateOutcome.PASS,
            account_population_identifiable=GateOutcome.PASS,
            channel_feasibility=GateOutcome.PASS,
            value_proposition_verifiable=GateOutcome.PASS,
        ),
        score_signals=ProductMarketScoreSignalsV1(
            product_application_fit=signals[0],
            direct_procurement_chain_confidence=signals[1],
            region_deliverability=signals[2],
            identifiable_accounts=signals[3],
            channel_feasibility=signals[4],
            verifiable_value_proposition=signals[5],
            evidence_completeness=signals[6],
        ),
        confidence=profile.confidence,
        reason_codes=("REPRODUCIBLE_SINTERA_READY_PROPOSAL",),
    )


def direct_account_type_allowlist_for_product(snapshot: ProductSnapshot) -> frozenset[str]:
    """Resolve structured Catalog buyer facts without product-family branches."""

    buyer_keys = {
        "account_type",
        "buyer_type",
        "customer_type",
        "direct_account_type",
        "target_account_type",
    }
    values: set[str] = set()
    for collection in (
        getattr(snapshot, "applications", ()),
        getattr(snapshot, "facts", ()),
    ):
        if not isinstance(collection, (list, tuple)):
            continue
        for item in collection:
            if not isinstance(item, dict) or str(item.get("key", "")).lower() not in buyer_keys:
                continue
            value = item.get("value")
            if isinstance(value, str) and value.strip():
                values.add(value.strip())
            elif isinstance(value, (list, tuple)):
                values.update(str(entry).strip() for entry in value if str(entry).strip())
    if values:
        return frozenset(values)

    # Compatibility only for historical fixtures and already-materialized V1
    # snapshots. New verticals must carry structured Catalog buyer facts or
    # remain unresolved until independent research verifies the relationship.
    identity = " ".join(
        value
        for value in (snapshot.product_name, snapshot.model_number, snapshot.category)
        if value
    ).lower()
    if "铁粉" in identity or "iron-powder" in identity or "iron powder" in identity:
        return frozenset({"粉末冶金零部件厂", "POWDER_METALLURGY_COMPONENT_MAKER"})
    if "pm-batch-p-" in identity or "sintered-pump-rotors" in identity or "泵转子" in identity:
        return frozenset({"液压设备 OEM", "液压设备OEM", "HYDRAULIC_EQUIPMENT_OEM"})
    if "pm-batch-g-" in identity or "sintered-transmission-parts" in identity or "齿轮" in identity:
        return frozenset({"电动工具 OEM", "电动工具OEM", "POWER_TOOL_OEM"})
    if "pm-batch-b-" in identity or "sintered-bearings-bushings" in identity or "轴套" in identity:
        return frozenset({"工业设备 OEM", "工业设备OEM", "INDUSTRIAL_EQUIPMENT_OEM"})
    return frozenset({"__UNRESOLVED_DIRECT_BUYER__"})


def _validate_run_scope(
    team_run: TeamRun,
) -> tuple[CompanyGrowthTeam, GrowthMandate, SimulationScenario]:
    team = CompanyGrowthTeam.objects.select_for_update().get(pk=team_run.team_id)
    mandate = team_run.mandate
    try:
        scenario = SimulationScenario.objects.select_for_update().get(
            pk=team_run.scenario_id,
            organization_id=team_run.organization_id,
        )
    except SimulationScenario.DoesNotExist:
        _fail("TEAM_RUN_SCOPE_MISMATCH", "TeamRun scenario was not found")
    binding = team_run.runtime_binding
    now = timezone.now()
    if (
        team_run.execution_mode != ExecutionMode.DRY_RUN
        or not team_run.simulation
        or scenario is None
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or binding.execution_mode != team_run.execution_mode
        or binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or binding.correlation_id != team_run.correlation_id
        or team.active_runtime_binding_id != binding.id
    ):
        _fail("TEAM_RUN_SCOPE_MISMATCH", "application requires the active OFFLINE_REPLAY run")
    if team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}:
        _fail("TEAM_RUN_NOT_APPLICABLE", "TeamRun must be RUNNING or COMPLETED")
    if (
        mandate.organization_id != team_run.organization_id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != team_run.execution_mode
        or mandate.version != team_run.mandate_version
        or mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "TeamRun does not pin an effective ACTIVE mandate")
    return team, mandate, scenario


def _validate_artifact_context(artifact: AgentArtifact, team_run: TeamRun) -> None:
    work_item = artifact.work_item
    if (
        artifact.organization_id != team_run.organization_id
        or artifact.team_run_id != team_run.id
        or artifact.execution_mode != team_run.execution_mode
        or artifact.simulation != team_run.simulation
        or artifact.scenario_id != team_run.scenario_id
        or artifact.correlation_id != team_run.correlation_id
        or work_item.team_run_id != team_run.id
        or work_item.organization_id != team_run.organization_id
        or work_item.execution_mode != team_run.execution_mode
        or work_item.simulation != team_run.simulation
        or work_item.scenario_id != team_run.scenario_id
        or work_item.correlation_id != team_run.correlation_id
    ):
        _fail("ARTIFACT_SCOPE_MISMATCH", f"artifact {artifact.id} crossed TeamRun scope")
    if artifact.status != AgentArtifactStatus.ACCEPTED:
        _fail("ARTIFACT_NOT_ACCEPTED", f"artifact {artifact.id} is not ACCEPTED")
    if work_item.status != TeamWorkItemStatus.SUCCEEDED:
        _fail("ARTIFACT_WORK_ITEM_INCOMPLETE", f"artifact {artifact.id} work item is incomplete")
    if work_item.assigned_role != artifact.producer_role:
        _fail("ARTIFACT_ROLE_MISMATCH", f"artifact {artifact.id} producer role drifted")
    payload = artifact.structured_payload
    if not isinstance(payload, dict):
        _fail("ARTIFACT_PAYLOAD_INVALID", f"artifact {artifact.id} payload must be an object")
    if payload.get("schema_version") != artifact.schema_version:
        _fail("ARTIFACT_SCHEMA_MISMATCH", f"artifact {artifact.id} schema version drifted")
    if _artifact_payload_hash(payload) != artifact.content_hash:
        _fail("ARTIFACT_CONTENT_HASH_MISMATCH", f"artifact {artifact.id} hash drifted")
    for zero_field in (
        "account_research_count",
        "hypothesis_write_count",
        "state_transition_count",
        "budget_mutation_count",
        "provider_call_count",
        "external_side_effect_count",
    ):
        if payload.get(zero_field, 0) != 0:
            _fail("ARTIFACT_SIDE_EFFECT_BOUNDARY", f"artifact {artifact.id} reports side effects")


def _validate_role_artifact(
    artifact: AgentArtifact,
    *,
    role: str,
    artifact_type: str,
    schema_version: str,
) -> None:
    if (
        artifact.producer_role != role
        or artifact.artifact_type != artifact_type
        or artifact.schema_version != schema_version
    ):
        _fail("ARTIFACT_ROLE_CONTRACT_MISMATCH", f"artifact {artifact.id} role contract drifted")


def _validate_common_lineage(
    strategist: AgentArtifact,
    market: AgentArtifact,
    risk: AgentArtifact,
    lead: AgentArtifact,
) -> tuple[
    PortfolioStrategistOutputV1,
    MarketResearchOutputV1,
    RiskReviewOutputV1,
    GrowthLeadOutputV1,
]:
    _validate_role_artifact(
        strategist,
        role=AgentRole.PORTFOLIO_STRATEGIST,
        artifact_type=PROPOSAL_ARTIFACT_TYPE,
        schema_version="showra.growth.portfolio-strategist-output.v1",
    )
    _validate_role_artifact(
        market,
        role=AgentRole.MARKET_RESEARCHER,
        artifact_type=MARKET_RESEARCH_ARTIFACT_TYPE,
        schema_version="showra.growth.market-research-output.v1",
    )
    _validate_role_artifact(
        risk,
        role=AgentRole.RISK_REVIEWER,
        artifact_type=RISK_REVIEW_ARTIFACT_TYPE,
        schema_version="showra.growth.risk-review-output.v1",
    )
    _validate_role_artifact(
        lead,
        role=AgentRole.GROWTH_LEAD,
        artifact_type=GROWTH_LEAD_ARTIFACT_TYPE,
        schema_version="showra.growth.growth-lead-output.v1",
    )
    try:
        strategist_output = PortfolioStrategistOutputV1.model_validate(
            strategist.structured_payload
        )
        market_output = MarketResearchOutputV1.model_validate(market.structured_payload)
        risk_output = RiskReviewOutputV1.model_validate(risk.structured_payload)
        lead_output = GrowthLeadOutputV1.model_validate(lead.structured_payload)
    except PydanticValidationError as exc:
        _fail("ARTIFACT_STRUCTURED_OUTPUT_INVALID", str(exc))
    if market_output.direct_customer_gate.value != "PASS":
        _fail("MARKET_RESEARCH_NOT_PASS", "market research did not pass direct-customer review")
    if risk_output.decision.value != "ALLOW":
        _fail("RISK_REVIEW_NOT_ALLOW", "risk review did not allow deterministic application")
    if lead_output.decision.value != "SELECT" or not lead_output.requires_application_service:
        _fail("GROWTH_LEAD_NOT_APPLICABLE", "Growth Lead did not request application")
    return strategist_output, market_output, risk_output, lead_output


def _validate_proposal_set_lineage(
    strategist: AgentArtifact,
    strategist_output: PortfolioStrategistOutputV1,
    market_output: MarketResearchOutputV1,
    risk_output: RiskReviewOutputV1,
    lead_output: GrowthLeadOutputV1,
    assessments: Sequence[ProductPromotionAssessment],
    portfolio_snapshot: PortfolioSnapshot,
) -> dict[UUID, _ArtifactProposalReview]:
    if (
        strategist.work_item.subject_type != "PORTFOLIO_SNAPSHOT"
        or strategist.work_item.subject_id != portfolio_snapshot.id
    ):
        _fail(
            "PROPOSAL_SET_WORK_ITEM_SUBJECT_MISMATCH",
            "Strategist work item must bind the frozen PortfolioSnapshot",
        )
    expected_by_refs = {
        (
            f"catalog-product:{assessment.catalog_product_id}",
            f"growth-product-snapshot:{assessment.product_snapshot_id}",
            f"product-promotion-assessment:{assessment.id}",
        ): assessment
        for assessment in assessments
    }
    proposal_by_refs = {
        (
            proposal.catalog_product_ref,
            proposal.product_snapshot_ref,
            proposal.promotion_assessment_ref,
        ): proposal
        for proposal in strategist_output.proposals
    }
    if set(proposal_by_refs) != set(expected_by_refs):
        _fail(
            "STRATEGIST_PROPOSAL_SET_MISMATCH",
            "Strategist proposals must cover all six exact Catalog/Growth/assessment refs",
        )
    proposal_keys = {proposal.proposal_key for proposal in strategist_output.proposals}
    market_by_key = {review.proposal_key: review for review in market_output.proposal_reviews}
    risk_by_key = {review.proposal_key: review for review in risk_output.proposal_reviews}
    if (
        market_output.proposal_set_ref != strategist_output.proposal_set_ref
        or risk_output.proposal_set_ref != strategist_output.proposal_set_ref
        or set(market_by_key) != proposal_keys
        or set(risk_by_key) != proposal_keys
        or lead_output.selected_proposal_key not in proposal_keys
    ):
        _fail(
            "FOUR_ROLE_PROPOSAL_SET_MISMATCH",
            "Market, risk, and lead outputs must reference the exact Strategist proposal set",
        )
    reviews: dict[UUID, _ArtifactProposalReview] = {}
    risk_outcomes = {
        "ALLOW": GateOutcome.PASS,
        "REVIEW": GateOutcome.UNKNOWN,
        "BLOCK": GateOutcome.FAIL,
    }
    for refs, assessment in expected_by_refs.items():
        proposal = proposal_by_refs[refs]
        market_review = market_by_key[proposal.proposal_key]
        risk_review = risk_by_key[proposal.proposal_key]
        reviews[assessment.id] = _ArtifactProposalReview(
            proposal_key=proposal.proposal_key,
            market_gate=GateOutcome(market_review.direct_customer_gate.value),
            risk_outcome=risk_outcomes[risk_review.decision.value],
        )
    return reviews


def _hypothesis_content_hash(
    decision: ProductMarketDecision,
    source_artifacts: Sequence[AgentArtifact],
) -> str:
    return canonical_sha256(
        {
            "application_service_version": HYPOTHESIS_APPLICATION_SERVICE_VERSION,
            "proposal": decision.proposal.model_dump(mode="json"),
            "proposal_fingerprint": decision.proposal_fingerprint,
            "decision": {
                "status": decision.status.value,
                "score": decision.score,
                "score_version": decision.score_version,
                "rule_bundle_version": decision.rule_bundle_version,
                "gates": [
                    {
                        "gate_code": gate.gate_code,
                        "outcome": gate.outcome.value,
                        "reason_codes": list(gate.reason_codes),
                    }
                    for gate in decision.gates
                ],
            },
            "source_artifacts": [
                {
                    "id": str(artifact.id),
                    "role": artifact.producer_role,
                    "content_hash": artifact.content_hash,
                }
                for artifact in source_artifacts
            ],
        }
    )


def _hypothesis_values(
    *,
    team_run: TeamRun,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    portfolio_snapshot: PortfolioSnapshot,
    assessment: ProductPromotionAssessment,
    decision: ProductMarketDecision,
    source_artifacts: Sequence[AgentArtifact],
) -> dict[str, Any]:
    proposal = decision.proposal
    return {
        "organization": team_run.organization,
        "execution_mode": team_run.execution_mode,
        "correlation_id": team_run.correlation_id,
        "simulation": team_run.simulation,
        "scenario": portfolio_snapshot.scenario,
        "team": team,
        "mandate": mandate,
        "mandate_version": team_run.mandate_version,
        "portfolio_snapshot": portfolio_snapshot,
        "product_snapshot": assessment.product_snapshot,
        "product_promotion_assessment": assessment,
        "application_scenario": proposal.application_scenario.text,
        "downstream_industry": proposal.downstream_industry.text,
        "target_account_type": proposal.target_account_type.text,
        "geographic_region": proposal.geographic_region.text,
        "preferred_channel": proposal.preferred_channel.text,
        "value_proposition": proposal.value_proposition.text,
        "conversion_action": proposal.conversion_action.text,
        "supporting_evidence": list(proposal.supporting_evidence),
        "assumptions": list(proposal.assumptions),
        "unknowns": list(proposal.unknowns),
        "risks": list(proposal.risks),
        "product_market_gates": [
            {
                "gate_code": gate.gate_code,
                "outcome": gate.outcome.value,
                "reason_codes": list(gate.reason_codes),
            }
            for gate in decision.gates
        ],
        "product_market_score": Decimal(decision.score),
        "score_version": decision.score_version,
        "selection_rationale": {
            "decision_authority": "DETERMINISTIC_APPLICATION_SERVICE",
            "reason_codes": ["PRODUCT_MARKET_PROPOSAL_EVALUATED"],
            "proposal_fingerprint": decision.proposal_fingerprint,
        },
        "confidence": Decimal(str(proposal.confidence)),
        "status": decision.status.value,
        "version": 1,
        "supersedes": None,
        "stale_reason_codes": [],
        "source_artifact_ids": [str(artifact.id) for artifact in source_artifacts],
        "content_hash": _hypothesis_content_hash(decision, source_artifacts),
    }


def _assert_existing_hypothesis(
    hypothesis: ProductMarketHypothesis,
    expected: Mapping[str, Any],
    *,
    decision_status: str,
) -> None:
    lifecycle_fields = {"status", "selection_rationale"}
    for field, wanted in expected.items():
        if field in lifecycle_fields:
            continue
        actual = (
            getattr(hypothesis, f"{field}_id", None)
            if hasattr(wanted, "pk")
            else getattr(hypothesis, field)
        )
        comparison = wanted.pk if hasattr(wanted, "pk") else wanted
        if actual != comparison:
            _fail("HYPOTHESIS_IDEMPOTENCY_CONFLICT", f"hypothesis {hypothesis.id} content drifted")
    if hypothesis.status not in {decision_status, ProductMarketHypothesisStatus.SELECTED}:
        _fail("HYPOTHESIS_LIFECYCLE_CONFLICT", f"hypothesis {hypothesis.id} state drifted")


def _persist_artifact_application(
    *, artifact: AgentArtifact, hypothesis: ProductMarketHypothesis
) -> bool:
    lookup = {
        "artifact": artifact,
        "application_type": HYPOTHESIS_LINEAGE_APPLICATION,
        "target_entity_type": HYPOTHESIS_TARGET_ENTITY,
        "target_entity_id": hypothesis.id,
        "target_version": hypothesis.version,
    }
    existing = ArtifactApplication.objects.filter(**lookup).first()
    if existing is not None:
        if (
            existing.organization_id != hypothesis.organization_id
            or existing.execution_mode != hypothesis.execution_mode
            or existing.simulation != hypothesis.simulation
            or existing.scenario_id != hypothesis.scenario_id
            or existing.correlation_id != hypothesis.correlation_id
            or existing.application_service_version != HYPOTHESIS_APPLICATION_SERVICE_VERSION
            or existing.policy_version != HYPOTHESIS_POLICY_VERSION
        ):
            _fail("ARTIFACT_APPLICATION_CONFLICT", "existing application lineage drifted")
        return False
    application = ArtifactApplication(
        organization=hypothesis.organization,
        execution_mode=hypothesis.execution_mode,
        correlation_id=hypothesis.correlation_id,
        simulation=hypothesis.simulation,
        scenario_id=hypothesis.scenario_id,
        application_service_version=HYPOTHESIS_APPLICATION_SERVICE_VERSION,
        policy_version=HYPOTHESIS_POLICY_VERSION,
        **lookup,
    )
    application.full_clean()
    application.save()
    return True


@transaction.atomic
def apply_product_market_hypothesis_artifacts(
    *,
    organization_id: UUID,
    team_run_id: UUID,
    portfolio_strategist_artifact_id: UUID,
    market_research_artifact_id: UUID,
    risk_review_artifact_id: UUID,
    growth_lead_artifact_id: UUID,
) -> HypothesisApplicationResult:
    """Apply one four-role proposal set and select one of six READY products."""

    artifact_ids = (
        portfolio_strategist_artifact_id,
        market_research_artifact_id,
        risk_review_artifact_id,
        growth_lead_artifact_id,
    )
    if len(set(artifact_ids)) != 4:
        _fail("ARTIFACT_SET_INVALID", "the fixed four role artifact IDs must be unique")
    try:
        team_run = (
            TeamRun.objects.select_for_update(of=("self",))
            .select_related("organization", "team", "mandate", "runtime_binding")
            .get(pk=team_run_id, organization_id=organization_id)
        )
    except TeamRun.DoesNotExist:
        _fail("TEAM_RUN_NOT_FOUND", "TeamRun was not found in the organization")
    team, mandate, scenario = _validate_run_scope(team_run)
    mandate_regions = _strict_string_set(
        mandate.allowed_regions,
        field="allowed_regions",
        allow_empty=False,
    )
    mandate_channels = _strict_string_set(
        mandate.allowed_channels,
        field="allowed_channels",
        allow_empty=False,
    )
    mandate_account_types = _strict_string_set(
        mandate.allowed_account_types,
        field="allowed_account_types",
        allow_empty=False,
    )
    blocked_regions = _strict_string_set(
        mandate.blocked_regions,
        field="blocked_regions",
        allow_empty=True,
    )
    blocked_industries = _strict_string_set(
        mandate.blocked_industries,
        field="blocked_industries",
        allow_empty=True,
    )

    try:
        portfolio_snapshot = PortfolioSnapshot.objects.select_for_update().get(
            team_run=team_run,
            id=team_run.portfolio_snapshot_id,
        )
    except PortfolioSnapshot.DoesNotExist:
        _fail("PORTFOLIO_SNAPSHOT_NOT_FOUND", "TeamRun has no pinned PortfolioSnapshot")
    ready_assessments = list(
        ProductPromotionAssessment.objects.select_related("product_snapshot", "mandate")
        .filter(
            team_run=team_run,
            portfolio_snapshot=portfolio_snapshot,
            status=ProductPromotionStatus.READY,
        )
        .order_by("product_snapshot__model_number", "id")
    )
    if len(ready_assessments) != EXPECTED_READY_PROPOSAL_COUNT:
        _fail("READY_ASSESSMENT_SET_INVALID", "TeamRun must contain exactly six READY assessments")
    ready_snapshot_ids = {assessment.product_snapshot_id for assessment in ready_assessments}
    if None in ready_snapshot_ids or len(ready_snapshot_ids) != len(ready_assessments):
        _fail("READY_ASSESSMENT_LINEAGE_INVALID", "READY assessments must bind unique snapshots")

    artifacts = list(
        AgentArtifact.objects.select_for_update()
        .select_related("work_item", "team_run")
        .filter(id__in=artifact_ids)
    )
    if len(artifacts) != len(artifact_ids):
        _fail("ARTIFACT_NOT_FOUND", "one or more application artifacts were not found")
    by_id = {artifact.id: artifact for artifact in artifacts}
    for artifact in artifacts:
        _validate_artifact_context(artifact, team_run)
    strategist = by_id[portfolio_strategist_artifact_id]
    market = by_id[market_research_artifact_id]
    risk = by_id[risk_review_artifact_id]
    lead = by_id[growth_lead_artifact_id]
    strategist_output, market_output, risk_output, lead_output = _validate_common_lineage(
        strategist, market, risk, lead
    )
    proposal_reviews = _validate_proposal_set_lineage(
        strategist,
        strategist_output,
        market_output,
        risk_output,
        lead_output,
        ready_assessments,
        portfolio_snapshot,
    )
    agent_recommendation = lead_output.selected_proposal_key

    evaluated: list[
        tuple[ProductMarketDecision, ProductPromotionAssessment, tuple[AgentArtifact, ...]]
    ] = []
    for assessment in ready_assessments:
        if assessment.product_snapshot is None:
            _fail("PROPOSAL_PRODUCT_NOT_READY", "READY assessment has no ProductSnapshot")
        snapshot = assessment.product_snapshot
        proposal = build_reproducible_sintera_ready_proposal(assessment)
        artifact_review = proposal_reviews[assessment.id]
        proposal = proposal.model_copy(
            update={
                "gate_inputs": proposal.gate_inputs.model_copy(
                    update={"direct_procurement_chain": artifact_review.market_gate}
                ),
                "reason_codes": tuple(
                    (*proposal.reason_codes, f"AGENT_PROPOSAL_KEY_{artifact_review.proposal_key}")
                ),
            }
        )
        if (
            UUID(proposal.catalog_product_id) != snapshot.catalog_product_id
            or UUID(proposal.growth_product_snapshot_id) != snapshot.id
            or frozenset(proposal.supporting_evidence)
            != frozenset(proposal_lineage_refs(assessment))
        ):
            _fail("PROPOSAL_LINEAGE_MISMATCH", "generated proposal refs drifted")
        decision = evaluate_product_market_proposal(
            proposal,
            product_readiness=PromotionReadinessStatus.READY,
            mandate_regions=mandate_regions,
            mandate_channels=mandate_channels,
            mandate_account_types=mandate_account_types,
            direct_account_type_allowlist=direct_account_type_allowlist_for_product(snapshot),
            blocked_regions=blocked_regions,
            blocked_industries=blocked_industries,
            proposal_risk_outcome=artifact_review.risk_outcome,
        )
        evaluated.append((decision, assessment, (strategist, market, risk, lead)))

    # This pure deterministic choice is intentionally made without consulting the
    # Growth Lead's selected_proposal_key.  The Agent recommendation remains audit data.
    selected_decision = select_one_hypothesis(tuple(item[0] for item in evaluated))

    created_hypotheses = 0
    created_applications = 0
    persisted: list[tuple[ProductMarketHypothesis, ProductMarketDecision]] = []
    for decision, assessment, lineage in evaluated:
        expected = _hypothesis_values(
            team_run=team_run,
            team=team,
            mandate=mandate,
            portfolio_snapshot=portfolio_snapshot,
            assessment=assessment,
            decision=decision,
            source_artifacts=lineage,
        )
        hypothesis = (
            ProductMarketHypothesis.objects.select_for_update()
            .filter(
                team=team,
                execution_mode=team_run.execution_mode,
                scenario=scenario,
                content_hash=expected["content_hash"],
            )
            .first()
        )
        if hypothesis is None:
            hypothesis = ProductMarketHypothesis(**expected)
            hypothesis.full_clean()
            hypothesis.save()
            created_hypotheses += 1
        else:
            _assert_existing_hypothesis(
                hypothesis,
                expected,
                decision_status=decision.status.value,
            )
        for artifact in lineage:
            created_applications += int(
                _persist_artifact_application(artifact=artifact, hypothesis=hypothesis)
            )
        persisted.append((hypothesis, decision))

    selected_hypothesis = next(
        hypothesis
        for hypothesis, decision in persisted
        if decision.proposal_fingerprint == selected_decision.proposal_fingerprint
    )
    conflicting_selection = (
        ProductMarketHypothesis.objects.select_for_update()
        .filter(
            team=team,
            execution_mode=team_run.execution_mode,
            scenario=scenario,
            status__in=[
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
            ],
        )
        .exclude(id=selected_hypothesis.id)
        .first()
    )
    if conflicting_selection is not None:
        _fail("EXISTING_SELECTION_CONFLICT", "another hypothesis already owns the selection")
    rationale = {
        "decision_authority": "DETERMINISTIC_APPLICATION_SERVICE",
        "application_service_version": HYPOTHESIS_APPLICATION_SERVICE_VERSION,
        "reason_codes": ["TOP_ELIGIBLE_DETERMINISTIC_RANKING"],
        "ranking": {
            "score": selected_decision.score,
            "confidence": selected_decision.proposal.confidence,
            "proposal_fingerprint": selected_decision.proposal_fingerprint,
        },
        "agent_recommendation": agent_recommendation,
        "agent_recommendation_binding": "NON_BINDING",
        "growth_lead_artifact_id": str(lead.id),
    }
    if selected_hypothesis.status == ProductMarketHypothesisStatus.SELECTED:
        if selected_hypothesis.selection_rationale != rationale:
            _fail("SELECTION_IDEMPOTENCY_CONFLICT", "selected rationale drifted on retry")
    elif selected_hypothesis.status == ProductMarketHypothesisStatus.ELIGIBLE:
        selected_hypothesis.status = ProductMarketHypothesisStatus.SELECTED
        selected_hypothesis.selection_rationale = rationale
        selected_hypothesis.save(update_fields=["status", "selection_rationale", "updated_at"])
    else:
        _fail("SELECTED_HYPOTHESIS_NOT_ELIGIBLE", "deterministic winner is not ELIGIBLE")

    backlog = (
        OpportunityBacklogItem.objects.select_for_update()
        .filter(hypothesis=selected_hypothesis)
        .first()
    )
    created_backlog = False
    if backlog is None:
        backlog = OpportunityBacklogItem(
            organization=team_run.organization,
            execution_mode=team_run.execution_mode,
            correlation_id=team_run.correlation_id,
            simulation=team_run.simulation,
            scenario=scenario,
            team=team,
            hypothesis=selected_hypothesis,
            priority=selected_decision.score,
            priority_reason_codes=["TOP_ELIGIBLE_DETERMINISTIC_RANKING"],
            blocked_reason_codes=[],
            last_team_run=team_run,
        )
        backlog.full_clean()
        backlog.save()
        created_backlog = True
    elif (
        backlog.team_id != team.id
        or backlog.organization_id != team_run.organization_id
        or backlog.execution_mode != team_run.execution_mode
        or backlog.simulation != team_run.simulation
        or backlog.scenario_id != team_run.scenario_id
        or backlog.last_team_run_id != team_run.id
        or backlog.priority != selected_decision.score
        or backlog.priority_reason_codes != ["TOP_ELIGIBLE_DETERMINISTIC_RANKING"]
        or backlog.blocked_reason_codes
    ):
        _fail("BACKLOG_IDEMPOTENCY_CONFLICT", "existing opportunity backlog item drifted")

    ordered = sorted(
        persisted,
        key=lambda item: (
            -item[1].score,
            -item[1].proposal.confidence,
            item[1].proposal_fingerprint,
        ),
    )
    return HypothesisApplicationResult(
        team_run_id=team_run.id,
        portfolio_snapshot_id=portfolio_snapshot.id,
        hypothesis_ids=tuple(item[0].id for item in ordered),
        selected_hypothesis_id=selected_hypothesis.id,
        opportunity_backlog_item_id=backlog.id,
        decisions=tuple(
            HypothesisDecisionSummary(
                hypothesis_id=hypothesis.id,
                product_snapshot_id=hypothesis.product_snapshot_id,
                model_number=hypothesis.product_snapshot.model_number,
                status=hypothesis.status,
                score=decision.score,
                proposal_fingerprint=decision.proposal_fingerprint,
                reason_codes=decision.reason_codes,
            )
            for hypothesis, decision in ordered
        ),
        created_hypothesis_count=created_hypotheses,
        created_artifact_application_count=created_applications,
        created_backlog_item=created_backlog,
        agent_recommendation=agent_recommendation,
    )
