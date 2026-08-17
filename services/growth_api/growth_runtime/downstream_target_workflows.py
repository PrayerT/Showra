"""Full read-only chain workflow for the downstream-target discovery lane.

One Workflow execution per candidate: fetch the B2B directory profile page,
judge it with the downstream-match model, then apply the deterministic
three-AND gate.  Fetch and evaluate are Activities (network / ledger write);
the model call is a TemporalDurability Activity via PydanticAI.  Zero customer
side effects throughout.
"""

from __future__ import annotations

from datetime import timedelta

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .downstream_match import DownstreamMatchInputV1, downstream_match_agent_v1
from .downstream_target_contracts import (
    DownstreamTargetEvaluateInputV1,
    DownstreamTargetFetchResultV1,
    DownstreamTargetMatchResultV1,
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)
from .downstream_target_names import (
    DOWNSTREAM_TARGET_WORKFLOW_V1,
    EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
)

_FETCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_attempts=3,
)
_EVALUATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_attempts=3,
    non_retryable_error_types=("DownstreamTargetSideEffectBoundaryViolated",),
)


@workflow.defn(
    name=DOWNSTREAM_TARGET_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class DownstreamTargetWorkflowV1(PydanticAIWorkflow):
    """Fetch, match, and evaluate one candidate through the downstream gate."""

    __pydantic_ai_agents__ = (downstream_match_agent_v1,)

    @workflow.run
    async def run(self, run_input: DownstreamTargetRunInputV1) -> DownstreamTargetRunResultV1:
        fetch_result = await workflow.execute_activity(
            FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
            run_input,
            result_type=DownstreamTargetFetchResultV1,
            schedule_to_close_timeout=timedelta(seconds=60),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_FETCH_RETRY,
        )

        match_input = DownstreamMatchInputV1(
            candidate_name=run_input.company_name,
            industry_tags=fetch_result.industry_tags,
            product_lines=(),
        )
        agent_result = await downstream_match_agent_v1.run(
            match_input.model_dump_json(),
            usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
        )
        if agent_result.usage.requests != 1 or agent_result.usage.tool_calls != 0:
            raise ApplicationError(
                "downstream match crossed the one-request/no-tool boundary",
                type="DownstreamTargetMatchUsageBoundaryViolated",
                non_retryable=True,
            )
        match_result = DownstreamTargetMatchResultV1(
            verdict=agent_result.output.verdict,
            rationale=agent_result.output.rationale,
        )

        return await workflow.execute_activity(
            EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
            DownstreamTargetEvaluateInputV1(
                run_input=run_input,
                fetch_result=fetch_result,
                match_result=match_result,
            ),
            result_type=DownstreamTargetRunResultV1,
            schedule_to_close_timeout=timedelta(seconds=60),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_EVALUATE_RETRY,
        )


__all__ = ["DownstreamTargetWorkflowV1"]
