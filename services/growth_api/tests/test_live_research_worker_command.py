from __future__ import annotations

import asyncio
import signal
from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError

from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_supervisor_runtime import LiveResearchRuntimeWorkersV1
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.management.commands import run_growth_live_research_worker as command


def test_live_worker_command_forces_live_namespace_root_queue_and_mode_role(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    management_calls: list[tuple[str, dict[str, str]]] = []
    observed: list[tuple[RuntimeConnectionSettings, object]] = []
    port = object()
    discovery_round_port = object()
    source_verifier_port = object()
    monkeypatch.setattr(command, "enabled_business_provider_environment_names", tuple)
    monkeypatch.setattr(
        command,
        "call_command",
        lambda name, **options: management_calls.append((name, options)),
    )
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace="wrong-dry-run-namespace",
                task_queue="wrong-dry-run-queue",
            )
        ),
    )
    monkeypatch.setattr(command, "assert_live_research_supervisor_registry_v1", lambda: None)
    monkeypatch.setattr(command, "assert_approved_live_research_models_v1", lambda: None)
    monkeypatch.setattr(command, "llm_provider", lambda: "dashscope")
    monkeypatch.setattr(command, "llm_model", lambda: "qwen-plus")
    monkeypatch.setattr(command, "build_django_live_research_team_port_v2", lambda: port)
    monkeypatch.setattr(
        command,
        "build_django_live_research_discovery_round_port_v2",
        lambda: discovery_round_port,
    )
    monkeypatch.setattr(
        command,
        "build_django_source_verifier_port_v3",
        lambda: source_verifier_port,
    )

    async def fake_run(
        settings: RuntimeConnectionSettings,
        *,
        team_port: object,
        discovery_round_port: object,
        source_verifier_port: object,
    ) -> None:
        observed.append((settings, (team_port, discovery_round_port, source_verifier_port)))

    monkeypatch.setattr(command.Command, "_run", staticmethod(fake_run))

    command.Command().handle()

    assert management_calls == [
        (
            "check_growth_mode_isolation",
            {
                "expected_mode": "LIVE",
                "expected_role": "showra_growth_live",
            },
        )
    ]
    assert observed == [
        (
            RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            ),
            (port, discovery_round_port, source_verifier_port),
        )
    ]
    stdout = capsys.readouterr().out
    assert "llm_provider=dashscope llm_model=qwen-plus" in stdout
    assert "api_key" not in stdout.lower()


def test_live_worker_command_rejects_business_provider_or_send_enablement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        command,
        "enabled_business_provider_environment_names",
        lambda: ("GROWTH_LIVE_SEARCH_PROVIDER",),
    )

    with pytest.raises(CommandError, match="refuses business Provider/send settings"):
        command.Command().handle()


def test_live_worker_command_rejects_offline_or_test_model_before_port_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(command, "enabled_business_provider_environment_names", tuple)
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            )
        ),
    )
    monkeypatch.setattr(command, "assert_live_research_supervisor_registry_v1", lambda: None)
    monkeypatch.setattr(
        command,
        "assert_approved_live_research_models_v1",
        lambda: (_ for _ in ()).throw(
            RuntimeError("LIVE_RESEARCH_APPROVED_MODEL_REQUIRED: offline model")
        ),
    )
    port_loaded = False

    def load_port() -> object:
        nonlocal port_loaded
        port_loaded = True
        return object()

    monkeypatch.setattr(command, "build_django_live_research_team_port_v2", load_port)

    with pytest.raises(CommandError, match="LIVE_RESEARCH_APPROVED_MODEL_REQUIRED"):
        command.Command().handle()

    assert port_loaded is False


@pytest.mark.asyncio
async def test_worker_set_stops_all_pollers_on_one_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callbacks: dict[signal.Signals, object] = {}
    removed: list[signal.Signals] = []

    class FakeLoop:
        def add_signal_handler(self, process_signal, callback):
            callbacks[process_signal] = callback

        def remove_signal_handler(self, process_signal):
            removed.append(process_signal)

    class FakeWorker:
        def __init__(self, *, trigger_signal: bool) -> None:
            self.trigger_signal = trigger_signal
            self.released = asyncio.Event()
            self.shutdown_calls = 0

        async def run(self) -> None:
            await asyncio.sleep(0)
            if self.trigger_signal:
                callbacks[signal.SIGTERM]()  # type: ignore[operator]
            await self.released.wait()

        async def shutdown(self) -> None:
            self.shutdown_calls += 1
            self.released.set()

    supervisor = FakeWorker(trigger_signal=True)
    product_truth = FakeWorker(trigger_signal=False)
    team = FakeWorker(trigger_signal=False)
    monkeypatch.setattr(command.asyncio, "get_running_loop", lambda: FakeLoop())

    await command._run_worker_set(
        LiveResearchRuntimeWorkersV1(
            supervisor_worker=supervisor,  # type: ignore[arg-type]
            product_truth_worker=product_truth,  # type: ignore[arg-type]
            team_worker=team,  # type: ignore[arg-type]
        )
    )

    assert supervisor.shutdown_calls == 1
    assert product_truth.shutdown_calls == 1
    assert team.shutdown_calls == 1
    assert set(removed) == {signal.SIGTERM, signal.SIGINT}


@pytest.mark.asyncio
async def test_command_run_builds_root_and_child_from_one_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = object()
    team_port = object()
    discovery_round_port = object()
    source_verifier_port = object()
    workers = SimpleNamespace(workers=())
    calls: list[tuple[str, object]] = []

    async def connect(*, address: str, namespace: str) -> object:
        calls.append(("connect", (address, namespace)))
        return client

    def build(
        runtime_client: object,
        *,
        team_port: object,
        discovery_round_port: object,
        source_verifier_port: object,
    ):
        calls.append(
            (
                "build",
                (
                    runtime_client,
                    team_port,
                    discovery_round_port,
                    source_verifier_port,
                ),
            )
        )
        return workers

    async def run_worker_set(value: object) -> None:
        calls.append(("run", value))

    monkeypatch.setattr(command, "connect_live_research_runtime_client_v1", connect)
    monkeypatch.setattr(command, "build_live_research_runtime_workers_v1", build)
    monkeypatch.setattr(command, "_run_worker_set", run_worker_set)
    settings = RuntimeConnectionSettings(
        address="temporal.test:7233",
        namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    )

    await command.Command._run(
        settings,
        team_port=team_port,
        discovery_round_port=discovery_round_port,
        source_verifier_port=source_verifier_port,
    )

    assert calls == [
        ("connect", (settings.address, settings.namespace)),
        ("build", (client, team_port, discovery_round_port, source_verifier_port)),
        ("run", workers),
    ]
