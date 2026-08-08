from types import SimpleNamespace

import pytest
from temporalio.client import WorkflowExecutionStatus

from growth_runtime.program_supervisor_execution import _wait_for_snapshot


class _TerminalFailure(RuntimeError):
    pass


class _FailedDispatcher:
    def __init__(self) -> None:
        self.result_calls = 0

    async def get_snapshot(self, workflow_id):
        return SimpleNamespace(completed_campaign_runs=0)

    async def get_status(self, workflow_id):
        return WorkflowExecutionStatus.FAILED

    async def get_result(self, workflow_id):
        self.result_calls += 1
        raise _TerminalFailure("original workflow failure")


@pytest.mark.asyncio
async def test_snapshot_wait_surfaces_terminal_workflow_failure_without_timeout() -> None:
    dispatcher = _FailedDispatcher()

    with pytest.raises(_TerminalFailure, match="original workflow failure"):
        await _wait_for_snapshot(
            dispatcher,
            workflow_id="program-supervisor:test:v2",
            predicate=lambda snapshot: snapshot.completed_campaign_runs >= 1,
            timeout_seconds=60,
        )

    assert dispatcher.result_calls == 1
