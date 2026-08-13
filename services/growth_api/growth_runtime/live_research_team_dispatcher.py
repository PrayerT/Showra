"""Typed client launcher for the bounded nine-role LIVE research TeamRun.

This module is deliberately client-side only.  It does not build a TeamRun,
load ORM state, construct a hypothesis/query, or call a research Provider.
The future production application port must prepare the immutable
``LiveResearchTeamRunInputV1`` before this dispatcher is invoked.

The v1 workflow ID is distinct from the legacy LIVE Shadow supervisor and
production-search identifiers, so adding this lane cannot reinterpret an
existing Temporal history.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from .live_research_supervisor_contracts import (
    LiveResearchSupervisorControlCommandV1,
    LiveResearchSupervisorInputV1,
    LiveResearchSupervisorResultV1,
    LiveResearchSupervisorSnapshotV1,
    LiveResearchSupervisorWakeCommandV1,
)
from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    live_research_supervisor_workflow_id_v1,
)
from .live_research_supervisor_workflows import LiveResearchSupervisorWorkflowV1
from .live_research_team_contracts import (
    LiveResearchTeamRunInputV1,
    LiveResearchTeamRunResultV1,
)
from .live_research_team_names import LIVE_RESEARCH_TEAM_TASK_QUEUE_V1
from .live_research_team_workflows import LiveResearchTeamRunWorkflowV1


def live_research_team_workflow_id_v1(
    *,
    team_id: str,
    activation_epoch: int,
    team_run_id: str,
) -> str:
    """Derive a new-history workflow ID from the immutable runtime fence."""

    normalized_team_id = team_id.strip()
    normalized_team_run_id = team_run_id.strip()
    if not normalized_team_id or not normalized_team_run_id or activation_epoch < 1:
        raise ValueError("LIVE research TeamRun workflow lineage is invalid")
    return (
        "showra-growth-live-research-team:"
        f"{normalized_team_id}:epoch-{activation_epoch}:"
        f"team-run-{normalized_team_run_id}:v1"
    )


class LiveResearchTeamDispatcherV1:
    """Start or follow one prepared bounded LIVE research TeamRun."""

    def __init__(
        self,
        client: Client,
        *,
        task_queue: str = LIVE_RESEARCH_TEAM_TASK_QUEUE_V1,
    ) -> None:
        if task_queue != LIVE_RESEARCH_TEAM_TASK_QUEUE_V1:
            raise ValueError("LIVE research TeamRun dispatcher requires its dedicated task queue")
        self._client = client
        self._task_queue = task_queue

    async def start_run(
        self,
        workflow_id: str,
        run_input: LiveResearchTeamRunInputV1,
    ) -> WorkflowHandle[LiveResearchTeamRunWorkflowV1, LiveResearchTeamRunResultV1]:
        expected_workflow_id = live_research_team_workflow_id_v1(
            team_id=run_input.team_id,
            activation_epoch=run_input.activation_epoch,
            team_run_id=run_input.team_run_id,
        )
        if workflow_id != expected_workflow_id:
            raise ValueError("workflow_id must match the immutable LIVE research TeamRun input")
        return await self._client.start_workflow(
            LiveResearchTeamRunWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=self._task_queue,
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )

    def handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[LiveResearchTeamRunWorkflowV1, LiveResearchTeamRunResultV1]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        return self._client.get_workflow_handle_for(
            LiveResearchTeamRunWorkflowV1.run,
            workflow_id,
        )

    async def result(self, workflow_id: str) -> LiveResearchTeamRunResultV1:
        return await self.handle(workflow_id).result()


class LiveResearchSupervisorDispatcherV1:
    """Launch and control the new long-lived LIVE research root history."""

    def __init__(
        self,
        client: Client,
        *,
        task_queue: str = LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    ) -> None:
        if task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1:
            raise ValueError(
                "LIVE research Supervisor dispatcher requires its dedicated root queue"
            )
        self._client = client
        self._task_queue = task_queue

    async def start_supervisor(
        self,
        workflow_id: str,
        run_input: LiveResearchSupervisorInputV1,
    ) -> WorkflowHandle[
        LiveResearchSupervisorWorkflowV1,
        LiveResearchSupervisorResultV1,
    ]:
        self._assert_start_fence(workflow_id, run_input)
        return await self._client.start_workflow(
            LiveResearchSupervisorWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=self._task_queue,
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )

    def supervisor_handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[
        LiveResearchSupervisorWorkflowV1,
        LiveResearchSupervisorResultV1,
    ]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        return self._client.get_workflow_handle_for(
            LiveResearchSupervisorWorkflowV1.run,
            workflow_id,
        )

    async def pause(
        self,
        workflow_id: str,
        command: LiveResearchSupervisorControlCommandV1,
    ) -> None:
        self._assert_command_fence(workflow_id, command)
        await self.supervisor_handle(workflow_id).signal(
            LiveResearchSupervisorWorkflowV1.pause,
            command,
        )

    async def resume(
        self,
        workflow_id: str,
        command: LiveResearchSupervisorControlCommandV1,
    ) -> None:
        self._assert_command_fence(workflow_id, command)
        await self.supervisor_handle(workflow_id).signal(
            LiveResearchSupervisorWorkflowV1.resume,
            command,
        )

    async def stop(
        self,
        workflow_id: str,
        command: LiveResearchSupervisorControlCommandV1,
    ) -> None:
        self._assert_command_fence(workflow_id, command)
        await self.supervisor_handle(workflow_id).signal(
            LiveResearchSupervisorWorkflowV1.stop,
            command,
        )

    async def wake(
        self,
        workflow_id: str,
        command: LiveResearchSupervisorWakeCommandV1,
    ) -> None:
        self._assert_command_fence(workflow_id, command)
        await self.supervisor_handle(workflow_id).signal(
            LiveResearchSupervisorWorkflowV1.wake,
            command,
        )

    async def snapshot(
        self,
        workflow_id: str,
    ) -> LiveResearchSupervisorSnapshotV1:
        return await self.supervisor_handle(workflow_id).query(
            LiveResearchSupervisorWorkflowV1.snapshot
        )

    async def supervisor_result(
        self,
        workflow_id: str,
    ) -> LiveResearchSupervisorResultV1:
        return await self.supervisor_handle(workflow_id).result()

    @staticmethod
    def _assert_start_fence(
        workflow_id: str,
        run_input: LiveResearchSupervisorInputV1,
    ) -> None:
        expected = live_research_supervisor_workflow_id_v1(
            team_id=run_input.team_id,
            activation_epoch=run_input.activation_epoch,
        )
        if workflow_id != expected or workflow_id != run_input.supervisor_workflow_id:
            raise ValueError("workflow_id must match the immutable LIVE research Supervisor input")

    @staticmethod
    def _assert_command_fence(
        workflow_id: str,
        command: LiveResearchSupervisorControlCommandV1,
    ) -> None:
        expected = live_research_supervisor_workflow_id_v1(
            team_id=command.team_id,
            activation_epoch=command.activation_epoch,
        )
        if workflow_id != expected or workflow_id != command.supervisor_workflow_id:
            raise ValueError(
                "workflow_id must match the immutable LIVE research Supervisor command"
            )


__all__ = [
    "LiveResearchSupervisorDispatcherV1",
    "LiveResearchTeamDispatcherV1",
    "live_research_supervisor_workflow_id_v1",
    "live_research_team_workflow_id_v1",
]
