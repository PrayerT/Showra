"""Bounded four-role OFFLINE_REPLAY Journey TeamRun Workflow."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any

from pydantic_ai import AgentRunResult, UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .journey_agents import (
    JOURNEY_OFFLINE_AGENTS,
    account_researcher_agent,
    content_specialist_agent,
    engagement_agent,
    experiment_manager_agent,
)
from .journey_contracts import (
    JourneyAgentInputV1,
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactRefV1,
    JourneyArtifactType,
    JourneyArtifactWriteV1,
    JourneyRunAdmissionV1,
    JourneyRunInputV1,
    JourneyRunResultV1,
    JourneyStage,
    JourneyStageReceiptV1,
    JourneyStageRequestV1,
    canonical_payload_hash,
)
from .journey_names import (
    ADMIT_JOURNEY_RUN_ACTIVITY_V1,
    APPLY_JOURNEY_STAGE_ACTIVITY_V1,
    JOURNEY_OFFLINE_REPLAY_WORKFLOW_V1,
    PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
)

JOURNEY_ACTIVITY_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=3,
    non_retryable_error_types=[
        "JourneyRuntimeAdmissionBoundaryViolated",
        "JourneyArtifactReceiptBoundaryViolated",
        "JourneyStageReceiptBoundaryViolated",
    ],
)


@workflow.defn(
    name=JOURNEY_OFFLINE_REPLAY_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class JourneyOfflineReplayTeamRunWorkflow(PydanticAIWorkflow):
    __pydantic_ai_agents__ = JOURNEY_OFFLINE_AGENTS

    def __init__(self) -> None:
        self._artifacts: list[JourneyArtifactRefV1] = []
        self._receipts: list[JourneyStageReceiptV1] = []
        self._execution_order: list[JourneyAgentRole] = []
        self._token_count = 0

    @workflow.run
    async def run(self, run_input: JourneyRunInputV1) -> JourneyRunResultV1:
        self._assert_boundary(run_input)
        try:
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except TimeoutError as exc:
            raise ApplicationError(
                "journey TeamRun exceeded its fixed deadline",
                type="JourneyRunDeadlineExceeded",
                non_retryable=True,
            ) from exc

    async def _run_pipeline(self, run_input: JourneyRunInputV1) -> JourneyRunResultV1:
        admission = await workflow.execute_activity(
            ADMIT_JOURNEY_RUN_ACTIVITY_V1,
            run_input,
            result_type=JourneyRunAdmissionV1,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=JOURNEY_ACTIVITY_RETRY_POLICY,
        )
        if not admission.admitted:
            return self._result(
                run_input,
                accepted=False,
                reason_codes=admission.reason_codes,
            )

        account_artifact = await self._run_agent(
            run_input,
            agent=account_researcher_agent,
            role=JourneyAgentRole.ACCOUNT_RESEARCHER,
            artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
            stage=JourneyStage.DISCOVER_AND_SCREEN,
            work_item_ref=run_input.work_items.account_researcher,
            input_set_ref=run_input.account_batch_ref,
            input_set_hash=run_input.account_batch_hash,
            source_artifacts=(),
        )
        account_receipt = await self._apply_stage(run_input, account_artifact)

        content_artifact = await self._run_agent(
            run_input,
            agent=content_specialist_agent,
            role=JourneyAgentRole.CONTENT_SPECIALIST,
            artifact_type=JourneyArtifactType.CONTENT_PLAN,
            stage=JourneyStage.PREPARE_AND_DELIVER,
            work_item_ref=run_input.work_items.content_specialist,
            input_set_ref=account_receipt.result_set_ref,
            input_set_hash=account_receipt.result_set_hash,
            source_artifacts=(account_artifact,),
        )
        delivery_receipt = await self._apply_stage(run_input, content_artifact)

        experiment_artifact = await self._run_agent(
            run_input,
            agent=experiment_manager_agent,
            role=JourneyAgentRole.EXPERIMENT_MANAGER,
            artifact_type=JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
            stage=JourneyStage.SCHEDULE_FOLLOWUP,
            work_item_ref=run_input.work_items.experiment_manager,
            input_set_ref=delivery_receipt.result_set_ref,
            input_set_hash=delivery_receipt.result_set_hash,
            source_artifacts=(account_artifact, content_artifact),
        )
        await self._apply_stage(run_input, experiment_artifact)

        await workflow.sleep(timedelta(microseconds=run_input.followup_wall_microseconds))

        engagement_artifact = await self._run_agent(
            run_input,
            agent=engagement_agent,
            role=JourneyAgentRole.ENGAGEMENT_AGENT,
            artifact_type=JourneyArtifactType.ENGAGEMENT_PLAN,
            stage=JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
            work_item_ref=run_input.work_items.engagement_agent,
            input_set_ref=self._receipts[-1].result_set_ref,
            input_set_hash=self._receipts[-1].result_set_hash,
            source_artifacts=(account_artifact, content_artifact, experiment_artifact),
        )
        final_receipt = await self._apply_stage(run_input, engagement_artifact)
        accepted = (
            final_receipt.journey_count == run_input.expected_account_count
            and final_receipt.delivery_count == run_input.expected_delivery_count
            and final_receipt.followup_count == 1
            and final_receipt.handoff_count >= 2
            and final_receipt.suppression_count == 1
        )
        return self._result(
            run_input,
            accepted=accepted,
            reason_codes=(
                ("DRY_RUN_JOURNEY_ACCEPTED",)
                if accepted
                else ("DRY_RUN_JOURNEY_THRESHOLDS_NOT_MET",)
            ),
        )

    async def _run_agent(
        self,
        run_input: JourneyRunInputV1,
        *,
        agent,
        role: JourneyAgentRole,
        artifact_type: JourneyArtifactType,
        stage: JourneyStage,
        work_item_ref: str,
        input_set_ref: str,
        input_set_hash: str,
        source_artifacts: tuple[JourneyArtifactRefV1, ...],
    ) -> JourneyArtifactRefV1:
        source_refs = tuple(item.artifact_ref for item in source_artifacts)
        result = await agent.run(
            JourneyAgentInputV1(
                work_item_ref=work_item_ref,
                campaign_ref=run_input.campaign_ref,
                product_snapshot_ref=run_input.product_snapshot_ref,
                input_set_ref=input_set_ref,
                input_set_hash=input_set_hash,
                policy_bundle_ref=run_input.policy_bundle_ref,
                policy_bundle_hash=run_input.policy_bundle_hash,
                source_artifact_refs=source_refs,
            ).model_dump_json(),
            usage_limits=self._usage_limits(run_input),
        )
        proposal = self._validate_agent_result(
            result,
            role=role,
            artifact_type=artifact_type,
            stage=stage,
        )
        if self._token_count > run_input.limits.total_tokens:
            raise ApplicationError(
                "journey TeamRun exceeded its aggregate token boundary",
                type="JourneyRunTokenBoundaryViolated",
                non_retryable=True,
            )
        content_hash = canonical_payload_hash(proposal)
        digest = hashlib.sha256(
            f"{run_input.team_run_id}:{role.value}:{content_hash}".encode()
        ).hexdigest()[:32]
        write = JourneyArtifactWriteV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            work_item_ref=work_item_ref,
            producer_role=role,
            artifact_type=artifact_type,
            structured_output=proposal,
            source_artifact_refs=source_refs,
            content_hash=content_hash,
            idempotency_key=f"journey-artifact:{digest}",
        )
        receipt = await workflow.execute_activity(
            PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
            write,
            result_type=JourneyArtifactRefV1,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=JOURNEY_ACTIVITY_RETRY_POLICY,
        )
        self._artifacts.append(receipt)
        self._execution_order.append(role)
        return receipt

    async def _apply_stage(
        self,
        run_input: JourneyRunInputV1,
        artifact: JourneyArtifactRefV1,
    ) -> JourneyStageReceiptV1:
        stage = {
            JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL: JourneyStage.DISCOVER_AND_SCREEN,
            JourneyArtifactType.CONTENT_PLAN: JourneyStage.PREPARE_AND_DELIVER,
            JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN: JourneyStage.SCHEDULE_FOLLOWUP,
            JourneyArtifactType.ENGAGEMENT_PLAN: JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
        }[artifact.artifact_type]
        digest = hashlib.sha256(
            f"{run_input.team_run_id}:{stage.value}:{artifact.content_hash}".encode()
        ).hexdigest()[:32]
        request = JourneyStageRequestV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            stage=stage,
            artifact_ref=artifact.artifact_ref,
            artifact_content_hash=artifact.content_hash,
            previous_receipt_ref=(self._receipts[-1].receipt_ref if self._receipts else None),
            idempotency_key=f"journey-stage:{digest}",
        )
        receipt = await workflow.execute_activity(
            APPLY_JOURNEY_STAGE_ACTIVITY_V1,
            request,
            result_type=JourneyStageReceiptV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=JOURNEY_ACTIVITY_RETRY_POLICY,
        )
        self._receipts.append(receipt)
        return receipt

    def _validate_agent_result(
        self,
        result: AgentRunResult[Any],
        *,
        role: JourneyAgentRole,
        artifact_type: JourneyArtifactType,
        stage: JourneyStage,
    ) -> JourneyAgentProposalV1:
        proposal = result.output
        usage = result.usage
        if not isinstance(proposal, JourneyAgentProposalV1):
            raise ApplicationError(
                "journey Agent returned a non-structured proposal",
                type="JourneyAgentOutputRejected",
                non_retryable=True,
            )
        if (
            proposal.role is not role
            or proposal.artifact_type is not artifact_type
            or proposal.proposed_action is not stage
            or not proposal.requires_application_service
            or proposal.domain_write_count != 0
            or proposal.provider_send_count != 0
            or proposal.external_side_effect_count != 0
            or usage.requests != 1
            or usage.tool_calls != 0
        ):
            raise ApplicationError(
                "journey Agent crossed its proposal-only boundary",
                type="JourneyAgentBoundaryViolated",
                non_retryable=True,
            )
        self._token_count += usage.input_tokens + usage.output_tokens
        return proposal

    def _result(
        self,
        run_input: JourneyRunInputV1,
        *,
        accepted: bool,
        reason_codes: tuple[str, ...],
    ) -> JourneyRunResultV1:
        final = self._receipts[-1] if self._receipts else None
        return JourneyRunResultV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            artifact_refs=tuple(self._artifacts),
            agent_execution_order=tuple(self._execution_order),
            stage_receipts=tuple(self._receipts),
            journey_count=final.journey_count if final else 0,
            delivery_count=final.delivery_count if final else 0,
            followup_count=final.followup_count if final else 0,
            handoff_count=final.handoff_count if final else 0,
            suppression_count=final.suppression_count if final else 0,
            accepted=accepted,
            reason_codes=reason_codes,
        )

    @staticmethod
    def _usage_limits(run_input: JourneyRunInputV1) -> UsageLimits:
        return UsageLimits(
            request_limit=1,
            tool_calls_limit=0,
            input_tokens_limit=run_input.limits.per_agent_input_tokens,
            output_tokens_limit=run_input.limits.per_agent_output_tokens,
            total_tokens_limit=min(
                run_input.limits.per_agent_input_tokens,
                run_input.limits.per_agent_output_tokens,
            ),
        )

    @staticmethod
    def _assert_boundary(run_input: JourneyRunInputV1) -> None:
        if (
            run_input.execution_mode != "DRY_RUN"
            or run_input.execution_profile != "OFFLINE_REPLAY"
            or run_input.expected_account_count != 8
            or run_input.expected_delivery_count != 6
            or run_input.limits.max_work_items != 4
            or run_input.limits.max_agent_turns != 4
            or run_input.limits.max_model_requests != 4
            or run_input.limits.max_tool_calls != 0
            or run_input.limits.max_parallel_agents != 1
        ):
            raise ApplicationError(
                "journey TeamRun is outside the Slice 3 OFFLINE_REPLAY boundary",
                type="JourneyOfflineReplayInputRejected",
                non_retryable=True,
            )
