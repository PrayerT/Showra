"""Ref-only DTOs for a GrowthProgram-owned Journey TeamRun.

Version 2 is deliberately a new Temporal boundary.  It does not reinterpret
the Slice 3 experiment receipts: every Activity request and receipt carries an
immutable GrowthProgram parent fence and a campaign fingerprint.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .journey_contracts import (
    ContentHash,
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyRunLimitsV1,
    JourneyStage,
    JourneyWorkItemRefsV1,
    ReasonCode,
    Reference,
    StrictJourneyRuntimeDTO,
    canonical_payload_hash,
)

ProgramParentRef = Annotated[
    str,
    Field(
        pattern=(
            r"^growth-program:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}:v[1-9][0-9]*$"
        )
    ),
]
ProgramMemoryRef = Annotated[
    str,
    Field(
        pattern=(
            r"^memory-record:[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
            r"[89ab][0-9a-f]{3}-[0-9a-f]{12}:v[1-9][0-9]*$"
        )
    ),
]
Rfc3339Timestamp = Annotated[
    str,
    Field(
        pattern=(
            r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})$"
        )
    ),
]
Sha256Fingerprint = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]


class ProgramJourneyParentFenceV2(StrictJourneyRuntimeDTO):
    parent_kind: Literal["GROWTH_PROGRAM"] = "GROWTH_PROGRAM"
    parent_ref: ProgramParentRef
    parent_fingerprint: Sha256Fingerprint
    campaign_fingerprint: Sha256Fingerprint


class ProgramJourneyRunInputV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-run-input.v2"] = (
        "showra.growth.journey-run-input.v2"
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
    provider_scenario_ref: Reference = "sintera-slice4-e2e-v1"
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    program_memory_ref: ProgramMemoryRef
    program_memory_content_hash: Sha256Fingerprint
    program_memory_version: int = Field(ge=1)
    program_memory_expires_at: Rfc3339Timestamp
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


class ProgramJourneyRunAdmissionV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-run-admission.v2"] = (
        "showra.growth.journey-run-admission.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    admitted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    provider_registry_hash: ContentHash
    external_side_effect_count: Literal[0] = 0


class ProgramJourneyAgentInputV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-agent-input.v2"] = (
        "showra.growth.journey-agent-input.v2"
    )
    work_item_ref: Reference
    campaign_ref: Reference
    product_snapshot_ref: Reference
    program_memory_ref: ProgramMemoryRef
    program_memory_content_hash: Sha256Fingerprint
    program_memory_version: int = Field(ge=1)
    program_memory_expires_at: Rfc3339Timestamp
    input_set_ref: Reference
    input_set_hash: ContentHash
    policy_bundle_ref: Reference
    policy_bundle_hash: ContentHash
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=3)


class ProgramJourneyArtifactWriteV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-artifact-write.v2"] = (
        "showra.growth.journey-artifact-write.v2"
    )
    organization_id: Reference
    team_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    work_item_ref: Reference
    producer_role: JourneyAgentRole
    artifact_type: JourneyArtifactType
    structured_output: JourneyAgentProposalV1
    source_artifact_refs: tuple[Reference, ...] = Field(default=(), max_length=3)
    content_hash: ContentHash
    idempotency_key: Reference

    @model_validator(mode="after")
    def proposal_matches_envelope(self) -> ProgramJourneyArtifactWriteV2:
        if self.structured_output.role is not self.producer_role:
            raise ValueError("proposal role must match artifact producer")
        if self.structured_output.artifact_type is not self.artifact_type:
            raise ValueError("proposal type must match artifact type")
        if canonical_payload_hash(self.structured_output) != self.content_hash:
            raise ValueError("artifact content hash must match structured output")
        return self


class ProgramJourneyArtifactRefV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-artifact-ref.v2"] = (
        "showra.growth.journey-artifact-ref.v2"
    )
    organization_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    artifact_ref: Reference
    producer_role: JourneyAgentRole
    artifact_type: JourneyArtifactType
    source_artifact_refs: tuple[Reference, ...]
    content_hash: ContentHash
    external_side_effect_count: Literal[0] = 0


class ProgramJourneyStageRequestV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-stage-request.v2"] = (
        "showra.growth.journey-stage-request.v2"
    )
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


class ProgramJourneyStageReceiptV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-stage-receipt.v2"] = (
        "showra.growth.journey-stage-receipt.v2"
    )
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


class ProgramJourneyRunResultV2(ProgramJourneyParentFenceV2):
    schema_version: Literal["showra.growth.journey-run-result.v2"] = (
        "showra.growth.journey-run-result.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    scenario_id: Reference
    campaign_ref: Reference
    artifact_refs: tuple[ProgramJourneyArtifactRefV2, ...] = Field(max_length=4)
    agent_execution_order: tuple[JourneyAgentRole, ...] = Field(max_length=4)
    stage_receipts: tuple[ProgramJourneyStageReceiptV2, ...] = Field(max_length=4)
    journey_count: int = Field(ge=0, le=10)
    delivery_count: int = Field(ge=0, le=10)
    followup_count: int = Field(ge=0, le=1)
    handoff_count: int = Field(ge=0, le=10)
    suppression_count: int = Field(ge=0, le=10)
    accepted: bool
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    external_side_effect_count: Literal[0] = 0
