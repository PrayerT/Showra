from __future__ import annotations

from datetime import timedelta

import pytest
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorControlCommandV1,
    LiveResearchSupervisorInputV1,
    LiveResearchSupervisorStatusV1,
    LiveResearchSupervisorWakeCommandV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    live_research_supervisor_workflow_id_v1,
)
from growth_runtime.live_research_supervisor_workflows import (
    LiveResearchSupervisorWorkflowV1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
)
from growth_runtime.live_research_team_dispatcher import (
    LiveResearchSupervisorDispatcherV1,
)


class _FakeHandle:
    def __init__(self) -> None:
        self.signal_calls: list[tuple[object, object]] = []
        self.query_calls: list[object] = []

    async def signal(self, signal: object, value: object) -> None:
        self.signal_calls.append((signal, value))

    async def query(self, query: object) -> object:
        self.query_calls.append(query)
        return {"status": LiveResearchSupervisorStatusV1.WAITING}

    async def result(self) -> object:
        return {"final_status": LiveResearchSupervisorStatusV1.STOPPED}


class _FakeClient:
    def __init__(self) -> None:
        self.handle = _FakeHandle()
        self.start_calls: list[tuple[object, object, dict[str, object]]] = []
        self.handle_calls: list[tuple[object, str]] = []

    async def start_workflow(self, workflow: object, value: object, **kwargs: object):
        self.start_calls.append((workflow, value, kwargs))
        return self.handle

    def get_workflow_handle_for(self, workflow: object, workflow_id: str):
        self.handle_calls.append((workflow, workflow_id))
        return self.handle


def _team_run(
    team_run_id: str = "team-run:supervisor-dispatcher:initial",
) -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:supervisor-dispatcher",
        team_id="company-growth-team:supervisor-dispatcher",
        runtime_binding_id="runtime-binding:supervisor-dispatcher",
        team_run_id=team_run_id,
        activation_epoch=4,
        binding_generation=6,
        mandate_ref="growth-mandate:supervisor-dispatcher",
        mandate_version=8,
        mandate_content_hash="a" * 64,
        subject_ref="portfolio-snapshot:supervisor-dispatcher",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:supervisor-dispatcher:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _supervisor_input() -> LiveResearchSupervisorInputV1:
    child = _team_run()
    workflow_id = live_research_supervisor_workflow_id_v1(
        team_id=child.team_id,
        activation_epoch=child.activation_epoch,
    )
    return LiveResearchSupervisorInputV1(
        organization_id=child.organization_id,
        team_id=child.team_id,
        runtime_binding_id=child.runtime_binding_id,
        supervisor_workflow_id=workflow_id,
        activation_epoch=child.activation_epoch,
        binding_generation=child.binding_generation,
        mandate_ref=child.mandate_ref,
        mandate_version=child.mandate_version,
        mandate_content_hash=child.mandate_content_hash,
        initial_run_input=child,
    )


def _control(
    supervisor: LiveResearchSupervisorInputV1,
    *,
    revision: int,
) -> LiveResearchSupervisorControlCommandV1:
    return LiveResearchSupervisorControlCommandV1(
        command_id=f"runtime-command:supervisor:{revision}",
        organization_id=supervisor.organization_id,
        team_id=supervisor.team_id,
        runtime_binding_id=supervisor.runtime_binding_id,
        supervisor_workflow_id=supervisor.supervisor_workflow_id,
        activation_epoch=supervisor.activation_epoch,
        binding_generation=supervisor.binding_generation,
        domain_revision=revision,
    )


@pytest.mark.asyncio
async def test_dispatcher_starts_supervisor_on_the_independent_root_queue() -> None:
    client = _FakeClient()
    dispatcher = LiveResearchSupervisorDispatcherV1(client)  # type: ignore[arg-type]
    run_input = _supervisor_input()

    handle = await dispatcher.start_supervisor(
        run_input.supervisor_workflow_id,
        run_input,
    )

    assert handle is client.handle
    assert client.start_calls == [
        (
            LiveResearchSupervisorWorkflowV1.run,
            run_input,
            {
                "id": run_input.supervisor_workflow_id,
                "task_queue": LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
                "task_timeout": timedelta(seconds=10),
                "id_reuse_policy": WorkflowIDReusePolicy.REJECT_DUPLICATE,
                "id_conflict_policy": WorkflowIDConflictPolicy.USE_EXISTING,
            },
        )
    ]


@pytest.mark.asyncio
async def test_dispatcher_routes_control_and_wake_to_the_stable_root_handle() -> None:
    client = _FakeClient()
    dispatcher = LiveResearchSupervisorDispatcherV1(client)  # type: ignore[arg-type]
    supervisor = _supervisor_input()
    pause = _control(supervisor, revision=1)
    next_run = _team_run("team-run:supervisor-dispatcher:next")
    wake = LiveResearchSupervisorWakeCommandV1(
        **_control(supervisor, revision=2).model_dump(exclude={"schema_version"}),
        wake_ref="team-event:supervisor-dispatcher:wake",
        run_input=next_run,
    )

    await dispatcher.pause(supervisor.supervisor_workflow_id, pause)
    await dispatcher.wake(supervisor.supervisor_workflow_id, wake)

    assert client.handle.signal_calls == [
        (LiveResearchSupervisorWorkflowV1.pause, pause),
        (LiveResearchSupervisorWorkflowV1.wake, wake),
    ]
    assert client.handle_calls == [
        (LiveResearchSupervisorWorkflowV1.run, supervisor.supervisor_workflow_id),
        (LiveResearchSupervisorWorkflowV1.run, supervisor.supervisor_workflow_id),
    ]


@pytest.mark.asyncio
async def test_dispatcher_rejects_legacy_or_team_queues_and_ids() -> None:
    with pytest.raises(ValueError, match="dedicated root queue"):
        LiveResearchSupervisorDispatcherV1(  # type: ignore[arg-type]
            _FakeClient(),
            task_queue="showra-growth-live-research-team-v2",
        )

    supervisor = _supervisor_input()
    dispatcher = LiveResearchSupervisorDispatcherV1(  # type: ignore[arg-type]
        _FakeClient()
    )
    with pytest.raises(ValueError, match="immutable LIVE research Supervisor input"):
        await dispatcher.start_supervisor("legacy-live-shadow-root", supervisor)
