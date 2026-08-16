"""One-request SPU-selection agent for a dedicated 产品图册.

The account-research agent already froze a research scope (product/application
terms + application scenario + target account type).  This module asks a real
model to pick the *relevant* catalog products for that target from an ordered
candidate list, and returns only ordinal choices — the deterministic caller maps
them back to Catalog snapshot ids.  The model cannot invent products, write free
copy, or grant any delivery/send capability.
"""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings

from .llm import real_model_or

SPU_SELECTION_AGENT_V1 = "showra_growth_spu_selection_agent_v1"
SPU_SELECTION_MODEL_V1 = "showra-spu-selection-regression-v1"

_Ordinal = Annotated[int, Field(ge=1)]
_BoundedRationale = Annotated[str, Field(min_length=1, max_length=240)]


class SpuCandidateV1(BaseModel):
    model_config = ConfigDict(frozen=True)

    ordinal: _Ordinal
    snapshot_id: str
    name: str
    category: str
    model_number: str


class SpuSelectionInputV1(BaseModel):
    model_config = ConfigDict(frozen=True)

    research_scope: str
    products: tuple[SpuCandidateV1, ...]


class SpuSelectionDecisionV1(BaseModel):
    model_config = ConfigDict(frozen=True)

    selected_ordinals: tuple[_Ordinal, ...]
    rationale: _BoundedRationale

    @model_validator(mode="after")
    def unique_and_bounded(self) -> SpuSelectionDecisionV1:
        if len(self.selected_ordinals) != len(set(self.selected_ordinals)):
            raise ValueError("selected_ordinals must be unique")
        if len(self.selected_ordinals) > 60:
            raise ValueError("selected_ordinals must not exceed 60 products")
        return self


SPU_SELECTION_INSTRUCTIONS_V1 = (
    "你是 Showra 的 SPU 选择代理。给定目标企业的研究范围（产品词、应用词、应用场景、"
    "目标客户类型）与一个有序候选产品列表，为这张专属产品图册选品。规则："
    "① 必须包含与产品词精确匹配的产品（锚定，排最前）；"
    "② 再包含与应用词、应用场景相关的产品（应用相关，按相关性从高到低排序）；"
    "③ 排除与产品词和应用词都无关的产品。"
    "你只能返回候选列表里的序号（selected_ordinals），不得编造产品、不得写产品正文、"
    "不得加入不在候选列表里的产品，也不得把相关性判断当作事实或发送许可。"
)


def _prompt(messages: list[ModelMessage]) -> dict:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    value = json.loads(part.content)
                    if isinstance(value, dict):
                        return value
    raise ValueError("spu selection input is missing")


def _response(info: AgentInfo, decision: SpuSelectionDecisionV1) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("spu selection requires one output tool")
    tool = info.output_tools[0]
    return ModelResponse(
        parts=[
            ToolCallPart(
                tool.name,
                decision.model_dump(mode="json"),
                tool_call_id=f"spu_selection__{tool.name}",
            )
        ]
    )


def _regression_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    content_input = SpuSelectionInputV1.model_validate(_prompt(messages))
    return _response(
        info,
        SpuSelectionDecisionV1(
            selected_ordinals=tuple(item.ordinal for item in content_input.products),
            rationale="回归模型默认选择全部候选产品（仅用于离线回归）。",
        ),
    )


spu_selection_regression_model_v1 = FunctionModel(
    _regression_model,
    model_name=SPU_SELECTION_MODEL_V1,
)

spu_selection_agent_v1 = Agent(
    real_model_or(spu_selection_regression_model_v1),
    output_type=SpuSelectionDecisionV1,
    name=SPU_SELECTION_AGENT_V1,
    instructions=SPU_SELECTION_INSTRUCTIONS_V1,
    model_settings=ModelSettings(temperature=0.0, max_tokens=256),
    tools=(),
    retries=0,
)


def _research_scope_text(scope: dict) -> str:
    parts = [
        f"产品词：{'、'.join(scope.get('product_terms') or [])}",
        f"应用词：{'、'.join(scope.get('application_terms') or [])}",
        f"应用场景：{scope.get('application_scenario') or '未指定'}",
        f"目标客户类型：{scope.get('target_account_type') or '未指定'}",
    ]
    return "；".join(parts)


def generate_spu_selection(payload: dict) -> dict:
    """Return selected ids + rationale + model lineage for the 产品图册."""
    scope = payload.get("research_scope") or {}
    candidates = [
        SpuCandidateV1(
            ordinal=index + 1,
            snapshot_id=str(item["snapshot_id"]),
            name=str(item.get("name") or ""),
            category=str(item.get("category") or "未分类"),
            model_number=str(item.get("model_number") or ""),
        )
        for index, item in enumerate(payload.get("products") or [])
    ]
    content_input = SpuSelectionInputV1(
        research_scope=_research_scope_text(scope),
        products=tuple(candidates),
    )
    result = spu_selection_agent_v1.run_sync(
        json.dumps(content_input.model_dump(mode="json"), ensure_ascii=False),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )
    decision = result.output
    by_ordinal = {item.ordinal: item for item in candidates}
    selected_ids = tuple(
        by_ordinal[ordinal].snapshot_id for ordinal in decision.selected_ordinals
    )
    return {
        "selected_snapshot_ids": selected_ids,
        "rationale": decision.rationale,
        "model_provider": "dashscope",
        "model_name": "qwen-plus",
        "model_request_count": 1,
    }


__all__ = [
    "SpuSelectionDecisionV1",
    "SpuSelectionInputV1",
    "generate_spu_selection",
    "spu_selection_agent_v1",
]
