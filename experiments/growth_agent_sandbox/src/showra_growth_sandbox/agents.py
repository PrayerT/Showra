"""Deterministic PydanticAI agents used to validate orchestration boundaries."""

from datetime import timedelta

from pydantic_ai import Agent, models
from pydantic_ai.durable_exec.temporal import TemporalDurability
from pydantic_ai.models.test import TestModel
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from .contracts import (
    GrowthDecision,
    MarketResearchReport,
    ProductMarketHypothesis,
    RiskReview,
)

# The sandbox must fail closed if a non-test model is introduced accidentally.
models.ALLOW_MODEL_REQUESTS = False


def _temporal_durability() -> TemporalDurability:
    """Give every agent activity an explicit, bounded retry policy."""

    activity_config: ActivityConfig = {
        "start_to_close_timeout": timedelta(seconds=10),
        "retry_policy": RetryPolicy(
            initial_interval=timedelta(milliseconds=10),
            backoff_coefficient=1.0,
            maximum_interval=timedelta(milliseconds=10),
            maximum_attempts=3,
        ),
    }
    return TemporalDurability(activity_config=activity_config)


portfolio_strategist = Agent(
    TestModel(
        model_name="showra-sandbox-portfolio-strategist-v1",
        custom_output_args={
            "product_id": "pm-gear-001",
            "application": "无刷电钻行星齿轮箱",
            "downstream_industry": "电动工具",
            "account_type": "电动工具 OEM",
            "region": "江苏",
            "value_proposition": "粉末冶金齿轮的 DFM 与量产降本",
            "fact_refs": ["catalog:pm-gear-001:v7:approved-claim-1"],
            "assumptions": ["目标企业的具体齿形、扭矩和寿命要求仍需图纸确认"],
        },
    ),
    output_type=ProductMarketHypothesis,
    name="portfolio_strategist_v1",
    instructions="从获准产品组合中提出一个直接采购链路清晰的产品市场假设。",
    capabilities=[_temporal_durability()],
)


market_researcher = Agent(
    TestModel(
        model_name="showra-sandbox-market-researcher-v1",
        custom_output_args={
            "hypothesis_product_id": "pm-gear-001",
            "direct_customer_reason": "电动工具 OEM 直接采购齿轮组件，产业链层级匹配。",
            "accounts": [
                {
                    "account_id": "acct-jiangsu-tool-001",
                    "company_name": "江苏锐虎机电有限公司（模拟）",
                    "account_type": "电动工具 OEM",
                    "region": "江苏",
                    "public_channel": "bd@example.invalid",
                    "evidence_refs": ["simulation-search:account-001:v1"],
                }
            ],
            "unknowns": ["尚未确认目标齿轮图纸及年度用量"],
        },
    ),
    output_type=MarketResearchReport,
    name="market_researcher_v1",
    instructions="研究产品市场假设，只返回带模拟证据的直接客户企业。",
    capabilities=[_temporal_durability()],
)


risk_reviewer = Agent(
    TestModel(
        model_name="showra-sandbox-risk-reviewer-v1",
        custom_output_args={
            "decision": "ALLOW_DRY_RUN",
            "reason_codes": [
                "DIRECT_CUSTOMER_TYPE",
                "APPROVED_CLAIMS_ONLY",
                "SIMULATION_CHANNEL_ONLY",
            ],
            "allowed_claim_refs": ["catalog:pm-gear-001:v7:approved-claim-1"],
            "blocked_claims": ["价格承诺", "交期承诺", "最终技术适配承诺"],
        },
    ),
    output_type=RiskReview,
    name="risk_reviewer_v1",
    instructions="审查事实、产业链、渠道和承诺边界；只能批准模拟运行。",
    capabilities=[_temporal_durability()],
)


growth_lead = Agent(
    TestModel(
        model_name="showra-sandbox-growth-lead-v1",
        custom_output_args={
            "action": "RUN_ONE_ACCOUNT_DRY_RUN",
            "selected_product_id": "pm-gear-001",
            "selected_account_id": "acct-jiangsu-tool-001",
            "rationale": "直接采购链路成立，公开企业渠道存在，且仅使用批准 Claim。",
            "requires_human": False,
        },
    ),
    output_type=GrowthDecision,
    name="growth_lead_v1",
    instructions="综合结构化研究和风险产物，决定是否运行一个受控模拟旅程。",
    capabilities=[_temporal_durability()],
)


TEAM_AGENTS = [
    portfolio_strategist,
    market_researcher,
    risk_reviewer,
    growth_lead,
]
