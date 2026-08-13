"""Capability-isolated Worker for receipt-bound canonical direct review.

Only four PostgreSQL application Activities and the one-request/no-tool
SourceVerifier Agent are registered.  Search, SourceFetch, target discovery,
page, channel, delivery, and send capabilities are deliberately absent.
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

from .canonical_direct_review_source_verifier_activities import (
    CanonicalDirectReviewRuntimeActivitiesV1,
    CanonicalDirectReviewRuntimePortV1,
)
from .canonical_direct_review_source_verifier_agents import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1,
    canonical_direct_review_source_verifier_agent_v1,
)
from .canonical_direct_review_source_verifier_model_binding import (
    assert_canonical_direct_review_agent_model_v1,
    canonical_direct_review_model_manifest_v1,
)
from .canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_DEPLOYMENT_NAME_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1,
    FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
    PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
)
from .canonical_direct_review_source_verifier_workflows import (
    CanonicalDirectReviewSourceVerifierWorkflowV1,
)
from .llm import LLM_PROVIDER_OFFLINE, llm_provider


@dataclass(frozen=True, slots=True)
class CanonicalDirectReviewRuntimeProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    stage: Literal["RECEIPT_BOUND_DIRECT_REVIEW_PROPOSAL"] = "RECEIPT_BOUND_DIRECT_REVIEW_PROPOSAL"
    workflow_name: str = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1
    task_queue: str = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1
    agent_names: tuple[str, ...] = (CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1,)
    activity_names: tuple[str, ...] = (
        LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
        PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
        FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
        FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    )
    search_provider_names: tuple[str, ...] = ()
    source_fetch_provider_names: tuple[str, ...] = ()
    target_discovery_provider_names: tuple[str, ...] = ()
    page_provider_names: tuple[str, ...] = ()
    channel_provider_names: tuple[str, ...] = ()
    send_provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    model_request_limit: Literal[1] = 1
    qualification_grants_enabled: Literal[False] = False
    page_grants_enabled: Literal[False] = False
    delivery_grants_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


CANONICAL_DIRECT_REVIEW_RUNTIME_PROFILE_V1 = CanonicalDirectReviewRuntimeProfileV1()
_BUILD_SOURCE_NAMES = (
    "growth_runtime/canonical_direct_review_source_verifier_names.py",
    "growth_runtime/canonical_direct_review_source_verifier_contracts.py",
    "growth_runtime/canonical_direct_review_source_verifier_runtime_contracts.py",
    "growth_runtime/canonical_direct_review_source_verifier_agents.py",
    "growth_runtime/canonical_direct_review_source_verifier_model_binding.py",
    "growth_runtime/canonical_direct_review_source_verifier_activities.py",
    "growth_runtime/canonical_direct_review_source_verifier_workflows.py",
    "growth_runtime/canonical_direct_review_source_verifier_django_port.py",
    "growth_runtime/canonical_direct_review_source_verifier_production.py",
    "growth_runtime/canonical_direct_review_source_verifier_runtime.py",
    "market_research/canonical_direct_review_source_verification.py",
    "journeys/canonical_direct_review_application.py",
    "growth_runtime/llm.py",
    "pyproject.toml",
    "uv.lock",
)


def canonical_direct_review_pydantic_ai_plugin_v1() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def assert_canonical_direct_review_runtime_registry_v1() -> None:
    profile = CANONICAL_DIRECT_REVIEW_RUNTIME_PROFILE_V1
    if (
        profile.execution_mode != "LIVE"
        or profile.stage != "RECEIPT_BOUND_DIRECT_REVIEW_PROPOSAL"
        or profile.workflow_name != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1
        or profile.task_queue != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1
        or profile.agent_names != (str(canonical_direct_review_source_verifier_agent_v1.name),)
        or profile.activity_names
        != (
            LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
            PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
            FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
            FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
        )
        or profile.search_provider_names
        or profile.source_fetch_provider_names
        or profile.target_discovery_provider_names
        or profile.page_provider_names
        or profile.channel_provider_names
        or profile.send_provider_names
        or profile.tool_names
        or profile.model_request_limit != 1
        or profile.qualification_grants_enabled
        or profile.page_grants_enabled
        or profile.delivery_grants_enabled
        or profile.customer_side_effects_enabled
    ):
        raise RuntimeError("canonical direct-review Worker capability registry drifted")
    if llm_provider() == LLM_PROVIDER_OFFLINE and not isinstance(
        canonical_direct_review_source_verifier_agent_v1.model,
        FunctionModel,
    ):
        raise RuntimeError("offline direct-review regression requires its FunctionModel")


def canonical_direct_review_build_id_v1() -> str:
    configured = os.environ.get(
        "GROWTH_CANONICAL_DIRECT_REVIEW_RUNTIME_BUILD_ID",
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
    return f"canonical-direct-review-v1-{digest.hexdigest()[:16]}"


async def connect_canonical_direct_review_runtime_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[canonical_direct_review_pydantic_ai_plugin_v1()],
    )


def build_canonical_direct_review_worker_v1(
    client: Client,
    *,
    port: CanonicalDirectReviewRuntimePortV1,
    task_queue: str = CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1:
        raise ValueError("canonical direct-review Worker requires its dedicated task queue")
    provider = llm_provider()
    model_manifest = canonical_direct_review_model_manifest_v1(
        require_approved_live_model=(provider != LLM_PROVIDER_OFFLINE)
    )
    assert_canonical_direct_review_agent_model_v1(
        model_manifest,
        model=canonical_direct_review_source_verifier_agent_v1.model,
        require_approved_live_model=(provider != LLM_PROVIDER_OFFLINE),
    )
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_canonical_direct_review_runtime_registry_v1()
    activities = CanonicalDirectReviewRuntimeActivitiesV1(port)
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[CanonicalDirectReviewSourceVerifierWorkflowV1],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=4,
        max_concurrent_activities=2,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_DEPLOYMENT_NAME_V1,
                build_id=(build_id or canonical_direct_review_build_id_v1()),
            ),
            use_worker_versioning=True,
            default_versioning_behavior=VersioningBehavior.PINNED,
        ),
    )


__all__ = [
    "CANONICAL_DIRECT_REVIEW_RUNTIME_PROFILE_V1",
    "CanonicalDirectReviewRuntimeProfileV1",
    "assert_canonical_direct_review_runtime_registry_v1",
    "build_canonical_direct_review_worker_v1",
    "canonical_direct_review_build_id_v1",
    "canonical_direct_review_pydantic_ai_plugin_v1",
    "connect_canonical_direct_review_runtime_client_v1",
]
