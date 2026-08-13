from __future__ import annotations

from typing import Any

import pytest
from temporalio.common import WorkerDeploymentVersion
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker, WorkerDeploymentConfig

from growth_runtime.live_research_team_activities import (
    InMemoryLiveResearchTeamRuntimePortV1,
    LiveResearchTeamRuntimeActivitiesV1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
)
from growth_runtime.live_research_team_names import (
    ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1,
    FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV1

TASK_QUEUE = "showra-growth-live-research-team-tests-v1"
pytestmark = pytest.mark.asyncio


def _run_input(
    *,
    team_run_id: str = "team-run:live-research-team-v1",
) -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:live-research-team-tests",
        team_id="company-growth-team:live-research-team-tests",
        runtime_binding_id="runtime-binding:live-research-team-tests",
        team_run_id=team_run_id,
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:live-research-team-tests",
        mandate_version=4,
        mandate_content_hash="a" * 64,
        subject_ref="product-market-hypothesis:meihu-evidence-test",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _seven_run_two_defer_directives(
    run_input: LiveResearchTeamRunInputV1,
) -> tuple[LiveResearchRoleDirectiveV1, ...]:
    deferred_wake_events = {
        LiveResearchTeamRoleV1.CONTENT_SPECIALIST: "QUALIFICATION_AND_CONTENT_GATE_READY",
        LiveResearchTeamRoleV1.ENGAGEMENT_AGENT: "VERIFIED_ENGAGEMENT_EVENT_RECEIVED",
    }
    return tuple(
        LiveResearchRoleDirectiveV1(
            role=item.role,
            work_item_ref=item.work_item_ref,
            disposition=(
                LiveResearchRoleDispositionV1.DEFER
                if item.role in deferred_wake_events
                else LiveResearchRoleDispositionV1.RUN
            ),
            reason_codes=(
                "ROLE_WAITING_FOR_DETERMINISTIC_GATE"
                if item.role in deferred_wake_events
                else "ROLE_STAGE_ADMITTED",
            ),
            wake_event_type=deferred_wake_events.get(item.role),
        )
        for item in run_input.role_work_items
    )


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run_once(
    *,
    workflow_id: str,
    run_input: LiveResearchTeamRunInputV1,
    port: InMemoryLiveResearchTeamRuntimePortV1,
) -> tuple[Any, Any]:
    activities = LiveResearchTeamRuntimeActivitiesV1(port)
    async with (
        await WorkflowEnvironment.start_time_skipping() as environment,
        Worker(
            environment.client,
            task_queue=TASK_QUEUE,
            workflows=[LiveResearchTeamRunWorkflowV1],
            activities=list(activities.registered_activities),
            max_cached_workflows=0,
            deployment_config=WorkerDeploymentConfig(
                version=WorkerDeploymentVersion(
                    deployment_name="showra-growth-live-research-team-tests",
                    build_id="live-research-team-tests-v1",
                ),
                use_worker_versioning=True,
            ),
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


async def test_integrated_team_records_all_nine_roles_in_order_and_replays() -> None:
    run_input = _run_input()
    port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input)
    )
    result, history = await _run_once(
        workflow_id="live-research-integrated-team-v1",
        run_input=run_input,
        port=port,
    )

    entries = result.timeline.entries
    assert tuple(entry.role for entry in entries) == LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    assert tuple(entry.disposition for entry in entries) == (
        *(LiveResearchRoleDispositionV1.RUN for _ in range(7)),
        LiveResearchRoleDispositionV1.DEFER,
        LiveResearchRoleDispositionV1.DEFER,
    )
    assert [(entry.started_ordinal, entry.completed_ordinal) for entry in entries] == [
        (ordinal, ordinal + 1) for ordinal in range(1, 18, 2)
    ]
    assert result.outcome == LiveResearchTeamOutcomeV1.PROGRESSED
    assert result.timeline.model_request_count == 7
    assert result.timeline.research_provider_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert result.external_side_effect_count == 0

    assert [request.role for request in port.execution_requests] == list(
        LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:7]
    )
    assert [request.role for request in port.disposition_requests] == list(
        LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[7:]
    )
    assert [len(request.predecessor_artifact_refs) for request in port.execution_requests] == [
        0,
        1,
        2,
        1,
        1,
        0,
        3,
    ]
    assert [len(request.predecessor_application_refs) for request in port.execution_requests] == [
        0,
        1,
        2,
        1,
        1,
        0,
        3,
    ]
    verifier_request = next(
        request
        for request in port.execution_requests
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    )
    assert verifier_request.predecessor_artifact_refs == ()
    assert verifier_request.predecessor_application_refs == ()
    assert all(entry.artifact_ref is not None for entry in entries[:7])
    assert all(entry.application_ref is not None for entry in entries[:7])
    assert all(entry.model_request_count == 0 for entry in entries[7:])
    assert all(entry.artifact_ref is None for entry in entries[7:])
    assert all(entry.application_ref is None for entry in entries[7:])
    assert all(entry.wake_event_type is not None for entry in entries[7:])
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    assert port.external_side_effect_count == 0
    assert len(port.finalization_calls) == 1

    assert _scheduled_activity_names(history) == [
        ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
        *(EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1 for _ in range(7)),
        RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
        RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
        FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    ]
    replay = await Replayer(workflows=[LiveResearchTeamRunWorkflowV1]).replay_workflow(history)
    assert replay.replay_failure is None


async def test_rejected_admission_records_nine_blocks_instead_of_silent_off() -> None:
    run_input = _run_input(team_run_id="team-run:live-research-team-rejected-v1")
    port = InMemoryLiveResearchTeamRuntimePortV1(admitted=False)
    result, history = await _run_once(
        workflow_id="live-research-integrated-team-rejected-v1",
        run_input=run_input,
        port=port,
    )

    assert result.outcome == LiveResearchTeamOutcomeV1.BLOCKED
    assert len(result.timeline.entries) == 9
    assert all(
        entry.disposition == LiveResearchRoleDispositionV1.BLOCK
        for entry in result.timeline.entries
    )
    assert result.timeline.model_request_count == 0
    assert result.timeline.research_provider_call_count == 0
    assert port.execution_requests == []
    assert len(port.disposition_requests) == 9
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    assert port.external_side_effect_count == 0
    assert _scheduled_activity_names(history) == [
        ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
        *(RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1 for _ in range(9)),
        FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    ]
