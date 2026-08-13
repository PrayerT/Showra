from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError
from pydantic_ai.models.function import FunctionModel

from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.controlled_private_page_content_agents import (
    controlled_private_page_content_regression_model_v1,
)
from growth_runtime.live_page_content_names import (
    FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
)
from growth_runtime.live_page_content_runtime import LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1
from growth_runtime.management.commands import run_growth_live_page_content_worker as command


def test_worker_registry_has_two_subject_lanes_and_no_send_capability() -> None:
    profile = LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1

    assert profile.workflow_name == "showra.growth.live-page-content-workflow.v1"
    assert len(profile.activity_names) == 9
    assert FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1 in profile.activity_names
    assert profile.agent_names == (
        "showra_growth_live_page_content_specialist_v1",
        "showra_growth_controlled_private_page_content_specialist_v1",
    )
    assert profile.search_provider_names == ()
    assert profile.source_fetch_provider_names == ()
    assert profile.channel_provider_names == ()
    assert profile.send_provider_names == ()
    assert profile.provider_send_enabled is False
    assert profile.customer_side_effects_enabled is False


def test_worker_feature_gate_is_disabled_by_default(settings) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = False

    with pytest.raises(RuntimeError, match="LIVE_PAGE_CONTENT_DISABLED"):
        command._assert_production_bindings()


@pytest.mark.parametrize(
    "origin",
    (
        "https://example.com",
        "https://showroom.example.org",
        "https://preview.example.net",
    ),
)
def test_worker_rejects_placeholder_showroom_origins_before_provider_loading(
    settings,
    monkeypatch,
    origin: str,
) -> None:
    settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED = True
    settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN = origin
    monkeypatch.setattr(
        command,
        "catalog_showra_page_provider_from_settings",
        lambda **kwargs: pytest.fail(f"placeholder origin loaded provider: {kwargs!r}"),
    )

    with pytest.raises(RuntimeError, match="LIVE_PAGE_CONTENT_SHOWROOM_ORIGIN_INVALID"):
        command._assert_production_bindings()


def test_worker_rejects_offline_function_model_before_port_loading(monkeypatch) -> None:
    monkeypatch.setattr(command, "llm_provider", lambda: "offline")
    monkeypatch.setattr(command, "is_approved_live_llm_provider", lambda provider: False)
    offline_agent = SimpleNamespace(model=controlled_private_page_content_regression_model_v1)
    monkeypatch.setattr(command, "live_page_content_specialist_agent_v1", offline_agent)
    monkeypatch.setattr(
        command,
        "controlled_private_page_content_specialist_agent_v1",
        offline_agent,
    )
    assert isinstance(offline_agent.model, FunctionModel)

    with pytest.raises(RuntimeError, match="LIVE_PAGE_CONTENT_APPROVED_MODEL_REQUIRED"):
        command._assert_approved_model()


def test_worker_rejects_agent_imported_under_a_different_model_manifest(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-max")
    monkeypatch.setenv(
        "GROWTH_LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )

    with pytest.raises(RuntimeError, match="LIVE_PAGE_CONTENT_APPROVED_MODEL_REQUIRED"):
        command._assert_approved_model()


def test_worker_command_rejects_search_or_smtp_enablement(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_PROVIDER", "unexpected-search-provider")
    monkeypatch.setenv("GROWTH_SMTP_ENABLED", "false")

    with pytest.raises(CommandError, match="refuses Search/channel/send settings"):
        command.Command().handle()


def test_worker_command_forces_live_namespace_and_dedicated_queue(
    monkeypatch,
    capsys,
) -> None:
    management_calls: list[tuple[str, dict[str, str]]] = []
    observed: list[tuple[RuntimeConnectionSettings, object]] = []
    port = object()
    controlled_port = object()
    monkeypatch.setattr(command, "enabled_forbidden_provider_environment_names", tuple)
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
                namespace="wrong-namespace",
                task_queue="wrong-queue",
            )
        ),
    )
    monkeypatch.setattr(command, "assert_live_page_content_runtime_registry_v1", lambda: None)
    monkeypatch.setattr(command, "_assert_approved_model", lambda: None)
    monkeypatch.setattr(command, "_assert_production_bindings", lambda: None)
    monkeypatch.setattr(command, "DjangoLivePageContentRuntimePortV1", lambda: port)
    monkeypatch.setattr(
        command,
        "DjangoControlledPrivatePageContentRuntimePortV1",
        lambda: controlled_port,
    )
    monkeypatch.setattr(command, "llm_provider", lambda: "dashscope")
    monkeypatch.setattr(command, "llm_model", lambda: "qwen-plus")

    async def fake_run(
        runtime_settings: RuntimeConnectionSettings,
        *,
        port: object,
        controlled_page_port: object,
    ) -> None:
        observed.append((runtime_settings, (port, controlled_page_port)))

    monkeypatch.setattr(command.Command, "_run", staticmethod(fake_run))

    command.Command().handle()

    assert management_calls == [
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
                task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
            ),
            (port, controlled_port),
        )
    ]
    output = capsys.readouterr().out
    assert "content_specialist_agents=2" in output
    assert "provider_sends=0 customer_side_effects=0" in output
    assert "api_key" not in output.lower()


@pytest.mark.asyncio
async def test_worker_run_builds_only_the_content_worker(monkeypatch) -> None:
    client = object()
    port = object()
    controlled_port = object()
    worker = SimpleNamespace()
    calls: list[tuple[str, object]] = []
    runtime_settings = RuntimeConnectionSettings(
        address="temporal.test:7233",
        namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
    )

    async def connect(*, address: str, namespace: str):
        calls.append(("connect", (address, namespace)))
        return client

    def build(runtime_client, *, port, controlled_page_port, task_queue):
        calls.append(
            (
                "build",
                (runtime_client, port, controlled_page_port, task_queue),
            )
        )
        return worker

    async def run_worker(value):
        calls.append(("run", value))

    monkeypatch.setattr(command, "connect_live_page_content_runtime_client_v1", connect)
    monkeypatch.setattr(command, "build_live_page_content_worker_v1", build)
    monkeypatch.setattr(command, "_run_worker", run_worker)

    await command.Command._run(
        runtime_settings,
        port=port,  # type: ignore[arg-type]
        controlled_page_port=controlled_port,  # type: ignore[arg-type]
    )

    assert calls == [
        ("connect", (runtime_settings.address, runtime_settings.namespace)),
        ("build", (client, port, controlled_port, runtime_settings.task_queue)),
        ("run", worker),
    ]
