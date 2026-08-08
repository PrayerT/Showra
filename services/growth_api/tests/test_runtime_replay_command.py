from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError
from google.protobuf.duration_pb2 import Duration
from temporalio.service import RPCError, RPCStatusCode

from growth_runtime.management.commands import replay_growth_runtime_history as replay_command


def _execution(workflow_id: str, run_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=workflow_id, run_id=run_id)


def _async_values(values):
    async def iterate():
        if isinstance(values, BaseException):
            raise values
        for value in values:
            yield value

    return iterate()


class _FakeWorkflowService:
    def __init__(self, retention: timedelta) -> None:
        self.retention = retention
        self.calls = []

    async def describe_namespace(self, request, *, retry, timeout):
        self.calls.append((request, retry, timeout))
        duration = Duration()
        duration.FromTimedelta(self.retention)
        return SimpleNamespace(config=SimpleNamespace(workflow_execution_retention_ttl=duration))


class _FakeHistoryHandle:
    def __init__(self, history, calls) -> None:
        self.history = history
        self.calls = calls

    async def fetch_history(self, *, rpc_timeout):
        self.calls.append(rpc_timeout)
        return self.history


class _FailingHistoryHandle:
    def __init__(self, results, calls) -> None:
        self.results = results
        self.calls = calls

    async def fetch_history(self, *, rpc_timeout):
        self.calls.append(rpc_timeout)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class _FakeReplayClient:
    def __init__(self, visibility_results) -> None:
        self.visibility_results = list(visibility_results)
        self.visibility_calls = []
        self.history_calls = []
        self.history_timeouts = []

    def list_workflows(self, query, *, rpc_timeout):
        self.visibility_calls.append((query, rpc_timeout))
        return _async_values(self.visibility_results.pop(0))

    def get_workflow_handle(self, workflow_id, *, run_id):
        self.history_calls.append((workflow_id, run_id))
        return _FakeHistoryHandle(
            history=f"history:{workflow_id}:{run_id}",
            calls=self.history_timeouts,
        )


@pytest.mark.asyncio
async def test_namespace_retention_defaults_to_each_temporal_namespace(monkeypatch):
    clients = {
        "growth-one": SimpleNamespace(workflow_service=_FakeWorkflowService(timedelta(hours=36))),
        "growth-two": SimpleNamespace(workflow_service=_FakeWorkflowService(timedelta(days=5))),
    }
    connections = []

    async def fake_connect(runtime_settings):
        connections.append(runtime_settings)
        return clients[runtime_settings.namespace]

    monkeypatch.setattr(replay_command, "connect_runtime_client", fake_connect)
    bindings = (
        SimpleNamespace(temporal_namespace="growth-one", task_queue="queue-one"),
        SimpleNamespace(temporal_namespace="growth-one", task_queue="queue-other"),
        SimpleNamespace(temporal_namespace="growth-two", task_queue="queue-two"),
    )

    retentions = await replay_command.Command._resolve_namespace_retentions(
        bindings,
        override_hours=None,
    )

    assert retentions == {
        "growth-one": timedelta(hours=36),
        "growth-two": timedelta(days=5),
    }
    assert [(item.namespace, item.task_queue) for item in connections] == [
        ("growth-one", "queue-one"),
        ("growth-two", "queue-two"),
    ]
    for namespace, client in clients.items():
        [(request, retry, timeout)] = client.workflow_service.calls
        assert request.namespace == namespace
        assert retry is True
        assert timeout == replay_command.TEMPORAL_RPC_TIMEOUT


@pytest.mark.asyncio
async def test_explicit_retention_override_does_not_query_temporal(monkeypatch):
    async def unexpected_connect(_runtime_settings):
        raise AssertionError("Temporal must not be queried for an explicit override")

    monkeypatch.setattr(replay_command, "connect_runtime_client", unexpected_connect)
    bindings = (
        SimpleNamespace(temporal_namespace="growth-one", task_queue="queue-one"),
        SimpleNamespace(temporal_namespace="growth-two", task_queue="queue-two"),
    )

    retentions = await replay_command.Command._resolve_namespace_retentions(
        bindings,
        override_hours=12,
    )

    assert retentions == {
        "growth-one": timedelta(hours=12),
        "growth-two": timedelta(hours=12),
    }


@pytest.mark.asyncio
async def test_replay_waits_for_stable_visibility_and_replays_continue_as_new_chain(
    monkeypatch,
):
    first_run = _execution("supervisor", "run-1")
    second_run = _execution("supervisor", "run-2")
    third_run = _execution("supervisor", "run-3")
    client = _FakeReplayClient(
        [
            [first_run],
            [first_run, second_run, third_run],
            [first_run, second_run, third_run],
            [first_run, second_run, third_run],
        ]
    )
    replayed_histories = []

    class FakeReplayer:
        def __init__(self, *, workflows, plugins):
            assert len(workflows) == 7
            assert replay_command.CompanyAutopilotRootWorkflowV1 in workflows
            assert replay_command.ProgramJourneyOfflineReplayTeamRunWorkflow in workflows
            assert replay_command.ProgramGrowthSupervisorWorkflowV2 in workflows
            assert plugins == ["plugin"]

        async def replay_workflow(self, history):
            replayed_histories.append(history)
            return SimpleNamespace(replay_failure=None)

    async def fake_connect(_runtime_settings):
        return client

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command, "connect_runtime_client", fake_connect)
    monkeypatch.setattr(replay_command, "Replayer", FakeReplayer)
    monkeypatch.setattr(replay_command, "pydantic_ai_plugin", lambda: "plugin")
    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)
    binding = SimpleNamespace(
        id="binding-1",
        temporal_namespace="growth-one",
        task_queue="queue-one",
    )

    replayed, optional_missing = await replay_command.Command._replay(
        (
            (
                binding,
                (
                    replay_command.ReplayTarget(
                        "supervisor",
                        required=True,
                        expected_run_id="run-3",
                    ),
                ),
            ),
        )
    )

    assert (replayed, optional_missing) == (3, 0)
    assert client.history_calls == [
        ("supervisor", "run-1"),
        ("supervisor", "run-2"),
        ("supervisor", "run-3"),
    ]
    assert replayed_histories == [
        "history:supervisor:run-1",
        "history:supervisor:run-2",
        "history:supervisor:run-3",
    ]
    assert len(client.visibility_calls) == replay_command.VISIBILITY_MAX_ATTEMPTS
    assert all(
        query == 'WorkflowId = "supervisor"' and timeout == replay_command.TEMPORAL_RPC_TIMEOUT
        for query, timeout in client.visibility_calls
    )
    assert client.history_timeouts == [replay_command.TEMPORAL_RPC_TIMEOUT] * 3


@pytest.mark.asyncio
async def test_visibility_rpc_retries_are_bounded_and_fail_closed(monkeypatch):
    failures = [
        RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")
        for _ in range(replay_command.VISIBILITY_MAX_ATTEMPTS)
    ]
    client = _FakeReplayClient(failures)

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)

    with pytest.raises(CommandError, match="visibility query failed after 4 attempts"):
        await replay_command.Command._list_workflow_execution_chain(
            client,
            workflow_id="supervisor",
        )

    assert len(client.visibility_calls) == replay_command.VISIBILITY_MAX_ATTEMPTS
    assert all(
        timeout == replay_command.TEMPORAL_RPC_TIMEOUT
        for _query, timeout in client.visibility_calls
    )


@pytest.mark.asyncio
async def test_replay_requires_the_receipted_latest_run_id(monkeypatch):
    visible_run = _execution("supervisor", "run-visible")
    client = _FakeReplayClient([[visible_run]] * replay_command.VISIBILITY_MAX_ATTEMPTS)

    async def fake_connect(_runtime_settings):
        return client

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command, "connect_runtime_client", fake_connect)
    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)
    binding = SimpleNamespace(
        id="binding-expected-run",
        temporal_namespace="growth-one",
        task_queue="queue-one",
    )

    with pytest.raises(CommandError, match="missing the receipted execution"):
        await replay_command.Command._replay(
            (
                (
                    binding,
                    (
                        replay_command.ReplayTarget(
                            "supervisor",
                            required=True,
                            expected_run_id="run-receipted",
                        ),
                    ),
                ),
            )
        )


@pytest.mark.asyncio
async def test_history_fetch_rpc_retries_are_bounded(monkeypatch):
    failures = [
        RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b""),
        RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b""),
        "persisted-history",
    ]
    history_timeouts = []
    client = SimpleNamespace(
        get_workflow_handle=lambda workflow_id, *, run_id: _FailingHistoryHandle(
            failures,
            history_timeouts,
        )
    )

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)

    history = await replay_command.Command._fetch_history(
        client,
        workflow_id="supervisor",
        run_id="run-1",
    )

    assert history == "persisted-history"
    assert history_timeouts == [replay_command.TEMPORAL_RPC_TIMEOUT] * 3


@pytest.mark.asyncio
async def test_history_fetch_rpc_fails_closed_after_bounded_retries(monkeypatch):
    failures = [
        RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")
        for _ in range(replay_command.HISTORY_FETCH_MAX_ATTEMPTS)
    ]
    history_timeouts = []
    client = SimpleNamespace(
        get_workflow_handle=lambda workflow_id, *, run_id: _FailingHistoryHandle(
            failures,
            history_timeouts,
        )
    )

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)

    with pytest.raises(CommandError, match="history fetch failed after 3 attempts"):
        await replay_command.Command._fetch_history(
            client,
            workflow_id="supervisor",
            run_id="run-1",
        )

    assert history_timeouts == [replay_command.TEMPORAL_RPC_TIMEOUT] * 3


def test_history_retention_cli_defaults_to_namespace_configuration():
    parser = replay_command.Command().create_parser(
        "manage.py",
        "replay_growth_runtime_history",
    )

    options = vars(parser.parse_args(["--latest"]))

    assert options["history_retention_hours"] is None
