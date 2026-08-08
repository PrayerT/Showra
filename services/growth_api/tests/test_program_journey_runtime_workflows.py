from __future__ import annotations

from typing import Any

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.journey_activities_v2 import InMemoryOfflineReplayProgramJourneyPort
from growth_runtime.journey_contracts import JOURNEY_AGENT_ORDER, JourneyStage
from growth_runtime.journey_names import (
    ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2,
    APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
    PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
    PROGRAM_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2,
    PROGRAM_CONTENT_SPECIALIST_MODEL_ACTIVITY_V2,
    PROGRAM_ENGAGEMENT_MODEL_ACTIVITY_V2,
    PROGRAM_EXPERIMENT_MANAGER_MODEL_ACTIVITY_V2,
)
from growth_runtime.journey_runtime import (
    build_program_journey_offline_replay_worker,
    journey_pydantic_ai_plugin,
)
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from tests.program_journey_runtime_fixtures import program_journey_run_input

TASK_QUEUE = "showra-growth-program-journey-offline-replay-tests-v2"
pytestmark = pytest.mark.asyncio


def _activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run(*, workflow_id: str, port: InMemoryOfflineReplayProgramJourneyPort):
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[journey_pydantic_ai_plugin()]
        ) as environment,
        build_program_journey_offline_replay_worker(
            environment.client,
            task_queue=TASK_QUEUE,
            port=port,
        ),
    ):
        handle = await environment.client.start_workflow(
            ProgramJourneyOfflineReplayTeamRunWorkflow.run,
            program_journey_run_input(team_run_id=f"run-{workflow_id}"),
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


async def test_program_journey_runs_four_v2_stages_and_replays() -> None:
    port = InMemoryOfflineReplayProgramJourneyPort()
    result, history = await _run(workflow_id="program-journey-success-v2", port=port)

    assert result.schema_version == "showra.growth.journey-run-result.v2"
    assert result.accepted is True
    assert result.reason_codes == ("DRY_RUN_PROGRAM_JOURNEY_ACCEPTED",)
    assert result.parent_kind == "GROWTH_PROGRAM"
    assert result.parent_ref == program_journey_run_input().parent_ref
    assert result.parent_fingerprint == f"sha256:{'1' * 64}"
    assert result.campaign_fingerprint == f"sha256:{'2' * 64}"
    assert result.agent_execution_order == JOURNEY_AGENT_ORDER
    assert tuple(receipt.stage for receipt in result.stage_receipts) == tuple(JourneyStage)
    assert result.journey_count == 8
    assert result.delivery_count == 6
    assert result.followup_count == 1
    assert result.handoff_count == 2
    assert result.suppression_count == 1
    assert result.external_side_effect_count == 0
    assert len(port.artifact_writes) == 4
    assert len(port.stage_requests) == 4
    assert all(item.schema_version.endswith(".v2") for item in port.artifact_writes)
    assert all(item.schema_version.endswith(".v2") for item in result.artifact_refs)
    assert all(item.schema_version.endswith(".v2") for item in result.stage_receipts)
    assert all(item.parent_ref == result.parent_ref for item in port.artifact_writes)
    assert all(item.parent_ref == result.parent_ref for item in port.stage_requests)
    assert port.external_side_effect_count == 0

    assert _activity_names(history) == [
        ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2,
        PROGRAM_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2,
        PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
        APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
        PROGRAM_CONTENT_SPECIALIST_MODEL_ACTIVITY_V2,
        PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
        APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
        PROGRAM_EXPERIMENT_MANAGER_MODEL_ACTIVITY_V2,
        PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
        APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
        PROGRAM_ENGAGEMENT_MODEL_ACTIVITY_V2,
        PERSIST_PROGRAM_JOURNEY_ARTIFACT_ACTIVITY_V2,
        APPLY_PROGRAM_JOURNEY_STAGE_ACTIVITY_V2,
    ]
    assert any(event.HasField("timer_started_event_attributes") for event in history.events)
    replay = await Replayer(
        workflows=[ProgramJourneyOfflineReplayTeamRunWorkflow],
        plugins=[journey_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_program_journey_admission_block_stops_before_agents() -> None:
    port = InMemoryOfflineReplayProgramJourneyPort(admitted=False)
    result, history = await _run(workflow_id="program-journey-block-v2", port=port)

    assert result.accepted is False
    assert result.reason_codes == ("PROGRAM_JOURNEY_RUN_NOT_ADMITTED",)
    assert result.artifact_refs == ()
    assert result.stage_receipts == ()
    assert port.artifact_writes == []
    assert port.stage_requests == []
    assert _activity_names(history) == [ADMIT_PROGRAM_JOURNEY_RUN_ACTIVITY_V2]
