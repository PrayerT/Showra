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
            assert len(workflows) == 13
            assert replay_command.CompanyAutopilotRootWorkflowV1 in workflows
            assert replay_command.ProgramJourneyOfflineReplayTeamRunWorkflow in workflows
            assert replay_command.ProgramGrowthSupervisorWorkflowV2 in workflows
            assert replay_command.LiveResearchSupervisorWorkflowV1 in workflows
            assert replay_command.LiveResearchProductTruthWorkflowV1 in workflows
            assert replay_command.LiveResearchTeamRunReplayCompatibilityWorkflowV2 in workflows
            assert replay_command.LiveResearchDiscoveryRoundWorkflowV2 in workflows
            assert replay_command.SourceVerifierLiveTeamRunWorkflowV3 in workflows
            assert replay_command.LivePageContentWorkflowV1 in workflows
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


def test_product_truth_replay_target_uses_root_command_not_legacy_ledger_id():
    binding = SimpleNamespace(
        id="95be6e5e-571c-40ec-a4c5-754b157fc00b",
        organization_id="c9a45e22-2ab0-4e34-9e14-687a225c5132",
        team_id="739a209b-ea59-45bf-9f26-2d8e211ef0da",
        activation_epoch=1,
        generation=1,
    )
    command = SimpleNamespace(
        id="command-1",
        command_type="WAKE",
        payload={
            "live_research_run_input": {
                "organization_id": f"organization:{binding.organization_id}",
                "team_id": f"company-growth-team:{binding.team_id}",
                "runtime_binding_id": f"runtime-binding:{binding.id}",
                "team_run_id": "team-run:d9cd65cf-1a83-4cab-aeba-cd14e7adc3da",
                "activation_epoch": 1,
                "binding_generation": 1,
            }
        },
    )

    target = replay_command._product_truth_child_replay_target(
        binding=binding,
        command=command,
    )

    assert target == replay_command.ReplayTarget(
        workflow_id=(
            "showra-growth-live-research-product-truth:"
            "739a209b-ea59-45bf-9f26-2d8e211ef0da:epoch-1:"
            "team-run-d9cd65cf-1a83-4cab-aeba-cd14e7adc3da:v1"
        ),
        required=False,
    )


def test_product_truth_replay_target_rejects_runtime_scope_drift():
    binding = SimpleNamespace(
        id="95be6e5e-571c-40ec-a4c5-754b157fc00b",
        organization_id="c9a45e22-2ab0-4e34-9e14-687a225c5132",
        team_id="739a209b-ea59-45bf-9f26-2d8e211ef0da",
        activation_epoch=1,
        generation=1,
    )
    command = SimpleNamespace(
        id="command-drifted",
        command_type="START",
        payload={
            "live_research_supervisor_input": {
                "initial_run_input": {
                    "organization_id": f"organization:{binding.organization_id}",
                    "team_id": f"company-growth-team:{binding.team_id}",
                    "runtime_binding_id": "runtime-binding:00000000-0000-4000-8000-000000000001",
                    "team_run_id": "team-run:d9cd65cf-1a83-4cab-aeba-cd14e7adc3da",
                    "activation_epoch": 1,
                    "binding_generation": 1,
                }
            }
        },
    )

    with pytest.raises(CommandError, match="crossed its runtime binding"):
        replay_command._product_truth_child_replay_target(
            binding=binding,
            command=command,
        )


def test_legacy_product_truth_ledger_is_not_a_temporal_child_target():
    ledger = SimpleNamespace(
        id="ledger-team-run",
        child_workflow_id="live-product-truth:organization:request-hash",
        usage={"schema": replay_command.LEGACY_PRODUCT_TRUTH_LEDGER_SCHEMA_V1},
    )
    drifted = SimpleNamespace(
        id="drifted-team-run",
        child_workflow_id="live-product-truth:organization:request-hash",
        usage={"schema": "unexpected"},
    )

    assert replay_command._is_legacy_product_truth_ledger(ledger) is True
    with pytest.raises(CommandError, match="invalid schema"):
        replay_command._is_legacy_product_truth_ledger(drifted)


def _page_content_team_run(
    *,
    first_execution_run_id: str = "",
    started: bool = False,
    workflow_id: str | None = None,
):
    organization_id = "c9a45e22-2ab0-4e34-9e14-687a225c5132"
    binding_id = "95be6e5e-571c-40ec-a4c5-754b157fc00b"
    team_run_id = "d9cd65cf-1a83-4cab-aeba-cd14e7adc3da"
    journey_id = "daff0770-ec28-4bac-880a-5c6267779b1f"
    expected_workflow_id = f"live-page-content:{organization_id}:{journey_id}:v4"
    return SimpleNamespace(
        id=team_run_id,
        organization_id=organization_id,
        runtime_binding_id=binding_id,
        execution_mode="LIVE",
        simulation=False,
        scenario_id=None,
        child_workflow_id=workflow_id or expected_workflow_id,
        child_workflow_run_id=first_execution_run_id,
        started_at=(object() if started else None),
        usage={
            "schema_version": replay_command.LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
            "run_input": {
                "schema_version": "showra.growth.live-page-content-run-input.v1",
                "organization_id": f"organization:{organization_id}",
                "runtime_binding_id": f"runtime-binding:{binding_id}",
                "team_run_id": f"team-run:{team_run_id}",
                "workflow_id": expected_workflow_id,
                "execution_mode": "LIVE",
                "journey_ref": f"prospect-journey:{journey_id}",
                "journey_version": 4,
            },
        },
    )


def test_prepared_page_content_run_is_an_optional_replay_target() -> None:
    team_run = _page_content_team_run()

    assert replay_command._live_page_content_replay_target(team_run) == replay_command.ReplayTarget(
        workflow_id=team_run.child_workflow_id,
        required=False,
    )


def test_receipted_or_started_page_content_history_is_required() -> None:
    receipted = _page_content_team_run(first_execution_run_id="temporal-run-1")
    started = _page_content_team_run(started=True)

    assert replay_command._live_page_content_replay_target(
        receipted
    ) == replay_command.ReplayTarget(
        workflow_id=receipted.child_workflow_id,
        required=True,
        expected_run_id="temporal-run-1",
    )
    assert replay_command._live_page_content_replay_target(started) == replay_command.ReplayTarget(
        workflow_id=started.child_workflow_id,
        required=True,
    )


def test_page_content_replay_target_fails_closed_on_scope_drift() -> None:
    team_run = _page_content_team_run(workflow_id="live-page-content:drifted")

    with pytest.raises(CommandError, match="crossed its frozen runtime scope"):
        replay_command._live_page_content_replay_target(team_run)


def test_non_page_content_team_run_keeps_legacy_replay_discovery_unchanged() -> None:
    team_run = SimpleNamespace(child_workflow_id="legacy-team-run-workflow")

    assert replay_command._live_page_content_replay_target(team_run) is None


@pytest.mark.parametrize(
    ("round_kind", "batch_key", "claims_key", "terminals_key"),
    (
        (
            "INITIAL",
            replay_command.INITIAL_BATCH_USAGE_KEY_V2,
            replay_command.INITIAL_CLAIMS_USAGE_KEY_V2,
            replay_command.INITIAL_TERMINALS_USAGE_KEY_V2,
        ),
        (
            "CONTINUATION",
            replay_command.CONTINUATION_BATCH_USAGE_KEY_V2,
            replay_command.CONTINUATION_CLAIMS_USAGE_KEY_V2,
            replay_command.CONTINUATION_TERMINALS_USAGE_KEY_V2,
        ),
    ),
)
def test_claimed_dynamic_source_verifier_child_is_an_optional_replay_target(
    monkeypatch,
    round_kind,
    batch_key,
    claims_key,
    terminals_key,
):
    issuer_key_ref = "cninfo-unverified-issuer:replay-target"
    plan = SimpleNamespace(
        issuer_key_ref=issuer_key_ref,
        plan_ref="round-source-verifier-plan:replay-target",
        plan_hash=f"sha256:{'1' * 64}",
        run_input=SimpleNamespace(
            team_run_id="team-run:00000000-0000-4000-8000-000000000001",
            evidence_index_hash="2" * 64,
        ),
    )
    batch = SimpleNamespace(
        organization_id="organization:replay-target",
        team_run_id=plan.run_input.team_run_id,
        source_verifier_plans=(plan,),
    )
    claim = SimpleNamespace(
        organization_id=batch.organization_id,
        team_run_id=batch.team_run_id,
        issuer_key_ref=issuer_key_ref,
        plan_ref=plan.plan_ref,
        plan_hash=plan.plan_hash,
    )
    monkeypatch.setattr(
        replay_command.LiveResearchDiscoveryRoundBatchReceiptV2,
        "model_validate_json",
        staticmethod(lambda _raw: batch),
    )
    monkeypatch.setattr(
        replay_command.LiveResearchDiscoveryRoundSourceVerifierClaimV2,
        "model_validate_json",
        staticmethod(lambda _raw: claim),
    )

    [target] = replay_command._source_verifier_child_replay_targets(
        team_run_id=plan.run_input.team_run_id,
        usage={
            batch_key: {"frozen": True},
            claims_key: {issuer_key_ref: {"frozen": True}},
            terminals_key: {},
        },
    )

    expected_workflow_id = (
        replay_command.live_research_initial_source_verifier_child_workflow_id_v2(
            plan_ref=plan.plan_ref,
            plan_hash=plan.plan_hash,
        )
        if round_kind == "INITIAL"
        else replay_command.live_research_round_source_verifier_child_workflow_id_v2(
            team_run_id=plan.run_input.team_run_id,
            issuer_key_ref=plan.issuer_key_ref,
            evidence_index_hash=plan.run_input.evidence_index_hash,
        )
    )
    assert target == replay_command.ReplayTarget(
        workflow_id=expected_workflow_id,
        required=False,
    )


@pytest.mark.asyncio
async def test_claimed_child_missing_before_start_is_optional(monkeypatch):
    client = _FakeReplayClient([[] for _ in range(replay_command.VISIBILITY_MAX_ATTEMPTS)])

    class FakeReplayer:
        def __init__(self, *, workflows, plugins):
            assert workflows
            assert plugins == ["plugin"]

        async def replay_workflow(self, _history):
            raise AssertionError("a missing optional child has no history to replay")

    async def fake_connect(_runtime_settings):
        return client

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(replay_command, "connect_runtime_client", fake_connect)
    monkeypatch.setattr(replay_command, "Replayer", FakeReplayer)
    monkeypatch.setattr(replay_command, "pydantic_ai_plugin", lambda: "plugin")
    monkeypatch.setattr(replay_command.asyncio, "sleep", no_delay)
    binding = SimpleNamespace(
        id="binding-claimed-before-child",
        temporal_namespace="growth-one",
        task_queue="queue-one",
    )

    assert await replay_command.Command._replay(
        (
            (
                binding,
                (
                    replay_command.ReplayTarget(
                        workflow_id="source-verifier-round-child:claimed-only",
                        required=False,
                    ),
                ),
            ),
        )
    ) == (0, 1)


@pytest.mark.asyncio
async def test_visible_optional_child_history_is_still_replayed(monkeypatch):
    execution = _execution("source-verifier-round-child:visible", "run-visible")
    client = _FakeReplayClient([[execution] for _ in range(replay_command.VISIBILITY_MAX_ATTEMPTS)])
    replayed = []

    class FakeReplayer:
        def __init__(self, *, workflows, plugins):
            assert workflows
            assert plugins == ["plugin"]

        async def replay_workflow(self, history):
            replayed.append(history)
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
        id="binding-visible-optional-child",
        temporal_namespace="growth-one",
        task_queue="queue-one",
    )

    assert await replay_command.Command._replay(
        (
            (
                binding,
                (
                    replay_command.ReplayTarget(
                        workflow_id=execution.id,
                        required=False,
                    ),
                ),
            ),
        )
    ) == (1, 0)
    assert replayed == [f"history:{execution.id}:{execution.run_id}"]
