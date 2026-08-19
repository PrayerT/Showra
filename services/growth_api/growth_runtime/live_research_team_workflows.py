"""Replay-safe coordinator for one integrated nine-role LIVE research TeamRun."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError
from temporalio.exceptions import CancelledError as TemporalCancelledError
from temporalio.workflow import ChildWorkflowCancellationType, ParentClosePolicy

# V1 has frozen histories and does not need the PydanticAI plugin.  Passing the
# Agent imports through keeps that lane sandbox-safe, while WorkflowV2 below
# explicitly registers the durable Agents when its own plugin is installed.
with workflow.unsafe.imports_passed_through():
    from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
    from pydantic_ai.usage import UsageLimits

    from .live_research_agent_contracts import (
        AccountDiscoveryQueryPlanV2,
        AccountResearchSemanticDecisionV2,
        GrowthLeadSelectionV2,
        LiveHypothesisProposalV2,
        MarketResearchReviewV2,
        MarketResearchSemanticDecisionV2,
        QueryPlanRiskReviewV2,
        QueryPlanRiskSemanticDecisionV2,
        RoundStrategyProposalV2,
        RoundStrategySemanticDecisionV2,
        canonical_live_research_agent_hash,
    )
    from .live_research_discovery_round_contracts import (
        LiveResearchDiscoveryRoundBatchReceiptV2,
        LiveResearchDiscoveryRoundSourceVerifierClaimV2,
        LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    )
    from .live_research_initial_round_contracts import (
        LiveResearchInitialRoundBatchLoadRequestV2,
        LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
    )
    from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2
    from .live_research_team_agents import (
        LIVE_RESEARCH_PROPOSAL_AGENTS_V2,
        LiveResearchAgentArtifactRefV2,
        LiveResearchAgentExecutionInputV2,
        LiveResearchAgentInputLoadRequestV2,
        LiveResearchAgentProposalWriteV2,
        LiveResearchAgentStageApplicationV2,
        LiveResearchAgentStageApplyRequestV2,
        LiveResearchProposalV2,
        LiveResearchSearchStageReceiptV2,
        LiveResearchSearchStageRequestV2,
        live_account_researcher_agent_v2,
        live_experiment_manager_agent_v2,
        live_growth_lead_agent_v2,
        live_market_researcher_agent_v2,
        live_portfolio_strategist_agent_v2,
        live_query_plan_risk_reviewer_agent_v2,
        materialize_account_discovery_query_plan_v2,
        materialize_market_research_review_v2,
        materialize_query_plan_risk_review_v2,
        materialize_round_strategy_proposal_v2,
    )
    from .source_verifier_contracts import SourceVerifierRunResultV3
    from .source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3
from .live_research_discovery_round_names import (
    live_research_initial_source_verifier_child_workflow_id_v2,
)
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchBusinessDecisionV1,
    LiveResearchExactPreparationCompletionRequestV3,
    LiveResearchExecutionLaneReceiptV3,
    LiveResearchExecutionLaneRequestV3,
    LiveResearchExecutionLaneV3,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionRequestV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleExecutionRequestV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTerminalReceiptV2,
    LiveResearchTeamTerminalRequestV2,
    LiveResearchTeamTerminalStatusV2,
    LiveResearchTeamTimelineV1,
)
from .live_research_team_names import (
    ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
    CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3,
    EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1,
    EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    LIVE_RESEARCH_TEAM_WORKFLOW_V1,
    LIVE_RESEARCH_TEAM_WORKFLOW_V2,
    LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
    LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
    PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
    RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
)
from .source_verifier_names import SOURCE_VERIFIER_TASK_QUEUE_V3

LIVE_RESEARCH_TEAM_NON_RETRYABLE_ACTIVITY_ERRORS_V1 = (
    "LiveResearchTeamAdmissionBoundaryViolated",
    "LiveResearchRoleExecutionReceiptBoundaryViolated",
    "LiveResearchRoleDispositionReceiptBoundaryViolated",
    "LiveResearchTeamFinalizationBoundaryViolated",
    "LiveResearchAgentInputBoundaryViolated",
    "LiveResearchAgentProposalReceiptBoundaryViolated",
    "LiveResearchAgentStageApplicationBoundaryViolated",
    "LiveResearchSearchStageBoundaryViolated",
    "LiveResearchInitialRoundBatchBoundaryViolated",
    "LiveResearchInitialRoundSourceVerifierClaimBoundaryViolated",
    "LiveResearchInitialRoundSourceVerifierTerminalBoundaryViolated",
    "LiveResearchInitialRoundSourceVerifierSummaryBoundaryViolated",
    "LiveResearchExecutionLaneBoundaryViolated",
    "LiveResearchExactPreparationCompletionBoundaryViolated",
)

# This Activity owns public network I/O.  Its PostgreSQL pre-I/O claim makes a
# lost post-I/O result fail closed, so Temporal must never redeliver it as a
# generic persistence retry.
LIVE_RESEARCH_SEARCH_ACTIVITY_RETRY_POLICY_V2 = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=1.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=1,
)

LIVE_RESEARCH_TYPED_PROPOSAL_ROLES_V2 = (
    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
    LiveResearchTeamRoleV1.MARKET_RESEARCHER,
    LiveResearchTeamRoleV1.GROWTH_LEAD,
    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
    LiveResearchTeamRoleV1.RISK_REVIEWER,
    LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
)


def _is_cancellation_failure(error: BaseException) -> bool:
    """Recognize Temporal cancellation even when an ActivityError wraps it."""

    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (asyncio.CancelledError, TemporalCancelledError)):
            return True
        current = current.__cause__ or current.__context__
    return False


# Agent collaboration is an allowlisted Artifact handoff, never a shared chat
# transcript. SourceVerifier intentionally receives no upstream Agent
# Artifact; its production port may load only independently fetched evidence
# within the admitted TeamRun/candidate scope.
LIVE_RESEARCH_TEAM_HANDOFF_POLICY_V1 = {
    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: (),
    LiveResearchTeamRoleV1.MARKET_RESEARCHER: (LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,),
    LiveResearchTeamRoleV1.GROWTH_LEAD: (
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
    ),
    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: (LiveResearchTeamRoleV1.GROWTH_LEAD,),
    LiveResearchTeamRoleV1.RISK_REVIEWER: (LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,),
    LiveResearchTeamRoleV1.SOURCE_VERIFIER: (),
    LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: (
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        LiveResearchTeamRoleV1.SOURCE_VERIFIER,
    ),
    LiveResearchTeamRoleV1.CONTENT_SPECIALIST: (
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        LiveResearchTeamRoleV1.SOURCE_VERIFIER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
    ),
    LiveResearchTeamRoleV1.ENGAGEMENT_AGENT: (
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
        LiveResearchTeamRoleV1.CONTENT_SPECIALIST,
    ),
}


class _LiveResearchTeamRunWorkflowBase:
    """Shared implementation; registered V1 and V2 classes freeze their own lane."""

    typed_proposal_agents_enabled = False
    terminalization_enabled = False

    async def _run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunResultV1:
        self._assert_runtime_boundary(run_input)
        try:
            return await asyncio.wait_for(
                self._run_pipeline(run_input),
                timeout=run_input.limits.deadline_seconds,
            )
        except (asyncio.CancelledError, TemporalCancelledError):
            if self.terminalization_enabled:
                await asyncio.shield(
                    self._terminalize_failure(
                        run_input,
                        requested_status=LiveResearchTeamTerminalStatusV2.CANCELLED,
                        error_code="LIVE_RESEARCH_TEAM_WORKFLOW_CANCELLED",
                    )
                )
            raise
        except TimeoutError as exc:
            if self.terminalization_enabled:
                await self._terminalize_failure(
                    run_input,
                    requested_status=LiveResearchTeamTerminalStatusV2.TIMED_OUT,
                    error_code="LIVE_RESEARCH_TEAM_DEADLINE_EXCEEDED",
                )
            raise ApplicationError(
                "integrated LIVE research TeamRun exceeded its fixed deadline",
                type="LiveResearchTeamRunDeadlineExceeded",
                non_retryable=True,
            ) from exc
        except Exception as exc:
            if self.terminalization_enabled:
                if _is_cancellation_failure(exc):
                    await asyncio.shield(
                        self._terminalize_failure(
                            run_input,
                            requested_status=LiveResearchTeamTerminalStatusV2.CANCELLED,
                            error_code="LIVE_RESEARCH_TEAM_WORKFLOW_CANCELLED",
                        )
                    )
                else:
                    await self._terminalize_failure(
                        run_input,
                        requested_status=LiveResearchTeamTerminalStatusV2.FAILED,
                        error_code="LIVE_RESEARCH_TEAM_WORKFLOW_FAILED",
                    )
            raise

    async def _run_pipeline(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunResultV1:
        persistence_retry = RetryPolicy(
            initial_interval=timedelta(milliseconds=100),
            backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=1),
            maximum_attempts=run_input.limits.persistence_activity_attempts,
            non_retryable_error_types=list(LIVE_RESEARCH_TEAM_NON_RETRYABLE_ACTIVITY_ERRORS_V1),
        )
        role_retry = RetryPolicy(
            initial_interval=timedelta(milliseconds=100),
            backoff_coefficient=1.0,
            maximum_interval=timedelta(milliseconds=100),
            maximum_attempts=run_input.limits.role_activity_attempts,
            non_retryable_error_types=list(LIVE_RESEARCH_TEAM_NON_RETRYABLE_ACTIVITY_ERRORS_V1),
        )
        admission = await workflow.execute_activity(
            ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
            run_input,
            result_type=LiveResearchTeamRunAdmissionV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        self._assert_admission_scope(run_input, admission)
        execution_lane: LiveResearchExecutionLaneReceiptV3 | None = None
        if self.typed_proposal_agents_enabled and workflow.patched(
            "live-research-exact-preparation-only-lane-v3"
        ):
            execution_lane = await workflow.execute_activity(
                RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
                LiveResearchExecutionLaneRequestV3(
                    run_input=run_input,
                    idempotency_key=self._execution_lane_idempotency_key(run_input),
                ),
                result_type=LiveResearchExecutionLaneReceiptV3,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=persistence_retry,
            )

        admitted_run_count = sum(
            directive.disposition == LiveResearchRoleDispositionV1.RUN
            for directive in admission.role_directives
        )
        if admitted_run_count > run_input.limits.max_model_requests:
            raise ApplicationError(
                "admission exceeds the TeamRun model-request limit",
                type="LiveResearchTeamAdmissionLimitViolated",
                non_retryable=True,
            )

        entries: list[LiveResearchRoleTimelineEntryV1] = []
        research_provider_call_count = 0
        query_plan: AccountDiscoveryQueryPlanV2 | None = None
        query_plan_artifact: LiveResearchAgentArtifactRefV2 | None = None
        search_stage_receipt: LiveResearchSearchStageReceiptV2 | None = None
        downstream_gate: (
            tuple[
                LiveResearchBusinessDecisionV1,
                LiveResearchTeamRoleV1,
            ]
            | None
        ) = None
        for role_ordinal, directive in enumerate(admission.role_directives, start=1):
            effective_directive = directive
            if (
                self.typed_proposal_agents_enabled
                and directive.disposition == LiveResearchRoleDispositionV1.RUN
                and downstream_gate is not None
            ):
                effective_directive = self._downstream_gate_directive(
                    directive,
                    gate_decision=downstream_gate[0],
                    gate_role=downstream_gate[1],
                )
            elif (
                self.typed_proposal_agents_enabled
                and directive.disposition == LiveResearchRoleDispositionV1.RUN
                and directive.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                and run_input.official_research_cycle_authority is None
                and not self._source_verifier_bridge_candidate_ready(search_stage_receipt)
            ) or (
                self.typed_proposal_agents_enabled
                and directive.disposition == LiveResearchRoleDispositionV1.RUN
                and directive.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                and run_input.official_research_cycle_authority is not None
                and (search_stage_receipt is None or not search_stage_receipt.admitted)
            ):
                effective_directive = self._deferred_source_verifier_directive(
                    directive,
                    search_stage_receipt=search_stage_receipt,
                )
            elif (
                self.typed_proposal_agents_enabled
                and directive.disposition == LiveResearchRoleDispositionV1.RUN
                and directive.role == LiveResearchTeamRoleV1.EXPERIMENT_MANAGER
                and search_stage_receipt is None
            ):
                effective_directive = LiveResearchRoleDirectiveV1(
                    role=directive.role,
                    work_item_ref=directive.work_item_ref,
                    disposition=LiveResearchRoleDispositionV1.DEFER,
                    reason_codes=("EXPERIMENT_MANAGER_WAITING_FOR_SEARCH_STAGE_RECEIPT",),
                    wake_event_type="SEARCH_STAGE_RECEIPT_RECORDED",
                )
            idempotency_key = self._role_idempotency_key(
                run_input,
                role_ordinal=role_ordinal,
                action=effective_directive.disposition.value.lower(),
            )
            if effective_directive.disposition == LiveResearchRoleDispositionV1.RUN:
                source_role_handled = False
                if (
                    effective_directive.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                    and self.typed_proposal_agents_enabled
                ):
                    assert search_stage_receipt is not None
                    # A whole-web Doubao Search produces UNVERIFIED candidates but no
                    # CNInfo evidence index; it must take the bridge path, which
                    # defers until the CNInfo refetch materializes that index.  Only
                    # a genuine CNInfo official Search (which already carries the
                    # evidence index and an official execution admission) uses the
                    # closed initial-round batch path.
                    if (
                        run_input.official_research_cycle_authority is not None
                        and search_stage_receipt.official_execution_admission_ref is not None
                    ):
                        entry = await self._run_initial_round_source_verifiers(
                            run_input=run_input,
                            directive=effective_directive,
                            role_ordinal=role_ordinal,
                            search_stage_receipt=search_stage_receipt,
                            persistence_retry=persistence_retry,
                            idempotency_key=idempotency_key,
                        )
                    else:
                        entry = await self._run_source_verifier_role(
                            run_input=run_input,
                            directive=effective_directive,
                            role_ordinal=role_ordinal,
                            search_stage_receipt=search_stage_receipt,
                            persistence_retry=persistence_retry,
                            idempotency_key=idempotency_key,
                        )
                    source_role_handled = True
                elif (
                    effective_directive.role in LIVE_RESEARCH_TYPED_PROPOSAL_ROLES_V2
                    and self.typed_proposal_agents_enabled
                ):
                    predecessor_artifact_refs, predecessor_application_refs = (
                        self._allowed_predecessor_refs(
                            role=effective_directive.role,
                            entries=tuple(entries),
                        )
                    )
                    entry, proposal, artifact = await self._run_typed_proposal_agent(
                        run_input=run_input,
                        directive=effective_directive,
                        role_ordinal=role_ordinal,
                        predecessor_artifact_refs=predecessor_artifact_refs,
                        predecessor_application_refs=predecessor_application_refs,
                        search_stage_receipt=search_stage_receipt,
                        idempotency_key=idempotency_key,
                        persistence_retry=persistence_retry,
                    )
                    if isinstance(proposal, AccountDiscoveryQueryPlanV2):
                        query_plan = proposal
                        query_plan_artifact = artifact
                    elif (
                        isinstance(proposal, QueryPlanRiskReviewV2)
                        and proposal.decision.value == "ALLOW"
                    ):
                        if query_plan is None or query_plan_artifact is None:
                            raise ApplicationError(
                                "RiskReviewer ran before an immutable QueryPlan Artifact",
                                type="LiveResearchAgentHandoffBoundaryViolated",
                                non_retryable=True,
                            )
                        search_stage_receipt = await self._run_search_stage(
                            run_input=run_input,
                            query_plan=query_plan,
                            query_plan_artifact=query_plan_artifact,
                            risk_review=proposal,
                            risk_artifact=artifact,
                            idempotency_key=f"{idempotency_key}:search-stage",
                        )
                        entry = entry.model_copy(
                            update={
                                "research_provider_call_count": (
                                    search_stage_receipt.research_provider_call_count
                                )
                            }
                        )
                        if (
                            execution_lane is not None
                            and execution_lane.execution_lane
                            is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
                        ):
                            return await self._complete_exact_preparation_only(
                                run_input=run_input,
                                lane=execution_lane,
                                search_stage_receipt=search_stage_receipt,
                                completed_prefix=(*entries, entry),
                                persistence_retry=persistence_retry,
                            )
                else:
                    predecessor_artifact_refs, predecessor_application_refs = (
                        self._allowed_predecessor_refs(
                            role=effective_directive.role,
                            entries=tuple(entries),
                        )
                    )
                    entry = await workflow.execute_activity(
                        EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1,
                        LiveResearchRoleExecutionRequestV1(
                            organization_id=run_input.organization_id,
                            team_run_id=run_input.team_run_id,
                            role=effective_directive.role,
                            work_item_ref=effective_directive.work_item_ref,
                            role_ordinal=role_ordinal,
                            subject_ref=run_input.subject_ref,
                            subject_content_hash=run_input.subject_content_hash,
                            predecessor_artifact_refs=predecessor_artifact_refs,
                            predecessor_application_refs=predecessor_application_refs,
                            idempotency_key=idempotency_key,
                        ),
                        result_type=LiveResearchRoleTimelineEntryV1,
                        schedule_to_close_timeout=timedelta(minutes=10),
                        start_to_close_timeout=timedelta(minutes=5),
                        retry_policy=role_retry,
                    )
                if source_role_handled and entry.disposition != LiveResearchRoleDispositionV1.RUN:
                    pass
                else:
                    self._assert_execution_entry(effective_directive, role_ordinal, entry)
                    assert entry.artifact_ref is not None
                    assert entry.application_ref is not None
            else:
                entry = await workflow.execute_activity(
                    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
                    LiveResearchRoleDispositionRequestV1(
                        organization_id=run_input.organization_id,
                        team_run_id=run_input.team_run_id,
                        role=effective_directive.role,
                        work_item_ref=effective_directive.work_item_ref,
                        role_ordinal=role_ordinal,
                        disposition=effective_directive.disposition,
                        reason_codes=effective_directive.reason_codes,
                        wake_event_type=effective_directive.wake_event_type,
                        idempotency_key=idempotency_key,
                    ),
                    result_type=LiveResearchRoleTimelineEntryV1,
                    schedule_to_close_timeout=timedelta(seconds=30),
                    start_to_close_timeout=timedelta(seconds=15),
                    retry_policy=persistence_retry,
                )
                self._assert_disposition_entry(effective_directive, role_ordinal, entry)
            entries.append(entry)
            if sum(item.model_request_count for item in entries) > (
                run_input.limits.max_model_requests
                - 1
                + run_input.limits.max_source_verifier_model_requests
            ):
                raise ApplicationError(
                    "TeamRun exceeded its aggregate proposal/verifier model budget",
                    type="LiveResearchTeamModelLimitViolated",
                    non_retryable=True,
                )
            if (
                self.typed_proposal_agents_enabled
                and entry.disposition == LiveResearchRoleDispositionV1.RUN
                and entry.role
                in {
                    LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                    LiveResearchTeamRoleV1.GROWTH_LEAD,
                    LiveResearchTeamRoleV1.RISK_REVIEWER,
                }
                and entry.business_decision
                in {
                    LiveResearchBusinessDecisionV1.REVIEW,
                    LiveResearchBusinessDecisionV1.BLOCK,
                }
            ):
                downstream_gate = (entry.business_decision, entry.role)
            research_provider_call_count += entry.research_provider_call_count
            if research_provider_call_count > run_input.limits.max_research_provider_calls:
                raise ApplicationError(
                    "role receipts exceed the TeamRun research-provider limit",
                    type="LiveResearchTeamProviderLimitViolated",
                    non_retryable=True,
                )

        timeline = LiveResearchTeamTimelineV1(
            entries=tuple(entries),
            model_request_count=sum(entry.model_request_count for entry in entries),
            research_provider_call_count=research_provider_call_count,
        )
        outcome = self._outcome(
            timeline,
            search_stage_receipt=search_stage_receipt,
        )
        source_verifier_entry = next(
            (entry for entry in entries if entry.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER),
            None,
        )
        buyer_evidence_proposal_scope_unconfirmed = (
            self.typed_proposal_agents_enabled
            and outcome == LiveResearchTeamOutcomeV1.NOOP
            and search_stage_receipt is not None
            and search_stage_receipt.admitted
            and search_stage_receipt.selected_target_rank is not None
            and bool(search_stage_receipt.evidence_index_preparation_refs)
            and source_verifier_entry is not None
            and source_verifier_entry.disposition == LiveResearchRoleDispositionV1.RUN
            and source_verifier_entry.artifact_ref is not None
            and source_verifier_entry.application_ref is not None
        )
        no_buyer_evidence = (
            self.typed_proposal_agents_enabled
            and outcome == LiveResearchTeamOutcomeV1.NOOP
            and not buyer_evidence_proposal_scope_unconfirmed
            and any(entry.disposition == LiveResearchRoleDispositionV1.RUN for entry in entries)
        )
        result = LiveResearchTeamRunResultV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            admission=admission,
            timeline=timeline,
            outcome=outcome,
            reason_codes=(
                "INTEGRATED_TEAM_TIMELINE_PROGRESSED"
                if outcome == LiveResearchTeamOutcomeV1.PROGRESSED
                else "INTEGRATED_TEAM_TIMELINE_BLOCKED"
                if outcome == LiveResearchTeamOutcomeV1.BLOCKED
                else "BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED"
                if buyer_evidence_proposal_scope_unconfirmed
                else "INTEGRATED_TEAM_TIMELINE_NO_BUYER_EVIDENCE"
                if no_buyer_evidence
                else "INTEGRATED_TEAM_TIMELINE_NOOP",
            ),
        )
        receipt = await workflow.execute_activity(
            FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
            result,
            result_type=LiveResearchTeamRunResultV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        if receipt != result:
            raise ApplicationError(
                "finalization returned a different immutable TeamRun result",
                type="LiveResearchTeamFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    async def _run_typed_proposal_agent(
        self,
        *,
        run_input: LiveResearchTeamRunInputV1,
        directive: LiveResearchRoleDirectiveV1,
        role_ordinal: int,
        predecessor_artifact_refs: tuple[str, ...],
        predecessor_application_refs: tuple[str, ...],
        search_stage_receipt: LiveResearchSearchStageReceiptV2 | None,
        idempotency_key: str,
        persistence_retry: RetryPolicy,
    ) -> tuple[
        LiveResearchRoleTimelineEntryV1,
        LiveResearchProposalV2,
        LiveResearchAgentArtifactRefV2,
    ]:
        execution_input = await workflow.execute_activity(
            LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
            LiveResearchAgentInputLoadRequestV2(
                organization_id=run_input.organization_id,
                team_id=run_input.team_id,
                runtime_binding_id=run_input.runtime_binding_id,
                team_run_id=run_input.team_run_id,
                activation_epoch=run_input.activation_epoch,
                binding_generation=run_input.binding_generation,
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                role_ordinal=role_ordinal,
                mandate_ref=run_input.mandate_ref,
                mandate_version=run_input.mandate_version,
                mandate_content_hash=run_input.mandate_content_hash,
                subject_ref=run_input.subject_ref,
                subject_content_hash=run_input.subject_content_hash,
                predecessor_artifact_refs=predecessor_artifact_refs,
                predecessor_application_refs=predecessor_application_refs,
                search_stage_receipt_ref=(
                    search_stage_receipt.search_stage_receipt_ref
                    if search_stage_receipt is not None
                    else None
                ),
                search_run_refs=(
                    search_stage_receipt.search_run_refs if search_stage_receipt is not None else ()
                ),
                candidate_observation_refs=(
                    search_stage_receipt.candidate_observation_refs
                    if search_stage_receipt is not None
                    else ()
                ),
                source_locator_refs=(
                    search_stage_receipt.source_locator_refs
                    if search_stage_receipt is not None
                    else ()
                ),
                evidence_index_preparation_refs=(
                    search_stage_receipt.evidence_index_preparation_refs
                    if search_stage_receipt is not None
                    else ()
                ),
                idempotency_key=f"{idempotency_key}:load-input",
            ),
            result_type=LiveResearchAgentExecutionInputV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        agent, prompt = self._agent_and_prompt(execution_input)
        whole_web_account_researcher = (
            execution_input.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER
            and execution_input.account_researcher_input is not None
            and execution_input.account_researcher_input.query_intent_codes
            == ("WHOLE_WEB_BUYER_DISCOVERY",)
        )
        usage_limits = (
            UsageLimits(request_limit=2, tool_calls_limit=1)
            if whole_web_account_researcher
            else UsageLimits(request_limit=1, tool_calls_limit=0)
        )
        # The semantic strategy choice is a model-owned confirmation of a lane
        # that the frozen input already determines.  A single wrong choice is a
        # transient model misread, not a policy escape (the QueryPlan is always
        # hydrated from the frozen input below), so give the model a bounded
        # number of attempts before failing closed.
        proposal: LiveResearchProposalV2 | None = None
        for semantic_attempt in range(3):
            agent_result = await agent.run(
                prompt,
                usage_limits=usage_limits,
            )
            expected_requests = 2 if whole_web_account_researcher else 1
            expected_tool_calls = 1 if whole_web_account_researcher else 0
            if (
                agent_result.usage.requests != expected_requests
                or agent_result.usage.tool_calls != expected_tool_calls
            ):
                raise ApplicationError(
                    "LIVE research Agent exceeded the bounded request/tool boundary",
                    type="LiveResearchAgentUsageBoundaryViolated",
                    non_retryable=True,
                )
            raw_output = agent_result.output
            should_retry = False
            if execution_input.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
                if not isinstance(raw_output, MarketResearchSemanticDecisionV2):
                    raise ApplicationError(
                        "MarketResearcher returned a non-semantic output",
                        type="LiveResearchAgentOutputBoundaryViolated",
                        non_retryable=True,
                    )
                assert execution_input.market_researcher_input is not None
                proposal = materialize_market_research_review_v2(
                    execution_input.market_researcher_input,
                    raw_output,
                )
            elif execution_input.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
                if not isinstance(raw_output, AccountResearchSemanticDecisionV2):
                    raise ApplicationError(
                        "AccountResearcher returned a non-semantic output",
                        type="LiveResearchAgentOutputBoundaryViolated",
                        non_retryable=True,
                    )
                assert execution_input.account_researcher_input is not None
                try:
                    proposal = materialize_account_discovery_query_plan_v2(
                        execution_input.account_researcher_input,
                        raw_output,
                    )
                except ValueError as exc:
                    if semantic_attempt + 1 >= 3:
                        raise ApplicationError(
                            "AccountResearcher strategy escaped the frozen query policy",
                            type="LiveResearchAgentOutputBoundaryViolated",
                            non_retryable=True,
                        ) from exc
                    should_retry = True
            elif execution_input.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
                if not isinstance(raw_output, QueryPlanRiskSemanticDecisionV2):
                    raise ApplicationError(
                        "RiskReviewer returned a non-semantic output",
                        type="LiveResearchAgentOutputBoundaryViolated",
                        non_retryable=True,
                    )
                assert execution_input.risk_reviewer_input is not None
                proposal = materialize_query_plan_risk_review_v2(
                    execution_input.risk_reviewer_input,
                    raw_output,
                )
            elif execution_input.role == LiveResearchTeamRoleV1.EXPERIMENT_MANAGER:
                if not isinstance(raw_output, RoundStrategySemanticDecisionV2):
                    raise ApplicationError(
                        "ExperimentManager returned a non-semantic output",
                        type="LiveResearchAgentOutputBoundaryViolated",
                        non_retryable=True,
                    )
                assert execution_input.experiment_manager_input is not None
                proposal = materialize_round_strategy_proposal_v2(
                    execution_input.experiment_manager_input,
                    raw_output,
                )
            else:
                proposal = raw_output
            if should_retry:
                continue
            break
        if proposal is None:  # pragma: no cover - defensive
            raise ApplicationError(
                "LIVE research Agent produced no semantic proposal",
                type="LiveResearchAgentOutputBoundaryViolated",
                non_retryable=True,
            )
        if not isinstance(
            proposal,
            (
                LiveHypothesisProposalV2,
                MarketResearchReviewV2,
                GrowthLeadSelectionV2,
                AccountDiscoveryQueryPlanV2,
                QueryPlanRiskReviewV2,
                RoundStrategyProposalV2,
            ),
        ):
            raise ApplicationError(
                "LIVE research Agent returned an unsupported proposal type",
                type="LiveResearchAgentOutputBoundaryViolated",
                non_retryable=True,
            )
        proposal_hash = canonical_live_research_agent_hash(proposal)
        artifact = await workflow.execute_activity(
            PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
            LiveResearchAgentProposalWriteV2(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                role_ordinal=role_ordinal,
                proposal=proposal,
                proposal_hash=proposal_hash,
                predecessor_artifact_refs=predecessor_artifact_refs,
                predecessor_application_refs=predecessor_application_refs,
                idempotency_key=f"{idempotency_key}:persist-artifact",
            ),
            result_type=LiveResearchAgentArtifactRefV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        application = await workflow.execute_activity(
            APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
            LiveResearchAgentStageApplyRequestV2(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                role_ordinal=role_ordinal,
                artifact_ref=artifact.artifact_ref,
                proposal_hash=proposal_hash,
                proposal=proposal,
                idempotency_key=f"{idempotency_key}:apply-stage",
            ),
            result_type=LiveResearchAgentStageApplicationV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        entry = LiveResearchRoleTimelineEntryV1(
            role=directive.role,
            work_item_ref=directive.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=(role_ordinal * 2) - 1,
            completed_ordinal=role_ordinal * 2,
            business_decision=application.business_decision,
            reason_codes=application.reason_codes,
            model_request_count=1,
            artifact_ref=artifact.artifact_ref,
            application_ref=application.application_ref,
        )
        return entry, proposal, artifact

    @staticmethod
    def _agent_and_prompt(execution_input: LiveResearchAgentExecutionInputV2) -> tuple[Any, str]:
        if execution_input.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST:
            assert execution_input.portfolio_strategist_input is not None
            return (
                live_portfolio_strategist_agent_v2,
                execution_input.portfolio_strategist_input.model_dump_json(),
            )
        if execution_input.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
            assert execution_input.market_researcher_input is not None
            return (
                live_market_researcher_agent_v2,
                execution_input.market_researcher_input.model_dump_json(),
            )
        if execution_input.role == LiveResearchTeamRoleV1.GROWTH_LEAD:
            assert execution_input.growth_lead_input is not None
            return (
                live_growth_lead_agent_v2,
                execution_input.growth_lead_input.model_dump_json(),
            )
        if execution_input.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
            assert execution_input.account_researcher_input is not None
            return (
                live_account_researcher_agent_v2,
                execution_input.account_researcher_input.model_dump_json(),
            )
        if execution_input.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
            assert execution_input.risk_reviewer_input is not None
            return (
                live_query_plan_risk_reviewer_agent_v2,
                execution_input.risk_reviewer_input.model_dump_json(),
            )
        assert execution_input.experiment_manager_input is not None
        return (
            live_experiment_manager_agent_v2,
            execution_input.experiment_manager_input.model_dump_json(),
        )

    @staticmethod
    async def _run_search_stage(
        *,
        run_input: LiveResearchTeamRunInputV1,
        query_plan: AccountDiscoveryQueryPlanV2,
        query_plan_artifact: LiveResearchAgentArtifactRefV2,
        risk_review: QueryPlanRiskReviewV2,
        risk_artifact: LiveResearchAgentArtifactRefV2,
        idempotency_key: str,
    ) -> LiveResearchSearchStageReceiptV2:
        return await workflow.execute_activity(
            EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
            LiveResearchSearchStageRequestV2(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                query_plan_artifact_ref=query_plan_artifact.artifact_ref,
                query_plan_hash=canonical_live_research_agent_hash(query_plan),
                risk_review_artifact_ref=risk_artifact.artifact_ref,
                risk_review_hash=canonical_live_research_agent_hash(risk_review),
                risk_decision=risk_review.decision,
                idempotency_key=idempotency_key,
            ),
            result_type=LiveResearchSearchStageReceiptV2,
            schedule_to_close_timeout=timedelta(minutes=10),
            start_to_close_timeout=timedelta(minutes=5),
            retry_policy=LIVE_RESEARCH_SEARCH_ACTIVITY_RETRY_POLICY_V2,
        )

    @staticmethod
    async def _complete_exact_preparation_only(
        *,
        run_input: LiveResearchTeamRunInputV1,
        lane: LiveResearchExecutionLaneReceiptV3,
        search_stage_receipt: LiveResearchSearchStageReceiptV2,
        completed_prefix: tuple[LiveResearchRoleTimelineEntryV1, ...],
        persistence_retry: RetryPolicy,
    ) -> LiveResearchTeamRunResultV1:
        preparation_ref = search_stage_receipt.exact_search_preparation_ref
        preparation_hash = search_stage_receipt.exact_search_preparation_hash
        if (
            lane.execution_lane is not LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
            or search_stage_receipt.admitted
            or search_stage_receipt.research_provider_call_count != 0
            or preparation_ref is None
            or preparation_hash is None
            or "EXACT_SEARCH_PREPARATION_ONLY_PREPARED" not in search_stage_receipt.reason_codes
        ):
            raise ApplicationError(
                "preparation-only lane did not return its exact zero-I/O PREPARED receipt",
                type="LiveResearchExactPreparationCompletionBoundaryViolated",
                non_retryable=True,
            )
        return await workflow.execute_activity(
            COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3,
            LiveResearchExactPreparationCompletionRequestV3(
                run_input=run_input,
                lane_receipt_ref=lane.lane_receipt_ref,
                lane_receipt_hash=lane.lane_receipt_hash,
                search_stage_receipt_ref=search_stage_receipt.search_stage_receipt_ref,
                exact_search_preparation_ref=preparation_ref,
                exact_search_preparation_hash=preparation_hash,
                completed_prefix=completed_prefix,
                idempotency_key=(
                    f"{_LiveResearchTeamRunWorkflowBase._execution_lane_idempotency_key(run_input)}:"
                    "complete-exact-preparation"
                ),
            ),
            result_type=LiveResearchTeamRunResultV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )

    @staticmethod
    async def _run_initial_round_source_verifiers(
        *,
        run_input: LiveResearchTeamRunInputV1,
        directive: LiveResearchRoleDirectiveV1,
        role_ordinal: int,
        search_stage_receipt: LiveResearchSearchStageReceiptV2,
        persistence_retry: RetryPolicy,
        idempotency_key: str,
    ) -> LiveResearchRoleTimelineEntryV1:
        batch = await workflow.execute_activity(
            LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
            LiveResearchInitialRoundBatchLoadRequestV2(
                # ``LiveResearchInitialRoundBatchLoadRequestV2`` is passed
                # through for durable Agent imports while the TeamRun input is
                # sandbox-local.  Cross that boundary as canonical primitives
                # instead of relying on same-qualified Pydantic class identity.
                run_input=run_input.model_dump(mode="json"),
                search_stage_receipt_ref=search_stage_receipt.search_stage_receipt_ref,
                idempotency_key=f"{idempotency_key}:load-initial-round-batch",
            ),
            result_type=LiveResearchDiscoveryRoundBatchReceiptV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        if len(batch.source_verifier_plans) > (run_input.limits.max_source_verifier_model_requests):
            raise ApplicationError(
                "initial round exceeds its aggregate SourceVerifier model budget",
                type="LiveResearchInitialRoundSourceVerifierBudgetViolated",
                non_retryable=True,
            )
        terminals: list[LiveResearchSourceVerifierTerminalV2] = []
        for plan in batch.source_verifier_plans:
            claim = await workflow.execute_activity(
                CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
                plan,
                result_type=LiveResearchDiscoveryRoundSourceVerifierClaimV2,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=persistence_retry,
            )
            terminal_state = "SUCCEEDED"
            failure_code: str | None = None
            child_result: SourceVerifierRunResultV3 | None = None
            child_input = plan.run_input
            try:
                candidate_result = await workflow.execute_child_workflow(
                    SourceVerifierLiveTeamRunWorkflowV3.run,
                    child_input,
                    id=live_research_initial_source_verifier_child_workflow_id_v2(
                        plan_ref=plan.plan_ref,
                        plan_hash=plan.plan_hash,
                    ),
                    task_queue=SOURCE_VERIFIER_TASK_QUEUE_V3,
                    cancellation_type=(ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED),
                    parent_close_policy=ParentClosePolicy.TERMINATE,
                    execution_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
                    run_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
                    task_timeout=timedelta(seconds=10),
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
                if not isinstance(candidate_result, SourceVerifierRunResultV3):
                    raise ValueError("SourceVerifier child returned an invalid result type")
                _LiveResearchTeamRunWorkflowBase._assert_initial_source_child_result(
                    run_input=run_input,
                    child_input=child_input,
                    child_result=candidate_result,
                )
                if not candidate_result.admission.admitted:
                    terminal_state = "FAILED"
                    failure_code = "SOURCE_VERIFIER_CHILD_NOT_ADMITTED"
                else:
                    child_result = candidate_result
            except asyncio.CancelledError:
                raise
            except Exception:
                terminal_state = "UNKNOWN"
                failure_code = "SOURCE_VERIFIER_CHILD_UNKNOWN"
            terminal = await workflow.execute_activity(
                RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
                LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(
                    plan=plan,
                    claim=claim,
                    state=terminal_state,
                    source_verifier_result=child_result,
                    failure_code=failure_code,
                ),
                result_type=LiveResearchSourceVerifierTerminalV2,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=persistence_retry,
            )
            terminals.append(terminal)
        return await workflow.execute_activity(
            RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
            LiveResearchInitialRoundSourceVerifierSummaryRequestV2(
                # Keep the same primitive boundary as the load request above;
                # Temporal sandboxes can hold a distinct class object with the
                # same module and qualname.
                run_input=run_input.model_dump(mode="json"),
                source_verifier_role_work_item_ref=directive.work_item_ref,
                role_ordinal=role_ordinal,
                batch_receipt=batch,
                source_verifier_terminals=tuple(terminals),
                idempotency_key=f"{idempotency_key}:initial-round-summary",
            ),
            result_type=LiveResearchRoleTimelineEntryV1,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )

    @staticmethod
    def _assert_initial_source_child_result(
        *,
        run_input: LiveResearchTeamRunInputV1,
        child_input: Any,
        child_result: SourceVerifierRunResultV3,
    ) -> None:
        if (
            child_result.organization_id != run_input.organization_id
            or child_result.team_id != run_input.team_id
            or child_result.runtime_binding_id != run_input.runtime_binding_id
            or child_result.team_run_id != run_input.team_run_id
            or child_result.activation_epoch != run_input.activation_epoch
            or child_result.binding_generation != run_input.binding_generation
            or child_result.candidate_observation_ref != child_input.candidate_observation_ref
            or child_result.evidence_index_ref != child_input.evidence_index_ref
            or child_result.evidence_index_hash != child_input.evidence_index_hash
            or child_result.provider_call_count != 0
            or child_result.external_side_effect_count != 0
        ):
            raise ValueError("SourceVerifier child crossed immutable initial-round scope")
        if child_result.admission.admitted:
            artifact = child_result.artifact_ref
            application = child_result.application_receipt
            usage = child_result.usage
            if (
                artifact is None
                or application is None
                or usage is None
                or artifact.source_verifier_work_item_ref
                != child_input.source_verifier_work_item_ref
                or artifact.candidate_observation_ref != child_input.candidate_observation_ref
                or application.artifact_ref != artifact.artifact_ref
                or application.artifact_content_hash != artifact.content_hash
                or usage.requests != 1
                or usage.tool_calls != 0
                or artifact.domain_write_count != 0
                or artifact.external_side_effect_count != 0
                or application.qualification_grant_count != 0
                or application.domain_write_count != 0
                or application.external_side_effect_count != 0
            ):
                raise ValueError("SourceVerifier child crossed proposal-only boundary")

    @staticmethod
    async def _run_source_verifier_role(
        *,
        run_input: LiveResearchTeamRunInputV1,
        directive: LiveResearchRoleDirectiveV1,
        role_ordinal: int,
        search_stage_receipt: LiveResearchSearchStageReceiptV2,
        persistence_retry: RetryPolicy,
        idempotency_key: str,
    ) -> LiveResearchRoleTimelineEntryV1:
        account_work_item_ref = next(
            item.work_item_ref
            for item in run_input.role_work_items
            if item.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER
        )
        execution_input = await workflow.execute_activity(
            LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
            LiveResearchAgentInputLoadRequestV2(
                organization_id=run_input.organization_id,
                team_id=run_input.team_id,
                runtime_binding_id=run_input.runtime_binding_id,
                team_run_id=run_input.team_run_id,
                activation_epoch=run_input.activation_epoch,
                binding_generation=run_input.binding_generation,
                role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                work_item_ref=directive.work_item_ref,
                role_ordinal=role_ordinal,
                mandate_ref=run_input.mandate_ref,
                mandate_version=run_input.mandate_version,
                mandate_content_hash=run_input.mandate_content_hash,
                subject_ref=run_input.subject_ref,
                subject_content_hash=run_input.subject_content_hash,
                predecessor_artifact_refs=(),
                predecessor_application_refs=(),
                search_stage_receipt_ref=search_stage_receipt.search_stage_receipt_ref,
                search_run_refs=search_stage_receipt.search_run_refs,
                candidate_observation_refs=search_stage_receipt.candidate_observation_refs,
                source_locator_refs=search_stage_receipt.source_locator_refs,
                evidence_index_preparation_refs=(
                    search_stage_receipt.evidence_index_preparation_refs
                ),
                account_researcher_work_item_ref=account_work_item_ref,
                idempotency_key=f"{idempotency_key}:load-source-verifier-bridge",
            ),
            result_type=LiveResearchAgentExecutionInputV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=persistence_retry,
        )
        bridge = execution_input.source_verifier_bridge
        if execution_input.role != LiveResearchTeamRoleV1.SOURCE_VERIFIER or bridge is None:
            raise ApplicationError(
                "SourceVerifier input Activity did not return its typed bridge",
                type="LiveResearchAgentInputBoundaryViolated",
                non_retryable=True,
            )
        if bridge.decision == "DEFER":
            deferred = LiveResearchRoleDirectiveV1(
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                disposition=LiveResearchRoleDispositionV1.DEFER,
                reason_codes=bridge.reason_codes,
                wake_event_type=bridge.wake_event_type,
            )
            entry = await workflow.execute_activity(
                RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
                LiveResearchRoleDispositionRequestV1(
                    organization_id=run_input.organization_id,
                    team_run_id=run_input.team_run_id,
                    role=deferred.role,
                    work_item_ref=deferred.work_item_ref,
                    role_ordinal=role_ordinal,
                    disposition=deferred.disposition,
                    reason_codes=deferred.reason_codes,
                    wake_event_type=deferred.wake_event_type,
                    idempotency_key=f"{idempotency_key}:defer-source-verifier-bridge",
                ),
                result_type=LiveResearchRoleTimelineEntryV1,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=persistence_retry,
            )
            _LiveResearchTeamRunWorkflowBase._assert_disposition_entry(
                deferred,
                role_ordinal,
                entry,
            )
            return entry

        child_input = bridge.source_verifier_run_input
        assert child_input is not None
        child_digest = hashlib.sha256(
            (
                f"{run_input.team_run_id}:{directive.work_item_ref}:"
                f"{child_input.candidate_observation_ref}:{child_input.evidence_index_hash}"
            ).encode()
        ).hexdigest()[:32]
        child_result = await workflow.execute_child_workflow(
            SourceVerifierLiveTeamRunWorkflowV3.run,
            child_input,
            id=f"source-verifier-child:{child_digest}",
            task_queue=SOURCE_VERIFIER_TASK_QUEUE_V3,
            cancellation_type=ChildWorkflowCancellationType.WAIT_CANCELLATION_COMPLETED,
            parent_close_policy=ParentClosePolicy.TERMINATE,
            execution_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
            run_timeout=timedelta(seconds=child_input.limits.deadline_seconds + 30),
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        if not isinstance(child_result, SourceVerifierRunResultV3) or (
            child_result.organization_id != run_input.organization_id
            or child_result.team_id != run_input.team_id
            or child_result.runtime_binding_id != run_input.runtime_binding_id
            or child_result.team_run_id != run_input.team_run_id
            or child_result.activation_epoch != run_input.activation_epoch
            or child_result.binding_generation != run_input.binding_generation
            or child_result.candidate_observation_ref != child_input.candidate_observation_ref
            or child_result.evidence_index_ref != child_input.evidence_index_ref
            or child_result.evidence_index_hash != child_input.evidence_index_hash
            or child_result.provider_call_count != 0
            or child_result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier child result crossed the typed bridge scope",
                type="LiveResearchSourceVerifierChildBoundaryViolated",
                non_retryable=True,
            )
        if not child_result.admission.admitted:
            blocked = LiveResearchRoleDirectiveV1(
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                disposition=LiveResearchRoleDispositionV1.BLOCK,
                reason_codes=child_result.admission.reason_codes,
            )
            entry = await workflow.execute_activity(
                RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
                LiveResearchRoleDispositionRequestV1(
                    organization_id=run_input.organization_id,
                    team_run_id=run_input.team_run_id,
                    role=blocked.role,
                    work_item_ref=blocked.work_item_ref,
                    role_ordinal=role_ordinal,
                    disposition=blocked.disposition,
                    reason_codes=blocked.reason_codes,
                    idempotency_key=f"{idempotency_key}:block-source-verifier-child",
                ),
                result_type=LiveResearchRoleTimelineEntryV1,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=persistence_retry,
            )
            _LiveResearchTeamRunWorkflowBase._assert_disposition_entry(
                blocked,
                role_ordinal,
                entry,
            )
            return entry

        artifact = child_result.artifact_ref
        application = child_result.application_receipt
        usage = child_result.usage
        assert artifact is not None
        assert application is not None
        assert usage is not None
        if (
            artifact.source_verifier_work_item_ref != directive.work_item_ref
            or artifact.candidate_observation_ref != child_input.candidate_observation_ref
            or application.artifact_ref != artifact.artifact_ref
            or application.artifact_content_hash != artifact.content_hash
            or usage.requests != 1
            or usage.tool_calls != 0
            or artifact.domain_write_count != 0
            or artifact.external_side_effect_count != 0
            or application.qualification_grant_count != 0
            or application.domain_write_count != 0
            or application.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "SourceVerifier child receipts crossed the proposal-only boundary",
                type="LiveResearchSourceVerifierChildBoundaryViolated",
                non_retryable=True,
            )
        return LiveResearchRoleTimelineEntryV1(
            role=directive.role,
            work_item_ref=directive.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=(role_ordinal * 2) - 1,
            completed_ordinal=role_ordinal * 2,
            business_decision=(
                LiveResearchBusinessDecisionV1.PROCEED
                if application.proposal_application_recorded
                else LiveResearchBusinessDecisionV1.INCONCLUSIVE
            ),
            reason_codes=application.reason_codes,
            model_request_count=1,
            artifact_ref=artifact.artifact_ref,
            application_ref=application.application_ref,
        )

    @staticmethod
    def _source_verifier_bridge_candidate_ready(
        search_stage_receipt: LiveResearchSearchStageReceiptV2 | None,
    ) -> bool:
        return bool(
            search_stage_receipt is not None
            and search_stage_receipt.admitted
            and search_stage_receipt.search_run_refs
            and search_stage_receipt.candidate_observation_refs
            and search_stage_receipt.evidence_index_preparation_refs
        )

    @staticmethod
    def _downstream_gate_directive(
        directive: LiveResearchRoleDirectiveV1,
        *,
        gate_decision: LiveResearchBusinessDecisionV1,
        gate_role: LiveResearchTeamRoleV1,
    ) -> LiveResearchRoleDirectiveV1:
        if gate_decision == LiveResearchBusinessDecisionV1.BLOCK:
            return LiveResearchRoleDirectiveV1(
                role=directive.role,
                work_item_ref=directive.work_item_ref,
                disposition=LiveResearchRoleDispositionV1.BLOCK,
                reason_codes=(f"{gate_role.value}_APPLICATION_BLOCKED_DOWNSTREAM",),
            )
        return LiveResearchRoleDirectiveV1(
            role=directive.role,
            work_item_ref=directive.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.DEFER,
            reason_codes=(f"{gate_role.value}_APPLICATION_REVIEW_REQUIRED",),
            wake_event_type=f"{gate_role.value}_APPLICATION_REVIEW_RESOLVED",
        )

    @staticmethod
    def _deferred_source_verifier_directive(
        directive: LiveResearchRoleDirectiveV1,
        *,
        search_stage_receipt: LiveResearchSearchStageReceiptV2 | None,
    ) -> LiveResearchRoleDirectiveV1:
        """Keep SourceVerifier visible without fabricating its independent child run."""

        if search_stage_receipt is None:
            reason_code = "SOURCE_VERIFIER_WAITING_FOR_SEARCH_STAGE"
            wake_event_type = "SEARCH_STAGE_RECEIPT_RECORDED"
        elif not search_stage_receipt.admitted:
            reason_code = "SOURCE_VERIFIER_BLOCKED_BY_SEARCH_ADMISSION"
            wake_event_type = "SEARCH_STAGE_ADMISSION_CHANGED"
        elif not search_stage_receipt.candidate_observation_refs:
            reason_code = "SOURCE_VERIFIER_WAITING_FOR_CANDIDATE_REFS"
            wake_event_type = "SEARCH_CANDIDATE_REFS_READY"
        elif not search_stage_receipt.evidence_index_preparation_refs:
            reason_code = "SOURCE_VERIFIER_WAITING_FOR_EVIDENCE_INDEX"
            wake_event_type = "SOURCE_EVIDENCE_INDEX_READY"
        else:
            # The SourceVerifier V3 lane is a separate child Workflow and is
            # deliberately not replaced by the coordinator's generic receipt
            # Activity.  A future control-plane stage may schedule that child
            # from these refs without changing the V2 Agent contracts.
            reason_code = "SOURCE_VERIFIER_CHILD_WORKFLOW_DEFERRED"
            wake_event_type = "SOURCE_VERIFIER_CHILD_WORKFLOW_READY"
        return LiveResearchRoleDirectiveV1(
            role=directive.role,
            work_item_ref=directive.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.DEFER,
            reason_codes=(reason_code,),
            wake_event_type=wake_event_type,
        )

    @staticmethod
    def _role_idempotency_key(
        run_input: LiveResearchTeamRunInputV1,
        *,
        role_ordinal: int,
        action: str,
    ) -> str:
        digest = hashlib.sha256(
            (
                f"{run_input.organization_id}:{run_input.team_run_id}:{role_ordinal}:{action}"
            ).encode()
        ).hexdigest()[:32]
        return f"live-research-role:{role_ordinal}:{action}:{digest}"

    @staticmethod
    def _execution_lane_idempotency_key(run_input: LiveResearchTeamRunInputV1) -> str:
        digest = hashlib.sha256(
            f"{run_input.organization_id}:{run_input.team_run_id}:execution-lane:v3".encode()
        ).hexdigest()[:32]
        return f"live-research-execution-lane:{digest}"

    @staticmethod
    def _allowed_predecessor_refs(
        *,
        role: LiveResearchTeamRoleV1,
        entries: tuple[LiveResearchRoleTimelineEntryV1, ...],
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        allowed_roles = LIVE_RESEARCH_TEAM_HANDOFF_POLICY_V1[role]
        allowed_entries = tuple(
            entry
            for entry in entries
            if entry.role in allowed_roles
            and entry.disposition == LiveResearchRoleDispositionV1.RUN
        )
        return (
            tuple(
                entry.artifact_ref for entry in allowed_entries if entry.artifact_ref is not None
            ),
            tuple(
                entry.application_ref
                for entry in allowed_entries
                if entry.application_ref is not None
            ),
        )

    @staticmethod
    def _assert_runtime_boundary(run_input: LiveResearchTeamRunInputV1) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.limits.max_roles != 9
            or run_input.limits.max_customer_side_effects != 0
            or run_input.limits.max_provider_sends != 0
            or tuple(item.role for item in run_input.role_work_items)
            != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ):
            raise ApplicationError(
                "TeamRun input crossed the send-disabled LIVE research boundary",
                type="LiveResearchTeamRunInputRejected",
                non_retryable=True,
            )

    @staticmethod
    def _assert_admission_scope(
        run_input: LiveResearchTeamRunInputV1,
        admission: LiveResearchTeamRunAdmissionV1,
    ) -> None:
        expected = tuple((item.role, item.work_item_ref) for item in run_input.role_work_items)
        actual = tuple((item.role, item.work_item_ref) for item in admission.role_directives)
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_run_id != run_input.team_run_id
            or actual != expected
            or admission.provider_send_count != 0
            or admission.customer_side_effect_count != 0
            or admission.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "admission did not preserve the complete TeamRun role scope",
                type="LiveResearchTeamAdmissionBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_execution_entry(
        directive: LiveResearchRoleDirectiveV1,
        role_ordinal: int,
        entry: LiveResearchRoleTimelineEntryV1,
    ) -> None:
        if (
            entry.role != directive.role
            or entry.work_item_ref != directive.work_item_ref
            or entry.disposition != LiveResearchRoleDispositionV1.RUN
            or entry.started_ordinal != (role_ordinal * 2) - 1
            or entry.completed_ordinal != role_ordinal * 2
            or (
                entry.model_request_count != 1
                if directive.role != LiveResearchTeamRoleV1.SOURCE_VERIFIER
                else not 1 <= entry.model_request_count <= 5
            )
            or entry.artifact_ref is None
            or entry.application_ref is None
            or entry.provider_send_count != 0
            or entry.customer_side_effect_count != 0
            or entry.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "role execution receipt did not match its admission directive",
                type="LiveResearchRoleExecutionReceiptBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_disposition_entry(
        directive: LiveResearchRoleDirectiveV1,
        role_ordinal: int,
        entry: LiveResearchRoleTimelineEntryV1,
    ) -> None:
        if (
            entry.role != directive.role
            or entry.work_item_ref != directive.work_item_ref
            or entry.disposition != directive.disposition
            or entry.reason_codes != directive.reason_codes
            or entry.wake_event_type != directive.wake_event_type
            or entry.started_ordinal != (role_ordinal * 2) - 1
            or entry.completed_ordinal != role_ordinal * 2
            or entry.model_request_count != 0
            or entry.artifact_ref is not None
            or entry.application_ref is not None
            or entry.research_provider_call_count != 0
            or entry.provider_send_count != 0
            or entry.customer_side_effect_count != 0
            or entry.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "role disposition receipt fabricated an Agent invocation",
                type="LiveResearchRoleDispositionReceiptBoundaryViolated",
                non_retryable=True,
            )

    def _outcome(
        self,
        timeline: LiveResearchTeamTimelineV1,
        *,
        search_stage_receipt: LiveResearchSearchStageReceiptV2 | None,
    ) -> LiveResearchTeamOutcomeV1:
        dispositions = tuple(entry.disposition for entry in timeline.entries)
        if LiveResearchRoleDispositionV1.BLOCK in dispositions:
            return LiveResearchTeamOutcomeV1.BLOCKED
        if self.typed_proposal_agents_enabled:
            source_entry = next(
                (
                    entry
                    for entry in timeline.entries
                    if entry.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
                ),
                None,
            )
            whole_web_lane = search_stage_receipt is not None and (
                search_stage_receipt.official_execution_admission_ref is None
            )
            if not (
                search_stage_receipt is not None
                and search_stage_receipt.admitted
                and search_stage_receipt.research_provider_call_count > 0
                and (
                    search_stage_receipt.candidate_region_scope_status == "CONFIRMED"
                    or whole_web_lane
                )
                and search_stage_receipt.candidate_observation_refs
                and search_stage_receipt.evidence_index_preparation_refs
                and source_entry is not None
                and source_entry.disposition == LiveResearchRoleDispositionV1.RUN
                and source_entry.business_decision == LiveResearchBusinessDecisionV1.PROCEED
            ):
                return LiveResearchTeamOutcomeV1.NOOP
        if LiveResearchRoleDispositionV1.RUN in dispositions:
            return LiveResearchTeamOutcomeV1.PROGRESSED
        return LiveResearchTeamOutcomeV1.NOOP

    @staticmethod
    async def _terminalize_failure(
        run_input: LiveResearchTeamRunInputV1,
        *,
        requested_status: LiveResearchTeamTerminalStatusV2,
        error_code: str,
    ) -> LiveResearchTeamTerminalReceiptV2:
        digest = hashlib.sha256(
            (
                f"{run_input.organization_id}:{run_input.runtime_binding_id}:"
                f"{run_input.activation_epoch}:{run_input.binding_generation}:"
                f"{run_input.team_run_id}:{requested_status.value}"
            ).encode()
        ).hexdigest()[:32]
        return await workflow.execute_activity(
            TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
            LiveResearchTeamTerminalRequestV2(
                run_input=run_input,
                requested_status=requested_status,
                error_code=error_code,
                idempotency_key=f"live-research-terminal:{digest}",
            ),
            result_type=LiveResearchTeamTerminalReceiptV2,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=100),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=1),
                maximum_attempts=run_input.limits.persistence_activity_attempts,
                non_retryable_error_types=["LiveResearchTeamTerminalizationBoundaryViolated"],
            ),
        )


@workflow.defn(
    name=LIVE_RESEARCH_TEAM_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveResearchTeamRunWorkflowV1(_LiveResearchTeamRunWorkflowBase):
    """Frozen receipt-shaped V1 lane retained for existing history Replay."""

    typed_proposal_agents_enabled = False

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunResultV1:
        return await self._run(run_input)


@workflow.defn(
    name=LIVE_RESEARCH_TEAM_WORKFLOW_V2,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveResearchTeamRunWorkflowV2(PydanticAIWorkflow, _LiveResearchTeamRunWorkflowBase):
    """Typed Agent proposal lane with Search held behind the Risk stage."""

    __pydantic_ai_agents__ = LIVE_RESEARCH_PROPOSAL_AGENTS_V2
    typed_proposal_agents_enabled = True
    terminalization_enabled = True

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunResultV1:
        return await self._run(run_input)


__all__ = [
    "LIVE_RESEARCH_TEAM_HANDOFF_POLICY_V1",
    "LiveResearchTeamRunWorkflowV1",
    "LiveResearchTeamRunWorkflowV2",
]
