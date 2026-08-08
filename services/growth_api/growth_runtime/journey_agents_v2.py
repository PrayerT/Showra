"""Fixed proposal-only Agent roster for GrowthProgram Journey contract v2."""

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

from journeys.outcome_decision import OUTCOME_INPUT_SCHEMA_VERSION, propose_outcome_draft

from .journey_contracts import (
    JourneyAgentProposalV1,
    OutcomeRecommendationAction,
    OutcomeRecommendationV1,
)
from .journey_names import (
    PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    PROGRAM_ENGAGEMENT_AGENT_V2,
    PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
    PROGRAM_OUTCOME_AGENT_V2,
)
from .llm import real_model_or

PROGRAM_JOURNEY_AGENT_ACTIVITY_CONFIG_V2: ActivityConfig = {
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
        activity_config=PROGRAM_JOURNEY_AGENT_ACTIVITY_CONFIG_V2,
    )


def _last_prompt(messages: list[ModelMessage]) -> dict[str, Any]:
    for message in reversed(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part in reversed(message.parts):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                value = json.loads(part.content)
                if isinstance(value, dict):
                    return value
    raise ValueError("program journey agent input prompt is missing")


def _response(info: AgentInfo, payload: dict[str, Any]) -> ModelResponse:
    if len(info.output_tools) != 1:
        raise ValueError("program journey agents require one structured output tool")
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                payload,
                tool_call_id=f"program_journey_output__{info.output_tools[0].name}",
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
        if (
            prompt.get("schema_version") != "showra.growth.journey-agent-input.v2"
            or prompt.get("parent_kind") != "GROWTH_PROGRAM"
            or not prompt.get("parent_ref", "").startswith("growth-program:")
            or not prompt.get("parent_fingerprint", "").startswith("sha256:")
            or not prompt.get("campaign_fingerprint", "").startswith("sha256:")
            or not prompt.get("campaign_ref")
            or not prompt.get("program_memory_ref", "").startswith("memory-record:")
            or not prompt.get("program_memory_content_hash", "").startswith("sha256:")
            or not prompt.get("program_memory_version")
            or not prompt.get("program_memory_expires_at")
            or not prompt.get("input_set_ref")
        ):
            raise ValueError("program journey proposal requires campaign and input-set refs")
        return _response(
            info,
            {
                # Proposal v1 is intentionally reusable; the immutable v2 parent
                # fence belongs to the deterministic Activity envelope.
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


program_account_researcher_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="ACCOUNT_RESEARCHER",
                artifact_type="ACCOUNT_RESEARCH_PROPOSAL",
                payload_ref="program-journey-account-research:sintera-slice4:v2",
                payload_hash="5" * 64,
                proposed_action="DISCOVER_AND_SCREEN",
                reason_codes=[
                    "PROGRAM_ACCOUNT_RESEARCH_PROPOSED",
                    "CROSS_CAMPAIGN_SUPPRESSION_REQUIRED",
                ],
            ),
            model_name="showra-growth-program-account-researcher-offline-v2",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    instructions=(
        "只提出 GrowthProgram 下一批企业研究建议。不得绕过跨 Campaign 去重、硬门槛或抑制，"
        "不得把模拟企业表述为真实买家。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2)],
)

program_content_specialist_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="CONTENT_SPECIALIST",
                artifact_type="CONTENT_PLAN",
                payload_ref="program-journey-content-plan:sintera-pm-dfm:v2",
                payload_hash="6" * 64,
                proposed_action="PREPARE_AND_DELIVER",
                reason_codes=[
                    "VALIDATED_PLAYBOOK_REFERENCED",
                    "DETERMINISTIC_CLAIM_AUDIT_REQUIRED",
                ],
            ),
            model_name="showra-growth-program-content-specialist-offline-v2",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    instructions=(
        "只根据已验证 playbook 和批准 Claim 提出页面与消息计划。不得发布、发送或承诺"
        "价格、认证、交期和最终技术适配。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PROGRAM_CONTENT_SPECIALIST_AGENT_V2)],
)

program_experiment_manager_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="EXPERIMENT_MANAGER",
                artifact_type="EXPERIMENT_EXECUTION_PLAN",
                payload_ref="program-journey-followup-plan:one-after-72h:v2",
                payload_hash="7" * 64,
                proposed_action="SCHEDULE_FOLLOWUP",
                reason_codes=[
                    "PROGRAM_REMAINING_CAPS_REQUIRED",
                    "ONE_FOLLOWUP_AFTER_72H_PROPOSED",
                ],
            ),
            model_name="showra-growth-program-experiment-manager-offline-v2",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
    instructions=(
        "只提出 GrowthProgram 剩余额度内的第二批执行计划。不得增加预算、频率、地区或渠道，"
        "不得调用 Provider。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PROGRAM_EXPERIMENT_MANAGER_AGENT_V2)],
)

program_engagement_agent = Agent(
    real_model_or(
        FunctionModel(
            _proposal_model(
                role="ENGAGEMENT_AGENT",
                artifact_type="ENGAGEMENT_PLAN",
                payload_ref="program-journey-engagement-plan:sintera-slice4:v2",
                payload_hash="8" * 64,
                proposed_action="APPLY_EVENTS_AND_FOLLOWUP",
                reason_codes=[
                    "PROGRAM_EVENT_BRANCH_ACTIONS_PROPOSED",
                    "STOP_LATCH_AND_POLICY_APPLICATION_REQUIRED",
                ],
            ),
            model_name="showra-growth-program-engagement-agent-offline-v2",
        ),
    ),
    output_type=JourneyAgentProposalV1,
    name=PROGRAM_ENGAGEMENT_AGENT_V2,
    instructions=(
        "只解释有来源的项目行为事件并提出等待、一次跟进或接管建议。不得自动回复客户、"
        "覆盖退订/投诉或直接发送。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PROGRAM_ENGAGEMENT_AGENT_V2)],
)


def _outcome_model(*, model_name: str):
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = _last_prompt(messages)
        if (
            prompt.get("schema_version") != OUTCOME_INPUT_SCHEMA_VERSION
            or not prompt.get("input_set_ref", "").startswith("sha256:")
            or not prompt.get("journey_status")
        ):
            raise ValueError("outcome recommendation requires a sanitized outcome input")
        draft = propose_outcome_draft(prompt)
        return _response(
            info,
            {
                "schema_version": "showra.growth.outcome-recommendation.v1",
                "action": OutcomeRecommendationAction(draft.action),
                "reason_codes": draft.reason_codes,
                "evidence_refs": draft.evidence_refs,
            },
        )

    return model


program_outcome_agent = Agent(
    real_model_or(
        FunctionModel(
            _outcome_model(model_name="showra-growth-program-outcome-offline-v2"),
            model_name="showra-growth-program-outcome-offline-v2",
        ),
    ),
    output_type=OutcomeRecommendationV1,
    name=PROGRAM_OUTCOME_AGENT_V2,
    instructions=(
        "只根据真实结果（事件类型、跟进状态、确定性围栏、预算状态）提出 "
        "CONTINUE | ITERATE | STOP | PAUSE 草案。不得扩大国家、渠道或总预算；"
        "不得覆盖确定性 BLOCK/REVIEW/DEFER；不得自行发送或激活任何外部动作。"
    ),
    tools=(),
    retries=0,
    capabilities=[_durability(PROGRAM_OUTCOME_AGENT_V2)],
)

PROGRAM_JOURNEY_OFFLINE_AGENTS_V2 = (
    program_account_researcher_agent,
    program_content_specialist_agent,
    program_experiment_manager_agent,
    program_engagement_agent,
    program_outcome_agent,
)
