from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.common import VersioningBehavior

import growth_runtime.live_research_supervisor_compatibility_runtime as runtime
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)

PINNED_BUILD_ID = "live-research-supervisor-v1-ec78059ce7f486cd"


@pytest.mark.parametrize(
    "build_id",
    (
        None,
        "",
        "live-research-supervisor-v1",
        "live-research-supervisor-v1-EC78059CE7F486CD",
        "live-research-supervisor-v1-ec78059ce7f486cd ",
        "live-research-team-v2-ec78059ce7f486cd",
    ),
)
def test_compatibility_build_id_must_be_explicit_source_hashed_root_build(
    build_id: object,
) -> None:
    with pytest.raises(
        runtime.LiveResearchCompatibilityConfigurationError,
        match="explicit pinned LIVE research Supervisor V1 build ID",
    ):
        runtime.require_pinned_supervisor_build_id_v1(build_id)


def test_compatibility_worker_registers_only_supervisor_and_zero_activities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    supervisor_workflow = runtime._load_supervisor_workflow_definition_v1()

    class CapturingWorker:
        def __init__(self, client: object, **kwargs: Any) -> None:
            captured["client"] = client
            captured.update(kwargs)

    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    client = object()

    worker = runtime.build_live_research_supervisor_compatibility_worker_v1(
        client,  # type: ignore[arg-type]
        build_id=PINNED_BUILD_ID,
    )

    assert isinstance(worker, CapturingWorker)
    assert captured["client"] is client
    assert captured["task_queue"] == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
    assert captured["workflows"] == [supervisor_workflow]
    assert captured["activities"] == []
    assert captured["max_concurrent_workflow_tasks"] == 1
    deployment = captured["deployment_config"]
    assert deployment.version.deployment_name == LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1
    assert deployment.version.build_id == PINNED_BUILD_ID
    assert deployment.use_worker_versioning is True
    assert deployment.default_versioning_behavior == VersioningBehavior.PINNED


def test_compatibility_worker_rejects_non_root_queue_before_definition_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runtime,
        "_load_supervisor_workflow_definition_v1",
        lambda: pytest.fail("definition must not load for a non-root queue"),
    )

    with pytest.raises(
        runtime.LiveResearchCompatibilityConfigurationError,
        match="stable Supervisor root queue",
    ):
        runtime.build_live_research_supervisor_compatibility_worker_v1(
            object(),  # type: ignore[arg-type]
            build_id=PINNED_BUILD_ID,
            task_queue="showra-growth-live-research-team-v2",
        )


def test_definition_import_never_resolves_business_model_and_restores_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential_resolver_called = False

    def credential_resolver(fallback: object) -> object:
        nonlocal credential_resolver_called
        credential_resolver_called = True
        raise AssertionError("business model resolver must not run")

    llm_module = SimpleNamespace(real_model_or=credential_resolver)
    supervisor_workflow = type("LiveResearchSupervisorWorkflowV1", (), {})

    def import_module(name: str) -> object:
        if name == "growth_runtime.llm":
            return llm_module
        if name == "growth_runtime.live_research_supervisor_workflows":
            fallback = object()
            assert llm_module.real_model_or(fallback) is fallback
            return SimpleNamespace(
                LiveResearchSupervisorWorkflowV1=supervisor_workflow,
            )
        raise AssertionError(f"unexpected import: {name}")

    monkeypatch.setattr(runtime.importlib, "import_module", import_module)

    loaded = runtime._load_supervisor_workflow_definition_v1()

    assert loaded is supervisor_workflow
    assert llm_module.real_model_or is credential_resolver
    assert credential_resolver_called is False


def test_definition_import_restores_model_resolver_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_resolver = object()
    llm_module = SimpleNamespace(real_model_or=original_resolver)

    def import_module(name: str) -> object:
        if name == "growth_runtime.llm":
            return llm_module
        assert llm_module.real_model_or is runtime._definition_only_model
        raise ImportError("frozen workflow definition unavailable")

    monkeypatch.setattr(runtime.importlib, "import_module", import_module)

    with pytest.raises(ImportError, match="definition unavailable"):
        runtime._load_supervisor_workflow_definition_v1()

    assert llm_module.real_model_or is original_resolver


def test_actual_definition_loader_returns_only_the_frozen_supervisor_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm_module = runtime.importlib.import_module("growth_runtime.llm")
    credential_resolver_called = False

    def credential_resolver(fallback: object) -> object:
        nonlocal credential_resolver_called
        credential_resolver_called = True
        raise AssertionError("compatibility import must not resolve a business model")

    monkeypatch.setattr(llm_module, "real_model_or", credential_resolver)

    workflow_definition = runtime._load_supervisor_workflow_definition_v1()

    assert workflow_definition.__name__ == "LiveResearchSupervisorWorkflowV1"
    assert workflow_definition.__module__ == "growth_runtime.live_research_supervisor_workflows"
    assert llm_module.real_model_or is credential_resolver
    assert credential_resolver_called is False


@pytest.mark.asyncio
async def test_compatibility_client_uses_historical_pydantic_converter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = object()
    captured: dict[str, object] = {}

    async def connect(address: str, **kwargs: object) -> object:
        captured["address"] = address
        captured.update(kwargs)
        return client

    monkeypatch.setattr(runtime.Client, "connect", connect)

    result = await runtime.connect_live_research_supervisor_compatibility_client_v1(
        address="temporal.internal:7233",
        namespace="showra-growth-live-shadow-v1",
    )

    assert result is client
    assert captured["address"] == "temporal.internal:7233"
    assert captured["namespace"] == "showra-growth-live-shadow-v1"
    plugins = captured["plugins"]
    assert isinstance(plugins, list)
    assert len(plugins) == 1
    assert isinstance(plugins[0], PydanticAIPlugin)
