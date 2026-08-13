"""Closed-history replay compatibility for LIVE research TeamRun V2.

This module is deliberately replay-only.  Production Workers must continue to
register :class:`LiveResearchTeamRunWorkflowV2`; this class exists so the
operational replay gate can decode histories written before the proposal
Agents moved from full domain DTOs to semantic-only outputs.

Temporal patch markers cannot be added retroactively: every history written
before a new ``workflow.patched`` call observes that patch as absent.  The
frozen registry below therefore selects the historical output contract by the
exact pinned Worker deployment/build carried by each history.  Unknown builds
fail closed instead of falling back to the current contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
    from pydantic_ai.usage import UsageLimits

    from . import live_research_team_workflows as current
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
        materialize_account_discovery_query_plan_v2,
        materialize_market_research_review_v2,
        materialize_query_plan_risk_review_v2,
        materialize_round_strategy_proposal_v2,
    )
    from .live_research_team_contracts import (
        LiveResearchRoleDirectiveV1,
        LiveResearchRoleDispositionV1,
        LiveResearchRoleTimelineEntryV1,
        LiveResearchTeamRoleV1,
        LiveResearchTeamRunInputV1,
        LiveResearchTeamRunResultV1,
    )
    from .live_research_team_names import (
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
        LIVE_RESEARCH_TEAM_WORKFLOW_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    )


class LiveResearchReplayOutputContractV2(StrEnum):
    FULL = "FULL"
    SEMANTIC = "SEMANTIC"


@dataclass(frozen=True, slots=True)
class LiveResearchTeamReplayProfileV2:
    market: LiveResearchReplayOutputContractV2
    account: LiveResearchReplayOutputContractV2
    risk: LiveResearchReplayOutputContractV2
    experiment: LiveResearchReplayOutputContractV2
    growth_lead_output_repair: bool


FULL_AGENT_OUTPUT_PROFILE_V2 = LiveResearchTeamReplayProfileV2(
    market=LiveResearchReplayOutputContractV2.FULL,
    account=LiveResearchReplayOutputContractV2.FULL,
    risk=LiveResearchReplayOutputContractV2.FULL,
    experiment=LiveResearchReplayOutputContractV2.FULL,
    growth_lead_output_repair=False,
)
SEMANTIC_MARKET_PROFILE_V2 = LiveResearchTeamReplayProfileV2(
    market=LiveResearchReplayOutputContractV2.SEMANTIC,
    account=LiveResearchReplayOutputContractV2.FULL,
    risk=LiveResearchReplayOutputContractV2.FULL,
    experiment=LiveResearchReplayOutputContractV2.FULL,
    growth_lead_output_repair=False,
)
SEMANTIC_MARKET_ACCOUNT_PROFILE_V2 = LiveResearchTeamReplayProfileV2(
    market=LiveResearchReplayOutputContractV2.SEMANTIC,
    account=LiveResearchReplayOutputContractV2.SEMANTIC,
    risk=LiveResearchReplayOutputContractV2.FULL,
    experiment=LiveResearchReplayOutputContractV2.FULL,
    growth_lead_output_repair=False,
)
SEMANTIC_AGENT_OUTPUT_PROFILE_V2 = LiveResearchTeamReplayProfileV2(
    market=LiveResearchReplayOutputContractV2.SEMANTIC,
    account=LiveResearchReplayOutputContractV2.SEMANTIC,
    # RiskReviewer still returned the full durable review in every build
    # currently registered below.  Keep that historical boundary explicit even
    # though the other migrated roles were already semantic-only.
    risk=LiveResearchReplayOutputContractV2.FULL,
    experiment=LiveResearchReplayOutputContractV2.SEMANTIC,
    growth_lead_output_repair=True,
)
SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2 = LiveResearchTeamReplayProfileV2(
    market=LiveResearchReplayOutputContractV2.SEMANTIC,
    account=LiveResearchReplayOutputContractV2.SEMANTIC,
    risk=LiveResearchReplayOutputContractV2.SEMANTIC,
    experiment=LiveResearchReplayOutputContractV2.SEMANTIC,
    growth_lead_output_repair=True,
)


# These are immutable pinned builds observed on TeamRun V2 histories, plus the
# exact current release build whose output contract is already frozen.  Passing
# a history whose build is not listed here would silently guess at a model-
# output contract, so it is intentionally rejected.
LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2: Final[Mapping[str, LiveResearchTeamReplayProfileV2]] = (
    MappingProxyType(
        {
            # Full Market/Account/Experiment output era.
            "live-research-team-v2-47d14d08b39c9b50": FULL_AGENT_OUTPUT_PROFILE_V2,
            "live-research-team-v2-1f1fdd12a6f93ad1": FULL_AGENT_OUTPUT_PROFILE_V2,
            "live-research-team-v2-8943bf81ad4d9e90": FULL_AGENT_OUTPUT_PROFILE_V2,
            "live-research-team-v2-51a72755d1d3ab2c": FULL_AGENT_OUTPUT_PROFILE_V2,
            "live-research-team-v2-8b3f91be6713bd60": FULL_AGENT_OUTPUT_PROFILE_V2,
            # Semantic Market, full Account/Experiment era.
            "live-research-team-v2-7e7b160fbffe9113": SEMANTIC_MARKET_PROFILE_V2,
            "live-research-team-v2-021da6c9a03e934c": SEMANTIC_MARKET_PROFILE_V2,
            # Semantic Market/Account, full Experiment era.
            "live-research-team-v2-3c9ea13f7b1a31d9": (SEMANTIC_MARKET_ACCOUNT_PROFILE_V2),
            "live-research-team-v2-b972f9778d5f6ca9": (SEMANTIC_MARKET_ACCOUNT_PROFILE_V2),
            "live-research-team-v2-b346b0899a7b77ba": (SEMANTIC_MARKET_ACCOUNT_PROFILE_V2),
            # First observed build whose three migrated roles are semantic-only.
            "live-research-team-v2-86677dbbaa92c07d": (SEMANTIC_AGENT_OUTPUT_PROFILE_V2),
            # Observed epoch-7 build with semantic Market/Account/Experiment
            # outputs while RiskReviewer still recorded the full review.
            "live-research-team-v2-b3af5cbd46a046e8": (SEMANTIC_AGENT_OUTPUT_PROFILE_V2),
            # Last observed pre-semantic-Risk build: the other migrated roles
            # were semantic, but RiskReviewer still recorded a full review.
            "live-research-team-v2-72ee0b69a0283023": (SEMANTIC_AGENT_OUTPUT_PROFILE_V2),
            # First build whose RiskReviewer model boundary is semantic-only.
            "live-research-team-v2-d9c3bca029f1833e": (SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2),
            # Observed PREP_ONLY build with the same semantic RiskReviewer
            # boundary.  Its history records the exact-preparation V3 patch
            # before the first role input Activity; leaving this exact build
            # unknown shifts fail-closed replay onto a timer at that event.
            "live-research-team-v2-9376130ed4ccc2e9": (SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2),
        }
    )
)


class UnsupportedLiveResearchTeamReplayBuildV2(ValueError):
    """The history does not have an explicitly frozen replay contract."""


def live_research_team_replay_profile_v2(
    *,
    deployment_name: str,
    build_id: str,
) -> LiveResearchTeamReplayProfileV2:
    if deployment_name != LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2:
        raise UnsupportedLiveResearchTeamReplayBuildV2(
            "unsupported LIVE research Team replay deployment: "
            f"deployment={deployment_name or '<missing>'}"
        )
    try:
        return LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2[build_id]
    except KeyError as exc:
        raise UnsupportedLiveResearchTeamReplayBuildV2(
            "unsupported LIVE research Team replay build: "
            f"deployment={deployment_name} build={build_id or '<missing>'}"
        ) from exc


class _LegacyGrowthLeadSelectionWithoutRepairV2(GrowthLeadSelectionV2):
    """Same JSON shape with a distinct identity to bypass a later repair hook."""


def _workflow_replay_profile_v2() -> LiveResearchTeamReplayProfileV2:
    deployment = workflow.info().get_current_deployment_version()
    if deployment is None:
        raise ApplicationError(
            "LIVE research Team replay history has no pinned deployment version",
            type="UnsupportedLiveResearchTeamReplayBuildV2",
            non_retryable=True,
        )
    try:
        return live_research_team_replay_profile_v2(
            deployment_name=deployment.deployment_name,
            build_id=deployment.build_id,
        )
    except UnsupportedLiveResearchTeamReplayBuildV2 as exc:
        raise ApplicationError(
            str(exc),
            type="UnsupportedLiveResearchTeamReplayBuildV2",
            non_retryable=True,
        ) from exc


def _historical_output_type_v2(
    *,
    role: LiveResearchTeamRoleV1,
    profile: LiveResearchTeamReplayProfileV2,
) -> type[Any] | None:
    if (
        role == LiveResearchTeamRoleV1.MARKET_RESEARCHER
        and profile.market == LiveResearchReplayOutputContractV2.FULL
    ):
        return MarketResearchReviewV2
    if (
        role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER
        and profile.account == LiveResearchReplayOutputContractV2.FULL
    ):
        return AccountDiscoveryQueryPlanV2
    if (
        role == LiveResearchTeamRoleV1.RISK_REVIEWER
        and profile.risk == LiveResearchReplayOutputContractV2.FULL
    ):
        return QueryPlanRiskReviewV2
    if (
        role == LiveResearchTeamRoleV1.EXPERIMENT_MANAGER
        and profile.experiment == LiveResearchReplayOutputContractV2.FULL
    ):
        return RoundStrategyProposalV2
    if role == LiveResearchTeamRoleV1.GROWTH_LEAD and not profile.growth_lead_output_repair:
        return _LegacyGrowthLeadSelectionWithoutRepairV2
    return None


@workflow.defn(
    name=LIVE_RESEARCH_TEAM_WORKFLOW_V2,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveResearchTeamRunReplayCompatibilityWorkflowV2(
    PydanticAIWorkflow,
    current._LiveResearchTeamRunWorkflowBase,
):
    """Replay-only TeamRun V2 with an exact historical Agent contract registry."""

    __pydantic_ai_agents__ = LIVE_RESEARCH_PROPOSAL_AGENTS_V2
    typed_proposal_agents_enabled = True
    terminalization_enabled = True

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchTeamRunInputV1,
    ) -> LiveResearchTeamRunResultV1:
        return await self._run(run_input)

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
        profile = _workflow_replay_profile_v2()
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
        historical_output_type = _historical_output_type_v2(
            role=execution_input.role,
            profile=profile,
        )
        run_kwargs: dict[str, Any] = {
            "usage_limits": UsageLimits(request_limit=1, tool_calls_limit=0)
        }
        if historical_output_type is not None:
            run_kwargs["output_type"] = historical_output_type
        agent_result = await agent.run(prompt, **run_kwargs)
        if agent_result.usage.requests != 1 or agent_result.usage.tool_calls != 0:
            raise ApplicationError(
                "LIVE research Agent exceeded the one-request/no-tool boundary",
                type="LiveResearchAgentUsageBoundaryViolated",
                non_retryable=True,
            )
        raw_output = agent_result.output
        if execution_input.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER:
            if isinstance(raw_output, MarketResearchReviewV2):
                proposal = raw_output
            elif isinstance(raw_output, MarketResearchSemanticDecisionV2):
                assert execution_input.market_researcher_input is not None
                proposal = materialize_market_research_review_v2(
                    execution_input.market_researcher_input,
                    raw_output,
                )
            else:
                raise ApplicationError(
                    "MarketResearcher returned an unsupported historical output",
                    type="LiveResearchAgentOutputBoundaryViolated",
                    non_retryable=True,
                )
        elif execution_input.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER:
            if isinstance(raw_output, AccountDiscoveryQueryPlanV2):
                proposal = raw_output
            elif isinstance(raw_output, AccountResearchSemanticDecisionV2):
                assert execution_input.account_researcher_input is not None
                try:
                    proposal = materialize_account_discovery_query_plan_v2(
                        execution_input.account_researcher_input,
                        raw_output,
                    )
                except ValueError as exc:
                    raise ApplicationError(
                        "AccountResearcher strategy escaped the frozen query policy",
                        type="LiveResearchAgentOutputBoundaryViolated",
                        non_retryable=True,
                    ) from exc
            else:
                raise ApplicationError(
                    "AccountResearcher returned an unsupported historical output",
                    type="LiveResearchAgentOutputBoundaryViolated",
                    non_retryable=True,
                )
        elif execution_input.role == LiveResearchTeamRoleV1.RISK_REVIEWER:
            if isinstance(raw_output, QueryPlanRiskReviewV2):
                proposal = raw_output
            elif isinstance(raw_output, QueryPlanRiskSemanticDecisionV2):
                assert execution_input.risk_reviewer_input is not None
                proposal = materialize_query_plan_risk_review_v2(
                    execution_input.risk_reviewer_input,
                    raw_output,
                )
            else:
                raise ApplicationError(
                    "RiskReviewer returned an unsupported historical output",
                    type="LiveResearchAgentOutputBoundaryViolated",
                    non_retryable=True,
                )
        elif execution_input.role == LiveResearchTeamRoleV1.EXPERIMENT_MANAGER:
            if isinstance(raw_output, RoundStrategyProposalV2):
                proposal = raw_output
            elif isinstance(raw_output, RoundStrategySemanticDecisionV2):
                assert execution_input.experiment_manager_input is not None
                proposal = materialize_round_strategy_proposal_v2(
                    execution_input.experiment_manager_input,
                    raw_output,
                )
            else:
                raise ApplicationError(
                    "ExperimentManager returned an unsupported historical output",
                    type="LiveResearchAgentOutputBoundaryViolated",
                    non_retryable=True,
                )
        else:
            proposal = raw_output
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


__all__ = [
    "LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2",
    "LiveResearchReplayOutputContractV2",
    "LiveResearchTeamReplayProfileV2",
    "LiveResearchTeamRunReplayCompatibilityWorkflowV2",
    "UnsupportedLiveResearchTeamReplayBuildV2",
    "live_research_team_replay_profile_v2",
]
