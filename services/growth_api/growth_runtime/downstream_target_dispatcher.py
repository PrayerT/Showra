"""Idempotent Temporal dispatcher for one downstream-target evaluation.

Starts the Workflow only; never fetches pages, runs the match model, or writes
Growth ledger in the caller/Celery process.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from .downstream_target_contracts import (
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)
from .downstream_target_names import DOWNSTREAM_TARGET_TASK_QUEUE_V1
from .downstream_target_workflows import DownstreamTargetWorkflowV1


def downstream_target_workflow_id(run_input: DownstreamTargetRunInputV1) -> str:
    return f"downstream-target:{run_input.organization_id}:{run_input.candidate_observation_id}"


class DownstreamTargetDispatcherV1:
    """Start or follow the single Workflow ID frozen by the candidate scope."""

    def __init__(
        self,
        client: Client,
        *,
        task_queue: str = DOWNSTREAM_TARGET_TASK_QUEUE_V1,
    ) -> None:
        if task_queue != DOWNSTREAM_TARGET_TASK_QUEUE_V1:
            raise ValueError("downstream-target dispatcher requires its dedicated task queue")
        self._client = client
        self._task_queue = task_queue

    async def start_run(
        self,
        run_input: DownstreamTargetRunInputV1,
    ) -> WorkflowHandle[DownstreamTargetWorkflowV1, DownstreamTargetRunResultV1]:
        workflow_id = downstream_target_workflow_id(run_input)
        try:
            return await self._client.start_workflow(
                DownstreamTargetWorkflowV1.run,
                run_input,
                id=workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except WorkflowAlreadyStartedError:
            return self.handle(workflow_id)

    def handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[DownstreamTargetWorkflowV1, DownstreamTargetRunResultV1]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        return self._client.get_workflow_handle_for(
            DownstreamTargetWorkflowV1.run,
            workflow_id,
        )

    async def resolve_first_execution_run_id(
        self,
        handle: WorkflowHandle[DownstreamTargetWorkflowV1, DownstreamTargetRunResultV1],
        *,
        expected_workflow_id: str,
    ) -> str:
        """Recover the first Run ID while fencing the stable Workflow ID."""
        if getattr(handle, "id", None) != expected_workflow_id:
            raise RuntimeError("Temporal handle crossed the prepared downstream-target Workflow ID")
        direct_run_id = getattr(handle, "first_execution_run_id", None)
        if direct_run_id is not None and not isinstance(direct_run_id, str):
            raise RuntimeError("Temporal returned an invalid first execution Run ID")
        normalized_direct = (direct_run_id or "").strip()
        if normalized_direct and len(normalized_direct) <= 255:
            return normalized_direct

        description = await handle.describe()
        raw_description = getattr(description, "raw_description", None)
        workflow_info = getattr(raw_description, "workflow_execution_info", None)
        first_run_id = getattr(workflow_info, "first_run_id", None)
        fallback_run_id = getattr(description, "run_id", None)
        resolved = ((first_run_id or fallback_run_id) or "").strip()
        if not resolved or len(resolved) > 255:
            raise RuntimeError("Temporal description has no recoverable first execution Run ID")
        return resolved


__all__ = [
    "DownstreamTargetDispatcherV1",
    "downstream_target_workflow_id",
]
