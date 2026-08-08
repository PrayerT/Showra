"""Thin dispatcher that always follows the Workflow execution chain."""

from datetime import timedelta

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from .contracts import (
    RuntimeCancelCommandV1,
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorInputV1,
    SupervisorResultV1,
    SupervisorSnapshotV1,
)
from .supervisor import CompanyGrowthSupervisorWorkflow


class TemporalRuntimeDispatcher:
    def __init__(self, client: Client, *, task_queue: str) -> None:
        if not task_queue.strip():
            raise ValueError("task_queue must not be empty")
        self._client = client
        self._task_queue = task_queue

    async def start_supervisor(
        self,
        workflow_id: str,
        run_input: SupervisorInputV1,
    ) -> WorkflowHandle[CompanyGrowthSupervisorWorkflow, SupervisorResultV1]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        try:
            return await self._client.start_workflow(
                CompanyGrowthSupervisorWorkflow.run,
                run_input,
                id=workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            # The PostgreSQL outbox can retry after Temporal accepted the start but
            # before the delivery receipt committed. Following the execution chain
            # by Workflow ID makes that retry safe across Continue-As-New as well.
            handle = self._handle(workflow_id)
            snapshot = await handle.query(CompanyGrowthSupervisorWorkflow.snapshot)
            if (
                snapshot.organization_id != run_input.organization_id
                or snapshot.team_id != run_input.team_id
                or snapshot.runtime_binding_id != run_input.runtime_binding_id
                or snapshot.activation_epoch != run_input.activation_epoch
                or snapshot.binding_generation != run_input.binding_generation
            ):
                raise RuntimeError("existing Growth Supervisor failed the runtime fence") from None
            return handle

    async def pause(self, workflow_id: str, command: RuntimeControlCommandV1) -> None:
        await self._handle(workflow_id).signal(CompanyGrowthSupervisorWorkflow.pause, command)

    async def resume(self, workflow_id: str, command: RuntimeControlCommandV1) -> None:
        await self._handle(workflow_id).signal(CompanyGrowthSupervisorWorkflow.resume, command)

    async def stop(self, workflow_id: str, command: RuntimeControlCommandV1) -> None:
        await self._handle(workflow_id).signal(CompanyGrowthSupervisorWorkflow.stop, command)

    async def wake(self, workflow_id: str, command: RuntimeWakeCommandV1) -> None:
        await self._handle(workflow_id).signal(CompanyGrowthSupervisorWorkflow.wake, command)

    async def get_snapshot(self, workflow_id: str) -> SupervisorSnapshotV1:
        return await self._handle(workflow_id).query(CompanyGrowthSupervisorWorkflow.snapshot)

    async def cancel_team_run(
        self,
        workflow_id: str,
        command: RuntimeCancelCommandV1,
    ) -> None:
        await self._handle(workflow_id).signal(
            CompanyGrowthSupervisorWorkflow.cancel_team_run,
            command,
        )

    def _handle(self, workflow_id: str) -> WorkflowHandle:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        # Deliberately omit run_id so Signals and Queries follow Continue-As-New.
        return self._client.get_workflow_handle(workflow_id)
