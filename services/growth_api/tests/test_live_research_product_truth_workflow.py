from __future__ import annotations

from typing import Any

import pytest
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.live_research_product_truth_activities import (
    InMemoryLiveResearchProductTruthPortV1,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthRunInputV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,
)
from growth_runtime.live_research_product_truth_runtime import (
    LIVE_RESEARCH_PRODUCT_TRUTH_RUNTIME_PROFILE_V1,
    build_live_research_product_truth_test_worker_v1,
)
from growth_runtime.live_research_product_truth_workflows import (
    LiveResearchProductTruthWorkflowV1,
)

pytestmark = pytest.mark.asyncio


def _input() -> LiveResearchProductTruthRunInputV1:
    return LiveResearchProductTruthRunInputV1(
        organization_id="organization:00000000-0000-4000-8000-000000000001",
        team_id="company-growth-team:00000000-0000-4000-8000-000000000002",
        runtime_binding_id="runtime-binding:00000000-0000-4000-8000-000000000003",
        requesting_team_run_ref="team-run:00000000-0000-4000-8000-000000000004",
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:00000000-0000-4000-8000-000000000005:v4",
        mandate_version=4,
        mandate_content_hash="a" * 64,
    )


def _receipt(
    run_input: LiveResearchProductTruthRunInputV1,
    *,
    ready: bool = True,
) -> LiveResearchProductTruthReceiptV1:
    status = "READY" if ready else "NOT_READY"
    counts = LiveResearchProductTruthStatusCountsV1(
        ready=int(ready),
        not_ready=int(not ready),
        review_required=0,
    )
    return LiveResearchProductTruthReceiptV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        requesting_team_run_ref=run_input.requesting_team_run_ref,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        effective_operator_ref="user:00000000-0000-4000-8000-000000000012",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref=("team-run:00000000-0000-4000-8000-000000000006"),
        portfolio_snapshot_ref=("portfolio-snapshot:00000000-0000-4000-8000-000000000007"),
        portfolio_snapshot_hash="sha256:" + ("b" * 64),
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=(
                    "product-promotion-assessment:00000000-0000-4000-8000-000000000008"
                ),
                content_hash="sha256:" + ("c" * 64),
                status=status,
            ),
        ),
        status_counts=counts,
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=counts.not_ready,
            review_required=0,
        ),
        ready_product_count=counts.ready,
        catalog_product_count=1,
        catalog_calls=LiveResearchCatalogCallCountsV1(
            fetch_portfolio_page=1,
            fetch_product_snapshot=1,
            fetch_product_evidence=0,
            fetch_product_event_page=2,
            total=4,
        ),
        portfolio_admitted=ready,
        reason_codes=(
            ("LIVE_PRODUCT_TRUTH_READY",) if ready else ("LIVE_PRODUCT_TRUTH_ZERO_READY",)
        ),
    )


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run(
    *,
    workflow_id: str,
    run_input: LiveResearchProductTruthRunInputV1,
    receipt: LiveResearchProductTruthReceiptV1,
) -> tuple[Any, Any, InMemoryLiveResearchProductTruthPortV1]:
    port = InMemoryLiveResearchProductTruthPortV1(receipt)
    async with (
        await WorkflowEnvironment.start_time_skipping() as environment,
        build_live_research_product_truth_test_worker_v1(
            environment.client,
            injected_port=port,
            build_id="live-product-truth-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchProductTruthWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history, port


async def test_time_skipping_history_replays_and_schedules_exactly_one_activity() -> None:
    run_input = _input()
    expected = _receipt(run_input)
    result, history, port = await _run(
        workflow_id="live-product-truth-ready-v1",
        run_input=run_input,
        receipt=expected,
    )

    assert result == expected
    assert result.portfolio_admitted is True
    assert result.ready_product_count == 1
    assert port.calls == [run_input]
    assert _scheduled_activity_names(history) == [
        MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1
    ]
    replay = await Replayer(workflows=[LiveResearchProductTruthWorkflowV1]).replay_workflow(history)
    assert replay.replay_failure is None


async def test_zero_ready_receipt_fails_closed_without_becoming_an_error_or_agent_call() -> None:
    run_input = _input().model_copy(
        update={"requesting_team_run_ref": "team-run:00000000-0000-4000-8000-000000000009"}
    )
    expected = _receipt(run_input, ready=False)
    result, history, _ = await _run(
        workflow_id="live-product-truth-zero-ready-v1",
        run_input=run_input,
        receipt=expected,
    )

    assert result.portfolio_admitted is False
    assert result.ready_product_count == 0
    assert result.reason_codes == ("LIVE_PRODUCT_TRUTH_ZERO_READY",)
    assert _scheduled_activity_names(history) == [
        MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1
    ]


async def test_activity_rejects_a_tampered_binding_receipt_as_non_retryable() -> None:
    run_input = _input().model_copy(
        update={"requesting_team_run_ref": "team-run:00000000-0000-4000-8000-000000000010"}
    )
    receipt = _receipt(run_input).model_copy(
        update={"runtime_binding_id": "runtime-binding:00000000-0000-4000-8000-000000000011"}
    )
    port = InMemoryLiveResearchProductTruthPortV1(receipt)
    async with (
        await WorkflowEnvironment.start_time_skipping() as environment,
        build_live_research_product_truth_test_worker_v1(
            environment.client,
            injected_port=port,
            build_id="live-product-truth-tamper-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchProductTruthWorkflowV1.run,
            run_input,
            id="live-product-truth-receipt-tampered-v1",
            task_queue=LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert len(port.calls) == 1
    assert _scheduled_activity_names(history) == [
        MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1
    ]


async def test_runtime_registry_has_only_catalog_read_capability() -> None:
    profile = LIVE_RESEARCH_PRODUCT_TRUTH_RUNTIME_PROFILE_V1
    assert profile.catalog_read_gateway_names == ("catalog_portfolio_http_v1",)
    assert profile.search_provider_names == ()
    assert profile.source_fetch_provider_names == ()
    assert profile.page_provider_names == ()
    assert profile.channel_provider_names == ()
    assert profile.send_provider_names == ()
    assert profile.customer_side_effects_enabled is False
