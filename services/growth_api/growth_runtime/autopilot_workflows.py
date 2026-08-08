"""Company-level OFFLINE_REPLAY Autopilot root Workflow v1."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, ChildWorkflowError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

from .autopilot_contracts import (
    AutopilotExperimentCompletionReceiptV1,
    AutopilotExperimentCompletionRequestV1,
    AutopilotExperimentDisposition,
    AutopilotExperimentPlanRequestV1,
    AutopilotExperimentPlanV1,
    AutopilotPortfolioCompletionReceiptV1,
    AutopilotPortfolioCompletionRequestV1,
    AutopilotPortfolioDisposition,
    AutopilotPortfolioPlanRequestV1,
    AutopilotPortfolioPlanV1,
    AutopilotProgramDisposition,
    AutopilotProgramPlanRequestV1,
    AutopilotProgramPlanV1,
    AutopilotProgramStartedReceiptV1,
    AutopilotProgramStartedRequestV1,
    AutopilotRootCheckpointV1,
    AutopilotRootInputV1,
    AutopilotRootResultV1,
    AutopilotRootSnapshotV1,
    AutopilotRootStatus,
    AutopilotStage,
    AutopilotWakeCommandV1,
)
from .autopilot_names import (
    AUTOPILOT_ROOT_INITIAL_PATCH_V1,
    AUTOPILOT_ROOT_PAUSE_SIGNAL_V1,
    AUTOPILOT_ROOT_RESUME_SIGNAL_V1,
    AUTOPILOT_ROOT_SIGNAL_BARRIER_PATCH_V1,
    AUTOPILOT_ROOT_SNAPSHOT_QUERY_V1,
    AUTOPILOT_ROOT_STOP_SIGNAL_V1,
    AUTOPILOT_ROOT_VERTICAL_SLICE_PATCH_V1,
    AUTOPILOT_ROOT_WAKE_SIGNAL_V1,
    AUTOPILOT_ROOT_WORKFLOW_V1,
    COMPLETE_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
    COMPLETE_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
    PLAN_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
    PLAN_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
    PLAN_AUTOPILOT_PROGRAM_ACTIVITY_V1,
    RECORD_AUTOPILOT_PROGRAM_STARTED_ACTIVITY_V1,
)
from .contracts import RuntimeControlCommandV1
from .journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from .portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from .program_supervisor import ProgramGrowthSupervisorWorkflowV2
from .program_supervisor_contracts import (
    ProgramSupervisorControlCommandV2,
    ProgramSupervisorWakeCommandV2,
    ProgramSupervisorWakeKind,
)

AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1 = RetryPolicy(
    initial_interval=timedelta(milliseconds=200),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=2),
    maximum_attempts=3,
    non_retryable_error_types=[
        "AutopilotPortfolioPlanBoundaryViolated",
        "AutopilotPortfolioResultBoundaryViolated",
        "AutopilotPortfolioCompletionBoundaryViolated",
        "AutopilotExperimentPlanBoundaryViolated",
        "AutopilotExperimentResultBoundaryViolated",
        "AutopilotExperimentCompletionBoundaryViolated",
        "AutopilotProgramPlanBoundaryViolated",
        "AutopilotProgramStartBoundaryViolated",
    ],
)


@workflow.defn(
    name=AUTOPILOT_ROOT_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.AUTO_UPGRADE,
)
class CompanyAutopilotRootWorkflowV1:
    """Long-lived root for the bounded Portfolio→Experiment→Program chain."""

    def __init__(self) -> None:
        self._input: AutopilotRootInputV1 | None = None
        self._status = AutopilotRootStatus.STARTING
        self._stage = AutopilotStage.PORTFOLIO_PENDING
        self._pause_requested = False
        self._stop_requested = False
        self._portfolio_requested = True
        self._active_child_workflow_id: str | None = None
        self._active_child_handle: Any | None = None
        self._continuation_count = 0
        self._cycles_since_continue_as_new = 0
        self._last_team_run_id: str | None = None
        self._selected_hypothesis_ref: str | None = None
        self._experiment_ref: str | None = None
        self._experiment_campaign_ref: str | None = None
        self._growth_program_ref: str | None = None
        self._program_campaign_ref: str | None = None
        self._program_supervisor_workflow_id: str | None = None
        self._seen_command_ids: list[str] = []
        self._duplicate_command_count = 0
        self._rejected_command_count = 0
        self._last_applied_revision = 0
        self._signals_initialized = False
        self._signal_barrier_enabled = False
        self._vertical_slice_patch_enabled = False
        self._vertical_slice_enabled = False

    @workflow.query(name=AUTOPILOT_ROOT_SNAPSHOT_QUERY_V1)
    def snapshot(self) -> AutopilotRootSnapshotV1:
        return AutopilotRootSnapshotV1(
            organization_id=self._input.organization_id if self._input else None,
            team_id=self._input.team_id if self._input else None,
            runtime_binding_id=self._input.runtime_binding_id if self._input else None,
            activation_epoch=self._input.activation_epoch if self._input else None,
            binding_generation=self._input.binding_generation if self._input else None,
            scenario_id=self._input.scenario_id if self._input else None,
            scenario_version=self._input.scenario_version if self._input else None,
            scenario_content_hash=(self._input.scenario_content_hash if self._input else None),
            mandate_ref=self._input.mandate_ref if self._input else None,
            mandate_version=self._input.mandate_version if self._input else None,
            status=self._status,
            stage=self._stage,
            workflow_run_id=workflow.info().run_id,
            continuation_count=self._continuation_count,
            active_child_workflow_id=self._active_child_workflow_id,
            last_team_run_id=self._last_team_run_id,
            selected_hypothesis_ref=self._selected_hypothesis_ref,
            experiment_ref=self._experiment_ref,
            experiment_campaign_ref=self._experiment_campaign_ref,
            growth_program_ref=self._growth_program_ref,
            program_campaign_ref=self._program_campaign_ref,
            program_supervisor_workflow_id=self._program_supervisor_workflow_id,
            vertical_slice_enabled=self._vertical_slice_enabled,
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
        )

    @workflow.signal(name=AUTOPILOT_ROOT_PAUSE_SIGNAL_V1)
    async def pause(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command) or self._stop_requested:
            return
        self._pause_requested = True
        self._status = (
            AutopilotRootStatus.DRAINING
            if self._active_child_handle is not None
            else AutopilotRootStatus.PAUSED
        )
        if self._program_child_is_active():
            await self._active_child_handle.signal(
                ProgramGrowthSupervisorWorkflowV2.pause,
                self._program_control(command),
            )

    @workflow.signal(name=AUTOPILOT_ROOT_RESUME_SIGNAL_V1)
    async def resume(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command) or self._stop_requested:
            return
        self._pause_requested = False
        self._status = AutopilotRootStatus.RUNNING
        if self._program_child_is_active():
            await self._active_child_handle.signal(
                ProgramGrowthSupervisorWorkflowV2.resume,
                self._program_control(command),
            )

    @workflow.signal(name=AUTOPILOT_ROOT_STOP_SIGNAL_V1)
    async def stop(self, command: RuntimeControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command):
            return
        self._stop_requested = True
        self._status = AutopilotRootStatus.STOPPING
        if self._program_child_is_active():
            await self._active_child_handle.signal(
                ProgramGrowthSupervisorWorkflowV2.stop,
                self._program_control(command),
            )
        elif self._active_child_handle is not None:
            self._active_child_handle.cancel()

    @workflow.signal(name=AUTOPILOT_ROOT_WAKE_SIGNAL_V1)
    async def wake(self, command: AutopilotWakeCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command) or self._stop_requested:
            return
        self._pause_requested = False
        if self._program_child_is_active():
            await self._active_child_handle.signal(
                ProgramGrowthSupervisorWorkflowV2.wake,
                ProgramSupervisorWakeCommandV2(
                    **self._program_control(command).model_dump(exclude={"schema_version"}),
                    wake_kind=ProgramSupervisorWakeKind.MANUAL,
                    event_ref=f"autopilot-wake:{command.command_id}",
                    event_type="OPERATOR_WAKE",
                ),
            )
            self._status = AutopilotRootStatus.RUNNING
            return
        # An admin WAKE is the controlled upgrade path for an already-running
        # Portfolio-only v1 history.  The patch marker prevents old history
        # replay from silently taking this branch.  Re-evaluate the marker in
        # this signal handler: a genuinely old run returns False while its
        # history is replayed, then records/returns True on the first new WAKE.
        # Reading it only during ``run`` initialization would pin False for the
        # rest of that old execution and make controlled rollout impossible.
        if not self._vertical_slice_patch_enabled:
            self._vertical_slice_patch_enabled = workflow.patched(
                AUTOPILOT_ROOT_VERTICAL_SLICE_PATCH_V1
            )
        if (
            self._vertical_slice_patch_enabled
            and not self._vertical_slice_enabled
            and self._stage is AutopilotStage.PORTFOLIO_COMPLETED
            and self._selected_hypothesis_ref is not None
        ):
            self._vertical_slice_enabled = True
        self._portfolio_requested = True
        self._status = AutopilotRootStatus.RUNNING

    @workflow.run
    async def run(self, run_input: AutopilotRootInputV1) -> AutopilotRootResultV1:
        self._input = run_input
        workflow.patched(AUTOPILOT_ROOT_INITIAL_PATCH_V1)
        self._signal_barrier_enabled = workflow.patched(AUTOPILOT_ROOT_SIGNAL_BARRIER_PATCH_V1)
        # A Portfolio-only v1 input deliberately leaves this marker absent.
        # Its first *new* administrative WAKE records the marker in the signal
        # handler below.  New starts and Continue-As-New checkpoints opt in at
        # initialization and therefore run the full vertical slice directly.
        self._vertical_slice_patch_enabled = False
        if run_input.run_vertical_slice or run_input.checkpoint.vertical_slice_enabled:
            self._vertical_slice_patch_enabled = workflow.patched(
                AUTOPILOT_ROOT_VERTICAL_SLICE_PATCH_V1
            )
        self._restore(run_input)
        self._signals_initialized = True
        self._status = AutopilotRootStatus.RUNNING
        if self._signal_barrier_enabled:
            await workflow.wait_condition(
                workflow.all_handlers_finished,
                timeout_summary="drain pre-initialization Autopilot root signals",
            )

        while True:
            if self._stop_requested:
                return self._stopped_result()
            if self._pause_requested:
                self._status = AutopilotRootStatus.PAUSED
                await workflow.wait_condition(
                    lambda: not self._pause_requested or self._stop_requested,
                    timeout_summary="wait for Autopilot root resume or stop",
                )
                continue
            if self._cycles_since_continue_as_new >= run_input.continue_as_new_every:
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary="wait for Autopilot handlers before Continue-As-New",
                )
                workflow.continue_as_new(
                    run_input.model_copy(update={"checkpoint": self._checkpoint()})
                )
            if self._vertical_slice_enabled:
                await self._advance_vertical_slice()
                continue
            if not self._portfolio_requested:
                self._status = AutopilotRootStatus.RUNNING
                await workflow.wait_condition(
                    lambda: (
                        self._portfolio_requested or self._pause_requested or self._stop_requested
                    ),
                    timeout_summary="wait for the next Autopilot wake or control command",
                )
                continue
            self._portfolio_requested = False
            await self._advance_portfolio()

    async def _advance_vertical_slice(self) -> None:
        if self._stage in {
            AutopilotStage.PORTFOLIO_PENDING,
            AutopilotStage.PORTFOLIO_RUNNING,
        }:
            if not self._portfolio_requested:
                await self._wait_for_next_command()
                return
            self._portfolio_requested = False
            await self._advance_portfolio()
            return
        if self._stage is AutopilotStage.PORTFOLIO_COMPLETED:
            if self._selected_hypothesis_ref is None:
                self._status = AutopilotRootStatus.DEGRADED
                await self._wait_for_next_command()
                return
            self._stage = AutopilotStage.EXPERIMENT_PENDING
        if self._stage in {
            AutopilotStage.EXPERIMENT_PENDING,
            AutopilotStage.EXPERIMENT_RUNNING,
        }:
            await self._advance_experiment()
            return
        if self._stage is AutopilotStage.EXPERIMENT_COMPLETED:
            self._stage = AutopilotStage.PROGRAM_PENDING
        if self._stage is AutopilotStage.PROGRAM_PENDING:
            await self._advance_program()
            return
        # A terminal root has no more autonomous work.  Consume a stale WAKE
        # flag before waiting so an administrative wake cannot create a
        # zero-delay durable-workflow loop.
        self._portfolio_requested = False
        await self._wait_for_next_command()

    async def _wait_for_next_command(self) -> None:
        self._status = AutopilotRootStatus.RUNNING
        await workflow.wait_condition(
            lambda: self._portfolio_requested or self._pause_requested or self._stop_requested,
            timeout_summary="wait for the next Autopilot wake or control command",
        )

    async def _advance_portfolio(self) -> None:
        assert self._input is not None
        plan = await workflow.execute_activity(
            PLAN_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
            self._portfolio_request(),
            result_type=AutopilotPortfolioPlanV1,
            schedule_to_close_timeout=timedelta(seconds=60),
            start_to_close_timeout=timedelta(seconds=40),
            retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
        )
        self._cycles_since_continue_as_new += 1
        if plan.disposition is AutopilotPortfolioDisposition.WAIT:
            self._stage = AutopilotStage.PORTFOLIO_PENDING
            return
        if plan.disposition is AutopilotPortfolioDisposition.COMPLETED:
            self._stage = AutopilotStage.PORTFOLIO_COMPLETED
            self._last_team_run_id = plan.team_run_id
            self._selected_hypothesis_ref = plan.selected_hypothesis_ref
            return
        assert plan.run_input is not None and plan.child_workflow_id is not None
        self._stage = AutopilotStage.PORTFOLIO_RUNNING
        self._active_child_workflow_id = plan.child_workflow_id
        child_handle = await workflow.start_child_workflow(
            PortfolioOfflineReplayTeamRunWorkflow.run,
            plan.run_input,
            id=plan.child_workflow_id,
            task_queue=workflow.info().task_queue,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(seconds=plan.run_input.limits.deadline_seconds + 30),
            run_timeout=timedelta(seconds=plan.run_input.limits.deadline_seconds + 30),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        try:
            result = await child_handle
            receipt = await workflow.execute_activity(
                COMPLETE_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
                AutopilotPortfolioCompletionRequestV1(
                    organization_id=self._input.organization_id,
                    team_id=self._input.team_id,
                    runtime_binding_id=self._input.runtime_binding_id,
                    activation_epoch=self._input.activation_epoch,
                    binding_generation=self._input.binding_generation,
                    child_workflow_run_id=child_handle.first_execution_run_id,
                    result=result,
                ),
                result_type=AutopilotPortfolioCompletionReceiptV1,
                schedule_to_close_timeout=timedelta(seconds=60),
                start_to_close_timeout=timedelta(seconds=40),
                retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
            )
            self._stage = AutopilotStage.PORTFOLIO_COMPLETED
            self._last_team_run_id = receipt.team_run_id
            self._selected_hypothesis_ref = receipt.selected_hypothesis_ref
        except asyncio.CancelledError:
            raise
        except ChildWorkflowError:
            if not self._stop_requested:
                self._status = AutopilotRootStatus.DEGRADED
            self._portfolio_requested = False
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None

    async def _advance_experiment(self) -> None:
        assert self._input is not None and self._selected_hypothesis_ref is not None
        plan = await workflow.execute_activity(
            PLAN_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
            self._experiment_request(),
            result_type=AutopilotExperimentPlanV1,
            schedule_to_close_timeout=timedelta(seconds=60),
            start_to_close_timeout=timedelta(seconds=40),
            retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
        )
        self._cycles_since_continue_as_new += 1
        if plan.disposition is AutopilotExperimentDisposition.WAIT:
            self._stage = AutopilotStage.EXPERIMENT_PENDING
            self._portfolio_requested = False
            return
        assert (
            plan.experiment_ref is not None
            and plan.campaign_ref is not None
            and plan.team_run_id is not None
        )
        self._experiment_ref = plan.experiment_ref
        self._experiment_campaign_ref = plan.campaign_ref
        self._last_team_run_id = plan.team_run_id
        if plan.disposition is AutopilotExperimentDisposition.COMPLETED:
            self._stage = AutopilotStage.EXPERIMENT_COMPLETED
            return
        assert plan.run_input is not None and plan.child_workflow_id is not None
        self._stage = AutopilotStage.EXPERIMENT_RUNNING
        self._active_child_workflow_id = plan.child_workflow_id
        child_handle = await workflow.start_child_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            plan.run_input,
            id=plan.child_workflow_id,
            task_queue=workflow.info().task_queue,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(seconds=plan.run_input.limits.deadline_seconds + 30),
            run_timeout=timedelta(seconds=plan.run_input.limits.deadline_seconds + 30),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        try:
            result = await child_handle
            receipt = await workflow.execute_activity(
                COMPLETE_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
                AutopilotExperimentCompletionRequestV1(
                    organization_id=self._input.organization_id,
                    team_id=self._input.team_id,
                    runtime_binding_id=self._input.runtime_binding_id,
                    activation_epoch=self._input.activation_epoch,
                    binding_generation=self._input.binding_generation,
                    experiment_ref=plan.experiment_ref,
                    campaign_ref=plan.campaign_ref,
                    child_workflow_run_id=child_handle.first_execution_run_id,
                    result=result,
                ),
                result_type=AutopilotExperimentCompletionReceiptV1,
                schedule_to_close_timeout=timedelta(seconds=60),
                start_to_close_timeout=timedelta(seconds=40),
                retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
            )
            self._stage = AutopilotStage.EXPERIMENT_COMPLETED
            self._experiment_ref = receipt.experiment_ref
            self._experiment_campaign_ref = receipt.campaign_ref
            self._last_team_run_id = receipt.team_run_id
        except asyncio.CancelledError:
            raise
        except ChildWorkflowError:
            if not self._stop_requested:
                self._status = AutopilotRootStatus.DEGRADED
            self._portfolio_requested = False
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None

    async def _advance_program(self) -> None:
        assert (
            self._input is not None
            and self._selected_hypothesis_ref is not None
            and self._experiment_ref is not None
            and self._experiment_campaign_ref is not None
        )
        plan = await workflow.execute_activity(
            PLAN_AUTOPILOT_PROGRAM_ACTIVITY_V1,
            self._program_request(),
            result_type=AutopilotProgramPlanV1,
            schedule_to_close_timeout=timedelta(seconds=90),
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
        )
        self._cycles_since_continue_as_new += 1
        if plan.disposition is AutopilotProgramDisposition.WAIT:
            self._stage = AutopilotStage.PROGRAM_PENDING
            self._portfolio_requested = False
            return
        if plan.disposition is AutopilotProgramDisposition.TERMINAL:
            self._stage = AutopilotStage.TERMINAL
            self._portfolio_requested = False
            return
        assert (
            plan.run_input is not None
            and plan.child_workflow_id is not None
            and plan.growth_program_ref is not None
            and plan.campaign_ref is not None
        )
        self._growth_program_ref = plan.growth_program_ref
        self._program_campaign_ref = plan.campaign_ref
        self._program_supervisor_workflow_id = plan.child_workflow_id
        self._stage = AutopilotStage.PROGRAM_RUNNING
        self._active_child_workflow_id = plan.child_workflow_id
        child_handle = await workflow.start_child_workflow(
            ProgramGrowthSupervisorWorkflowV2.run,
            plan.run_input,
            id=plan.child_workflow_id,
            task_queue=workflow.info().task_queue,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        try:
            await workflow.execute_activity(
                RECORD_AUTOPILOT_PROGRAM_STARTED_ACTIVITY_V1,
                AutopilotProgramStartedRequestV1(
                    organization_id=self._input.organization_id,
                    team_id=self._input.team_id,
                    runtime_binding_id=self._input.runtime_binding_id,
                    growth_program_ref=plan.growth_program_ref,
                    supervisor_workflow_id=plan.child_workflow_id,
                    first_execution_run_id=child_handle.first_execution_run_id,
                ),
                result_type=AutopilotProgramStartedReceiptV1,
                schedule_to_close_timeout=timedelta(seconds=60),
                start_to_close_timeout=timedelta(seconds=40),
                retry_policy=AUTOPILOT_ROOT_ACTIVITY_RETRY_POLICY_V1,
            )
            result = await child_handle
            if (
                result.organization_id != self._input.organization_id
                or result.team_id != self._input.team_id
                or result.runtime_binding_id != self._input.runtime_binding_id
                or result.program_ref != plan.growth_program_ref
                or result.external_side_effect_count != 0
            ):
                raise ApplicationError(
                    "Program Supervisor crossed the Autopilot root boundary",
                    type="AutopilotProgramResultBoundaryViolated",
                    non_retryable=True,
                )
            self._last_team_run_id = result.last_team_run_id
            self._program_campaign_ref = result.last_campaign_ref or self._program_campaign_ref
            self._stage = AutopilotStage.TERMINAL
        except asyncio.CancelledError:
            raise
        except ChildWorkflowError:
            if not self._stop_requested:
                self._status = AutopilotRootStatus.DEGRADED
            self._portfolio_requested = False
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None

    def _portfolio_request(self) -> AutopilotPortfolioPlanRequestV1:
        assert self._input is not None
        return AutopilotPortfolioPlanRequestV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            domain_revision=self._last_applied_revision,
            scenario_id=self._input.scenario_id,
            scenario_version=self._input.scenario_version,
            scenario_content_hash=self._input.scenario_content_hash,
            mandate_ref=self._input.mandate_ref,
            mandate_version=self._input.mandate_version,
            preferred_team_run_id=self._input.initial_portfolio_team_run_id,
        )

    def _experiment_request(self) -> AutopilotExperimentPlanRequestV1:
        assert self._input is not None and self._selected_hypothesis_ref is not None
        return AutopilotExperimentPlanRequestV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            domain_revision=self._last_applied_revision,
            scenario_id=self._input.scenario_id,
            scenario_version=self._input.scenario_version,
            scenario_content_hash=self._input.scenario_content_hash,
            mandate_ref=self._input.mandate_ref,
            mandate_version=self._input.mandate_version,
            selected_hypothesis_ref=self._selected_hypothesis_ref,
        )

    def _program_request(self) -> AutopilotProgramPlanRequestV1:
        assert (
            self._input is not None
            and self._selected_hypothesis_ref is not None
            and self._experiment_ref is not None
            and self._experiment_campaign_ref is not None
        )
        return AutopilotProgramPlanRequestV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            domain_revision=self._last_applied_revision,
            scenario_id=self._input.scenario_id,
            scenario_version=self._input.scenario_version,
            scenario_content_hash=self._input.scenario_content_hash,
            mandate_ref=self._input.mandate_ref,
            mandate_version=self._input.mandate_version,
            selected_hypothesis_ref=self._selected_hypothesis_ref,
            experiment_ref=self._experiment_ref,
            campaign_ref=self._experiment_campaign_ref,
        )

    def _program_child_is_active(self) -> bool:
        return bool(
            self._stage is AutopilotStage.PROGRAM_RUNNING
            and self._active_child_handle is not None
            and self._program_supervisor_workflow_id is not None
        )

    def _program_control(
        self,
        command: RuntimeControlCommandV1,
    ) -> ProgramSupervisorControlCommandV2:
        assert self._program_supervisor_workflow_id is not None
        return ProgramSupervisorControlCommandV2(
            command_id=command.command_id,
            organization_id=command.organization_id,
            team_id=command.team_id,
            runtime_binding_id=command.runtime_binding_id,
            supervisor_workflow_id=self._program_supervisor_workflow_id,
            activation_epoch=command.activation_epoch,
            binding_generation=command.binding_generation,
            domain_revision=command.domain_revision,
        )

    def _restore(self, run_input: AutopilotRootInputV1) -> None:
        checkpoint = run_input.checkpoint
        self._continuation_count = checkpoint.continuation_count
        self._cycles_since_continue_as_new = checkpoint.cycles_since_continue_as_new
        self._stage = checkpoint.stage
        self._portfolio_requested = checkpoint.portfolio_requested
        self._last_team_run_id = checkpoint.last_team_run_id
        self._selected_hypothesis_ref = checkpoint.selected_hypothesis_ref
        self._experiment_ref = checkpoint.experiment_ref
        self._experiment_campaign_ref = checkpoint.experiment_campaign_ref
        self._growth_program_ref = checkpoint.growth_program_ref
        self._program_campaign_ref = checkpoint.program_campaign_ref
        self._program_supervisor_workflow_id = checkpoint.program_supervisor_workflow_id
        self._vertical_slice_enabled = self._vertical_slice_patch_enabled and (
            run_input.run_vertical_slice or checkpoint.vertical_slice_enabled
        )
        self._seen_command_ids = list(checkpoint.seen_command_ids)
        self._duplicate_command_count = checkpoint.duplicate_command_count
        self._rejected_command_count = checkpoint.rejected_command_count
        self._last_applied_revision = max(
            checkpoint.last_applied_revision,
            run_input.domain_revision,
        )

    def _accept_command(self, command: RuntimeControlCommandV1) -> bool:
        if command.command_id in self._seen_command_ids:
            self._duplicate_command_count += 1
            return False
        if self._input is None or (
            command.organization_id != self._input.organization_id
            or command.team_id != self._input.team_id
            or command.runtime_binding_id != self._input.runtime_binding_id
            or command.activation_epoch != self._input.activation_epoch
            or command.binding_generation != self._input.binding_generation
            or command.domain_revision <= self._last_applied_revision
        ):
            self._rejected_command_count += 1
            return False
        self._seen_command_ids.append(command.command_id)
        self._seen_command_ids = self._seen_command_ids[-64:]
        self._last_applied_revision = command.domain_revision
        return True

    async def _wait_for_initialization(self) -> None:
        if self._signals_initialized:
            return
        if not self._signal_barrier_enabled:
            self._signal_barrier_enabled = workflow.patched(AUTOPILOT_ROOT_SIGNAL_BARRIER_PATCH_V1)
        if self._signal_barrier_enabled:
            await workflow.wait_condition(
                lambda: self._signals_initialized,
                timeout_summary="wait for Autopilot root signal initialization",
            )

    def _checkpoint(self) -> AutopilotRootCheckpointV1:
        return AutopilotRootCheckpointV1(
            continuation_count=self._continuation_count + 1,
            cycles_since_continue_as_new=0,
            stage=self._stage,
            portfolio_requested=self._portfolio_requested,
            vertical_slice_enabled=self._vertical_slice_enabled,
            last_team_run_id=self._last_team_run_id,
            selected_hypothesis_ref=self._selected_hypothesis_ref,
            experiment_ref=self._experiment_ref,
            experiment_campaign_ref=self._experiment_campaign_ref,
            growth_program_ref=self._growth_program_ref,
            program_campaign_ref=self._program_campaign_ref,
            program_supervisor_workflow_id=self._program_supervisor_workflow_id,
            seen_command_ids=tuple(self._seen_command_ids),
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
        )

    def _stopped_result(self) -> AutopilotRootResultV1:
        assert self._input is not None
        self._status = AutopilotRootStatus.STOPPED
        return AutopilotRootResultV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            final_stage=self._stage,
            last_team_run_id=self._last_team_run_id,
            selected_hypothesis_ref=self._selected_hypothesis_ref,
            experiment_ref=self._experiment_ref,
            experiment_campaign_ref=self._experiment_campaign_ref,
            growth_program_ref=self._growth_program_ref,
            program_campaign_ref=self._program_campaign_ref,
            program_supervisor_workflow_id=self._program_supervisor_workflow_id,
        )
