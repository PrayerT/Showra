"""Temporal client and dedicated RUNTIME_PROBE Worker construction."""

import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from pydantic_ai import models
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from pydantic_ai.models.test import TestModel
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .activities import RUNTIME_PROBE_ACTIVITIES
from .agents import RUNTIME_PROBE_AGENTS
from .config import RuntimeConnectionSettings
from .names import RUNTIME_PROBE_BUILD_ID, RUNTIME_PROBE_DEPLOYMENT_NAME
from .profiles import RUNTIME_PROBE_PROFILE
from .supervisor import CompanyGrowthSupervisorWorkflow
from .workflows import CompanyGrowthTeamRunWorkflow

# The Worker deployment version is deliberately conservative: it covers every
# local Slice 1 package that can affect Workflow/Activity execution, Django
# model loading, persistence, mode fences, or auditing. A stable sorted path +
# content digest keeps the result deterministic across machines and checkouts.
RUNTIME_PROBE_LOCAL_SOURCE_PACKAGES = (
    "audit",
    "common",
    "config",
    "growth_runtime",
    "organizations",
    "team_runtime",
    "teams",
)


@dataclass(frozen=True, slots=True)
class TemporalWorkflowExecutionDescription:
    """SDK-neutral close metadata exposed to the Django control plane."""

    workflow_id: str
    workflow_run_id: str
    close_status: str
    closed_at: str


def pydantic_ai_plugin() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _runtime_probe_build_sources(service_root: Path) -> tuple[Path, ...]:
    sources = {
        source
        for package_name in RUNTIME_PROBE_LOCAL_SOURCE_PACKAGES
        for source in (service_root / package_name).rglob("*.py")
    }
    sources.update(
        {
            service_root / "pyproject.toml",
            service_root / "uv.lock",
        }
    )
    return tuple(
        sorted(
            sources,
            key=lambda source: source.relative_to(service_root).as_posix(),
        )
    )


def runtime_probe_build_id() -> str:
    configured = os.environ.get("GROWTH_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    runtime_dir = Path(__file__).resolve().parent
    service_root = runtime_dir.parent
    sources = _runtime_probe_build_sources(service_root)
    digest = hashlib.sha256()
    for source in sources:
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    source_hash = digest.hexdigest()[:16]
    return f"slice1-runtime-probe-{source_hash}"


async def connect_runtime_client(settings: RuntimeConnectionSettings) -> Client:
    return await Client.connect(
        settings.address,
        namespace=settings.namespace,
        plugins=[pydantic_ai_plugin()],
    )


async def describe_workflow_execution(
    client: Client,
    *,
    workflow_id: str,
) -> TemporalWorkflowExecutionDescription:
    """Describe one stable Workflow ID without leaking Temporal SDK values."""

    if not workflow_id.strip():
        raise ValueError("workflow_id must not be empty")
    description = await client.get_workflow_handle(workflow_id).describe()
    status = description.status
    return TemporalWorkflowExecutionDescription(
        workflow_id=description.id,
        workflow_run_id=description.run_id,
        close_status=(
            status.name
            if isinstance(status, WorkflowExecutionStatus)
            else str(getattr(status, "name", "") or "")
        ),
        closed_at=(description.close_time.isoformat() if description.close_time else ""),
    )


def assert_runtime_probe_registry() -> None:
    if RUNTIME_PROBE_PROFILE.execution_profile != "RUNTIME_PROBE":
        raise RuntimeError("runtime Worker profile is not RUNTIME_PROBE")
    if RUNTIME_PROBE_PROFILE.provider_names:
        raise RuntimeError("RUNTIME_PROBE must not register business providers")
    if RUNTIME_PROBE_PROFILE.customer_side_effects_enabled:
        raise RuntimeError("RUNTIME_PROBE must disable customer side effects")
    unsafe_agents = [
        agent.name for agent in RUNTIME_PROBE_AGENTS if not isinstance(agent.model, TestModel)
    ]
    if unsafe_agents:
        raise RuntimeError(
            "RUNTIME_PROBE only permits TestModel agents: " + ", ".join(unsafe_agents)
        )


def build_runtime_probe_worker(
    client: Client,
    *,
    task_queue: str,
    build_id: str | None = None,
) -> Worker:
    assert_runtime_probe_registry()
    models.ALLOW_MODEL_REQUESTS = False
    resolved_build_id = (build_id or runtime_probe_build_id()).strip()
    if not resolved_build_id:
        resolved_build_id = RUNTIME_PROBE_BUILD_ID
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[CompanyGrowthSupervisorWorkflow, CompanyGrowthTeamRunWorkflow],
        activities=list(RUNTIME_PROBE_ACTIVITIES),
        max_concurrent_workflow_tasks=16,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=RUNTIME_PROBE_DEPLOYMENT_NAME,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=True,
        ),
    )
