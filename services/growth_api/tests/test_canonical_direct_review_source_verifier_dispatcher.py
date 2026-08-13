from __future__ import annotations

from types import SimpleNamespace

import pytest
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from growth_runtime.canonical_direct_review_source_verifier_dispatcher import (
    CanonicalDirectReviewDispatcherV1,
)
from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
)


@pytest.mark.asyncio
async def test_dispatcher_starts_only_exact_prepared_workflow_id_and_queue() -> None:
    workflow_id = "canonical-direct-review-dispatcher-v1"
    run_input = SimpleNamespace(workflow_id=workflow_id)
    handle = SimpleNamespace(id=workflow_id)
    calls: list[tuple[object, object, dict[str, object]]] = []

    class Client:
        async def start_workflow(self, workflow, value, **kwargs):
            calls.append((workflow, value, kwargs))
            return handle

    dispatcher = CanonicalDirectReviewDispatcherV1(Client())  # type: ignore[arg-type]
    result = await dispatcher.start_run(run_input)  # type: ignore[arg-type]

    assert result is handle
    assert len(calls) == 1
    assert calls[0][1] == run_input
    assert calls[0][2]["id"] == workflow_id
    assert calls[0][2]["task_queue"] == CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1
    assert calls[0][2]["id_reuse_policy"] is WorkflowIDReusePolicy.REJECT_DUPLICATE
    assert calls[0][2]["id_conflict_policy"] is WorkflowIDConflictPolicy.USE_EXISTING


def test_dispatcher_rejects_non_dedicated_queue() -> None:
    with pytest.raises(ValueError, match="dedicated queue"):
        CanonicalDirectReviewDispatcherV1(  # type: ignore[arg-type]
            object(),
            task_queue="general-live-worker",
        )
