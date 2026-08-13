"""Pinned one-shot Workflow for canonical direct-review SourceVerifier."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Literal

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError
from temporalio.exceptions import CancelledError as TemporalCancelledError

from .canonical_direct_review_source_verifier_agents import (
    canonical_direct_review_source_verifier_agent_v1,
)
from .canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1,
    FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
    PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
)
from .canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewAgentInputV1,
    CanonicalDirectReviewFailureReceiptV1,
    CanonicalDirectReviewFailureRequestV1,
    CanonicalDirectReviewFailureStageV1,
    CanonicalDirectReviewFinalizeReceiptV1,
    CanonicalDirectReviewFinalizeRequestV1,
    CanonicalDirectReviewModelUsageV1,
    CanonicalDirectReviewProposalReceiptV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewRunResultV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    canonical_direct_review_runtime_hash_v1,
)

CANONICAL_DIRECT_REVIEW_NON_RETRYABLE_ACTIVITY_ERRORS_V1 = (
    "CanonicalDirectReviewAgentInputBoundaryViolated",
    "CanonicalDirectReviewProposalBoundaryViolated",
    "CanonicalDirectReviewFinalizationBoundaryViolated",
    "CanonicalDirectReviewFailureBoundaryViolated",
    "CanonicalDirectReviewDjangoPortError",
)

_FAILURE_CODE_BY_STAGE = {
    CanonicalDirectReviewFailureStageV1.LOAD_AGENT_INPUT: (
        "CANONICAL_DIRECT_REVIEW_AGENT_INPUT_FAILED"
    ),
    CanonicalDirectReviewFailureStageV1.SOURCE_VERIFIER_MODEL: (
        "CANONICAL_DIRECT_REVIEW_MODEL_FAILED"
    ),
    CanonicalDirectReviewFailureStageV1.PERSIST_PROPOSAL: (
        "CANONICAL_DIRECT_REVIEW_PROPOSAL_FAILED"
    ),
    CanonicalDirectReviewFailureStageV1.FINALIZE_RUN: ("CANONICAL_DIRECT_REVIEW_FINALIZE_FAILED"),
    CanonicalDirectReviewFailureStageV1.WORKFLOW_DEADLINE: (
        "CANONICAL_DIRECT_REVIEW_DEADLINE_EXCEEDED"
    ),
    CanonicalDirectReviewFailureStageV1.WORKFLOW_CANCELLED: (
        "CANONICAL_DIRECT_REVIEW_WORKFLOW_CANCELLED"
    ),
}


def _retry_policy() -> RetryPolicy:
    return RetryPolicy(
        initial_interval=timedelta(milliseconds=200),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=2),
        maximum_attempts=3,
        non_retryable_error_types=list(CANONICAL_DIRECT_REVIEW_NON_RETRYABLE_ACTIVITY_ERRORS_V1),
    )


def _is_cancellation_failure(error: BaseException) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (asyncio.CancelledError, TemporalCancelledError)):
            return True
        current = current.__cause__ or current.__context__
    return False


@workflow.defn(
    name=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class CanonicalDirectReviewSourceVerifierWorkflowV1(PydanticAIWorkflow):
    """Load exact evidence, make one model request, persist proposal, finalize."""

    __pydantic_ai_agents__ = (canonical_direct_review_source_verifier_agent_v1,)

    @workflow.run
    async def run(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewRunResultV1:
        self._failure_stage = CanonicalDirectReviewFailureStageV1.LOAD_AGENT_INPUT
        try:
            self._assert_runtime_boundary(run_input)
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except (asyncio.CancelledError, TemporalCancelledError):
            await asyncio.shield(
                self._record_terminal_failure(
                    run_input,
                    CanonicalDirectReviewFailureStageV1.WORKFLOW_CANCELLED,
                    terminal_status="CANCELLED",
                )
            )
            raise
        except TimeoutError as exc:
            await self._record_terminal_failure(
                run_input,
                CanonicalDirectReviewFailureStageV1.WORKFLOW_DEADLINE,
            )
            raise ApplicationError(
                "canonical direct-review SourceVerifier exceeded its deadline",
                type="CanonicalDirectReviewRunDeadlineExceeded",
                non_retryable=True,
            ) from exc
        except Exception as exc:
            if _is_cancellation_failure(exc):
                await asyncio.shield(
                    self._record_terminal_failure(
                        run_input,
                        CanonicalDirectReviewFailureStageV1.WORKFLOW_CANCELLED,
                        terminal_status="CANCELLED",
                    )
                )
                raise
            await self._record_terminal_failure(run_input, self._failure_stage)
            raise

    async def _run_pipeline(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewRunResultV1:
        self._failure_stage = CanonicalDirectReviewFailureStageV1.LOAD_AGENT_INPUT
        agent_input = await workflow.execute_activity(
            LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
            run_input,
            result_type=CanonicalDirectReviewAgentInputV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry_policy(),
        )
        self._assert_agent_input(run_input, agent_input)

        self._failure_stage = CanonicalDirectReviewFailureStageV1.SOURCE_VERIFIER_MODEL
        agent_result = await canonical_direct_review_source_verifier_agent_v1.run(
            agent_input.model_dump_json(),
            usage_limits=UsageLimits(
                request_limit=1,
                tool_calls_limit=0,
                input_tokens_limit=run_input.limits.input_token_limit,
                output_tokens_limit=run_input.limits.output_token_limit,
                total_tokens_limit=run_input.limits.total_token_limit,
            ),
        )
        usage = agent_result.usage
        if usage.requests != 1 or usage.tool_calls != 0:
            raise ApplicationError(
                "canonical direct-review SourceVerifier crossed one-request/no-tool limit",
                type="CanonicalDirectReviewAgentUsageBoundaryViolated",
                non_retryable=True,
            )
        model_usage = CanonicalDirectReviewModelUsageV1(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.input_tokens + usage.output_tokens,
        )
        write_body = {
            "schema_version": (
                "showra.growth.canonical-direct-review-source-verifier-proposal-write.v1"
            ),
            "run_input": run_input.model_dump(mode="json"),
            "agent_input": agent_input.model_dump(mode="json"),
            "semantic_decisions": agent_result.output.model_dump(mode="json"),
            "model_usage": model_usage.model_dump(mode="json"),
            "idempotency_key": self._key("proposal", run_input.team_run_id),
        }
        write = CanonicalDirectReviewProposalWriteV1(
            **write_body,
            write_hash=canonical_direct_review_runtime_hash_v1(write_body),
        )
        self._failure_stage = CanonicalDirectReviewFailureStageV1.PERSIST_PROPOSAL
        proposal_receipt = await workflow.execute_activity(
            PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
            write,
            result_type=CanonicalDirectReviewProposalReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry_policy(),
        )
        result = CanonicalDirectReviewRunResultV1(
            run_input=run_input,
            proposal_receipt=proposal_receipt,
            model_usage=model_usage,
        )
        result_hash = canonical_direct_review_runtime_hash_v1(result)
        finalize = CanonicalDirectReviewFinalizeRequestV1(
            result=result,
            result_hash=result_hash,
            idempotency_key=self._key("finalize", run_input.team_run_id, result_hash),
        )
        self._failure_stage = CanonicalDirectReviewFailureStageV1.FINALIZE_RUN
        receipt = await workflow.execute_activity(
            FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
            finalize,
            result_type=CanonicalDirectReviewFinalizeReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry_policy(),
        )
        if receipt.result_hash != result_hash or receipt.status != "COMPLETED":
            raise ApplicationError(
                "canonical direct-review finalization drifted",
                type="CanonicalDirectReviewFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return result

    async def _record_terminal_failure(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
        stage: CanonicalDirectReviewFailureStageV1,
        *,
        terminal_status: Literal["FAILED", "CANCELLED"] = "FAILED",
    ) -> CanonicalDirectReviewFailureReceiptV1:
        error_code = _FAILURE_CODE_BY_STAGE[stage]
        body = {
            "run_input": run_input.model_dump(mode="json"),
            "stage": stage.value,
            "error_code": error_code,
            "terminal_status": terminal_status,
        }
        failure_hash = canonical_direct_review_runtime_hash_v1(body)
        request = CanonicalDirectReviewFailureRequestV1(
            run_input=run_input,
            stage=stage,
            error_code=error_code,
            failure_hash=failure_hash,
            idempotency_key=self._key("failure", run_input.team_run_id, failure_hash),
            terminal_status=terminal_status,
        )
        return await workflow.execute_activity(
            FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
            request,
            result_type=CanonicalDirectReviewFailureReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry_policy(),
        )

    @staticmethod
    def _assert_runtime_boundary(
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> None:
        info = workflow.info()
        if (
            run_input.execution_mode != "LIVE"
            or run_input.simulation
            or run_input.workflow_id != info.workflow_id
            or run_input.qualification_grant
            or run_input.limits.model_request_limit != 1
            or run_input.limits.tool_call_limit != 0
            or run_input.limits.provider_call_limit != 0
            or run_input.limits.provider_send_limit != 0
            or run_input.limits.customer_side_effect_limit != 0
            or run_input.limits.activity_attempts != 3
        ):
            raise ApplicationError(
                "canonical direct-review run is outside the read-only runtime fence",
                type="CanonicalDirectReviewRunInputRejected",
                non_retryable=True,
            )

    @staticmethod
    def _assert_agent_input(
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
        agent_input: CanonicalDirectReviewAgentInputV1,
    ) -> None:
        if (
            agent_input.organization_id != run_input.organization_id
            or agent_input.team_run_id != run_input.team_run_id
            or agent_input.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or agent_input.candidate_observation_ref != run_input.candidate_observation_ref
            or agent_input.search_run_ref != run_input.search_run_ref
            or agent_input.evidence_index_ref != run_input.evidence_index_ref
            or agent_input.evidence_index_hash != run_input.evidence_index_hash
        ):
            raise ApplicationError(
                "canonical direct-review Agent input crossed the prepared scope",
                type="CanonicalDirectReviewAgentInputBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _key(*parts: str) -> str:
        digest = hashlib.sha256(":".join(parts).encode()).hexdigest()[:32]
        return f"canonical-direct-review:{digest}"


__all__ = [
    "CANONICAL_DIRECT_REVIEW_NON_RETRYABLE_ACTIVITY_ERRORS_V1",
    "CanonicalDirectReviewSourceVerifierWorkflowV1",
]
