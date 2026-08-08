"""Ref-only contracts for the long-lived GrowthProgram Supervisor v2.

The Supervisor deliberately carries only immutable identifiers, hashes, small
counters, and governed memory lineage.  Campaign/Journey payloads stay in
PostgreSQL; the bounded child input is present only while one child is being
started and is never copied into a Continue-As-New checkpoint.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .journey_contracts import ContentHash, ReasonCode, Reference, StrictJourneyRuntimeDTO
from .journey_contracts_v2 import (
    ProgramJourneyRunInputV2,
    ProgramJourneyRunResultV2,
    ProgramMemoryRef,
    Sha256Fingerprint,
)


class ProgramSupervisorStatus(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    DRAINING = "DRAINING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    DEGRADED = "DEGRADED"


class ProgramSupervisorWakeKind(StrEnum):
    CATALOG_EVENT = "CATALOG_EVENT"
    MANUAL = "MANUAL"


class ProgramSupervisorTriggerKind(StrEnum):
    TIMER = "TIMER"
    CATALOG_EVENT = "CATALOG_EVENT"
    MANUAL = "MANUAL"
    RECONCILIATION = "RECONCILIATION"


class ProgramSupervisorDisposition(StrEnum):
    RUN_CHILD = "RUN_CHILD"
    NOOP = "NOOP"
    PAUSE = "PAUSE"
    STOP = "STOP"
    DEGRADE = "DEGRADE"


class ProgramSupervisorControlCommandV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-control.v2"] = (
        "showra.growth.program-supervisor-control.v2"
    )
    command_id: Reference
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)


class ProgramSupervisorWakeCommandV2(ProgramSupervisorControlCommandV2):
    schema_version: Literal["showra.growth.program-supervisor-wake.v2"] = (
        "showra.growth.program-supervisor-wake.v2"
    )
    wake_kind: ProgramSupervisorWakeKind
    event_ref: Reference
    event_type: Reference


class ProgramSupervisorTriggerV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-trigger.v2"] = (
        "showra.growth.program-supervisor-trigger.v2"
    )
    kind: ProgramSupervisorTriggerKind
    trigger_ref: Reference
    event_type: Reference


class ProgramSupervisorCheckpointV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-checkpoint.v2"] = (
        "showra.growth.program-supervisor-checkpoint.v2"
    )
    continuation_count: int = Field(default=0, ge=0)
    completed_campaign_runs: int = Field(default=0, ge=0)
    cycles_since_continue_as_new: int = Field(default=0, ge=0)
    timer_sequence: int = Field(default=0, ge=0)
    initial_timer_consumed: bool = False
    reconciliation_pending: bool = False
    pending_wakes: tuple[ProgramSupervisorWakeCommandV2, ...] = Field(
        default=(),
        max_length=16,
    )
    seen_command_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    seen_wake_refs: tuple[Reference, ...] = Field(default=(), max_length=64)
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    last_applied_revision: int = Field(default=0, ge=0)
    last_team_run_id: Reference | None = None
    last_campaign_ref: Reference | None = None
    last_completion_fingerprint: Sha256Fingerprint | None = None
    last_program_memory_ref: ProgramMemoryRef | None = None
    last_program_memory_content_hash: Sha256Fingerprint | None = None
    last_program_memory_version: int | None = Field(default=None, ge=1)
    next_wake_delay_seconds: int | None = Field(default=None, ge=1, le=604_800)

    @model_validator(mode="after")
    def complete_lineage_fences(self) -> ProgramSupervisorCheckpointV2:
        memory_values = (
            self.last_program_memory_ref,
            self.last_program_memory_content_hash,
            self.last_program_memory_version,
        )
        if any(value is not None for value in memory_values) and not all(
            value is not None for value in memory_values
        ):
            raise ValueError("program memory checkpoint fields must be complete")
        if self.reconciliation_pending and (
            self.last_team_run_id is None or self.last_campaign_ref is None
        ):
            raise ValueError("pending reconciliation requires completed result references")
        return self


class ProgramSupervisorInputV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-input.v2"] = (
        "showra.growth.program-supervisor-input.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=0)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    program_ref: Reference
    program_fingerprint: Sha256Fingerprint
    initial_timer_delay_seconds: int = Field(default=1, ge=1, le=604_800)
    continue_as_new_every: int = Field(default=20, ge=1, le=100)
    checkpoint: ProgramSupervisorCheckpointV2 = Field(default_factory=ProgramSupervisorCheckpointV2)

    @model_validator(mode="after")
    def checkpoint_revision_is_not_from_the_future(self) -> ProgramSupervisorInputV2:
        if self.checkpoint.last_applied_revision > self.domain_revision:
            # A continued execution carries the latest accepted revision in both
            # places.  Rejecting a future checkpoint avoids silently lowering the
            # causal fence when an input is reconstructed incorrectly.
            raise ValueError("checkpoint revision exceeds Supervisor input revision")
        return self


class ProgramSupervisorCycleRequestV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-cycle-request.v2"] = (
        "showra.growth.program-supervisor-cycle-request.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=0)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    program_ref: Reference
    program_fingerprint: Sha256Fingerprint
    trigger: ProgramSupervisorTriggerV2
    last_team_run_id: Reference | None = None
    last_campaign_ref: Reference | None = None
    last_completion_fingerprint: Sha256Fingerprint | None = None
    last_program_memory_ref: ProgramMemoryRef | None = None
    last_program_memory_content_hash: Sha256Fingerprint | None = None
    last_program_memory_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def complete_memory_fence(self) -> ProgramSupervisorCycleRequestV2:
        memory_values = (
            self.last_program_memory_ref,
            self.last_program_memory_content_hash,
            self.last_program_memory_version,
        )
        if any(value is not None for value in memory_values) and not all(
            value is not None for value in memory_values
        ):
            raise ValueError("program memory cycle fields must be complete")
        return self


class ProgramSupervisorCompletionRequestV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-completion-request.v2"] = (
        "showra.growth.program-supervisor-completion-request.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    program_ref: Reference
    program_fingerprint: Sha256Fingerprint
    trigger: ProgramSupervisorTriggerV2
    child_workflow_run_id: Reference | None = None
    result: ProgramJourneyRunResultV2


class ProgramSupervisorCompletionReceiptV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-completion-receipt.v2"] = (
        "showra.growth.program-supervisor-completion-receipt.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    program_ref: Reference
    program_fingerprint: Sha256Fingerprint
    team_run_id: Reference
    campaign_ref: Reference
    campaign_status: Literal["COMPLETED"] = "COMPLETED"
    program_status: Literal["RAMPING", "ACTIVE", "THROTTLED", "REVIEW", "INVALIDATED"]
    activation_decision: Literal["KEEP_RAMPING", "ACTIVATE", "THROTTLE", "REVIEW", "INVALIDATE"]
    evaluation_fingerprint: Sha256Fingerprint
    completion_fingerprint: Sha256Fingerprint
    program_memory_ref: ProgramMemoryRef | None = None
    program_memory_content_hash: Sha256Fingerprint | None = None
    program_memory_version: int | None = Field(default=None, ge=1)
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    next_wake_delay_seconds: int | None = Field(default=None, ge=1, le=604_800)
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def complete_memory_fence(self) -> ProgramSupervisorCompletionReceiptV2:
        memory_values = (
            self.program_memory_ref,
            self.program_memory_content_hash,
            self.program_memory_version,
        )
        if any(value is not None for value in memory_values) and not all(
            value is not None for value in memory_values
        ):
            raise ValueError("program completion memory fields must be complete")
        if self.program_status in {"RAMPING", "ACTIVE", "THROTTLED"} and not all(
            value is not None for value in memory_values
        ):
            raise ValueError("runnable Program completion requires governed memory")
        return self


class ProgramSupervisorCyclePlanV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-cycle-plan.v2"] = (
        "showra.growth.program-supervisor-cycle-plan.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    program_ref: Reference
    program_fingerprint: Sha256Fingerprint
    trigger_ref: Reference
    disposition: ProgramSupervisorDisposition
    reason_codes: tuple[ReasonCode, ...] = Field(min_length=1, max_length=8)
    child_workflow_id: Reference | None = None
    run_input: ProgramJourneyRunInputV2 | None = None
    reconciliation_receipt: ProgramSupervisorCompletionReceiptV2 | None = None
    next_wake_delay_seconds: int | None = Field(default=None, ge=1, le=604_800)
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def disposition_payload(self) -> ProgramSupervisorCyclePlanV2:
        has_child = self.child_workflow_id is not None and self.run_input is not None
        if self.disposition is ProgramSupervisorDisposition.RUN_CHILD and not has_child:
            raise ValueError("RUN_CHILD requires a child workflow ID and run input")
        if self.disposition is not ProgramSupervisorDisposition.RUN_CHILD and (
            self.child_workflow_id is not None or self.run_input is not None
        ):
            raise ValueError("only RUN_CHILD may carry a child workflow")
        if self.reconciliation_receipt is not None and (
            self.disposition is not ProgramSupervisorDisposition.NOOP
            or self.reconciliation_receipt.program_ref != self.program_ref
            or self.reconciliation_receipt.program_fingerprint != self.program_fingerprint
        ):
            raise ValueError("a reconciliation receipt requires a matching NOOP plan")
        return self


class ProgramSupervisorSnapshotV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-snapshot.v2"] = (
        "showra.growth.program-supervisor-snapshot.v2"
    )
    organization_id: Reference | None = None
    team_id: Reference | None = None
    runtime_binding_id: Reference | None = None
    supervisor_workflow_id: Reference | None = None
    activation_epoch: int | None = Field(default=None, ge=1)
    binding_generation: int | None = Field(default=None, ge=1)
    program_ref: Reference | None = None
    status: ProgramSupervisorStatus
    workflow_run_id: Reference | None = None
    continuation_count: int = Field(ge=0)
    completed_campaign_runs: int = Field(ge=0)
    active_child_workflow_id: Reference | None = None
    pending_wake_count: int = Field(ge=0, le=16)
    reconciliation_pending: bool
    pause_requested: bool
    stop_requested: bool
    duplicate_command_count: int = Field(ge=0)
    rejected_command_count: int = Field(ge=0)
    last_applied_revision: int = Field(ge=0)
    last_team_run_id: Reference | None = None
    last_campaign_ref: Reference | None = None
    last_completion_fingerprint: Sha256Fingerprint | None = None
    last_program_memory_ref: ProgramMemoryRef | None = None
    last_program_memory_version: int | None = Field(default=None, ge=1)
    next_wake_delay_seconds: int | None = Field(default=None, ge=1, le=604_800)


class ProgramSupervisorResultV2(StrictJourneyRuntimeDTO):
    schema_version: Literal["showra.growth.program-supervisor-result.v2"] = (
        "showra.growth.program-supervisor-result.v2"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    program_ref: Reference
    final_status: Literal["STOPPED"] = "STOPPED"
    continuation_count: int = Field(ge=0)
    completed_campaign_runs: int = Field(ge=0)
    last_team_run_id: Reference | None = None
    last_campaign_ref: Reference | None = None
    last_completion_fingerprint: Sha256Fingerprint | None = None
    last_program_memory_ref: ProgramMemoryRef | None = None
    last_program_memory_version: int | None = Field(default=None, ge=1)
    external_side_effect_count: Literal[0] = 0
