"""Small, ref-only DTOs for the Slice 3 Journey TeamRun."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Reference = Annotated[
    str,
    Field(
        min_length=1,
        max_length=192,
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
        max_length=96,
        pattern=r"^[A-Z][A-Z0-9_]*$",
        description=(
            "全大写下划线分隔的原因代码，例如 READY_PRODUCT_CANDIDATE。"
            "只能从输入中已有的代码或提示给定的候选代码中选择，禁止发明新代码。"
        ),
    ),
]


class StrictJourneyRuntimeDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def canonical_payload_hash(value: BaseModel | dict[str, object]) -> str:
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


class JourneyAgentRole(StrEnum):
    ACCOUNT_RESEARCHER = "ACCOUNT_RESEARCHER"
    CONTENT_SPECIALIST = "CONTENT_SPECIALIST"
    EXPERIMENT_MANAGER = "EXPERIMENT_MANAGER"
    ENGAGEMENT_AGENT = "ENGAGEMENT_AGENT"


JOURNEY_AGENT_ORDER = tuple(JourneyAgentRole)


class JourneyArtifactType(StrEnum):
    ACCOUNT_RESEARCH_PROPOSAL = "ACCOUNT_RESEARCH_PROPOSAL"
    CONTENT_PLAN = "CONTENT_PLAN"
    EXPERIMENT_EXECUTION_PLAN = "EXPERIMENT_EXECUTION_PLAN"
    ENGAGEMENT_PLAN = "ENGAGEMENT_PLAN"


class JourneyStage(StrEnum):
    DISCOVER_AND_SCREEN = "DISCOVER_AND_SCREEN"
    PREPARE_AND_DELIVER = "PREPARE_AND_DELIVER"
    SCHEDULE_FOLLOWUP = "SCHEDULE_FOLLOWUP"
    APPLY_EVENTS_AND_FOLLOWUP = "APPLY_EVENTS_AND_FOLLOWUP"


class OutcomeRecommendationAction(StrEnum):
    """AI recommendation on the automation flow for one Journey's real outcome.

    The schema intentionally carries no country, channel or budget fields: an
    AI recommendation can never expand scope by itself.  The deterministic
    execution side re-checks every safety fence; the recommendation is a
    visible, auditable draft until a human accepts it in-product.
    """

    CONTINUE = "CONTINUE"
    ITERATE = "ITERATE"
    STOP = "STOP"
    PAUSE = "PAUSE"


class OutcomeRecommendationV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.outcome-recommendation.v1"] = (
        "showra.growth.outcome-recommendation.v1"
    )
    action: OutcomeRecommendationAction
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    evidence_refs: tuple[Reference, ...] = Field(default=(), max_length=8)


class JourneyRunLimitsV1(StrictJourneyRuntimeDTO):
    max_work_items: Literal[4] = 4
    max_agent_turns: Literal[4] = 4
    max_model_requests: Literal[4] = 4
    max_tool_calls: Literal[0] = 0
    max_parallel_agents: Literal[1] = 1
    per_agent_input_tokens: int = Field(default=4096, ge=256, le=4096)
    per_agent_output_tokens: int = Field(default=4096, ge=256, le=4096)
    total_tokens: int = Field(default=16384, ge=1024, le=16384)
    deadline_seconds: int = Field(default=180, ge=30, le=300)
    persistence_activity_attempts: Literal[3] = 3
    domain_activity_attempts: Literal[3] = 3


class JourneyWorkItemRefsV1(StrictJourneyRuntimeDTO):
    account_researcher: Reference
    content_specialist: Reference
    experiment_manager: Reference
    engagement_agent: Reference

    @model_validator(mode="after")
    def unique_refs(self) -> JourneyWorkItemRefsV1:
        values = tuple(self.__dict__.values())
        if len(values) != len(set(values)):
            raise ValueError("journey work item refs must be unique")
        return self


class JourneyRunInputV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.journey-run-input.v1"] = (
        "showra.growth.journey-run-input.v1"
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
    provider_scenario_ref: Literal["sintera-slice3-journey-v1"] = "sintera-slice3-journey-v1"
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    experiment_ref: Reference
    campaign_ref: Reference
    hypothesis_ref: Reference
    product_snapshot_ref: Reference
    account_batch_ref: Reference
    account_batch_hash: ContentHash
    approved_claim_set_ref: Reference
    approved_claim_set_hash: ContentHash
    policy_bundle_ref: Reference
    policy_bundle_hash: ContentHash
    search_provider_ref: Reference
    page_provider_ref: Reference
    channel_provider_ref: Reference
    event_provider_ref: Reference
    provider_registry_hash: ContentHash
    expected_account_count: Literal[8] = 8
    expected_delivery_count: Literal[6] = 6
    followup_business_seconds: Literal[259200] = 259200
    followup_wall_microseconds: int = Field(default=1_000_000, ge=0, le=30_000_000)
    work_items: JourneyWorkItemRefsV1
    agent_roster_version: Literal["journey-roster-v1"] = "journey-roster-v1"
    prompt_bundle_version: Reference = "journey-prompts-v1"
    model_bundle_version: Reference = "offline-local-models-v1"
    toolset_version: Literal["no-tools-v1"] = "no-tools-v1"
    limits: JourneyRunLimitsV1 = Field(default_factory=JourneyRunLimitsV1)


class JourneyRunAdmissionV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.journey-run-admission.v1"] = (
        "showra.growth.journey-run-admission.v1"
    )
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    provider_registry_hash: ContentHash
    external_side_effect_count: Literal[0] = 0


class JourneyAgentInputV1(StrictJourneyRuntimeDTO):
    work_item_ref: Reference
    campaign_ref: Reference
    product_snapshot_ref: Reference
    input_set_ref: Reference
    input_set_hash: ContentHash
    policy_bundle_ref: Reference
    policy_bundle_hash: ContentHash
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=3)


class JourneyAgentProposalV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.journey-agent-proposal.v1"] = (
        "showra.growth.journey-agent-proposal.v1"
    )
    role: JourneyAgentRole
    artifact_type: JourneyArtifactType
    artifact_payload_ref: Reference
    artifact_payload_hash: ContentHash
    proposed_action: JourneyStage
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    requires_application_service: Literal[True] = True
    domain_write_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class JourneyArtifactWriteV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    team_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    work_item_ref: Reference
    producer_role: JourneyAgentRole
    artifact_type: JourneyArtifactType
    structured_output: JourneyAgentProposalV1
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=3)
    content_hash: ContentHash
    idempotency_key: Reference

    @model_validator(mode="after")
    def proposal_matches_envelope(self) -> JourneyArtifactWriteV1:
        if self.structured_output.role is not self.producer_role:
            raise ValueError("proposal role must match artifact producer")
        if self.structured_output.artifact_type is not self.artifact_type:
            raise ValueError("proposal type must match artifact type")
        if canonical_payload_hash(self.structured_output) != self.content_hash:
            raise ValueError("artifact content hash must match structured output")
        return self


class JourneyArtifactRefV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    artifact_ref: Reference
    producer_role: JourneyAgentRole
    artifact_type: JourneyArtifactType
    source_artifact_refs: tuple[Reference, ...]
    content_hash: ContentHash
    external_side_effect_count: Literal[0] = 0


class JourneyStageRequestV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    scenario_id: Reference
    campaign_ref: Reference
    stage: JourneyStage
    artifact_ref: Reference
    artifact_content_hash: ContentHash
    previous_receipt_ref: Reference | None = None
    idempotency_key: Reference


class JourneyStageReceiptV1(StrictJourneyRuntimeDTO):
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    stage: JourneyStage
    receipt_ref: Reference
    result_set_ref: Reference
    result_set_hash: ContentHash
    journey_count: int = Field(ge=0, le=10)
    eligible_count: int = Field(ge=0, le=10)
    excluded_count: int = Field(ge=0, le=10)
    review_count: int = Field(ge=0, le=10)
    delivery_count: int = Field(ge=0, le=10)
    followup_count: int = Field(ge=0, le=1)
    handoff_count: int = Field(ge=0, le=10)
    suppression_count: int = Field(ge=0, le=10)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    external_side_effect_count: Literal[0] = 0


class JourneyRunResultV1(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.journey-run-result.v1"] = (
        "showra.growth.journey-run-result.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    artifact_refs: tuple[JourneyArtifactRefV1, ...] = Field(max_length=4)
    agent_execution_order: tuple[JourneyAgentRole, ...] = Field(max_length=4)
    stage_receipts: tuple[JourneyStageReceiptV1, ...] = Field(max_length=4)
    journey_count: int = Field(ge=0, le=10)
    delivery_count: int = Field(ge=0, le=10)
    followup_count: int = Field(ge=0, le=1)
    handoff_count: int = Field(ge=0, le=10)
    suppression_count: int = Field(ge=0, le=10)
    accepted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    external_side_effect_count: Literal[0] = 0
