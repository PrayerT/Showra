from __future__ import annotations

import asyncio

import pytest
from asgiref.sync import sync_to_async
from django.db import connections
from django.utils import timezone
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.company_runtime import (
    build_company_offline_replay_worker,
    company_pydantic_ai_plugin,
)
from growth_runtime.journey_django_port import DjangoJourneyRuntimePortV1
from growth_runtime.journey_django_port_v2 import (
    DjangoProgramJourneyRuntimePortV2,
    build_program_journey_run_input,
)
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_django_port import DjangoPortfolioRuntimePortV1
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from journeys.models import DeliveryAttempt, ProspectJourney
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from team_runtime.models import TeamRun, TeamRunStatus
from team_runtime.program_journey_services import (
    apply_and_finalize_program_journey_team_run,
    prepare_program_journey_team_run,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program

pytestmark = pytest.mark.django_db(transaction=True)


async def _run_program_workflow(run_input, providers):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=DjangoPortfolioRuntimePortV1(),
            journey_port=DjangoJourneyRuntimePortV1(),
            program_journey_port=DjangoProgramJourneyRuntimePortV2(providers),
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        ),
    ):
        handle = await environment.client.start_workflow(
            ProgramJourneyOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=f"slice4-program-django-temporal-{run_input.team_run_id}",
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    # Activity application services run on asgiref's thread-sensitive executor.
    # Close that thread's Django connection so PostgreSQL test DB teardown does
    # not retain a Worker session after the Temporal worker has stopped.
    await sync_to_async(connections.close_all, thread_sensitive=True)()
    replay = await Replayer(
        workflows=[
            PortfolioOfflineReplayTeamRunWorkflow,
            JourneyOfflineReplayTeamRunWorkflow,
            ProgramJourneyOfflineReplayTeamRunWorkflow,
        ],
        plugins=[company_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
    return result


def test_program_temporal_workflow_applies_and_finalizes_v2_postgresql_ledger() -> None:
    graph, _source_providers, program = _promoted_program(
        "slice4-program-django-temporal-integration"
    )
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    created = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = prepare_program_journey_team_run(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
    )
    providers = build_sintera_slice4_program_provider_bundle()
    run_input = build_program_journey_run_input(
        team_run_id=prepared.team_run_id,
        providers=providers,
    )

    result = asyncio.run(_run_program_workflow(run_input, providers))
    summary = apply_and_finalize_program_journey_team_run(temporal_result=result)
    replayed_summary = apply_and_finalize_program_journey_team_run(temporal_result=result)
    # Model an Activity retry after Campaign evaluation committed but before a
    # later completion receipt did.  The same exact result must be reusable;
    # the completed Campaign must never admit a fresh or drifted TeamRun.
    AutopilotCampaign.objects.filter(id=created.campaign_id).update(
        status=AutopilotCampaignStatus.COMPLETED,
        completed_at=timezone.now(),
    )
    partial_commit_replay = apply_and_finalize_program_journey_team_run(temporal_result=result)

    assert result.accepted is True
    assert result.reason_codes == ("DRY_RUN_PROGRAM_JOURNEY_ACCEPTED",)
    assert (result.journey_count, result.delivery_count, result.followup_count) == (8, 6, 1)
    assert (result.handoff_count, result.suppression_count) == (2, 1)
    assert result.external_side_effect_count == 0
    assert summary.status == TeamRunStatus.COMPLETED
    assert replayed_summary == summary
    assert partial_commit_replay == summary
    assert summary.application_count == 4
    assert summary.artifact_count == 4
    assert TeamRun.objects.get(id=prepared.team_run_id).status == TeamRunStatus.COMPLETED
    assert ProspectJourney.objects.filter(campaign_id=created.campaign_id).count() == 8
    assert DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id).count() == 7
