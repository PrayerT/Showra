from __future__ import annotations

import asyncio
import signal
from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError

from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.management.commands import (
    run_growth_live_research_root_compatibility_worker as command,
)

PINNED_BUILD_ID = "live-research-supervisor-v1-ec78059ce7f486cd"


def test_command_forces_stable_namespace_and_root_queue_without_business_ports(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    observed: list[tuple[RuntimeConnectionSettings, str]] = []
    secret_address = "temporal-secret.internal:7233"
    monkeypatch.setenv("DASHSCOPE_API_KEY", "must-not-be-printed")
    monkeypatch.setenv("GROWTH_LLM_API_KEY", "also-must-not-be-printed")
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address=secret_address,
                namespace="wrong-namespace",
                task_queue="wrong-queue",
            )
        ),
    )

    async def run(settings: RuntimeConnectionSettings, *, build_id: str) -> None:
        observed.append((settings, build_id))

    monkeypatch.setattr(command.Command, "_run", staticmethod(run))

    command.Command().handle(build_id=PINNED_BUILD_ID)

    assert observed == [
        (
            RuntimeConnectionSettings(
                address=secret_address,
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            ),
            PINNED_BUILD_ID,
        )
    ]
    stdout = capsys.readouterr().out
    assert f"namespace={LIVE_SHADOW_NAMESPACE_V1}" in stdout
    assert f"task_queue={LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1}" in stdout
    assert f"deployment={LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1}" in stdout
    assert f"build_id={PINNED_BUILD_ID}" in stdout
    assert "workflows=1 activities=0 child_workflows=0" in stdout
    assert "model_execution=0 provider_clients=0 django_ports=0" in stdout
    for secret in (
        secret_address,
        "must-not-be-printed",
        "also-must-not-be-printed",
    ):
        assert secret not in stdout
    assert "call_command" not in command.__dict__
    assert "build_django_live_research_team_port_v2" not in command.__dict__


@pytest.mark.parametrize("build_id", (None, "", "current-build"))
def test_command_fails_closed_without_exact_explicit_build_id(
    monkeypatch: pytest.MonkeyPatch,
    build_id: object,
) -> None:
    settings_loaded = False

    def load_settings() -> RuntimeConnectionSettings:
        nonlocal settings_loaded
        settings_loaded = True
        raise AssertionError("settings must not load before the build gate")

    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(lambda cls: load_settings()),
    )

    with pytest.raises(CommandError, match="explicit pinned LIVE research Supervisor"):
        command.Command().handle(build_id=build_id)

    assert settings_loaded is False


@pytest.mark.asyncio
async def test_command_run_connects_and_builds_only_the_root_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = object()
    worker = object()
    calls: list[tuple[str, object]] = []
    settings = RuntimeConnectionSettings(
        address="temporal.internal:7233",
        namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    )

    async def connect(*, address: str, namespace: str) -> object:
        calls.append(("connect", (address, namespace)))
        return client

    def build(
        runtime_client: object,
        *,
        build_id: str,
        task_queue: str,
    ) -> object:
        calls.append(("build", (runtime_client, build_id, task_queue)))
        return worker

    async def run_worker(value: object) -> None:
        calls.append(("run", value))

    monkeypatch.setattr(
        command,
        "connect_live_research_supervisor_compatibility_client_v1",
        connect,
    )
    monkeypatch.setattr(
        command,
        "build_live_research_supervisor_compatibility_worker_v1",
        build,
    )
    monkeypatch.setattr(command, "_run_worker_until_signal", run_worker)

    await command.Command._run(settings, build_id=PINNED_BUILD_ID)

    assert calls == [
        ("connect", (settings.address, LIVE_SHADOW_NAMESPACE_V1)),
        ("build", (client, PINNED_BUILD_ID, LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1)),
        ("run", worker),
    ]


@pytest.mark.asyncio
async def test_root_only_worker_drains_on_signal(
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
        def __init__(self) -> None:
            self.released = asyncio.Event()
            self.shutdown_calls = 0

        async def run(self) -> None:
            await asyncio.sleep(0)
            callbacks[signal.SIGTERM]()  # type: ignore[operator]
            await self.released.wait()

        async def shutdown(self) -> None:
            self.shutdown_calls += 1
            self.released.set()

    worker = FakeWorker()
    monkeypatch.setattr(command.asyncio, "get_running_loop", lambda: FakeLoop())

    await command._run_worker_until_signal(worker)

    assert worker.shutdown_calls == 1
    assert set(removed) == {signal.SIGTERM, signal.SIGINT}


@pytest.mark.asyncio
async def test_root_only_worker_fails_closed_if_poller_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeLoop:
        def add_signal_handler(self, process_signal, callback):
            return None

        def remove_signal_handler(self, process_signal):
            return None

    worker = SimpleNamespace(
        run=lambda: asyncio.sleep(0),
        shutdown=lambda: asyncio.sleep(0),
    )
    monkeypatch.setattr(command.asyncio, "get_running_loop", lambda: FakeLoop())

    with pytest.raises(RuntimeError, match="poller exited unexpectedly"):
        await command._run_worker_until_signal(worker)
