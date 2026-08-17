from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.downstream_target_activities import (
    InMemoryDownstreamTargetRuntimePortV1,
)
from growth_runtime.downstream_target_contracts import DownstreamTargetRunInputV1
from growth_runtime.downstream_target_names import (
    DOWNSTREAM_TARGET_TASK_QUEUE_V1,
)
from growth_runtime.downstream_target_runtime import (
    build_downstream_target_worker_v1,
)
from growth_runtime.downstream_target_workflows import DownstreamTargetWorkflowV1

_WORKFLOW_ID = "downstream-target-workflow:test"


def _run_input() -> DownstreamTargetRunInputV1:
    return DownstreamTargetRunInputV1(
        organization_id="organization:downstream-tests",
        candidate_observation_id="candidate:downstream-tests",
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        page_text="主营产品：液压泵",
        verdict="DOWNSTREAM",
        rationale="齿轮泵是粉末冶金件的典型下游应用。",
        model="qwen-plus",
        prompt_version="downstream-match.v1",
        produced_at=datetime(2026, 8, 17, tzinfo=UTC),
    )


async def _run_once(run_input, port):
    plugin = PydanticAIPlugin()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        (
            build_downstream_target_worker_v1(
                environment.client,
                port=port,
                build_id="downstream-target-tests-v1",
            )
        ),
    ):
        handle = await environment.client.start_workflow(
            DownstreamTargetWorkflowV1.run,
            run_input,
            id=_WORKFLOW_ID,
            task_queue=DOWNSTREAM_TARGET_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


@pytest.mark.asyncio
async def test_workflow_evaluates_zero_send_and_replays() -> None:
    port = InMemoryDownstreamTargetRuntimePortV1()
    result, history = await _run_once(_run_input(), port)

    assert result.decision == "QUALIFIED"
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0
    assert len(port.calls) == 1

    replay = await Replayer(
        workflows=[DownstreamTargetWorkflowV1],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
