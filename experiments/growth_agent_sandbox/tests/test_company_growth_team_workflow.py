"""End-to-end safety checks for the production-equivalent dry-run workflow."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from temporalio.testing import WorkflowEnvironment

from showra_growth_sandbox.contracts import (
    DeliveryKind,
    TeamRunResult,
    TeamStatus,
)
from showra_growth_sandbox.fixtures import sintera_team_input
from showra_growth_sandbox.journal import SandboxJournal
from showra_growth_sandbox.runtime import build_worker, pydantic_ai_plugin
from showra_growth_sandbox.workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


async def _run_to_followup(
    journal_path: Path,
    *,
    scenario_id: str,
    duplicate_initial_delivery_attempt: bool = False,
    fail_initial_delivery_after_commit_once: bool = False,
) -> tuple[TeamRunResult, SandboxJournal, timedelta]:
    journal = SandboxJournal(journal_path)
    run_input = sintera_team_input(
        scenario_id=scenario_id,
        followup_delay_seconds=72 * 60 * 60,
        duplicate_initial_delivery_attempt=duplicate_initial_delivery_attempt,
        fail_initial_delivery_after_commit_once=fail_initial_delivery_after_commit_once,
    )

    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[pydantic_ai_plugin()]
    ) as environment:
        virtual_started_at = await environment.get_current_time()
        async with build_worker(environment.client, journal):
            result = await environment.client.execute_workflow(
                CompanyGrowthTeamWorkflow.run,
                run_input,
                id=f"growth-team:{run_input.organization_id}:{scenario_id}",
                task_queue=TEAM_TASK_QUEUE,
            )
        virtual_finished_at = await environment.get_current_time()

    return result, journal, virtual_finished_at - virtual_started_at


def _deliveries_of_kind(
    result: TeamRunResult,
    delivery_kind: DeliveryKind,
) -> list:
    return [receipt for receipt in result.deliveries if receipt.delivery_kind is delivery_kind]


def _persisted_deliveries_of_kind(
    journal: SandboxJournal,
    delivery_kind: DeliveryKind,
) -> list[dict[str, object]]:
    return [
        delivery
        for delivery in journal.export_summary()["deliveries"]
        if delivery["delivery_kind"] == delivery_kind.value
    ]


async def test_72_hour_timeout_sends_exactly_one_followup(tmp_path: Path) -> None:
    result, journal, elapsed = await _run_to_followup(
        tmp_path / "followup.sqlite3",
        scenario_id="followup-after-72-hours-v1",
    )

    assert elapsed >= timedelta(hours=72)
    assert result.final_status is TeamStatus.FOLLOWED_UP
    assert len(_deliveries_of_kind(result, DeliveryKind.INITIAL)) == 1
    assert len(_deliveries_of_kind(result, DeliveryKind.FOLLOWUP)) == 1
    assert len(_persisted_deliveries_of_kind(journal, DeliveryKind.FOLLOWUP)) == 1
    assert journal.count_deliveries(result.organization_id) == 2
    assert all(receipt.external_side_effect_count == 0 for receipt in result.deliveries)


async def test_post_commit_failure_retries_without_duplicate_delivery(tmp_path: Path) -> None:
    result, journal, _ = await _run_to_followup(
        tmp_path / "post-commit-retry.sqlite3",
        scenario_id="post-commit-retry-v1",
        fail_initial_delivery_after_commit_once=True,
    )

    initial = _deliveries_of_kind(result, DeliveryKind.INITIAL)
    assert len(initial) == 1
    assert initial[0].deduplicated is True
    assert (
        journal.delivery_attempts(
            result.organization_id,
            initial[0].idempotency_key,
        )
        == 2
    )

    persisted_initial = _persisted_deliveries_of_kind(journal, DeliveryKind.INITIAL)
    assert len(persisted_initial) == 1
    assert persisted_initial[0]["delivery_id"] == initial[0].delivery_id
    assert journal.count_deliveries(result.organization_id) == 2


async def test_duplicate_initial_send_does_not_create_another_record(tmp_path: Path) -> None:
    result, journal, _ = await _run_to_followup(
        tmp_path / "duplicate-send.sqlite3",
        scenario_id="duplicate-initial-send-v1",
        duplicate_initial_delivery_attempt=True,
    )

    initial = _deliveries_of_kind(result, DeliveryKind.INITIAL)
    assert len(initial) == 1
    assert initial[0].deduplicated is False
    assert (
        journal.delivery_attempts(
            result.organization_id,
            initial[0].idempotency_key,
        )
        == 2
    )
    assert len(_persisted_deliveries_of_kind(journal, DeliveryKind.INITIAL)) == 1
    assert journal.count_deliveries(result.organization_id) == 2
