"""Dedicated no-tool ContentSpecialist for a ControlledPrivatePageCase."""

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
from pydantic_ai.settings import ModelSettings
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from .controlled_private_page_content_contracts import (
    ControlledPrivatePageContentInputV1,
)
from .controlled_private_page_model_manifest import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_INSTRUCTIONS_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_NAME_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_SETTINGS_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1,
)
from .live_page_content_contracts import LandingSemanticDecisionV1
from .llm import real_model_or

CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1 = CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1
CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1 = (
    CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_NAME_V1
)

_ACTIVITY_CONFIG: ActivityConfig = {
    "schedule_to_close_timeout": timedelta(seconds=75),
    "start_to_close_timeout": timedelta(seconds=60),
    "retry_policy": RetryPolicy(maximum_attempts=1),
}


def _prompt(messages: list[ModelMessage]) -> dict[str, Any]:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    value = json.loads(part.content)
                    if isinstance(value, dict):
                        return value
    raise ValueError("controlled PageCase ContentSpecialist input is missing")


def _response(info: AgentInfo, decision: LandingSemanticDecisionV1) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("controlled PageCase ContentSpecialist requires one output tool")
    tool = info.output_tools[0]
    return ModelResponse(
        parts=[
            ToolCallPart(
                tool.name,
                decision.model_dump(mode="json"),
                tool_call_id=f"controlled_page_case_output__{tool.name}",
            )
        ]
    )


def _regression_model(
    messages: list[ModelMessage],
    info: AgentInfo,
) -> ModelResponse:
    content_input = ControlledPrivatePageContentInputV1.model_validate(_prompt(messages))
    return _response(
        info,
        LandingSemanticDecisionV1(
            selected_claim_ordinals=tuple(item.ordinal for item in content_input.approved_claims),
            page_emphasis=content_input.allowed_page_emphases[0],
            cta_intent=content_input.allowed_cta_intents[0],
            unknown_disclosure=content_input.allowed_unknown_disclosures[0],
        ),
    )


controlled_private_page_content_regression_model_v1 = FunctionModel(
    _regression_model,
    model_name=CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1,
)


controlled_private_page_content_specialist_agent_v1 = Agent(
    real_model_or(controlled_private_page_content_regression_model_v1),
    output_type=LandingSemanticDecisionV1,
    name=CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    instructions=CONTROLLED_PRIVATE_PAGE_CONTENT_INSTRUCTIONS_V1,
    model_settings=ModelSettings(**CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_SETTINGS_V1),
    tools=(),
    retries=0,
    capabilities=[
        TemporalDurability(
            name=CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
            activity_config=_ACTIVITY_CONFIG,
        )
    ],
)


__all__ = [
    "CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1",
    "controlled_private_page_content_regression_model_v1",
    "controlled_private_page_content_specialist_agent_v1",
]
