"""Pinned Workflow for one automatic continuation discovery round."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from .live_research_discovery_round_contracts import (
        LiveResearchDiscoveryRoundBatchReceiptV2,
        LiveResearchDiscoveryRoundFinalizeRequestV2,
        LiveResearchDiscoveryRoundResultV2,
        LiveResearchDiscoveryRoundRunInputV2,
        LiveResearchDiscoveryRoundSourceVerifierClaimV2,
        LiveResearchDiscoveryRoundSourceVerifierPlanV2,
        LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
        LiveResearchDiscoveryRoundStatusV2,
        LiveResearchDiscoveryRoundTerminalRequestV2,
        assert_live_research_discovery_source_verifier_result_v2,
    )
    from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2
    from .source_verifier_contracts import SourceVerifierRunResultV3
    from .source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3

from .live_research_discovery_round_names import (
    CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2,
    RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    live_research_round_source_verifier_child_workflow_id_v2,
)
from .source_verifier_names import SOURCE_VERIFIER_TASK_QUEUE_V3

_NETWORK_RETRY_V2 = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=1.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=1,
)


@workflow.defn(
    name=LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveResearchDiscoveryRoundWorkflowV2:
    """Run one claimed batch, then one independent verifier per eligible issuer."""

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchDiscoveryRoundRunInputV2,
    ) -> LiveResearchDiscoveryRoundResultV2:
        self._assert_input(run_input)
        persistence_retry = RetryPolicy(
            initial_interval=timedelta(milliseconds=100),
            backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=1),
            maximum_attempts=run_input.limits.persistence_activity_attempts,
        )
        try:
            batch = await workflow.execute_activity(
                EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
                run_input,
                result_type=LiveResearchDiscoveryRoundBatchReceiptV2,
                schedule_to_close_timeout=timedelta(minutes=10),
                start_to_close_timeout=timedelta(minutes=8),
                retry_policy=_NETWORK_RETRY_V2,
            )
            terminals: list[LiveResearchSourceVerifierTerminalV2] = []
            # The Pilot has no Mandate-level model-concurrency grant.  Settle
            # each one-candidate child before claiming the next so a
            # persistence failure cannot strand several already-spent calls.
            for plan in batch.source_verifier_plans:
                terminals.append(
                    await self._run_source_verifier(
                        plan,
                        persistence_retry=persistence_retry,
                    )
                )
            return await workflow.execute_activity(
                FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
                LiveResearchDiscoveryRoundFinalizeRequestV2(
                    run_input=run_input,
                    batch_receipt=batch,
                    source_verifier_terminals=tuple(terminals),
                ),
                result_type=LiveResearchDiscoveryRoundResultV2,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=persistence_retry,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            await workflow.execute_activity(
                TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
                LiveResearchDiscoveryRoundTerminalRequestV2(
                    organization_id=run_input.organization_id,
                    team_run_id=run_input.team_run_id,
                    requested_status=LiveResearchDiscoveryRoundStatusV2.FAILED,
                    reason_code="LIVE_RESEARCH_DISCOVERY_ROUND_FAILED",
                ),
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=persistence_retry,
            )
            raise

    @staticmethod
    async def _run_source_verifier(
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
        *,
        persistence_retry: RetryPolicy,
    ) -> LiveResearchSourceVerifierTerminalV2:
        claim = await workflow.execute_activity(
            CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
            plan,
            result_type=LiveResearchDiscoveryRoundSourceVerifierClaimV2,
            schedule_to_close_timeout=timedelta(seconds=20),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        child_input = plan.run_input
        try:
            child_result = await workflow.execute_child_workflow(
                SourceVerifierLiveTeamRunWorkflowV3.run,
                child_input,
                id=live_research_round_source_verifier_child_workflow_id_v2(
                    team_run_id=child_input.team_run_id,
                    issuer_key_ref=plan.issuer_key_ref,
                    evidence_index_hash=child_input.evidence_index_hash,
                ),
                task_queue=SOURCE_VERIFIER_TASK_QUEUE_V3,
                cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
                parent_close_policy=ParentClosePolicy.TERMINATE,
                execution_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
                run_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            if not isinstance(child_result, SourceVerifierRunResultV3):
                raise ApplicationError(
                    "SourceVerifier child returned an invalid result",
                    type="LiveResearchRoundSourceVerifierBoundaryViolated",
                    non_retryable=True,
                )
            try:
                assert_live_research_discovery_source_verifier_result_v2(
                    plan=plan,
                    result=child_result,
                )
            except ValueError as exc:
                raise ApplicationError(
                    "SourceVerifier child failed its exact receipt boundary",
                    type="LiveResearchRoundSourceVerifierBoundaryViolated",
                    non_retryable=True,
                ) from exc
            terminal_request = LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(
                plan=plan,
                claim=claim,
                state="SUCCEEDED",
                source_verifier_result=child_result,
                model_request_count=1,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Once the child was started, absence of a durable success receipt
            # is conservatively UNKNOWN and consumes its one model-request slot.
            terminal_request = LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(
                plan=plan,
                claim=claim,
                state="UNKNOWN",
                source_verifier_result=None,
                model_request_count=1,
                failure_code="SOURCE_VERIFIER_CHILD_OUTCOME_UNKNOWN",
            )
        return await workflow.execute_activity(
            RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
            terminal_request,
            result_type=LiveResearchSourceVerifierTerminalV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=persistence_retry,
        )

    @staticmethod
    def _assert_input(run_input: LiveResearchDiscoveryRoundRunInputV2) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.round_plan.round_number not in {2, 3}
            or run_input.limits.network_activity_attempts != 1
            or run_input.limits.max_proposal_model_requests != 0
            or run_input.limits.max_customer_side_effects != 0
            or run_input.limits.max_external_writes != 0
        ):
            raise ApplicationError(
                "continuation discovery input crossed its read-only boundary",
                type="LiveResearchDiscoveryRoundInputRejected",
                non_retryable=True,
            )


__all__ = ["LiveResearchDiscoveryRoundWorkflowV2"]
