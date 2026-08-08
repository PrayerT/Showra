"""Dedicated Worker construction for Slice 2 portfolio OFFLINE_REPLAY."""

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
from pydantic_ai.models.test import TestModel
from temporalio.client import Client
from temporalio.common import WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .portfolio_activities import PortfolioRuntimeActivitiesV1, PortfolioRuntimePortV1
from .portfolio_agents import PORTFOLIO_OFFLINE_AGENTS
from .portfolio_names import (
    GROWTH_LEAD_AGENT_V1,
    MARKET_RESEARCHER_AGENT_V1,
    PORTFOLIO_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1,
    PORTFOLIO_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
    PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1,
    PORTFOLIO_STRATEGIST_AGENT_V1,
    RISK_REVIEWER_AGENT_V1,
)
from .portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow


@dataclass(frozen=True, slots=True)
class PortfolioOfflineReplayProfileV1:
    execution_mode: Literal["DRY_RUN"] = "DRY_RUN"
    execution_profile: Literal["OFFLINE_REPLAY"] = "OFFLINE_REPLAY"
    scenario_required: Literal[True] = True
    agent_names: tuple[str, ...] = (
        PORTFOLIO_STRATEGIST_AGENT_V1,
        MARKET_RESEARCHER_AGENT_V1,
        RISK_REVIEWER_AGENT_V1,
        GROWTH_LEAD_AGENT_V1,
    )
    provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    customer_side_effects_enabled: Literal[False] = False
    hypothesis_application_enabled: Literal[False] = False
    state_transition_enabled: Literal[False] = False
    budget_mutation_enabled: Literal[False] = False


PORTFOLIO_OFFLINE_REPLAY_PROFILE = PortfolioOfflineReplayProfileV1()
PORTFOLIO_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES = (
    "audit",
    "common",
    "config",
    "growth_runtime",
    "organizations",
    "portfolio",
    "team_runtime",
    "teams",
)


def portfolio_pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _portfolio_build_sources(service_root: Path) -> tuple[Path, ...]:
    sources = {
        source
        for package_name in PORTFOLIO_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES
        for source in (service_root / package_name).rglob("*.py")
    }
    sources.update({service_root / "pyproject.toml", service_root / "uv.lock"})
    return tuple(sorted(sources, key=lambda source: source.relative_to(service_root).as_posix()))


def portfolio_offline_replay_build_id() -> str:
    configured = os.environ.get("GROWTH_PORTFOLIO_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _portfolio_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    source_hash = digest.hexdigest()[:16]
    return f"slice2-portfolio-{source_hash}"


async def connect_portfolio_runtime_client(
    *,
    address: str,
    namespace: str,
) -> Client:
    """Connect a client carrying only the portfolio PydanticAI codec plugin."""

    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[portfolio_pydantic_ai_plugin()],
    )


def assert_portfolio_offline_replay_registry() -> None:
    profile = PORTFOLIO_OFFLINE_REPLAY_PROFILE
    actual_agent_names = tuple(str(agent.name) for agent in PORTFOLIO_OFFLINE_AGENTS)
    if profile.execution_mode != "DRY_RUN" or profile.execution_profile != "OFFLINE_REPLAY":
        raise RuntimeError("portfolio Worker must remain DRY_RUN/OFFLINE_REPLAY")
    if actual_agent_names != profile.agent_names:
        raise RuntimeError("portfolio Worker roster does not match the fixed four-role profile")
    if profile.provider_names or profile.tool_names:
        raise RuntimeError("portfolio OFFLINE_REPLAY cannot register tools or providers")
    if (
        profile.customer_side_effects_enabled
        or profile.hypothesis_application_enabled
        or profile.state_transition_enabled
        or profile.budget_mutation_enabled
    ):
        raise RuntimeError("portfolio OFFLINE_REPLAY contains a forbidden write capability")
    unsafe_agents = [
        str(agent.name)
        for agent in PORTFOLIO_OFFLINE_AGENTS
        if not isinstance(agent.model, (TestModel, FunctionModel))
    ]
    if unsafe_agents:
        raise RuntimeError(
            "portfolio OFFLINE_REPLAY only accepts TestModel/FunctionModel agents: "
            + ", ".join(unsafe_agents)
        )


def build_portfolio_offline_replay_worker(
    client: Client,
    *,
    port: PortfolioRuntimePortV1,
    task_queue: str = PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if not task_queue.strip():
        raise ValueError("task_queue must not be empty")
    models.ALLOW_MODEL_REQUESTS = False
    assert_portfolio_offline_replay_registry()
    activities = PortfolioRuntimeActivitiesV1(port)
    resolved_build_id = (build_id or portfolio_offline_replay_build_id()).strip()
    if not resolved_build_id:
        resolved_build_id = PORTFOLIO_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[PortfolioOfflineReplayTeamRunWorkflow],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=PORTFOLIO_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
        ),
    )
