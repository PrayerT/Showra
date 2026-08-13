"""Start-or-follow dispatcher for a prepared direct-review TeamRun."""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from .canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
)
from .canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewRunResultV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
)
from .canonical_direct_review_source_verifier_workflows import (
    CanonicalDirectReviewSourceVerifierWorkflowV1,
)


class CanonicalDirectReviewDispatcherV1:
    def __init__(
        self,
        client: Client,
        *,
        task_queue: str = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
    ) -> None:
        if task_queue != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1:
            raise ValueError("canonical direct-review dispatcher requires its dedicated queue")
        self._client = client
        self._task_queue = task_queue

    async def start_run(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> WorkflowHandle[
        CanonicalDirectReviewSourceVerifierWorkflowV1,
        CanonicalDirectReviewRunResultV1,
    ]:
        if not run_input.workflow_id.strip():
            raise ValueError("prepared direct-review Workflow ID is empty")
        try:
            return await self._client.start_workflow(
                CanonicalDirectReviewSourceVerifierWorkflowV1.run,
                run_input,
                id=run_input.workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except WorkflowAlreadyStartedError:
            return self.handle(run_input.workflow_id)

    def handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[
        CanonicalDirectReviewSourceVerifierWorkflowV1,
        CanonicalDirectReviewRunResultV1,
    ]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        return self._client.get_workflow_handle_for(
            CanonicalDirectReviewSourceVerifierWorkflowV1.run,
            workflow_id,
        )


__all__ = ["CanonicalDirectReviewDispatcherV1"]
