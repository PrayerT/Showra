"""Long-lived GrowthProgram Supervisor with bounded Program Journey children."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, ChildWorkflowError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

from .journey_contracts_v2 import ProgramJourneyRunInputV2
from .journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from .program_supervisor_contracts import (
    ProgramSupervisorCheckpointV2,
    ProgramSupervisorCompletionReceiptV2,
    ProgramSupervisorCompletionRequestV2,
    ProgramSupervisorControlCommandV2,
    ProgramSupervisorCyclePlanV2,
    ProgramSupervisorCycleRequestV2,
    ProgramSupervisorDisposition,
    ProgramSupervisorInputV2,
    ProgramSupervisorResultV2,
    ProgramSupervisorSnapshotV2,
    ProgramSupervisorStatus,
    ProgramSupervisorTriggerKind,
    ProgramSupervisorTriggerV2,
    ProgramSupervisorWakeCommandV2,
)
from .program_supervisor_names import (
    COMPLETE_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
    PLAN_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
    PROGRAM_GROWTH_SUPERVISOR_WORKFLOW_V2,
    PROGRAM_SUPERVISOR_COMPLETION_RECONCILIATION_PATCH_V2,
    PROGRAM_SUPERVISOR_INITIAL_PATCH_V2,
    PROGRAM_SUPERVISOR_PAUSE_SIGNAL_V2,
    PROGRAM_SUPERVISOR_RESUME_SIGNAL_V2,
    PROGRAM_SUPERVISOR_SIGNAL_BARRIER_PATCH_V2,
    PROGRAM_SUPERVISOR_SNAPSHOT_QUERY_V2,
    PROGRAM_SUPERVISOR_STOP_SIGNAL_V2,
    PROGRAM_SUPERVISOR_WAKE_SIGNAL_V2,
)

PROGRAM_SUPERVISOR_ACTIVITY_RETRY_POLICY_V2 = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=2),
    maximum_attempts=5,
    non_retryable_error_types=[
        "ProgramSupervisorPlanBoundaryViolated",
        "ProgramSupervisorChildBoundaryViolated",
        "ProgramSupervisorReconciliationBoundaryViolated",
        "ProgramSupervisorChildResultBoundaryViolated",
        "ProgramSupervisorCompletionBoundaryViolated",
    ],
)


@workflow.defn(
    name=PROGRAM_GROWTH_SUPERVISOR_WORKFLOW_V2,
    versioning_behavior=VersioningBehavior.AUTO_UPGRADE,
)
class ProgramGrowthSupervisorWorkflowV2:
    """Wait on Signal/Timer and run at most one Program Journey child."""

    def __init__(self) -> None:
        self._input: ProgramSupervisorInputV2 | None = None
        self._status = ProgramSupervisorStatus.STARTING
        self._pause_requested = False
        self._stop_requested = False
        self._active_child_workflow_id: str | None = None
        self._active_child_handle: Any | None = None
        self._continuation_count = 0
        self._completed_campaign_runs = 0
        self._cycles_since_continue_as_new = 0
        self._timer_sequence = 0
        self._initial_timer_consumed = False
        self._reconciliation_pending = False
        self._pending_wakes: list[ProgramSupervisorWakeCommandV2] = []
        self._seen_command_ids: list[str] = []
        self._seen_wake_refs: list[str] = []
        self._duplicate_command_count = 0
        self._rejected_command_count = 0
        self._last_applied_revision = 0
        self._last_team_run_id: str | None = None
        self._last_campaign_ref: str | None = None
        self._last_completion_fingerprint: str | None = None
        self._last_program_memory_ref: str | None = None
        self._last_program_memory_content_hash: str | None = None
        self._last_program_memory_version: int | None = None
        self._next_wake_delay_seconds: int | None = None
        self._signal_barrier_enabled = False
        self._completion_reconciliation_enabled = False
        self._signals_initialized = False

    @workflow.query(name=PROGRAM_SUPERVISOR_SNAPSHOT_QUERY_V2)
    def snapshot(self) -> ProgramSupervisorSnapshotV2:
        return ProgramSupervisorSnapshotV2(
            organization_id=self._input.organization_id if self._input else None,
            team_id=self._input.team_id if self._input else None,
            runtime_binding_id=self._input.runtime_binding_id if self._input else None,
            supervisor_workflow_id=(self._input.supervisor_workflow_id if self._input else None),
            activation_epoch=self._input.activation_epoch if self._input else None,
            binding_generation=self._input.binding_generation if self._input else None,
            program_ref=self._input.program_ref if self._input else None,
            status=self._status,
            workflow_run_id=workflow.info().run_id,
            continuation_count=self._continuation_count,
            completed_campaign_runs=self._completed_campaign_runs,
            active_child_workflow_id=self._active_child_workflow_id,
            pending_wake_count=len(self._pending_wakes),
            reconciliation_pending=self._reconciliation_pending,
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            last_team_run_id=self._last_team_run_id,
            last_campaign_ref=self._last_campaign_ref,
            last_completion_fingerprint=self._last_completion_fingerprint,
            last_program_memory_ref=self._last_program_memory_ref,
            last_program_memory_version=self._last_program_memory_version,
            next_wake_delay_seconds=self._next_wake_delay_seconds,
        )

    @workflow.signal(name=PROGRAM_SUPERVISOR_PAUSE_SIGNAL_V2)
    async def pause(self, command: ProgramSupervisorControlCommandV2) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = True
        self._status = (
            ProgramSupervisorStatus.DRAINING
            if self._active_child_handle is not None
            else ProgramSupervisorStatus.PAUSED
        )

    @workflow.signal(name=PROGRAM_SUPERVISOR_RESUME_SIGNAL_V2)
    async def resume(self, command: ProgramSupervisorControlCommandV2) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = False
        self._status = ProgramSupervisorStatus.RUNNING

    @workflow.signal(name=PROGRAM_SUPERVISOR_STOP_SIGNAL_V2)
    async def stop(self, command: ProgramSupervisorControlCommandV2) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        self._stop_requested = True
        # Stop drains a bounded child.  Clearing/cancelling it before its result
        # has passed the completion Activity could strand a RUNNING TeamRun.
        self._status = ProgramSupervisorStatus.STOPPING

    @workflow.signal(name=PROGRAM_SUPERVISOR_WAKE_SIGNAL_V2)
    async def wake(self, command: ProgramSupervisorWakeCommandV2) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        if command.event_ref in self._seen_wake_refs:
            self._duplicate_command_count += 1
            return
        if len(self._pending_wakes) >= 16:
            self._rejected_command_count += 1
            return
        self._seen_wake_refs.append(command.event_ref)
        self._seen_wake_refs = self._seen_wake_refs[-64:]
        self._pending_wakes.append(command)

    @workflow.run
    async def run(self, run_input: ProgramSupervisorInputV2) -> ProgramSupervisorResultV2:
        self._input = run_input
        workflow.patched(PROGRAM_SUPERVISOR_INITIAL_PATCH_V2)
        self._signal_barrier_enabled = workflow.patched(PROGRAM_SUPERVISOR_SIGNAL_BARRIER_PATCH_V2)
        self._completion_reconciliation_enabled = workflow.patched(
            PROGRAM_SUPERVISOR_COMPLETION_RECONCILIATION_PATCH_V2
        )
        self._assert_boundary(run_input)
        self._restore(run_input)
        self._status = ProgramSupervisorStatus.RUNNING
        self._signals_initialized = True
        if self._signal_barrier_enabled:
            await workflow.wait_condition(
                workflow.all_handlers_finished,
                timeout_summary="drain pre-initialization Program Supervisor signals",
            )

        while True:
            if self._stop_requested and self._active_child_handle is None:
                return self._stopped_result()

            if self._pause_requested and self._active_child_handle is None:
                self._status = ProgramSupervisorStatus.PAUSED
                await workflow.wait_condition(
                    lambda: not self._pause_requested or self._stop_requested,
                    timeout_summary="wait for Program Supervisor resume or stop",
                )
                continue

            if self._should_continue_as_new():
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary="wait for Program Supervisor handlers before continuation",
                )
                checkpoint = self._checkpoint()
                workflow.continue_as_new(
                    run_input.model_copy(
                        update={
                            "domain_revision": checkpoint.last_applied_revision,
                            "checkpoint": checkpoint,
                        }
                    )
                )

            trigger = await self._next_trigger()
            if trigger is None:
                continue
            plan = await self._plan_cycle(trigger)
            self._cycles_since_continue_as_new += 1
            await self._apply_plan(trigger, plan)

    def _restore(self, run_input: ProgramSupervisorInputV2) -> None:
        checkpoint = run_input.checkpoint
        self._continuation_count = checkpoint.continuation_count
        self._completed_campaign_runs = checkpoint.completed_campaign_runs
        self._cycles_since_continue_as_new = checkpoint.cycles_since_continue_as_new
        self._timer_sequence = checkpoint.timer_sequence
        self._initial_timer_consumed = checkpoint.initial_timer_consumed
        self._reconciliation_pending = checkpoint.reconciliation_pending
        self._pending_wakes = list(checkpoint.pending_wakes)
        self._seen_command_ids = list(checkpoint.seen_command_ids)
        self._seen_wake_refs = list(checkpoint.seen_wake_refs)
        self._duplicate_command_count = checkpoint.duplicate_command_count
        self._rejected_command_count = checkpoint.rejected_command_count
        self._last_applied_revision = max(
            run_input.domain_revision,
            checkpoint.last_applied_revision,
        )
        self._last_team_run_id = checkpoint.last_team_run_id
        self._last_campaign_ref = checkpoint.last_campaign_ref
        self._last_completion_fingerprint = checkpoint.last_completion_fingerprint
        self._last_program_memory_ref = checkpoint.last_program_memory_ref
        self._last_program_memory_content_hash = checkpoint.last_program_memory_content_hash
        self._last_program_memory_version = checkpoint.last_program_memory_version
        self._next_wake_delay_seconds = (
            checkpoint.next_wake_delay_seconds
            if checkpoint.initial_timer_consumed
            else run_input.initial_timer_delay_seconds
        )

    async def _next_trigger(self) -> ProgramSupervisorTriggerV2 | None:
        if self._completion_reconciliation_enabled and self._reconciliation_pending:
            assert self._last_team_run_id is not None
            return ProgramSupervisorTriggerV2(
                kind=ProgramSupervisorTriggerKind.RECONCILIATION,
                trigger_ref=f"program-supervisor-reconcile:{self._last_team_run_id}",
                event_type="PROGRAM_CAMPAIGN_COMPLETED",
            )
        if self._pending_wakes:
            command = self._pending_wakes.pop(0)
            return ProgramSupervisorTriggerV2(
                kind=ProgramSupervisorTriggerKind(command.wake_kind.value),
                trigger_ref=command.event_ref,
                event_type=command.event_type,
            )

        delay_seconds = self._next_wake_delay_seconds
        if delay_seconds is None:
            self._status = ProgramSupervisorStatus.WAITING
            await workflow.wait_condition(
                lambda: bool(self._pending_wakes) or self._pause_requested or self._stop_requested,
                timeout_summary="wait for Program Supervisor wake or control command",
            )
            return None

        self._status = ProgramSupervisorStatus.WAITING
        if not self._initial_timer_consumed:
            self._initial_timer_consumed = True
        try:
            await workflow.wait_condition(
                lambda: bool(self._pending_wakes) or self._pause_requested or self._stop_requested,
                timeout=timedelta(seconds=delay_seconds),
                timeout_summary="wait for Program Supervisor business Timer",
            )
        except TimeoutError:
            self._timer_sequence += 1
            self._next_wake_delay_seconds = None
            return ProgramSupervisorTriggerV2(
                kind=ProgramSupervisorTriggerKind.TIMER,
                trigger_ref=f"program-supervisor-timer:{self._timer_sequence}",
                event_type="PROGRAM_PERIODIC_TIMER",
            )
        return None

    async def _plan_cycle(
        self,
        trigger: ProgramSupervisorTriggerV2,
    ) -> ProgramSupervisorCyclePlanV2:
        assert self._input is not None
        request = ProgramSupervisorCycleRequestV2(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            supervisor_workflow_id=self._input.supervisor_workflow_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            domain_revision=self._last_applied_revision,
            execution_mode=self._input.execution_mode,
            execution_profile=self._input.execution_profile,
            scenario_id=self._input.scenario_id,
            scenario_version=self._input.scenario_version,
            scenario_content_hash=self._input.scenario_content_hash,
            mandate_ref=self._input.mandate_ref,
            mandate_version=self._input.mandate_version,
            program_ref=self._input.program_ref,
            program_fingerprint=self._input.program_fingerprint,
            trigger=trigger,
            last_team_run_id=self._last_team_run_id,
            last_campaign_ref=self._last_campaign_ref,
            last_completion_fingerprint=self._last_completion_fingerprint,
            last_program_memory_ref=self._last_program_memory_ref,
            last_program_memory_content_hash=self._last_program_memory_content_hash,
            last_program_memory_version=self._last_program_memory_version,
        )
        return await workflow.execute_activity(
            PLAN_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
            request,
            result_type=ProgramSupervisorCyclePlanV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=PROGRAM_SUPERVISOR_ACTIVITY_RETRY_POLICY_V2,
        )

    async def _apply_plan(
        self,
        trigger: ProgramSupervisorTriggerV2,
        plan: ProgramSupervisorCyclePlanV2,
    ) -> None:
        receipt = plan.reconciliation_receipt
        if trigger.kind is ProgramSupervisorTriggerKind.RECONCILIATION and receipt is None:
            raise ApplicationError(
                "completed Program result could not be reconciled",
                type="ProgramSupervisorCompletedResultNotReconciled",
                non_retryable=True,
            )
        if receipt is not None:
            recovering_uncheckpointed_completion = self._last_team_run_id is None
            self._apply_completion_receipt(
                receipt,
                replay=not recovering_uncheckpointed_completion,
            )
            self._reconciliation_pending = False

        if plan.disposition is ProgramSupervisorDisposition.RUN_CHILD:
            assert plan.run_input is not None and plan.child_workflow_id is not None
            await self._run_child(trigger, plan.child_workflow_id, plan.run_input)
            return
        self._next_wake_delay_seconds = plan.next_wake_delay_seconds
        if plan.disposition is ProgramSupervisorDisposition.PAUSE:
            self._pause_requested = True
            self._status = ProgramSupervisorStatus.PAUSED
        elif plan.disposition is ProgramSupervisorDisposition.STOP:
            self._stop_requested = True
            self._status = ProgramSupervisorStatus.STOPPING
        elif plan.disposition is ProgramSupervisorDisposition.DEGRADE:
            self._status = ProgramSupervisorStatus.DEGRADED
        elif not self._pause_requested and not self._stop_requested:
            self._status = ProgramSupervisorStatus.RUNNING

    async def _run_child(
        self,
        trigger: ProgramSupervisorTriggerV2,
        child_workflow_id: str,
        run_input: ProgramJourneyRunInputV2,
    ) -> None:
        if self._active_child_handle is not None:
            raise ApplicationError(
                "Program Supervisor attempted concurrent children",
                type="ProgramSupervisorConcurrentChildRejected",
                non_retryable=True,
            )
        self._status = ProgramSupervisorStatus.RUNNING
        self._active_child_workflow_id = child_workflow_id
        child_handle = await workflow.start_child_workflow(
            ProgramJourneyOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=child_workflow_id,
            task_queue=workflow.info().task_queue,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(seconds=run_input.limits.deadline_seconds + 30),
            run_timeout=timedelta(seconds=run_input.limits.deadline_seconds + 30),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        try:
            result = await child_handle
            assert self._input is not None
            receipt = await workflow.execute_activity(
                COMPLETE_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
                ProgramSupervisorCompletionRequestV2(
                    organization_id=self._input.organization_id,
                    team_id=self._input.team_id,
                    runtime_binding_id=self._input.runtime_binding_id,
                    supervisor_workflow_id=self._input.supervisor_workflow_id,
                    activation_epoch=self._input.activation_epoch,
                    binding_generation=self._input.binding_generation,
                    program_ref=self._input.program_ref,
                    program_fingerprint=self._input.program_fingerprint,
                    trigger=trigger,
                    child_workflow_run_id=child_handle.first_execution_run_id,
                    result=result,
                ),
                result_type=ProgramSupervisorCompletionReceiptV2,
                schedule_to_close_timeout=timedelta(seconds=60),
                start_to_close_timeout=timedelta(seconds=40),
                retry_policy=PROGRAM_SUPERVISOR_ACTIVITY_RETRY_POLICY_V2,
            )
            self._apply_completion_receipt(receipt, replay=False)
            self._reconciliation_pending = self._completion_reconciliation_enabled
        except asyncio.CancelledError:
            raise
        except ChildWorkflowError as exc:
            self._status = ProgramSupervisorStatus.DEGRADED
            self._next_wake_delay_seconds = None
            raise ApplicationError(
                "bounded Program Journey child failed before durable completion",
                type="ProgramSupervisorChildFailed",
                non_retryable=True,
            ) from exc
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None

    def _apply_completion_receipt(
        self,
        receipt: ProgramSupervisorCompletionReceiptV2,
        *,
        replay: bool,
    ) -> None:
        if self._last_team_run_id == receipt.team_run_id:
            if self._last_completion_fingerprint != receipt.completion_fingerprint:
                raise ApplicationError(
                    "completed Program result changed during reconciliation",
                    type="ProgramSupervisorCompletionConflict",
                    non_retryable=True,
                )
        elif replay:
            raise ApplicationError(
                "reconciliation returned an unexpected completed TeamRun",
                type="ProgramSupervisorCompletionConflict",
                non_retryable=True,
            )
        else:
            self._completed_campaign_runs += 1

        self._last_team_run_id = receipt.team_run_id
        self._last_campaign_ref = receipt.campaign_ref
        self._last_completion_fingerprint = receipt.completion_fingerprint
        if receipt.program_memory_ref is not None:
            self._last_program_memory_ref = receipt.program_memory_ref
            self._last_program_memory_content_hash = receipt.program_memory_content_hash
            self._last_program_memory_version = receipt.program_memory_version
        self._next_wake_delay_seconds = receipt.next_wake_delay_seconds
        if receipt.program_status == "REVIEW":
            self._pause_requested = True
            self._status = ProgramSupervisorStatus.PAUSED
        elif receipt.program_status == "INVALIDATED":
            self._stop_requested = True
            self._status = ProgramSupervisorStatus.STOPPING
        elif not self._pause_requested and not self._stop_requested:
            self._status = ProgramSupervisorStatus.RUNNING

    def _should_continue_as_new(self) -> bool:
        assert self._input is not None
        return (
            self._active_child_handle is None
            and not self._pause_requested
            and not self._stop_requested
            and not self._reconciliation_pending
            and (
                self._cycles_since_continue_as_new >= self._input.continue_as_new_every
                or workflow.info().is_continue_as_new_suggested()
            )
        )

    def _checkpoint(self) -> ProgramSupervisorCheckpointV2:
        return ProgramSupervisorCheckpointV2(
            continuation_count=self._continuation_count + 1,
            completed_campaign_runs=self._completed_campaign_runs,
            cycles_since_continue_as_new=0,
            timer_sequence=self._timer_sequence,
            initial_timer_consumed=self._initial_timer_consumed,
            reconciliation_pending=self._reconciliation_pending,
            pending_wakes=tuple(self._pending_wakes),
            seen_command_ids=tuple(self._seen_command_ids),
            seen_wake_refs=tuple(self._seen_wake_refs),
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            last_team_run_id=self._last_team_run_id,
            last_campaign_ref=self._last_campaign_ref,
            last_completion_fingerprint=self._last_completion_fingerprint,
            last_program_memory_ref=self._last_program_memory_ref,
            last_program_memory_content_hash=self._last_program_memory_content_hash,
            last_program_memory_version=self._last_program_memory_version,
            next_wake_delay_seconds=self._next_wake_delay_seconds,
        )

    def _accept_control_command(
        self,
        command: ProgramSupervisorControlCommandV2,
    ) -> bool:
        if command.command_id in self._seen_command_ids:
            self._duplicate_command_count += 1
            return False
        if self._input is None or not self._command_matches_scope(command):
            self._rejected_command_count += 1
            return False
        if command.domain_revision <= self._last_applied_revision:
            self._rejected_command_count += 1
            return False
        self._seen_command_ids.append(command.command_id)
        self._seen_command_ids = self._seen_command_ids[-64:]
        self._last_applied_revision = command.domain_revision
        return True

    def _command_matches_scope(
        self,
        command: ProgramSupervisorControlCommandV2,
    ) -> bool:
        assert self._input is not None
        return (
            command.organization_id == self._input.organization_id
            and command.team_id == self._input.team_id
            and command.runtime_binding_id == self._input.runtime_binding_id
            and command.supervisor_workflow_id == self._input.supervisor_workflow_id
            and command.activation_epoch == self._input.activation_epoch
            and command.binding_generation == self._input.binding_generation
        )

    async def _wait_for_signal_initialization(self) -> None:
        if self._signals_initialized:
            return
        if not self._signal_barrier_enabled:
            self._signal_barrier_enabled = workflow.patched(
                PROGRAM_SUPERVISOR_SIGNAL_BARRIER_PATCH_V2
            )
        if self._signal_barrier_enabled:
            await workflow.wait_condition(
                lambda: self._signals_initialized,
                timeout_summary="wait for Program Supervisor signal initialization",
            )

    @staticmethod
    def _assert_boundary(run_input: ProgramSupervisorInputV2) -> None:
        if (
            run_input.execution_mode != "DRY_RUN"
            or run_input.execution_profile != "OFFLINE_REPLAY"
            or run_input.supervisor_workflow_id != workflow.info().workflow_id
            or not run_input.program_ref.startswith("growth-program:")
            or not run_input.program_fingerprint.startswith("sha256:")
        ):
            raise ApplicationError(
                "Program Supervisor is outside the Slice 4 OFFLINE_REPLAY boundary",
                type="ProgramSupervisorOfflineReplayInputRejected",
                non_retryable=True,
            )

    def _stopped_result(self) -> ProgramSupervisorResultV2:
        assert self._input is not None
        self._status = ProgramSupervisorStatus.STOPPED
        return ProgramSupervisorResultV2(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            supervisor_workflow_id=self._input.supervisor_workflow_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            program_ref=self._input.program_ref,
            continuation_count=self._continuation_count,
            completed_campaign_runs=self._completed_campaign_runs,
            last_team_run_id=self._last_team_run_id,
            last_campaign_ref=self._last_campaign_ref,
            last_completion_fingerprint=self._last_completion_fingerprint,
            last_program_memory_ref=self._last_program_memory_ref,
            last_program_memory_version=self._last_program_memory_version,
        )
