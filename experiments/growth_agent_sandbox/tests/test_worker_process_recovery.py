"""Hard-process recovery proof against Temporal's local SDK test server."""

from __future__ import annotations

import asyncio
import multiprocessing
from pathlib import Path
from typing import Any

from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio import activity
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from showra_growth_sandbox.activity_names import SIMULATE_DELIVERY_ACTIVITY
from showra_growth_sandbox.contracts import (
    DeliveryCommand,
    DeliveryReceipt,
    EventType,
    TeamEvent,
    TeamStatus,
)
from showra_growth_sandbox.fixtures import sintera_team_input
from showra_growth_sandbox.journal import SandboxJournal
from showra_growth_sandbox.runtime import build_worker, pydantic_ai_plugin
from showra_growth_sandbox.workflows import TEAM_TASK_QUEUE, CompanyGrowthTeamWorkflow


class _PostCommitBlockingJournal(SandboxJournal):
    """Commit one simulated delivery, then wait until the process is killed."""

    def __init__(self, database_path: str, committed_event: Any) -> None:
        self._committed_event = committed_event
        super().__init__(database_path)

    @activity.defn(name=SIMULATE_DELIVERY_ACTIVITY)
    async def simulate_delivery(self, command: DeliveryCommand) -> DeliveryReceipt:
        receipt = await asyncio.to_thread(self._simulate_delivery, command)
        self._committed_event.set()
        await asyncio.Event().wait()
        return receipt


async def _run_worker_process(
    target_host: str,
    namespace: str,
    database_path: str,
    ready_event: Any,
    stop_event: Any,
    committed_event: Any,
    block_after_delivery_commit: bool,
) -> None:
    client = await Client.connect(
        target_host,
        namespace=namespace,
        plugins=[PydanticAIPlugin()],
    )
    if block_after_delivery_commit:
        journal = _PostCommitBlockingJournal(database_path, committed_event)
        worker = Worker(
            client,
            task_queue=TEAM_TASK_QUEUE,
            max_cached_workflows=0,
            workflows=[CompanyGrowthTeamWorkflow],
            activities=[
                journal.persist_agent_artifact,
                journal.record_team_event,
                journal.simulate_delivery,
            ],
        )
    else:
        journal = SandboxJournal(database_path)
        worker = build_worker(client, journal)

    async with worker:
        ready_event.set()
        while not stop_event.is_set():
            await asyncio.sleep(0.05)


def _worker_process_main(
    target_host: str,
    namespace: str,
    database_path: str,
    ready_event: Any,
    stop_event: Any,
    committed_event: Any,
    block_after_delivery_commit: bool,
) -> None:
    asyncio.run(
        _run_worker_process(
            target_host,
            namespace,
            database_path,
            ready_event,
            stop_event,
            committed_event,
            block_after_delivery_commit,
        )
    )


async def _wait_for_process_event(
    process: multiprocessing.Process,
    event: Any,
    *,
    description: str,
    timeout_seconds: float = 15,
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        if event.is_set():
            return
        if not process.is_alive():
            raise AssertionError(
                f"worker process exited before {description}; exitcode={process.exitcode}"
            )
        await asyncio.sleep(0.05)
    raise TimeoutError(f"worker process did not reach {description}")


async def _join_process(process: multiprocessing.Process, timeout_seconds: float = 10) -> None:
    await asyncio.to_thread(process.join, timeout_seconds)
    if process.is_alive():
        process.kill()
        await asyncio.to_thread(process.join, timeout_seconds)


async def test_hard_killed_worker_recovers_post_commit_activity(tmp_path: Path) -> None:
    """A fresh process must replay and deduplicate an Activity killed after commit."""

    process_context = multiprocessing.get_context("spawn")
    database_path = tmp_path / "hard-worker-recovery.sqlite3"
    journal = SandboxJournal(database_path)

    first_ready = process_context.Event()
    first_stop = process_context.Event()
    delivery_committed = process_context.Event()
    second_ready = process_context.Event()
    second_stop = process_context.Event()
    unused_commit_event = process_context.Event()
    first_worker: multiprocessing.Process | None = None
    second_worker: multiprocessing.Process | None = None

    async with await WorkflowEnvironment.start_time_skipping(
        plugins=[pydantic_ai_plugin()]
    ) as environment:
        target_host = environment.client.service_client.config.target_host
        namespace = environment.client.namespace
        first_worker = process_context.Process(
            target=_worker_process_main,
            args=(
                target_host,
                namespace,
                str(database_path),
                first_ready,
                first_stop,
                delivery_committed,
                True,
            ),
        )
        first_worker.start()

        try:
            await _wait_for_process_event(
                first_worker,
                first_ready,
                description="worker readiness",
            )
            run_input = sintera_team_input(
                scenario_id="hard-worker-recovery-v1",
                followup_delay_seconds=365 * 24 * 60 * 60,
            )
            handle = await environment.client.start_workflow(
                CompanyGrowthTeamWorkflow.run,
                run_input,
                id="growth-team:org-sintera-sandbox:hard-worker-recovery-v1",
                task_queue=TEAM_TASK_QUEUE,
            )
            await _wait_for_process_event(
                first_worker,
                delivery_committed,
                description="post-commit Activity block",
            )
            assert journal.count_deliveries(run_input.organization_id) == 1

            first_pid = first_worker.pid
            first_worker.kill()
            await _join_process(first_worker)
            assert first_worker.exitcode not in (None, 0)

            inquiry = TeamEvent(
                event_id="evt-hard-worker-recovery",
                organization_id=run_input.organization_id,
                scenario_id=run_input.scenario_id,
                event_type=EventType.INQUIRY_SUBMITTED,
                account_id="acct-jiangsu-tool-001",
            )
            await handle.signal(CompanyGrowthTeamWorkflow.submit_event, inquiry)

            second_worker = process_context.Process(
                target=_worker_process_main,
                args=(
                    target_host,
                    namespace,
                    str(database_path),
                    second_ready,
                    second_stop,
                    unused_commit_event,
                    False,
                ),
            )
            second_worker.start()
            await _wait_for_process_event(
                second_worker,
                second_ready,
                description="replacement worker readiness",
            )

            result = await asyncio.wait_for(handle.result(), timeout=30)
            assert second_worker.pid != first_pid
            assert result.final_status == TeamStatus.HANDOFF
            assert result.accepted_event_ids == [inquiry.event_id]
            assert len(result.deliveries) == 1
            assert result.deliveries[0].deduplicated is True
            assert result.deliveries[0].external_side_effect_count == 0
            assert (
                journal.delivery_attempts(
                    run_input.organization_id,
                    result.deliveries[0].idempotency_key,
                )
                == 2
            )
            assert journal.count_deliveries(run_input.organization_id) == 1
            assert journal.count_events(run_input.organization_id) == 1
        finally:
            first_stop.set()
            second_stop.set()
            if first_worker is not None:
                await _join_process(first_worker)
            if second_worker is not None:
                await _join_process(second_worker)
