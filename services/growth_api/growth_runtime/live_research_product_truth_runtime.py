"""Isolated Worker factories for the LIVE Catalog product-truth child lane."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from temporalio.client import Client
from temporalio.common import VersioningBehavior, WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .live_research_product_truth_activities import (
    DjangoCatalogLiveResearchProductTruthPortV1,
    LiveResearchProductTruthActivitiesV1,
    LiveResearchProductTruthPortV1,
)
from .live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID_FALLBACK_V1,
    LIVE_RESEARCH_PRODUCT_TRUTH_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
    MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,
)
from .live_research_product_truth_workflows import LiveResearchProductTruthWorkflowV1


@dataclass(frozen=True, slots=True)
class LiveResearchProductTruthRuntimeProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    workflow_name: str = LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1
    task_queue: str = LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1
    activity_names: tuple[str, ...] = (MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,)
    catalog_read_gateway_names: tuple[str, ...] = ("catalog_portfolio_http_v1",)
    search_provider_names: tuple[str, ...] = ()
    source_fetch_provider_names: tuple[str, ...] = ()
    page_provider_names: tuple[str, ...] = ()
    channel_provider_names: tuple[str, ...] = ()
    send_provider_names: tuple[str, ...] = ()
    customer_side_effects_enabled: Literal[False] = False


LIVE_RESEARCH_PRODUCT_TRUTH_RUNTIME_PROFILE_V1 = LiveResearchProductTruthRuntimeProfileV1()
_BUILD_SOURCE_NAMES = (
    "growth_runtime/live_research_official_document_authority.py",
    "growth_runtime/live_research_product_truth_contracts.py",
    "growth_runtime/live_research_product_truth_names.py",
    "growth_runtime/live_research_product_truth_activities.py",
    "growth_runtime/live_research_product_truth_workflows.py",
    "growth_runtime/live_research_product_truth_runtime.py",
    "portfolio/live_operational_services.py",
    "portfolio/http_gateway.py",
    "pyproject.toml",
    "uv.lock",
)


def assert_live_research_product_truth_registry_v1() -> None:
    profile = LIVE_RESEARCH_PRODUCT_TRUTH_RUNTIME_PROFILE_V1
    if (
        profile.execution_mode != "LIVE"
        or profile.execution_profile != "LIVE_SHADOW"
        or profile.workflow_name != LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1
        or profile.task_queue != LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1
        or profile.activity_names != (MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,)
        or profile.catalog_read_gateway_names != ("catalog_portfolio_http_v1",)
        or profile.search_provider_names
        or profile.source_fetch_provider_names
        or profile.page_provider_names
        or profile.channel_provider_names
        or profile.send_provider_names
        or profile.customer_side_effects_enabled
    ):
        raise RuntimeError("LIVE product-truth Worker crossed its Catalog-read-only boundary")


def live_research_product_truth_build_id_v1() -> str:
    configured = os.environ.get(
        "GROWTH_LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID",
        "",
    ).strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for name in _BUILD_SOURCE_NAMES:
        source = service_root / name
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"live-research-product-truth-v1-{digest.hexdigest()[:16]}"


def _build_worker(
    client: Client,
    *,
    port: LiveResearchProductTruthPortV1,
    task_queue: str,
    build_id: str | None,
) -> Worker:
    if task_queue != LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1:
        raise ValueError("LIVE product-truth Worker requires its dedicated task queue")
    assert_live_research_product_truth_registry_v1()
    activities = LiveResearchProductTruthActivitiesV1(port)
    resolved_build_id = (build_id or live_research_product_truth_build_id_v1()).strip()
    if not resolved_build_id:
        resolved_build_id = LIVE_RESEARCH_PRODUCT_TRUTH_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[LiveResearchProductTruthWorkflowV1],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=2,
        graceful_shutdown_timeout=timedelta(seconds=15),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=LIVE_RESEARCH_PRODUCT_TRUTH_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=False,
            default_versioning_behavior=VersioningBehavior.UNSPECIFIED,
        ),
    )


def build_live_research_product_truth_production_worker_v1(
    client: Client,
    *,
    task_queue: str = LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    """Formal factory: always constructs the Django + signed Catalog HTTP port."""

    return _build_worker(
        client,
        port=DjangoCatalogLiveResearchProductTruthPortV1(),
        task_queue=task_queue,
        build_id=build_id,
    )


def build_live_research_product_truth_test_worker_v1(
    client: Client,
    *,
    injected_port: LiveResearchProductTruthPortV1,
    task_queue: str = LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    """Explicit test-only factory; production callers cannot inject a fixture port."""

    return _build_worker(
        client,
        port=injected_port,
        task_queue=task_queue,
        build_id=build_id,
    )


__all__ = [
    "LIVE_RESEARCH_PRODUCT_TRUTH_RUNTIME_PROFILE_V1",
    "assert_live_research_product_truth_registry_v1",
    "build_live_research_product_truth_production_worker_v1",
    "build_live_research_product_truth_test_worker_v1",
    "live_research_product_truth_build_id_v1",
]
