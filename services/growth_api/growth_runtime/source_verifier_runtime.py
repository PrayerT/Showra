"""Dedicated Worker construction for the SourceVerifier V3 proposal stage.

This Worker has no business Search, SourceFetch, page, channel, or send
capability.  It can only load an already receipt-verified evidence index
through its injected application port, run the bounded SourceVerifier model
Activity (which may call the separately approved LLM endpoint), persist the
proposal, and request deterministic application.  Production source network
and domain-write gates remain separate and fail closed.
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

from .llm import LLM_PROVIDER_OFFLINE, llm_provider
from .source_verifier_activities import (
    SourceVerifierRuntimeActivitiesV3,
    SourceVerifierRuntimePortV3,
)
from .source_verifier_agents import SOURCE_VERIFIER_LIVE_AGENTS_V3
from .source_verifier_names import (
    SOURCE_VERIFIER_AGENT_V3,
    SOURCE_VERIFIER_BUILD_ID_FALLBACK_V3,
    SOURCE_VERIFIER_DEPLOYMENT_NAME_V3,
    SOURCE_VERIFIER_TASK_QUEUE_V3,
)
from .source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3


@dataclass(frozen=True, slots=True)
class SourceVerifierProposalStageProfileV3:
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SOURCE_VERIFICATION"] = "LIVE_SOURCE_VERIFICATION"
    stage: Literal["RECEIPT_VERIFIED_EVIDENCE_PROPOSAL"] = "RECEIPT_VERIFIED_EVIDENCE_PROPOSAL"
    agent_names: tuple[str, ...] = (SOURCE_VERIFIER_AGENT_V3,)
    business_provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    customer_side_effects_enabled: Literal[False] = False
    business_network_access_enabled: Literal[False] = False
    model_activity_enabled: Literal[True] = True
    qualification_grants_enabled: Literal[False] = False
    domain_writes_enabled: Literal[False] = False


SOURCE_VERIFIER_PROPOSAL_STAGE_PROFILE_V3 = SourceVerifierProposalStageProfileV3()
SOURCE_VERIFIER_LOCAL_SOURCE_PACKAGES_V3 = (
    "growth_runtime",
    "market_research",
    "organizations",
    "providers",
    "team_runtime",
    "teams",
)


def source_verifier_pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _source_verifier_build_sources(service_root: Path) -> tuple[Path, ...]:
    sources = {
        source
        for package_name in SOURCE_VERIFIER_LOCAL_SOURCE_PACKAGES_V3
        for source in (service_root / package_name).rglob("*.py")
    }
    sources.update({service_root / "pyproject.toml", service_root / "uv.lock"})
    return tuple(sorted(sources, key=lambda source: source.relative_to(service_root).as_posix()))


def source_verifier_build_id_v3() -> str:
    configured = os.environ.get("GROWTH_SOURCE_VERIFIER_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _source_verifier_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"source-verifier-v3-{digest.hexdigest()[:16]}"


async def connect_source_verifier_runtime_client(*, address: str, namespace: str) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[source_verifier_pydantic_ai_plugin()],
    )


def assert_source_verifier_proposal_stage_registry_v3() -> None:
    profile = SOURCE_VERIFIER_PROPOSAL_STAGE_PROFILE_V3
    actual_names = tuple(str(agent.name) for agent in SOURCE_VERIFIER_LIVE_AGENTS_V3)
    if (
        profile.execution_mode != "LIVE"
        or profile.execution_profile != "LIVE_SOURCE_VERIFICATION"
        or profile.stage != "RECEIPT_VERIFIED_EVIDENCE_PROPOSAL"
        or actual_names != profile.agent_names
        or profile.business_provider_names
        or profile.tool_names
        or profile.customer_side_effects_enabled
        or profile.business_network_access_enabled
        or not profile.model_activity_enabled
        or profile.qualification_grants_enabled
        or profile.domain_writes_enabled
    ):
        raise RuntimeError("SourceVerifier Worker crossed its proposal-only capability boundary")
    if llm_provider() == LLM_PROVIDER_OFFLINE and any(
        not isinstance(agent.model, FunctionModel) for agent in SOURCE_VERIFIER_LIVE_AGENTS_V3
    ):
        raise RuntimeError("offline SourceVerifier regression accepts only FunctionModel agents")


def build_source_verifier_worker_v3(
    client: Client,
    *,
    port: SourceVerifierRuntimePortV3,
    task_queue: str = SOURCE_VERIFIER_TASK_QUEUE_V3,
    build_id: str | None = None,
) -> Worker:
    if not task_queue.strip():
        raise ValueError("task_queue must not be empty")
    provider = llm_provider()
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_source_verifier_proposal_stage_registry_v3()
    activities = SourceVerifierRuntimeActivitiesV3(port)
    resolved_build_id = (build_id or source_verifier_build_id_v3()).strip()
    if not resolved_build_id:
        resolved_build_id = SOURCE_VERIFIER_BUILD_ID_FALLBACK_V3
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[SourceVerifierLiveTeamRunWorkflowV3],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=SOURCE_VERIFIER_DEPLOYMENT_NAME_V3,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=False,
            default_versioning_behavior=VersioningBehavior.UNSPECIFIED,
        ),
    )


__all__ = [
    "SOURCE_VERIFIER_PROPOSAL_STAGE_PROFILE_V3",
    "assert_source_verifier_proposal_stage_registry_v3",
    "build_source_verifier_worker_v3",
    "connect_source_verifier_runtime_client",
    "source_verifier_build_id_v3",
    "source_verifier_pydantic_ai_plugin",
]
