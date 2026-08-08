from __future__ import annotations

from typing import Any

import pytest
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.portfolio_activities import InMemoryOfflineReplayPortfolioPort
from growth_runtime.portfolio_contracts import (
    PORTFOLIO_AGENT_ORDER,
    PortfolioArtifactRefV1,
    PortfolioArtifactWriteV1,
    PortfolioSelectionDecision,
)
from growth_runtime.portfolio_names import (
    ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
    GROWTH_LEAD_MODEL_ACTIVITY_V1,
    MARKET_RESEARCHER_MODEL_ACTIVITY_V1,
    PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
    PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V1,
    RISK_REVIEWER_MODEL_ACTIVITY_V1,
)
from growth_runtime.portfolio_runtime import (
    build_portfolio_offline_replay_worker,
    portfolio_pydantic_ai_plugin,
)
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from tests.portfolio_runtime_fixtures import portfolio_run_input

TASK_QUEUE = "showra-growth-portfolio-offline-replay-tests-v1"
pytestmark = pytest.mark.asyncio


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run_once(
    *,
    workflow_id: str,
    port: InMemoryOfflineReplayPortfolioPort,
    run_input: Any,
) -> tuple[Any, Any]:
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[portfolio_pydantic_ai_plugin()]
        ) as environment,
        build_portfolio_offline_replay_worker(
            environment.client,
            task_queue=TASK_QUEUE,
            port=port,
        ),
    ):
        handle = await environment.client.start_workflow(
            PortfolioOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


async def test_four_agents_run_in_order_and_return_refs_without_applying_domain_state() -> None:
    port = InMemoryOfflineReplayPortfolioPort()
    result, history = await _run_once(
        workflow_id="portfolio-offline-success-v1",
        port=port,
        run_input=portfolio_run_input(),
    )

    assert result.decision.decision == PortfolioSelectionDecision.SELECT
    assert result.decision.selected_product_snapshot_ref == ("product-snapshot:pm-gear-001:v7")
    assert result.decision.selected_promotion_assessment_ref == (
        "promotion-assessment:pm-gear-001:v1"
    )
    assert result.decision.requires_application_service is True
    assert result.decision.domain_application_performed is False
    assert result.agent_execution_order == PORTFOLIO_AGENT_ORDER
    assert len(result.artifact_refs) == 4
    assert len(port.artifact_writes) == 4
    assert result.hypothesis_write_count == 0
    assert result.state_transition_count == 0
    assert result.budget_mutation_count == 0
    assert result.provider_call_count == 0
    assert result.external_side_effect_count == 0
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0
    assert [len(write.source_artifact_refs) for write in port.artifact_writes] == [0, 1, 2, 3]

    assert _scheduled_activity_names(history) == [
        ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
        PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V1,
        PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
        MARKET_RESEARCHER_MODEL_ACTIVITY_V1,
        PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
        RISK_REVIEWER_MODEL_ACTIVITY_V1,
        PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
        GROWTH_LEAD_MODEL_ACTIVITY_V1,
        PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
    ]
    assert any(event.HasField("timer_started_event_attributes") for event in history.events)
    assert any(event.HasField("timer_canceled_event_attributes") for event in history.events)

    replay = await Replayer(
        workflows=[PortfolioOfflineReplayTeamRunWorkflow],
        plugins=[portfolio_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_same_refs_seed_and_models_produce_identical_decision_and_hashes() -> None:
    first, first_history = await _run_once(
        workflow_id="portfolio-offline-determinism-a-v1",
        port=InMemoryOfflineReplayPortfolioPort(),
        run_input=portfolio_run_input(team_run_id="portfolio-team-run-deterministic-v1"),
    )
    second, second_history = await _run_once(
        workflow_id="portfolio-offline-determinism-b-v1",
        port=InMemoryOfflineReplayPortfolioPort(),
        run_input=portfolio_run_input(team_run_id="portfolio-team-run-deterministic-v1"),
    )

    assert first == second
    assert [artifact.content_hash for artifact in first.artifact_refs] == [
        artifact.content_hash for artifact in second.artifact_refs
    ]
    replayer = Replayer(
        workflows=[PortfolioOfflineReplayTeamRunWorkflow],
        plugins=[portfolio_pydantic_ai_plugin()],
    )
    assert (await replayer.replay_workflow(first_history)).replay_failure is None
    assert (await replayer.replay_workflow(second_history)).replay_failure is None


async def test_admission_block_fails_closed_before_any_agent_or_artifact() -> None:
    port = InMemoryOfflineReplayPortfolioPort(
        admitted=False,
        admission_reason_codes=("SCENARIO_HASH_NOT_ADMITTED",),
    )
    result, history = await _run_once(
        workflow_id="portfolio-offline-admission-block-v1",
        port=port,
        run_input=portfolio_run_input(),
    )

    assert result.decision.decision == PortfolioSelectionDecision.BLOCK
    assert result.decision.reason_codes == ("SCENARIO_HASH_NOT_ADMITTED",)
    assert result.agent_execution_order == ()
    assert result.artifact_refs == ()
    assert port.artifact_writes == []
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0
    assert _scheduled_activity_names(history) == [ADMIT_PORTFOLIO_RUN_ACTIVITY_V1]


async def test_risk_block_skips_growth_lead_and_never_applies_the_proposal() -> None:
    port = InMemoryOfflineReplayPortfolioPort()
    result, history = await _run_once(
        workflow_id="portfolio-offline-risk-block-v1",
        port=port,
        run_input=portfolio_run_input(policy_bundle_ref="policy-bundle-block-v1"),
    )

    assert result.decision.decision == PortfolioSelectionDecision.BLOCK
    assert result.decision.selected_proposal_artifact_ref is None
    assert result.decision.requires_application_service is False
    assert result.decision.domain_application_performed is False
    assert len(result.artifact_refs) == 3
    assert len(port.artifact_writes) == 3
    assert result.hypothesis_write_count == 0
    assert result.state_transition_count == 0
    assert result.budget_mutation_count == 0
    activity_names = _scheduled_activity_names(history)
    assert GROWTH_LEAD_MODEL_ACTIVITY_V1 not in activity_names
    assert activity_names[-1] == PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0


class _MismatchedReceiptPort(InMemoryOfflineReplayPortfolioPort):
    async def persist_artifact(
        self,
        artifact: PortfolioArtifactWriteV1,
    ) -> PortfolioArtifactRefV1:
        receipt = await super().persist_artifact(artifact)
        return receipt.model_copy(update={"content_hash": "9" * 64})


async def test_mismatched_persistence_receipt_fails_the_workflow_closed() -> None:
    port = _MismatchedReceiptPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[portfolio_pydantic_ai_plugin()]
        ) as environment,
        build_portfolio_offline_replay_worker(
            environment.client,
            task_queue=TASK_QUEUE,
            port=port,
        ),
    ):
        handle = await environment.client.start_workflow(
            PortfolioOfflineReplayTeamRunWorkflow.run,
            portfolio_run_input(team_run_id="portfolio-team-run-bad-receipt-v1"),
            id="portfolio-offline-bad-receipt-v1",
            task_queue=TASK_QUEUE,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert len(port.artifact_writes) == 1
    assert port.provider_call_count == 0
    assert port.external_side_effect_count == 0
    assert _scheduled_activity_names(history) == [
        ADMIT_PORTFOLIO_RUN_ACTIVITY_V1,
        PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V1,
        PERSIST_PORTFOLIO_ARTIFACT_ACTIVITY_V1,
    ]
    replay = await Replayer(
        workflows=[PortfolioOfflineReplayTeamRunWorkflow],
        plugins=[portfolio_pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
