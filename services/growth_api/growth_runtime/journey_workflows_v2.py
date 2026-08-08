"""Bounded GrowthProgram Journey TeamRun Workflow (Temporal contract v2)."""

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

from .journey_agents_v2 import (
    PROGRAM_JOURNEY_OFFLINE_AGENTS_V2,
    program_account_researcher_agent,
    program_content_specialist_agent,
    program_engagement_agent,
    program_experiment_manager_agent,
)
from .journey_contracts import (
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyStage,
    canonical_payload_hash,
)
from .journey_contracts_v2 import (
    ProgramJourneyAgentInputV2,
    ProgramJourneyArtifactRefV2,
    ProgramJourneyArtifactWriteV2,
    ProgramJourneyRunAdmissionV2,
    ProgramJourneyRunInputV2,
    ProgramJourneyRunResultV2,
    ProgramJourneyStageReceiptV2,
    ProgramJourneyStageRequestV2,
)
from .journey_names import (
    ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2,
    APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
    PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
    PROGRAM_JOURNEY_OFFLINE_REPLAY_WORKFLOW_V2,
)

PROGRAM_JOURNEY_ACTIVITY_RETRY_POLICY_V2 = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=3,
    non_retryable_error_types=[
        "ProgramJourneyRuntimeAdmissionBoundaryViolated",
        "ProgramJourneyArtifactReceiptBoundaryViolated",
        "ProgramJourneyStageReceiptBoundaryViolated",
    ],
)


@workflow.defn(
    name=PROGRAM_JOURNEY_OFFLINE_REPLAY_WORKFLOW_V2,
    versioning_behavior=VersioningBehavior.PINNED,
)
class ProgramJourneyOfflineReplayTeamRunWorkflow(PydanticAIWorkflow):
    """Run one second-batch Campaign without reinterpreting v1 history."""

    __pydantic_ai_agents__ = PROGRAM_JOURNEY_OFFLINE_AGENTS_V2

    def __init__(self) -> None:
        self._artifacts: list[ProgramJourneyArtifactRefV2] = []
        self._receipts: list[ProgramJourneyStageReceiptV2] = []
        self._execution_order: list[JourneyAgentRole] = []
        self._token_count = 0

    @workflow.run
    async def run(self, run_input: ProgramJourneyRunInputV2) -> ProgramJourneyRunResultV2:
        self._assert_boundary(run_input)
        try:
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except TimeoutError as exc:
            raise ApplicationError(
                "program journey TeamRun exceeded its fixed deadline",
                type="ProgramJourneyRunDeadlineExceeded",
                non_retryable=True,
            ) from exc

    async def _run_pipeline(
        self,
        run_input: ProgramJourneyRunInputV2,
    ) -> ProgramJourneyRunResultV2:
        admission = await workflow.execute_activity(
            ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2,
            run_input,
            result_type=ProgramJourneyRunAdmissionV2,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=PROGRAM_JOURNEY_ACTIVITY_RETRY_POLICY_V2,
        )
        if not admission.admitted:
            return self._result(
                run_input,
                accepted=False,
                reason_codes=admission.reason_codes,
            )

        account_artifact = await self._run_agent(
            run_input,
            agent=program_account_researcher_agent,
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
            agent=program_content_specialist_agent,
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
            agent=program_experiment_manager_agent,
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
            agent=program_engagement_agent,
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
                ("DRY_RUN_PROGRAM_JOURNEY_ACCEPTED",)
                if accepted
                else ("DRY_RUN_PROGRAM_JOURNEY_THRESHOLDS_NOT_MET",)
            ),
        )

    async def _run_agent(
        self,
        run_input: ProgramJourneyRunInputV2,
        *,
        agent,
        role: JourneyAgentRole,
        artifact_type: JourneyArtifactType,
        stage: JourneyStage,
        work_item_ref: str,
        input_set_ref: str,
        input_set_hash: str,
        source_artifacts: tuple[ProgramJourneyArtifactRefV2, ...],
    ) -> ProgramJourneyArtifactRefV2:
        source_refs = tuple(item.artifact_ref for item in source_artifacts)
        result = await agent.run(
            ProgramJourneyAgentInputV2(
                work_item_ref=work_item_ref,
                campaign_ref=run_input.campaign_ref,
                parent_kind=run_input.parent_kind,
                parent_ref=run_input.parent_ref,
                parent_fingerprint=run_input.parent_fingerprint,
                campaign_fingerprint=run_input.campaign_fingerprint,
                product_snapshot_ref=run_input.product_snapshot_ref,
                program_memory_ref=run_input.program_memory_ref,
                program_memory_content_hash=run_input.program_memory_content_hash,
                program_memory_version=run_input.program_memory_version,
                program_memory_expires_at=run_input.program_memory_expires_at,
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
                "program journey TeamRun exceeded its aggregate token boundary",
                type="ProgramJourneyRunTokenBoundaryViolated",
                non_retryable=True,
            )
        content_hash = canonical_payload_hash(proposal)
        digest = hashlib.sha256(
            (
                f"{run_input.team_run_id}:{run_input.parent_fingerprint}:"
                f"{run_input.campaign_fingerprint}:{role.value}:{content_hash}"
            ).encode()
        ).hexdigest()[:32]
        write = ProgramJourneyArtifactWriteV2(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            parent_kind=run_input.parent_kind,
            parent_ref=run_input.parent_ref,
            parent_fingerprint=run_input.parent_fingerprint,
            campaign_fingerprint=run_input.campaign_fingerprint,
            work_item_ref=work_item_ref,
            producer_role=role,
            artifact_type=artifact_type,
            structured_output=proposal,
            source_artifact_refs=source_refs,
            content_hash=content_hash,
            idempotency_key=f"program-journey-artifact:{digest}",
        )
        receipt = await workflow.execute_activity(
            PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
            write,
            result_type=ProgramJourneyArtifactRefV2,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=PROGRAM_JOURNEY_ACTIVITY_RETRY_POLICY_V2,
        )
        self._artifacts.append(receipt)
        self._execution_order.append(role)
        return receipt

    async def _apply_stage(
        self,
        run_input: ProgramJourneyRunInputV2,
        artifact: ProgramJourneyArtifactRefV2,
    ) -> ProgramJourneyStageReceiptV2:
        stage = {
            JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL: JourneyStage.DISCOVER_AND_SCREEN,
            JourneyArtifactType.CONTENT_PLAN: JourneyStage.PREPARE_AND_DELIVER,
            JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN: JourneyStage.SCHEDULE_FOLLOWUP,
            JourneyArtifactType.ENGAGEMENT_PLAN: JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
        }[artifact.artifact_type]
        digest = hashlib.sha256(
            (
                f"{run_input.team_run_id}:{run_input.parent_fingerprint}:"
                f"{run_input.campaign_fingerprint}:{stage.value}:{artifact.content_hash}"
            ).encode()
        ).hexdigest()[:32]
        request = ProgramJourneyStageRequestV2(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            parent_kind=run_input.parent_kind,
            parent_ref=run_input.parent_ref,
            parent_fingerprint=run_input.parent_fingerprint,
            campaign_fingerprint=run_input.campaign_fingerprint,
            stage=stage,
            artifact_ref=artifact.artifact_ref,
            artifact_content_hash=artifact.content_hash,
            previous_receipt_ref=(self._receipts[-1].receipt_ref if self._receipts else None),
            idempotency_key=f"program-journey-stage:{digest}",
        )
        receipt = await workflow.execute_activity(
            APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
            request,
            result_type=ProgramJourneyStageReceiptV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=PROGRAM_JOURNEY_ACTIVITY_RETRY_POLICY_V2,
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
                "program journey Agent returned a non-structured proposal",
                type="ProgramJourneyAgentOutputRejected",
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
                "program journey Agent crossed its proposal-only boundary",
                type="ProgramJourneyAgentBoundaryViolated",
                non_retryable=True,
            )
        self._token_count += usage.input_tokens + usage.output_tokens
        return proposal

    def _result(
        self,
        run_input: ProgramJourneyRunInputV2,
        *,
        accepted: bool,
        reason_codes: tuple[str, ...],
    ) -> ProgramJourneyRunResultV2:
        final = self._receipts[-1] if self._receipts else None
        return ProgramJourneyRunResultV2(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            parent_kind=run_input.parent_kind,
            parent_ref=run_input.parent_ref,
            parent_fingerprint=run_input.parent_fingerprint,
            campaign_fingerprint=run_input.campaign_fingerprint,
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
    def _usage_limits(run_input: ProgramJourneyRunInputV2) -> UsageLimits:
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
    def _assert_boundary(run_input: ProgramJourneyRunInputV2) -> None:
        if (
            run_input.execution_mode != "DRY_RUN"
            or run_input.execution_profile != "OFFLINE_REPLAY"
            or run_input.parent_kind != "GROWTH_PROGRAM"
            or run_input.expected_account_count != 8
            or run_input.expected_delivery_count != 6
            or run_input.limits.max_work_items != 4
            or run_input.limits.max_agent_turns != 4
            or run_input.limits.max_model_requests != 4
            or run_input.limits.max_tool_calls != 0
            or run_input.limits.max_parallel_agents != 1
        ):
            raise ApplicationError(
                "program journey TeamRun is outside the Slice 4 OFFLINE_REPLAY boundary",
                type="ProgramJourneyOfflineReplayInputRejected",
                non_retryable=True,
            )
