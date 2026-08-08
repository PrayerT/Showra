"""Dedicated Temporal workflows for three-round, send-disabled LIVE Shadow."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

from .live_shadow_contracts import (
    LiveNetworkAttemptSettlementV1,
    LiveNetworkAttemptStatus,
    LiveShadowBeginSearchAttemptRequestV1,
    LiveShadowBeginSourceFetchAttemptRequestV1,
    LiveShadowCheckpointV1,
    LiveShadowCommitSearchRequestV1,
    LiveShadowCommitSourceFetchRequestV1,
    LiveShadowControlCommandV1,
    LiveShadowFailSearchAttemptRequestV1,
    LiveShadowFailSourceFetchAttemptRequestV1,
    LiveShadowFinalizeRequestV1,
    LiveShadowReconcileReceiptV1,
    LiveShadowReconcileRequestV1,
    LiveShadowReserveSearchAttemptRequestV1,
    LiveShadowReserveSourceFetchAttemptRequestV1,
    LiveShadowRoundInputV1,
    LiveShadowRoundPlanV1,
    LiveShadowRoundResultV1,
    LiveShadowSearchRequestV1,
    LiveShadowStrategy,
    LiveShadowSupervisorInputV1,
    LiveShadowSupervisorResultV1,
    LiveShadowSupervisorSnapshotV1,
    LiveShadowSupervisorStatus,
    LiveSourceFetchPlanV1,
    LiveSourceFetchReceiptRefV1,
    LiveSourceFetchRequestV1,
    SearchAttemptRefV1,
    SearchNetworkAttemptOutcomeV1,
    SearchReceiptRefV1,
    SourceFetchAttemptRefV1,
    SourceFetchNetworkAttemptOutcomeV1,
)
from .live_shadow_names import (
    BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
    LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    LIVE_SHADOW_PAUSE_SIGNAL_V1,
    LIVE_SHADOW_RESUME_SIGNAL_V1,
    LIVE_SHADOW_ROUND_INITIAL_PATCH_V1,
    LIVE_SHADOW_ROUND_WORKFLOW_V1,
    LIVE_SHADOW_SNAPSHOT_QUERY_V1,
    LIVE_SHADOW_STOP_SIGNAL_V1,
    LIVE_SHADOW_SUPERVISOR_INITIAL_PATCH_V1,
    LIVE_SHADOW_SUPERVISOR_WORKFLOW_V1,
    PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
    RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
)

_LEDGER_RETRY = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2,
    maximum_interval=timedelta(seconds=2),
    maximum_attempts=3,
    non_retryable_error_types=[
        "LiveShadowAdmissionRejected",
        "LiveShadowLineageMismatch",
        "LiveShadowBudgetRejected",
    ],
)
_NETWORK_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2,
    maximum_interval=timedelta(seconds=10),
    # Every external read must have its own PostgreSQL attempt/quota lease.
    # Retries therefore happen explicitly in Workflow code, never inside one
    # Temporal Activity execution.
    maximum_attempts=1,
    non_retryable_error_types=[
        "LiveShadowInputRejected",
        "LiveShadowPolicyRejected",
        "LiveShadowCaptchaRejected",
        "LiveShadowAccessControlRejected",
        "LiveShadowPersonalDataRejected",
    ],
)


async def _ledger_activity(name: str, argument: Any, result_type: type[Any]) -> Any:
    return await workflow.execute_activity(
        name,
        argument,
        result_type=result_type,
        schedule_to_close_timeout=timedelta(minutes=2),
        start_to_close_timeout=timedelta(seconds=30),
        retry_policy=_LEDGER_RETRY,
        task_queue=LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
    )


async def _network_activity(name: str, argument: Any, result_type: type[Any]) -> Any:
    return await workflow.execute_activity(
        name,
        argument,
        result_type=result_type,
        schedule_to_close_timeout=timedelta(minutes=5),
        start_to_close_timeout=timedelta(seconds=60),
        retry_policy=_NETWORK_RETRY,
        task_queue=LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    )


@workflow.defn(
    name=LIVE_SHADOW_ROUND_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveShadowRoundWorkflowV1:
    """One bounded round; signed external reads cross a trusted commit boundary."""

    @workflow.run
    async def run(self, run_input: LiveShadowRoundInputV1) -> LiveShadowRoundResultV1:
        workflow.patched(LIVE_SHADOW_ROUND_INITIAL_PATCH_V1)
        self._assert_boundary(run_input)
        reconciliation = await _ledger_activity(
            RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
            LiveShadowReconcileRequestV1(
                organization_id=run_input.organization_id,
                study_ref=run_input.study_ref,
                round_ordinal=run_input.round_ordinal,
            ),
            LiveShadowReconcileReceiptV1,
        )
        if reconciliation.completed:
            assert reconciliation.result is not None
            return reconciliation.result

        plan = await _ledger_activity(
            PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
            run_input,
            LiveShadowRoundPlanV1,
        )
        self._assert_plan(run_input, plan)
        search_receipt: SearchReceiptRefV1 | None = None
        search_settlements: list[LiveNetworkAttemptSettlementV1] = []
        search_network_attempt_count = 0
        for attempt_ordinal in range(1, min(3, run_input.request_hard_limit) + 1):
            search_attempt = await _ledger_activity(
                RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
                LiveShadowReserveSearchAttemptRequestV1(
                    organization_id=run_input.organization_id,
                    study_ref=run_input.study_ref,
                    round_ordinal=run_input.round_ordinal,
                    search_intent=plan.search_intent,
                    attempt_ordinal=attempt_ordinal,
                ),
                SearchAttemptRefV1,
            )
            begun_attempt = await _ledger_activity(
                BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
                LiveShadowBeginSearchAttemptRequestV1(
                    organization_id=run_input.organization_id,
                    study_ref=run_input.study_ref,
                    round_ordinal=run_input.round_ordinal,
                    search_attempt=search_attempt,
                ),
                SearchAttemptRefV1,
            )
            if begun_attempt != search_attempt:
                raise ApplicationError(
                    "ledger changed a frozen search attempt during begin",
                    type="LiveShadowLineageMismatch",
                    non_retryable=True,
                )
            search_network_attempt_count += 1
            try:
                outcome = await _network_activity(
                    EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
                    LiveShadowSearchRequestV1(
                        organization_id=run_input.organization_id,
                        study_ref=run_input.study_ref,
                        round_ordinal=run_input.round_ordinal,
                        search_attempt=search_attempt,
                    ),
                    SearchNetworkAttemptOutcomeV1,
                )
            except ActivityError:
                search_settlements.append(
                    await self._settle_search_failure(
                        run_input,
                        search_attempt,
                        LiveNetworkAttemptStatus.AMBIGUOUS,
                        ("SEARCH_NETWORK_ACTIVITY_AMBIGUOUS",),
                    )
                )
                break
            if outcome.search_attempt_ref != search_attempt.search_attempt_ref:
                search_settlements.append(
                    await self._settle_search_failure(
                        run_input,
                        search_attempt,
                        LiveNetworkAttemptStatus.FAILED_TERMINAL,
                        ("SEARCH_NETWORK_OUTCOME_LINEAGE_MISMATCH",),
                    )
                )
                break
            if outcome.status is LiveNetworkAttemptStatus.SUCCEEDED:
                assert outcome.staged_result is not None
                search_receipt = await _ledger_activity(
                    COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
                    LiveShadowCommitSearchRequestV1(
                        organization_id=run_input.organization_id,
                        study_ref=run_input.study_ref,
                        round_ordinal=run_input.round_ordinal,
                        search_attempt=search_attempt,
                        staged_result=outcome.staged_result,
                    ),
                    SearchReceiptRefV1,
                )
                break
            search_settlements.append(
                await self._settle_search_failure(
                    run_input,
                    search_attempt,
                    outcome.status,
                    outcome.reason_codes,
                )
            )
            if outcome.status is LiveNetworkAttemptStatus.FAILED_TERMINAL:
                break
        fetch_plan_request = LiveShadowFinalizeRequestV1(
            organization_id=run_input.organization_id,
            study_ref=run_input.study_ref,
            round_ordinal=run_input.round_ordinal,
            search_intent_ref=plan.search_intent.search_intent_ref,
            search_receipt=search_receipt,
            search_attempt_settlements=tuple(search_settlements),
            search_network_attempt_count=search_network_attempt_count,
            source_fetch_policy_set_hash=run_input.source_fetch_policy_set_hash,
            network_policy_hash=run_input.network_policy_hash,
            source_fetch_receipts=(),
        )
        fetch_plan = await _ledger_activity(
            PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
            fetch_plan_request,
            LiveSourceFetchPlanV1,
        )
        self._assert_fetch_plan(run_input, search_receipt, fetch_plan)
        fetch_receipts: list[LiveSourceFetchReceiptRefV1] = []
        fetch_settlements: list[LiveNetworkAttemptSettlementV1] = []
        source_fetch_network_attempt_count = 0
        stop_source_fetches = False
        for fetch_intent in fetch_plan.fetch_intents:
            if stop_source_fetches:
                break
            remaining_requests = (
                run_input.request_hard_limit
                - search_network_attempt_count
                - source_fetch_network_attempt_count
            )
            for attempt_ordinal in range(1, min(3, remaining_requests) + 1):
                fetch_attempt = await _ledger_activity(
                    RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
                    LiveShadowReserveSourceFetchAttemptRequestV1(
                        organization_id=run_input.organization_id,
                        study_ref=run_input.study_ref,
                        round_ordinal=run_input.round_ordinal,
                        fetch_intent=fetch_intent,
                        attempt_ordinal=attempt_ordinal,
                    ),
                    SourceFetchAttemptRefV1,
                )
                begun_fetch_attempt = await _ledger_activity(
                    BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
                    LiveShadowBeginSourceFetchAttemptRequestV1(
                        organization_id=run_input.organization_id,
                        study_ref=run_input.study_ref,
                        round_ordinal=run_input.round_ordinal,
                        source_fetch_attempt=fetch_attempt,
                    ),
                    SourceFetchAttemptRefV1,
                )
                if begun_fetch_attempt != fetch_attempt:
                    raise ApplicationError(
                        "ledger changed a frozen source-fetch attempt during begin",
                        type="LiveShadowLineageMismatch",
                        non_retryable=True,
                    )
                source_fetch_network_attempt_count += 1
                try:
                    outcome = await _network_activity(
                        FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
                        LiveSourceFetchRequestV1(
                            organization_id=run_input.organization_id,
                            study_ref=run_input.study_ref,
                            round_ordinal=run_input.round_ordinal,
                            source_fetch_attempt=fetch_attempt,
                        ),
                        SourceFetchNetworkAttemptOutcomeV1,
                    )
                except ActivityError:
                    fetch_settlements.append(
                        await self._settle_source_fetch_failure(
                            run_input,
                            fetch_attempt,
                            LiveNetworkAttemptStatus.AMBIGUOUS,
                            ("SOURCE_FETCH_NETWORK_ACTIVITY_AMBIGUOUS",),
                        )
                    )
                    stop_source_fetches = True
                    break
                if outcome.source_fetch_attempt_ref != fetch_attempt.source_fetch_attempt_ref:
                    fetch_settlements.append(
                        await self._settle_source_fetch_failure(
                            run_input,
                            fetch_attempt,
                            LiveNetworkAttemptStatus.FAILED_TERMINAL,
                            ("SOURCE_FETCH_OUTCOME_LINEAGE_MISMATCH",),
                        )
                    )
                    stop_source_fetches = True
                    break
                if outcome.status is LiveNetworkAttemptStatus.SUCCEEDED:
                    assert outcome.staged_result is not None
                    fetch_receipts.append(
                        await _ledger_activity(
                            COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
                            LiveShadowCommitSourceFetchRequestV1(
                                organization_id=run_input.organization_id,
                                study_ref=run_input.study_ref,
                                round_ordinal=run_input.round_ordinal,
                                source_fetch_attempt=fetch_attempt,
                                staged_result=outcome.staged_result,
                            ),
                            LiveSourceFetchReceiptRefV1,
                        )
                    )
                    break
                fetch_settlements.append(
                    await self._settle_source_fetch_failure(
                        run_input,
                        fetch_attempt,
                        outcome.status,
                        outcome.reason_codes,
                    )
                )
                if outcome.status is LiveNetworkAttemptStatus.FAILED_TERMINAL:
                    stop_source_fetches = True
                    break
        result = await _ledger_activity(
            FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
            fetch_plan_request.model_copy(
                update={
                    "source_fetch_receipts": tuple(fetch_receipts),
                    "source_fetch_attempt_settlements": tuple(fetch_settlements),
                    "source_fetch_network_attempt_count": (source_fetch_network_attempt_count),
                }
            ),
            LiveShadowRoundResultV1,
        )
        self._assert_result(run_input, plan, result)
        return result

    async def _settle_search_failure(
        self,
        run_input: LiveShadowRoundInputV1,
        search_attempt: SearchAttemptRefV1,
        status: Literal[
            LiveNetworkAttemptStatus.FAILED_RETRYABLE,
            LiveNetworkAttemptStatus.FAILED_TERMINAL,
            LiveNetworkAttemptStatus.AMBIGUOUS,
        ],
        reason_codes: tuple[str, ...],
    ) -> LiveNetworkAttemptSettlementV1:
        return await _ledger_activity(
            FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
            LiveShadowFailSearchAttemptRequestV1(
                organization_id=run_input.organization_id,
                study_ref=run_input.study_ref,
                round_ordinal=run_input.round_ordinal,
                search_attempt=search_attempt,
                status=status,
                reason_codes=reason_codes,
            ),
            LiveNetworkAttemptSettlementV1,
        )

    async def _settle_source_fetch_failure(
        self,
        run_input: LiveShadowRoundInputV1,
        source_fetch_attempt: SourceFetchAttemptRefV1,
        status: Literal[
            LiveNetworkAttemptStatus.FAILED_RETRYABLE,
            LiveNetworkAttemptStatus.FAILED_TERMINAL,
            LiveNetworkAttemptStatus.AMBIGUOUS,
        ],
        reason_codes: tuple[str, ...],
    ) -> LiveNetworkAttemptSettlementV1:
        return await _ledger_activity(
            FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
            LiveShadowFailSourceFetchAttemptRequestV1(
                organization_id=run_input.organization_id,
                study_ref=run_input.study_ref,
                round_ordinal=run_input.round_ordinal,
                source_fetch_attempt=source_fetch_attempt,
                status=status,
                reason_codes=reason_codes,
            ),
            LiveNetworkAttemptSettlementV1,
        )

    @staticmethod
    def _assert_boundary(run_input: LiveShadowRoundInputV1) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.scenario_id is not None
        ):
            raise ApplicationError(
                "LIVE Shadow round boundary rejected",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )

    @staticmethod
    def _assert_plan(
        run_input: LiveShadowRoundInputV1,
        plan: LiveShadowRoundPlanV1,
    ) -> None:
        if (
            plan.organization_id != run_input.organization_id
            or plan.study_ref != run_input.study_ref
            or plan.round_ordinal != run_input.round_ordinal
            or plan.search_intent.provider_registry_hash != run_input.provider_registry_hash
            or plan.search_intent.source_policy_set_hash != run_input.source_policy_set_hash
            or plan.search_intent.network_policy_hash != run_input.network_policy_hash
        ):
            raise ApplicationError(
                "LIVE Shadow round plan crossed a frozen lineage fence",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )

    @staticmethod
    def _assert_fetch_plan(
        run_input: LiveShadowRoundInputV1,
        search_receipt: SearchReceiptRefV1 | None,
        fetch_plan: LiveSourceFetchPlanV1,
    ) -> None:
        expected_search_receipt_ref = (
            search_receipt.search_receipt_ref if search_receipt is not None else None
        )
        if (
            fetch_plan.organization_id != run_input.organization_id
            or fetch_plan.study_ref != run_input.study_ref
            or fetch_plan.round_ordinal != run_input.round_ordinal
            or fetch_plan.search_receipt_ref != expected_search_receipt_ref
            or len(fetch_plan.fetch_intents) > run_input.max_source_fetches
            or (search_receipt is None and bool(fetch_plan.fetch_intents))
            or any(
                intent.source_fetch_policy_set_hash != run_input.source_fetch_policy_set_hash
                or intent.network_policy_hash != run_input.network_policy_hash
                for intent in fetch_plan.fetch_intents
            )
        ):
            raise ApplicationError(
                "LIVE Source Fetch plan crossed a frozen boundary",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )

    @staticmethod
    def _assert_result(
        run_input: LiveShadowRoundInputV1,
        plan: LiveShadowRoundPlanV1,
        result: LiveShadowRoundResultV1,
    ) -> None:
        if (
            result.organization_id != run_input.organization_id
            or result.study_ref != run_input.study_ref
            or result.round_ordinal != run_input.round_ordinal
            or result.search_intent_ref != plan.search_intent.search_intent_ref
            or result.customer_write_operation_count
            or result.channel_send_count
            or result.page_publish_count
        ):
            raise ApplicationError(
                "LIVE Shadow result crossed the read-only boundary",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )


@workflow.defn(
    name=LIVE_SHADOW_SUPERVISOR_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.AUTO_UPGRADE,
)
class LiveShadowSupervisorWorkflowV1:
    """Run at most one child at a time and Continue-As-New after rounds 1 and 2."""

    def __init__(self) -> None:
        self._input: LiveShadowSupervisorInputV1 | None = None
        self._status = LiveShadowSupervisorStatus.STARTING
        self._next_round_ordinal = 1
        self._completed_round_count = 0
        self._continuation_count = 0
        self._last_completed_at = None
        self._last_round_result_ref: str | None = None
        self._last_round_result_hash: str | None = None
        self._last_strategy: LiveShadowStrategy | None = None
        self._last_applied_revision = 0
        self._seen_command_ids: list[str] = []
        self._duplicate_command_count = 0
        self._rejected_command_count = 0
        self._pause_requested = False
        self._stop_requested = False
        self._active_child_workflow_id: str | None = None
        self._external_read_request_count = 0
        self._signals_initialized = False

    @workflow.query(name=LIVE_SHADOW_SNAPSHOT_QUERY_V1)
    def snapshot(self) -> LiveShadowSupervisorSnapshotV1:
        return LiveShadowSupervisorSnapshotV1(
            organization_id=self._input.organization_id if self._input else None,
            study_ref=self._input.study_ref if self._input else None,
            status=self._status,
            workflow_run_id=workflow.info().run_id,
            next_round_ordinal=self._next_round_ordinal,
            completed_round_count=self._completed_round_count,
            continuation_count=self._continuation_count,
            active_child_workflow_id=self._active_child_workflow_id,
            pause_requested=self._pause_requested,
            stop_requested=self._stop_requested,
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            last_applied_revision=self._last_applied_revision,
            last_strategy=self._last_strategy,
            external_read_request_count=self._external_read_request_count,
        )

    @workflow.signal(name=LIVE_SHADOW_PAUSE_SIGNAL_V1)
    async def pause(self, command: LiveShadowControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command) or self._stop_requested:
            return
        self._pause_requested = True
        self._status = (
            LiveShadowSupervisorStatus.DRAINING
            if self._active_child_workflow_id
            else LiveShadowSupervisorStatus.PAUSED
        )

    @workflow.signal(name=LIVE_SHADOW_RESUME_SIGNAL_V1)
    async def resume(self, command: LiveShadowControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command) or self._stop_requested:
            return
        self._pause_requested = False
        self._status = LiveShadowSupervisorStatus.WAITING

    @workflow.signal(name=LIVE_SHADOW_STOP_SIGNAL_V1)
    async def stop(self, command: LiveShadowControlCommandV1) -> None:
        await self._wait_for_initialization()
        if not self._accept_command(command):
            return
        self._stop_requested = True
        self._status = LiveShadowSupervisorStatus.STOPPING

    @workflow.run
    async def run(
        self,
        run_input: LiveShadowSupervisorInputV1,
    ) -> LiveShadowSupervisorResultV1:
        workflow.patched(LIVE_SHADOW_SUPERVISOR_INITIAL_PATCH_V1)
        self._input = run_input
        self._assert_boundary(run_input)
        self._restore(run_input.checkpoint)
        self._signals_initialized = True
        await workflow.wait_condition(
            workflow.all_handlers_finished,
            timeout_summary="drain pre-initialization LIVE Shadow signals",
        )

        while self._next_round_ordinal <= 3:
            if self._stop_requested:
                return self._result("STOPPED")
            if self._pause_requested:
                self._status = LiveShadowSupervisorStatus.PAUSED
                await workflow.wait_condition(
                    lambda: not self._pause_requested or self._stop_requested,
                    timeout_summary="wait for LIVE Shadow resume or stop",
                )
                continue
            if not await self._wait_until_effective_schedule():
                continue
            result = await self._run_round_child()
            self._apply_round_result(result)
            if result.strategy is LiveShadowStrategy.STOP:
                self._stop_requested = True
                return self._result("STOPPED")
            if self._next_round_ordinal <= 3:
                await workflow.wait_condition(
                    workflow.all_handlers_finished,
                    timeout_summary="wait for LIVE Shadow handlers before continuation",
                )
                checkpoint = self._checkpoint()
                workflow.continue_as_new(
                    run_input.model_copy(
                        update={
                            "domain_revision": self._last_applied_revision,
                            "checkpoint": checkpoint,
                        }
                    )
                )
        self._status = LiveShadowSupervisorStatus.COMPLETED
        return self._result("COMPLETED")

    def _restore(self, checkpoint: LiveShadowCheckpointV1) -> None:
        self._next_round_ordinal = checkpoint.next_round_ordinal
        self._completed_round_count = checkpoint.completed_round_count
        self._continuation_count = checkpoint.continuation_count
        self._last_completed_at = checkpoint.last_completed_at
        self._last_round_result_ref = checkpoint.last_round_result_ref
        self._last_round_result_hash = checkpoint.last_round_result_hash
        self._last_strategy = checkpoint.last_strategy
        self._last_applied_revision = max(
            self._input.domain_revision if self._input else 0,
            checkpoint.last_applied_revision,
        )
        self._seen_command_ids = list(checkpoint.seen_command_ids)
        self._duplicate_command_count = checkpoint.duplicate_command_count
        self._rejected_command_count = checkpoint.rejected_command_count
        self._pause_requested = checkpoint.pause_requested
        self._external_read_request_count = checkpoint.external_read_request_count

    async def _wait_until_effective_schedule(self) -> bool:
        assert self._input is not None
        scheduled_at = self._input.round_schedule[self._next_round_ordinal - 1]
        if self._last_completed_at is not None:
            scheduled_at = max(
                scheduled_at,
                self._last_completed_at
                + timedelta(seconds=self._input.minimum_round_spacing_seconds),
            )
        delay = scheduled_at - workflow.now()
        if delay <= timedelta(0):
            return True
        self._status = LiveShadowSupervisorStatus.WAITING
        try:
            await workflow.wait_condition(
                lambda: self._pause_requested or self._stop_requested,
                timeout=delay,
                timeout_summary="wait for absolute LIVE Shadow round schedule",
            )
        except TimeoutError:
            return True
        return False

    async def _run_round_child(self) -> LiveShadowRoundResultV1:
        assert self._input is not None
        ordinal = self._next_round_ordinal
        child_workflow_id = f"{self._input.study_ref}:round:{ordinal}"
        if self._active_child_workflow_id is not None:
            raise ApplicationError(
                "LIVE Shadow attempted concurrent round children",
                type="LiveShadowConcurrentRoundRejected",
                non_retryable=True,
            )
        self._status = LiveShadowSupervisorStatus.RUNNING
        self._active_child_workflow_id = child_workflow_id
        child_input = LiveShadowRoundInputV1(
            organization_id=self._input.organization_id,
            team_id=self._input.team_id,
            runtime_binding_id=self._input.runtime_binding_id,
            supervisor_workflow_id=self._input.supervisor_workflow_id,
            study_ref=self._input.study_ref,
            round_ordinal=ordinal,
            scheduled_at=self._input.round_schedule[ordinal - 1],
            activation_epoch=self._input.activation_epoch,
            binding_generation=self._input.binding_generation,
            domain_revision=self._last_applied_revision,
            mandate_ref=self._input.mandate_ref,
            mandate_version=self._input.mandate_version,
            mandate_hash=self._input.mandate_hash,
            product_snapshot_ref=self._input.product_snapshot_ref,
            catalog_snapshot_id=self._input.catalog_snapshot_id,
            catalog_snapshot_version=self._input.catalog_snapshot_version,
            catalog_snapshot_hash=self._input.catalog_snapshot_hash,
            hypothesis_ref=self._input.hypothesis_ref,
            hypothesis_hash=self._input.hypothesis_hash,
            provider_registry_hash=self._input.provider_registry_hash,
            source_policy_set_hash=self._input.source_policy_set_hash,
            source_fetch_policy_set_hash=self._input.source_fetch_policy_set_hash,
            network_policy_hash=self._input.network_policy_hash,
            request_hard_limit=self._input.request_hard_limit,
            cost_limit_microunits=self._input.cost_limit_microunits,
            max_source_fetches=self._input.max_source_fetches_per_round,
        )
        try:
            return await workflow.execute_child_workflow(
                LiveShadowRoundWorkflowV1.run,
                child_input,
                id=child_workflow_id,
                task_queue=workflow.info().task_queue,
                cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                parent_close_policy=ParentClosePolicy.TERMINATE,
                execution_timeout=timedelta(minutes=15),
                run_timeout=timedelta(minutes=15),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        finally:
            self._active_child_workflow_id = None

    def _apply_round_result(self, result: LiveShadowRoundResultV1) -> None:
        assert self._input is not None
        if (
            result.organization_id != self._input.organization_id
            or result.study_ref != self._input.study_ref
            or result.round_ordinal != self._next_round_ordinal
        ):
            raise ApplicationError(
                "LIVE Shadow child result crossed a frozen boundary",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
        self._completed_round_count += 1
        self._next_round_ordinal += 1
        self._continuation_count = min(self._completed_round_count, 2)
        self._last_completed_at = workflow.now()
        self._last_round_result_ref = result.round_result_ref
        self._last_round_result_hash = result.round_result_hash
        self._last_strategy = result.strategy
        self._external_read_request_count += result.external_read_request_count

    def _accept_command(self, command: LiveShadowControlCommandV1) -> bool:
        assert self._input is not None
        if (
            command.organization_id != self._input.organization_id
            or command.team_id != self._input.team_id
            or command.runtime_binding_id != self._input.runtime_binding_id
            or command.supervisor_workflow_id != self._input.supervisor_workflow_id
            or command.activation_epoch != self._input.activation_epoch
            or command.binding_generation != self._input.binding_generation
        ):
            self._rejected_command_count += 1
            return False
        if command.command_id in self._seen_command_ids:
            self._duplicate_command_count += 1
            return False
        if command.domain_revision <= self._last_applied_revision:
            self._rejected_command_count += 1
            return False
        self._seen_command_ids.append(command.command_id)
        self._seen_command_ids = self._seen_command_ids[-64:]
        self._last_applied_revision = command.domain_revision
        return True

    async def _wait_for_initialization(self) -> None:
        await workflow.wait_condition(lambda: self._signals_initialized)

    def _checkpoint(self) -> LiveShadowCheckpointV1:
        return LiveShadowCheckpointV1(
            next_round_ordinal=self._next_round_ordinal,
            continuation_count=self._continuation_count,
            completed_round_count=self._completed_round_count,
            last_completed_at=self._last_completed_at,
            last_round_result_ref=self._last_round_result_ref,
            last_round_result_hash=self._last_round_result_hash,
            last_strategy=self._last_strategy,
            last_applied_revision=self._last_applied_revision,
            seen_command_ids=tuple(self._seen_command_ids),
            duplicate_command_count=self._duplicate_command_count,
            rejected_command_count=self._rejected_command_count,
            pause_requested=self._pause_requested,
            external_read_request_count=self._external_read_request_count,
        )

    def _result(self, status: Literal["COMPLETED", "STOPPED"]) -> LiveShadowSupervisorResultV1:
        assert self._input is not None
        self._status = (
            LiveShadowSupervisorStatus.COMPLETED
            if status == "COMPLETED"
            else LiveShadowSupervisorStatus.STOPPED
        )
        return LiveShadowSupervisorResultV1(
            organization_id=self._input.organization_id,
            study_ref=self._input.study_ref,
            final_status=status,
            completed_round_count=self._completed_round_count,
            continuation_count=self._continuation_count,
            last_round_result_ref=self._last_round_result_ref,
            last_round_result_hash=self._last_round_result_hash,
            last_strategy=self._last_strategy,
            external_read_request_count=self._external_read_request_count,
        )

    @staticmethod
    def _assert_boundary(run_input: LiveShadowSupervisorInputV1) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.scenario_id is not None
            or len(run_input.round_schedule) != 3
        ):
            raise ApplicationError(
                "LIVE Shadow Supervisor boundary rejected",
                type="LiveShadowLineageMismatch",
                non_retryable=True,
            )
