"""Temporal client boundary that follows the Program Supervisor execution chain."""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHandle
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from .program_supervisor import ProgramGrowthSupervisorWorkflowV2
from .program_supervisor_contracts import (
    ProgramSupervisorControlCommandV2,
    ProgramSupervisorInputV2,
    ProgramSupervisorResultV2,
    ProgramSupervisorSnapshotV2,
    ProgramSupervisorWakeCommandV2,
)


def program_supervisor_workflow_id_v2(
    *,
    team_id: str,
    activation_epoch: int,
    growth_program_id: str,
) -> str:
    """Derive a v2 ID without reusing the binding's v1 Supervisor history."""

    if not team_id.strip() or not growth_program_id.strip() or activation_epoch < 1:
        raise ValueError("Program Supervisor workflow lineage is invalid")
    return (
        f"showra-growth-program-supervisor:{team_id}:"
        f"epoch-{activation_epoch}:program-{growth_program_id}:v2"
    )


class ProgramSupervisorDispatcherV2:
    def __init__(self, client: Client, *, task_queue: str) -> None:
        if not task_queue.strip():
            raise ValueError("task_queue must not be empty")
        self._client = client
        self._task_queue = task_queue

    async def start_supervisor(
        self,
        workflow_id: str,
        run_input: ProgramSupervisorInputV2,
    ) -> WorkflowHandle[ProgramGrowthSupervisorWorkflowV2, ProgramSupervisorResultV2]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        if workflow_id != run_input.supervisor_workflow_id:
            raise ValueError("workflow_id must match the immutable Program Supervisor input")
        try:
            return await self._client.start_workflow(
                ProgramGrowthSupervisorWorkflowV2.run,
                run_input,
                id=workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            handle = self._handle(workflow_id)
            snapshot = await handle.query(ProgramGrowthSupervisorWorkflowV2.snapshot)
            if (
                snapshot.organization_id != run_input.organization_id
                or snapshot.team_id != run_input.team_id
                or snapshot.runtime_binding_id != run_input.runtime_binding_id
                or snapshot.supervisor_workflow_id != run_input.supervisor_workflow_id
                or snapshot.activation_epoch != run_input.activation_epoch
                or snapshot.binding_generation != run_input.binding_generation
                or snapshot.program_ref != run_input.program_ref
            ):
                raise RuntimeError(
                    "existing Program Supervisor failed the immutable runtime fence"
                ) from None
            return handle

    async def pause(
        self,
        workflow_id: str,
        command: ProgramSupervisorControlCommandV2,
    ) -> None:
        await self._handle(workflow_id).signal(ProgramGrowthSupervisorWorkflowV2.pause, command)

    async def resume(
        self,
        workflow_id: str,
        command: ProgramSupervisorControlCommandV2,
    ) -> None:
        await self._handle(workflow_id).signal(ProgramGrowthSupervisorWorkflowV2.resume, command)

    async def stop(
        self,
        workflow_id: str,
        command: ProgramSupervisorControlCommandV2,
    ) -> None:
        await self._handle(workflow_id).signal(ProgramGrowthSupervisorWorkflowV2.stop, command)

    async def wake(
        self,
        workflow_id: str,
        command: ProgramSupervisorWakeCommandV2,
    ) -> None:
        await self._handle(workflow_id).signal(ProgramGrowthSupervisorWorkflowV2.wake, command)

    async def get_snapshot(self, workflow_id: str) -> ProgramSupervisorSnapshotV2:
        return await self._handle(workflow_id).query(
            ProgramGrowthSupervisorWorkflowV2.snapshot,
            rpc_timeout=timedelta(seconds=2),
        )

    async def get_result(self, workflow_id: str) -> ProgramSupervisorResultV2:
        # Resolve the current Run by stable ID.  A handle returned by the
        # original start call may still be pinned to the pre-CAN result Run.
        return await self._handle(workflow_id).result()

    async def get_status(self, workflow_id: str) -> WorkflowExecutionStatus:
        return (await self._handle(workflow_id).describe()).status

    def _handle(self, workflow_id: str) -> WorkflowHandle:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        # Deliberately omit run_id. Signals/queries follow every Continue-As-New
        # Run in this stable execution chain.
        return self._client.get_workflow_handle_for(
            ProgramGrowthSupervisorWorkflowV2.run,
            workflow_id,
        )
