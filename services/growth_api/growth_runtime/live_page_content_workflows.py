"""Pinned one-shot Workflow for a qualified Journey's private landing page."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .live_page_content_agents import (
    live_page_content_specialist_agent_v1,
    materialize_landing_semantic_proposal_v1,
)
from .live_page_content_contracts import (
    ContentResearchInputV1,
    LandingSemanticProposalV1,
    canonical_live_page_content_hash,
)
from .live_page_content_names import (
    FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LIVE_PAGE_CONTENT_WORKFLOW_V1,
    LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
    PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
)
from .live_page_content_runtime_contracts import (
    LandingProposalApplicationReceiptV1,
    LandingProposalWriteV1,
    LivePageContentFailureReceiptV1,
    LivePageContentFailureRequestV1,
    LivePageContentFailureStageV1,
    LivePageContentFinalizeReceiptV1,
    LivePageContentFinalizeRequestV1,
    LivePageContentMaterializationReceiptV1,
    LivePageContentMaterializationRequestV1,
    LivePageContentModelUsageV1,
    LivePageContentRunInputV1,
    LivePageContentRunResultV1,
    canonical_live_page_content_runtime_hash,
)

LIVE_PAGE_CONTENT_NON_RETRYABLE_ACTIVITY_ERRORS_V1 = (
    "LivePageContentInputBoundaryViolated",
    "LivePageContentProposalApplicationBoundaryViolated",
    "LivePageContentMaterializationBoundaryViolated",
    "LivePageContentFinalizationBoundaryViolated",
    "LivePageContentDjangoPortError",
    "LivePageContentFailureFinalizationBoundaryViolated",
)

_FAILURE_CODE_BY_STAGE_V1 = {
    LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT: "LIVE_PAGE_CONTENT_LOAD_FAILED",
    LivePageContentFailureStageV1.CONTENT_MODEL: "LIVE_PAGE_CONTENT_MODEL_FAILED",
    LivePageContentFailureStageV1.PERSIST_PROPOSAL: "LIVE_PAGE_CONTENT_PERSIST_FAILED",
    LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE: (
        "LIVE_PAGE_CONTENT_MATERIALIZATION_FAILED"
    ),
    LivePageContentFailureStageV1.FINALIZE_RUN: "LIVE_PAGE_CONTENT_FINALIZATION_FAILED",
    LivePageContentFailureStageV1.WORKFLOW_DEADLINE: "LIVE_PAGE_CONTENT_DEADLINE_EXCEEDED",
}


def _activity_retry_policy(*, maximum_attempts: int) -> RetryPolicy:
    return RetryPolicy(
        initial_interval=timedelta(milliseconds=200),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=2),
        maximum_attempts=maximum_attempts,
        non_retryable_error_types=list(LIVE_PAGE_CONTENT_NON_RETRYABLE_ACTIVITY_ERRORS_V1),
    )


@workflow.defn(
    name=LIVE_PAGE_CONTENT_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LivePageContentWorkflowV1(PydanticAIWorkflow):
    """Load truth, choose semantics, persist, materialize privately, finalize."""

    __pydantic_ai_agents__ = (live_page_content_specialist_agent_v1,)

    @workflow.run
    async def run(self, run_input: LivePageContentRunInputV1) -> LivePageContentRunResultV1:
        self._failure_stage = LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT
        try:
            self._assert_runtime_boundary(run_input)
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.deadline_seconds,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            await self._record_terminal_failure(
                run_input,
                LivePageContentFailureStageV1.WORKFLOW_DEADLINE,
            )
            raise ApplicationError(
                "LIVE page-content Workflow exceeded its frozen deadline",
                type="LivePageContentRunDeadlineExceeded",
                non_retryable=True,
            ) from exc
        except Exception:
            await self._record_terminal_failure(run_input, self._failure_stage)
            raise

    async def _run_pipeline(
        self,
        run_input: LivePageContentRunInputV1,
    ) -> LivePageContentRunResultV1:
        standard_retry = _activity_retry_policy(maximum_attempts=3)
        self._failure_stage = LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT
        research_input = await workflow.execute_activity(
            LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
            run_input,
            result_type=ContentResearchInputV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=standard_retry,
        )
        self._assert_research_input(run_input, research_input)

        self._failure_stage = LivePageContentFailureStageV1.CONTENT_MODEL
        agent_result = await live_page_content_specialist_agent_v1.run(
            research_input.model_dump_json(),
            usage_limits=UsageLimits(
                request_limit=1,
                tool_calls_limit=0,
                input_tokens_limit=16_384,
                output_tokens_limit=4_096,
                total_tokens_limit=20_480,
            ),
        )
        usage = agent_result.usage
        if usage.requests != 1 or usage.tool_calls != 0:
            raise ApplicationError(
                "ContentSpecialist crossed the one-request/no-tool boundary",
                type="LivePageContentAgentUsageBoundaryViolated",
                non_retryable=True,
            )
        model_usage = LivePageContentModelUsageV1(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.input_tokens + usage.output_tokens,
        )
        try:
            proposal = materialize_landing_semantic_proposal_v1(
                research_input,
                agent_result.output,
            )
        except ValueError as exc:
            raise ApplicationError(
                "ContentSpecialist semantics were outside the frozen input",
                type="LivePageContentAgentSemanticDecisionRejected",
                non_retryable=True,
            ) from exc
        self._assert_proposal(run_input, proposal)

        proposal_hash = canonical_live_page_content_hash(proposal)
        proposal_write = LandingProposalWriteV1(
            run_input=run_input,
            proposal=proposal,
            proposal_hash=proposal_hash,
            model_usage=model_usage,
            idempotency_key=self._idempotency_key(
                "landing-proposal",
                run_input.team_run_id,
                proposal_hash,
            ),
        )
        self._failure_stage = LivePageContentFailureStageV1.PERSIST_PROPOSAL
        application_receipt = await workflow.execute_activity(
            PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
            proposal_write,
            result_type=LandingProposalApplicationReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=standard_retry,
        )
        self._assert_application_receipt(
            run_input,
            proposal,
            proposal_hash,
            application_receipt,
        )

        expires_at = workflow.now() + timedelta(days=run_input.page_validity_days)
        logical_operation_ref = self._logical_operation_ref(
            run_input,
            proposal_hash,
            application_receipt.application_content_hash,
        )
        materialization_request = LivePageContentMaterializationRequestV1(
            run_input=run_input,
            proposal_ref=proposal.proposal_ref,
            proposal_hash=proposal_hash,
            artifact_ref=application_receipt.artifact_ref,
            artifact_content_hash=application_receipt.artifact_content_hash,
            application_ref=application_receipt.application_ref,
            application_content_hash=application_receipt.application_content_hash,
            template_version=run_input.template_version,
            expires_at=expires_at,
            logical_operation_ref=logical_operation_ref,
            action_version=run_input.page_action_version,
            idempotency_key=self._idempotency_key(
                "private-page",
                run_input.team_run_id,
                application_receipt.application_content_hash,
                logical_operation_ref,
            ),
        )
        self._failure_stage = LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE
        materialization_receipt = await workflow.execute_activity(
            MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
            materialization_request,
            result_type=LivePageContentMaterializationReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=90),
            start_to_close_timeout=timedelta(seconds=75),
            # PostgreSQL owns the pre-I/O claim.  A retry can recover a lost
            # committed response, while an ambiguous or begun operation is
            # rejected before another Catalog call.
            retry_policy=_activity_retry_policy(maximum_attempts=3),
        )
        self._assert_materialization_receipt(
            run_input,
            application_receipt,
            materialization_request,
            materialization_receipt,
        )

        result = LivePageContentRunResultV1(
            run_input=run_input,
            application_receipt=application_receipt,
            materialization_receipt=materialization_receipt,
            model_usage=model_usage,
            provider_call_count=materialization_receipt.provider_call_count,
            external_write_count=materialization_receipt.external_write_count,
        )
        result_hash = canonical_live_page_content_runtime_hash(result)
        finalize_request = LivePageContentFinalizeRequestV1(
            result=result,
            result_hash=result_hash,
            idempotency_key=self._idempotency_key(
                "page-content-finalize",
                run_input.team_run_id,
                result_hash,
            ),
        )
        self._failure_stage = LivePageContentFailureStageV1.FINALIZE_RUN
        finalize_receipt = await workflow.execute_activity(
            FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
            finalize_request,
            result_type=LivePageContentFinalizeReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=standard_retry,
        )
        self._assert_finalize_receipt(finalize_request, finalize_receipt)
        return result

    async def _record_terminal_failure(
        self,
        run_input: LivePageContentRunInputV1,
        stage: LivePageContentFailureStageV1,
    ) -> LivePageContentFailureReceiptV1:
        error_code = _FAILURE_CODE_BY_STAGE_V1[stage]
        failure_hash = canonical_live_page_content_runtime_hash(
            {
                "run_input": run_input.model_dump(mode="json"),
                "stage": stage,
                "error_code": error_code,
            }
        )
        request = LivePageContentFailureRequestV1(
            run_input=run_input,
            stage=stage,
            error_code=error_code,
            failure_hash=failure_hash,
            idempotency_key=self._idempotency_key(
                "page-content-failure",
                run_input.team_run_id,
                failure_hash,
            ),
        )
        receipt = await workflow.execute_activity(
            FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
            request,
            result_type=LivePageContentFailureReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=_activity_retry_policy(maximum_attempts=3),
        )
        if (
            receipt.organization_id != run_input.organization_id
            or receipt.team_run_id != run_input.team_run_id
            or receipt.stage != stage
            or receipt.error_code != error_code
            or receipt.failure_hash != failure_hash
            or receipt.status != "FAILED"
            or receipt.provider_call_count > run_input.page_provider_call_limit
            or receipt.external_write_count > 1
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "page-content failure receipt crossed its terminal scope",
                type="LivePageContentFailureFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @staticmethod
    def _assert_runtime_boundary(run_input: LivePageContentRunInputV1) -> None:
        info = workflow.info()
        if (
            run_input.execution_mode != "LIVE"
            or run_input.workflow_id != info.workflow_id
            or run_input.model_request_limit != 1
            or run_input.research_provider_call_limit != 0
            or run_input.page_provider_call_limit != 4
            or run_input.provider_send_limit != 0
            or run_input.customer_side_effect_limit != 0
            or run_input.toolset_version != "no-tools-v1"
        ):
            raise ApplicationError(
                "page-content input crossed the one-model/zero-provider LIVE fence",
                type="LivePageContentRunInputBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_research_input(
        run: LivePageContentRunInputV1,
        research: ContentResearchInputV1,
    ) -> None:
        lineage = research.lineage
        actual_and_frozen = (
            (lineage.organization_id, run.organization_id),
            (lineage.team_run_id, run.team_run_id),
            (lineage.work_item_ref, run.work_item_ref),
            (lineage.mandate_ref, run.mandate_ref),
            (lineage.mandate_content_hash, run.mandate_content_hash),
            (lineage.subject_ref, run.journey_ref),
            (lineage.subject_content_hash, run.journey_content_hash),
            (lineage.prompt_bundle_version, run.prompt_bundle_version),
            (lineage.model_bundle_version, run.model_bundle_version),
            (lineage.toolset_version, run.toolset_version),
            (lineage.policy_bundle_version, run.policy_bundle_version),
            (research.journey_ref, run.journey_ref),
            (research.journey_version, run.journey_version),
            (research.journey_content_hash, run.journey_content_hash),
            (research.qualification_snapshot_ref, run.qualification_snapshot_ref),
            (research.qualification_snapshot_hash, run.qualification_snapshot_hash),
            (research.catalog_product_ref, run.catalog_product_ref),
            (research.product_snapshot_ref, run.product_snapshot_ref),
            (research.product_snapshot_hash, run.product_snapshot_hash),
            (research.promotion_assessment_ref, run.promotion_assessment_ref),
            (research.promotion_assessment_hash, run.promotion_assessment_hash),
        )
        if any(actual != frozen for actual, frozen in actual_and_frozen):
            raise ApplicationError(
                "loaded ContentResearchInput crossed the frozen run scope",
                type="LivePageContentInputBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_proposal(
        run: LivePageContentRunInputV1,
        proposal: LandingSemanticProposalV1,
    ) -> None:
        if (
            proposal.lineage.organization_id != run.organization_id
            or proposal.lineage.team_run_id != run.team_run_id
            or proposal.lineage.work_item_ref != run.work_item_ref
            or proposal.journey_ref != run.journey_ref
            or proposal.journey_version != run.journey_version
            or proposal.journey_content_hash != run.journey_content_hash
            or proposal.product_snapshot_ref != run.product_snapshot_ref
            or proposal.product_snapshot_hash != run.product_snapshot_hash
            or proposal.provider_call_count != 0
            or proposal.provider_send_count != 0
            or proposal.customer_side_effect_count != 0
            or proposal.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "hydrated landing proposal crossed the frozen zero-effect scope",
                type="LivePageContentProposalBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_application_receipt(
        run: LivePageContentRunInputV1,
        proposal: LandingSemanticProposalV1,
        proposal_hash: str,
        receipt: LandingProposalApplicationReceiptV1,
    ) -> None:
        if (
            receipt.organization_id != run.organization_id
            or receipt.team_run_id != run.team_run_id
            or receipt.work_item_ref != run.work_item_ref
            or receipt.journey_ref != run.journey_ref
            or receipt.journey_version != run.journey_version
            or receipt.proposal_ref != proposal.proposal_ref
            or receipt.proposal_hash != proposal_hash
            or receipt.artifact_content_hash != proposal_hash
            or not receipt.proposal_only
            or receipt.domain_write_count != 0
            or receipt.page_publish_count != 0
            or receipt.provider_call_count != 0
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "landing proposal application crossed its immutable zero-send scope",
                type="LivePageContentProposalApplicationBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_materialization_receipt(
        run: LivePageContentRunInputV1,
        application: LandingProposalApplicationReceiptV1,
        request: LivePageContentMaterializationRequestV1,
        receipt: LivePageContentMaterializationReceiptV1,
    ) -> None:
        if (
            receipt.organization_id != run.organization_id
            or receipt.team_run_id != run.team_run_id
            or receipt.journey_ref != run.journey_ref
            or receipt.journey_version != run.journey_version
            or receipt.proposal_hash != application.proposal_hash
            or receipt.application_ref != application.application_ref
            or receipt.application_content_hash != application.application_content_hash
            or receipt.expires_at != request.expires_at
            or not receipt.private_access
            or receipt.public_access
            or receipt.provider_call_count > run.page_provider_call_limit
            or receipt.external_write_count > 1
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "materialized page crossed its private zero-send scope",
                type="LivePageContentMaterializationBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_finalize_receipt(
        request: LivePageContentFinalizeRequestV1,
        receipt: LivePageContentFinalizeReceiptV1,
    ) -> None:
        result = request.result
        if (
            receipt.organization_id != result.run_input.organization_id
            or receipt.team_run_id != result.run_input.team_run_id
            or receipt.result_hash != request.result_hash
            or receipt.provider_call_count != result.provider_call_count
            or receipt.external_write_count != result.external_write_count
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "finalized page-content receipt crossed the immutable zero-send scope",
                type="LivePageContentFinalizationBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _idempotency_key(prefix: str, *parts: str) -> str:
        digest = hashlib.sha256(":".join(parts).encode()).hexdigest()[:32]
        return f"{prefix}:{digest}"

    @staticmethod
    def _logical_operation_ref(
        run: LivePageContentRunInputV1,
        proposal_hash: str,
        application_content_hash: str,
    ) -> str:
        digest = hashlib.sha256(
            (
                f"{run.organization_id}:{run.team_run_id}:{run.journey_ref}:"
                f"{run.journey_version}:{proposal_hash}:{application_content_hash}:"
                f"{run.page_action_version}"
            ).encode()
        ).hexdigest()[:32]
        return f"live-page-content-operation:{digest}"


__all__ = [
    "LIVE_PAGE_CONTENT_NON_RETRYABLE_ACTIVITY_ERRORS_V1",
    "LivePageContentWorkflowV1",
]
