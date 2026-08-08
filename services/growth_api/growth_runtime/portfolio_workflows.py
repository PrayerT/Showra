"""Bounded four-role OFFLINE_REPLAY portfolio TeamRun Workflow."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from pydantic_ai import AgentRunResult, UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .portfolio_agents import (
    PORTFOLIO_OFFLINE_AGENTS,
    growth_lead_agent,
    market_researcher_agent,
    portfolio_strategist_agent,
    risk_reviewer_agent,
)
from .portfolio_contracts import (
    DirectCustomerGate,
    GrowthLeadInputV1,
    MarketResearcherInputV1,
    PortfolioAgentRole,
    PortfolioAgentUsageV1,
    PortfolioArtifactRefV1,
    PortfolioArtifactType,
    PortfolioArtifactWriteV1,
    PortfolioCandidateRefV1,
    PortfolioRunAdmissionV1,
    PortfolioRunDecisionV1,
    PortfolioRunInputV1,
    PortfolioRunResultV1,
    PortfolioSelectionDecision,
    PortfolioStrategistInputV1,
    PortfolioStrategistOutputV1,
    RiskDecision,
    RiskReviewerInputV1,
    canonical_payload_hash,
)
from .portfolio_names import (
    ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
    PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
    PORTFOLIO_OFFLINE_REPLAY_WORKFLOW_V1,
)

PORTFOLIO_PERSISTENCE_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=3,
    non_retryable_error_types=[
        "PortfolioRuntimeAdmissionBoundaryViolated",
        "PortfolioArtifactReceiptBoundaryViolated",
    ],
)


@workflow.defn(
    name=PORTFOLIO_OFFLINE_REPLAY_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class PortfolioOfflineReplayTeamRunWorkflow(PydanticAIWorkflow):
    """Coordinate one bounded portfolio selection without applying it."""

    __pydantic_ai_agents__ = PORTFOLIO_OFFLINE_AGENTS

    def __init__(self) -> None:
        self._artifacts: list[PortfolioArtifactRefV1] = []
        self._execution_order: list[PortfolioAgentRole] = []
        self._usage: list[PortfolioAgentUsageV1] = []

    @workflow.run
    async def run(self, run_input: PortfolioRunInputV1) -> PortfolioRunResultV1:
        self._assert_runtime_boundary(run_input)
        try:
            return await asyncio.wait_for(
                self._run_bounded_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except TimeoutError as exc:
            raise ApplicationError(
                "portfolio TeamRun exceeded its fixed deadline",
                type="PortfolioRunDeadlineExceeded",
                non_retryable=True,
            ) from exc

    async def _run_bounded_pipeline(
        self,
        run_input: PortfolioRunInputV1,
    ) -> PortfolioRunResultV1:
        admission = await workflow.execute_activity(
            ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
            run_input,
            result_type=PortfolioRunAdmissionV1,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=PORTFOLIO_PERSISTENCE_RETRY_POLICY,
        )
        self._assert_admission_scope(run_input, admission)
        if not admission.admitted:
            return self._result(
                run_input,
                PortfolioRunDecisionV1(
                    decision=PortfolioSelectionDecision.BLOCK,
                    reason_codes=admission.reason_codes,
                    requires_application_service=False,
                ),
            )

        strategist_result = await portfolio_strategist_agent.run(
            PortfolioStrategistInputV1(
                work_item_ref=run_input.work_items.portfolio_strategist,
                mandate_ref=run_input.mandate_ref,
                mandate_content_hash=run_input.mandate_content_hash,
                portfolio_snapshot_ref=run_input.portfolio_snapshot_ref,
                portfolio_snapshot_hash=run_input.portfolio_snapshot_hash,
                assessment_set_ref=run_input.assessment_set_ref,
                assessment_set_hash=run_input.assessment_set_hash,
                eligible_candidate_set_ref=run_input.eligible_candidate_set_ref,
                eligible_candidate_set_hash=run_input.eligible_candidate_set_hash,
                eligible_candidates=run_input.eligible_candidates,
                market_brief_ref=run_input.market_brief_ref,
                market_brief_hash=run_input.market_brief_hash,
            ).model_dump_json(),
            usage_limits=self._usage_limits(run_input),
        )
        proposal = strategist_result.output
        proposal_candidates = self._proposal_candidates(run_input, proposal)
        proposal_keys = tuple(item.proposal_key for item in proposal.proposals)
        proposal_ref = await self._persist_agent_result(
            run_input,
            role=PortfolioAgentRole.PORTFOLIO_STRATEGIST,
            artifact_type=PortfolioArtifactType.HYPOTHESIS_PROPOSAL,
            work_item_ref=run_input.work_items.portfolio_strategist,
            result=strategist_result,
            source_artifact_refs=(),
        )

        research_result = await market_researcher_agent.run(
            MarketResearcherInputV1(
                work_item_ref=run_input.work_items.market_researcher,
                proposal_set_ref=proposal.proposal_set_ref,
                proposals=proposal.proposals,
                proposal_artifact_ref=proposal_ref.artifact_ref,
                proposal_content_hash=proposal_ref.content_hash,
                evidence_bundle_ref=run_input.evidence_bundle_ref,
                evidence_bundle_hash=run_input.evidence_bundle_hash,
                market_brief_ref=run_input.market_brief_ref,
                market_brief_hash=run_input.market_brief_hash,
            ).model_dump_json(),
            usage_limits=self._usage_limits(run_input),
        )
        research = research_result.output
        if research.proposal_set_ref != proposal.proposal_set_ref or {
            item.proposal_key for item in research.proposal_reviews
        } != set(proposal_keys):
            raise ApplicationError(
                "MarketResearcher returned a different proposal set",
                type="PortfolioResearchLineageRejected",
                non_retryable=True,
            )
        research_ref = await self._persist_agent_result(
            run_input,
            role=PortfolioAgentRole.MARKET_RESEARCHER,
            artifact_type=PortfolioArtifactType.MARKET_RESEARCH,
            work_item_ref=run_input.work_items.market_researcher,
            result=research_result,
            source_artifact_refs=(proposal_ref.artifact_ref,),
        )
        if research.direct_customer_gate != DirectCustomerGate.PASS:
            decision = (
                PortfolioSelectionDecision.BLOCK
                if research.direct_customer_gate == DirectCustomerGate.FAIL
                else PortfolioSelectionDecision.REVIEW
            )
            return self._result(
                run_input,
                PortfolioRunDecisionV1(
                    decision=decision,
                    reason_codes=(
                        "DIRECT_CUSTOMER_GATE_FAILED"
                        if decision == PortfolioSelectionDecision.BLOCK
                        else "DIRECT_CUSTOMER_GATE_UNKNOWN",
                    ),
                    requires_application_service=False,
                ),
            )

        risk_result = await risk_reviewer_agent.run(
            RiskReviewerInputV1(
                work_item_ref=run_input.work_items.risk_reviewer,
                proposal_set_ref=proposal.proposal_set_ref,
                proposal_keys=proposal_keys,
                proposal_artifact_ref=proposal_ref.artifact_ref,
                proposal_content_hash=proposal_ref.content_hash,
                research_artifact_ref=research_ref.artifact_ref,
                research_content_hash=research_ref.content_hash,
                policy_bundle_ref=run_input.policy_bundle_ref,
                policy_bundle_hash=run_input.policy_bundle_hash,
            ).model_dump_json(),
            usage_limits=self._usage_limits(run_input),
        )
        risk = risk_result.output
        if risk.proposal_set_ref != proposal.proposal_set_ref or {
            item.proposal_key for item in risk.proposal_reviews
        } != set(proposal_keys):
            raise ApplicationError(
                "RiskReviewer returned a different proposal set",
                type="PortfolioRiskLineageRejected",
                non_retryable=True,
            )
        risk_ref = await self._persist_agent_result(
            run_input,
            role=PortfolioAgentRole.RISK_REVIEWER,
            artifact_type=PortfolioArtifactType.RISK_REVIEW,
            work_item_ref=run_input.work_items.risk_reviewer,
            result=risk_result,
            source_artifact_refs=(proposal_ref.artifact_ref, research_ref.artifact_ref),
        )
        if risk.decision != RiskDecision.ALLOW:
            return self._result(
                run_input,
                PortfolioRunDecisionV1(
                    decision=(
                        PortfolioSelectionDecision.BLOCK
                        if risk.decision == RiskDecision.BLOCK
                        else PortfolioSelectionDecision.REVIEW
                    ),
                    reason_codes=risk.reason_codes,
                    requires_application_service=False,
                ),
            )

        lead_result = await growth_lead_agent.run(
            GrowthLeadInputV1(
                work_item_ref=run_input.work_items.growth_lead,
                proposal_set_ref=proposal.proposal_set_ref,
                proposal_keys=proposal_keys,
                proposal_artifact_ref=proposal_ref.artifact_ref,
                proposal_content_hash=proposal_ref.content_hash,
                research_artifact_ref=research_ref.artifact_ref,
                research_content_hash=research_ref.content_hash,
                risk_artifact_ref=risk_ref.artifact_ref,
                risk_content_hash=risk_ref.content_hash,
                eligible_candidate_set_ref=run_input.eligible_candidate_set_ref,
                eligible_candidate_set_hash=run_input.eligible_candidate_set_hash,
            ).model_dump_json(),
            usage_limits=self._usage_limits(run_input),
        )
        lead = lead_result.output
        await self._persist_agent_result(
            run_input,
            role=PortfolioAgentRole.GROWTH_LEAD,
            artifact_type=PortfolioArtifactType.NEXT_ACTION_PROPOSAL,
            work_item_ref=run_input.work_items.growth_lead,
            result=lead_result,
            source_artifact_refs=(
                proposal_ref.artifact_ref,
                research_ref.artifact_ref,
                risk_ref.artifact_ref,
            ),
        )

        if (
            lead.decision != PortfolioSelectionDecision.SELECT
            or lead.selected_proposal_key not in proposal_candidates
        ):
            return self._result(
                run_input,
                PortfolioRunDecisionV1(
                    decision=PortfolioSelectionDecision.BLOCK,
                    reason_codes=("GROWTH_LEAD_SELECTION_REJECTED",),
                    requires_application_service=False,
                ),
            )

        selected_key = lead.selected_proposal_key
        if selected_key is None:
            raise ApplicationError(
                "Growth Lead selection is missing",
                type="PortfolioLeadLineageRejected",
                non_retryable=True,
            )
        candidate = proposal_candidates[selected_key]
        return self._result(
            run_input,
            PortfolioRunDecisionV1(
                decision=PortfolioSelectionDecision.SELECT,
                selected_proposal_key=selected_key,
                selected_product_snapshot_ref=candidate.product_snapshot_ref,
                selected_promotion_assessment_ref=candidate.promotion_assessment_ref,
                selected_proposal_artifact_ref=proposal_ref.artifact_ref,
                reason_codes=lead.reason_codes,
                requires_application_service=True,
            ),
        )

    async def _persist_agent_result(
        self,
        run_input: PortfolioRunInputV1,
        *,
        role: PortfolioAgentRole,
        artifact_type: PortfolioArtifactType,
        work_item_ref: str,
        result: AgentRunResult[Any],
        source_artifact_refs: tuple[str, ...],
    ) -> PortfolioArtifactRefV1:
        output = result.output
        if not isinstance(output, BaseModel):
            raise ApplicationError(
                "portfolio Agent returned a non-structured output",
                type="PortfolioAgentOutputRejected",
                non_retryable=True,
            )
        usage = result.usage
        if usage.requests != 1 or usage.tool_calls != 0:
            raise ApplicationError(
                "portfolio Agent exceeded the one-request/no-tool boundary",
                type="PortfolioAgentUsageBoundaryViolated",
                non_retryable=True,
            )

        payload = output.model_dump(mode="json")
        payload_hash = canonical_payload_hash(payload)
        idempotency_digest = hashlib.sha256(
            f"{run_input.team_run_id}:{role.value}:{payload_hash}".encode()
        ).hexdigest()[:32]
        write = PortfolioArtifactWriteV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            work_item_ref=work_item_ref,
            producer_role=role,
            artifact_type=artifact_type,
            payload_schema_version=payload["schema_version"],
            payload_ref=payload["artifact_payload_ref"],
            payload_content_hash=payload["artifact_payload_hash"],
            structured_output=output,
            source_artifact_refs=source_artifact_refs,
            content_hash=payload_hash,
            idempotency_key=f"portfolio-artifact:{idempotency_digest}",
        )
        artifact_ref = await workflow.execute_activity(
            PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
            write,
            result_type=PortfolioArtifactRefV1,
            schedule_to_close_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=5),
            retry_policy=PORTFOLIO_PERSISTENCE_RETRY_POLICY,
        )
        self._assert_artifact_receipt(write, artifact_ref)
        self._artifacts.append(artifact_ref)
        self._execution_order.append(role)
        self._usage.append(
            PortfolioAgentUsageV1(
                role=role,
                requests=usage.requests,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            )
        )
        if sum(record.input_tokens + record.output_tokens for record in self._usage) > (
            run_input.limits.total_tokens
        ):
            raise ApplicationError(
                "portfolio TeamRun exceeded its aggregate token boundary",
                type="PortfolioRunTokenBoundaryViolated",
                non_retryable=True,
            )
        return artifact_ref

    def _result(
        self,
        run_input: PortfolioRunInputV1,
        decision: PortfolioRunDecisionV1,
    ) -> PortfolioRunResultV1:
        return PortfolioRunResultV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            scenario_id=run_input.scenario_id,
            scenario_version=run_input.scenario_version,
            scenario_content_hash=run_input.scenario_content_hash,
            decision=decision,
            artifact_refs=tuple(self._artifacts),
            agent_execution_order=tuple(self._execution_order),
            usage=tuple(self._usage),
        )

    @staticmethod
    def _proposal_candidates(
        run_input: PortfolioRunInputV1,
        proposal: PortfolioStrategistOutputV1,
    ) -> dict[str, PortfolioCandidateRefV1]:
        candidate_by_pair = {
            (
                candidate.catalog_product_ref,
                candidate.product_snapshot_ref,
                candidate.promotion_assessment_ref,
            ): candidate
            for candidate in run_input.eligible_candidates
        }
        proposals_by_key: dict[str, PortfolioCandidateRefV1] = {}
        for item in proposal.proposals:
            candidate = candidate_by_pair.get(
                (
                    item.catalog_product_ref,
                    item.product_snapshot_ref,
                    item.promotion_assessment_ref,
                )
            )
            if candidate is None:
                raise ApplicationError(
                    "PortfolioStrategist proposed a product outside the eligible set",
                    type="PortfolioStrategistCandidateRejected",
                    non_retryable=True,
                )
            proposals_by_key[item.proposal_key] = candidate
        if len(proposals_by_key) != len(candidate_by_pair) or set(proposals_by_key.values()) != set(
            candidate_by_pair.values()
        ):
            raise ApplicationError(
                "PortfolioStrategist must cover the complete eligible candidate set",
                type="PortfolioStrategistCandidateSetRejected",
                non_retryable=True,
            )
        return proposals_by_key

    @staticmethod
    def _usage_limits(run_input: PortfolioRunInputV1) -> UsageLimits:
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
    def _assert_runtime_boundary(run_input: PortfolioRunInputV1) -> None:
        if (
            run_input.execution_mode != "DRY_RUN"
            or run_input.execution_profile != "OFFLINE_REPLAY"
            or run_input.assessed_product_count != 50
            or run_input.limits.max_work_items != 4
            or run_input.limits.max_agent_turns != 4
            or run_input.limits.max_model_requests != 4
            or run_input.limits.max_tool_calls != 0
            or run_input.limits.max_parallel_agents != 1
        ):
            raise ApplicationError(
                "portfolio TeamRun is outside the Slice 2 OFFLINE_REPLAY boundary",
                type="PortfolioOfflineReplayInputRejected",
                non_retryable=True,
            )

    @staticmethod
    def _assert_admission_scope(
        run_input: PortfolioRunInputV1,
        admission: PortfolioRunAdmissionV1,
    ) -> None:
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_run_id != run_input.team_run_id
            or admission.scenario_id != run_input.scenario_id
            or admission.provider_names
            or admission.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "portfolio admission did not match the TeamRun fence",
                type="PortfolioRuntimeAdmissionBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_artifact_receipt(
        write: PortfolioArtifactWriteV1,
        receipt: PortfolioArtifactRefV1,
    ) -> None:
        if (
            receipt.organization_id != write.organization_id
            or receipt.team_run_id != write.team_run_id
            or receipt.scenario_id != write.scenario_id
            or receipt.producer_role != write.producer_role
            or receipt.artifact_type != write.artifact_type
            or receipt.source_artifact_refs != write.source_artifact_refs
            or receipt.payload_ref != write.payload_ref
            or receipt.payload_content_hash != write.payload_content_hash
            or receipt.content_hash != write.content_hash
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "portfolio artifact receipt did not match its immutable write request",
                type="PortfolioArtifactReceiptBoundaryViolated",
                non_retryable=True,
            )
