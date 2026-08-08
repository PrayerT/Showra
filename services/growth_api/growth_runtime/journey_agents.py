"""Fixed four-role PydanticAI roster for Slice 3 OFFLINE_REPLAY."""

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

from .journey_contracts import JourneyAgentProposalV1
from .journey_names import (
    ACCOUNT_RESEARCHER_AGENT_V1,
    CONTENT_SPECIALIST_AGENT_V1,
    ENGAGEMENT_AGENT_V1,
    EXPERIMENT_MANAGER_AGENT_V1,
)
from .llm import real_model_or

JOURNEY_AGENT_ACTIVITY_CONFIG: ActivityConfig = {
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
    return TemporalDurability(name=agent_name, activity_config=JOURNEY_AGENT_ACTIVITY_CONFIG)


def _last_prompt(messages: list[ModelMessage]) -> dict[str, Any]:
    for message in reversed(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part in reversed(message.parts):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                value = json.loads(part.content)
                if isinstance(value, dict):
                    return value
    raise ValueError("journey agent input prompt is missing")


def _response(info: AgentInfo, payload: dict[str, Any]) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("journey agents require one structured output tool")
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                payload,
                tool_call_id=f"journey_output__{info.output_tools[0].name}",
            )
        ]
    )


def _proposal_model(
    *,
    role: str,
    artifact_type: str,
    payload_ref: str,
    payload_hash: str,
    proposed_action: str,
    reason_codes: list[str],
):
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = _last_prompt(messages)
        if not prompt.get("campaign_ref") or not prompt.get("input_set_ref"):
            raise ValueError("journey proposal requires campaign and input-set refs")
        return _response(
            info,
            {
                "schema_version": "showra.growth.journey-agent-proposal.v1",
                "role": role,
                "artifact_type": artifact_type,
                "artifact_payload_ref": payload_ref,
                "artifact_payload_hash": payload_hash,
                "proposed_action": proposed_action,
                "reason_codes": reason_codes,
                "requires_application_service": True,
                "domain_write_count": 0,
                "provider_send_count": 0,
                "external_side_effect_count": 0,
            },
        )

    return model


account_researcher_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="ACCOUNT_RESEARCHER",
                artifact_type="ACCOUNT_RESEARCH_PROPOSAL",
                payload_ref="journey-account-research:sintera-slice3:v1",
                payload_hash="1" * 64,
                proposed_action="DISCOVER_AND_SCREEN",
                reason_codes=[
                    "EVIDENCE_BACKED_ACCOUNT_RESEARCH_PROPOSED",
                    "DETERMINISTIC_ACCOUNT_GATES_REQUIRED",
                ],
            ),
            model_name="showra-growth-account-researcher-offline-v1",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=ACCOUNT_RESEARCHER_AGENT_V1,
    instructions=(
        "只提出企业研究建议与证据引用。不得决定最终硬门槛、写 Journey、调用发送 Provider，"
        "不得把模拟数据表述为真实买家。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(ACCOUNT_RESEARCHER_AGENT_V1)],
)

content_specialist_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="CONTENT_SPECIALIST",
                artifact_type="CONTENT_PLAN",
                payload_ref="journey-content-plan:sintera-pm-dfm:v1",
                payload_hash="2" * 64,
                proposed_action="PREPARE_AND_DELIVER",
                reason_codes=[
                    "APPROVED_CLAIM_REFERENCES_ONLY",
                    "DETERMINISTIC_CLAIM_AUDIT_REQUIRED",
                ],
            ),
            model_name="showra-growth-content-specialist-offline-v1",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=CONTENT_SPECIALIST_AGENT_V1,
    instructions=(
        "只根据批准 Claim 引用提出页面和消息计划。不得承诺价格、认证、交期、最终技术适配，"
        "不得发布页面或直接发送。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(CONTENT_SPECIALIST_AGENT_V1)],
)

experiment_manager_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="EXPERIMENT_MANAGER",
                artifact_type="EXPERIMENT_EXECUTION_PLAN",
                payload_ref="journey-followup-plan:one-after-72h:v1",
                payload_hash="3" * 64,
                proposed_action="SCHEDULE_FOLLOWUP",
                reason_codes=[
                    "ONE_FOLLOWUP_AFTER_72H_PROPOSED",
                    "DETERMINISTIC_LIMITS_REQUIRED",
                ],
            ),
            model_name="showra-growth-experiment-manager-offline-v1",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=EXPERIMENT_MANAGER_AGENT_V1,
    instructions=(
        "只提出受 Mandate、预算、截止时间与最大一次跟进约束的执行计划。不得增加预算、"
        "自行转正或调用 Provider。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(EXPERIMENT_MANAGER_AGENT_V1)],
)

engagement_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="ENGAGEMENT_AGENT",
                artifact_type="ENGAGEMENT_PLAN",
                payload_ref="journey-engagement-plan:sintera-slice3:v1",
                payload_hash="4" * 64,
                proposed_action="APPLY_EVENTS_AND_FOLLOWUP",
                reason_codes=[
                    "EVENT_BRANCH_ACTIONS_PROPOSED",
                    "STOP_LATCH_AND_POLICY_APPLICATION_REQUIRED",
                ],
            ),
            model_name="showra-growth-engagement-agent-offline-v1",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=ENGAGEMENT_AGENT_V1,
    instructions=(
        "只解释有来源的行为事件并提出等待、跟进或接管建议。不得自动回复客户、"
        "覆盖退订/投诉、写停止锁或直接发送。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(ENGAGEMENT_AGENT_V1)],
)

JOURNEY_OFFLINE_AGENTS = (
    account_researcher_agent,
    content_specialist_agent,
    experiment_manager_agent,
    engagement_agent,
)
