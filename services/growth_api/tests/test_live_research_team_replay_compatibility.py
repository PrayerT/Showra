from __future__ import annotations

import pytest
from temporalio import workflow
from temporalio.common import VersioningBehavior

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    GrowthLeadSelectionV2,
    MarketResearchReviewV2,
    QueryPlanRiskReviewV2,
    RoundStrategyProposalV2,
)
from growth_runtime.live_research_team_agents import LIVE_RESEARCH_PROPOSAL_AGENTS_V2
from growth_runtime.live_research_team_contracts import LiveResearchTeamRoleV1
from growth_runtime.live_research_team_names import (
    LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
    LIVE_RESEARCH_TEAM_WORKFLOW_V2,
)
from growth_runtime.live_research_team_replay_compatibility import (
    FULL_AGENT_OUTPUT_PROFILE_V2,
    LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2,
    SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
    SEMANTIC_MARKET_ACCOUNT_PROFILE_V2,
    SEMANTIC_MARKET_PROFILE_V2,
    SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2,
    LiveResearchReplayOutputContractV2,
    LiveResearchTeamRunReplayCompatibilityWorkflowV2,
    UnsupportedLiveResearchTeamReplayBuildV2,
    _historical_output_type_v2,
    live_research_team_replay_profile_v2,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV2


@pytest.mark.parametrize(
    ("build_id", "expected_profile"),
    [
        ("live-research-team-v2-47d14d08b39c9b50", FULL_AGENT_OUTPUT_PROFILE_V2),
        ("live-research-team-v2-1f1fdd12a6f93ad1", FULL_AGENT_OUTPUT_PROFILE_V2),
        ("live-research-team-v2-8943bf81ad4d9e90", FULL_AGENT_OUTPUT_PROFILE_V2),
        ("live-research-team-v2-51a72755d1d3ab2c", FULL_AGENT_OUTPUT_PROFILE_V2),
        ("live-research-team-v2-8b3f91be6713bd60", FULL_AGENT_OUTPUT_PROFILE_V2),
        ("live-research-team-v2-7e7b160fbffe9113", SEMANTIC_MARKET_PROFILE_V2),
        ("live-research-team-v2-021da6c9a03e934c", SEMANTIC_MARKET_PROFILE_V2),
        (
            "live-research-team-v2-3c9ea13f7b1a31d9",
            SEMANTIC_MARKET_ACCOUNT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-b972f9778d5f6ca9",
            SEMANTIC_MARKET_ACCOUNT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-b346b0899a7b77ba",
            SEMANTIC_MARKET_ACCOUNT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-86677dbbaa92c07d",
            SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-b3af5cbd46a046e8",
            SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-72ee0b69a0283023",
            SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-d9c3bca029f1833e",
            SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2,
        ),
        (
            "live-research-team-v2-9376130ed4ccc2e9",
            SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2,
        ),
    ],
)
def test_exact_pinned_build_registry_selects_historical_output_contract(
    build_id,
    expected_profile,
) -> None:
    assert (
        live_research_team_replay_profile_v2(
            deployment_name=LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
            build_id=build_id,
        )
        is expected_profile
    )


def test_replay_registry_is_complete_for_observed_builds_and_immutable() -> None:
    assert len(LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2) == 15
    assert {
        build_id
        for build_id, profile in LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2.items()
        if profile.risk is LiveResearchReplayOutputContractV2.SEMANTIC
    } == {
        "live-research-team-v2-d9c3bca029f1833e",
        "live-research-team-v2-9376130ed4ccc2e9",
    }
    with pytest.raises(TypeError):
        LIVE_RESEARCH_TEAM_REPLAY_PROFILES_V2["unknown"] = (  # type: ignore[index]
            SEMANTIC_AGENT_OUTPUT_PROFILE_V2
        )


@pytest.mark.parametrize(
    ("deployment_name", "build_id"),
    [
        ("showra-growth-live-research-team-v1", "live-research-team-v2-47d14d08b39c9b50"),
        (LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2, "live-research-team-v2-unknown"),
        (LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2, ""),
    ],
)
def test_replay_registry_fails_closed_for_unknown_identity(
    deployment_name,
    build_id,
) -> None:
    with pytest.raises(UnsupportedLiveResearchTeamReplayBuildV2):
        live_research_team_replay_profile_v2(
            deployment_name=deployment_name,
            build_id=build_id,
        )


def test_full_profile_uses_original_domain_dtos_and_disables_later_growth_repair() -> None:
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.MARKET_RESEARCHER,
            profile=FULL_AGENT_OUTPUT_PROFILE_V2,
        )
        is MarketResearchReviewV2
    )
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
            profile=FULL_AGENT_OUTPUT_PROFILE_V2,
        )
        is AccountDiscoveryQueryPlanV2
    )
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
            profile=FULL_AGENT_OUTPUT_PROFILE_V2,
        )
        is RoundStrategyProposalV2
    )
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.RISK_REVIEWER,
            profile=FULL_AGENT_OUTPUT_PROFILE_V2,
        )
        is QueryPlanRiskReviewV2
    )
    legacy_growth_output = _historical_output_type_v2(
        role=LiveResearchTeamRoleV1.GROWTH_LEAD,
        profile=FULL_AGENT_OUTPUT_PROFILE_V2,
    )
    assert legacy_growth_output is not GrowthLeadSelectionV2
    assert issubclass(legacy_growth_output, GrowthLeadSelectionV2)


def test_pre_risk_semantic_profile_preserves_historical_full_risk_review() -> None:
    for role in (
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
        LiveResearchTeamRoleV1.GROWTH_LEAD,
    ):
        assert (
            _historical_output_type_v2(
                role=role,
                profile=SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
            )
            is None
        )
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.RISK_REVIEWER,
            profile=SEMANTIC_AGENT_OUTPUT_PROFILE_V2,
        )
        is QueryPlanRiskReviewV2
    )


def test_semantic_risk_profile_keeps_current_agent_output_type() -> None:
    assert (
        _historical_output_type_v2(
            role=LiveResearchTeamRoleV1.RISK_REVIEWER,
            profile=SEMANTIC_RISK_AGENT_OUTPUT_PROFILE_V2,
        )
        is None
    )


def test_replay_workflow_has_same_temporal_type_but_is_not_a_worker_workflow() -> None:
    definition = workflow._Definition.must_from_class(
        LiveResearchTeamRunReplayCompatibilityWorkflowV2
    )
    assert definition.name == LIVE_RESEARCH_TEAM_WORKFLOW_V2
    assert definition.versioning_behavior == VersioningBehavior.PINNED
    assert (
        LiveResearchTeamRunReplayCompatibilityWorkflowV2.__pydantic_ai_agents__
        == LIVE_RESEARCH_PROPOSAL_AGENTS_V2
    )
    assert LiveResearchTeamRunReplayCompatibilityWorkflowV2 is not LiveResearchTeamRunWorkflowV2
