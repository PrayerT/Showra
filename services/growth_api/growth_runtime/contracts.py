"""Small, versioned DTOs used at Temporal boundaries."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .names import (
    RUNTIME_CANCEL_COMMAND_SCHEMA_V1,
    RUNTIME_CONTROL_COMMAND_SCHEMA_V1,
    RUNTIME_PROBE_AGENT_V1,
    RUNTIME_PROBE_ARTIFACT_SCHEMA_V1,
    RUNTIME_WAKE_COMMAND_SCHEMA_V1,
    SUPERVISOR_CHECKPOINT_SCHEMA_V1,
    SUPERVISOR_INPUT_SCHEMA_V1,
    SUPERVISOR_RESULT_SCHEMA_V1,
    SUPERVISOR_SNAPSHOT_SCHEMA_V1,
    TEAM_RUN_INPUT_SCHEMA_V1,
    TEAM_RUN_RECOVERY_SCHEMA_V1,
    TEAM_RUN_RESULT_SCHEMA_V1,
    TEAM_RUN_TERMINAL_SCHEMA_V1,
)

Reference = Annotated[
    str,
    Field(
        min_length=1,
        max_length=160,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    ),
]


class StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class SupervisorStatus(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    DRAINING = "DRAINING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    DEGRADED = "DEGRADED"


class TeamRunStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"


class RuntimeProbeArtifactV1(StrictDTO):
    schema_version: Literal["showra.growth.runtime-probe-artifact.v1"] = (
        RUNTIME_PROBE_ARTIFACT_SCHEMA_V1
    )
    artifact_type: Literal["RUNTIME_PROBE"] = "RUNTIME_PROBE"
    producer_agent: Literal["showra_growth_runtime_probe_v1"] = RUNTIME_PROBE_AGENT_V1
    status: Literal["READY"] = "READY"
    checks: tuple[
        Literal[
            "TEST_MODEL_ONLY",
            "TEMPORAL_DURABILITY_ACTIVE",
            "NO_BUSINESS_PROVIDERS",
            "NO_CUSTOMER_SIDE_EFFECTS",
        ],
        ...,
    ] = Field(min_length=4, max_length=4)
    business_provider_call_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_probe_checks(self) -> RuntimeProbeArtifactV1:
        expected = {
            "TEST_MODEL_ONLY",
            "TEMPORAL_DURABILITY_ACTIVE",
            "NO_BUSINESS_PROVIDERS",
            "NO_CUSTOMER_SIDE_EFFECTS",
        }
        if set(self.checks) != expected:
            raise ValueError("runtime probe checks must contain the complete fixed set")
        return self


class RuntimeProbeUsageV1(StrictDTO):
    request_count: int = Field(ge=0, le=1)
    input_tokens: int = Field(ge=0, le=4096)
    output_tokens: int = Field(ge=0, le=4096)
    tool_call_count: Literal[0] = 0


class TeamRunInputV1(StrictDTO):
    schema_version: Literal["showra.growth.team-run-input.v1"] = TEAM_RUN_INPUT_SCHEMA_V1
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    work_item_id: Reference
    child_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["RUNTIME_PROBE"] = "RUNTIME_PROBE"
    scenario_id: None = None
    scenario_version: None = None
    scenario_content_hash: None = None
    deadline_seconds: int = Field(default=60, ge=10, le=300)
    # Default zero keeps TeamRun inputs already persisted in Workflow history
    # decodable and preserves their pre-recovery-delay execution path.
    recovery_delay_seconds: int = Field(default=0, ge=0, le=30)


class TeamRunResultV1(StrictDTO):
    schema_version: Literal["showra.growth.team-run-result.v1"] = TEAM_RUN_RESULT_SCHEMA_V1
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    team_run_id: Reference
    work_item_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["RUNTIME_PROBE"] = "RUNTIME_PROBE"
    scenario_id: None = None
    final_status: Literal["COMPLETED"] = "COMPLETED"
    artifact: RuntimeProbeArtifactV1
    usage: RuntimeProbeUsageV1


class TeamRunRecoveryV1(TeamRunInputV1):
    """Idempotent PostgreSQL recovery-accounting request for one TeamRun."""

    schema_version: Literal["showra.growth.team-run-recovery.v1"] = TEAM_RUN_RECOVERY_SCHEMA_V1
    recovery_count: int = Field(ge=1, le=2)


class TeamRunTerminalV1(TeamRunInputV1):
    """Idempotent PostgreSQL terminalization request for one bounded TeamRun."""

    schema_version: Literal["showra.growth.team-run-terminal.v1"] = TEAM_RUN_TERMINAL_SCHEMA_V1
    final_status: Literal["CANCELLED", "FAILED", "TIMED_OUT"]
    error_code: Literal[
        "TEAM_RUN_CANCEL_REQUESTED",
        "TEMPORAL_CHILD_CANCELLED",
        "TEMPORAL_CHILD_FAILED",
        "TEMPORAL_CHILD_TIMED_OUT",
        "TEMPORAL_SUPERVISOR_STOPPED",
    ]


class TeamRunSnapshotV1(StrictDTO):
    schema_version: Literal["showra.growth.team-run-snapshot.v1"] = (
        "showra.growth.team-run-snapshot.v1"
    )
    team_run_id: Reference | None = None
    status: TeamRunStatus
    artifact_type: Literal["RUNTIME_PROBE"] | None = None


class SupervisorCheckpointV1(StrictDTO):
    schema_version: Literal["showra.growth.supervisor-checkpoint.v1"] = (
        SUPERVISOR_CHECKPOINT_SCHEMA_V1
    )
    continuation_count: int = Field(default=0, ge=0)
    completed_team_runs: int = Field(default=0, ge=0)
    runs_since_continue_as_new: int = Field(default=0, ge=0)
    initial_probe_consumed: bool = False
    last_team_run_id: Reference | None = None
    last_artifact_status: Literal["READY"] | None = None
    pending_probe: TeamRunInputV1 | None = None
    seen_command_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    # Default keeps checkpoints from histories written before causal ordering
    # decodable. New executions initialize this from SupervisorInput.domain_revision.
    last_applied_revision: int = Field(default=0, ge=0)


class SupervisorInputV1(StrictDTO):
    schema_version: Literal["showra.growth.supervisor-input.v1"] = SUPERVISOR_INPUT_SCHEMA_V1
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    # START is revision 1 for new bindings. The default is replay compatibility
    # for Supervisor inputs persisted before command revisions crossed Temporal.
    domain_revision: int = Field(default=1, ge=1)
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["RUNTIME_PROBE"] = "RUNTIME_PROBE"
    scenario_id: None = None
    scenario_version: None = None
    scenario_content_hash: None = None
    initial_probe: TeamRunInputV1
    continue_as_new_every: int = Field(default=100, ge=1, le=1000)
    checkpoint: SupervisorCheckpointV1 = Field(default_factory=SupervisorCheckpointV1)

    @model_validator(mode="after")
    def matching_probe_scope(self) -> SupervisorInputV1:
        probe = self.initial_probe
        matching_fields = (
            "organization_id",
            "team_id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "execution_mode",
            "execution_profile",
            "scenario_id",
        )
        mismatched = [
            field for field in matching_fields if getattr(self, field) != getattr(probe, field)
        ]
        if mismatched:
            raise ValueError(f"initial probe scope mismatch: {', '.join(mismatched)}")
        return self


class RuntimeControlCommandV1(StrictDTO):
    schema_version: Literal["showra.growth.runtime-control-command.v1"] = (
        RUNTIME_CONTROL_COMMAND_SCHEMA_V1
    )
    command_id: Reference
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    # Zero represents a legacy Signal decoded from existing Workflow history.
    # New dispatches always copy the positive RuntimeCommand.domain_revision.
    domain_revision: int = Field(default=0, ge=0)


class RuntimeWakeCommandV1(RuntimeControlCommandV1):
    schema_version: Literal["showra.growth.runtime-wake-command.v1"] = (
        RUNTIME_WAKE_COMMAND_SCHEMA_V1
    )
    probe: TeamRunInputV1


class RuntimeCancelCommandV1(RuntimeControlCommandV1):
    schema_version: Literal["showra.growth.runtime-cancel-command.v1"] = (
        RUNTIME_CANCEL_COMMAND_SCHEMA_V1
    )
    team_run_id: Reference
    child_workflow_id: Reference
    # CANCEL does not itself change the desired team state, so it carries the
    # state current at its own causal revision. This lets a later CANCEL safely
    # subsume an earlier PAUSE/STOP Signal that arrives out of order.
    desired_state: Literal["RUNNING", "PAUSED", "STOPPED"] = "RUNNING"


class SupervisorSnapshotV1(StrictDTO):
    schema_version: Literal["showra.growth.supervisor-snapshot.v1"] = SUPERVISOR_SNAPSHOT_SCHEMA_V1
    organization_id: Reference | None = None
    team_id: Reference | None = None
    runtime_binding_id: Reference | None = None
    activation_epoch: int | None = Field(default=None, ge=1)
    binding_generation: int | None = Field(default=None, ge=1)
    status: SupervisorStatus
    workflow_run_id: Reference | None = None
    continuation_count: int = Field(ge=0)
    completed_team_runs: int = Field(ge=0)
    active_child_workflow_id: Reference | None = None
    pending_team_run_id: Reference | None = None
    last_team_run_id: Reference | None = None
    last_artifact_status: Literal["READY"] | None = None
    pause_requested: bool
    stop_requested: bool
    duplicate_command_count: int = Field(ge=0)
    rejected_command_count: int = Field(ge=0)
    last_applied_revision: int = Field(default=0, ge=0)
    causal_ordering_enabled: bool = False


class SupervisorResultV1(StrictDTO):
    schema_version: Literal["showra.growth.supervisor-result.v1"] = SUPERVISOR_RESULT_SCHEMA_V1
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    final_status: Literal["STOPPED"] = "STOPPED"
    continuation_count: int = Field(ge=0)
    completed_team_runs: int = Field(ge=0)
    last_team_run_id: Reference | None = None
    last_artifact_status: Literal["READY"] | None = None
