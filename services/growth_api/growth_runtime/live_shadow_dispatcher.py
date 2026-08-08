"""Typed client-side dispatch for the dedicated LIVE Shadow Supervisor."""

from __future__ import annotations

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from .live_shadow_contracts import (
    LiveShadowControlCommandV1,
    LiveShadowSupervisorInputV1,
    LiveShadowSupervisorResultV1,
    LiveShadowSupervisorSnapshotV1,
)
from .live_shadow_names import LIVE_SHADOW_TASK_QUEUE_V1
from .live_shadow_workflows import LiveShadowSupervisorWorkflowV1


class LiveShadowDispatcherV1:
    def __init__(self, client: Client, *, task_queue: str = LIVE_SHADOW_TASK_QUEUE_V1) -> None:
        if task_queue != LIVE_SHADOW_TASK_QUEUE_V1:
            raise ValueError("LIVE Shadow dispatcher must use its dedicated task queue")
        self._client = client
        self._task_queue = task_queue

    async def start(
        self,
        run_input: LiveShadowSupervisorInputV1,
    ) -> WorkflowHandle[LiveShadowSupervisorInputV1, LiveShadowSupervisorResultV1]:
        return await self._client.start_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=run_input.supervisor_workflow_id,
            task_queue=self._task_queue,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )

    def handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[LiveShadowSupervisorInputV1, LiveShadowSupervisorResultV1]:
        return self._client.get_workflow_handle_for(
            LiveShadowSupervisorWorkflowV1.run,
            workflow_id,
        )

    async def snapshot(self, workflow_id: str) -> LiveShadowSupervisorSnapshotV1:
        return await self.handle(workflow_id).query(LiveShadowSupervisorWorkflowV1.snapshot)

    async def pause(self, workflow_id: str, command: LiveShadowControlCommandV1) -> None:
        await self.handle(workflow_id).signal(LiveShadowSupervisorWorkflowV1.pause, command)

    async def resume(self, workflow_id: str, command: LiveShadowControlCommandV1) -> None:
        await self.handle(workflow_id).signal(LiveShadowSupervisorWorkflowV1.resume, command)

    async def stop(self, workflow_id: str, command: LiveShadowControlCommandV1) -> None:
        await self.handle(workflow_id).signal(LiveShadowSupervisorWorkflowV1.stop, command)
