"""Isolated Worker construction for qualified-Journey page content.

This registry deliberately exposes two subject-separated Workflows, nine
application Activities, and two no-tool ContentSpecialists.  Search,
SourceFetch, channel, delivery, and send providers are not imported or
registered by this runtime.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic_ai import models
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.models.function import FunctionModel
from temporalio.client import Client
from temporalio.common import VersioningBehavior, WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .controlled_private_page_content_activities import (
    ControlledPrivatePageContentActivitiesV1,
    ControlledPrivatePageContentRuntimePortV1,
)
from .controlled_private_page_content_agents import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    controlled_private_page_content_specialist_agent_v1,
)
from .controlled_private_page_content_names import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1,
    FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
)
from .controlled_private_page_content_workflows import (
    ControlledPrivatePageContentWorkflowV1,
)
from .controlled_private_page_model_manifest import (
    controlled_private_page_model_manifest_hash_v1,
    current_controlled_private_page_model_manifest_v1,
)
from .live_page_content_activities import (
    LivePageContentRuntimeActivitiesV1,
    LivePageContentRuntimePortV1,
)
from .live_page_content_agents import (
    LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    live_page_content_specialist_agent_v1,
)
from .live_page_content_names import (
    FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LIVE_PAGE_CONTENT_BUILD_ID_FALLBACK_V1,
    LIVE_PAGE_CONTENT_DEPLOYMENT_NAME_V1,
    LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
    LIVE_PAGE_CONTENT_WORKFLOW_V1,
    LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
    PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
)
from .live_page_content_workflows import LivePageContentWorkflowV1
from .llm import LLM_PROVIDER_OFFLINE, llm_provider


@dataclass(frozen=True, slots=True)
class LivePageContentRuntimeProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    stage: Literal["QUALIFIED_JOURNEY_PRIVATE_PAGE"] = "QUALIFIED_JOURNEY_PRIVATE_PAGE"
    workflow_name: str = LIVE_PAGE_CONTENT_WORKFLOW_V1
    controlled_workflow_name: str = CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1
    task_queue: str = LIVE_PAGE_CONTENT_TASK_QUEUE_V1
    agent_names: tuple[str, ...] = (
        LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
        CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    )
    activity_names: tuple[str, ...] = (
        LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
        PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
        MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
        FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
        FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
        LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
        PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
        MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
        FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    )
    search_provider_names: tuple[str, ...] = ()
    source_fetch_provider_names: tuple[str, ...] = ()
    channel_provider_names: tuple[str, ...] = ()
    send_provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    model_activity_enabled: Literal[True] = True
    private_page_materialization_enabled: Literal[True] = True
    public_page_publish_enabled: Literal[False] = False
    provider_send_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1 = LivePageContentRuntimeProfileV1()
_BUILD_SOURCE_NAMES = (
    "growth_runtime/live_page_content_names.py",
    "growth_runtime/live_page_content_contracts.py",
    "growth_runtime/live_page_content_agents.py",
    "growth_runtime/live_page_content_runtime_contracts.py",
    "growth_runtime/live_page_content_activities.py",
    "growth_runtime/live_page_content_workflows.py",
    "growth_runtime/live_page_content_django_port.py",
    "growth_runtime/live_page_content_production.py",
    "growth_runtime/live_page_content_dispatcher.py",
    "growth_runtime/tasks.py",
    "growth_runtime/management/commands/run_growth_live_page_content_worker.py",
    "growth_runtime/live_page_content_runtime.py",
    "growth_runtime/controlled_private_page_content_names.py",
    "growth_runtime/controlled_private_page_content_contracts.py",
    "growth_runtime/controlled_private_page_content_agents.py",
    "growth_runtime/controlled_private_page_model_manifest.py",
    "growth_runtime/controlled_private_page_content_activities.py",
    "growth_runtime/controlled_private_page_content_workflows.py",
    "growth_runtime/controlled_private_page_content_production.py",
    "journeys/controlled_private_page_content_services.py",
    "journeys/controlled_private_page_services.py",
    "journeys/live_page_services.py",
    "providers/contracts.py",
    "providers/catalog_showra_page.py",
    "growth_runtime/llm.py",
    "pyproject.toml",
    "uv.lock",
)


def live_page_content_pydantic_ai_plugin_v1() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def assert_live_page_content_runtime_registry_v1() -> None:
    profile = LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1
    actual_agent_names = (
        str(live_page_content_specialist_agent_v1.name),
        str(controlled_private_page_content_specialist_agent_v1.name),
    )
    if (
        profile.execution_mode != "LIVE"
        or profile.stage != "QUALIFIED_JOURNEY_PRIVATE_PAGE"
        or profile.workflow_name != LIVE_PAGE_CONTENT_WORKFLOW_V1
        or profile.controlled_workflow_name != CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1
        or profile.task_queue != LIVE_PAGE_CONTENT_TASK_QUEUE_V1
        or actual_agent_names != profile.agent_names
        or profile.activity_names
        != (
            LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
            PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
            MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
            FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
            FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
            LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
            PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
            MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
            FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
        )
        or profile.search_provider_names
        or profile.source_fetch_provider_names
        or profile.channel_provider_names
        or profile.send_provider_names
        or profile.tool_names
        or not profile.model_activity_enabled
        or not profile.private_page_materialization_enabled
        or profile.public_page_publish_enabled
        or profile.provider_send_enabled
        or profile.customer_side_effects_enabled
    ):
        raise RuntimeError("LIVE page-content Worker crossed its dedicated capability boundary")
    if llm_provider() == LLM_PROVIDER_OFFLINE and any(
        not isinstance(agent.model, FunctionModel)
        for agent in (
            live_page_content_specialist_agent_v1,
            controlled_private_page_content_specialist_agent_v1,
        )
    ):
        raise RuntimeError("offline page-content regression accepts only a FunctionModel Agent")
    manifest = current_controlled_private_page_model_manifest_v1()
    if (
        getattr(controlled_private_page_content_specialist_agent_v1.model, "model_name", "")
        != manifest.model_name
    ):
        raise RuntimeError("controlled PageCase Agent model drifted from its exact manifest")


def live_page_content_build_id_v1() -> str:
    configured = os.environ.get("GROWTH_LIVE_PAGE_CONTENT_RUNTIME_BUILD_ID", "").strip()
    manifest_hash = controlled_private_page_model_manifest_hash_v1(
        current_controlled_private_page_model_manifest_v1()
    )
    if configured:
        return f"{configured[:220]}-model-{manifest_hash[:12]}"
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for name in _BUILD_SOURCE_NAMES:
        source = service_root / name
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    digest.update(manifest_hash.encode())
    return f"live-page-content-v1-{digest.hexdigest()[:16]}"


async def connect_live_page_content_runtime_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[live_page_content_pydantic_ai_plugin_v1()],
    )


def build_live_page_content_worker_v1(
    client: Client,
    *,
    port: LivePageContentRuntimePortV1,
    controlled_page_port: ControlledPrivatePageContentRuntimePortV1 | None = None,
    task_queue: str = LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_PAGE_CONTENT_TASK_QUEUE_V1:
        raise ValueError("LIVE page-content Worker requires its dedicated task queue")
    provider = llm_provider()
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_live_page_content_runtime_registry_v1()
    activities = LivePageContentRuntimeActivitiesV1(port)
    workflows: list[type] = [LivePageContentWorkflowV1]
    registered_activities = list(activities.registered_activities)
    if controlled_page_port is not None:
        controlled_activities = ControlledPrivatePageContentActivitiesV1(controlled_page_port)
        workflows.append(ControlledPrivatePageContentWorkflowV1)
        registered_activities.extend(controlled_activities.registered_activities)
        if (
            str(controlled_private_page_content_specialist_agent_v1.name)
            != CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1
        ):
            raise RuntimeError("controlled PageCase ContentSpecialist registry drifted")
    resolved_build_id = (build_id or live_page_content_build_id_v1()).strip()
    if not resolved_build_id:
        resolved_build_id = LIVE_PAGE_CONTENT_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=workflows,
        activities=registered_activities,
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=LIVE_PAGE_CONTENT_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
            default_versioning_behavior=VersioningBehavior.PINNED,
        ),
    )


__all__ = [
    "LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1",
    "assert_live_page_content_runtime_registry_v1",
    "build_live_page_content_worker_v1",
    "connect_live_page_content_runtime_client_v1",
    "live_page_content_build_id_v1",
    "live_page_content_pydantic_ai_plugin_v1",
]
