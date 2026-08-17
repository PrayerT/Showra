from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.testing import WorkflowEnvironment

from growth_runtime.downstream_target_activities import (
    InMemoryDownstreamTargetRuntimePortV1,
)
from growth_runtime.downstream_target_contracts import DownstreamTargetRunInputV1
from growth_runtime.downstream_target_dispatcher import (
    DownstreamTargetDispatcherV1,
    downstream_target_workflow_id,
)
from growth_runtime.downstream_target_runtime import (
    build_downstream_target_worker_v1,
)


def _run_input(
    candidate_observation_id: str = "candidate:downstream-dispatch",
) -> DownstreamTargetRunInputV1:
    return DownstreamTargetRunInputV1(
        organization_id="organization:downstream-dispatch-tests",
        candidate_observation_id=candidate_observation_id,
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


def test_workflow_id_is_deterministic_and_scoped() -> None:
    first = downstream_target_workflow_id(_run_input())
    second = downstream_target_workflow_id(_run_input())
    other = downstream_target_workflow_id(_run_input(candidate_observation_id="candidate:other"))

    assert first == second
    assert first != other
    assert (
        first
        == "downstream-target:organization:downstream-dispatch-tests:candidate:downstream-dispatch"
    )


@pytest.mark.asyncio
async def test_start_run_starts_and_follows_idempotently() -> None:
    port = InMemoryDownstreamTargetRuntimePortV1()

    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[PydanticAIPlugin()]) as environment,
        build_downstream_target_worker_v1(
            environment.client,
            port=port,
            build_id="downstream-target-dispatch-tests-v1",
        ),
    ):
        dispatcher = DownstreamTargetDispatcherV1(environment.client)
        run_input = _run_input()

        first_handle = await dispatcher.start_run(run_input)
        first_result = await first_handle.result()

        assert first_result.decision == "QUALIFIED"
        assert first_result.customer_side_effect_count == 0
        assert first_result.provider_send_count == 0
        assert len(port.calls) == 1

        # The workflow is already closed; a second start_run must follow, not restart.
        second_handle = await dispatcher.start_run(run_input)
        second_result = await second_handle.result()

        assert second_result.decision == "QUALIFIED"
        assert len(port.calls) == 1
