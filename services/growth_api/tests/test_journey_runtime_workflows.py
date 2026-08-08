from __future__ import annotations

from typing import Any

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.journey_activities import InMemoryOfflineReplayJourneyPort
from growth_runtime.journey_contracts import JOURNEY_AGENT_ORDER, JourneyStage
from growth_runtime.journey_names import (
    ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V1,
    ADMIT_JOURNEY_RUN_ACTIVITY_V1,
    APPLY_JOURNEY_STAGE_ACTIVITY_V1,
    CONTENT_SPECIALIST_MODEL_ACTIVITY_V1,
    ENGAGEMENT_MODEL_ACTIVITY_V1,
    EXPERIMENT_MANAGER_MODEL_ACTIVITY_V1,
    PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
)
from growth_runtime.journey_runtime import (
    build_journey_offline_replay_worker,
    journey_pydantic_ai_plugin,
)
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from tests.journey_runtime_fixtures import journey_run_input

TASK_QUEUE = "showra-growth-journey-offline-replay-tests-v1"
pytestmark = pytest.mark.asyncio


def _activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run(*, workflow_id: str, port: InMemoryOfflineReplayJourneyPort):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[journey_pydantic_ai_plugin()]
        ) as environment,
        build_journey_offline_replay_worker(
            environment.client,
            task_queue=TASK_QUEUE,
            port=port,
        ),
    ):
        handle = await environment.client.start_workflow(
            JourneyOfflineReplayTeamRunWorkflow.run,
            journey_run_input(team_run_id=f"run-{workflow_id}"),
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


async def test_four_journey_agents_apply_four_deterministic_stages_and_accept() -> None:
    port = InMemoryOfflineReplayJourneyPort()
    result, history = await _run(workflow_id="journey-success-v1", port=port)

    assert result.accepted is True
    assert result.reason_codes == ("DRY_RUN_JOURNEY_ACCEPTED",)
    assert result.agent_execution_order == JOURNEY_AGENT_ORDER
    assert tuple(receipt.stage for receipt in result.stage_receipts) == tuple(JourneyStage)
    assert result.journey_count == 8
    assert result.delivery_count == 6
    assert result.followup_count == 1
    assert result.handoff_count >= 2
    assert result.suppression_count == 1
    assert result.external_side_effect_count == 0
    assert len(port.artifact_writes) == 4
    assert len(port.stage_requests) == 4
    assert port.external_side_effect_count == 0

    assert _activity_names(history) == [
        ADMIT_JOURNEY_RUN_ACTIVITY_V1,
        ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V1,
        PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
        APPLY_JOURNEY_STAGE_ACTIVITY_V1,
        CONTENT_SPECIALIST_MODEL_ACTIVITY_V1,
        PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
        APPLY_JOURNEY_STAGE_ACTIVITY_V1,
        EXPERIMENT_MANAGER_MODEL_ACTIVITY_V1,
        PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
        APPLY_JOURNEY_STAGE_ACTIVITY_V1,
        ENGAGEMENT_MODEL_ACTIVITY_V1,
        PERSIST_JOURNEY_ARTIFACT_ACTIVITY_V1,
        APPLY_JOURNEY_STAGE_ACTIVITY_V1,
    ]
    assert any(event.HasField("timer_started_event_attributes") for event in history.events)
    replay = await Replayer(
        workflows=[JourneyOfflineReplayTeamRunWorkflow],
        plugins=[journey_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_journey_admission_block_stops_before_agents_and_domain_stages() -> None:
    port = InMemoryOfflineReplayJourneyPort(admitted=False)
    result, history = await _run(workflow_id="journey-block-v1", port=port)

    assert result.accepted is False
    assert result.reason_codes == ("JOURNEY_RUN_NOT_ADMITTED",)
    assert result.artifact_refs == ()
    assert result.stage_receipts == ()
    assert port.artifact_writes == []
    assert port.stage_requests == []
    assert _activity_names(history) == [ADMIT_JOURNEY_RUN_ACTIVITY_V1]
