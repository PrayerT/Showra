"""Pinned Workflow: PageCase truth -> ContentSpecialist plan -> private preview."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import CancelledError as TemporalCancelledError

from .controlled_private_page_content_agents import (
    controlled_private_page_content_specialist_agent_v1,
)
from .controlled_private_page_content_contracts import (
    ControlledPrivatePageContentFailureReceiptV1,
    ControlledPrivatePageContentFailureRequestV1,
    ControlledPrivatePageContentInputV1,
    ControlledPrivatePageContentRunInputV1,
    ControlledPrivatePageContentRunResultV1,
    ControlledPrivatePageMaterializationReceiptV1,
    ControlledPrivatePageMaterializationRequestV1,
    ControlledPrivatePageProposalReceiptV1,
    ControlledPrivatePageProposalWriteV1,
    hydrate_controlled_private_page_proposal_v1,
)
from .controlled_private_page_content_names import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1,
    FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
)
from .live_page_content_contracts import canonical_live_page_content_hash

_ERROR_BY_STAGE = {
    "LOAD_INPUT": "CONTROLLED_PAGE_CONTENT_LOAD_FAILED",
    "MODEL": "CONTROLLED_PAGE_CONTENT_MODEL_FAILED",
    "PERSIST_PLAN": "CONTROLLED_PAGE_CONTENT_PLAN_PERSIST_FAILED",
    "MATERIALIZE_PAGE": "CONTROLLED_PRIVATE_PAGE_MATERIALIZATION_FAILED",
    "WORKFLOW_CANCELLED": "CONTROLLED_PRIVATE_PAGE_WORKFLOW_CANCELLED",
}


def _is_cancellation_failure(error: BaseException) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (asyncio.CancelledError, TemporalCancelledError)):
            return True
        current = current.__cause__ or current.__context__
    return False


def _retry() -> RetryPolicy:
    return RetryPolicy(
        initial_interval=timedelta(milliseconds=250),
        maximum_interval=timedelta(seconds=2),
        maximum_attempts=3,
        non_retryable_error_types=[
            "ControlledPrivatePageContentInputBoundaryViolated",
            "ControlledPrivatePageContentPlanBoundaryViolated",
            "ControlledPrivatePageMaterializationBoundaryViolated",
            "ControlledPrivatePageContentFailureBoundaryViolated",
            "ControlledPrivatePageContentError",
            "ControlledPrivatePageError",
        ],
    )


@workflow.defn(
    name=CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class ControlledPrivatePageContentWorkflowV1(PydanticAIWorkflow):
    __pydantic_ai_agents__ = (controlled_private_page_content_specialist_agent_v1,)

    @workflow.run
    async def run(
        self,
        run_input: ControlledPrivatePageContentRunInputV1,
    ) -> ControlledPrivatePageContentRunResultV1:
        stage = "LOAD_INPUT"
        try:
            if (
                workflow.info().workflow_id != run_input.workflow_id
                or run_input.model_request_limit != 1
                or run_input.tool_call_limit != 0
                or run_input.page_provider_call_limit != 4
                or run_input.provider_send_limit != 0
                or run_input.customer_side_effect_limit != 0
            ):
                raise ValueError("PageCase content run crossed its frozen runtime limits")
            content_input = await workflow.execute_activity(
                LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
                run_input,
                result_type=ControlledPrivatePageContentInputV1,
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=_retry(),
            )
            stage = "MODEL"
            result = await controlled_private_page_content_specialist_agent_v1.run(
                content_input.model_dump_json(),
                usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
            )
            if result.usage.requests != 1 or result.usage.tool_calls != 0:
                raise ValueError("ContentSpecialist crossed one-request/no-tool limits")
            proposal = hydrate_controlled_private_page_proposal_v1(
                content_input,
                result.output,
            )
            proposal_hash = canonical_live_page_content_hash(proposal)
            stage = "PERSIST_PLAN"
            plan_receipt = await workflow.execute_activity(
                PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
                ControlledPrivatePageProposalWriteV1(
                    run_input=run_input,
                    proposal=proposal,
                    proposal_hash=proposal_hash,
                ),
                result_type=ControlledPrivatePageProposalReceiptV1,
                start_to_close_timeout=timedelta(seconds=20),
                retry_policy=_retry(),
            )
            stage = "MATERIALIZE_PAGE"
            page_receipt = await workflow.execute_activity(
                MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
                ControlledPrivatePageMaterializationRequestV1(
                    run_input=run_input,
                    plan_receipt=plan_receipt,
                ),
                result_type=ControlledPrivatePageMaterializationReceiptV1,
                start_to_close_timeout=timedelta(seconds=90),
                retry_policy=_retry(),
            )
            return ControlledPrivatePageContentRunResultV1(
                run_input=run_input,
                plan_receipt=plan_receipt,
                page_receipt=page_receipt,
            )
        except (asyncio.CancelledError, TemporalCancelledError):
            await asyncio.shield(self._fail(run_input, "WORKFLOW_CANCELLED"))
            raise
        except Exception as exc:
            if _is_cancellation_failure(exc):
                await asyncio.shield(self._fail(run_input, "WORKFLOW_CANCELLED"))
                raise
            await self._fail(run_input, stage)
            raise

    @staticmethod
    async def _fail(
        run_input: ControlledPrivatePageContentRunInputV1,
        stage: str,
    ) -> ControlledPrivatePageContentFailureReceiptV1:
        return await workflow.execute_activity(
            FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
            ControlledPrivatePageContentFailureRequestV1(
                run_input=run_input,
                stage=stage,
                error_code=_ERROR_BY_STAGE[stage],
            ),
            result_type=ControlledPrivatePageContentFailureReceiptV1,
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_retry(),
        )


__all__ = ["ControlledPrivatePageContentWorkflowV1"]
