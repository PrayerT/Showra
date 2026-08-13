"""Closed contracts for the long-lived Agent-led LIVE research Supervisor.

The Supervisor owns only control state and immutable lineage.  A wake carries
one already-prepared, bounded nine-role TeamRun input; the Supervisor never
constructs hypotheses, queries, accounts, Provider calls, or outbound actions.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundRunInputV2,
)
from .live_research_official_document_authority import (
    LiveOfficialResearchCycleAuthorityV1,
)
from .live_research_team_contracts import (
    ContentHash,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    ReasonCode,
    Reference,
    StrictLiveResearchTeamDTO,
)


class LiveResearchSupervisorStatusV1(StrEnum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    DRAINING = "DRAINING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    DEGRADED = "DEGRADED"


class LiveResearchSupervisorControlCommandV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-supervisor-control.v1"] = (
        "showra.growth.live-research-supervisor-control.v1"
    )
    command_id: Reference
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)


class LiveResearchRecoveryWakeFenceV1(StrictLiveResearchTeamDTO):
    """PostgreSQL proof that one manual WAKE was created from DEGRADED.

    This is deliberately narrower than the Supervisor WAKE contract.  It is
    frozen only by ``control_team`` while holding the RuntimeBinding row.  The
    exact child can receive it only through the matching Supervisor WAKE.
    """

    schema_version: Literal["showra.growth.live-research-recovery-wake-fence.v1"] = (
        "showra.growth.live-research-recovery-wake-fence.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(ge=1)
    team_run_id: Reference
    wake_ref: Reference
    source_observed_state: Literal["DEGRADED"] = "DEGRADED"


class LiveResearchSupervisorWakeCommandV1(LiveResearchSupervisorControlCommandV1):
    schema_version: Literal["showra.growth.live-research-supervisor-wake.v1"] = (
        "showra.growth.live-research-supervisor-wake.v1"
    )
    wake_ref: Reference
    # Additive union: frozen V1 nine-role histories keep their exact shape,
    # while SYSTEM wakes may carry the narrower one-round continuation input.
    run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2

    @model_validator(mode="after")
    def run_input_matches_command_fence(self) -> LiveResearchSupervisorWakeCommandV1:
        if not _run_matches_control_scope(self.run_input, self):
            raise ValueError("wake TeamRun input must match the Supervisor control fence")
        return self


class LiveResearchSupervisorCheckpointV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-supervisor-checkpoint.v1"] = (
        "showra.growth.live-research-supervisor-checkpoint.v1"
    )
    continuation_count: int = Field(default=0, ge=0)
    completed_team_runs: int = Field(default=0, ge=0)
    failed_team_runs: int = Field(default=0, ge=0)
    cycles_since_continue_as_new: int = Field(default=0, ge=0)
    initial_run_consumed: bool = False
    pending_wakes: tuple[LiveResearchSupervisorWakeCommandV1, ...] = Field(
        default=(),
        max_length=8,
    )
    seen_command_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    seen_wake_refs: tuple[Reference, ...] = Field(default=(), max_length=64)
    accepted_team_run_ids: tuple[Reference, ...] = Field(default=(), max_length=64)
    duplicate_command_count: int = Field(default=0, ge=0)
    rejected_command_count: int = Field(default=0, ge=0)
    last_applied_revision: int = Field(default=0, ge=0)
    last_team_run_id: Reference | None = None
    last_team_run_result_ref: Reference | None = None
    last_team_run_result_hash: ContentHash | None = None
    last_team_run_outcome: LiveResearchTeamOutcomeV1 | None = None
    last_failure_reason_code: ReasonCode | None = None

    @model_validator(mode="after")
    def bounded_checkpoint_is_reconciled(self) -> LiveResearchSupervisorCheckpointV1:
        _assert_unique(self.seen_command_ids, field="seen command IDs")
        _assert_unique(self.seen_wake_refs, field="seen wake refs")
        _assert_unique(self.accepted_team_run_ids, field="accepted TeamRun IDs")

        pending_command_ids = tuple(wake.command_id for wake in self.pending_wakes)
        pending_wake_refs = tuple(wake.wake_ref for wake in self.pending_wakes)
        pending_team_run_ids = tuple(wake.run_input.team_run_id for wake in self.pending_wakes)
        _assert_unique(pending_command_ids, field="pending command IDs")
        _assert_unique(pending_wake_refs, field="pending wake refs")
        _assert_unique(pending_team_run_ids, field="pending TeamRun IDs")
        if not set(pending_command_ids).issubset(self.seen_command_ids):
            raise ValueError("pending wake command IDs must be present in the seen fence")
        if not set(pending_wake_refs).issubset(self.seen_wake_refs):
            raise ValueError("pending wake refs must be present in the seen fence")
        if not set(pending_team_run_ids).issubset(self.accepted_team_run_ids):
            raise ValueError("pending TeamRun IDs must be present in the accepted fence")
        if any(wake.domain_revision > self.last_applied_revision for wake in self.pending_wakes):
            raise ValueError("pending wake revision exceeds the checkpoint revision")

        result_values = (
            self.last_team_run_id,
            self.last_team_run_result_ref,
            self.last_team_run_result_hash,
            self.last_team_run_outcome,
        )
        if any(value is not None for value in result_values) and not all(
            value is not None for value in result_values
        ):
            raise ValueError("last TeamRun result lineage must be complete")
        if self.completed_team_runs == 0 and any(value is not None for value in result_values):
            raise ValueError("a zero-completion checkpoint cannot carry result lineage")
        if self.completed_team_runs > 0 and not all(value is not None for value in result_values):
            raise ValueError("a completed TeamRun requires compact result lineage")
        if self.cycles_since_continue_as_new > (self.completed_team_runs + self.failed_team_runs):
            raise ValueError("continuation cycle count exceeds attempted TeamRuns")
        return self


class LiveResearchSupervisorInputV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-supervisor-input.v1"] = (
        "showra.growth.live-research-supervisor-input.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    domain_revision: int = Field(default=0, ge=0)
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    mandate_ref: Reference
    mandate_version: int = Field(ge=1)
    mandate_content_hash: ContentHash
    # Optional solely for histories/one-shot Mandates predating the cycle
    # contract. New automatic multi-round Supervisors require this pair.
    official_research_cycle_authority: LiveOfficialResearchCycleAuthorityV1 | None = None
    official_research_cycle_authority_hash: ContentHash | None = None
    initial_run_input: LiveResearchTeamRunInputV1
    continue_as_new_every: int = Field(default=20, ge=1, le=100)
    checkpoint: LiveResearchSupervisorCheckpointV1 = Field(
        default_factory=LiveResearchSupervisorCheckpointV1
    )

    @model_validator(mode="after")
    def children_and_checkpoint_match_supervisor_fence(
        self,
    ) -> LiveResearchSupervisorInputV1:
        cycle = self.official_research_cycle_authority
        cycle_hash = self.official_research_cycle_authority_hash
        if (cycle is None) != (cycle_hash is None):
            raise ValueError("official research cycle authority and hash must appear together")
        if cycle is not None and cycle.content_hash != cycle_hash:
            raise ValueError("official research cycle authority hash drifted")
        if not _run_matches_supervisor_scope(self.initial_run_input, self):
            raise ValueError("initial TeamRun input must match the Supervisor fence")
        for wake in self.checkpoint.pending_wakes:
            if not _control_matches_supervisor_scope(wake, self):
                raise ValueError("checkpoint wake must match the Supervisor control fence")
            if not _run_matches_supervisor_scope(wake.run_input, self):
                raise ValueError("checkpoint TeamRun input must match the Supervisor fence")
        if self.checkpoint.last_applied_revision > self.domain_revision:
            raise ValueError("checkpoint revision exceeds Supervisor input revision")
        if (
            not self.checkpoint.initial_run_consumed
            and self.initial_run_input.team_run_id in self.checkpoint.accepted_team_run_ids
        ):
            raise ValueError("an unconsumed initial TeamRun cannot already be accepted")
        return self


class LiveResearchSupervisorSnapshotV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-supervisor-snapshot.v1"] = (
        "showra.growth.live-research-supervisor-snapshot.v1"
    )
    organization_id: Reference | None = None
    team_id: Reference | None = None
    runtime_binding_id: Reference | None = None
    supervisor_workflow_id: Reference | None = None
    activation_epoch: int | None = Field(default=None, ge=1)
    binding_generation: int | None = Field(default=None, ge=1)
    status: LiveResearchSupervisorStatusV1
    workflow_run_id: Reference
    continuation_count: int = Field(ge=0)
    completed_team_runs: int = Field(ge=0)
    failed_team_runs: int = Field(ge=0)
    active_child_workflow_id: Reference | None = None
    active_team_run_id: Reference | None = None
    pending_wake_count: int = Field(ge=0, le=8)
    pause_requested: bool
    stop_requested: bool
    duplicate_command_count: int = Field(ge=0)
    rejected_command_count: int = Field(ge=0)
    last_applied_revision: int = Field(ge=0)
    causal_ordering_enabled: Literal[True] = True
    last_team_run_id: Reference | None = None
    last_team_run_result_ref: Reference | None = None
    last_team_run_result_hash: ContentHash | None = None
    last_team_run_outcome: LiveResearchTeamOutcomeV1 | None = None
    last_failure_reason_code: ReasonCode | None = None
    supervisor_provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0


class LiveResearchSupervisorResultV1(StrictLiveResearchTeamDTO):
    schema_version: Literal["showra.growth.live-research-supervisor-result.v1"] = (
        "showra.growth.live-research-supervisor-result.v1"
    )
    organization_id: Reference
    team_id: Reference
    runtime_binding_id: Reference
    supervisor_workflow_id: Reference
    activation_epoch: int = Field(ge=1)
    binding_generation: int = Field(ge=1)
    final_status: Literal[LiveResearchSupervisorStatusV1.STOPPED] = (
        LiveResearchSupervisorStatusV1.STOPPED
    )
    continuation_count: int = Field(ge=0)
    completed_team_runs: int = Field(ge=0)
    failed_team_runs: int = Field(ge=0)
    last_team_run_id: Reference | None = None
    last_team_run_result_ref: Reference | None = None
    last_team_run_result_hash: ContentHash | None = None
    last_team_run_outcome: LiveResearchTeamOutcomeV1 | None = None
    last_failure_reason_code: ReasonCode | None = None
    supervisor_provider_call_count: Literal[0] = 0
    provider_send_count: Literal[0] = 0
    customer_side_effect_count: Literal[0] = 0
    external_side_effect_count: Literal[0] = 0

    @model_validator(mode="after")
    def compact_result_lineage_is_complete(self) -> LiveResearchSupervisorResultV1:
        values = (
            self.last_team_run_id,
            self.last_team_run_result_ref,
            self.last_team_run_result_hash,
            self.last_team_run_outcome,
        )
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError("last TeamRun result lineage must be complete")
        if self.completed_team_runs == 0 and any(value is not None for value in values):
            raise ValueError("a zero-completion result cannot carry TeamRun result lineage")
        if self.completed_team_runs > 0 and not all(value is not None for value in values):
            raise ValueError("completed TeamRuns require compact result lineage")
        return self


def canonical_live_research_team_result_hash_v1(
    result: LiveResearchTeamRunResultV1,
) -> str:
    """Return a deterministic raw sha256 for compact Supervisor lineage."""

    payload = json.dumps(
        result.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def live_research_team_result_ref_v1(team_run_id: str) -> str:
    """Derive a bounded ref without copying an arbitrarily long TeamRun ID."""

    normalized = team_run_id.strip()
    if not normalized:
        raise ValueError("team_run_id must not be empty")
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]
    return f"live-research-team-result:{digest}:v1"


def _assert_unique(values: tuple[str, ...], *, field: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{field} must be unique")


def _run_matches_control_scope(
    run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2,
    command: LiveResearchSupervisorControlCommandV1,
) -> bool:
    return (
        run_input.organization_id == command.organization_id
        and run_input.team_id == command.team_id
        and run_input.runtime_binding_id == command.runtime_binding_id
        and run_input.activation_epoch == command.activation_epoch
        and run_input.binding_generation == command.binding_generation
    )


def _control_matches_supervisor_scope(
    command: LiveResearchSupervisorControlCommandV1,
    supervisor: LiveResearchSupervisorInputV1,
) -> bool:
    return (
        command.organization_id == supervisor.organization_id
        and command.team_id == supervisor.team_id
        and command.runtime_binding_id == supervisor.runtime_binding_id
        and command.supervisor_workflow_id == supervisor.supervisor_workflow_id
        and command.activation_epoch == supervisor.activation_epoch
        and command.binding_generation == supervisor.binding_generation
    )


def _run_matches_supervisor_scope(
    run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2,
    supervisor: LiveResearchSupervisorInputV1,
) -> bool:
    return (
        run_input.organization_id == supervisor.organization_id
        and run_input.team_id == supervisor.team_id
        and run_input.runtime_binding_id == supervisor.runtime_binding_id
        and run_input.activation_epoch == supervisor.activation_epoch
        and run_input.binding_generation == supervisor.binding_generation
        and run_input.execution_mode == supervisor.execution_mode
        and run_input.execution_profile == supervisor.execution_profile
        and run_input.mandate_ref == supervisor.mandate_ref
        and run_input.mandate_version == supervisor.mandate_version
        and run_input.mandate_content_hash == supervisor.mandate_content_hash
        and run_input.official_research_cycle_authority
        == supervisor.official_research_cycle_authority
        and run_input.official_research_cycle_authority_hash
        == supervisor.official_research_cycle_authority_hash
    )


__all__ = [
    "LiveResearchRecoveryWakeFenceV1",
    "LiveResearchSupervisorCheckpointV1",
    "LiveResearchSupervisorControlCommandV1",
    "LiveResearchSupervisorInputV1",
    "LiveResearchSupervisorResultV1",
    "LiveResearchSupervisorSnapshotV1",
    "LiveResearchSupervisorStatusV1",
    "LiveResearchSupervisorWakeCommandV1",
    "canonical_live_research_team_result_hash_v1",
    "live_research_team_result_ref_v1",
]
