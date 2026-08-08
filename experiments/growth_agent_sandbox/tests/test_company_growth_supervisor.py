"""Company-level recurring supervision and Continue-As-New checks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from temporalio.client import WorkflowContinuedAsNewError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from showra_growth_sandbox.contracts import (
    SupervisorRunResult,
    SupervisorSnapshot,
    SupervisorStatus,
    TeamStatus,
)
from showra_growth_sandbox.fixtures import sintera_supervisor_input
from showra_growth_sandbox.journal import SandboxJournal
from showra_growth_sandbox.runtime import build_worker, pydantic_ai_plugin
from showra_growth_sandbox.supervisor import CompanyGrowthSupervisorWorkflow
from showra_growth_sandbox.workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


async def _wait_for_snapshot(
    handle: Any,
    predicate: Any,
    *,
    description: str,
) -> SupervisorSnapshot:
    for _ in range(500):
        snapshot = await handle.query(CompanyGrowthSupervisorWorkflow.snapshot)
        if predicate(snapshot):
            return snapshot
        await asyncio.sleep(0.01)
    raise TimeoutError(f"supervisor did not reach {description}")


async def test_supervisor_continues_as_new_and_suppresses_cross_cycle_duplicates(
    tmp_path: Path,
) -> None:
    journal = SandboxJournal(tmp_path / "supervisor-continue.sqlite3")
    workflow_id = "supervisor:org-sintera-supervisor-sandbox:continue-v1"

    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_worker(environment.client, journal),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            sintera_supervisor_input(
                supervisor_id="continue-v1",
                continue_as_new_every=2,
                maximum_cycles=3,
            ),
            id=workflow_id,
            task_queue=TEAM_TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None
        initial_snapshot = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.organization_id == "org-sintera-supervisor-sandbox",
            description="initialized first generation",
        )
        assert initial_snapshot.generation == 1
        assert initial_snapshot.workflow_run_id == first_run_id

        with pytest.raises(WorkflowContinuedAsNewError) as continued:
            await handle.result(follow_runs=False)
        second_run_id = continued.value.new_execution_run_id
        assert second_run_id

        result: SupervisorRunResult = await handle.result()
        final_snapshot = await handle.query(CompanyGrowthSupervisorWorkflow.snapshot)
        first_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=first_run_id,
        ).fetch_history()
        second_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=second_run_id,
        ).fetch_history()

    assert result.final_status == SupervisorStatus.MAX_CYCLES_REACHED
    assert result.generation == 2
    assert result.continuation_count == 1
    assert result.completed_cycles == 3
    assert result.cycle_status_counts == {
        TeamStatus.FOLLOWED_UP.value: 1,
        TeamStatus.BLOCKED.value: 2,
    }
    assert final_snapshot.completed_cycles == 3
    assert final_snapshot.generation == 2
    assert final_snapshot.workflow_run_id == second_run_id
    assert final_snapshot.workflow_run_id != initial_snapshot.workflow_run_id

    assert journal.count_artifacts(result.organization_id) == 12
    assert journal.count_deliveries(result.organization_id) == 2
    deliveries = journal.export_summary()["deliveries"]
    assert {delivery["delivery_kind"] for delivery in deliveries} == {
        "INITIAL",
        "FOLLOWUP",
    }
    assert all(delivery["external_side_effect_count"] == 0 for delivery in deliveries)

    replayer = Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamWorkflow],
        plugins=[pydantic_ai_plugin()],
    )
    first_replay = await replayer.replay_workflow(first_history)
    second_replay = await replayer.replay_workflow(second_history)
    assert first_replay.replay_failure is None
    assert second_replay.replay_failure is None


async def test_supervisor_pauses_resumes_and_stops_between_cycles(tmp_path: Path) -> None:
    journal = SandboxJournal(tmp_path / "supervisor-control.sqlite3")

    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_worker(environment.client, journal),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            sintera_supervisor_input(
                supervisor_id="control-v1",
                child_followup_delay_seconds=0.05,
                scan_interval_seconds=0.2,
                continue_as_new_every=100,
                maximum_cycles=None,
            ),
            id="supervisor:org-sintera-supervisor-sandbox:control-v1",
            task_queue=TEAM_TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        await _wait_for_snapshot(
            handle,
            lambda snapshot: (
                snapshot.completed_cycles == 1
                and snapshot.status == SupervisorStatus.WAITING_NEXT_SCAN
            ),
            description="first cycle wait",
        )

        await handle.signal(CompanyGrowthSupervisorWorkflow.pause)
        paused = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.status == SupervisorStatus.PAUSED,
            description="paused state",
        )
        await asyncio.sleep(0.3)
        still_paused = await handle.query(CompanyGrowthSupervisorWorkflow.snapshot)
        assert still_paused.completed_cycles == paused.completed_cycles == 1

        await handle.signal(CompanyGrowthSupervisorWorkflow.resume)
        await _wait_for_snapshot(
            handle,
            lambda snapshot: (
                snapshot.completed_cycles == 2
                and snapshot.status == SupervisorStatus.WAITING_NEXT_SCAN
            ),
            description="second cycle wait after resume",
        )

        await handle.signal(CompanyGrowthSupervisorWorkflow.stop)
        result: SupervisorRunResult = await handle.result()

    assert result.final_status == SupervisorStatus.STOPPED
    assert result.completed_cycles == 2
    assert result.continuation_count == 0
    assert result.cycle_status_counts == {
        TeamStatus.FOLLOWED_UP.value: 1,
        TeamStatus.BLOCKED.value: 1,
    }
    assert journal.count_artifacts(result.organization_id) == 8
    assert journal.count_deliveries(result.organization_id) == 2


async def test_supervisor_stop_cancels_active_child_without_orphan(tmp_path: Path) -> None:
    journal = SandboxJournal(tmp_path / "supervisor-cancel-child.sqlite3")

    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_worker(environment.client, journal),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            sintera_supervisor_input(
                supervisor_id="cancel-child-v1",
                child_followup_delay_seconds=365 * 24 * 60 * 60,
                maximum_cycles=None,
            ),
            id="supervisor:org-sintera-supervisor-sandbox:cancel-child-v1",
            task_queue=TEAM_TASK_QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )
        running = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.current_child_workflow_id is not None,
            description="active child",
        )
        assert running.current_child_workflow_id is not None
        child_handle = environment.client.get_workflow_handle(running.current_child_workflow_id)

        for _ in range(500):
            child_snapshot = await child_handle.query(CompanyGrowthTeamWorkflow.snapshot)
            if child_snapshot.status == TeamStatus.WAITING_FOR_ENGAGEMENT:
                break
            await asyncio.sleep(0.01)
        else:
            raise TimeoutError("child did not reach engagement wait")

        await handle.signal(CompanyGrowthSupervisorWorkflow.stop)
        result: SupervisorRunResult = await handle.result()
        child_description = await child_handle.describe()

    assert result.final_status == SupervisorStatus.STOPPED
    assert result.completed_cycles == 0
    assert child_description.status.name == "CANCELED"
    assert journal.count_artifacts(result.organization_id) == 4
    assert journal.count_deliveries(result.organization_id) == 1
