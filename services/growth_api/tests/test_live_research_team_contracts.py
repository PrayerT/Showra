from __future__ import annotations

import pytest
from pydantic import ValidationError

from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchBusinessDecisionV1,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRunAdmissionV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTimelineV1,
)


def _work_item_ref(role: str) -> str:
    return f"team-work-item:live-team:{role.lower()}"


def _run_input() -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:live-team-tests",
        team_id="company-growth-team:live-team-tests",
        runtime_binding_id="runtime-binding:live-team-tests",
        team_run_id="team-run:live-team-tests",
        activation_epoch=1,
        binding_generation=1,
        mandate_ref="growth-mandate:live-team-tests",
        mandate_version=1,
        mandate_content_hash="a" * 64,
        subject_ref="product-market-hypothesis:live-team-tests",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=_work_item_ref(role.value),
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _entry(*, ordinal: int, disposition: LiveResearchRoleDispositionV1):
    role = LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[ordinal - 1]
    common = {
        "role": role,
        "work_item_ref": _work_item_ref(role.value),
        "disposition": disposition,
        "started_ordinal": ordinal * 2 - 1,
        "completed_ordinal": ordinal * 2,
        "reason_codes": (f"{disposition.value}_BY_DETERMINISTIC_GATE",),
    }
    if disposition == LiveResearchRoleDispositionV1.RUN:
        return LiveResearchRoleTimelineEntryV1(
            **common,
            business_decision=LiveResearchBusinessDecisionV1.PROCEED,
            model_request_count=1,
            artifact_ref=f"agent-artifact:live-team:{role.value.lower()}",
            application_ref=f"artifact-application:live-team:{role.value.lower()}",
            research_provider_call_count=(1 if role.value == "ACCOUNT_RESEARCHER" else 0),
        )
    if disposition == LiveResearchRoleDispositionV1.DEFER:
        return LiveResearchRoleTimelineEntryV1(
            **common,
            business_decision=LiveResearchBusinessDecisionV1.DEFER,
            wake_event_type="UPSTREAM_REQUIREMENTS_CHANGED",
            model_request_count=0,
        )
    return LiveResearchRoleTimelineEntryV1(
        **common,
        business_decision=LiveResearchBusinessDecisionV1.BLOCK,
        model_request_count=0,
    )


def test_run_input_freezes_all_nine_roles_in_consulting_handoff_order() -> None:
    run_input = _run_input()

    assert tuple(item.role for item in run_input.role_work_items) == (
        "PORTFOLIO_STRATEGIST",
        "MARKET_RESEARCHER",
        "GROWTH_LEAD",
        "ACCOUNT_RESEARCHER",
        "RISK_REVIEWER",
        "SOURCE_VERIFIER",
        "EXPERIMENT_MANAGER",
        "CONTENT_SPECIALIST",
        "ENGAGEMENT_AGENT",
    )


def test_missing_or_reordered_role_is_rejected() -> None:
    document = _run_input().model_dump(mode="json")
    document["role_work_items"][4], document["role_work_items"][5] = (
        document["role_work_items"][5],
        document["role_work_items"][4],
    )

    with pytest.raises(ValidationError, match="canonical order"):
        LiveResearchTeamRunInputV1.model_validate(document)


def test_deferred_and_blocked_roles_cannot_fabricate_agent_artifacts() -> None:
    with pytest.raises(ValidationError, match="must not fabricate"):
        LiveResearchRoleTimelineEntryV1(
            role="CONTENT_SPECIALIST",
            work_item_ref=_work_item_ref("CONTENT_SPECIALIST"),
            disposition="DEFER",
            started_ordinal=15,
            completed_ordinal=16,
            business_decision="DEFER",
            reason_codes=("WAITING_FOR_QUALIFICATION",),
            wake_event_type="QUALIFICATION_UPDATED",
            model_request_count=0,
            artifact_ref="agent-artifact:fabricated",
        )


def test_agent_can_run_successfully_while_business_decision_is_block() -> None:
    entry = LiveResearchRoleTimelineEntryV1(
        role="RISK_REVIEWER",
        work_item_ref=_work_item_ref("RISK_REVIEWER"),
        disposition="RUN",
        started_ordinal=9,
        completed_ordinal=10,
        business_decision="BLOCK",
        reason_codes=("SOURCE_POLICY_BLOCKED",),
        model_request_count=1,
        artifact_ref="agent-artifact:risk-review",
        application_ref="artifact-application:risk-review",
    )

    assert entry.disposition == LiveResearchRoleDispositionV1.RUN
    assert entry.business_decision == LiveResearchBusinessDecisionV1.BLOCK


def test_meihu_read_only_research_shape_keeps_downstream_roles_visible() -> None:
    entries = tuple(
        _entry(
            ordinal=ordinal,
            disposition=(
                LiveResearchRoleDispositionV1.RUN
                if ordinal <= 7
                else LiveResearchRoleDispositionV1.DEFER
            ),
        )
        for ordinal in range(1, 10)
    )
    timeline = LiveResearchTeamTimelineV1(
        entries=entries,
        model_request_count=7,
        research_provider_call_count=1,
    )

    assert len(timeline.entries) == 9
    assert timeline.entries[7].role.value == "CONTENT_SPECIALIST"
    assert timeline.entries[7].disposition == LiveResearchRoleDispositionV1.DEFER
    assert timeline.entries[8].role.value == "ENGAGEMENT_AGENT"
    assert timeline.entries[8].disposition == LiveResearchRoleDispositionV1.DEFER
    assert timeline.provider_send_count == 0
    assert timeline.customer_side_effect_count == 0


def test_rejected_team_admission_cannot_mark_any_role_run() -> None:
    directives = tuple(
        LiveResearchRoleDirectiveV1(
            role=role,
            work_item_ref=_work_item_ref(role.value),
            disposition=("RUN" if role == LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[0] else "BLOCK"),
            reason_codes=("TEAM_RUN_NOT_ADMITTED",),
        )
        for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    )

    with pytest.raises(ValidationError, match="cannot admit any role"):
        LiveResearchTeamRunAdmissionV1(
            organization_id="organization:live-team-tests",
            team_run_id="team-run:live-team-tests",
            admitted=False,
            reason_codes=("TEAM_RUN_NOT_ADMITTED",),
            role_directives=directives,
        )


def test_business_block_takes_precedence_over_completed_agent_work() -> None:
    entries = tuple(
        _entry(
            ordinal=ordinal,
            disposition=(
                LiveResearchRoleDispositionV1.RUN
                if ordinal < 5
                else LiveResearchRoleDispositionV1.BLOCK
            ),
        )
        for ordinal in range(1, 10)
    )
    directives = tuple(
        LiveResearchRoleDirectiveV1(
            role=entry.role,
            work_item_ref=entry.work_item_ref,
            disposition=entry.disposition,
            reason_codes=entry.reason_codes,
        )
        for entry in entries
    )
    admission = LiveResearchTeamRunAdmissionV1(
        organization_id="organization:live-team-tests",
        team_run_id="team-run:live-team-tests",
        admitted=True,
        reason_codes=("TEAM_RUN_ADMITTED",),
        role_directives=directives,
    )
    timeline = LiveResearchTeamTimelineV1(
        entries=entries,
        model_request_count=4,
        research_provider_call_count=1,
    )
    result = LiveResearchTeamRunResultV1(
        organization_id=admission.organization_id,
        team_run_id=admission.team_run_id,
        admission=admission,
        timeline=timeline,
        outcome=LiveResearchTeamOutcomeV1.BLOCKED,
        reason_codes=("DOWNSTREAM_POLICY_BLOCKED",),
    )

    assert result.outcome == LiveResearchTeamOutcomeV1.BLOCKED
