from __future__ import annotations

import asyncio
from typing import Any

import pytest
from temporalio.client import WorkflowContinuedAsNewError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.company_runtime import (
    build_company_offline_replay_worker,
    company_pydantic_ai_plugin,
)
from growth_runtime.journey_activities import InMemoryOfflineReplayJourneyPort
from growth_runtime.journey_activities_v2 import InMemoryOfflineReplayProgramJourneyPort
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_activities import InMemoryOfflineReplayPortfolioPort
from growth_runtime.program_supervisor import ProgramGrowthSupervisorWorkflowV2
from growth_runtime.program_supervisor_activities import (
    InMemoryOfflineReplayProgramSupervisorPortV2,
)
from growth_runtime.program_supervisor_contracts import (
    ProgramSupervisorCheckpointV2,
    ProgramSupervisorControlCommandV2,
    ProgramSupervisorInputV2,
    ProgramSupervisorStatus,
    ProgramSupervisorWakeCommandV2,
    ProgramSupervisorWakeKind,
)
from growth_runtime.program_supervisor_names import PROGRAM_SUPERVISOR_STOP_SIGNAL_V2
from tests.program_journey_runtime_fixtures import program_journey_run_input

TASK_QUEUE = "showra-growth-program-supervisor-tests-v2"
pytestmark = pytest.mark.asyncio


def _input(
    *,
    continue_as_new_every: int = 20,
    workflow_id: str = "program-supervisor-control-v2",
) -> ProgramSupervisorInputV2:
    child = program_journey_run_input()
    return ProgramSupervisorInputV2(
        organization_id=child.organization_id,
        team_id=child.team_id,
        runtime_binding_id=child.runtime_binding_id,
        supervisor_workflow_id=workflow_id,
        activation_epoch=child.activation_epoch,
        binding_generation=child.binding_generation,
        domain_revision=1,
        scenario_id=child.scenario_id,
        scenario_version=child.scenario_version,
        scenario_content_hash=child.scenario_content_hash,
        mandate_ref=child.mandate_ref,
        mandate_version=child.mandate_version,
        program_ref=child.parent_ref,
        program_fingerprint=child.parent_fingerprint,
        initial_timer_delay_seconds=1,
        continue_as_new_every=continue_as_new_every,
        checkpoint=ProgramSupervisorCheckpointV2(
            last_applied_revision=1,
            last_program_memory_ref=child.program_memory_ref,
            last_program_memory_content_hash=child.program_memory_content_hash,
            last_program_memory_version=child.program_memory_version,
        ),
    )


def _control(
    command_id: str,
    revision: int,
    *,
    workflow_id: str = "program-supervisor-control-v2",
) -> ProgramSupervisorControlCommandV2:
    run_input = _input(workflow_id=workflow_id)
    return ProgramSupervisorControlCommandV2(
        command_id=command_id,
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        supervisor_workflow_id=run_input.supervisor_workflow_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        domain_revision=revision,
    )


def _wake(
    command_id: str,
    revision: int,
    *,
    event_ref: str,
    kind: ProgramSupervisorWakeKind,
    workflow_id: str = "program-supervisor-control-v2",
) -> ProgramSupervisorWakeCommandV2:
    return ProgramSupervisorWakeCommandV2(
        **_control(
            command_id,
            revision,
            workflow_id=workflow_id,
        ).model_dump(exclude={"schema_version"}),
        wake_kind=kind,
        event_ref=event_ref,
        event_type=(
            "PRODUCT_CERTIFICATION_CHANGED"
            if kind is ProgramSupervisorWakeKind.CATALOG_EVENT
            else "OPERATOR_WAKE"
        ),
    )


async def _wait_for_snapshot(handle: Any, predicate: Any, *, description: str):
    for _ in range(500):
        snapshot = await handle.query(ProgramGrowthSupervisorWorkflowV2.snapshot)
        if predicate(snapshot):
            return snapshot
        await asyncio.sleep(0.01)
    raise TimeoutError(f"Program Supervisor did not reach {description}")


def _worker(environment, supervisor_port):
    return build_company_offline_replay_worker(
        environment.client,
        portfolio_port=InMemoryOfflineReplayPortfolioPort(),
        journey_port=InMemoryOfflineReplayJourneyPort(),
        program_journey_port=InMemoryOfflineReplayProgramJourneyPort(),
        program_supervisor_port=supervisor_port,
        task_queue=TASK_QUEUE,
    )


async def test_program_supervisor_timer_child_reconciliation_and_controls_replay() -> None:
    child = program_journey_run_input(team_run_id="program-supervisor-child-alpha")
    supervisor_port = InMemoryOfflineReplayProgramSupervisorPortV2(
        run_inputs=(child,),
        next_wake_delay_seconds=1,
    )
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        _worker(environment, supervisor_port),
    ):
        handle = await environment.client.start_workflow(
            ProgramGrowthSupervisorWorkflowV2.run,
            _input(),
            id="program-supervisor-control-v2",
            task_queue=TASK_QUEUE,
        )
        settled = await _wait_for_snapshot(
            handle,
            lambda value: (
                value.completed_campaign_runs == 1
                and not value.reconciliation_pending
                and value.active_child_workflow_id is None
            ),
            description="durable child completion and reconciliation",
        )
        assert settled.last_team_run_id == child.team_run_id
        assert settled.last_campaign_ref == child.campaign_ref
        assert settled.last_program_memory_version == child.program_memory_version + 1

        pause = _control("program-pause-2", 2)
        await handle.signal(ProgramGrowthSupervisorWorkflowV2.pause, pause)
        await _wait_for_snapshot(
            handle,
            lambda value: value.status is ProgramSupervisorStatus.PAUSED,
            description="pause",
        )
        await handle.signal(ProgramGrowthSupervisorWorkflowV2.pause, pause)
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.wake,
            _wake(
                "catalog-wake-3",
                3,
                event_ref="catalog-event-product-certification-1",
                kind=ProgramSupervisorWakeKind.CATALOG_EVENT,
            ),
        )
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.wake,
            _wake(
                "catalog-wake-duplicate-4",
                4,
                event_ref="catalog-event-product-certification-1",
                kind=ProgramSupervisorWakeKind.CATALOG_EVENT,
            ),
        )
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.resume,
            _control("late-resume-3", 3),
        )
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.resume,
            _control("program-resume-5", 5),
        )
        await _wait_for_snapshot(
            handle,
            lambda value: any(
                request.trigger.trigger_ref == "catalog-event-product-certification-1"
                for request in supervisor_port.plan_requests
            ),
            description="Catalog wake planning",
        )
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.stop,
            _control("program-stop-6", 6),
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "STOPPED"
    assert result.completed_campaign_runs == 1
    assert result.external_side_effect_count == 0
    assert supervisor_port.maximum_active_children == 1
    assert len(supervisor_port.completion_requests) == 1
    assert supervisor_port.external_side_effect_count == 0
    assert {request.trigger.kind.value for request in supervisor_port.plan_requests} >= {
        "TIMER",
        "RECONCILIATION",
        "CATALOG_EVENT",
    }
    assert result.last_completion_fingerprint is not None
    assert (
        await Replayer(
            workflows=[
                ProgramGrowthSupervisorWorkflowV2,
                ProgramJourneyOfflineReplayTeamRunWorkflow,
            ],
            plugins=[company_pydantic_ai_plugin()],
        ).replay_workflow(history)
    ).replay_failure is None


async def test_program_supervisor_continue_as_new_uses_stable_handle_and_small_checkpoint() -> None:
    child = program_journey_run_input(team_run_id="program-supervisor-can-child")
    supervisor_port = InMemoryOfflineReplayProgramSupervisorPortV2(
        run_inputs=(child,),
        next_wake_delay_seconds=1,
    )
    workflow_id = "program-supervisor-continue-as-new-v2"
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        _worker(environment, supervisor_port),
    ):
        handle = await environment.client.start_workflow(
            ProgramGrowthSupervisorWorkflowV2.run,
            _input(continue_as_new_every=2, workflow_id=workflow_id),
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None
        try:
            await handle.result(follow_runs=False)
        except WorkflowContinuedAsNewError as continued:
            second_run_id = continued.new_execution_run_id
        else:
            raise AssertionError("Program Supervisor did not Continue-As-New")

        continued = await _wait_for_snapshot(
            handle,
            lambda value: value.continuation_count == 1,
            description="continued Program Supervisor",
        )
        assert continued.completed_campaign_runs == 1
        assert continued.active_child_workflow_id is None
        assert continued.reconciliation_pending is False
        assert continued.workflow_run_id == second_run_id
        assert continued.pending_wake_count == 0

        # This handle contains no run_id and therefore follows the chain.
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.wake,
            _wake(
                "manual-wake-after-can-2",
                2,
                event_ref="manual-wake-after-can",
                kind=ProgramSupervisorWakeKind.MANUAL,
                workflow_id=workflow_id,
            ),
        )
        await handle.signal(
            ProgramGrowthSupervisorWorkflowV2.stop,
            _control("stop-after-can-3", 3, workflow_id=workflow_id),
        )
        result = await handle.result()
        first_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=first_run_id,
        ).fetch_history()
        second_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=second_run_id,
        ).fetch_history()

    assert result.continuation_count == 1
    assert result.completed_campaign_runs == 1
    replayer = Replayer(
        workflows=[
            ProgramGrowthSupervisorWorkflowV2,
            ProgramJourneyOfflineReplayTeamRunWorkflow,
        ],
        plugins=[company_pydantic_ai_plugin()],
    )
    assert (await replayer.replay_workflow(first_history)).replay_failure is None
    assert (await replayer.replay_workflow(second_history)).replay_failure is None


async def test_program_supervisor_preinitialization_stop_starts_no_child() -> None:
    child = program_journey_run_input(team_run_id="program-supervisor-never-started-child")
    supervisor_port = InMemoryOfflineReplayProgramSupervisorPortV2(run_inputs=(child,))
    workflow_id = "program-supervisor-preinit-stop-v2"
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        _worker(environment, supervisor_port),
    ):
        handle = await environment.client.start_workflow(
            ProgramGrowthSupervisorWorkflowV2.run,
            _input(workflow_id=workflow_id),
            id=workflow_id,
            task_queue=TASK_QUEUE,
            start_signal=PROGRAM_SUPERVISOR_STOP_SIGNAL_V2,
            start_signal_args=[_control("preinit-stop-2", 2, workflow_id=workflow_id)],
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.completed_campaign_runs == 0
    assert supervisor_port.plan_requests == []
    assert supervisor_port.completion_requests == []
    assert (
        await Replayer(
            workflows=[
                ProgramGrowthSupervisorWorkflowV2,
                ProgramJourneyOfflineReplayTeamRunWorkflow,
            ],
            plugins=[company_pydantic_ai_plugin()],
        ).replay_workflow(history)
    ).replay_failure is None
