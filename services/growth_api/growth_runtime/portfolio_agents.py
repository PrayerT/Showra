"""Fixed local-only PydanticAI roster for Slice 2 OFFLINE_REPLAY.

The models are deterministic ``TestModel``/``FunctionModel`` instances. They
have no tools and can only return bounded Pydantic outputs. Customer, Catalog,
page, channel, and search providers are intentionally absent.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.durable_exec.temporal import TemporalDurability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from .llm import real_model_or
from .portfolio_contracts import (
    GrowthLeadOutputV1,
    MarketResearchOutputV1,
    PortfolioStrategistOutputV1,
    RiskReviewOutputV1,
)
from .portfolio_names import (
    GROWTH_LEAD_AGENT_V1,
    MARKET_RESEARCHER_AGENT_V1,
    PORTFOLIO_STRATEGIST_AGENT_V1,
    RISK_REVIEWER_AGENT_V1,
)

PORTFOLIO_AGENT_ACTIVITY_CONFIG: ActivityConfig = {
    "schedule_to_close_timeout": timedelta(seconds=20),
    "start_to_close_timeout": timedelta(seconds=10),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(milliseconds=100),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=1),
        maximum_attempts=2,
    ),
}


def _durability(agent_name: str) -> TemporalDurability:
    return TemporalDurability(
        name=agent_name,
        activity_config=PORTFOLIO_AGENT_ACTIVITY_CONFIG,
    )


def _last_structured_prompt(messages: list[ModelMessage]) -> dict[str, Any]:
    for message in reversed(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part in reversed(message.parts):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                value = json.loads(part.content)
                if not isinstance(value, dict):
                    raise ValueError("portfolio agent input must be a JSON object")
                return value
    raise ValueError("portfolio agent input prompt is missing")


def _tool_response(info: AgentInfo, payload: dict[str, Any]) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("portfolio agents require exactly one structured output tool")
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                payload,
                tool_call_id=f"portfolio_output__{info.output_tools[0].name}",
            )
        ]
    )


def _risk_review_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = _last_structured_prompt(messages)
    policy_ref = str(prompt["policy_bundle_ref"]).lower()
    if "block" in policy_ref:
        decision = "BLOCK"
        reason_codes = ["POLICY_BUNDLE_BLOCKED"]
        artifact_payload_ref = "risk-review-payload:block:v1"
        artifact_payload_hash = "8" * 64
    elif "review" in policy_ref:
        decision = "REVIEW"
        reason_codes = ["POLICY_REQUIRES_HUMAN_REVIEW"]
        artifact_payload_ref = "risk-review-payload:review:v1"
        artifact_payload_hash = "9" * 64
    else:
        decision = "ALLOW"
        reason_codes = [
            "DIRECT_CUSTOMER_GATE_PASSED",
            "OFFLINE_REPLAY_ONLY",
            "NO_EXTERNAL_PROVIDER_CAPABILITY",
        ]
        artifact_payload_ref = "risk-review-payload:allow:v1"
        artifact_payload_hash = "7" * 64
    return _tool_response(
        info,
        {
            "schema_version": "showra.growth.risk-review-output.v1",
            "proposal_set_ref": prompt["proposal_set_ref"],
            "artifact_payload_ref": artifact_payload_ref,
            "artifact_payload_hash": artifact_payload_hash,
            "decision": decision,
            "proposal_reviews": [
                {
                    "proposal_key": proposal_key,
                    "decision": decision,
                    "reason_codes": reason_codes,
                }
                for proposal_key in prompt["proposal_keys"]
            ],
            "reason_codes": reason_codes,
            "prohibited_claim_count": 0,
            "provider_call_count": 0,
            "external_side_effect_count": 0,
        },
    )


def _portfolio_strategist_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = _last_structured_prompt(messages)
    candidates = prompt["eligible_candidates"]
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("portfolio strategist requires an eligible candidate set")
    proposal_set_ref = f"proposal-set:{prompt['eligible_candidate_set_ref'].rsplit(':', 1)[-1]}"
    proposals = []
    for candidate in candidates:
        product_ref = str(candidate["product_snapshot_ref"])
        assessment_ref = str(candidate["promotion_assessment_ref"])
        proposals.append(
            {
                "proposal_key": f"proposal:{product_ref.rsplit(':', 1)[-1]}",
                "catalog_product_ref": candidate["catalog_product_ref"],
                "product_snapshot_ref": product_ref,
                "promotion_assessment_ref": assessment_ref,
                "market_definition_ref": prompt["market_brief_ref"],
                "market_definition_hash": prompt["market_brief_hash"],
                "supporting_evidence_refs": [
                    assessment_ref,
                    prompt["assessment_set_ref"],
                ],
                "reason_codes": ["READY_PRODUCT_CANDIDATE"],
                "assumption_codes": ["TARGET_REQUIREMENTS_REQUIRE_CONFIRMATION"],
                "unknown_codes": ["ACCOUNT_DEMAND_UNKNOWN"],
            }
        )
    return _tool_response(
        info,
        {
            "schema_version": "showra.growth.portfolio-strategist-output.v1",
            "proposal_set_ref": proposal_set_ref,
            "artifact_payload_ref": "hypothesis-proposal-set:sintera-ready:v1",
            "artifact_payload_hash": "5" * 64,
            "proposals": proposals,
            "reason_codes": [
                "READY_PRODUCT_SET_RECEIVED",
                "DETERMINISTIC_APPLICATION_REQUIRED",
            ],
        },
    )


def _market_research_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = _last_structured_prompt(messages)
    return _tool_response(
        info,
        {
            "schema_version": "showra.growth.market-research-output.v1",
            "proposal_set_ref": prompt["proposal_set_ref"],
            "artifact_payload_ref": "market-research-payload:proposal-set:v1",
            "artifact_payload_hash": "b" * 64,
            "direct_customer_gate": "PASS",
            "proposal_reviews": [
                {
                    "proposal_key": proposal["proposal_key"],
                    "direct_customer_gate": "PASS",
                    "evidence_refs": [proposal["market_definition_ref"]],
                    "reason_codes": ["DIRECT_COMPONENT_PROCUREMENT_CHAIN"],
                    "unknown_codes": ["BUYER_SPECIFICATION_UNKNOWN"],
                }
                for proposal in prompt["proposals"]
            ],
            "reason_codes": [
                "DIRECT_COMPONENT_PROCUREMENT_CHAIN",
                "DETERMINISTIC_PRODUCT_RULES_REQUIRED",
            ],
            "account_research_count": 0,
            "provider_call_count": 0,
        },
    )


def _growth_lead_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    prompt = _last_structured_prompt(messages)
    return _tool_response(
        info,
        {
            "schema_version": "showra.growth.growth-lead-output.v1",
            "artifact_payload_ref": "next-action-payload:select:v1",
            "artifact_payload_hash": "a" * 64,
            "decision": "SELECT",
            "selected_proposal_key": prompt["proposal_keys"][0],
            "reason_codes": [
                "ELIGIBLE_PRODUCT_SELECTED",
                "DIRECT_CUSTOMER_GATE_PASSED",
                "RISK_REVIEW_ALLOWED",
                "APPLICATION_SERVICE_REQUIRED",
            ],
            "requires_application_service": True,
            "hypothesis_write_count": 0,
            "state_transition_count": 0,
            "budget_mutation_count": 0,
            "provider_call_count": 0,
            "external_side_effect_count": 0,
        },
    )


portfolio_strategist_agent = Agent(
    real_model_or(
        FunctionModel(
            _portfolio_strategist_model,
            model_name="showra-growth-portfolio-strategist-offline-v1",
        ),
    ),
    output_type=PortfolioStrategistOutputV1,
    name=PORTFOLIO_STRATEGIST_AGENT_V1,
    instructions=(
        "只根据输入引用提出有界产品市场假设集合。不得读取文件、访问网络、调用 Provider、"
        "修改 Catalog、创建 Hypothesis 或调整预算。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PORTFOLIO_STRATEGIST_AGENT_V1)],
)


market_researcher_agent = Agent(
    real_model_or(
        FunctionModel(
            _market_research_model,
            model_name="showra-growth-market-researcher-offline-v1",
        ),
    ),
    output_type=MarketResearchOutputV1,
    name=MARKET_RESEARCHER_AGENT_V1,
    instructions=(
        "只审查产品到直接客户类型的产业链依据。不得搜索企业、调用 Provider、生成联系人"
        "或把假设升级为事实。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(MARKET_RESEARCHER_AGENT_V1)],
)


risk_reviewer_agent = Agent(
    # 保持确定性：BLOCK/REVIEW/ALLOW 是发送门槛输入，不允许真实模型覆盖。
    FunctionModel(
        _risk_review_model,
        model_name="showra-growth-risk-reviewer-offline-v1",
    ),
    output_type=RiskReviewOutputV1,
    name=RISK_REVIEWER_AGENT_V1,
    instructions=(
        "只根据固定 policy bundle 引用输出 ALLOW、BLOCK 或 REVIEW。不得覆盖门槛、"
        "调用 Provider、写业务状态或产生客户侧副作用。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(RISK_REVIEWER_AGENT_V1)],
)


growth_lead_agent = Agent(
    real_model_or(
        FunctionModel(
            _growth_lead_model,
            model_name="showra-growth-growth-lead-offline-v1",
        ),
    ),
    output_type=GrowthLeadOutputV1,
    name=GROWTH_LEAD_AGENT_V1,
    instructions=(
        "综合三个不可变 Artifact 引用，只提出下一动作。不得创建 ProductMarketHypothesis、"
        "变更状态、调整预算或调用任何外部 Provider。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(GROWTH_LEAD_AGENT_V1)],
)


PORTFOLIO_OFFLINE_AGENTS = (
    portfolio_strategist_agent,
    market_researcher_agent,
    risk_reviewer_agent,
    growth_lead_agent,
)
