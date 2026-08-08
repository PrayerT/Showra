"""Durability, tenant isolation, and fail-closed boundary checks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import models
from pydantic_ai.models.test import TestModel
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from showra_growth_sandbox.agents import TEAM_AGENTS
from showra_growth_sandbox.contracts import (
    DeliveryCommand,
    DeliveryKind,
    EventType,
    ExecutionMode,
    TeamEvent,
    TeamRunResult,
    TeamSnapshot,
    TeamStatus,
)
from showra_growth_sandbox.fixtures import sintera_team_input
from showra_growth_sandbox.journal import SandboxJournal
from showra_growth_sandbox.runtime import build_worker, pydantic_ai_plugin
from showra_growth_sandbox.workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


async def _wait_for_status(handle: Any, expected: TeamStatus) -> TeamSnapshot:
    for _ in range(300):
        snapshot = await handle.query(CompanyGrowthTeamWorkflow.snapshot)
        if snapshot.status == expected:
            return snapshot
        await asyncio.sleep(0.01)
    raise TimeoutError(f"workflow did not reach {expected.value}")


async def _start_waiting_workflow(environment: Any, journal: SandboxJournal) -> Any:
    run_input = sintera_team_input(
        scenario_id="worker-restart-v1",
        followup_delay_seconds=365 * 24 * 60 * 60,
    )
    async with build_worker(environment.client, journal):
        handle = await environment.client.start_workflow(
            CompanyGrowthTeamWorkflow.run,
            run_input,
            id="growth-team:org-sintera-sandbox:worker-restart-v1",
            task_queue=TEAM_TASK_QUEUE,
        )
        await _wait_for_status(handle, TeamStatus.WAITING_FOR_ENGAGEMENT)
    return handle


async def _resume_with_new_worker(
    environment: Any,
    journal: SandboxJournal,
    handle: Any,
) -> tuple[TeamRunResult, TeamSnapshot]:
    async with build_worker(environment.client, journal):
        result = await handle.result()
        snapshot = await handle.query(CompanyGrowthTeamWorkflow.snapshot)
    return result, snapshot


async def test_worker_lifecycle_restart_replays_and_deduplicates_events(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "worker-restart.sqlite3"
    first_worker_journal = SandboxJournal(database_path)

    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[pydantic_ai_plugin()]
    ) as environment:
        handle = await _start_waiting_workflow(environment, first_worker_journal)

        rejected = TeamEvent(
            event_id="evt-wrong-tenant",
            organization_id="org-other",
            scenario_id="worker-restart-v1",
            event_type=EventType.INQUIRY_SUBMITTED,
            account_id="acct-jiangsu-tool-001",
        )
        accepted = TeamEvent(
            event_id="evt-after-restart",
            organization_id="org-sintera-sandbox",
            scenario_id="worker-restart-v1",
            event_type=EventType.INQUIRY_SUBMITTED,
            account_id="acct-jiangsu-tool-001",
        )
        await handle.signal(CompanyGrowthTeamWorkflow.submit_event, rejected)
        await handle.signal(CompanyGrowthTeamWorkflow.submit_event, accepted)
        await handle.signal(CompanyGrowthTeamWorkflow.submit_event, accepted)

        second_worker_journal = SandboxJournal(database_path)
        result, snapshot = await _resume_with_new_worker(
            environment,
            second_worker_journal,
            handle,
        )
        history = await handle.fetch_history()

    assert result.final_status == TeamStatus.HANDOFF
    assert result.accepted_event_ids == [accepted.event_id]
    assert result.handoff is not None
    assert result.handoff.source_event_id == accepted.event_id
    assert snapshot.accepted_event_count == 1
    assert snapshot.duplicate_event_count == 1
    assert snapshot.rejected_event_count == 1
    assert snapshot.artifact_count == 4
    assert second_worker_journal.count_artifacts(result.organization_id) == 4
    assert second_worker_journal.count_events(result.organization_id) == 1
    assert second_worker_journal.count_deliveries(result.organization_id) == 1

    replay = await Replayer(
        workflows=[CompanyGrowthTeamWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def _run_two_tenants(environment: Any, journal: SandboxJournal) -> list[TeamRunResult]:
    shared_scenario_id = "shared-scenario-v1"
    async with build_worker(environment.client, journal):
        handles = []
        for organization_id in ("org-alpha", "org-beta"):
            handle = await environment.client.start_workflow(
                CompanyGrowthTeamWorkflow.run,
                sintera_team_input(
                    organization_id=organization_id,
                    scenario_id=shared_scenario_id,
                    followup_delay_seconds=365 * 24 * 60 * 60,
                ),
                id=f"growth-team:{organization_id}:{shared_scenario_id}",
                task_queue=TEAM_TASK_QUEUE,
            )
            handles.append(handle)

        for handle in handles:
            await _wait_for_status(handle, TeamStatus.WAITING_FOR_ENGAGEMENT)

        for organization_id, handle in zip(("org-alpha", "org-beta"), handles, strict=True):
            await handle.signal(
                CompanyGrowthTeamWorkflow.submit_event,
                TeamEvent(
                    event_id="evt-shared-id",
                    organization_id=organization_id,
                    scenario_id=shared_scenario_id,
                    event_type=EventType.INQUIRY_SUBMITTED,
                    account_id="acct-jiangsu-tool-001",
                ),
            )
        return await asyncio.gather(*(handle.result() for handle in handles))


async def test_same_business_ids_are_isolated_by_organization(tmp_path: Path) -> None:
    journal = SandboxJournal(tmp_path / "tenant-isolation.sqlite3")
    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[pydantic_ai_plugin()]
    ) as environment:
        results = await _run_two_tenants(environment, journal)

    assert {result.organization_id for result in results} == {"org-alpha", "org-beta"}
    for result in results:
        assert result.final_status == TeamStatus.HANDOFF
        assert journal.count_artifacts(result.organization_id) == 4
        assert journal.count_events(result.organization_id) == 1
        assert journal.count_deliveries(result.organization_id) == 1

    deliveries = journal.export_summary()["deliveries"]
    assert len(deliveries) == 2
    assert len({delivery["delivery_id"] for delivery in deliveries}) == 2


async def _run_rejected_live_workflow(
    environment: Any,
    journal: SandboxJournal,
) -> None:
    async with build_worker(environment.client, journal):
        await environment.client.execute_workflow(
            CompanyGrowthTeamWorkflow.run,
            sintera_team_input(scenario_id="live-workflow-must-fail-v1").model_copy(
                update={"execution_mode": ExecutionMode.LIVE}
            ),
            id="growth-team:org-sintera-sandbox:live-workflow-must-fail-v1",
            task_queue=TEAM_TASK_QUEUE,
        )


async def test_sandbox_fails_closed_for_models_and_live_delivery(tmp_path: Path) -> None:
    assert models.ALLOW_MODEL_REQUESTS is False
    assert all(isinstance(agent.model, TestModel) for agent in TEAM_AGENTS)

    journal = SandboxJournal(tmp_path / "fail-closed.sqlite3")
    live_command = DeliveryCommand(
        organization_id="org-sintera-sandbox",
        scenario_id="live-must-fail-v1",
        execution_mode=ExecutionMode.LIVE,
        idempotency_key="live-must-fail-v1:initial",
        account_id="acct-jiangsu-tool-001",
        delivery_kind=DeliveryKind.INITIAL,
        public_channel="bd@example.invalid",
    )
    with pytest.raises(ValueError, match="DRY_RUN"):
        await journal.simulate_delivery(live_command)

    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[pydantic_ai_plugin()]
    ) as environment:
        with pytest.raises(WorkflowFailureError) as failure:
            await _run_rejected_live_workflow(environment, journal)

    assert isinstance(failure.value.__cause__, ApplicationError)
    assert failure.value.__cause__.type == "SandboxExecutionModeRejected"
    assert journal.count_artifacts(live_command.organization_id) == 0
    assert journal.count_deliveries(live_command.organization_id) == 0
