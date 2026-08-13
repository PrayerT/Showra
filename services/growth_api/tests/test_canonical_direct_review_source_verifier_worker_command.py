from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError

from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
)
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.management.commands import (
    run_growth_canonical_direct_review_worker as command,
)


def test_worker_command_forces_live_namespace_queue_role_and_real_model(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    checks: list[tuple[str, dict[str, str]]] = []
    observed: list[tuple[RuntimeConnectionSettings, object]] = []
    port = object()
    monkeypatch.setattr(command, "enabled_forbidden_provider_environment_names", tuple)
    monkeypatch.setattr(
        command,
        "call_command",
        lambda name, **options: checks.append((name, options)),
    )
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace="wrong-namespace",
                task_queue="wrong-queue",
            )
        ),
    )
    monkeypatch.setattr(
        command,
        "assert_canonical_direct_review_runtime_registry_v1",
        lambda: None,
    )
    monkeypatch.setattr(command, "_assert_approved_model", lambda: None)
    monkeypatch.setattr(command, "DjangoCanonicalDirectReviewRuntimePortV1", lambda: port)
    monkeypatch.setattr(command, "llm_provider", lambda: "dashscope")
    monkeypatch.setattr(command, "llm_model", lambda: "qwen-plus")

    async def fake_run(
        settings: RuntimeConnectionSettings,
        *,
        port: object,
    ) -> None:
        observed.append((settings, port))

    monkeypatch.setattr(command.Command, "_run", staticmethod(fake_run))
    command.Command().handle()

    assert checks == [
        (
            "check_growth_mode_isolation",
            {"expected_mode": "LIVE", "expected_role": "showra_growth_live"},
        )
    ]
    assert observed == [
        (
            RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
            ),
            port,
        )
    ]
    output = capsys.readouterr().out
    assert "model_requests_per_run=1" in output
    assert "tools=0" in output
    assert "page_providers=0" in output
    assert "provider_sends=0" in output


def test_worker_command_rejects_search_or_send_enablement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        command,
        "enabled_forbidden_provider_environment_names",
        lambda: ("GROWTH_LIVE_SEARCH_PROVIDER",),
    )
    with pytest.raises(CommandError, match="refuses Search/channel/send settings"):
        command.Command().handle()


def test_worker_command_rejects_offline_function_model_before_port_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.setattr(command, "enabled_forbidden_provider_environment_names", tuple)
    monkeypatch.setattr(command, "call_command", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        command.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
            )
        ),
    )
    monkeypatch.setattr(
        command,
        "assert_canonical_direct_review_runtime_registry_v1",
        lambda: None,
    )
    monkeypatch.setattr(command, "llm_provider", lambda: "offline")
    loaded = False

    def load_port() -> object:
        nonlocal loaded
        loaded = True
        return object()

    monkeypatch.setattr(command, "DjangoCanonicalDirectReviewRuntimePortV1", load_port)
    with pytest.raises(CommandError, match="APPROVED_MODEL_REQUIRED"):
        command.Command().handle()
    assert loaded is False


def test_worker_rejects_imported_model_name_or_endpoint_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-plus")
    monkeypatch.setenv(
        "GROWTH_LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    matching = SimpleNamespace(
        model_name="qwen-plus",
        _provider=SimpleNamespace(base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/"),
        settings={"extra_body": {"enable_thinking": False}},
    )
    monkeypatch.setattr(
        command.canonical_direct_review_source_verifier_agent_v1,
        "model",
        matching,
    )
    command._assert_approved_model()

    matching.model_name = "qwen-max"
    with pytest.raises(RuntimeError, match="MODEL_INSTANCE_DRIFT"):
        command._assert_approved_model()

    matching.model_name = "qwen-plus"
    matching._provider.base_url = "https://example.invalid/v1"
    with pytest.raises(RuntimeError, match="MODEL_INSTANCE_DRIFT"):
        command._assert_approved_model()


@pytest.mark.asyncio
async def test_worker_run_registers_only_dedicated_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = RuntimeConnectionSettings(
        address="temporal.test:7233",
        namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
    )
    client = object()
    port = object()
    worker = SimpleNamespace()
    calls: list[tuple[str, object]] = []

    async def connect(*, address: str, namespace: str) -> object:
        calls.append(("connect", (address, namespace)))
        return client

    def build(runtime_client: object, **kwargs: object) -> object:
        calls.append(("build", (runtime_client, kwargs)))
        return worker

    async def run(value: object) -> None:
        calls.append(("run", value))

    monkeypatch.setattr(command, "connect_canonical_direct_review_runtime_client_v1", connect)
    monkeypatch.setattr(command, "build_canonical_direct_review_worker_v1", build)
    monkeypatch.setattr(command, "_run_worker", run)
    await command.Command._run(settings, port=port)  # type: ignore[arg-type]

    assert calls == [
        ("connect", (settings.address, settings.namespace)),
        (
            "build",
            (
                client,
                {"port": port, "task_queue": settings.task_queue},
            ),
        ),
        ("run", worker),
    ]
