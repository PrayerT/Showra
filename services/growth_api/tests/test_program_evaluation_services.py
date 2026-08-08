from __future__ import annotations

import asyncio

import pytest

from audit.models import AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
)
from experiments.program_activation_policy import ProgramActivationDecision
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from experiments.program_evaluation_services import (
    PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
    ProgramCampaignEvaluationError,
    complete_and_evaluate_program_campaign,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_django_port_v2 import (
    build_program_journey_run_input,
)
from journeys.models import DeliveryAttempt, EngagementEvent, FollowupSchedule
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from portfolio.contracts import canonical_sha256
from team_runtime.program_journey_services import (
    apply_and_finalize_program_journey_team_run,
    prepare_program_journey_team_run,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program
from tests.test_program_journey_django_temporal_integration import (
    _run_program_workflow,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _prepare_program_campaign(slug: str):
    graph, _source_providers, program = _promoted_program(slug)
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    campaign = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign.campaign_id,
    )
    return graph, program, campaign, prepared


def _complete_team_run(prepared):
    providers = build_sintera_slice4_program_provider_bundle()
    run_input = build_program_journey_run_input(
        team_run_id=prepared.team_run_id,
        providers=providers,
    )
    temporal_result = asyncio.run(_run_program_workflow(run_input, providers))
    apply_and_finalize_program_journey_team_run(temporal_result=temporal_result)
    assert temporal_result.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0
    return providers


def test_program_campaign_completion_keeps_ramping_and_replays_idempotently() -> None:
    graph, program, campaign, prepared = _prepare_program_campaign(
        "program-evaluation-golden-replay"
    )
    _complete_team_run(prepared)

    attempts = tuple(DeliveryAttempt.objects.filter(journey__campaign_id=campaign.campaign_id))
    events = tuple(EngagementEvent.objects.filter(journey__campaign_id=campaign.campaign_id))
    followups = tuple(FollowupSchedule.objects.filter(journey__campaign_id=campaign.campaign_id))
    expected_completion_at = max(
        [program.started_at]
        + [attempt.prepared_at for attempt in attempts]
        + [attempt.submitted_at for attempt in attempts if attempt.submitted_at]
        + [attempt.completed_at for attempt in attempts if attempt.completed_at]
        + [event.occurred_at for event in events]
        + [followup.due_at for followup in followups]
    )
    first = complete_and_evaluate_program_campaign(
        organization_id=graph["organization"].id,
        campaign_id=campaign.campaign_id,
        team_run_id=prepared.team_run_id,
    )
    replay = complete_and_evaluate_program_campaign(
        organization_id=graph["organization"].id,
        campaign_id=campaign.campaign_id,
        team_run_id=prepared.team_run_id,
    )

    stored_campaign = AutopilotCampaign.objects.get(id=campaign.campaign_id)
    stored_program = GrowthProgram.objects.get(id=program.id)
    evaluation = stored_campaign.statistics["completion_evaluation"]
    unsigned = dict(evaluation)
    declared_hash = unsigned.pop("content_hash")

    assert first.created is True
    assert replay.created is False
    assert replay.evaluation_hash == first.evaluation_hash
    assert first.policy_decision is ProgramActivationDecision.KEEP_RAMPING
    assert first.reason_codes == (
        "MINIMUM_COMPLETED_CAMPAIGNS_NOT_MET",
        "MINIMUM_DELIVERED_ACCOUNTS_NOT_MET",
    )
    assert stored_campaign.status == AutopilotCampaignStatus.COMPLETED
    assert stored_campaign.completed_at == expected_completion_at
    assert stored_program.status == GrowthProgramStatus.RAMPING
    assert evaluation["external_side_effect_count"] == 0
    assert evaluation["metrics"]["completed_campaign_count"] == 1
    assert evaluation["metrics"]["distinct_delivered_account_count"] == 6
    assert evaluation["metrics"]["qualified_business_outcome_count"] == 2
    assert len(evaluation["delivery_receipts"]) == 7
    assert declared_hash == canonical_sha256(unsigned) == first.evaluation_hash
    assert len(stored_program.statistics["activation_history"]["entries"]) == 1
    assert (
        AuditEvent.objects.filter(
            action=PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
            entity_id=stored_campaign.id,
        ).count()
        == 1
    )


def test_program_campaign_completion_rejects_unfinished_team_run() -> None:
    graph, program, campaign, prepared = _prepare_program_campaign(
        "program-evaluation-unfinished-run"
    )

    with pytest.raises(
        ProgramCampaignEvaluationError,
        match="PROGRAM_EVALUATION_TEAM_RUN_INVALID",
    ):
        complete_and_evaluate_program_campaign(
            organization_id=graph["organization"].id,
            campaign_id=campaign.campaign_id,
            team_run_id=prepared.team_run_id,
        )

    stored_campaign = AutopilotCampaign.objects.get(id=campaign.campaign_id)
    stored_program = GrowthProgram.objects.get(id=program.id)
    assert stored_campaign.status == AutopilotCampaignStatus.RUNNING
    assert "completion_evaluation" not in stored_campaign.statistics
    assert stored_program.status == GrowthProgramStatus.RAMPING
    assert not AuditEvent.objects.filter(
        action=PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
        entity_id=stored_campaign.id,
    ).exists()
