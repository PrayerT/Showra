from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from asgiref.sync import sync_to_async
from django.db import connections
from django.utils import timezone
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from audit.models import AuditEvent
from experiments.models import AutopilotCampaign, AutopilotCampaignStatus, GrowthProgram
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.company_runtime import (
    build_company_offline_replay_worker,
    company_pydantic_ai_plugin,
)
from growth_runtime.journey_django_port import DjangoJourneyRuntimePortV1
from growth_runtime.journey_django_port_v2 import DjangoProgramJourneyRuntimePortV2
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_django_port import DjangoPortfolioRuntimePortV1
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from growth_runtime.program_supervisor import ProgramGrowthSupervisorWorkflowV2
from growth_runtime.program_supervisor_dispatcher import ProgramSupervisorDispatcherV2
from growth_runtime.program_supervisor_django_port import (
    PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2,
    PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2,
    PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2,
    DjangoProgramSupervisorRuntimePortV2,
    build_program_supervisor_input_v2,
    prepare_catalog_team_event_wake_v2,
    prepare_program_supervisor_stop_v2,
    record_program_supervisor_started_v2,
    record_program_supervisor_stopped_v2,
)
from growth_runtime.program_supervisor_execution import (
    dispatch_catalog_team_event_wake_v2,
    execute_program_supervisor_v2,
)
from journeys.models import DeliveryAttempt, ProspectJourney
from journeys.slice4_program_scenario import build_sintera_slice4_program_provider_bundle
from portfolio.contracts import canonical_sha256
from team_runtime.catalog_event_services import record_applied_catalog_team_event
from team_runtime.models import (
    RuntimeCommand,
    RuntimeCommandStatus,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
)
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from tests.test_program_campaign_services import _command, _promoted_program

pytestmark = pytest.mark.django_db(transaction=True)


def _assert_sealed_receipt(value: object) -> dict:
    assert isinstance(value, dict)
    receipt = dict(value)
    declared_hash = receipt.pop("content_hash")
    assert declared_hash == canonical_sha256(receipt)
    return value


def _rewind_post_signal_pre_receipt_crash(growth_program_id) -> None:
    """Model a crash after Temporal STOP but before the PG acknowledgement."""

    program = GrowthProgram.objects.get(id=growth_program_id)
    statistics = dict(program.statistics)
    stop_receipt = statistics.pop(PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2)
    program.statistics = statistics
    program.save(update_fields=["statistics", "updated_at"])
    RuntimeCommand.objects.filter(id=stop_receipt["runtime_command_id"]).update(
        status=RuntimeCommandStatus.PENDING,
        delivered_at=None,
        applied_at=None,
    )


async def _run_supervisor(prepared, providers):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=DjangoPortfolioRuntimePortV1(),
            journey_port=DjangoJourneyRuntimePortV1(),
            program_journey_port=DjangoProgramJourneyRuntimePortV2(providers),
            program_supervisor_port=DjangoProgramSupervisorRuntimePortV2(),
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        ),
    ):
        execution = await execute_program_supervisor_v2(
            environment.client,
            prepared=prepared,
            minimum_continuation_count=1,
            timeout_seconds=60,
        )
        await sync_to_async(
            _rewind_post_signal_pre_receipt_crash,
            thread_sensitive=True,
        )(prepared.growth_program_id)
        recovered = await execute_program_supervisor_v2(
            environment.client,
            prepared=prepared,
            minimum_continuation_count=1,
            timeout_seconds=60,
        )
        assert recovered.workflow_id == execution.workflow_id
        assert recovered.first_execution_run_id == execution.first_execution_run_id
        assert recovered.result_run_id == execution.result_run_id
        assert recovered.result == execution.result
        supervisor_histories = [
            await environment.client.get_workflow_handle(
                execution.workflow_id,
                run_id=run_id,
            ).fetch_history()
            for run_id in dict.fromkeys([execution.first_execution_run_id, execution.result_run_id])
        ]
        child_history = await environment.client.get_workflow_handle(
            execution.child_workflow_id,
            run_id=execution.child_workflow_run_id,
        ).fetch_history()

    # Activity services use asgiref's thread-sensitive executor.  Do not leave
    # that thread's PostgreSQL session attached to pytest's database teardown.
    await sync_to_async(connections.close_all, thread_sensitive=True)()
    replayer = Replayer(
        workflows=[
            PortfolioOfflineReplayTeamRunWorkflow,
            JourneyOfflineReplayTeamRunWorkflow,
            ProgramJourneyOfflineReplayTeamRunWorkflow,
            ProgramGrowthSupervisorWorkflowV2,
        ],
        plugins=[company_pydantic_ai_plugin()],
    )
    for supervisor_history in supervisor_histories:
        assert (await replayer.replay_workflow(supervisor_history)).replay_failure is None
    assert (await replayer.replay_workflow(child_history)).replay_failure is None
    return execution


async def _run_catalog_wake(prepared, providers, *, event_command):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=DjangoPortfolioRuntimePortV1(),
            journey_port=DjangoJourneyRuntimePortV1(),
            program_journey_port=DjangoProgramJourneyRuntimePortV2(providers),
            program_supervisor_port=DjangoProgramSupervisorRuntimePortV2(),
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        ),
    ):
        dispatcher = ProgramSupervisorDispatcherV2(
            environment.client,
            task_queue=prepared.task_queue,
        )
        handle = await dispatcher.start_supervisor(prepared.workflow_id, prepared.run_input)
        description = await handle.describe()
        info = description.raw_description.workflow_execution_info
        first_run_id = info.first_run_id or info.execution.run_id
        await sync_to_async(record_program_supervisor_started_v2, thread_sensitive=True)(
            organization_id=prepared.organization_id,
            growth_program_id=prepared.growth_program_id,
            workflow_id=prepared.workflow_id,
            first_execution_run_id=first_run_id,
        )
        projected_event = await sync_to_async(
            record_applied_catalog_team_event,
            thread_sensitive=True,
        )(**event_command)
        assert projected_event.event_id is not None
        wake = await sync_to_async(
            prepare_catalog_team_event_wake_v2,
            thread_sensitive=True,
        )(
            organization_id=prepared.organization_id,
            growth_program_id=prepared.growth_program_id,
            team_event_id=projected_event.event_id,
        )
        wake_execution = await dispatch_catalog_team_event_wake_v2(
            environment.client,
            prepared=wake,
        )
        stop = await sync_to_async(
            prepare_program_supervisor_stop_v2,
            thread_sensitive=True,
        )(
            organization_id=prepared.organization_id,
            growth_program_id=prepared.growth_program_id,
        )
        await dispatcher.stop(prepared.workflow_id, stop.control_command)
        result = await asyncio.wait_for(
            dispatcher.get_result(prepared.workflow_id),
            timeout=30,
        )
        final_description = await handle.describe()
        result_run_id = final_description.raw_description.workflow_execution_info.execution.run_id
        await sync_to_async(record_program_supervisor_stopped_v2, thread_sensitive=True)(
            prepared=stop,
            result_run_id=result_run_id,
            result=result,
        )
        history = await environment.client.get_workflow_handle(
            prepared.workflow_id,
            run_id=first_run_id,
        ).fetch_history()

    await sync_to_async(connections.close_all, thread_sensitive=True)()
    replay = await Replayer(
        workflows=[ProgramGrowthSupervisorWorkflowV2],
        plugins=[company_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
    return projected_event, wake, wake_execution, stop, result


def test_timer_runs_program_child_and_persists_required_replay_receipts() -> None:
    graph, source_providers, program = _promoted_program("program-supervisor-django-temporal")
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    created = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = build_program_supervisor_input_v2(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        initial_timer_delay_seconds=1,
        continue_as_new_every=2,
    )
    providers = build_sintera_slice4_program_provider_bundle()

    execution = asyncio.run(_run_supervisor(prepared, providers))

    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    team_run = TeamRun.objects.get(id=execution.child_team_run_id)
    program = GrowthProgram.objects.get(id=program.id)
    start_receipt = _assert_sealed_receipt(
        program.statistics[PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2]
    )
    completions = _assert_sealed_receipt(
        program.statistics[PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2]
    )
    stop_receipt = _assert_sealed_receipt(
        program.statistics[PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2]
    )
    [completion] = completions["entries"]
    _assert_sealed_receipt(completion)

    assert prepared.workflow_id != binding.workflow_id
    assert execution.workflow_id == prepared.workflow_id
    assert execution.result.final_status == "STOPPED"
    assert execution.result.completed_campaign_runs == 1
    assert execution.continuation_count >= 1
    assert execution.result.continuation_count >= 1
    assert execution.completed_snapshot.continuation_count >= 1
    assert execution.completed_snapshot.reconciliation_pending is False
    assert execution.completed_snapshot.active_child_workflow_id is None
    assert execution.external_side_effect_count == 0
    assert execution.start_receipt_hash == start_receipt["content_hash"]
    assert execution.completion_receipt_hash == completion["content_hash"]
    assert start_receipt["first_execution_run_id"] == execution.first_execution_run_id
    assert start_receipt["workflow_id"] == prepared.workflow_id
    assert completion["child_workflow_id"] == execution.child_workflow_id
    assert completion["child_workflow_run_id"] == execution.child_workflow_run_id
    assert completion["team_run_id"] == str(team_run.id)
    assert completion["external_side_effect_count"] == 0
    assert stop_receipt["result_run_id"] == execution.result_run_id
    assert stop_receipt["external_side_effect_count"] == 0

    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.child_workflow_id == execution.child_workflow_id
    assert team_run.child_workflow_run_id == execution.child_workflow_run_id
    assert ProspectJourney.objects.filter(campaign=campaign).count() == 8
    assert DeliveryAttempt.objects.filter(journey__campaign=campaign).count() == 7
    stop_command = RuntimeCommand.objects.get(id=stop_receipt["runtime_command_id"])
    assert stop_command.status == RuntimeCommandStatus.APPLIED
    assert stop_command.payload["supervisor_workflow_id"] == prepared.workflow_id
    assert source_providers.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0
    learning_audit = AuditEvent.objects.get(
        organization=graph["organization"],
        action="growth_program.memory.learned",
    )
    assert learning_audit.request_id == f"program-supervisor:{team_run.id}"
    assert len(learning_audit.request_id) <= 64


def test_catalog_team_event_wakes_stable_supervisor_without_progressing_business() -> None:
    graph, source_providers, program = _promoted_program("program-supervisor-catalog-wake")
    team = graph["team"]
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.save(update_fields=["agent_roster_version", "updated_at"])
    binding = program.runtime_binding
    binding.task_queue = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    binding.save(update_fields=["task_queue", "updated_at"])
    created = create_dry_run_growth_program_campaign(**_command(graph, program))
    prepared = build_program_supervisor_input_v2(
        organization_id=graph["organization"].id,
        growth_program_id=program.id,
        # The Catalog event is the wake source in this test.  The large first
        # Timer ensures no business cycle races the externally committed event.
        initial_timer_delay_seconds=3_600,
        continue_as_new_every=20,
    )
    providers = build_sintera_slice4_program_provider_bundle()
    source_event_id = uuid4()
    event_command = {
        "organization_id": graph["organization"].id,
        "source_event_id": source_event_id,
        "event_type": "PRODUCT_CERTIFICATION_CHANGED",
        "product_id": program.product_snapshot.catalog_product_id,
        "payload_ref": f"catalog-event-receipt:{uuid4()}",
        "occurred_at": timezone.now(),
    }

    projected_event, wake, wake_execution, stop, result = asyncio.run(
        _run_catalog_wake(
            prepared,
            providers,
            event_command=event_command,
        )
    )

    assert projected_event.created is True
    assert wake.created is True
    assert wake.workflow_id == prepared.workflow_id
    assert wake_execution.workflow_id == prepared.workflow_id
    assert wake_execution.snapshot.status.value == "PAUSED"
    assert wake_execution.snapshot.completed_campaign_runs == 0
    assert wake_execution.snapshot.active_child_workflow_id is None
    assert wake_execution.external_side_effect_count == 0
    assert result.final_status == "STOPPED"
    assert result.completed_campaign_runs == 0
    assert result.external_side_effect_count == 0

    event = TeamEvent.objects.get(id=projected_event.event_id)
    assert event.status == TeamEventStatus.ACCEPTED
    assert event.processed_by_team_run_id is None
    assert event.target_runtime_binding_id is None
    assert event.target_generation is None
    wake_command = RuntimeCommand.objects.get(id=wake.runtime_command_id)
    stop_command = RuntimeCommand.objects.get(id=stop.runtime_command_id)
    assert wake_command.status == RuntimeCommandStatus.APPLIED
    assert stop_command.status == RuntimeCommandStatus.APPLIED
    assert wake_command.payload["authority"] == "WAKE_AND_RECONCILE_ONLY"
    assert wake_command.payload["team_event_ref"] == f"team-event:{event.id}"

    # The event remains an accepted revalidation stimulus; it cannot directly
    # create a TeamRun, Journey, page, message, or delivery.
    campaign_ref = f"autopilot-campaign:{created.campaign_id}:v1"
    assert not TeamRun.objects.filter(input_cursor=campaign_ref).exists()
    assert not ProspectJourney.objects.filter(campaign_id=created.campaign_id).exists()
    assert not DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id).exists()

    replayed_event = record_applied_catalog_team_event(**event_command)
    replayed_wake = prepare_catalog_team_event_wake_v2(
        organization_id=program.organization_id,
        growth_program_id=program.id,
        team_event_id=event.id,
    )
    assert replayed_event.created is False
    assert replayed_event.event_id == event.id
    assert replayed_wake.created is False
    assert replayed_wake.runtime_command_id == wake.runtime_command_id
    assert source_providers.external_side_effect_count == 0
    assert providers.external_side_effect_count == 0
