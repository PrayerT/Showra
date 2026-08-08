"""One bounded OFFLINE_REPLAY Worker for a complete company growth team.

The persisted task queue keeps its Slice 2 value for Temporal compatibility,
but the poller now registers both four-role Workflow bundles.  This prevents
two deployments from competing for one company's active RuntimeBinding while
preserving the separate, replay-stable Workflow and Activity names.
"""

from __future__ import annotations

import hashlib
import os
from datetime import timedelta
from pathlib import Path

from pydantic_ai import models
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import Client
from temporalio.common import WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .autopilot_activities import AutopilotRuntimeActivitiesV1, AutopilotRuntimePortV1
from .autopilot_workflows import CompanyAutopilotRootWorkflowV1
from .company_names import (
    COMPANY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1,
    COMPANY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
    COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
)
from .journey_activities import JourneyRuntimeActivitiesV1, JourneyRuntimePortV1
from .journey_activities_v2 import (
    ProgramJourneyRuntimeActivitiesV2,
    ProgramJourneyRuntimePortV2,
)
from .journey_runtime import (
    assert_journey_offline_replay_registry,
    assert_program_journey_offline_replay_registry,
)
from .journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from .journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from .portfolio_activities import PortfolioRuntimeActivitiesV1, PortfolioRuntimePortV1
from .portfolio_runtime import assert_portfolio_offline_replay_registry
from .portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from .program_supervisor import ProgramGrowthSupervisorWorkflowV2
from .program_supervisor_activities import (
    ProgramSupervisorRuntimeActivitiesV2,
    ProgramSupervisorRuntimePortV2,
)

COMPANY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES = (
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


def company_pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _company_build_sources(service_root: Path) -> tuple[Path, ...]:
    sources = {
        source
        for package_name in COMPANY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES
        for source in (service_root / package_name).rglob("*.py")
    }
    sources.update({service_root / "pyproject.toml", service_root / "uv.lock"})
    return tuple(sorted(sources, key=lambda source: source.relative_to(service_root).as_posix()))


def company_offline_replay_build_id() -> str:
    configured = os.environ.get("GROWTH_COMPANY_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _company_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"slice3-company-{digest.hexdigest()[:16]}"


async def connect_company_runtime_client(*, address: str, namespace: str) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[company_pydantic_ai_plugin()],
    )


def assert_company_offline_replay_registry() -> None:
    assert_portfolio_offline_replay_registry()
    assert_journey_offline_replay_registry()


def build_company_offline_replay_worker(
    client: Client,
    *,
    portfolio_port: PortfolioRuntimePortV1,
    journey_port: JourneyRuntimePortV1,
    program_journey_port: ProgramJourneyRuntimePortV2 | None = None,
    program_supervisor_port: ProgramSupervisorRuntimePortV2 | None = None,
    autopilot_port: AutopilotRuntimePortV1 | None = None,
    task_queue: str = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if not task_queue.strip():
        raise ValueError("task_queue must not be empty")
    models.ALLOW_MODEL_REQUESTS = False
    assert_company_offline_replay_registry()
    portfolio_activities = PortfolioRuntimeActivitiesV1(portfolio_port)
    journey_activities = JourneyRuntimeActivitiesV1(journey_port)
    workflows = [
        PortfolioOfflineReplayTeamRunWorkflow,
        JourneyOfflineReplayTeamRunWorkflow,
    ]
    activities = [
        *portfolio_activities.registered_activities,
        *journey_activities.registered_activities,
    ]
    if program_journey_port is not None:
        assert_program_journey_offline_replay_registry()
        program_journey_activities = ProgramJourneyRuntimeActivitiesV2(program_journey_port)
        workflows.append(ProgramJourneyOfflineReplayTeamRunWorkflow)
        activities.extend(program_journey_activities.registered_activities)
    if program_supervisor_port is not None:
        if program_journey_port is None:
            raise ValueError("Program Supervisor requires the Program Journey v2 runtime")
        program_supervisor_activities = ProgramSupervisorRuntimeActivitiesV2(
            program_supervisor_port
        )
        workflows.append(ProgramGrowthSupervisorWorkflowV2)
        activities.extend(program_supervisor_activities.registered_activities)
    if autopilot_port is not None:
        autopilot_activities = AutopilotRuntimeActivitiesV1(autopilot_port)
        workflows.append(CompanyAutopilotRootWorkflowV1)
        activities.extend(autopilot_activities.registered_activities)
    resolved_build_id = (build_id or company_offline_replay_build_id()).strip()
    if not resolved_build_id:
        resolved_build_id = COMPANY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=workflows,
        activities=activities,
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=COMPANY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
        ),
    )


def build_django_company_offline_replay_worker(
    client: Client,
    *,
    task_queue: str = COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
) -> Worker:
    """Construct the company Worker with both PostgreSQL Activity ports."""

    from .autopilot_django_port import DjangoAutopilotRuntimePortV1
    from .journey_django_port import DjangoJourneyRuntimePortV1
    from .journey_django_port_v2 import DjangoProgramJourneyRuntimePortV2
    from .portfolio_django_port import DjangoPortfolioRuntimePortV1
    from .program_supervisor_django_port import DjangoProgramSupervisorRuntimePortV2

    return build_company_offline_replay_worker(
        client,
        portfolio_port=DjangoPortfolioRuntimePortV1(),
        journey_port=DjangoJourneyRuntimePortV1(),
        program_journey_port=DjangoProgramJourneyRuntimePortV2(),
        program_supervisor_port=DjangoProgramSupervisorRuntimePortV2(),
        autopilot_port=DjangoAutopilotRuntimePortV1(),
        task_queue=task_queue,
    )
