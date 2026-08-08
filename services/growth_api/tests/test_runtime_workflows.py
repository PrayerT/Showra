from __future__ import annotations

import asyncio
import base64
import gzip
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from temporalio.client import (
    WorkflowContinuedAsNewError,
    WorkflowFailureError,
    WorkflowHistory,
)
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime import activities as runtime_activities
from growth_runtime.activities import runtime_probe_recovery_delay
from growth_runtime.contracts import (
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorCheckpointV1,
    SupervisorInputV1,
    SupervisorSnapshotV1,
    SupervisorStatus,
    TeamRunInputV1,
)
from growth_runtime.names import (
    MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
    PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    RUNTIME_PROBE_MODEL_ACTIVITY_V1,
    RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
    SUPERVISOR_STOP_SIGNAL_V1,
)
from growth_runtime.runtime import build_runtime_probe_worker, pydantic_ai_plugin
from growth_runtime.supervisor import CompanyGrowthSupervisorWorkflow
from growth_runtime.workflows import (
    RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY,
    CompanyGrowthTeamRunWorkflow,
)

TASK_QUEUE = "showra-growth-runtime-probe-tests-v1"
FIXTURE_DIR = Path(__file__).parent / "fixtures"
N_MINUS_ONE_FIXTURE = FIXTURE_DIR / "growth_runtime_team_run_v1.json.gz.b64"
RECOVERY_RETRY_FIXTURE = FIXTURE_DIR / "growth_runtime_recovery_retry_v1.json.gz.b64"
FAILURE_FIXTURE = FIXTURE_DIR / "growth_runtime_failure_v1.json.gz.b64"
SUPERVISOR_CONTINUATION_FIXTURES = tuple(
    FIXTURE_DIR / f"growth_runtime_supervisor_can_v1_run_{run_number}.json.gz.b64"
    for run_number in range(1, 4)
)
pytestmark = pytest.mark.asyncio


@pytest.fixture
def persistence_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, object]]:
    calls: list[tuple[str, object]] = []

    def mark_started(*, run_input: TeamRunInputV1) -> None:
        calls.append(("started", run_input))

    def persist_result(*, result: object) -> None:
        calls.append(("persisted", result))

    def finalize_terminal(*, terminal: object) -> str:
        calls.append(("terminal", terminal))
        return terminal.final_status

    services = SimpleNamespace(
        mark_runtime_probe_started=mark_started,
        persist_runtime_probe_result=persist_result,
        finalize_runtime_probe_terminal=finalize_terminal,
    )
    monkeypatch.setattr(runtime_activities, "_load_team_runtime_services", lambda: services)
    return calls


def _probe(number: int = 1, *, recovery_delay_seconds: int = 0) -> TeamRunInputV1:
    return TeamRunInputV1(
        organization_id="org-alpha",
        team_id="team-alpha",
        runtime_binding_id="binding-alpha-1",
        team_run_id=f"team-run-alpha-{number}",
        work_item_id=f"work-item-alpha-{number}",
        child_workflow_id=f"growth-team-run:alpha:{number}",
        activation_epoch=1,
        binding_generation=1,
        recovery_delay_seconds=recovery_delay_seconds,
    )


def _supervisor_input(*, continue_as_new_every: int = 100) -> SupervisorInputV1:
    return SupervisorInputV1(
        organization_id="org-alpha",
        team_id="team-alpha",
        runtime_binding_id="binding-alpha-1",
        activation_epoch=1,
        binding_generation=1,
        initial_probe=_probe(),
        continue_as_new_every=continue_as_new_every,
    )


def _control(command_id: str, domain_revision: int) -> RuntimeControlCommandV1:
    return RuntimeControlCommandV1(
        command_id=command_id,
        organization_id="org-alpha",
        team_id="team-alpha",
        runtime_binding_id="binding-alpha-1",
        activation_epoch=1,
        binding_generation=1,
        domain_revision=domain_revision,
    )


async def _wait_for_snapshot(
    handle: Any,
    predicate: Any,
    *,
    description: str,
) -> SupervisorSnapshotV1:
    for _ in range(500):
        snapshot = await handle.query(CompanyGrowthSupervisorWorkflow.snapshot)
        if predicate(snapshot):
            return snapshot
        await asyncio.sleep(0.01)
    raise TimeoutError(f"Supervisor did not reach {description}")


async def test_team_run_uses_temporal_durability_and_returns_zero_side_effect_artifact(
    persistence_calls: list[tuple[str, object]],
) -> None:
    probe = _probe()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthTeamRunWorkflow.run,
            probe,
            id="runtime-probe-direct-team-run-v1",
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "COMPLETED"
    assert result.artifact.status == "READY"
    assert result.artifact.business_provider_call_count == 0
    assert result.artifact.external_side_effect_count == 0
    assert result.usage.request_count == 1
    activity_names = [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]
    assert activity_names == [
        MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
        RUNTIME_PROBE_MODEL_ACTIVITY_V1,
        PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    ]
    assert [call_type for call_type, _ in persistence_calls] == ["started", "persisted"]
    assert persistence_calls[0][1] == probe
    assert persistence_calls[1][1] == result

    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_team_run_failure_persists_an_idempotent_terminal_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    def mark_started(*, run_input: TeamRunInputV1) -> None:
        calls.append(("started", run_input))
        raise RuntimeError("forced persistence failure")

    def persist_result(*, result: object) -> None:
        raise AssertionError(f"unexpected result persistence: {result}")

    def finalize_terminal(*, terminal: object) -> str:
        calls.append(("terminal", terminal))
        return terminal.final_status

    monkeypatch.setattr(
        runtime_activities,
        "_load_team_runtime_services",
        lambda: SimpleNamespace(
            mark_runtime_probe_started=mark_started,
            persist_runtime_probe_result=persist_result,
            finalize_runtime_probe_terminal=finalize_terminal,
        ),
    )
    probe = _probe(90)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthTeamRunWorkflow.run,
            probe,
            id="runtime-probe-failed-team-run-v1",
            task_queue=TASK_QUEUE,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    terminal_calls = [payload for call_type, payload in calls if call_type == "terminal"]
    assert len(terminal_calls) == 1
    terminal = terminal_calls[0]
    assert terminal.team_run_id == probe.team_run_id
    assert terminal.final_status == "FAILED"
    assert terminal.error_code == "TEMPORAL_CHILD_FAILED"
    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_recovery_delay_activity_heartbeats_during_async_wait() -> None:
    environment = ActivityEnvironment()
    heartbeats: list[tuple[float, dict[str, object]]] = []
    environment.on_heartbeat = lambda details: heartbeats.append((time.monotonic(), details))

    assert (
        await environment.run(
            runtime_probe_recovery_delay,
            _probe(92, recovery_delay_seconds=1),
        )
        == 0
    )

    assert len(heartbeats) >= 5
    assert all(heartbeat["team_run_id"] == "team-run-alpha-92" for _, heartbeat in heartbeats)
    remaining = [float(heartbeat["remaining_seconds"]) for _, heartbeat in heartbeats]
    assert remaining == sorted(remaining, reverse=True)
    assert remaining[-1] == 0
    intervals = [
        current[0] - previous[0]
        for previous, current in zip(heartbeats, heartbeats[1:], strict=False)
    ]
    assert intervals
    assert max(intervals) < 0.35


async def test_recovery_delay_activity_reports_temporal_retry_attempt() -> None:
    environment = ActivityEnvironment()
    environment.info = replace(
        environment.info,
        attempt=2,
        heartbeat_details=[
            {
                "team_run_id": "team-run-alpha-94",
                "remaining_seconds": 0,
            }
        ],
    )

    assert (
        await environment.run(
            runtime_probe_recovery_delay,
            _probe(94, recovery_delay_seconds=1),
        )
        == 1
    )


async def test_team_run_executes_heartbeat_recovery_delay_and_replays(
    persistence_calls: list[tuple[str, object]],
) -> None:
    probe = _probe(93, recovery_delay_seconds=1)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthTeamRunWorkflow.run,
            probe,
            id="runtime-probe-recovery-delay-team-run-v1",
            task_queue=TASK_QUEUE,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "COMPLETED"
    scheduled_activities = [
        event.activity_task_scheduled_event_attributes
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]
    activity_names = [attributes.activity_type.name for attributes in scheduled_activities]
    assert activity_names == [
        MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
        RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
        RUNTIME_PROBE_MODEL_ACTIVITY_V1,
        PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    ]
    recovery_attributes = scheduled_activities[1]
    assert recovery_attributes.heartbeat_timeout.ToTimedelta() == timedelta(seconds=1)
    assert recovery_attributes.start_to_close_timeout.ToTimedelta() == timedelta(seconds=35)
    assert recovery_attributes.schedule_to_close_timeout.ToTimedelta() == timedelta(seconds=120)
    assert recovery_attributes.retry_policy.maximum_attempts == 3
    assert RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY.maximum_attempts == 3
    assert [call_type for call_type, _ in persistence_calls] == ["started", "persisted"]
    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_fixed_team_run_history_remains_replay_compatible() -> None:
    """Replay a committed baseline rather than history made by this checkout."""

    history_json = gzip.decompress(
        base64.b64decode(N_MINUS_ONE_FIXTURE.read_text().strip())
    ).decode()
    history = WorkflowHistory.from_json(
        "showra-growth-n-minus-one-team-run-fixture-v1",
        history_json,
    )
    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_fixed_recovery_retry_history_remains_replay_compatible() -> None:
    """Keep a real Worker-kill Activity-attempt-2 history as an upgrade gate."""

    history_json = gzip.decompress(
        base64.b64decode(RECOVERY_RETRY_FIXTURE.read_text().strip())
    ).decode()
    history = WorkflowHistory.from_json(
        "showra-growth-recovery-retry-fixture-v1",
        history_json,
    )
    started_attempts = [
        event.activity_task_started_event_attributes.attempt
        for event in history.events
        if event.HasField("activity_task_started_event_attributes")
    ]
    assert 2 in started_attempts

    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_fixed_failure_history_remains_replay_compatible() -> None:
    """Keep a terminal failure history as an upgrade compatibility gate."""

    history_json = gzip.decompress(base64.b64decode(FAILURE_FIXTURE.read_text().strip())).decode()
    history = WorkflowHistory.from_json(
        "showra-growth-failure-fixture-v1",
        history_json,
    )
    assert any(event.HasField("activity_task_failed_event_attributes") for event in history.events)
    assert any(
        event.HasField("workflow_execution_failed_event_attributes") for event in history.events
    )

    replay = await Replayer(
        workflows=[CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_fixed_supervisor_continuation_chain_remains_replay_compatible() -> None:
    """Replay every Run from a real Signal/child/Continue-As-New chain."""

    histories = [
        WorkflowHistory.from_json(
            "showra-growth-supervisor-continuation-fixture-v1",
            gzip.decompress(base64.b64decode(path.read_text().strip())).decode(),
        )
        for path in SUPERVISOR_CONTINUATION_FIXTURES
    ]
    assert any(
        event.HasField("workflow_execution_signaled_event_attributes")
        for history in histories
        for event in history.events
    )
    assert any(
        event.HasField("start_child_workflow_execution_initiated_event_attributes")
        for history in histories
        for event in history.events
    )
    assert any(
        event.HasField("workflow_execution_continued_as_new_event_attributes")
        for history in histories
        for event in history.events
    )

    replayer = Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    )
    for history in histories:
        assert (await replayer.replay_workflow(history)).replay_failure is None


async def test_supervisor_pauses_resumes_wakes_and_stops_without_run_id_binding(
    persistence_calls: list[tuple[str, object]],
) -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            _supervisor_input(),
            id="runtime-probe-supervisor-control-v1",
            task_queue=TASK_QUEUE,
        )
        await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.completed_team_runs == 1,
            description="first bounded TeamRun",
        )

        pause = _control("pause-alpha-1", 2)
        await handle.signal(CompanyGrowthSupervisorWorkflow.pause, pause)
        paused = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.status == SupervisorStatus.PAUSED,
            description="paused",
        )
        await handle.signal(CompanyGrowthSupervisorWorkflow.pause, pause)
        duplicate = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.duplicate_command_count == 1,
            description="duplicate command accounting",
        )
        assert duplicate.completed_team_runs == paused.completed_team_runs == 1

        await handle.signal(
            CompanyGrowthSupervisorWorkflow.resume,
            _control("resume-alpha-1", 3),
        )
        await handle.signal(
            CompanyGrowthSupervisorWorkflow.wake,
            RuntimeWakeCommandV1(
                **_control("wake-alpha-2", 4).model_dump(exclude={"schema_version"}),
                probe=_probe(2),
            ),
        )
        completed = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.completed_team_runs == 2,
            description="second bounded TeamRun",
        )
        assert completed.last_team_run_id == "team-run-alpha-2"
        assert completed.active_child_workflow_id is None

        await handle.signal(
            CompanyGrowthSupervisorWorkflow.stop,
            _control("stop-alpha-1", 5),
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "STOPPED"
    assert result.completed_team_runs == 2
    assert result.last_artifact_status == "READY"
    assert [call_type for call_type, _ in persistence_calls] == [
        "started",
        "persisted",
        "started",
        "persisted",
    ]
    replay = await Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_supervisor_continue_as_new_keeps_compact_checkpoint_and_accepts_stop(
    persistence_calls: list[tuple[str, object]],
) -> None:
    workflow_id = "runtime-probe-supervisor-continue-v1"
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            _supervisor_input(continue_as_new_every=1),
            id=workflow_id,
            task_queue=TASK_QUEUE,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None

        try:
            await handle.result(follow_runs=False)
        except WorkflowContinuedAsNewError as continued:
            second_run_id = continued.new_execution_run_id
        else:
            raise AssertionError("Supervisor did not Continue-As-New")

        continued_snapshot = await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.continuation_count == 1,
            description="continued Supervisor execution",
        )
        assert continued_snapshot.completed_team_runs == 1
        assert continued_snapshot.workflow_run_id == second_run_id
        assert continued_snapshot.last_applied_revision == 1
        assert continued_snapshot.causal_ordering_enabled is True

        # The handle intentionally has no run ID and follows the execution chain.
        await handle.signal(
            CompanyGrowthSupervisorWorkflow.stop,
            _control("stop-after-can-1", 2),
        )
        result = await handle.result()
        first_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=first_run_id,
        ).fetch_history()
        second_history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=second_run_id,
        ).fetch_history()

    assert result.final_status == "STOPPED"
    assert result.continuation_count == 1
    assert result.completed_team_runs == 1
    assert [call_type for call_type, _ in persistence_calls] == ["started", "persisted"]
    replayer = Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    )
    assert (await replayer.replay_workflow(first_history)).replay_failure is None
    assert (await replayer.replay_workflow(second_history)).replay_failure is None


async def test_supervisor_accepts_stop_signal_before_initial_run_initialization(
    persistence_calls: list[tuple[str, object]],
) -> None:
    workflow_id = "runtime-probe-supervisor-pre-init-stop-v1"
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            _supervisor_input(),
            id=workflow_id,
            task_queue=TASK_QUEUE,
            start_signal=SUPERVISOR_STOP_SIGNAL_V1,
            start_signal_args=[_control("pre-init-stop-revision-2", 2)],
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "STOPPED"
    assert result.completed_team_runs == 0
    assert [call_type for call_type, _ in persistence_calls] == ["terminal"]
    terminal = persistence_calls[0][1]
    assert terminal.team_run_id == "team-run-alpha-1"
    assert terminal.error_code == "TEMPORAL_SUPERVISOR_STOPPED"
    replay = await Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_supervisor_restores_checkpoint_before_pre_init_stop_signal(
    persistence_calls: list[tuple[str, object]],
) -> None:
    continued_input = _supervisor_input().model_copy(
        update={
            "checkpoint": SupervisorCheckpointV1(
                continuation_count=1,
                completed_team_runs=1,
                initial_probe_consumed=True,
                last_team_run_id="team-run-alpha-1",
                last_artifact_status="READY",
                last_applied_revision=1,
            )
        }
    )
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            continued_input,
            id="runtime-probe-supervisor-continued-pre-init-stop-v1",
            task_queue=TASK_QUEUE,
            start_signal=SUPERVISOR_STOP_SIGNAL_V1,
            start_signal_args=[_control("continued-pre-init-stop-revision-2", 2)],
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "STOPPED"
    assert result.continuation_count == 1
    assert result.completed_team_runs == 1
    assert result.last_team_run_id == "team-run-alpha-1"
    assert persistence_calls == []
    replay = await Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_supervisor_rejects_a_late_lower_domain_revision(
    persistence_calls: list[tuple[str, object]],
) -> None:
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[pydantic_ai_plugin()]
        ) as environment,
        build_runtime_probe_worker(environment.client, task_queue=TASK_QUEUE),
    ):
        handle = await environment.client.start_workflow(
            CompanyGrowthSupervisorWorkflow.run,
            _supervisor_input(),
            id="runtime-probe-supervisor-causal-order-v1",
            task_queue=TASK_QUEUE,
        )
        await _wait_for_snapshot(
            handle,
            lambda snapshot: snapshot.completed_team_runs == 1,
            description="initial bounded TeamRun",
        )

        # Revision 3 wins even if revision 2 is delivered afterwards.
        await handle.signal(
            CompanyGrowthSupervisorWorkflow.resume,
            _control("resume-revision-3", 3),
        )
        await handle.signal(
            CompanyGrowthSupervisorWorkflow.pause,
            _control("late-pause-revision-2", 2),
        )
        ordered = await _wait_for_snapshot(
            handle,
            lambda snapshot: (
                snapshot.last_applied_revision == 3 and snapshot.rejected_command_count == 1
            ),
            description="causal command rejection",
        )
        assert ordered.status == SupervisorStatus.RUNNING
        assert ordered.causal_ordering_enabled is True

        await handle.signal(
            CompanyGrowthSupervisorWorkflow.stop,
            _control("stop-revision-4", 4),
        )
        await handle.result()
        history = await handle.fetch_history()

    assert [call_type for call_type, _ in persistence_calls] == ["started", "persisted"]
    replay = await Replayer(
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        plugins=[pydantic_ai_plugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
