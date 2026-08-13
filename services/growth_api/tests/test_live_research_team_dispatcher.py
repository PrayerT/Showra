from __future__ import annotations

from datetime import timedelta

import pytest
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
)
from growth_runtime.live_research_team_dispatcher import (
    LiveResearchTeamDispatcherV1,
    live_research_team_workflow_id_v1,
)
from growth_runtime.live_research_team_names import LIVE_RESEARCH_TEAM_TASK_QUEUE_V1
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV1


class _FakeHandle:
    def __init__(self, result: object) -> None:
        self._result = result

    async def result(self) -> object:
        return self._result


class _FakeClient:
    def __init__(self) -> None:
        self.start_calls: list[tuple[object, object, dict[str, object]]] = []
        self.handle_calls: list[tuple[object, str]] = []
        self.handle = _FakeHandle(result={"accepted": True})

    async def start_workflow(self, workflow: object, value: object, **kwargs: object):
        self.start_calls.append((workflow, value, kwargs))
        return self.handle

    def get_workflow_handle_for(self, workflow: object, workflow_id: str):
        self.handle_calls.append((workflow, workflow_id))
        return self.handle


def _run_input() -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:dispatcher-test",
        team_id="company-growth-team:dispatcher-test",
        runtime_binding_id="runtime-binding:dispatcher-test",
        team_run_id="team-run:dispatcher-test",
        activation_epoch=3,
        binding_generation=2,
        mandate_ref="growth-mandate:dispatcher-test:v4",
        mandate_version=4,
        mandate_content_hash="a" * 64,
        subject_ref="portfolio-snapshot:dispatcher-test",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:dispatcher-test:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def test_workflow_id_is_v1_and_does_not_reuse_the_legacy_binding_root() -> None:
    run_input = _run_input()

    workflow_id = live_research_team_workflow_id_v1(
        team_id=run_input.team_id,
        activation_epoch=run_input.activation_epoch,
        team_run_id=run_input.team_run_id,
    )

    assert workflow_id.startswith("showra-growth-live-research-team:")
    assert workflow_id.endswith(":v1")
    assert not workflow_id.startswith("growth-live-shadow-research:")
    assert not workflow_id.startswith("growth-autopilot:")


@pytest.mark.asyncio
async def test_dispatcher_starts_only_the_prepared_coordinator_input() -> None:
    client = _FakeClient()
    dispatcher = LiveResearchTeamDispatcherV1(client)  # type: ignore[arg-type]
    run_input = _run_input()
    workflow_id = live_research_team_workflow_id_v1(
        team_id=run_input.team_id,
        activation_epoch=run_input.activation_epoch,
        team_run_id=run_input.team_run_id,
    )

    handle = await dispatcher.start_run(workflow_id, run_input)

    assert handle is client.handle
    assert client.start_calls == [
        (
            LiveResearchTeamRunWorkflowV1.run,
            run_input,
            {
                "id": workflow_id,
                "task_queue": LIVE_RESEARCH_TEAM_TASK_QUEUE_V1,
                "task_timeout": timedelta(seconds=10),
                "id_reuse_policy": WorkflowIDReusePolicy.REJECT_DUPLICATE,
                "id_conflict_policy": WorkflowIDConflictPolicy.USE_EXISTING,
            },
        )
    ]


@pytest.mark.asyncio
async def test_dispatcher_rejects_a_workflow_id_outside_the_input_fence() -> None:
    dispatcher = LiveResearchTeamDispatcherV1(_FakeClient())  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="immutable LIVE research TeamRun input"):
        await dispatcher.start_run("legacy-production-search-round", _run_input())


def test_dispatcher_rejects_every_non_dedicated_task_queue() -> None:
    with pytest.raises(ValueError, match="dedicated task queue"):
        LiveResearchTeamDispatcherV1(  # type: ignore[arg-type]
            _FakeClient(),
            task_queue="showra-growth-live-shadow-v1",
        )


@pytest.mark.asyncio
async def test_result_follows_the_stable_workflow_id() -> None:
    client = _FakeClient()
    dispatcher = LiveResearchTeamDispatcherV1(client)  # type: ignore[arg-type]
    workflow_id = live_research_team_workflow_id_v1(
        team_id="company-growth-team:dispatcher-test",
        activation_epoch=3,
        team_run_id="team-run:dispatcher-test",
    )

    result = await dispatcher.result(workflow_id)

    assert result == {"accepted": True}
    assert client.handle_calls == [(LiveResearchTeamRunWorkflowV1.run, workflow_id)]
