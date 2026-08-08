"""Ref-only contracts for the company-level Autopilot root Workflow.

The root owns sequencing only.  Product documents, provider payloads and ORM
objects stay behind Activities/PostgreSQL and are never represented here.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .contracts import RuntimeControlCommandV1, StrictDTO
from .journey_contracts import JourneyRunInputV1, JourneyRunResultV1
from .portfolio_contracts import ContentHash, PortfolioRunInputV1, PortfolioRunResultV1, Reference
from .program_supervisor_contracts import ProgramSupervisorInputV2


class AutopilotRootStatus(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    DEGRADED = "DEGRADED"


class AutopilotStage(StrEnum):
    PORTFOLIO_PENDING = "PORTFOLIO_PENDING"
    PORTFOLIO_RUNNING = "PORTFOLIO_RUNNING"
    PORTFOLIO_COMPLETED = "PORTFOLIO_COMPLETED"
    EXPERIMENT_PENDING = "EXPERIMENT_PENDING"
    EXPERIMENT_RUNNING = "EXPERIMENT_RUNNING"
    EXPERIMENT_COMPLETED = "EXPERIMENT_COMPLETED"
    PROGRAM_PENDING = "PROGRAM_PENDING"
    PROGRAM_RUNNING = "PROGRAM_RUNNING"
    PROGRAM_ACTIVE = "PROGRAM_ACTIVE"
    TERMINAL = "TERMINAL"


class AutopilotPortfolioDisposition(StrEnum):
    RUN_CHILD = "RUN_CHILD"
    COMPLETED = "COMPLETED"
    WAIT = "WAIT"


class AutopilotExperimentDisposition(StrEnum):
    RUN_CHILD = "RUN_CHILD"
    COMPLETED = "COMPLETED"
    WAIT = "WAIT"


class AutopilotProgramDisposition(StrEnum):
    RUN_SUPERVISOR = "RUN_SUPERVISOR"
    TERMINAL = "TERMINAL"
    WAIT = "WAIT"


class AutopilotRootCheckpointV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-root-checkpoint.v1"] = (
        "showra.growth.autopilot-root-checkpoint.v1"
    )
    continuation_count: int = Field(default=0, ge=0)
    cycles_since_continue_as_new: int = Field(default=0, ge=0)
    stage: AutopilotStage = AutopilotStage.PORTFOLIO_PENDING
    portfolio_requested: bool = True
    vertical_slice_enabled: bool = False
    last_team_run_id: Reference | None = None
    selected_hypothesis_ref: Reference | None = None
    experiment_ref: Reference | None = None
    experiment_campaign_ref: Reference | None = None
    growth_program_ref: Reference | None = None
    program_campaign_ref: Reference | None = None
    program_supervisor_workflow_id: Reference | None = None
    seen_command_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    last_applied_revision: int = Field(default=0, ge=0)


class AutopilotRootInputV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-root-input.v1"] = (
        "showra.growth.autopilot-root-input.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    initial_portfolio_team_run_id: Reference | None = None
    # Defaults false so already-recorded v1 histories retain their original
    # Portfolio-only behavior.  Every new OFFLINE_REPLAY START sets this true.
    run_vertical_slice: bool = False
    continue_as_new_every: int = Field(default=20, ge=1, le=100)
    checkpoint: AutopilotRootCheckpointV1 = Field(default_factory=AutopilotRootCheckpointV1)

    @model_validator(mode="after")
    def checkpoint_revision_is_not_from_the_future(self) -> AutopilotRootInputV1:
        if self.checkpoint.last_applied_revision > self.domain_revision:
            raise ValueError("checkpoint revision exceeds Autopilot root input revision")
        return self


class AutopilotWakeCommandV1(RuntimeControlCommandV1):
    schema_version: Literal["showra.growth.autopilot-wake-command.v1"] = (
        "showra.growth.autopilot-wake-command.v1"
    )
    wake_kind: Literal["MANUAL"] = "MANUAL"


class AutopilotPortfolioPlanRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-portfolio-plan-request.v1"] = (
        "showra.growth.autopilot-portfolio-plan-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    preferred_team_run_id: Reference | None = None


class AutopilotPortfolioPlanV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-portfolio-plan.v1"] = (
        "showra.growth.autopilot-portfolio-plan.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    disposition: AutopilotPortfolioDisposition
    reason_codes: tuple[str, ...] = Field(min_length=1, max_length=8)
    team_run_id: Reference | None = None
    child_workflow_id: Reference | None = None
    selected_hypothesis_ref: Reference | None = None
    run_input: PortfolioRunInputV1 | None = None
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def disposition_fields_are_complete(self) -> AutopilotPortfolioPlanV1:
        if self.disposition is AutopilotPortfolioDisposition.RUN_CHILD:
            if self.run_input is None or self.team_run_id is None or self.child_workflow_id is None:
                raise ValueError("RUN_CHILD requires a complete Portfolio child input")
        elif self.run_input is not None:
            raise ValueError("only RUN_CHILD may carry a Portfolio child input")
        if self.disposition is AutopilotPortfolioDisposition.COMPLETED and (
            self.team_run_id is None or self.selected_hypothesis_ref is None
        ):
            raise ValueError("COMPLETED requires durable Portfolio result references")
        return self


class AutopilotPortfolioCompletionRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-portfolio-completion-request.v1"] = (
        "showra.growth.autopilot-portfolio-completion-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    child_workflow_run_id: Reference
    result: PortfolioRunResultV1


class AutopilotPortfolioCompletionReceiptV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-portfolio-completion-receipt.v1"] = (
        "showra.growth.autopilot-portfolio-completion-receipt.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    selected_hypothesis_ref: Reference
    external_side_effect_count: Literal[0] = 0


class AutopilotExperimentPlanRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-experiment-plan-request.v1"] = (
        "showra.growth.autopilot-experiment-plan-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    selected_hypothesis_ref: Reference


class AutopilotExperimentPlanV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-experiment-plan.v1"] = (
        "showra.growth.autopilot-experiment-plan.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    disposition: AutopilotExperimentDisposition
    reason_codes: tuple[str, ...] = Field(min_length=1, max_length=8)
    experiment_ref: Reference | None = None
    campaign_ref: Reference | None = None
    team_run_id: Reference | None = None
    child_workflow_id: Reference | None = None
    run_input: JourneyRunInputV1 | None = None
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def disposition_fields_are_complete(self) -> AutopilotExperimentPlanV1:
        if self.disposition is AutopilotExperimentDisposition.WAIT:
            if any(
                value is not None
                for value in (
                    self.experiment_ref,
                    self.campaign_ref,
                    self.team_run_id,
                    self.child_workflow_id,
                    self.run_input,
                )
            ):
                raise ValueError("WAIT must not carry an admitted Experiment child")
            return self
        if self.experiment_ref is None or self.campaign_ref is None or self.team_run_id is None:
            raise ValueError("admitted Experiment plans require durable refs")
        if self.disposition is AutopilotExperimentDisposition.RUN_CHILD:
            if self.child_workflow_id is None or self.run_input is None:
                raise ValueError("RUN_CHILD requires a complete Journey child input")
        elif self.child_workflow_id is not None or self.run_input is not None:
            raise ValueError("only RUN_CHILD may carry a Journey child input")
        return self


class AutopilotExperimentCompletionRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-experiment-completion-request.v1"] = (
        "showra.growth.autopilot-experiment-completion-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    experiment_ref: Reference
    campaign_ref: Reference
    child_workflow_run_id: Reference
    result: JourneyRunResultV1


class AutopilotExperimentCompletionReceiptV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-experiment-completion-receipt.v1"] = (
        "showra.growth.autopilot-experiment-completion-receipt.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    experiment_ref: Reference
    campaign_ref: Reference
    team_run_id: Reference
    external_side_effect_count: Literal[0] = 0


class AutopilotProgramPlanRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-program-plan-request.v1"] = (
        "showra.growth.autopilot-program-plan-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_id: Reference
    scenario_version: int = Field(ge=1)
    scenario_content_hash: ContentHash
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    selected_hypothesis_ref: Reference
    experiment_ref: Reference
    campaign_ref: Reference


class AutopilotProgramPlanV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-program-plan.v1"] = (
        "showra.growth.autopilot-program-plan.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    disposition: AutopilotProgramDisposition
    reason_codes: tuple[str, ...] = Field(min_length=1, max_length=8)
    graduation_decision_ref: Reference | None = None
    growth_program_ref: Reference | None = None
    campaign_ref: Reference | None = None
    child_workflow_id: Reference | None = None
    run_input: ProgramSupervisorInputV2 | None = None
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def disposition_fields_are_complete(self) -> AutopilotProgramPlanV1:
        if self.disposition is AutopilotProgramDisposition.RUN_SUPERVISOR:
            if any(
                value is None
                for value in (
                    self.graduation_decision_ref,
                    self.growth_program_ref,
                    self.campaign_ref,
                    self.child_workflow_id,
                    self.run_input,
                )
            ):
                raise ValueError("RUN_SUPERVISOR requires complete Program refs and input")
        elif self.child_workflow_id is not None or self.run_input is not None:
            raise ValueError("only RUN_SUPERVISOR may carry a Supervisor child input")
        return self


class AutopilotProgramStartedRequestV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-program-started-request.v1"] = (
        "showra.growth.autopilot-program-started-request.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    growth_program_ref: Reference
    supervisor_workflow_id: Reference
    first_execution_run_id: Reference


class AutopilotProgramStartedReceiptV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-program-started-receipt.v1"] = (
        "showra.growth.autopilot-program-started-receipt.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    growth_program_ref: Reference
    supervisor_workflow_id: Reference
    first_execution_run_id: Reference
    receipt_hash: Reference
    external_side_effect_count: Literal[0] = 0


class AutopilotRootSnapshotV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-root-snapshot.v1"] = (
        "showra.growth.autopilot-root-snapshot.v1"
    )
    organization_id: Reference | None = None
    team_id: Reference | None = None
    runtime_binding_id: Reference | None = None
    activation_epoch: int | None = Field(default=None, ge=1)
    binding_generation: int | None = Field(default=None, ge=1)
    scenario_id: Reference | None = None
    scenario_version: int | None = Field(default=None, ge=1)
    scenario_content_hash: ContentHash | None = None
    mandate_ref: Reference | None = None
    mandate_version: int | None = Field(default=None, ge=1)
    status: AutopilotRootStatus
    stage: AutopilotStage
    workflow_run_id: Reference
    continuation_count: int = Field(default=0, ge=0)
    active_child_workflow_id: Reference | None = None
    last_team_run_id: Reference | None = None
    selected_hypothesis_ref: Reference | None = None
    experiment_ref: Reference | None = None
    experiment_campaign_ref: Reference | None = None
    growth_program_ref: Reference | None = None
    program_campaign_ref: Reference | None = None
    program_supervisor_workflow_id: Reference | None = None
    vertical_slice_enabled: bool = False
    pause_requested: bool = False
    stop_requested: bool = False
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    last_applied_revision: int = Field(default=0, ge=0)
    causal_ordering_enabled: Literal[True] = True


class AutopilotRootResultV1(StrictDTO):
    schema_version: Literal["showra.growth.autopilot-root-result.v1"] = (
        "showra.growth.autopilot-root-result.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    final_stage: AutopilotStage
    last_team_run_id: Reference | None = None
    selected_hypothesis_ref: Reference | None = None
    experiment_ref: Reference | None = None
    experiment_campaign_ref: Reference | None = None
    growth_program_ref: Reference | None = None
    program_campaign_ref: Reference | None = None
    program_supervisor_workflow_id: Reference | None = None
    external_side_effect_count: Literal[0] = 0
