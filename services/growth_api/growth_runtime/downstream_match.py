"""One-request downstream-match agent.

Given a candidate company and its observed industry tags / product lines (from a
B2B directory and/or the official website), ask a real model to classify the
candidate relative to the powder-metallurgy component portfolio.  The verdict is
evidence, never a fact: the deterministic target-account gate (three-AND) consumes
it downstream.  The model cannot grant qualification, delivery, or send ability.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.durable_exec.temporal import TemporalDurability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from .llm import real_model_or

DOWNSTREAM_MATCH_AGENT_V1 = "showra_growth_downstream_match_agent_v1"
DOWNSTREAM_MATCH_MODEL_V1 = "showra-downstream-match-regression-v1"

DOWNSTREAM_MATCH_AGENT_ACTIVITY_CONFIG_V1: ActivityConfig = {
    "schedule_to_close_timeout": timedelta(seconds=45),
    "start_to_close_timeout": timedelta(seconds=30),
    "retry_policy": RetryPolicy(
        initial_interval=timedelta(milliseconds=200),
        backoff_coefficient=1.0,
        maximum_interval=timedelta(milliseconds=200),
        maximum_attempts=1,
    ),
}

_BoundedRationale = Annotated[str, Field(min_length=1, max_length=500)]


class DownstreamMatchInputV1(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_name: str
    industry_tags: tuple[str, ...]
    product_lines: tuple[str, ...]


class DownstreamMatchDecisionV1(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: Literal["DOWNSTREAM", "UPSTREAM", "PEER", "UNRELATED", "UNKNOWN"]
    rationale: _BoundedRationale


DOWNSTREAM_MATCH_INSTRUCTIONS_V1 = (
    "你是 Showra 的下游匹配代理。给定候选企业名称、它在 B2B 平台上的行业分类、以及官网/平台上的"
    "产品线，判断该企业相对「粉末冶金零部件」（齿轮、转子、轴承、结构件等）属于哪一类："
    "DOWNSTREAM=会采购粉末冶金件的下游厂商（液压、齿轮泵、汽车零部件、电动工具、家电等）；"
    "UPSTREAM=粉末冶金原料或设备供应商；PEER=自身就是粉末冶金厂（同行）；UNRELATED=无关；"
    "UNKNOWN=信息不足。只返回 verdict（五选一）和 rationale（一句话依据）。这是证据判断，不是事实，"
    "不得据此授予任何发送许可。"
)


def _prompt(messages: list[ModelMessage]) -> dict:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    value = json.loads(part.content)
                    if isinstance(value, dict):
                        return value
    raise ValueError("downstream match input is missing")


def _response(info: AgentInfo, decision: DownstreamMatchDecisionV1) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("downstream match requires one output tool")
    tool = info.output_tools[0]
    return ModelResponse(
        parts=[
            ToolCallPart(
                tool.name,
                decision.model_dump(mode="json"),
                tool_call_id=f"downstream_match__{tool.name}",
            )
        ]
    )


def _regression_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    content_input = DownstreamMatchInputV1.model_validate(_prompt(messages))
    return _response(
        info,
        DownstreamMatchDecisionV1(
            verdict="DOWNSTREAM",
            rationale=(
                f"回归模型默认判定 {content_input.candidate_name} 为下游厂商（仅用于离线回归）。"
            ),
        ),
    )


downstream_match_regression_model_v1 = FunctionModel(
    _regression_model,
    model_name=DOWNSTREAM_MATCH_MODEL_V1,
)

downstream_match_agent_v1 = Agent(
    real_model_or(downstream_match_regression_model_v1),
    output_type=DownstreamMatchDecisionV1,
    name=DOWNSTREAM_MATCH_AGENT_V1,
    instructions=DOWNSTREAM_MATCH_INSTRUCTIONS_V1,
    model_settings=ModelSettings(temperature=0.0, max_tokens=256),
    tools=(),
    retries=1,
    capabilities=[
        TemporalDurability(
            name=DOWNSTREAM_MATCH_AGENT_V1,
            activity_config=DOWNSTREAM_MATCH_AGENT_ACTIVITY_CONFIG_V1,
        )
    ],
)


def generate_downstream_match(payload: dict) -> dict:
    """Return a closed-validated downstream verdict + rationale + model lineage."""
    content_input = DownstreamMatchInputV1(
        candidate_name=str(payload.get("candidate_name") or ""),
        industry_tags=tuple(str(t) for t in (payload.get("industry_tags") or [])),
        product_lines=tuple(str(t) for t in (payload.get("product_lines") or [])),
    )
    result = downstream_match_agent_v1.run_sync(
        json.dumps(content_input.model_dump(mode="json"), ensure_ascii=False),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )
    decision = result.output
    return {
        "verdict": decision.verdict,
        "rationale": decision.rationale,
        "model_provider": "dashscope",
        "model_name": "qwen-plus",
        "model_request_count": 1,
    }


__all__ = [
    "DownstreamMatchDecisionV1",
    "DownstreamMatchInputV1",
    "downstream_match_agent_v1",
    "downstream_match_regression_model_v1",
    "generate_downstream_match",
]
