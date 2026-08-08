"""Long-lived, compact Supervisor for bounded runtime probes."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import CancelledError, ChildWorkflowError
from temporalio.exceptions import TimeoutError as TemporalTimeoutError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

from .contracts import (
    RuntimeCancelCommandV1,
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorCheckpointV1,
    SupervisorInputV1,
    SupervisorResultV1,
    SupervisorSnapshotV1,
    SupervisorStatus,
    TeamRunInputV1,
)
from .names import (
    COMPANY_GROWTH_SUPERVISOR_WORKFLOW_V1,
    SUPERVISOR_CANCEL_TEAM_RUN_SIGNAL_V1,
    SUPERVISOR_CAUSAL_COMMANDS_PATCH_V1,
    SUPERVISOR_INITIAL_PATCH_V1,
    SUPERVISOR_PAUSE_SIGNAL_V1,
    SUPERVISOR_RESUME_SIGNAL_V1,
    SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1,
    SUPERVISOR_SNAPSHOT_QUERY_V1,
    SUPERVISOR_STOP_SIGNAL_V1,
    SUPERVISOR_WAKE_SIGNAL_V1,
)
from .workflows import CompanyGrowthTeamRunWorkflow


@workflow.defn(
    name=COMPANY_GROWTH_SUPERVISOR_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.AUTO_UPGRADE,
)
class CompanyGrowthSupervisorWorkflow:
    """Wait for commands and run at most one bounded probe child at a time."""

    def __init__(self) -> None:
        self._input: SupervisorInputV1 | None = None
        self._status = SupervisorStatus.STARTING
        self._pause_requested = False
        self._stop_requested = False
        self._pending_probe: TeamRunInputV1 | None = None
        self._active_child_workflow_id: str | None = None
        self._active_child_handle: Any | None = None
        self._continuation_count = 0
        self._completed_team_runs = 0
        self._runs_since_continue_as_new = 0
        self._last_team_run_id: str | None = None
        self._last_artifact_status: str | None = None
        self._seen_command_ids: list[str] = []
        self._duplicate_command_count = 0
        self._rejected_command_count = 0
        self._last_applied_revision = 0
        self._causal_commands_enabled = False
        self._signal_initialization_barrier_enabled = False
        self._signals_initialized = False

    @workflow.query(name=SUPERVISOR_SNAPSHOT_QUERY_V1)
    def snapshot(self) -> SupervisorSnapshotV1:
        return SupervisorSnapshotV1(
            organization_id=self._input.organization_id if self._input else None,
            team_id=self._input.team_id if self._input else None,
            runtime_binding_id=self._input.runtime_binding_id if self._input else None,
            activation_epoch=self._input.activation_epoch if self._input else None,
            binding_generation=self._input.binding_generation if self._input else None,
            status=self._status,
            workflow_run_id=workflow.info().run_id,
            continuation_count=self._continuation_count,
            completed_team_runs=self._completed_team_runs,
            active_child_workflow_id=self._active_child_workflow_id,
            pending_team_run_id=(self._pending_probe.team_run_id if self._pending_probe else None),
            last_team_run_id=self._last_team_run_id,
            last_artifact_status=self._last_artifact_status,
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            causal_ordering_enabled=self._causal_commands_enabled,
        )

    @workflow.signal(name=SUPERVISOR_PAUSE_SIGNAL_V1)
    async def pause(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = True
        self._status = (
            SupervisorStatus.DRAINING
            if self._active_child_handle is not None
            else SupervisorStatus.PAUSED
        )

    @workflow.signal(name=SUPERVISOR_RESUME_SIGNAL_V1)
    async def resume(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = False
        self._status = SupervisorStatus.RUNNING

    @workflow.signal(name=SUPERVISOR_STOP_SIGNAL_V1)
    async def stop(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        self._stop_requested = True
        self._status = SupervisorStatus.STOPPING
        if self._active_child_handle is not None:
            self._active_child_handle.cancel()

    @workflow.signal(name=SUPERVISOR_WAKE_SIGNAL_V1)
    async def wake(self, command: RuntimeWakeCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        # A causally newer WAKE can overtake its preceding RESUME in the
        # outbox. WAKE is only issued while PostgreSQL desires RUNNING, so it
        # safely subsumes that earlier RESUME.
        if self._causal_commands_enabled:
            self._pause_requested = False
            self._status = SupervisorStatus.RUNNING
        if self._pending_probe is not None or not self._probe_matches_scope(command.probe):
            self._rejected_command_count += 1
            return
        self._pending_probe = command.probe

    @workflow.signal(name=SUPERVISOR_CANCEL_TEAM_RUN_SIGNAL_V1)
    async def cancel_team_run(self, command: RuntimeCancelCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._causal_commands_enabled:
            self._apply_desired_state(command.desired_state)

        pending = self._pending_probe
        if pending is not None and (
            pending.team_run_id == command.team_run_id
            and pending.child_workflow_id == command.child_workflow_id
        ):
            # PostgreSQL was terminalized before Signal delivery. Removing the
            # pending child is the remaining durable Workflow-side effect.
            self._pending_probe = None
            return
        if (
            self._active_child_handle is not None
            and self._active_child_workflow_id == command.child_workflow_id
        ):
            self._active_child_handle.cancel()
            return
        # The result may have won the race before the cancel Signal arrived.
        self._rejected_command_count += 1

    @workflow.run
    async def run(self, run_input: SupervisorInputV1) -> SupervisorResultV1:
        self._input = run_input
        workflow.patched(SUPERVISOR_INITIAL_PATCH_V1)
        self._causal_commands_enabled = workflow.patched(SUPERVISOR_CAUSAL_COMMANDS_PATCH_V1)
        self._signal_initialization_barrier_enabled = workflow.patched(
            SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1
        )
        self._restore(run_input)
        self._status = SupervisorStatus.RUNNING
        self._signals_initialized = True
        if self._signal_initialization_barrier_enabled:
            await workflow.wait_condition(
                workflow.all_handlers_finished,
                timeout_summary="drain pre-initialization Growth Supervisor signals",
            )

        while True:
            if self._stop_requested:
                await self._cancel_pending_probe()
                return self._stopped_result()

            if self._pause_requested:
                self._status = SupervisorStatus.PAUSED
                await workflow.wait_condition(
                    lambda: not self._pause_requested or self._stop_requested,
                    timeout_summary="wait for Growth Supervisor resume or stop",
                )
                continue

            if self._runs_since_continue_as_new >= run_input.continue_as_new_every:
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary="wait for Supervisor handlers before Continue-As-New",
                )
                workflow.continue_as_new(
                    run_input.model_copy(update={"checkpoint": self._checkpoint()})
                )

            if self._pending_probe is None:
                self._status = SupervisorStatus.RUNNING
                await workflow.wait_condition(
                    lambda: (
                        self._pending_probe is not None
                        or self._pause_requested
                        or self._stop_requested
                    ),
                    timeout_summary="wait for a bounded runtime probe command",
                )
                continue

            probe = self._pending_probe
            self._pending_probe = None
            await self._run_probe_child(probe)
            if self._stop_requested:
                await self._cancel_pending_probe()
                return self._stopped_result()

    def _restore(self, run_input: SupervisorInputV1) -> None:
        checkpoint = run_input.checkpoint
        self._continuation_count = checkpoint.continuation_count
        self._completed_team_runs = checkpoint.completed_team_runs
        self._runs_since_continue_as_new = checkpoint.runs_since_continue_as_new
        self._last_team_run_id = checkpoint.last_team_run_id
        self._last_artifact_status = checkpoint.last_artifact_status
        self._seen_command_ids = list(checkpoint.seen_command_ids)
        self._duplicate_command_count = checkpoint.duplicate_command_count
        self._rejected_command_count = checkpoint.rejected_command_count
        self._last_applied_revision = checkpoint.last_applied_revision
        if self._causal_commands_enabled:
            self._last_applied_revision = max(
                self._last_applied_revision,
                run_input.domain_revision,
            )
        self._pending_probe = checkpoint.pending_probe
        if not checkpoint.initial_probe_consumed and self._pending_probe is None:
            self._pending_probe = run_input.initial_probe

    async def _run_probe_child(self, probe: TeamRunInputV1) -> None:
        if not self._probe_matches_scope(probe):
            self._rejected_command_count += 1
            return

        self._status = SupervisorStatus.RUNNING
        self._active_child_workflow_id = probe.child_workflow_id
        child_handle = await workflow.start_child_workflow(
            CompanyGrowthTeamRunWorkflow.run,
            probe,
            id=probe.child_workflow_id,
            task_queue=workflow.info().task_queue,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(seconds=probe.deadline_seconds),
            run_timeout=timedelta(seconds=probe.deadline_seconds),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        try:
            result = await child_handle
        except asyncio.CancelledError:
            await asyncio.shield(
                CompanyGrowthTeamRunWorkflow.finalize_terminal(
                    probe,
                    final_status="CANCELLED",
                    error_code="TEMPORAL_CHILD_CANCELLED",
                )
            )
            raise
        except (CancelledError, ChildWorkflowError) as exc:
            final_status, error_code = self._classify_child_terminal(exc)
            await CompanyGrowthTeamRunWorkflow.finalize_terminal(
                probe,
                final_status=final_status,
                error_code=error_code,
            )
            self._last_team_run_id = probe.team_run_id
            if final_status != "CANCELLED":
                self._status = SupervisorStatus.DEGRADED
            return
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None

        self._completed_team_runs += 1
        self._runs_since_continue_as_new += 1
        self._last_team_run_id = result.team_run_id
        self._last_artifact_status = result.artifact.status
        if self._pause_requested:
            self._status = SupervisorStatus.PAUSED

    async def _cancel_pending_probe(self) -> None:
        probe = self._pending_probe
        self._pending_probe = None
        if probe is None:
            return
        await CompanyGrowthTeamRunWorkflow.finalize_terminal(
            probe,
            final_status="CANCELLED",
            error_code="TEMPORAL_SUPERVISOR_STOPPED",
        )

    @staticmethod
    def _classify_child_terminal(exc: BaseException) -> tuple[str, str]:
        current: BaseException | None = exc
        while current is not None:
            if isinstance(current, CancelledError):
                return "CANCELLED", "TEMPORAL_CHILD_CANCELLED"
            if isinstance(current, TemporalTimeoutError):
                return "TIMED_OUT", "TEMPORAL_CHILD_TIMED_OUT"
            cause = getattr(current, "cause", None)
            current = cause if isinstance(cause, BaseException) else None
        return "FAILED", "TEMPORAL_CHILD_FAILED"

    def _accept_control_command(self, command: RuntimeControlCommandV1) -> bool:
        if command.command_id in self._seen_command_ids:
            self._duplicate_command_count += 1
            return False
        if self._input is None or not self._command_matches_scope(command):
            self._rejected_command_count += 1
            return False
        if self._causal_commands_enabled and command.domain_revision <= self._last_applied_revision:
            self._rejected_command_count += 1
            return False
        self._seen_command_ids.append(command.command_id)
        self._seen_command_ids = self._seen_command_ids[-64:]
        if self._causal_commands_enabled:
            self._last_applied_revision = command.domain_revision
        return True

    async def _wait_for_signal_initialization(self) -> None:
        if self._signals_initialized:
            return
        if not self._signal_initialization_barrier_enabled:
            self._signal_initialization_barrier_enabled = workflow.patched(
                SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1
            )
        if self._signal_initialization_barrier_enabled:
            await workflow.wait_condition(
                lambda: self._signals_initialized,
                timeout_summary="wait for Growth Supervisor signal initialization",
            )

    def _apply_desired_state(self, desired_state: str) -> None:
        if desired_state == "STOPPED":
            self._stop_requested = True
            self._status = SupervisorStatus.STOPPING
            if self._active_child_handle is not None:
                self._active_child_handle.cancel()
            return
        if self._stop_requested:
            return
        if desired_state == "PAUSED":
            self._pause_requested = True
            self._status = (
                SupervisorStatus.DRAINING
                if self._active_child_handle is not None
                else SupervisorStatus.PAUSED
            )
            return
        self._pause_requested = False
        self._status = SupervisorStatus.RUNNING

    def _command_matches_scope(self, command: RuntimeControlCommandV1) -> bool:
        assert self._input is not None
        return (
            command.organization_id == self._input.organization_id
            and command.team_id == self._input.team_id
            and command.runtime_binding_id == self._input.runtime_binding_id
            and command.activation_epoch == self._input.activation_epoch
            and command.binding_generation == self._input.binding_generation
        )

    def _probe_matches_scope(self, probe: TeamRunInputV1) -> bool:
        assert self._input is not None
        return (
            probe.organization_id == self._input.organization_id
            and probe.team_id == self._input.team_id
            and probe.runtime_binding_id == self._input.runtime_binding_id
            and probe.activation_epoch == self._input.activation_epoch
            and probe.binding_generation == self._input.binding_generation
            and probe.execution_mode == "DRY_RUN"
            and probe.execution_profile == "RUNTIME_PROBE"
            and probe.scenario_id is None
            and probe.scenario_version is None
            and probe.scenario_content_hash is None
        )

    def _checkpoint(self) -> SupervisorCheckpointV1:
        return SupervisorCheckpointV1(
            continuation_count=self._continuation_count + 1,
            completed_team_runs=self._completed_team_runs,
            runs_since_continue_as_new=0,
            initial_probe_consumed=True,
            last_team_run_id=self._last_team_run_id,
            last_artifact_status=self._last_artifact_status,
            pending_probe=self._pending_probe,
            seen_command_ids=tuple(self._seen_command_ids),
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
        )

    def _stopped_result(self) -> SupervisorResultV1:
        assert self._input is not None
        self._status = SupervisorStatus.STOPPED
        return SupervisorResultV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            continuation_count=self._continuation_count,
            completed_team_runs=self._completed_team_runs,
            last_team_run_id=self._last_team_run_id,
            last_artifact_status=self._last_artifact_status,
        )
