"""Long-lived root Supervisor for bounded Agent-led LIVE research TeamRuns."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, ChildWorkflowError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from .live_research_discovery_round_contracts import (
        LiveResearchDiscoveryRoundResultV2,
        LiveResearchDiscoveryRoundRunInputV2,
        LiveResearchDiscoveryRoundStatusV2,
        LiveResearchDiscoveryRoundTerminalReceiptV2,
        LiveResearchDiscoveryRoundTerminalRequestV2,
    )
    from .live_research_discovery_round_workflows import (
        LiveResearchDiscoveryRoundWorkflowV2,
    )
    from .live_research_supervisor_contracts import (
        LiveResearchSupervisorCheckpointV1,
        LiveResearchSupervisorControlCommandV1,
        LiveResearchSupervisorInputV1,
        LiveResearchSupervisorResultV1,
        LiveResearchSupervisorSnapshotV1,
        LiveResearchSupervisorStatusV1,
        LiveResearchSupervisorWakeCommandV1,
        _run_matches_supervisor_scope,
        canonical_live_research_team_result_hash_v1,
        live_research_team_result_ref_v1,
    )

from .live_research_discovery_round_names import (
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    live_research_discovery_round_child_workflow_id_v2,
)
from .live_research_product_truth_contracts import (
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthRunInputV1,
)
from .live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    live_research_product_truth_child_workflow_id_v1,
)
from .live_research_product_truth_workflows import LiveResearchProductTruthWorkflowV1
from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_PAUSE_SIGNAL_V1,
    LIVE_RESEARCH_SUPERVISOR_RESUME_SIGNAL_V1,
    LIVE_RESEARCH_SUPERVISOR_SNAPSHOT_QUERY_V1,
    LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1,
    LIVE_RESEARCH_SUPERVISOR_WAKE_SIGNAL_V1,
    LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1,
    live_research_team_child_workflow_id_v2,
)
from .live_research_team_contracts import (
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTerminalReceiptV2,
    LiveResearchTeamTerminalRequestV2,
    LiveResearchTeamTerminalStatusV2,
    _assert_product_truth_receipt_consistent,
)
from .live_research_team_names import (
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
)
from .live_research_team_workflows import LiveResearchTeamRunWorkflowV2


@workflow.defn(
    name=LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1,
)
class LiveResearchSupervisorWorkflowV1:
    """Run at most one nine-role child and wait for explicit control Signals."""

    def __init__(self) -> None:
        self._input: LiveResearchSupervisorInputV1 | None = None
        self._status = LiveResearchSupervisorStatusV1.STARTING
        self._pause_requested = False
        self._stop_requested = False
        self._active_child_workflow_id: str | None = None
        self._active_team_run_id: str | None = None
        self._active_child_handle: Any | None = None
        self._continuation_count = 0
        self._completed_team_runs = 0
        self._failed_team_runs = 0
        self._cycles_since_continue_as_new = 0
        self._initial_run_consumed = False
        self._pending_wakes: list[LiveResearchSupervisorWakeCommandV1] = []
        self._seen_command_ids: list[str] = []
        self._seen_wake_refs: list[str] = []
        self._accepted_team_run_ids: list[str] = []
        self._duplicate_command_count = 0
        self._rejected_command_count = 0
        self._last_applied_revision = 0
        self._last_team_run_id: str | None = None
        self._last_team_run_result_ref: str | None = None
        self._last_team_run_result_hash: str | None = None
        self._last_team_run_outcome = None
        self._last_failure_reason_code: str | None = None
        self._signals_initialized = False

    @workflow.query(name=LIVE_RESEARCH_SUPERVISOR_SNAPSHOT_QUERY_V1)
    def snapshot(self) -> LiveResearchSupervisorSnapshotV1:
        return LiveResearchSupervisorSnapshotV1(
            organization_id=self._input.organization_id if self._input else None,
            team_id=self._input.team_id if self._input else None,
            runtime_binding_id=self._input.runtime_binding_id if self._input else None,
            supervisor_workflow_id=(self._input.supervisor_workflow_id if self._input else None),
            activation_epoch=self._input.activation_epoch if self._input else None,
            binding_generation=(self._input.binding_generation if self._input else None),
            status=self._status,
            workflow_run_id=workflow.info().run_id,
            continuation_count=self._continuation_count,
            completed_team_runs=self._completed_team_runs,
            failed_team_runs=self._failed_team_runs,
            active_child_workflow_id=self._active_child_workflow_id,
            active_team_run_id=self._active_team_run_id,
            pending_wake_count=len(self._pending_wakes),
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            last_team_run_id=self._last_team_run_id,
            last_team_run_result_ref=self._last_team_run_result_ref,
            last_team_run_result_hash=self._last_team_run_result_hash,
            last_team_run_outcome=self._last_team_run_outcome,
            last_failure_reason_code=self._last_failure_reason_code,
        )

    @workflow.signal(name=LIVE_RESEARCH_SUPERVISOR_PAUSE_SIGNAL_V1)
    async def pause(self, command: LiveResearchSupervisorControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = True
        self._status = (
            LiveResearchSupervisorStatusV1.DRAINING
            if self._active_child_handle is not None
            else LiveResearchSupervisorStatusV1.PAUSED
        )

    @workflow.signal(name=LIVE_RESEARCH_SUPERVISOR_RESUME_SIGNAL_V1)
    async def resume(self, command: LiveResearchSupervisorControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        self._pause_requested = False
        self._status = LiveResearchSupervisorStatusV1.RUNNING

    @workflow.signal(name=LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1)
    async def stop(self, command: LiveResearchSupervisorControlCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if not self._accept_control_command(command):
            return
        self._stop_requested = True
        # A STOP drains the currently bounded child.  This preserves its
        # immutable completion receipt and still caps the wait by child limits.
        self._status = LiveResearchSupervisorStatusV1.STOPPING

    @workflow.signal(name=LIVE_RESEARCH_SUPERVISOR_WAKE_SIGNAL_V1)
    async def wake(self, command: LiveResearchSupervisorWakeCommandV1) -> None:
        await self._wait_for_signal_initialization()
        if self._input is None or not _run_matches_supervisor_scope(
            command.run_input,
            self._input,
        ):
            self._rejected_command_count += 1
            return
        if not self._accept_control_command(command):
            return
        if self._stop_requested:
            self._rejected_command_count += 1
            return
        if (
            command.wake_ref in self._seen_wake_refs
            or command.run_input.team_run_id in self._accepted_team_run_ids
        ):
            self._duplicate_command_count += 1
            return
        if len(self._pending_wakes) >= 8:
            self._rejected_command_count += 1
            return
        self._seen_wake_refs.append(command.wake_ref)
        self._seen_wake_refs = self._seen_wake_refs[-64:]
        self._accepted_team_run_ids.append(command.run_input.team_run_id)
        self._accepted_team_run_ids = self._accepted_team_run_ids[-64:]
        self._pending_wakes.append(command)

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchSupervisorInputV1,
    ) -> LiveResearchSupervisorResultV1:
        self._input = run_input
        self._assert_boundary(run_input)
        self._restore(run_input)
        self._status = LiveResearchSupervisorStatusV1.RUNNING
        self._signals_initialized = True
        await workflow.wait_condition(
            workflow.all_handlers_finished,
            timeout_summary="drain pre-initialization LIVE research Supervisor signals",
        )

        while True:
            if self._stop_requested and self._active_child_handle is None:
                return self._stopped_result()

            if self._pause_requested and self._active_child_handle is None:
                self._status = LiveResearchSupervisorStatusV1.PAUSED
                await workflow.wait_condition(
                    lambda: not self._pause_requested or self._stop_requested,
                    timeout_summary="wait for LIVE research Supervisor resume or stop",
                )
                continue

            if self._should_continue_as_new():
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary=(
                        "wait for LIVE research Supervisor handlers before continuation"
                    ),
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

            next_run_input = await self._next_run_input()
            if next_run_input is None:
                continue
            self._cycles_since_continue_as_new += 1
            await self._run_child(next_run_input)

    def _restore(self, run_input: LiveResearchSupervisorInputV1) -> None:
        checkpoint = run_input.checkpoint
        self._continuation_count = checkpoint.continuation_count
        self._completed_team_runs = checkpoint.completed_team_runs
        self._failed_team_runs = checkpoint.failed_team_runs
        self._cycles_since_continue_as_new = checkpoint.cycles_since_continue_as_new
        self._initial_run_consumed = checkpoint.initial_run_consumed
        self._pending_wakes = list(checkpoint.pending_wakes)
        self._seen_command_ids = list(checkpoint.seen_command_ids)
        self._seen_wake_refs = list(checkpoint.seen_wake_refs)
        self._accepted_team_run_ids = list(checkpoint.accepted_team_run_ids)
        self._duplicate_command_count = checkpoint.duplicate_command_count
        self._rejected_command_count = checkpoint.rejected_command_count
        self._last_applied_revision = max(
            run_input.domain_revision,
            checkpoint.last_applied_revision,
        )
        self._last_team_run_id = checkpoint.last_team_run_id
        self._last_team_run_result_ref = checkpoint.last_team_run_result_ref
        self._last_team_run_result_hash = checkpoint.last_team_run_result_hash
        self._last_team_run_outcome = checkpoint.last_team_run_outcome
        self._last_failure_reason_code = checkpoint.last_failure_reason_code

    async def _next_run_input(
        self,
    ) -> LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2 | None:
        assert self._input is not None
        if not self._initial_run_consumed:
            self._initial_run_consumed = True
            team_run_id = self._input.initial_run_input.team_run_id
            if team_run_id not in self._accepted_team_run_ids:
                self._accepted_team_run_ids.append(team_run_id)
                self._accepted_team_run_ids = self._accepted_team_run_ids[-64:]
            return self._input.initial_run_input
        if self._pending_wakes:
            return self._pending_wakes.pop(0).run_input

        wait_revision = self._last_applied_revision
        self._status = (
            LiveResearchSupervisorStatusV1.DEGRADED
            if self._last_failure_reason_code is not None
            else LiveResearchSupervisorStatusV1.WAITING
        )
        await workflow.wait_condition(
            lambda: (
                bool(self._pending_wakes)
                or self._pause_requested
                or self._stop_requested
                or self._last_applied_revision > wait_revision
            ),
            timeout_summary="wait for LIVE research Supervisor wake or control command",
        )
        return None

    async def _run_child(
        self,
        run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2,
    ) -> None:
        if self._active_child_handle is not None:
            raise ApplicationError(
                "LIVE research Supervisor attempted concurrent TeamRun children",
                type="LiveResearchSupervisorConcurrentChildRejected",
                non_retryable=True,
            )
        self._status = LiveResearchSupervisorStatusV1.RUNNING
        self._active_team_run_id = run_input.team_run_id
        active_stage = "PRODUCT_TRUTH"
        active_run_input: (
            LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2 | None
        ) = None
        try:
            if isinstance(run_input, LiveResearchDiscoveryRoundRunInputV2):
                # The marker preserves replay for cycle-authority V2 histories
                # recorded before automatic continuation wakes existed.
                workflow.patched("live-research-discovery-round-child-v2")
                active_stage = "DISCOVERY_ROUND"
                active_run_input = run_input
                child_workflow_id = live_research_discovery_round_child_workflow_id_v2(
                    team_id=run_input.team_id,
                    activation_epoch=run_input.activation_epoch,
                    team_run_id=run_input.team_run_id,
                )
                child_workflow = LiveResearchDiscoveryRoundWorkflowV2.run
                child_task_queue = LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
            else:
                product_truth = await self._prepare_product_truth(run_input)
                active_run_input = run_input.model_copy(
                    update={"product_truth_receipt": product_truth}
                )
                _assert_product_truth_receipt_consistent(active_run_input)
                child_workflow_id = live_research_team_child_workflow_id_v2(
                    team_id=active_run_input.team_id,
                    activation_epoch=active_run_input.activation_epoch,
                    team_run_id=active_run_input.team_run_id,
                )
                active_stage = "TEAM_RUN"
                child_workflow = LiveResearchTeamRunWorkflowV2.run
                child_task_queue = LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
            self._active_child_workflow_id = child_workflow_id
            child_handle = await workflow.start_child_workflow(
                child_workflow,
                active_run_input,
                id=child_workflow_id,
                task_queue=child_task_queue,
                cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                parent_close_policy=ParentClosePolicy.TERMINATE,
                execution_timeout=timedelta(seconds=active_run_input.limits.deadline_seconds + 30),
                run_timeout=timedelta(seconds=active_run_input.limits.deadline_seconds + 30),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            self._active_child_handle = child_handle
            result = await child_handle
            self._accept_child_result(active_run_input, result)
        except asyncio.CancelledError:
            raise
        except ChildWorkflowError:
            if active_stage in {"TEAM_RUN", "DISCOVERY_ROUND"} and active_run_input is not None:
                await self._terminalize_failed_team_child(active_run_input)
            self._failed_team_runs += 1
            self._last_failure_reason_code = (
                "PRODUCT_TRUTH_PREPARATION_CHILD_FAILED"
                if active_stage == "PRODUCT_TRUTH"
                else (
                    "DISCOVERY_ROUND_CHILD_FAILED"
                    if active_stage == "DISCOVERY_ROUND"
                    else "BOUNDED_TEAM_RUN_CHILD_FAILED"
                )
            )
            if not self._pause_requested and not self._stop_requested:
                self._status = LiveResearchSupervisorStatusV1.DEGRADED
        finally:
            self._active_child_handle = None
            self._active_child_workflow_id = None
            self._active_team_run_id = None

    @staticmethod
    async def _terminalize_failed_team_child(
        run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchTeamTerminalReceiptV2 | LiveResearchDiscoveryRoundTerminalReceiptV2:
        """Idempotent parent fallback after the bounded child has closed."""

        digest = hashlib.sha256(
            (
                f"{run_input.organization_id}:{run_input.runtime_binding_id}:"
                f"{run_input.activation_epoch}:{run_input.binding_generation}:"
                f"{run_input.team_run_id}:supervisor-fallback"
            ).encode()
        ).hexdigest()[:32]
        if isinstance(run_input, LiveResearchDiscoveryRoundRunInputV2):
            return await workflow.execute_activity(
                TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
                LiveResearchDiscoveryRoundTerminalRequestV2(
                    organization_id=run_input.organization_id,
                    team_run_id=run_input.team_run_id,
                    requested_status=LiveResearchDiscoveryRoundStatusV2.FAILED,
                    reason_code="LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_FAILED",
                ),
                result_type=LiveResearchDiscoveryRoundTerminalReceiptV2,
                task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(milliseconds=100),
                    backoff_coefficient=2.0,
                    maximum_interval=timedelta(seconds=1),
                    maximum_attempts=3,
                ),
            )
        return await workflow.execute_activity(
            TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
            LiveResearchTeamTerminalRequestV2(
                # The TeamRun input arrives through the passed-through Supervisor
                # contracts while this DTO is defined in the sandboxed team
                # contracts module; Temporal's workflow sandbox can hold a
                # distinct class object with the same module and qualname, so
                # cross that boundary as canonical primitives.
                run_input=run_input.model_dump(mode="json"),
                requested_status=LiveResearchTeamTerminalStatusV2.FAILED,
                error_code="LIVE_RESEARCH_TEAM_CHILD_FAILED",
                idempotency_key=f"live-research-terminal:{digest}",
            ),
            result_type=LiveResearchTeamTerminalReceiptV2,
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=100),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=1),
                maximum_attempts=3,
                non_retryable_error_types=["LiveResearchTeamTerminalizationBoundaryViolated"],
            ),
        )

    async def _prepare_product_truth(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        preparation_input = LiveResearchProductTruthRunInputV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            requesting_team_run_ref=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            mandate_ref=run_input.mandate_ref,
            mandate_version=run_input.mandate_version,
            mandate_content_hash=run_input.mandate_content_hash,
            official_public_document_fetch_authority=(
                None
                if run_input.official_public_document_fetch_authority is None
                else run_input.official_public_document_fetch_authority.model_dump(mode="json")
            ),
            official_public_document_fetch_authority_hash=(
                run_input.official_public_document_fetch_authority_hash
            ),
            official_research_cycle_authority=(
                None
                if run_input.official_research_cycle_authority is None
                else run_input.official_research_cycle_authority.model_dump(mode="json")
            ),
            official_research_cycle_authority_hash=(
                run_input.official_research_cycle_authority_hash
            ),
        )
        child_workflow_id = live_research_product_truth_child_workflow_id_v1(
            team_id=run_input.team_id,
            activation_epoch=run_input.activation_epoch,
            requesting_team_run_ref=run_input.team_run_id,
        )
        self._active_child_workflow_id = child_workflow_id
        child_handle = await workflow.start_child_workflow(
            LiveResearchProductTruthWorkflowV1.run,
            preparation_input,
            id=child_workflow_id,
            task_queue=LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(minutes=16),
            run_timeout=timedelta(minutes=16),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        self._active_child_handle = child_handle
        return await child_handle

    def _accept_child_result(
        self,
        run_input: LiveResearchTeamRunInputV1 | LiveResearchDiscoveryRoundRunInputV2,
        result: LiveResearchTeamRunResultV1 | LiveResearchDiscoveryRoundResultV2,
    ) -> None:
        if isinstance(run_input, LiveResearchDiscoveryRoundRunInputV2):
            if not isinstance(result, LiveResearchDiscoveryRoundResultV2) or (
                result.organization_id != run_input.organization_id
                or result.team_id != run_input.team_id
                or result.runtime_binding_id != run_input.runtime_binding_id
                or result.team_run_id != run_input.team_run_id
                or result.activation_epoch != run_input.activation_epoch
                or result.binding_generation != run_input.binding_generation
                or result.mandate_ref != run_input.mandate_ref
                or result.mandate_version != run_input.mandate_version
                or result.research_cycle_ref != run_input.research_cycle_plan.research_cycle_ref
                or result.round_number != run_input.round_plan.round_number
                or result.status != "COMPLETED"
                or result.outcome != "NOOP"
                or result.search_provider_call_count != 1
                or result.proposal_model_request_count != 0
                or result.source_verifier_model_request_count
                > run_input.limits.max_source_verifier_model_requests
                or result.qualification_grant_count != 0
                or result.journey_write_count != 0
                or result.page_write_count != 0
                or result.channel_write_count != 0
                or result.provider_send_count != 0
                or result.customer_side_effect_count != 0
                or result.external_side_effect_count != 0
            ):
                raise ApplicationError(
                    "continuation discovery result crossed the Supervisor fence",
                    type="LiveResearchSupervisorDiscoveryResultBoundaryViolated",
                    non_retryable=True,
                )
            self._completed_team_runs += 1
            self._last_team_run_id = result.team_run_id
            self._last_team_run_result_ref = result.result_ref
            self._last_team_run_result_hash = result.result_hash
            self._last_team_run_outcome = result.outcome
            self._last_failure_reason_code = None
            return
        if (
            not isinstance(result, LiveResearchTeamRunResultV1)
            or result.organization_id != run_input.organization_id
            or result.team_run_id != run_input.team_run_id
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "bounded LIVE research TeamRun result crossed the Supervisor fence",
                type="LiveResearchSupervisorChildResultBoundaryViolated",
                non_retryable=True,
            )
        self._completed_team_runs += 1
        self._last_team_run_id = result.team_run_id
        self._last_team_run_result_ref = live_research_team_result_ref_v1(result.team_run_id)
        self._last_team_run_result_hash = canonical_live_research_team_result_hash_v1(result)
        self._last_team_run_outcome = result.outcome
        self._last_failure_reason_code = None

    def _should_continue_as_new(self) -> bool:
        assert self._input is not None
        return (
            self._active_child_handle is None
            and not self._pause_requested
            and not self._stop_requested
            and (
                self._cycles_since_continue_as_new >= self._input.continue_as_new_every
                or workflow.info().is_continue_as_new_suggested()
            )
        )

    def _checkpoint(self) -> LiveResearchSupervisorCheckpointV1:
        return LiveResearchSupervisorCheckpointV1(
            continuation_count=self._continuation_count + 1,
            completed_team_runs=self._completed_team_runs,
            failed_team_runs=self._failed_team_runs,
            cycles_since_continue_as_new=0,
            initial_run_consumed=self._initial_run_consumed,
            pending_wakes=tuple(self._pending_wakes),
            seen_command_ids=tuple(self._seen_command_ids),
            seen_wake_refs=tuple(self._seen_wake_refs),
            accepted_team_run_ids=tuple(self._accepted_team_run_ids),
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            last_team_run_id=self._last_team_run_id,
            last_team_run_result_ref=self._last_team_run_result_ref,
            last_team_run_result_hash=self._last_team_run_result_hash,
            last_team_run_outcome=self._last_team_run_outcome,
            last_failure_reason_code=self._last_failure_reason_code,
        )

    def _accept_control_command(
        self,
        command: LiveResearchSupervisorControlCommandV1,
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
        command: LiveResearchSupervisorControlCommandV1,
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
        await workflow.wait_condition(
            lambda: self._signals_initialized,
            timeout_summary="wait for LIVE research Supervisor initialization",
        )

    @staticmethod
    def _assert_boundary(run_input: LiveResearchSupervisorInputV1) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.supervisor_workflow_id != workflow.info().workflow_id
        ):
            raise ApplicationError(
                "LIVE research Supervisor input crossed its immutable root fence",
                type="LiveResearchSupervisorInputRejected",
                non_retryable=True,
            )

    def _stopped_result(self) -> LiveResearchSupervisorResultV1:
        assert self._input is not None
        self._status = LiveResearchSupervisorStatusV1.STOPPED
        return LiveResearchSupervisorResultV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            supervisor_workflow_id=self._input.supervisor_workflow_id,
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            continuation_count=self._continuation_count,
            completed_team_runs=self._completed_team_runs,
            failed_team_runs=self._failed_team_runs,
            last_team_run_id=self._last_team_run_id,
            last_team_run_result_ref=self._last_team_run_result_ref,
            last_team_run_result_hash=self._last_team_run_result_hash,
            last_team_run_outcome=self._last_team_run_outcome,
            last_failure_reason_code=self._last_failure_reason_code,
        )


__all__ = ["LiveResearchSupervisorWorkflowV1"]
