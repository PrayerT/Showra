"""Isolated Worker construction for the downstream-target lane.

This registry deliberately exposes one Workflow, one application Activity, and
one no-tool downstream-match agent.  Search, SourceFetch, channel, delivery, and
send providers are not imported or registered by this runtime.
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

from .downstream_match import (
    DOWNSTREAM_MATCH_AGENT_V1,
    downstream_match_agent_v1,
)
from .downstream_target_activities import (
    DownstreamTargetRuntimeActivitiesV1,
    DownstreamTargetRuntimePortV1,
)
from .downstream_target_names import (
    DOWNSTREAM_TARGET_BUILD_ID_FALLBACK_V1,
    DOWNSTREAM_TARGET_DEPLOYMENT_NAME_V1,
    DOWNSTREAM_TARGET_TASK_QUEUE_V1,
    DOWNSTREAM_TARGET_WORKFLOW_V1,
    EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
)
from .downstream_target_workflows import DownstreamTargetWorkflowV1
from .llm import LLM_PROVIDER_OFFLINE, llm_provider


@dataclass(frozen=True, slots=True)
class DownstreamTargetRuntimeProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    stage: Literal["DOWNSTREAM_TARGET_DISCOVERY"] = "DOWNSTREAM_TARGET_DISCOVERY"
    workflow_name: str = DOWNSTREAM_TARGET_WORKFLOW_V1
    task_queue: str = DOWNSTREAM_TARGET_TASK_QUEUE_V1
    agent_names: tuple[str, ...] = (DOWNSTREAM_MATCH_AGENT_V1,)
    activity_names: tuple[str, ...] = (
        FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
        EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    )
    search_provider_names: tuple[str, ...] = ()
    source_fetch_provider_names: tuple[str, ...] = ()
    channel_provider_names: tuple[str, ...] = ()
    send_provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    model_activity_enabled: Literal[True] = True
    provider_send_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


DOWNSTREAM_TARGET_RUNTIME_PROFILE_V1 = DownstreamTargetRuntimeProfileV1()
_BUILD_SOURCE_NAMES = (
    "growth_runtime/downstream_target_names.py",
    "growth_runtime/downstream_target_contracts.py",
    "growth_runtime/downstream_match.py",
    "growth_runtime/downstream_target_activities.py",
    "growth_runtime/downstream_target_workflows.py",
    "growth_runtime/downstream_target_runtime.py",
    "market_research/b2b_directory_parse.py",
    "providers/contracts.py",
    "providers/b2b_directory.py",
    "providers/pii_safety.py",
    "providers/network_egress.py",
    "growth_runtime/llm.py",
    "pyproject.toml",
    "uv.lock",
)


def downstream_target_pydantic_ai_plugin_v1() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def assert_downstream_target_runtime_registry_v1() -> None:
    profile = DOWNSTREAM_TARGET_RUNTIME_PROFILE_V1
    actual_agent_names = (str(downstream_match_agent_v1.name),)
    if (
        profile.execution_mode != "LIVE"
        or profile.stage != "DOWNSTREAM_TARGET_DISCOVERY"
        or profile.workflow_name != DOWNSTREAM_TARGET_WORKFLOW_V1
        or profile.task_queue != DOWNSTREAM_TARGET_TASK_QUEUE_V1
        or actual_agent_names != profile.agent_names
        or profile.activity_names
        != (FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1, EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1)
        or profile.search_provider_names
        or profile.source_fetch_provider_names
        or profile.channel_provider_names
        or profile.send_provider_names
        or profile.tool_names
        or not profile.model_activity_enabled
        or profile.provider_send_enabled
        or profile.customer_side_effects_enabled
    ):
        raise RuntimeError("downstream-target Worker crossed its dedicated capability boundary")
    if llm_provider() == LLM_PROVIDER_OFFLINE and not isinstance(
        downstream_match_agent_v1.model, FunctionModel
    ):
        raise RuntimeError(
            "offline downstream-target regression accepts only a FunctionModel Agent"
        )


def downstream_target_build_id_v1() -> str:
    configured = os.environ.get("GROWTH_DOWNSTREAM_TARGET_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return f"{configured[:240]}"
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for name in _BUILD_SOURCE_NAMES:
        source = service_root / name
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"downstream-target-v1-{digest.hexdigest()[:16]}"


async def connect_downstream_target_runtime_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[downstream_target_pydantic_ai_plugin_v1()],
    )


def build_downstream_target_worker_v1(
    client: Client,
    *,
    port: DownstreamTargetRuntimePortV1,
    task_queue: str = DOWNSTREAM_TARGET_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != DOWNSTREAM_TARGET_TASK_QUEUE_V1:
        raise ValueError("downstream-target Worker requires its dedicated task queue")
    provider = llm_provider()
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_downstream_target_runtime_registry_v1()
    activities = DownstreamTargetRuntimeActivitiesV1(port)
    resolved_build_id = (build_id or downstream_target_build_id_v1()).strip()
    if not resolved_build_id:
        resolved_build_id = DOWNSTREAM_TARGET_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[DownstreamTargetWorkflowV1],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=DOWNSTREAM_TARGET_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
            default_versioning_behavior=VersioningBehavior.PINNED,
        ),
    )


__all__ = [
    "DOWNSTREAM_TARGET_RUNTIME_PROFILE_V1",
    "assert_downstream_target_runtime_registry_v1",
    "build_downstream_target_worker_v1",
    "connect_downstream_target_runtime_client_v1",
    "downstream_target_build_id_v1",
    "downstream_target_pydantic_ai_plugin_v1",
]
