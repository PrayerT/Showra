from __future__ import annotations

import asyncio

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.company_runtime import (
    build_company_offline_replay_worker,
    company_pydantic_ai_plugin,
)
from growth_runtime.journey_django_port import (
    DjangoJourneyRuntimePortV1,
    build_journey_run_input,
)
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_django_port import DjangoPortfolioRuntimePortV1
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from journeys.models import DeliveryAttempt, ProspectJourney
from team_runtime.journey_services import (
    apply_and_finalize_journey_team_run,
    prepare_journey_team_run,
)
from team_runtime.models import TeamRun, TeamRunStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)


async def _run_real_workflow(run_input):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=DjangoPortfolioRuntimePortV1(),
            journey_port=DjangoJourneyRuntimePortV1(),
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        ),
    ):
        handle = await environment.client.start_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            run_input,
            id="slice3-django-temporal-integration-v1",
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    replay = await Replayer(
        workflows=[
            PortfolioOfflineReplayTeamRunWorkflow,
            JourneyOfflineReplayTeamRunWorkflow,
        ],
        plugins=[company_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
    return result


def test_real_temporal_workflow_applies_all_journey_stages_through_django_port() -> None:
    graph, campaign_id, _providers = _subject("slice3-django-temporal-integration")
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = graph["team_run"].runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    prepared = prepare_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
    )
    run_input = build_journey_run_input(team_run_id=prepared.team_run_id)

    result = asyncio.run(_run_real_workflow(run_input))
    summary = apply_and_finalize_journey_team_run(temporal_result=result)

    assert result.accepted is True
    assert result.reason_codes == ("DRY_RUN_JOURNEY_ACCEPTED",)
    assert result.journey_count == 8
    assert result.delivery_count == 6
    assert result.followup_count == 1
    assert result.handoff_count == 2
    assert result.suppression_count == 1
    assert result.external_side_effect_count == 0
    assert summary.status == TeamRunStatus.COMPLETED
    assert TeamRun.objects.get(id=prepared.team_run_id).status == TeamRunStatus.COMPLETED
    assert ProspectJourney.objects.filter(campaign_id=campaign_id).count() == 8
    assert DeliveryAttempt.objects.filter(journey__campaign_id=campaign_id).count() == 7
