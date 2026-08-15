from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from temporalio.common import VersioningBehavior

import growth_runtime.live_research_supervisor_runtime as runtime
from growth_runtime.live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_supervisor_workflows import (
    LiveResearchSupervisorWorkflowV1,
)
from growth_runtime.live_research_team_activities import (
    InMemoryLiveResearchTeamRuntimePortV1,
)
from growth_runtime.live_research_team_names import LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
from growth_runtime.source_verifier_names import SOURCE_VERIFIER_TASK_QUEUE_V3


def test_root_worker_registers_one_workflow_and_zero_activities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class CapturingWorker:
        def __init__(self, client: object, **kwargs: Any) -> None:
            captured["client"] = client
            captured.update(kwargs)

    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    client = object()
    worker = runtime.build_live_research_supervisor_worker_v1(
        client,  # type: ignore[arg-type]
        build_id="live-research-supervisor-runtime-test-v1",
    )

    assert isinstance(worker, CapturingWorker)
    assert captured["client"] is client
    assert captured["task_queue"] == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
    assert captured["workflows"] == [LiveResearchSupervisorWorkflowV1]
    assert captured["activities"] == []
    deployment = captured["deployment_config"]
    assert deployment.version.deployment_name == LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1
    assert deployment.version.build_id == "live-research-supervisor-runtime-test-v1"
    assert deployment.use_worker_versioning is False
    assert deployment.default_versioning_behavior == VersioningBehavior.UNSPECIFIED


def test_combined_runtime_keeps_root_and_v2_child_on_distinct_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_worker = object()
    product_truth_worker = object()
    team_worker = object()
    calls: list[tuple[str, object, dict[str, object]]] = []

    def build_root(client: object, **kwargs: object) -> object:
        calls.append(("root", client, kwargs))
        return root_worker

    def build_child(client: object, **kwargs: object) -> object:
        calls.append(("child", client, kwargs))
        return team_worker

    def build_product_truth(client: object, **kwargs: object) -> object:
        calls.append(("product-truth", client, kwargs))
        return product_truth_worker

    monkeypatch.setattr(runtime, "build_live_research_supervisor_worker_v1", build_root)
    monkeypatch.setattr(
        runtime,
        "build_live_research_product_truth_production_worker_v1",
        build_product_truth,
    )
    monkeypatch.setattr(runtime, "build_live_research_team_worker_v2", build_child)
    client = object()
    port = InMemoryLiveResearchTeamRuntimePortV1()

    workers = runtime.build_live_research_runtime_workers_v1(
        client,  # type: ignore[arg-type]
        team_port=port,
        supervisor_build_id="root-build-v1",
        product_truth_build_id="product-truth-build-v1",
        team_build_id="child-build-v2",
    )

    assert workers.workers == (root_worker, product_truth_worker, team_worker)
    assert calls == [
        ("root", client, {"build_id": "root-build-v1"}),
        (
            "product-truth",
            client,
            {"build_id": "product-truth-build-v1"},
        ),
        (
            "child",
            client,
            {
                "port": port,
                "task_queue": LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
                "build_id": "child-build-v2",
            },
        ),
    ]


def test_supervisor_registry_has_bounded_official_read_providers_and_no_customer_write() -> None:
    runtime.assert_live_research_supervisor_registry_v1()
    profile = runtime.LIVE_RESEARCH_SUPERVISOR_RUNTIME_PROFILE_V1

    assert profile.root_task_queue != profile.child_task_queue
    assert profile.product_truth_task_queue == LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1
    assert (
        len({profile.root_task_queue, profile.product_truth_task_queue, profile.child_task_queue})
        == 3
    )
    assert profile.root_activity_names == ()
    assert profile.business_provider_names == (
        "cninfo_official_disclosure_lookup_v1",
        "official_public_document_v2",
    )
    assert profile.catalog_read_provider_names == ("catalog_portfolio_http_v1",)
    assert profile.source_fetch_provider_registered is True
    assert profile.page_provider_registered is False
    assert profile.channel_provider_registered is False
    assert profile.provider_sends_enabled is False
    assert profile.customer_side_effects_enabled is False


def test_combined_runtime_adds_isolated_source_verifier_only_with_explicit_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_worker = object()
    product_truth_worker = object()
    team_worker = object()
    verifier_worker = object()
    verifier_port = object()
    calls: list[tuple[str, object, dict[str, object]]] = []

    def capture(name: str, result: object):
        def build(client: object, **kwargs: object) -> object:
            calls.append((name, client, kwargs))
            return result

        return build

    monkeypatch.setattr(
        runtime,
        "build_live_research_supervisor_worker_v1",
        capture("root", root_worker),
    )
    monkeypatch.setattr(
        runtime,
        "build_live_research_product_truth_production_worker_v1",
        capture("product-truth", product_truth_worker),
    )
    monkeypatch.setattr(
        runtime,
        "build_live_research_team_worker_v2",
        capture("team", team_worker),
    )
    monkeypatch.setattr(
        runtime,
        "build_source_verifier_worker_v3",
        capture("source-verifier", verifier_worker),
    )
    client = object()
    team_port = InMemoryLiveResearchTeamRuntimePortV1()

    workers = runtime.build_live_research_runtime_workers_v1(
        client,  # type: ignore[arg-type]
        team_port=team_port,
        source_verifier_port=verifier_port,  # type: ignore[arg-type]
        source_verifier_build_id="source-verifier-build-v3",
    )

    assert workers.workers == (
        root_worker,
        product_truth_worker,
        team_worker,
        verifier_worker,
    )
    assert calls[-1] == (
        "source-verifier",
        client,
        {
            "port": verifier_port,
            "task_queue": SOURCE_VERIFIER_TASK_QUEUE_V3,
            "build_id": "source-verifier-build-v3",
        },
    )


def test_root_worker_rejects_every_non_root_queue() -> None:
    with pytest.raises(ValueError, match="dedicated root queue"):
        runtime.build_live_research_supervisor_worker_v1(  # type: ignore[arg-type]
            object(),
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )


def test_production_port_factory_requires_and_loads_the_django_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY",
        "test-only-official-receipt-key-at-least-32-bytes",
    )
    port = runtime.build_django_live_research_team_port_v2()

    for method in (
        "admit_run",
        "load_agent_input",
        "persist_agent_proposal",
        "apply_agent_stage",
        "execute_search_stage",
        "record_role_disposition",
        "finalize_run",
    ):
        assert callable(getattr(port, method))


def test_production_command_gate_rejects_offline_function_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime, "llm_provider", lambda: "offline")

    with pytest.raises(
        runtime.LiveResearchApprovedModelRequired,
        match="LIVE_RESEARCH_APPROVED_MODEL_REQUIRED",
    ):
        runtime.assert_approved_live_research_models_v1()


def test_production_command_gate_accepts_dashscope_real_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime, "llm_provider", lambda: "dashscope")
    monkeypatch.setattr(
        runtime,
        "LIVE_RESEARCH_PROPOSAL_AGENTS_V2",
        (SimpleNamespace(model=object()),),
    )
    monkeypatch.setattr(
        runtime,
        "SOURCE_VERIFIER_LIVE_AGENTS_V3",
        (SimpleNamespace(model=object()),),
    )

    runtime.assert_approved_live_research_models_v1()
