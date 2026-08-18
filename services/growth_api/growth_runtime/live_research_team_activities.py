"""Activity ports for the integrated nine-role LIVE research TeamRun.

The Workflow owns only deterministic coordination.  A production port must
bridge each ``RUN`` directive to the role-specific runtime/application service
and persist every timeline entry.  The in-memory port is a replay fixture: it
simulates receipt-shaped role completions without network or domain access.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .journey_contracts import canonical_payload_hash
from .live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    LiveResearchAgentLineageV2,
    MarketResearchFitV2,
    MarketResearchReviewV2,
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    RoundMetricsProjectionV2,
    RoundStrategyProposalV2,
    SafeProductCandidateProjectionV2,
    canonical_live_research_agent_hash,
)
from .live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
)
from .live_research_initial_round_contracts import (
    LiveResearchInitialRoundBatchLoadRequestV2,
    LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
)
from .live_research_round_planning import LiveResearchSourceVerifierTerminalV2
from .live_research_team_agents import (
    LiveAccountResearcherInputV2,
    LiveExperimentManagerInputV2,
    LiveGrowthLeadInputV2,
    LiveMarketResearcherInputV2,
    LivePortfolioStrategistInputV2,
    LiveQueryPlanRiskReviewerInputV2,
    LiveResearchAgentArtifactRefV2,
    LiveResearchAgentExecutionInputV2,
    LiveResearchAgentInputLoadRequestV2,
    LiveResearchAgentProposalWriteV2,
    LiveResearchAgentStageApplicationV2,
    LiveResearchAgentStageApplyRequestV2,
    LiveResearchSearchStageReceiptV2,
    LiveResearchSearchStageRequestV2,
    LiveSourceVerifierChildBridgeV2,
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
    LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
    LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
    PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
    RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
)
from .source_verifier_contracts import SourceVerifierRunInputV3


class LiveResearchTeamRuntimePortV1(Protocol):
    """Application boundary behind the replay-safe TeamRun coordinator."""

    async def admit_run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunAdmissionV1: ...

    async def resolve_execution_lane(
        self,
        request: LiveResearchExecutionLaneRequestV3,
    ) -> LiveResearchExecutionLaneReceiptV3: ...

    async def execute_role(
        self,
        request: LiveResearchRoleExecutionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1: ...

    async def load_agent_input(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentExecutionInputV2: ...

    async def persist_agent_proposal(
        self,
        request: LiveResearchAgentProposalWriteV2,
    ) -> LiveResearchAgentArtifactRefV2: ...

    async def apply_agent_stage(
        self,
        request: LiveResearchAgentStageApplyRequestV2,
    ) -> LiveResearchAgentStageApplicationV2: ...

    async def execute_search_stage(
        self,
        request: LiveResearchSearchStageRequestV2,
    ) -> LiveResearchSearchStageReceiptV2: ...

    async def load_initial_round_batch(
        self,
        request: LiveResearchInitialRoundBatchLoadRequestV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2: ...

    async def claim_initial_round_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2: ...

    async def record_initial_round_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2: ...

    async def record_initial_round_source_verifier_summary(
        self,
        request: LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
    ) -> LiveResearchRoleTimelineEntryV1: ...

    async def record_role_disposition(
        self,
        request: LiveResearchRoleDispositionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1: ...

    async def finalize_run(
        self,
        result: LiveResearchTeamRunResultV1,
    ) -> LiveResearchTeamRunResultV1: ...

    async def complete_exact_preparation(
        self,
        request: LiveResearchExactPreparationCompletionRequestV3,
    ) -> LiveResearchTeamRunResultV1: ...

    async def terminalize_run(
        self,
        request: LiveResearchTeamTerminalRequestV2,
    ) -> LiveResearchTeamTerminalReceiptV2: ...


class LiveResearchTeamRuntimeActivitiesV1:
    """Temporal Activities that reject mismatched or fabricated receipts."""

    def __init__(self, port: LiveResearchTeamRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1)
    async def admit_run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        admission = await self._port.admit_run(run_input)
        expected_role_items = tuple(
            (item.role, item.work_item_ref) for item in run_input.role_work_items
        )
        actual_role_items = tuple(
            (item.role, item.work_item_ref) for item in admission.role_directives
        )
        if (
            admission.organization_id != run_input.organization_id
            or admission.team_run_id != run_input.team_run_id
            or actual_role_items != expected_role_items
            or admission.provider_send_count != 0
            or admission.customer_side_effect_count != 0
            or admission.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "LIVE research TeamRun admission crossed its immutable scope",
                type="LiveResearchTeamAdmissionBoundaryViolated",
                non_retryable=True,
            )
        return admission

    @activity.defn(name=RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3)
    async def resolve_execution_lane(
        self,
        request: LiveResearchExecutionLaneRequestV3,
    ) -> LiveResearchExecutionLaneReceiptV3:
        receipt = await self._port.resolve_execution_lane(request)
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.mandate_ref != request.run_input.mandate_ref
            or receipt.mandate_content_hash != request.run_input.mandate_content_hash
            or receipt.research_provider_call_count != 0
            or receipt.source_fetch_count != 0
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "execution lane crossed its immutable TeamRun scope",
                type="LiveResearchExecutionLaneBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1)
    async def execute_role(
        self,
        request: LiveResearchRoleExecutionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        entry = await self._port.execute_role(request)
        if (
            entry.role != request.role
            or entry.work_item_ref != request.work_item_ref
            or entry.disposition != LiveResearchRoleDispositionV1.RUN
            or entry.started_ordinal != (request.role_ordinal * 2) - 1
            or entry.completed_ordinal != request.role_ordinal * 2
            or entry.model_request_count != 1
            or entry.artifact_ref is None
            or entry.application_ref is None
            or entry.provider_send_count != 0
            or entry.customer_side_effect_count != 0
            or entry.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "role execution receipt crossed its admitted role boundary",
                type="LiveResearchRoleExecutionReceiptBoundaryViolated",
                non_retryable=True,
            )
        return entry

    @activity.defn(name=LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2)
    async def load_agent_input(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentExecutionInputV2:
        result = await self._port.load_agent_input(request)
        if result.role != request.role:
            raise ApplicationError(
                "Agent input loader returned a different role",
                type="LiveResearchAgentInputBoundaryViolated",
                non_retryable=True,
            )
        role_input = {
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST: result.portfolio_strategist_input,
            LiveResearchTeamRoleV1.MARKET_RESEARCHER: result.market_researcher_input,
            LiveResearchTeamRoleV1.GROWTH_LEAD: result.growth_lead_input,
            LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER: result.account_researcher_input,
            LiveResearchTeamRoleV1.RISK_REVIEWER: result.risk_reviewer_input,
            LiveResearchTeamRoleV1.EXPERIMENT_MANAGER: result.experiment_manager_input,
            LiveResearchTeamRoleV1.SOURCE_VERIFIER: result.source_verifier_bridge,
        }[request.role]
        assert role_input is not None
        if (
            role_input.lineage.organization_id != request.organization_id
            or role_input.lineage.team_run_id != request.team_run_id
            or role_input.lineage.work_item_ref != request.work_item_ref
            or role_input.lineage.mandate_ref != request.mandate_ref
            or role_input.lineage.mandate_content_hash != request.mandate_content_hash
            or role_input.lineage.subject_ref != request.subject_ref
            or role_input.lineage.subject_content_hash != request.subject_content_hash
        ):
            raise ApplicationError(
                "Agent input loader crossed immutable TeamRun lineage",
                type="LiveResearchAgentInputBoundaryViolated",
                non_retryable=True,
            )
        if isinstance(role_input, LiveExperimentManagerInputV2) and (
            role_input.search_stage_receipt_ref != request.search_stage_receipt_ref
            or role_input.search_run_refs != request.search_run_refs
            or role_input.candidate_observation_refs != request.candidate_observation_refs
            or role_input.source_locator_refs != request.source_locator_refs
            or role_input.evidence_index_preparation_refs != request.evidence_index_preparation_refs
        ):
            raise ApplicationError(
                "ExperimentManager input changed immutable Search-stage refs",
                type="LiveResearchAgentInputBoundaryViolated",
                non_retryable=True,
            )
        if isinstance(role_input, LiveSourceVerifierChildBridgeV2):
            child_input = role_input.source_verifier_run_input
            if (
                request.predecessor_artifact_refs
                or request.predecessor_application_refs
                or role_input.search_stage_receipt_ref != request.search_stage_receipt_ref
                or (
                    role_input.decision == "READY"
                    and (
                        child_input is None
                        or child_input.team_id != request.team_id
                        or child_input.runtime_binding_id != request.runtime_binding_id
                        or child_input.activation_epoch != request.activation_epoch
                        or child_input.binding_generation != request.binding_generation
                        or child_input.mandate_version != request.mandate_version
                        or child_input.mandate_ref != request.mandate_ref
                        or child_input.mandate_content_hash != request.mandate_content_hash
                        or child_input.account_researcher_work_item_ref
                        != request.account_researcher_work_item_ref
                        or child_input.search_run_ref not in request.search_run_refs
                        or child_input.candidate_observation_ref
                        not in request.candidate_observation_refs
                        or role_input.selected_evidence_index_preparation_ref
                        not in request.evidence_index_preparation_refs
                    )
                )
            ):
                raise ApplicationError(
                    "SourceVerifier bridge crossed its independent evidence scope",
                    type="LiveResearchAgentInputBoundaryViolated",
                    non_retryable=True,
                )
        return result

    @activity.defn(name=PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2)
    async def persist_agent_proposal(
        self,
        request: LiveResearchAgentProposalWriteV2,
    ) -> LiveResearchAgentArtifactRefV2:
        receipt = await self._port.persist_agent_proposal(request)
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or receipt.role != request.role
            or receipt.work_item_ref != request.work_item_ref
            or receipt.proposal_hash != request.proposal_hash
            or receipt.model_request_count != 1
            or receipt.tool_call_count != 0
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "Artifact persistence fabricated or changed Agent execution evidence",
                type="LiveResearchAgentProposalReceiptBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2)
    async def load_initial_round_batch(
        self,
        request: LiveResearchInitialRoundBatchLoadRequestV2,
    ) -> LiveResearchDiscoveryRoundBatchReceiptV2:
        receipt = await self._port.load_initial_round_batch(request)
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.round_number != 1
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
            or receipt.proposal_model_request_count != 0
            or len(receipt.source_verifier_plans)
            > request.run_input.limits.max_source_verifier_model_requests
        ):
            raise ApplicationError(
                "initial-round batch crossed its immutable TeamRun scope",
                type="LiveResearchInitialRoundBatchBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2)
    async def claim_initial_round_source_verifier(
        self,
        plan: LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    ) -> LiveResearchDiscoveryRoundSourceVerifierClaimV2:
        claim = await self._port.claim_initial_round_source_verifier(plan)
        if (
            claim.organization_id != plan.run_input.organization_id
            or claim.team_run_id != plan.run_input.team_run_id
            or claim.issuer_key_ref != plan.issuer_key_ref
            or claim.plan_ref != plan.plan_ref
            or claim.plan_hash != plan.plan_hash
            or claim.model_request_limit != 1
        ):
            raise ApplicationError(
                "initial-round SourceVerifier claim crossed its plan",
                type="LiveResearchInitialRoundSourceVerifierClaimBoundaryViolated",
                non_retryable=True,
            )
        return claim

    @activity.defn(name=RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2)
    async def record_initial_round_source_verifier_terminal(
        self,
        request: LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
    ) -> LiveResearchSourceVerifierTerminalV2:
        terminal = await self._port.record_initial_round_source_verifier_terminal(request)
        if (
            terminal.issuer_key_ref != request.plan.issuer_key_ref
            or terminal.run_input_ref != request.plan.run_input_ref
            or terminal.run_input_hash != request.plan.run_input_hash
            or terminal.evidence_index_ref != request.plan.evidence_index_ref
            or terminal.evidence_index_hash != request.plan.evidence_index_hash
            or terminal.model_request_count != 1
            or terminal.provider_send_count != 0
            or terminal.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "initial-round SourceVerifier terminal crossed its claim",
                type="LiveResearchInitialRoundSourceVerifierTerminalBoundaryViolated",
                non_retryable=True,
            )
        return terminal

    @activity.defn(name=RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2)
    async def record_initial_round_source_verifier_summary(
        self,
        request: LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
    ) -> LiveResearchRoleTimelineEntryV1:
        entry = await self._port.record_initial_round_source_verifier_summary(request)
        if (
            entry.role != LiveResearchTeamRoleV1.SOURCE_VERIFIER
            or entry.work_item_ref != request.source_verifier_role_work_item_ref
            or entry.started_ordinal != 11
            or entry.completed_ordinal != 12
            or entry.model_request_count != len(request.source_verifier_terminals)
            or entry.provider_send_count != 0
            or entry.customer_side_effect_count != 0
            or entry.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "initial-round SourceVerifier summary crossed its terminal set",
                type="LiveResearchInitialRoundSourceVerifierSummaryBoundaryViolated",
                non_retryable=True,
            )
        return entry

    @activity.defn(name=APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2)
    async def apply_agent_stage(
        self,
        request: LiveResearchAgentStageApplyRequestV2,
    ) -> LiveResearchAgentStageApplicationV2:
        receipt = await self._port.apply_agent_stage(request)
        expected_business_decision = "PROCEED"
        if isinstance(request.proposal, MarketResearchReviewV2):
            expected_business_decision = {
                MarketResearchFitV2.PROCEED: "PROCEED",
                MarketResearchFitV2.REVIEW: "REVIEW",
                MarketResearchFitV2.BLOCK: "BLOCK",
            }[request.proposal.research_fit]
        elif isinstance(request.proposal, GrowthLeadSelectionV2):
            expected_business_decision = {
                GrowthLeadDecisionV2.SELECT: "PROCEED",
                GrowthLeadDecisionV2.REVIEW: "REVIEW",
                GrowthLeadDecisionV2.BLOCK: "BLOCK",
            }[request.proposal.decision]
        elif isinstance(request.proposal, QueryPlanRiskReviewV2):
            expected_business_decision = request.proposal.decision.value
        elif isinstance(request.proposal, RoundStrategyProposalV2):
            expected_business_decision = request.proposal.action.value
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or receipt.role != request.role
            or receipt.work_item_ref != request.work_item_ref
            or receipt.artifact_ref != request.artifact_ref
            or receipt.proposal_hash != request.proposal_hash
            or receipt.business_decision != expected_business_decision
            or receipt.domain_write_count != 0
            or receipt.policy_override_count != 0
            or receipt.provider_call_count != 0
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "role-stage application crossed the proposal-only boundary",
                type="LiveResearchAgentStageApplicationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2)
    async def execute_search_stage(
        self,
        request: LiveResearchSearchStageRequestV2,
    ) -> LiveResearchSearchStageReceiptV2:
        receipt = await self._port.execute_search_stage(request)
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or not receipt.exact_operation_stage_recorded
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
            or (
                request.risk_decision != QueryPlanRiskDecisionV2.ALLOW
                and (receipt.admitted or receipt.research_provider_call_count != 0)
            )
        ):
            raise ApplicationError(
                "Search stage crossed its deterministic risk/admission boundary",
                type="LiveResearchSearchStageBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1)
    async def record_role_disposition(
        self,
        request: LiveResearchRoleDispositionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        entry = await self._port.record_role_disposition(request)
        if (
            entry.role != request.role
            or entry.work_item_ref != request.work_item_ref
            or entry.disposition != request.disposition
            or entry.reason_codes != request.reason_codes
            or entry.wake_event_type != request.wake_event_type
            or entry.started_ordinal != (request.role_ordinal * 2) - 1
            or entry.completed_ordinal != request.role_ordinal * 2
            or entry.model_request_count != 0
            or entry.artifact_ref is not None
            or entry.application_ref is not None
            or entry.research_provider_call_count != 0
            or entry.provider_send_count != 0
            or entry.customer_side_effect_count != 0
            or entry.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "recorded role disposition fabricated execution evidence",
                type="LiveResearchRoleDispositionReceiptBoundaryViolated",
                non_retryable=True,
            )
        return entry

    @activity.defn(name=FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1)
    async def finalize_run(
        self,
        result: LiveResearchTeamRunResultV1,
    ) -> LiveResearchTeamRunResultV1:
        receipt = await self._port.finalize_run(result)
        if receipt != result:
            raise ApplicationError(
                "finalization changed the immutable TeamRun result",
                type="LiveResearchTeamFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3)
    async def complete_exact_preparation(
        self,
        request: LiveResearchExactPreparationCompletionRequestV3,
    ) -> LiveResearchTeamRunResultV1:
        receipt = await self._port.complete_exact_preparation(request)
        suffix = receipt.timeline.entries[5:]
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.outcome is not LiveResearchTeamOutcomeV1.NOOP
            or receipt.reason_codes != ("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",)
            or receipt.timeline.entries[:5] != request.completed_prefix
            or receipt.timeline.model_request_count != 5
            or receipt.timeline.research_provider_call_count != 0
            or tuple(entry.role for entry in suffix) != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[5:]
            or any(
                entry.disposition is not LiveResearchRoleDispositionV1.DEFER
                or entry.reason_codes != ("EXACT_PREPARATION_ONLY_HANDOFF_REQUIRED",)
                or entry.wake_event_type != "EXACT_PREPARATION_HANDOFF_READY"
                or entry.model_request_count != 0
                or entry.research_provider_call_count != 0
                or entry.artifact_ref is not None
                or entry.application_ref is not None
                for entry in suffix
            )
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "exact-preparation completion crossed its zero-I/O TeamRun boundary",
                type="LiveResearchExactPreparationCompletionBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2)
    async def terminalize_run(
        self,
        request: LiveResearchTeamTerminalRequestV2,
    ) -> LiveResearchTeamTerminalReceiptV2:
        receipt = await self._port.terminalize_run(request)
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "TeamRun terminalization crossed its immutable failure scope",
                type="LiveResearchTeamTerminalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        """Frozen V1 Activity registry retained for existing history Replay."""

        return (
            self.admit_run,
            self.execute_role,
            self.record_role_disposition,
            self.finalize_run,
        )

    @property
    def registered_activities_v2(self) -> tuple[object, ...]:
        """V2 registry: V1 boundaries, typed proposal stages, and failure close."""

        return (
            self.admit_run,
            self.resolve_execution_lane,
            self.execute_role,
            self.load_agent_input,
            self.persist_agent_proposal,
            self.apply_agent_stage,
            self.execute_search_stage,
            self.load_initial_round_batch,
            self.claim_initial_round_source_verifier,
            self.record_initial_round_source_verifier_terminal,
            self.record_initial_round_source_verifier_summary,
            self.record_role_disposition,
            self.finalize_run,
            self.complete_exact_preparation,
            self.terminalize_run,
        )


class InMemoryLiveResearchTeamRuntimePortV1:
    """Idempotent, zero-network fixture for coordination and Replay tests."""

    def __init__(
        self,
        *,
        role_directives: tuple[LiveResearchRoleDirectiveV1, ...] | None = None,
        admitted: bool = True,
        admission_reason_codes: tuple[str, ...] | None = None,
        research_provider_calls_by_role: dict[LiveResearchTeamRoleV1, int] | None = None,
        market_research_fit: MarketResearchFitV2 = MarketResearchFitV2.PROCEED,
        growth_lead_decision: GrowthLeadDecisionV2 = GrowthLeadDecisionV2.SELECT,
        query_plan_risk_decision: QueryPlanRiskDecisionV2 = QueryPlanRiskDecisionV2.ALLOW,
        prepared_search_receipt: LiveResearchSearchStageReceiptV2 | None = None,
        source_verifier_run_input: SourceVerifierRunInputV3 | None = None,
        execution_lane: LiveResearchExecutionLaneV3 = (
            LiveResearchExecutionLaneV3.OFFICIAL_RESEARCH_EXECUTION
        ),
    ) -> None:
        self._configured_role_directives = role_directives
        self._admitted = admitted
        self._admission_reason_codes = admission_reason_codes or (
            ("IN_MEMORY_TEAM_RUN_ADMITTED",) if admitted else ("IN_MEMORY_TEAM_RUN_REJECTED",)
        )
        self._research_provider_calls_by_role = dict(
            research_provider_calls_by_role if research_provider_calls_by_role is not None else {}
        )
        self._market_research_fit = market_research_fit
        self._growth_lead_decision = growth_lead_decision
        self._query_plan_risk_decision = query_plan_risk_decision
        self._prepared_search_receipt = prepared_search_receipt
        self._source_verifier_run_input = source_verifier_run_input
        self._execution_lane = execution_lane
        self.admission_calls: list[LiveResearchTeamRunInputV1] = []
        self.execution_requests: list[LiveResearchRoleExecutionRequestV1] = []
        self.disposition_requests: list[LiveResearchRoleDispositionRequestV1] = []
        self.agent_input_requests: list[LiveResearchAgentInputLoadRequestV2] = []
        self.agent_proposal_writes: list[LiveResearchAgentProposalWriteV2] = []
        self.agent_stage_applications: list[LiveResearchAgentStageApplyRequestV2] = []
        self.search_stage_requests: list[LiveResearchSearchStageRequestV2] = []
        self.search_stage_receipts: list[LiveResearchSearchStageReceiptV2] = []
        self.execution_lane_requests: list[LiveResearchExecutionLaneRequestV3] = []
        self.exact_preparation_completion_calls: list[
            LiveResearchExactPreparationCompletionRequestV3
        ] = []
        self.finalization_calls: list[LiveResearchTeamRunResultV1] = []
        self.terminalization_calls: list[LiveResearchTeamTerminalRequestV2] = []
        self._admissions: dict[
            str,
            tuple[LiveResearchTeamRunInputV1, LiveResearchTeamRunAdmissionV1],
        ] = {}
        self._entries: dict[
            str,
            tuple[
                LiveResearchRoleExecutionRequestV1 | LiveResearchRoleDispositionRequestV1,
                LiveResearchRoleTimelineEntryV1,
            ],
        ] = {}
        self._results: dict[
            str,
            LiveResearchTeamRunResultV1,
        ] = {}
        self._terminal_receipts: dict[str, LiveResearchTeamTerminalReceiptV2] = {}
        self._execution_lane_receipts: dict[str, LiveResearchExecutionLaneReceiptV3] = {}
        self._agent_proposals: dict[LiveResearchTeamRoleV1, object] = {}
        self._safe_candidate_projections: tuple[SafeProductCandidateProjectionV2, ...] = ()
        self._allowed_target_account_types: tuple[str, ...] = ()
        self._agent_artifact_refs: dict[LiveResearchTeamRoleV1, str] = {}
        self._agent_artifact_receipts: dict[str, LiveResearchAgentArtifactRefV2] = {}
        self._agent_application_receipts: dict[
            str,
            LiveResearchAgentStageApplicationV2,
        ] = {}
        self._search_stage_receipts: dict[str, LiveResearchSearchStageReceiptV2] = {}
        self.network_call_count = 0
        self.provider_send_count = 0
        self.customer_side_effect_count = 0
        self.external_side_effect_count = 0

    @staticmethod
    def _agent_lineage(
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentLineageV2:
        return LiveResearchAgentLineageV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            work_item_ref=request.work_item_ref,
            mandate_ref=request.mandate_ref,
            mandate_content_hash=request.mandate_content_hash,
            subject_ref=request.subject_ref,
            subject_content_hash=request.subject_content_hash,
            prompt_bundle_version="live-research-team-prompt-v2",
            model_bundle_version="live-research-team-regression-v2",
            toolset_version="no-tools-v2",
            policy_bundle_version="live-research-team-policy-v2",
        )

    async def admit_run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunAdmissionV1:
        self.admission_calls.append(run_input)
        existing = self._admissions.get(run_input.team_run_id)
        if existing is not None:
            original, admission = existing
            if original != run_input:
                raise RuntimeError("TeamRun ref was reused with different admission input")
            return admission

        directives = self._configured_role_directives
        if directives is None:
            directives = tuple(
                LiveResearchRoleDirectiveV1(
                    role=item.role,
                    work_item_ref=item.work_item_ref,
                    disposition=(
                        LiveResearchRoleDispositionV1.RUN
                        if self._admitted
                        else LiveResearchRoleDispositionV1.BLOCK
                    ),
                    reason_codes=(
                        "IN_MEMORY_ROLE_ADMITTED" if self._admitted else "IN_MEMORY_ROLE_BLOCKED",
                    ),
                )
                for item in run_input.role_work_items
            )
        if tuple(item.role for item in directives) != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1:
            raise RuntimeError("in-memory admission directives are not in canonical order")

        admission = LiveResearchTeamRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            admitted=self._admitted,
            reason_codes=self._admission_reason_codes,
            role_directives=directives,
        )
        self._admissions[run_input.team_run_id] = (run_input, admission)
        return admission

    async def resolve_execution_lane(
        self,
        request: LiveResearchExecutionLaneRequestV3,
    ) -> LiveResearchExecutionLaneReceiptV3:
        self.execution_lane_requests.append(request)
        existing = self._execution_lane_receipts.get(request.run_input.team_run_id)
        if existing is not None:
            return existing
        authority_ref = None
        authority_hash = None
        if self._execution_lane is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY:
            authority_hash = "sha256:" + ("a" * 64)
            authority_ref = "controlled-private-page-authority:" + ("a" * 32)
        base = {
            "schema_version": "showra.growth.live-research-execution-lane-receipt.v3",
            "organization_id": request.run_input.organization_id,
            "team_run_id": request.run_input.team_run_id,
            "mandate_ref": request.run_input.mandate_ref,
            "mandate_content_hash": request.run_input.mandate_content_hash,
            "execution_lane": self._execution_lane,
            "controlled_private_page_authority_ref": authority_ref,
            "controlled_private_page_authority_hash": authority_hash,
            "reason_codes": (
                (
                    "CONTROLLED_PRIVATE_PAGE_EXACT_PREPARATION_ONLY"
                    if self._execution_lane is LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
                    else "OFFICIAL_RESEARCH_EXECUTION_LANE"
                ),
            ),
            "research_provider_call_count": 0,
            "source_fetch_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
            "external_side_effect_count": 0,
        }
        digest = canonical_payload_hash(base)
        receipt = LiveResearchExecutionLaneReceiptV3(
            **base,
            lane_receipt_ref=f"live-research-execution-lane:{digest[:32]}",
            lane_receipt_hash=digest,
        )
        self._execution_lane_receipts[request.run_input.team_run_id] = receipt
        return receipt

    async def execute_role(
        self,
        request: LiveResearchRoleExecutionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        self.execution_requests.append(request)
        existing = self._entries.get(request.idempotency_key)
        if existing is not None:
            original, entry = existing
            if original != request:
                raise RuntimeError("role idempotency key was reused with different input")
            return entry

        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        business_decision = (
            LiveResearchBusinessDecisionV1.ALLOW
            if request.role == LiveResearchTeamRoleV1.RISK_REVIEWER
            else LiveResearchBusinessDecisionV1.PROCEED
        )
        entry = LiveResearchRoleTimelineEntryV1(
            role=request.role,
            work_item_ref=request.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=(request.role_ordinal * 2) - 1,
            completed_ordinal=request.role_ordinal * 2,
            business_decision=business_decision,
            reason_codes=("IN_MEMORY_ROLE_EXECUTION_RECEIPT",),
            model_request_count=1,
            artifact_ref=f"agent-artifact:{request.role.value.lower()}:{digest}",
            application_ref=f"artifact-application:{request.role.value.lower()}:{digest}",
            research_provider_call_count=self._research_provider_calls_by_role.get(
                request.role,
                0,
            ),
        )
        self._entries[request.idempotency_key] = (request, entry)
        return entry

    async def load_agent_input(
        self,
        request: LiveResearchAgentInputLoadRequestV2,
    ) -> LiveResearchAgentExecutionInputV2:
        self.agent_input_requests.append(request)
        lineage = self._agent_lineage(request)
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER:
            if request.search_stage_receipt_ref is None:
                raise RuntimeError("SourceVerifier bridge requires a Search-stage receipt")
            if (
                len(request.search_run_refs) != 1
                or len(request.candidate_observation_refs) != 1
                or len(request.evidence_index_preparation_refs) != 1
            ):
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="DEFER",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        reason_codes=("SOURCE_VERIFIER_SINGLE_CANDIDATE_BRIDGE_NOT_READY",),
                        wake_event_type="SOURCE_VERIFIER_SINGLE_CANDIDATE_INPUT_READY",
                    ),
                )
            child_input = self._source_verifier_run_input
            if child_input is None:
                return LiveResearchAgentExecutionInputV2(
                    role=request.role,
                    source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                        lineage=lineage,
                        decision="DEFER",
                        search_stage_receipt_ref=request.search_stage_receipt_ref,
                        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED",),
                        wake_event_type="FETCH_VERIFIED_EVIDENCE_INDEX_READY",
                    ),
                )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                source_verifier_bridge=LiveSourceVerifierChildBridgeV2(
                    lineage=lineage,
                    decision="READY",
                    search_stage_receipt_ref=request.search_stage_receipt_ref,
                    selected_search_run_ref=request.search_run_refs[0],
                    selected_candidate_observation_ref=request.candidate_observation_refs[0],
                    selected_evidence_index_preparation_ref=(
                        request.evidence_index_preparation_refs[0]
                    ),
                    source_verifier_run_input=child_input,
                    reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_BRIDGE_READY",),
                ),
            )

        if request.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST:
            digest = hashlib.sha256(
                f"{request.team_run_id}:{request.subject_ref}".encode()
            ).hexdigest()[:24]
            candidates = (
                SafeProductCandidateProjectionV2(
                    catalog_product_ref=f"catalog-product:{digest}:a",
                    product_snapshot_ref=f"product-snapshot:{digest}:a",
                    product_snapshot_hash=request.subject_content_hash,
                    promotion_assessment_ref=f"promotion-assessment:{digest}:a",
                    promotion_assessment_hash="c" * 64,
                    product_name="industrial component A",
                    product_category="precision industrial component",
                    verified_application_facts=(),
                    supported_application_inferences=("industrial motion equipment",),
                    evidence_refs=(f"catalog-evidence:{digest}:a",),
                ),
                SafeProductCandidateProjectionV2(
                    catalog_product_ref=f"catalog-product:{digest}:b",
                    product_snapshot_ref=f"product-snapshot:{digest}:b",
                    product_snapshot_hash="d" * 64,
                    promotion_assessment_ref=f"promotion-assessment:{digest}:b",
                    promotion_assessment_hash="e" * 64,
                    product_name="industrial component B",
                    product_category="precision fluid-system component",
                    verified_application_facts=(
                        "industrial fluid equipment",
                        "industrial lubrication equipment",
                    ),
                    supported_application_inferences=(),
                    approved_claim_refs=(f"approved-claim:{digest}:b",),
                    evidence_refs=(
                        f"catalog-evidence:{digest}:b:1",
                        f"catalog-evidence:{digest}:b:2",
                    ),
                ),
            )
            self._safe_candidate_projections = candidates
            self._allowed_target_account_types = (
                "industrial equipment manufacturer",
                "downstream equipment manufacturer",
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                portfolio_strategist_input=LivePortfolioStrategistInputV2(
                    lineage=lineage,
                    candidate_projections=candidates,
                    candidate_projection_hashes=tuple(
                        canonical_live_research_agent_hash(candidate) for candidate in candidates
                    ),
                    allowed_regions=("CN-JS",),
                    allowed_target_account_types=self._allowed_target_account_types,
                    blocked_industries=(),
                    mandate_scope_codes=("READ_ONLY_RESEARCH_WITHIN_MANDATE",),
                    mandate_unknown_codes=("ACCOUNT_DEMAND_UNKNOWN",),
                    safety_risk_codes=("MAKE_OR_BUY_REQUIRES_VERIFICATION",),
                    required_exclusion_terms=("component supplier", "trading company"),
                ),
            )

        hypothesis = self._agent_proposals.get(LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST)
        if not isinstance(hypothesis, LiveHypothesisProposalV2):
            raise RuntimeError("PortfolioStrategist hypothesis was not persisted before handoff")
        hypothesis_hash = canonical_live_research_agent_hash(hypothesis)
        hypothesis_artifact_ref = self._agent_artifact_refs[
            LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST
        ]
        if request.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                market_researcher_input=LiveMarketResearcherInputV2(
                    lineage=lineage,
                    hypothesis_artifact_ref=hypothesis_artifact_ref,
                    hypothesis_proposal=hypothesis,
                    hypothesis_proposal_hash=hypothesis_hash,
                    research_policy_ceiling=self._market_research_fit,
                    allowed_target_account_types=self._allowed_target_account_types,
                    blocked_industries=(),
                    catalog_application_evidence_refs=hypothesis.supporting_evidence_refs,
                    policy_reason_codes=("READ_ONLY_MARKET_RESEARCH_WITHIN_MANDATE",),
                    market_unknown_codes=("BUYER_SIGNAL_UNKNOWN",),
                ),
            )

        market_review = self._agent_proposals.get(LiveResearchTeamRoleV1.MARKET_RESEARCHER)
        if not isinstance(market_review, MarketResearchReviewV2):
            raise RuntimeError("MarketResearcher review was not persisted before handoff")
        market_review_hash = canonical_live_research_agent_hash(market_review)
        market_review_artifact_ref = self._agent_artifact_refs[
            LiveResearchTeamRoleV1.MARKET_RESEARCHER
        ]
        if request.role == LiveResearchTeamRoleV1.GROWTH_LEAD:
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                growth_lead_input=LiveGrowthLeadInputV2(
                    lineage=lineage,
                    hypothesis_artifact_ref=hypothesis_artifact_ref,
                    hypothesis_proposal=hypothesis,
                    hypothesis_proposal_hash=hypothesis_hash,
                    market_review_artifact_ref=market_review_artifact_ref,
                    market_research_review=market_review,
                    market_research_review_hash=market_review_hash,
                    deterministic_selection_decision=self._growth_lead_decision,
                    allowed_regions=hypothesis.geographic_regions,
                    allowed_target_account_types=self._allowed_target_account_types,
                    blocked_industries=(),
                    deterministic_reason_codes=("HYPOTHESIS_WITHIN_MANDATE_SELECTED",),
                ),
            )

        if request.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
            selection = self._agent_proposals.get(LiveResearchTeamRoleV1.GROWTH_LEAD)
            if not isinstance(selection, GrowthLeadSelectionV2):
                raise RuntimeError("GrowthLead selection was not persisted before discovery")
            if not self._safe_candidate_projections:
                raise RuntimeError("safe product projection was not retained for discovery")
            selected_candidate = next(
                (
                    candidate
                    for candidate in self._safe_candidate_projections
                    if candidate.product_snapshot_ref == hypothesis.product_snapshot_ref
                ),
                None,
            )
            if selected_candidate is None:
                raise RuntimeError("selected hypothesis escaped the safe candidate closure")
            selected_ref = hypothesis.proposal_ref
            selected_hash = hypothesis_hash
            product_terms = tuple(
                dict.fromkeys(
                    (
                        selected_candidate.product_name,
                        selected_candidate.product_category,
                    )
                )
            )
            role_input = LiveAccountResearcherInputV2(
                lineage=lineage,
                growth_lead_selection=selection,
                growth_lead_selection_hash=canonical_live_research_agent_hash(selection),
                selected_hypothesis_ref=selected_ref,
                selected_hypothesis_hash=selected_hash,
                product_snapshot_ref=hypothesis.product_snapshot_ref,
                product_snapshot_hash=hypothesis.product_snapshot_hash,
                product_terms=product_terms,
                application_terms=(hypothesis.application_scenario,),
                direct_account_role_terms=(market_review.recommended_target_account_type,),
                negative_terms=hypothesis.exclusion_terms,
                allowed_regions=hypothesis.geographic_regions,
                allowed_account_types=(market_review.recommended_target_account_type,),
                language="en",
                allowed_source_types=(
                    AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
                    AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
                ),
                allowed_source_ids=(
                    "b2b-directory-public-web",
                    "cninfo-official-disclosure",
                ),
                query_intent_codes=("DIRECT_ACCOUNT_DISCOVERY",),
                max_pages_per_variant=1,
                max_calls_per_variant=1,
                max_cost_micros_per_variant=1,
                cursor_strategy="FIRST_PAGE_ONLY",
                evidence_goal_codes=("DIRECT_ACCOUNT_ROLE",),
                stop_condition_codes=("FIRST_PAGE_COMPLETED",),
                expected_unknown_codes=("BUYER_SIGNAL_UNKNOWN",),
                deduplication_key_version="legal-domain-dedup-v2",
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                account_researcher_input=role_input,
            )

        query_plan = self._agent_proposals.get(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER)
        if not isinstance(query_plan, AccountDiscoveryQueryPlanV2):
            raise RuntimeError("AccountResearcher QueryPlan was not persisted before review")
        if request.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
            risk_input = LiveQueryPlanRiskReviewerInputV2(
                lineage=lineage,
                query_plan=query_plan,
                query_plan_hash=canonical_live_research_agent_hash(query_plan),
                deterministic_gate_decision=self._query_plan_risk_decision,
                deterministic_reason_codes=("IN_MEMORY_READ_ONLY_PLAN_ADMITTED",),
            )
            return LiveResearchAgentExecutionInputV2(
                role=request.role,
                risk_reviewer_input=risk_input,
            )

        risk_review = self._agent_proposals.get(LiveResearchTeamRoleV1.RISK_REVIEWER)
        if not isinstance(risk_review, QueryPlanRiskReviewV2):
            raise RuntimeError("RiskReviewer proposal was not persisted before round strategy")
        source_ref = next(
            (
                ref
                for ref in request.predecessor_artifact_refs
                if ref
                not in {
                    self._agent_artifact_refs.get(LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER),
                    self._agent_artifact_refs.get(LiveResearchTeamRoleV1.RISK_REVIEWER),
                }
            ),
            next(
                iter(request.evidence_index_preparation_refs),
                "source-verification-summary:pending",
            ),
        )
        candidate_count = len(request.candidate_observation_refs)
        experiment_input = LiveExperimentManagerInputV2(
            lineage=lineage,
            metrics=RoundMetricsProjectionV2(
                metrics_ref="round-metrics:live-research-team",
                metrics_hash="d" * 64,
                round_number=1,
                raw_candidate_count=candidate_count,
                accepted_candidate_count=candidate_count,
                new_candidate_count=candidate_count,
                duplicate_candidate_count=0,
                verifier_terminal_count=0,
                verified_direct_account_count=0,
                active_buyer_signal_count=0,
                charged_cost_micros=0,
                provider_has_more=False,
                unresolved_gap_codes=(
                    "SOURCE_VERIFICATION_PENDING"
                    if candidate_count
                    else "NO_SEARCH_CANDIDATE_REFERENCES",
                ),
            ),
            query_plan_artifact_ref=self._agent_artifact_refs[
                LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER
            ],
            account_research_artifact_ref=(
                request.search_stage_receipt_ref
                or self._agent_artifact_refs[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER]
            ),
            source_verification_summary_ref=source_ref,
            search_stage_receipt_ref=request.search_stage_receipt_ref,
            search_run_refs=request.search_run_refs,
            candidate_observation_refs=request.candidate_observation_refs,
            source_locator_refs=request.source_locator_refs,
            evidence_index_preparation_refs=request.evidence_index_preparation_refs,
            max_rounds=1,
            remaining_cost_micros=0,
        )
        return LiveResearchAgentExecutionInputV2(
            role=request.role,
            experiment_manager_input=experiment_input,
        )

    async def persist_agent_proposal(
        self,
        request: LiveResearchAgentProposalWriteV2,
    ) -> LiveResearchAgentArtifactRefV2:
        self.agent_proposal_writes.append(request)
        existing = self._agent_artifact_receipts.get(request.idempotency_key)
        if existing is not None:
            if existing.proposal_hash != request.proposal_hash:
                raise RuntimeError("proposal idempotency key was reused with different payload")
            return existing
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        artifact_ref = f"agent-artifact:{request.role.value.lower()}:{digest}"
        receipt = LiveResearchAgentArtifactRefV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            role=request.role,
            work_item_ref=request.work_item_ref,
            artifact_ref=artifact_ref,
            proposal_hash=request.proposal_hash,
        )
        self._agent_proposals[request.role] = request.proposal
        self._agent_artifact_refs[request.role] = artifact_ref
        self._agent_artifact_receipts[request.idempotency_key] = receipt
        return receipt

    async def apply_agent_stage(
        self,
        request: LiveResearchAgentStageApplyRequestV2,
    ) -> LiveResearchAgentStageApplicationV2:
        self.agent_stage_applications.append(request)
        existing = self._agent_application_receipts.get(request.idempotency_key)
        if existing is not None:
            if (
                existing.artifact_ref != request.artifact_ref
                or existing.proposal_hash != request.proposal_hash
            ):
                raise RuntimeError("application key was reused with different Artifact")
            return existing
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        decision = LiveResearchBusinessDecisionV1.PROCEED
        if isinstance(request.proposal, MarketResearchReviewV2):
            decision = {
                MarketResearchFitV2.PROCEED: LiveResearchBusinessDecisionV1.PROCEED,
                MarketResearchFitV2.REVIEW: LiveResearchBusinessDecisionV1.REVIEW,
                MarketResearchFitV2.BLOCK: LiveResearchBusinessDecisionV1.BLOCK,
            }[request.proposal.research_fit]
        elif isinstance(request.proposal, GrowthLeadSelectionV2):
            decision = {
                GrowthLeadDecisionV2.SELECT: LiveResearchBusinessDecisionV1.PROCEED,
                GrowthLeadDecisionV2.REVIEW: LiveResearchBusinessDecisionV1.REVIEW,
                GrowthLeadDecisionV2.BLOCK: LiveResearchBusinessDecisionV1.BLOCK,
            }[request.proposal.decision]
        elif isinstance(request.proposal, QueryPlanRiskReviewV2):
            decision = LiveResearchBusinessDecisionV1(request.proposal.decision.value)
        elif isinstance(request.proposal, RoundStrategyProposalV2):
            decision = LiveResearchBusinessDecisionV1(request.proposal.action.value)
        receipt = LiveResearchAgentStageApplicationV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            role=request.role,
            work_item_ref=request.work_item_ref,
            artifact_ref=request.artifact_ref,
            proposal_hash=request.proposal_hash,
            application_ref=(f"artifact-application:{request.role.value.lower()}:{digest}"),
            business_decision=decision.value,
            reason_codes=("TYPED_AGENT_PROPOSAL_RECORDED_FOR_DETERMINISTIC_APPLICATION",),
        )
        self._agent_application_receipts[request.idempotency_key] = receipt
        return receipt

    async def execute_search_stage(
        self,
        request: LiveResearchSearchStageRequestV2,
    ) -> LiveResearchSearchStageReceiptV2:
        self.search_stage_requests.append(request)
        existing = self._search_stage_receipts.get(request.idempotency_key)
        if existing is not None:
            return existing
        admitted = (
            request.risk_decision == QueryPlanRiskDecisionV2.ALLOW
            and self._execution_lane is not LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY
        )
        if self._prepared_search_receipt is not None:
            receipt = self._prepared_search_receipt
            if (
                receipt.organization_id != request.organization_id
                or receipt.team_run_id != request.team_run_id
                or receipt.admitted != admitted
            ):
                raise RuntimeError("prepared Search receipt crossed the requested run scope")
            self._search_stage_receipts[request.idempotency_key] = receipt
            self.search_stage_receipts.append(receipt)
            return receipt
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()
        uuid_hex = f"{digest[:12]}4{digest[13:16]}8{digest[17:32]}"
        uuid_value = (
            f"{uuid_hex[:8]}-{uuid_hex[8:12]}-{uuid_hex[12:16]}-{uuid_hex[16:20]}-{uuid_hex[20:32]}"
        )
        receipt = LiveResearchSearchStageReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            search_stage_receipt_ref=f"search-stage-receipt:{digest[:32]}",
            admitted=admitted,
            exact_operation_stage_recorded=True,
            research_provider_call_count=0,
            search_run_refs=((f"search-run:{uuid_value}",) if admitted else ()),
            reason_codes=(
                "EXACT_OPERATION_SEARCH_STAGE_READY_NO_PROVIDER"
                if admitted
                else "EXACT_OPERATION_SEARCH_STAGE_BLOCKED_BY_RISK",
            ),
        )
        self._search_stage_receipts[request.idempotency_key] = receipt
        self.search_stage_receipts.append(receipt)
        return receipt

    async def record_role_disposition(
        self,
        request: LiveResearchRoleDispositionRequestV1,
    ) -> LiveResearchRoleTimelineEntryV1:
        self.disposition_requests.append(request)
        existing = self._entries.get(request.idempotency_key)
        if existing is not None:
            original, entry = existing
            if original != request:
                raise RuntimeError("role idempotency key was reused with different input")
            return entry

        entry = LiveResearchRoleTimelineEntryV1(
            role=request.role,
            work_item_ref=request.work_item_ref,
            disposition=request.disposition,
            started_ordinal=(request.role_ordinal * 2) - 1,
            completed_ordinal=request.role_ordinal * 2,
            business_decision=(
                LiveResearchBusinessDecisionV1.DEFER
                if request.disposition == LiveResearchRoleDispositionV1.DEFER
                else LiveResearchBusinessDecisionV1.BLOCK
            ),
            reason_codes=request.reason_codes,
            wake_event_type=request.wake_event_type,
            model_request_count=0,
        )
        self._entries[request.idempotency_key] = (request, entry)
        return entry

    async def finalize_run(
        self,
        result: LiveResearchTeamRunResultV1,
    ) -> LiveResearchTeamRunResultV1:
        self.finalization_calls.append(result)
        existing = self._results.get(result.team_run_id)
        if existing is not None:
            if existing != result:
                raise RuntimeError("TeamRun ref was reused with a different final result")
            return existing
        self._results[result.team_run_id] = result
        return result

    async def complete_exact_preparation(
        self,
        request: LiveResearchExactPreparationCompletionRequestV3,
    ) -> LiveResearchTeamRunResultV1:
        self.exact_preparation_completion_calls.append(request)
        if self._execution_lane is not LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY:
            raise RuntimeError("ordinary execution lane cannot use exact-preparation completion")
        existing = self._results.get(request.run_input.team_run_id)
        if existing is not None:
            return existing
        suffix = tuple(
            LiveResearchRoleTimelineEntryV1(
                role=item.role,
                work_item_ref=item.work_item_ref,
                disposition=LiveResearchRoleDispositionV1.DEFER,
                started_ordinal=(ordinal * 2) - 1,
                completed_ordinal=ordinal * 2,
                business_decision=LiveResearchBusinessDecisionV1.DEFER,
                reason_codes=("EXACT_PREPARATION_ONLY_HANDOFF_REQUIRED",),
                wake_event_type="EXACT_PREPARATION_HANDOFF_READY",
                model_request_count=0,
            )
            for ordinal, item in enumerate(request.run_input.role_work_items[5:], start=6)
        )
        entries = (*request.completed_prefix, *suffix)
        result = LiveResearchTeamRunResultV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            admission=self._admissions[request.run_input.team_run_id][1],
            timeline=LiveResearchTeamTimelineV1(
                entries=entries,
                model_request_count=sum(item.model_request_count for item in entries),
                research_provider_call_count=0,
            ),
            outcome=LiveResearchTeamOutcomeV1.NOOP,
            reason_codes=("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",),
        )
        self._results[request.run_input.team_run_id] = result
        return result

    async def terminalize_run(
        self,
        request: LiveResearchTeamTerminalRequestV2,
    ) -> LiveResearchTeamTerminalReceiptV2:
        self.terminalization_calls.append(request)
        existing = self._terminal_receipts.get(request.run_input.team_run_id)
        if existing is not None:
            return existing.model_copy(update={"newly_terminalized": False})
        completed = self._results.get(request.run_input.team_run_id)
        if completed is not None:
            receipt = LiveResearchTeamTerminalReceiptV2(
                organization_id=request.run_input.organization_id,
                team_run_id=request.run_input.team_run_id,
                persisted_team_run=True,
                final_status="COMPLETED",
                terminal_work_item_count=9,
                newly_terminalized=False,
            )
        else:
            persisted = request.run_input.team_run_id in self._admissions
            receipt = LiveResearchTeamTerminalReceiptV2(
                organization_id=request.run_input.organization_id,
                team_run_id=request.run_input.team_run_id,
                persisted_team_run=persisted,
                final_status=request.requested_status.value,
                terminal_work_item_count=9 if persisted else 0,
                newly_terminalized=persisted,
                error_code=request.error_code,
            )
        self._terminal_receipts[request.run_input.team_run_id] = receipt
        return receipt


__all__ = [
    "InMemoryLiveResearchTeamRuntimePortV1",
    "LiveResearchTeamRuntimeActivitiesV1",
    "LiveResearchTeamRuntimePortV1",
]
