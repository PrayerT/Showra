"""Minimal pinned Worker for recovering one legacy LIVE research root history.

This module is intentionally independent from ``live_research_supervisor_runtime``.
The production runtime imports model, Provider, Django-port, ProductTruth, Team,
and SourceVerifier worker construction.  A compatibility process must expose none
of those capabilities: it only replays the existing root Workflow so operators
can query it and deliver its normal STOP signal.
"""

from __future__ import annotations

import importlib
import re
from datetime import timedelta
from types import ModuleType
from typing import Any

from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import Client
from temporalio.common import VersioningBehavior, WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)

_PINNED_SUPERVISOR_BUILD_ID_V1 = re.compile(r"^live-research-supervisor-v1-[a-f0-9]{16}$")


class LiveResearchCompatibilityConfigurationError(ValueError):
    """The recovery launcher was not bound to an exact released root build."""


def require_pinned_supervisor_build_id_v1(build_id: object) -> str:
    """Accept only an explicit source-hashed Supervisor V1 build identifier."""

    if not isinstance(build_id, str) or not _PINNED_SUPERVISOR_BUILD_ID_V1.fullmatch(build_id):
        raise LiveResearchCompatibilityConfigurationError(
            "an explicit pinned LIVE research Supervisor V1 build ID is required"
        )
    return build_id


async def connect_live_research_supervisor_compatibility_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    """Connect with the historical Pydantic converter, without business ports."""

    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[PydanticAIPlugin()],
    )


def _definition_only_model(fallback: Any) -> Any:
    """Keep Workflow imports offline without consulting any Provider credential."""

    return fallback


def _load_supervisor_workflow_definition_v1() -> type[Any]:
    """Import the frozen root definition without resolving a business model.

    The shared Supervisor module necessarily imports child Workflow definitions
    because their typed ``run`` methods are embedded in the root's deterministic
    command code.  Those definitions import Agent declarations.  Temporarily
    replacing ``real_model_or`` prevents that declaration import from inspecting
    LIVE model configuration or credentials.  The compatibility Worker never
    registers the child definitions or their generated model Activities.

    This launcher is a dedicated single-purpose process, and this import occurs
    synchronously before the Worker starts polling.  The original resolver is
    restored even when the definition import fails.
    """

    llm_module = importlib.import_module("growth_runtime.llm")
    original_resolver = llm_module.real_model_or
    llm_module.real_model_or = _definition_only_model
    try:
        workflow_module: ModuleType = importlib.import_module(
            "growth_runtime.live_research_supervisor_workflows"
        )
    finally:
        llm_module.real_model_or = original_resolver
    return workflow_module.LiveResearchSupervisorWorkflowV1


def build_live_research_supervisor_compatibility_worker_v1(
    client: Client,
    *,
    build_id: str,
    task_queue: str = LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
) -> Worker:
    """Build exactly one versioned root poller and zero Activity pollers."""

    resolved_build_id = require_pinned_supervisor_build_id_v1(build_id)
    if task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1:
        raise LiveResearchCompatibilityConfigurationError(
            "the compatibility Worker requires the stable Supervisor root queue"
        )
    supervisor_workflow = _load_supervisor_workflow_definition_v1()
    return Worker(
        client,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        workflows=[supervisor_workflow],
        activities=[],
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=1,
        max_concurrent_activities=1,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
            default_versioning_behavior=VersioningBehavior.PINNED,
        ),
    )


__all__ = [
    "LiveResearchCompatibilityConfigurationError",
    "build_live_research_supervisor_compatibility_worker_v1",
    "connect_live_research_supervisor_compatibility_client_v1",
    "require_pinned_supervisor_build_id_v1",
]
