"""Long-lived company supervisor that delegates bounded growth cycles."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, CancelledError, ChildWorkflowError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

from .activity_names import LIST_CONTACTED_ACCOUNTS_ACTIVITY
from .contracts import (
    ContactedAccountsQuery,
    ContactedAccountsSnapshot,
    ExecutionMode,
    SupervisorCheckpoint,
    SupervisorRunInput,
    SupervisorRunResult,
    SupervisorSnapshot,
    SupervisorStatus,
    TeamRunInput,
    TeamStatus,
)
from .workflows import (
    ACTIVITY_RETRY_POLICY,
    TEAM_TASK_QUEUE,
    CompanyGrowthTeamWorkflow,
)


@workflow.defn(name="showra-growth-company-supervisor-sandbox-v1")
class CompanyGrowthSupervisorWorkflow:
    """Keep only compact company coordination state and run bounded child cycles."""

    def __init__(self) -> None:
        self._organization_id: str | None = None
        self._supervisor_id: str | None = None
        self._status = SupervisorStatus.CREATED
        self._generation = 1
        self._completed_cycles = 0
        self._cycles_in_current_run = 0
        self._cycle_status_counts: dict[str, int] = {}
        self._last_cycle_status: TeamStatus | None = None
        self._current_child_workflow_id: str | None = None
        self._current_child_handle: Any | None = None
        self._pause_requested = False
        self._stop_requested = False

    @workflow.query(name="supervisor_snapshot")
    def snapshot(self) -> SupervisorSnapshot:
        return SupervisorSnapshot(
            organization_id=self._organization_id,
            supervisor_id=self._supervisor_id,
            workflow_run_id=workflow.info().run_id,
            status=self._status,
            generation=self._generation,
            completed_cycles=self._completed_cycles,
            cycles_in_current_run=self._cycles_in_current_run,
            cycle_status_counts=dict(self._cycle_status_counts),
            last_cycle_status=self._last_cycle_status,
            current_child_workflow_id=self._current_child_workflow_id,
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
        )

    @workflow.signal(name="pause_supervisor")
    async def pause(self) -> None:
        self._pause_requested = True
        if self._status == SupervisorStatus.WAITING_NEXT_SCAN:
            self._status = SupervisorStatus.PAUSED

    @workflow.signal(name="resume_supervisor")
    async def resume(self) -> None:
        self._pause_requested = False

    @workflow.signal(name="stop_supervisor")
    async def stop(self) -> None:
        self._stop_requested = True
        self._status = SupervisorStatus.STOPPING
        if self._current_child_handle is not None:
            self._current_child_handle.cancel()

    @workflow.run
    async def run(self, run_input: SupervisorRunInput) -> SupervisorRunResult:
        if run_input.execution_mode != ExecutionMode.DRY_RUN:
            raise ApplicationError(
                "sandbox supervisor can only run in DRY_RUN mode",
                type="SandboxSupervisorExecutionModeRejected",
                non_retryable=True,
            )

        self._organization_id = run_input.organization_id
        self._supervisor_id = run_input.supervisor_id
        self._restore_checkpoint(run_input.checkpoint)

        if run_input.checkpoint.wait_before_first_cycle:
            should_continue = await self._wait_for_next_scan(run_input.scan_interval_seconds)
            if not should_continue:
                return self._stop_result(run_input)

        while True:
            if not await self._wait_until_active():
                return self._stop_result(run_input)

            cycle_number = self._completed_cycles + 1
            child_workflow_id = (
                f"growth-cycle:{run_input.organization_id}:"
                f"{run_input.supervisor_id}:{cycle_number:06d}"
            )
            self._status = SupervisorStatus.RUNNING_CYCLE

            contacted_accounts = await workflow.execute_activity(
                LIST_CONTACTED_ACCOUNTS_ACTIVITY,
                ContactedAccountsQuery(organization_id=run_input.organization_id),
                result_type=ContactedAccountsSnapshot,
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=ACTIVITY_RETRY_POLICY,
            )
            child_handle = await workflow.start_child_workflow(
                CompanyGrowthTeamWorkflow.run,
                TeamRunInput(
                    organization_id=run_input.organization_id,
                    scenario_id=(f"{run_input.supervisor_id}:cycle:{cycle_number:06d}"),
                    execution_mode=run_input.execution_mode,
                    target_region=run_input.target_region,
                    products=run_input.products,
                    suppressed_account_ids=contacted_accounts.account_ids,
                    followup_delay_seconds=run_input.child_followup_delay_seconds,
                ),
                id=child_workflow_id,
                task_queue=TEAM_TASK_QUEUE,
                cancellation_type=(ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED),
                parent_close_policy=ParentClosePolicy.TERMINATE,
                execution_timeout=timedelta(days=30),
                run_timeout=timedelta(days=30),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            self._current_child_workflow_id = child_workflow_id
            self._current_child_handle = child_handle
            try:
                cycle_result = await child_handle
            except (CancelledError, ChildWorkflowError):
                if self._stop_requested:
                    return self._stop_result(run_input)
                raise
            finally:
                self._current_child_handle = None
                self._current_child_workflow_id = None

            self._completed_cycles += 1
            self._cycles_in_current_run += 1
            self._last_cycle_status = cycle_result.final_status
            status_key = cycle_result.final_status.value
            self._cycle_status_counts[status_key] = self._cycle_status_counts.get(status_key, 0) + 1

            if (
                run_input.maximum_cycles is not None
                and self._completed_cycles >= run_input.maximum_cycles
            ):
                self._status = SupervisorStatus.MAX_CYCLES_REACHED
                return self._result(run_input)

            if self._stop_requested:
                return self._stop_result(run_input)

            if not await self._wait_until_active():
                return self._stop_result(run_input)

            if (
                self._cycles_in_current_run >= run_input.continue_as_new_every
                or workflow.info().is_continue_as_new_suggested()
            ):
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary="wait for supervisor handlers before continuation",
                )
                workflow.continue_as_new(
                    run_input.model_copy(
                        update={
                            "checkpoint": SupervisorCheckpoint(
                                generation=self._generation + 1,
                                completed_cycles=self._completed_cycles,
                                cycle_status_counts=dict(self._cycle_status_counts),
                                last_cycle_status=self._last_cycle_status,
                                wait_before_first_cycle=True,
                            )
                        }
                    )
                )

            should_continue = await self._wait_for_next_scan(run_input.scan_interval_seconds)
            if not should_continue:
                return self._stop_result(run_input)

    def _restore_checkpoint(self, checkpoint: SupervisorCheckpoint) -> None:
        self._generation = checkpoint.generation
        self._completed_cycles = checkpoint.completed_cycles
        self._cycle_status_counts = dict(checkpoint.cycle_status_counts)
        self._last_cycle_status = checkpoint.last_cycle_status

    async def _wait_until_active(self) -> bool:
        if self._stop_requested:
            return False
        if not self._pause_requested:
            return True

        self._status = SupervisorStatus.PAUSED
        await workflow.wait_condition(
            lambda: not self._pause_requested or self._stop_requested,
            timeout_summary="wait for company supervisor resume or stop",
        )
        return not self._stop_requested

    async def _wait_for_next_scan(self, delay_seconds: float) -> bool:
        while True:
            if not await self._wait_until_active():
                return False

            self._status = SupervisorStatus.WAITING_NEXT_SCAN
            try:
                await workflow.wait_condition(
                    lambda: self._pause_requested or self._stop_requested,
                    timeout=timedelta(seconds=delay_seconds),
                    timeout_summary="wait for next company opportunity scan",
                )
            except TimeoutError:
                return True

            if self._stop_requested:
                return False

    def _stop_result(self, run_input: SupervisorRunInput) -> SupervisorRunResult:
        self._status = SupervisorStatus.STOPPED
        return self._result(run_input)

    def _result(self, run_input: SupervisorRunInput) -> SupervisorRunResult:
        return SupervisorRunResult(
            organization_id=run_input.organization_id,
            supervisor_id=run_input.supervisor_id,
            execution_mode=run_input.execution_mode,
            final_status=self._status,
            generation=self._generation,
            completed_cycles=self._completed_cycles,
            continuation_count=self._generation - 1,
            cycle_status_counts=dict(self._cycle_status_counts),
            last_cycle_status=self._last_cycle_status,
        )
