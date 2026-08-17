"""One-shot workflow for the downstream-target discovery lane."""

from __future__ import annotations

from datetime import timedelta

from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior

from .downstream_match import downstream_match_agent_v1
from .downstream_target_contracts import (
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)
from .downstream_target_names import (
    DOWNSTREAM_TARGET_WORKFLOW_V1,
    EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
)


@workflow.defn(
    name=DOWNSTREAM_TARGET_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class DownstreamTargetWorkflowV1(PydanticAIWorkflow):
    """Evaluate one candidate through the deterministic downstream-target gate."""

    __pydantic_ai_agents__ = (downstream_match_agent_v1,)

    @workflow.run
    async def run(self, run_input: DownstreamTargetRunInputV1) -> DownstreamTargetRunResultV1:
        return await workflow.execute_activity(
            EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
            run_input,
            result_type=DownstreamTargetRunResultV1,
            schedule_to_close_timeout=timedelta(seconds=60),
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                maximum_attempts=3,
                non_retryable_error_types=("DownstreamTargetSideEffectBoundaryViolated",),
            ),
        )


__all__ = ["DownstreamTargetWorkflowV1"]
