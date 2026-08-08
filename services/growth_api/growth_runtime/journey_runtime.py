"""Dedicated Worker construction for Slice 3 Journey OFFLINE_REPLAY."""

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
from temporalio.common import WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_SEARCH_PROVIDER_ID,
)

from .journey_activities import JourneyRuntimeActivitiesV1, JourneyRuntimePortV1
from .journey_activities_v2 import (
    ProgramJourneyRuntimeActivitiesV2,
    ProgramJourneyRuntimePortV2,
)
from .journey_agents import JOURNEY_OFFLINE_AGENTS
from .journey_agents_v2 import PROGRAM_JOURNEY_OFFLINE_AGENTS_V2
from .journey_names import (
    ACCOUNT_RESEARCHER_AGENT_V1,
    CONTENT_SPECIALIST_AGENT_V1,
    ENGAGEMENT_AGENT_V1,
    EXPERIMENT_MANAGER_AGENT_V1,
    JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1,
    JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
    JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V1,
    PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    PROGRAM_ENGAGEMENT_AGENT_V2,
    PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
    PROGRAM_JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V2,
    PROGRAM_JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V2,
    PROGRAM_JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V2,
    PROGRAM_OUTCOME_AGENT_V2,
)
from .journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from .journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow


@dataclass(frozen=True, slots=True)
class JourneyOfflineReplayProfileV1:
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_required: Literal[True] = True
    agent_names: tuple[str, ...] = (
        ACCOUNT_RESEARCHER_AGENT_V1,
        CONTENT_SPECIALIST_AGENT_V1,
        EXPERIMENT_MANAGER_AGENT_V1,
        ENGAGEMENT_AGENT_V1,
    )
    provider_names: tuple[str, ...] = (
        SIMULATION_SEARCH_PROVIDER_ID,
        SIMULATION_PAGE_PROVIDER_ID,
        SIMULATION_CHANNEL_PROVIDER_ID,
        SIMULATION_EVENT_PROVIDER_ID,
    )
    tool_names: tuple[str, ...] = ()
    customer_side_effects_enabled: Literal[False] = False
    live_credentials_loaded: Literal[False] = False


JOURNEY_OFFLINE_REPLAY_PROFILE = JourneyOfflineReplayProfileV1()


@dataclass(frozen=True, slots=True)
class ProgramJourneyOfflineReplayProfileV2:
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    parent_kind: Literal["GROWTH_PROGRAM"] = "GROWTH_PROGRAM"
    scenario_required: Literal[True] = True
    agent_names: tuple[str, ...] = (
        PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
        PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
        PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
        PROGRAM_ENGAGEMENT_AGENT_V2,
        PROGRAM_OUTCOME_AGENT_V2,
    )
    provider_names: tuple[str, ...] = (
        SIMULATION_SEARCH_PROVIDER_ID,
        SIMULATION_PAGE_PROVIDER_ID,
        SIMULATION_CHANNEL_PROVIDER_ID,
        SIMULATION_EVENT_PROVIDER_ID,
    )
    tool_names: tuple[str, ...] = ()
    customer_side_effects_enabled: Literal[False] = False
    live_credentials_loaded: Literal[False] = False


PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE = ProgramJourneyOfflineReplayProfileV2()
JOURNEY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES = (
    "audit",
    "common",
    "experiments",
    "growth_runtime",
    "journeys",
    "organizations",
    "portfolio",
    "providers",
    "team_runtime",
    "teams",
)


def journey_pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _journey_build_sources(service_root: Path) -> tuple[Path, ...]:
    sources = {
        source
        for package_name in JOURNEY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES
        for source in (service_root / package_name).rglob("*.py")
    }
    sources.update({service_root / "pyproject.toml", service_root / "uv.lock"})
    return tuple(sorted(sources, key=lambda source: source.relative_to(service_root).as_posix()))


def journey_offline_replay_build_id() -> str:
    configured = os.environ.get("GROWTH_JOURNEY_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _journey_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"slice3-journey-{digest.hexdigest()[:16]}"


def program_journey_offline_replay_build_id() -> str:
    configured = os.environ.get("GROWTH_PROGRAM_JOURNEY_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _journey_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"slice4-program-journey-{digest.hexdigest()[:16]}"


async def connect_journey_runtime_client(*, address: str, namespace: str) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[journey_pydantic_ai_plugin()],
    )


def assert_journey_offline_replay_registry() -> None:
    profile = JOURNEY_OFFLINE_REPLAY_PROFILE
    actual_names = tuple(str(agent.name) for agent in JOURNEY_OFFLINE_AGENTS)
    if (
        profile.execution_mode != "DRY_RUN"
        or profile.execution_profile != "OFFLINE_REPLAY"
        or actual_names != profile.agent_names
        or len(profile.provider_names) != 4
        or profile.tool_names
        or profile.customer_side_effects_enabled
        or profile.live_credentials_loaded
    ):
        raise RuntimeError("journey Worker profile crossed its OFFLINE_REPLAY boundary")
    if any(not isinstance(agent.model, FunctionModel) for agent in JOURNEY_OFFLINE_AGENTS):
        raise RuntimeError("journey OFFLINE_REPLAY accepts only FunctionModel agents")


def assert_program_journey_offline_replay_registry() -> None:
    profile = PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE
    actual_names = tuple(str(agent.name) for agent in PROGRAM_JOURNEY_OFFLINE_AGENTS_V2)
    if (
        profile.execution_mode != "DRY_RUN"
        or profile.execution_profile != "OFFLINE_REPLAY"
        or profile.parent_kind != "GROWTH_PROGRAM"
        or actual_names != profile.agent_names
        or len(profile.provider_names) != 4
        or profile.tool_names
        or profile.customer_side_effects_enabled
        or profile.live_credentials_loaded
    ):
        raise RuntimeError("program journey Worker crossed its OFFLINE_REPLAY boundary")
    if any(
        not isinstance(agent.model, FunctionModel) for agent in PROGRAM_JOURNEY_OFFLINE_AGENTS_V2
    ):
        raise RuntimeError("program journey OFFLINE_REPLAY accepts only FunctionModel agents")


def build_journey_offline_replay_worker(
    client: Client,
    *,
    port: JourneyRuntimePortV1,
    task_queue: str = JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if not task_queue.strip():
        raise ValueError("task_queue must not be empty")
    models.ALLOW_MODEL_REQUESTS = False
    assert_journey_offline_replay_registry()
    activities = JourneyRuntimeActivitiesV1(port)
    resolved_build_id = (build_id or journey_offline_replay_build_id()).strip()
    if not resolved_build_id:
        resolved_build_id = JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[JourneyOfflineReplayTeamRunWorkflow],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
        ),
    )


def build_program_journey_offline_replay_worker(
    client: Client,
    *,
    port: ProgramJourneyRuntimePortV2,
    task_queue: str = PROGRAM_JOURNEY_OFFLINE_REPLAY_TASK_QUEUE_V2,
    build_id: str | None = None,
) -> Worker:
    """Build the isolated v2 Worker while the Django adapter is integrated."""

    if not task_queue.strip():
        raise ValueError("task_queue must not be empty")
    models.ALLOW_MODEL_REQUESTS = False
    assert_program_journey_offline_replay_registry()
    activities = ProgramJourneyRuntimeActivitiesV2(port)
    resolved_build_id = (build_id or program_journey_offline_replay_build_id()).strip()
    if not resolved_build_id:
        resolved_build_id = PROGRAM_JOURNEY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V2
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[ProgramJourneyOfflineReplayTeamRunWorkflow],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=PROGRAM_JOURNEY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V2,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
        ),
    )
