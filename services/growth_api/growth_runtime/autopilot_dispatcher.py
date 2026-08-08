"""Temporal client boundary for the company-level Autopilot root."""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from .autopilot_contracts import (
    AutopilotRootInputV1,
    AutopilotRootResultV1,
    AutopilotRootSnapshotV1,
    AutopilotWakeCommandV1,
)
from .autopilot_workflows import CompanyAutopilotRootWorkflowV1
from .contracts import RuntimeControlCommandV1


class AutopilotRuntimeDispatcherV1:
    """Start and control one stable Autopilot execution chain by Workflow ID."""

    def __init__(self, client: Client, *, task_queue: str) -> None:
        if not task_queue.strip():
            raise ValueError("task_queue must not be empty")
        self._client = client
        self._task_queue = task_queue

    async def start_root(
        self,
        workflow_id: str,
        run_input: AutopilotRootInputV1,
    ) -> WorkflowHandle[CompanyAutopilotRootWorkflowV1, AutopilotRootResultV1]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        try:
            return await self._client.start_workflow(
                CompanyAutopilotRootWorkflowV1.run,
                run_input,
                id=workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            handle = self._handle(workflow_id)
            snapshot = await handle.query(CompanyAutopilotRootWorkflowV1.snapshot)
            if not self._snapshot_matches_input(snapshot, run_input):
                raise RuntimeError(
                    "existing Autopilot root failed the immutable runtime fence"
                ) from None
            return handle

    async def pause(
        self,
        workflow_id: str,
        command: RuntimeControlCommandV1,
    ) -> None:
        await self._handle(workflow_id).signal(
            CompanyAutopilotRootWorkflowV1.pause,
            command,
        )

    async def resume(
        self,
        workflow_id: str,
        command: RuntimeControlCommandV1,
    ) -> None:
        await self._handle(workflow_id).signal(
            CompanyAutopilotRootWorkflowV1.resume,
            command,
        )

    async def stop(
        self,
        workflow_id: str,
        command: RuntimeControlCommandV1,
    ) -> None:
        await self._handle(workflow_id).signal(
            CompanyAutopilotRootWorkflowV1.stop,
            command,
        )

    async def wake(
        self,
        workflow_id: str,
        command: AutopilotWakeCommandV1,
    ) -> None:
        await self._handle(workflow_id).signal(
            CompanyAutopilotRootWorkflowV1.wake,
            command,
        )

    async def get_snapshot(self, workflow_id: str) -> AutopilotRootSnapshotV1:
        return await self._handle(workflow_id).query(
            CompanyAutopilotRootWorkflowV1.snapshot,
            rpc_timeout=timedelta(seconds=2),
        )

    def _handle(self, workflow_id: str) -> WorkflowHandle:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        # No run_id: signals and queries must follow every Continue-As-New run.
        return self._client.get_workflow_handle_for(
            CompanyAutopilotRootWorkflowV1.run,
            workflow_id,
        )

    @staticmethod
    def _snapshot_matches_input(
        snapshot: AutopilotRootSnapshotV1,
        run_input: AutopilotRootInputV1,
    ) -> bool:
        return (
            snapshot.organization_id == run_input.organization_id
            and snapshot.team_id == run_input.team_id
            and snapshot.runtime_binding_id == run_input.runtime_binding_id
            and snapshot.activation_epoch == run_input.activation_epoch
            and snapshot.binding_generation == run_input.binding_generation
            and snapshot.scenario_id == run_input.scenario_id
            and snapshot.scenario_version == run_input.scenario_version
            and snapshot.scenario_content_hash == run_input.scenario_content_hash
            and snapshot.mandate_ref == run_input.mandate_ref
            and snapshot.mandate_version == run_input.mandate_version
        )
