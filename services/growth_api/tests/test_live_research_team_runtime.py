from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import models
from temporalio.common import VersioningBehavior

import growth_runtime.live_research_team_runtime as runtime
from growth_runtime.live_research_team_activities import (
    InMemoryLiveResearchTeamRuntimePortV1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
)
from growth_runtime.live_research_team_names import (
    LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V1,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV1


def test_live_research_team_profile_is_exactly_nine_role_and_provider_free() -> None:
    runtime.assert_live_research_team_coordinator_registry_v1()
    profile = runtime.LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V1

    assert profile.execution_mode == "LIVE"
    assert profile.execution_profile == "LIVE_SHADOW"
    assert profile.roles == LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    assert len(profile.roles) == 9
    assert len(set(profile.roles)) == 9
    assert len(profile.coordinator_activity_names) == 4
    assert profile.business_provider_names == ()
    assert profile.tool_names == ()
    assert profile.search_provider_registered is False
    assert profile.source_fetch_provider_registered is False
    assert profile.page_provider_registered is False
    assert profile.channel_provider_registered is False
    assert profile.coordinator_activity_model_network_enabled is False
    assert profile.provider_sends_enabled is False
    assert profile.customer_side_effects_enabled is False


def test_live_research_team_build_identity_covers_only_declared_local_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GROWTH_LIVE_RESEARCH_TEAM_RUNTIME_BUILD_ID", raising=False)
    service_root = Path(__file__).resolve().parents[1]
    paths = tuple(
        source.relative_to(service_root).as_posix()
        for source in runtime._live_research_team_build_sources(service_root)
    )

    assert paths == runtime.LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1
    assert {
        "growth_runtime/live_research_team_contracts.py",
        "growth_runtime/live_research_team_names.py",
        "growth_runtime/live_research_team_activities.py",
        "growth_runtime/live_research_team_workflows.py",
        "growth_runtime/live_research_team_runtime.py",
        "growth_runtime/llm.py",
        "pyproject.toml",
        "uv.lock",
    } == set(paths)
    first = runtime.live_research_team_build_id_v1()
    second = runtime.live_research_team_build_id_v1()
    assert first == second
    assert first.startswith("live-research-team-v1-")
    assert len(first.removeprefix("live-research-team-v1-")) == 16


def test_live_research_team_v2_build_identity_includes_official_batch_bridge() -> None:
    paths = set(runtime.LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V2)

    assert set(runtime.LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1).issubset(paths)
    assert {
        "growth_runtime/live_research_official_batch.py",
        "growth_runtime/live_research_official_batch_adapter.py",
    }.issubset(paths)
    build_id = runtime.live_research_team_build_id_v2()
    assert build_id.startswith("live-research-team-v2-")
    assert len(build_id.removeprefix("live-research-team-v2-")) == 16


def test_worker_registers_only_coordinator_workflow_and_activities_on_pinned_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class CapturingWorker:
        def __init__(self, client: object, **kwargs: Any) -> None:
            captured["client"] = client
            captured.update(kwargs)

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    client = object()
    worker = runtime.build_live_research_team_worker_v1(
        client,  # type: ignore[arg-type]
        port=InMemoryLiveResearchTeamRuntimePortV1(),
        build_id="live-research-team-runtime-test-v1",
    )

    assert isinstance(worker, CapturingWorker)
    assert models.ALLOW_MODEL_REQUESTS is False
    assert captured["client"] is client
    assert captured["task_queue"] == LIVE_RESEARCH_TEAM_TASK_QUEUE_V1
    assert captured["workflows"] == [LiveResearchTeamRunWorkflowV1]
    assert [activity.__name__ for activity in captured["activities"]] == [
        "admit_run",
        "execute_role",
        "record_role_disposition",
        "finalize_run",
    ]
    deployment = captured["deployment_config"]
    assert deployment.version.deployment_name == LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V1
    assert deployment.version.build_id == "live-research-team-runtime-test-v1"
    assert deployment.use_worker_versioning is False
    assert deployment.default_versioning_behavior == VersioningBehavior.UNSPECIFIED


def test_worker_model_request_gate_tracks_approved_llm_provider_and_rejects_queue_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CapturingWorker:
        def __init__(self, _client: object, **_kwargs: Any) -> None:
            pass

    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "deepseek")
    runtime.build_live_research_team_worker_v1(
        object(),  # type: ignore[arg-type]
        port=InMemoryLiveResearchTeamRuntimePortV1(),
        build_id="live-research-team-runtime-test-v1",
    )
    assert models.ALLOW_MODEL_REQUESTS is True

    with pytest.raises(ValueError, match="dedicated task queue"):
        runtime.build_live_research_team_worker_v1(
            object(),  # type: ignore[arg-type]
            port=InMemoryLiveResearchTeamRuntimePortV1(),
            task_queue="shared-or-provider-queue",
            build_id="live-research-team-runtime-test-v1",
        )

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "unapproved-provider")
    with pytest.raises(RuntimeError, match="unsupported GROWTH_LLM_PROVIDER"):
        runtime.build_live_research_team_worker_v1(
            object(),  # type: ignore[arg-type]
            port=InMemoryLiveResearchTeamRuntimePortV1(),
            build_id="live-research-team-runtime-test-v1",
        )
