from __future__ import annotations

import asyncio

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.autopilot_activities import InMemoryOfflineReplayAutopilotPortV1
from growth_runtime.autopilot_contracts import (
    AutopilotExperimentDisposition,
    AutopilotExperimentPlanV1,
    AutopilotPortfolioDisposition,
    AutopilotPortfolioPlanV1,
    AutopilotProgramDisposition,
    AutopilotProgramPlanV1,
    AutopilotRootInputV1,
    AutopilotStage,
    AutopilotWakeCommandV1,
)
from growth_runtime.autopilot_dispatcher import AutopilotRuntimeDispatcherV1
from growth_runtime.autopilot_workflows import CompanyAutopilotRootWorkflowV1
from growth_runtime.company_runtime import (
    build_company_offline_replay_worker,
    company_pydantic_ai_plugin,
)
from growth_runtime.contracts import RuntimeControlCommandV1
from growth_runtime.journey_activities import InMemoryOfflineReplayJourneyPort
from growth_runtime.journey_activities_v2 import InMemoryOfflineReplayProgramJourneyPort
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_activities import InMemoryOfflineReplayPortfolioPort
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from growth_runtime.program_supervisor_activities import (
    InMemoryOfflineReplayProgramSupervisorPortV2,
)
from growth_runtime.program_supervisor_contracts import (
    ProgramSupervisorCheckpointV2,
    ProgramSupervisorInputV2,
)
from tests.journey_runtime_fixtures import journey_run_input
from tests.portfolio_runtime_fixtures import portfolio_run_input
from tests.program_journey_runtime_fixtures import program_journey_run_input

TASK_QUEUE = "showra-growth-company-offline-replay-tests-v1"
pytestmark = pytest.mark.asyncio


async def test_one_company_worker_hosts_both_replay_stable_workflow_bundles() -> None:
    portfolio_port = InMemoryOfflineReplayPortfolioPort()
    journey_port = InMemoryOfflineReplayJourneyPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=portfolio_port,
            journey_port=journey_port,
            task_queue=TASK_QUEUE,
        ),
    ):
        portfolio_handle = await environment.client.start_workflow(
            PortfolioOfflineReplayTeamRunWorkflow.run,
            portfolio_run_input(team_run_id="company-portfolio-run-v1"),
            id="company-portfolio-workflow-v1",
            task_queue=TASK_QUEUE,
        )
        journey_handle = await environment.client.start_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            journey_run_input(team_run_id="company-journey-run-v1"),
            id="company-journey-workflow-v1",
            task_queue=TASK_QUEUE,
        )
        portfolio_result = await portfolio_handle.result()
        journey_result = await journey_handle.result()

    assert portfolio_result.decision.decision == "SELECT"
    assert journey_result.accepted is True
    assert len(portfolio_port.artifact_writes) == 4
    assert len(journey_port.artifact_writes) == 4
    assert len(journey_port.stage_requests) == 4
    assert portfolio_port.external_side_effect_count == 0
    assert journey_port.external_side_effect_count == 0


async def test_company_worker_can_add_program_journey_v2_without_replacing_v1() -> None:
    portfolio_port = InMemoryOfflineReplayPortfolioPort()
    journey_port = InMemoryOfflineReplayJourneyPort()
    program_journey_port = InMemoryOfflineReplayProgramJourneyPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=portfolio_port,
            journey_port=journey_port,
            program_journey_port=program_journey_port,
            task_queue=TASK_QUEUE,
        ),
    ):
        v1_handle = await environment.client.start_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            journey_run_input(team_run_id="company-journey-run-v1-compat"),
            id="company-journey-workflow-v1-compat",
            task_queue=TASK_QUEUE,
        )
        v2_handle = await environment.client.start_workflow(
            ProgramJourneyOfflineReplayTeamRunWorkflow.run,
            program_journey_run_input(team_run_id="company-program-journey-run-v2"),
            id="company-program-journey-workflow-v2",
            task_queue=TASK_QUEUE,
        )
        v1_result = await v1_handle.result()
        v2_result = await v2_handle.result()

    assert v1_result.reason_codes == ("DRY_RUN_JOURNEY_ACCEPTED",)
    assert v2_result.reason_codes == ("DRY_RUN_PROGRAM_JOURNEY_ACCEPTED",)
    assert len(journey_port.stage_requests) == 4
    assert len(program_journey_port.stage_requests) == 4
    assert journey_port.external_side_effect_count == 0
    assert program_journey_port.external_side_effect_count == 0


async def test_company_worker_hosts_autopilot_root_and_runs_portfolio_stage() -> None:
    portfolio_port = InMemoryOfflineReplayPortfolioPort()
    journey_port = InMemoryOfflineReplayJourneyPort()
    child_input = portfolio_run_input(team_run_id="company-autopilot-portfolio-run-v1")
    child_workflow_id = f"growth-team-run:portfolio-scan:{child_input.runtime_binding_id}:v1"
    autopilot_port = InMemoryOfflineReplayAutopilotPortV1(
        plans=(
            AutopilotPortfolioPlanV1(
                organization_id=child_input.organization_id,
                team_id=child_input.team_id,
                runtime_binding_id=child_input.runtime_binding_id,
                disposition=AutopilotPortfolioDisposition.RUN_CHILD,
                reason_codes=("PORTFOLIO_STAGE_READY",),
                team_run_id=child_input.team_run_id,
                child_workflow_id=child_workflow_id,
                run_input=child_input,
            ),
        )
    )
    root_input = AutopilotRootInputV1(
        organization_id=child_input.organization_id,
        team_id=child_input.team_id,
        runtime_binding_id=child_input.runtime_binding_id,
        activation_epoch=child_input.activation_epoch,
        binding_generation=child_input.binding_generation,
        domain_revision=1,
        scenario_id=child_input.scenario_id,
        scenario_version=child_input.scenario_version,
        scenario_content_hash=child_input.scenario_content_hash,
        mandate_ref=child_input.mandate_ref,
        mandate_version=child_input.mandate_version,
    )
    workflow_id = "company-autopilot-root-workflow-v1"

    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=portfolio_port,
            journey_port=journey_port,
            autopilot_port=autopilot_port,
            task_queue=TASK_QUEUE,
        ),
    ):
        dispatcher = AutopilotRuntimeDispatcherV1(
            environment.client,
            task_queue=TASK_QUEUE,
        )
        handle = await dispatcher.start_root(workflow_id, root_input)
        duplicate_handle = await dispatcher.start_root(workflow_id, root_input)
        assert duplicate_handle.id == handle.id

        for _ in range(100):
            snapshot = await dispatcher.get_snapshot(workflow_id)
            if snapshot.stage is AutopilotStage.PORTFOLIO_COMPLETED:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Autopilot root did not complete its Portfolio stage")

        assert snapshot.last_team_run_id == child_input.team_run_id
        assert snapshot.selected_hypothesis_ref == ("product-market-hypothesis:selected-offline-v1")
        assert snapshot.last_applied_revision == root_input.domain_revision
        await dispatcher.stop(
            workflow_id,
            RuntimeControlCommandV1(
                command_id="autopilot-stop-command-v1",
                organization_id=root_input.organization_id,
                team_id=root_input.team_id,
                runtime_binding_id=root_input.runtime_binding_id,
                activation_epoch=root_input.activation_epoch,
                binding_generation=root_input.binding_generation,
                domain_revision=2,
            ),
        )
        result = await handle.result()

    assert result.final_stage is AutopilotStage.PORTFOLIO_COMPLETED
    assert result.selected_hypothesis_ref == ("product-market-hypothesis:selected-offline-v1")
    assert len(autopilot_port.plan_requests) == 1
    assert len(autopilot_port.completion_requests) == 1
    assert len(portfolio_port.artifact_writes) == 4
    assert portfolio_port.external_side_effect_count == 0


async def test_existing_portfolio_root_wake_runs_vertical_slice_and_replays() -> None:
    portfolio_port = InMemoryOfflineReplayPortfolioPort()
    journey_port = InMemoryOfflineReplayJourneyPort()
    program_journey_port = InMemoryOfflineReplayProgramJourneyPort()
    portfolio_input = portfolio_run_input(team_run_id="autopilot-upgrade-portfolio-v1")
    portfolio_workflow_id = (
        f"growth-team-run:portfolio-scan:{portfolio_input.runtime_binding_id}:v1"
    )
    selected_ref = "product-market-hypothesis:selected-offline-v1"
    experiment_ref = "market-experiment:autopilot-upgrade:v1"
    experiment_campaign_ref = "autopilot-campaign:autopilot-upgrade:v1"
    experiment_input = journey_run_input(
        team_run_id="autopilot-upgrade-experiment-journey-v1"
    ).model_copy(
        update={
            "scenario_id": portfolio_input.scenario_id,
            "scenario_version": portfolio_input.scenario_version,
            "scenario_content_hash": portfolio_input.scenario_content_hash,
            "mandate_ref": portfolio_input.mandate_ref,
            "mandate_version": portfolio_input.mandate_version,
            "experiment_ref": experiment_ref,
            "campaign_ref": experiment_campaign_ref,
            "hypothesis_ref": f"{selected_ref}:v1",
        }
    )
    experiment_workflow_id = "showra-growth-journey:autopilot-upgrade:v1"
    program_ref = "growth-program:123e4567-e89b-42d3-a456-426614174000:v1"
    program_campaign_ref = "autopilot-campaign:autopilot-upgrade-program:v1"
    program_child = program_journey_run_input(
        team_run_id="autopilot-upgrade-program-journey-v2"
    ).model_copy(
        update={
            "scenario_id": portfolio_input.scenario_id,
            "scenario_version": portfolio_input.scenario_version,
            "scenario_content_hash": portfolio_input.scenario_content_hash,
            "mandate_ref": portfolio_input.mandate_ref,
            "mandate_version": portfolio_input.mandate_version,
            "parent_ref": program_ref,
            "campaign_ref": program_campaign_ref,
            "hypothesis_ref": f"{selected_ref}:v1",
        }
    )
    program_workflow_id = "program-supervisor:autopilot-upgrade:v2"
    program_input = ProgramSupervisorInputV2(
        organization_id=portfolio_input.organization_id,
        team_id=portfolio_input.team_id,
        runtime_binding_id=portfolio_input.runtime_binding_id,
        supervisor_workflow_id=program_workflow_id,
        activation_epoch=portfolio_input.activation_epoch,
        binding_generation=portfolio_input.binding_generation,
        domain_revision=1,
        scenario_id=portfolio_input.scenario_id,
        scenario_version=portfolio_input.scenario_version,
        scenario_content_hash=portfolio_input.scenario_content_hash,
        mandate_ref=portfolio_input.mandate_ref,
        mandate_version=portfolio_input.mandate_version,
        program_ref=program_ref,
        program_fingerprint=program_child.parent_fingerprint,
        initial_timer_delay_seconds=1,
        checkpoint=ProgramSupervisorCheckpointV2(
            last_applied_revision=1,
            last_program_memory_ref=program_child.program_memory_ref,
            last_program_memory_content_hash=program_child.program_memory_content_hash,
            last_program_memory_version=program_child.program_memory_version,
        ),
    )
    autopilot_port = InMemoryOfflineReplayAutopilotPortV1(
        plans=(
            AutopilotPortfolioPlanV1(
                organization_id=portfolio_input.organization_id,
                team_id=portfolio_input.team_id,
                runtime_binding_id=portfolio_input.runtime_binding_id,
                disposition=AutopilotPortfolioDisposition.RUN_CHILD,
                reason_codes=("PORTFOLIO_STAGE_READY",),
                team_run_id=portfolio_input.team_run_id,
                child_workflow_id=portfolio_workflow_id,
                run_input=portfolio_input,
            ),
        ),
        experiment_plans=(
            AutopilotExperimentPlanV1(
                organization_id=portfolio_input.organization_id,
                team_id=portfolio_input.team_id,
                runtime_binding_id=portfolio_input.runtime_binding_id,
                disposition=AutopilotExperimentDisposition.RUN_CHILD,
                reason_codes=("EXPERIMENT_JOURNEY_READY",),
                experiment_ref=experiment_ref,
                campaign_ref=experiment_campaign_ref,
                team_run_id=experiment_input.team_run_id,
                child_workflow_id=experiment_workflow_id,
                run_input=experiment_input,
            ),
        ),
        program_plans=(
            AutopilotProgramPlanV1(
                organization_id=portfolio_input.organization_id,
                team_id=portfolio_input.team_id,
                runtime_binding_id=portfolio_input.runtime_binding_id,
                disposition=AutopilotProgramDisposition.RUN_SUPERVISOR,
                reason_codes=("GROWTH_PROGRAM_SUPERVISOR_READY",),
                graduation_decision_ref="graduation-decision:autopilot-upgrade:v1",
                growth_program_ref=program_ref,
                campaign_ref=program_campaign_ref,
                child_workflow_id=program_workflow_id,
                run_input=program_input,
            ),
        ),
    )
    supervisor_port = InMemoryOfflineReplayProgramSupervisorPortV2(
        run_inputs=(program_child,),
        next_wake_delay_seconds=None,
    )
    root_input = AutopilotRootInputV1(
        organization_id=portfolio_input.organization_id,
        team_id=portfolio_input.team_id,
        runtime_binding_id=portfolio_input.runtime_binding_id,
        activation_epoch=portfolio_input.activation_epoch,
        binding_generation=portfolio_input.binding_generation,
        domain_revision=1,
        scenario_id=portfolio_input.scenario_id,
        scenario_version=portfolio_input.scenario_version,
        scenario_content_hash=portfolio_input.scenario_content_hash,
        mandate_ref=portfolio_input.mandate_ref,
        mandate_version=portfolio_input.mandate_version,
        run_vertical_slice=False,
    )
    workflow_id = "company-autopilot-existing-root-upgrade-v1"

    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[company_pydantic_ai_plugin()]
        ) as environment,
        build_company_offline_replay_worker(
            environment.client,
            portfolio_port=portfolio_port,
            journey_port=journey_port,
            program_journey_port=program_journey_port,
            program_supervisor_port=supervisor_port,
            autopilot_port=autopilot_port,
            task_queue=TASK_QUEUE,
        ),
    ):
        dispatcher = AutopilotRuntimeDispatcherV1(
            environment.client,
            task_queue=TASK_QUEUE,
        )
        handle = await dispatcher.start_root(workflow_id, root_input)
        for _ in range(200):
            before_wake = await dispatcher.get_snapshot(workflow_id)
            if before_wake.stage is AutopilotStage.PORTFOLIO_COMPLETED:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("existing root did not settle at its Portfolio-only boundary")
        assert before_wake.vertical_slice_enabled is False
        assert not autopilot_port.experiment_plan_requests
        before_wake_history = await handle.fetch_history()
        marker_count_before_wake = sum(
            event.HasField("marker_recorded_event_attributes")
            for event in before_wake_history.events
        )

        await dispatcher.wake(
            workflow_id,
            AutopilotWakeCommandV1(
                command_id="enable-existing-root-vertical-slice",
                organization_id=root_input.organization_id,
                team_id=root_input.team_id,
                runtime_binding_id=root_input.runtime_binding_id,
                activation_epoch=root_input.activation_epoch,
                binding_generation=root_input.binding_generation,
                domain_revision=2,
            ),
        )
        for _ in range(500):
            upgraded = await dispatcher.get_snapshot(workflow_id)
            if (
                upgraded.stage is AutopilotStage.PROGRAM_RUNNING
                and supervisor_port.completion_requests
            ):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("existing root WAKE did not reach the Program Journey")

        assert upgraded.vertical_slice_enabled is True
        assert upgraded.experiment_ref == experiment_ref
        assert upgraded.growth_program_ref == program_ref
        await dispatcher.stop(
            workflow_id,
            RuntimeControlCommandV1(
                command_id="stop-upgraded-autopilot-root",
                organization_id=root_input.organization_id,
                team_id=root_input.team_id,
                runtime_binding_id=root_input.runtime_binding_id,
                activation_epoch=root_input.activation_epoch,
                binding_generation=root_input.binding_generation,
                domain_revision=3,
            ),
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_stage is AutopilotStage.TERMINAL
    assert result.growth_program_ref == program_ref
    assert result.last_team_run_id == program_child.team_run_id
    assert len(autopilot_port.experiment_completion_requests) == 1
    assert len(autopilot_port.program_start_requests) == 1
    assert len(supervisor_port.completion_requests) == 1
    assert portfolio_port.external_side_effect_count == 0
    assert journey_port.external_side_effect_count == 0
    assert program_journey_port.external_side_effect_count == 0
    assert supervisor_port.external_side_effect_count == 0
    assert (
        sum(event.HasField("marker_recorded_event_attributes") for event in history.events)
        > marker_count_before_wake
    )
    replay = await Replayer(
        workflows=[CompanyAutopilotRootWorkflowV1],
        plugins=[company_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
