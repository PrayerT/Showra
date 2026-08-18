"""Production-shaped Temporal workers for Agent-led LIVE research.

The root worker polls only the long-lived Supervisor queue and registers no
Activities.  A separate Catalog-read worker prepares immutable product truth,
and the bounded child worker polls the V2 team queue with an explicit
application port.  Production never substitutes an in-memory fixture.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic_ai.models.function import FunctionModel
from temporalio.client import Client
from temporalio.common import VersioningBehavior, WorkerDeploymentVersion
from temporalio.worker import Worker, WorkerDeploymentConfig

from .live_research_discovery_round_activities import (
    LiveResearchDiscoveryRoundRuntimePortV2,
)
from .live_research_discovery_round_names import (
    LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2,
)
from .live_research_product_truth_activities import LiveResearchProductTruthPortV1
from .live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
)
from .live_research_product_truth_runtime import (
    build_live_research_product_truth_production_worker_v1,
    build_live_research_product_truth_test_worker_v1,
)
from .live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_BUILD_ID_FALLBACK_V1,
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1,
)
from .live_research_supervisor_workflows import LiveResearchSupervisorWorkflowV1
from .live_research_team_activities import LiveResearchTeamRuntimePortV1
from .live_research_team_names import (
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    LIVE_RESEARCH_TEAM_WORKFLOW_V2,
)
from .live_research_team_runtime import (
    LIVE_RESEARCH_PROPOSAL_AGENTS_V2,
    build_live_research_team_worker_v2,
    live_research_team_pydantic_ai_plugin_v2,
)
from .llm import is_approved_live_llm_provider, llm_provider
from .source_verifier_activities import SourceVerifierRuntimePortV3
from .source_verifier_agents import SOURCE_VERIFIER_LIVE_AGENTS_V3
from .source_verifier_names import SOURCE_VERIFIER_TASK_QUEUE_V3, SOURCE_VERIFIER_WORKFLOW_V3
from .source_verifier_runtime import build_source_verifier_worker_v3

LIVE_RESEARCH_SUPERVISOR_BUILD_SOURCE_NAMES_V1 = (
    "growth_runtime/live_research_supervisor_contracts.py",
    "growth_runtime/live_research_supervisor_names.py",
    "growth_runtime/live_research_supervisor_workflows.py",
    "growth_runtime/live_research_supervisor_runtime.py",
    "growth_runtime/live_research_product_truth_contracts.py",
    "growth_runtime/live_research_official_document_authority.py",
    "growth_runtime/live_research_product_truth_names.py",
    "growth_runtime/live_research_product_truth_activities.py",
    "growth_runtime/live_research_product_truth_workflows.py",
    "growth_runtime/live_research_product_truth_runtime.py",
    "growth_runtime/live_research_team_contracts.py",
    "growth_runtime/live_research_team_names.py",
    "growth_runtime/live_research_team_workflows.py",
    "growth_runtime/source_verifier_contracts.py",
    "growth_runtime/source_verifier_activities.py",
    "growth_runtime/source_verifier_agents.py",
    "growth_runtime/source_verifier_workflows.py",
    "growth_runtime/source_verifier_runtime.py",
    "growth_runtime/source_verifier_django_port.py",
    "growth_runtime/source_verifier_team_run_port.py",
    "growth_runtime/live_research_discovery_round_contracts.py",
    "growth_runtime/live_research_discovery_round_names.py",
    "growth_runtime/live_research_discovery_round_workflows.py",
    "growth_runtime/live_research_round_planning.py",
    "growth_runtime/live_research_round_strategy.py",
    "pyproject.toml",
    "uv.lock",
)


@dataclass(frozen=True, slots=True)
class LiveResearchSupervisorRuntimeProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    root_workflow_name: str = LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1
    child_workflow_name: str = LIVE_RESEARCH_TEAM_WORKFLOW_V2
    discovery_round_workflow_name: str = LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2
    product_truth_workflow_name: str = LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1
    root_task_queue: str = LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
    child_task_queue: str = LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
    product_truth_task_queue: str = LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1
    source_verifier_workflow_name: str = SOURCE_VERIFIER_WORKFLOW_V3
    source_verifier_task_queue: str = SOURCE_VERIFIER_TASK_QUEUE_V3
    root_activity_names: tuple[str, ...] = ()
    business_provider_names: tuple[str, ...] = (
        "cninfo_official_disclosure_lookup_v1",
        "official_public_document_v2",
    )
    catalog_read_provider_names: tuple[str, ...] = ("catalog_portfolio_http_v1",)
    source_fetch_provider_registered: Literal[True] = True
    page_provider_registered: Literal[False] = False
    channel_provider_registered: Literal[False] = False
    provider_sends_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


LIVE_RESEARCH_SUPERVISOR_RUNTIME_PROFILE_V1 = LiveResearchSupervisorRuntimeProfileV1()


@dataclass(frozen=True, slots=True)
class LiveResearchRuntimeWorkersV1:
    """Existing three pollers plus the isolated SourceVerifier proposal poller."""

    supervisor_worker: Worker
    product_truth_worker: Worker
    team_worker: Worker
    source_verifier_worker: Worker | None = None

    @property
    def workers(self) -> tuple[Worker, ...]:
        base = (
            self.supervisor_worker,
            self.product_truth_worker,
            self.team_worker,
        )
        return base + ((self.source_verifier_worker,) if self.source_verifier_worker else ())


class LiveResearchProductionPortUnavailable(RuntimeError):
    """Raised instead of silently substituting an in-memory/fixture port."""


class LiveResearchApprovedModelRequired(RuntimeError):
    """Raised before LIVE can persist output from a regression/test model."""


def _build_sources(service_root: Path) -> tuple[Path, ...]:
    return tuple(service_root / name for name in LIVE_RESEARCH_SUPERVISOR_BUILD_SOURCE_NAMES_V1)


def live_research_supervisor_build_id_v1() -> str:
    configured = os.environ.get("GROWTH_LIVE_RESEARCH_RUNTIME_BUILD_ID", "").strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"live-research-supervisor-v1-{digest.hexdigest()[:16]}"


async def connect_live_research_runtime_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[live_research_team_pydantic_ai_plugin_v2()],
    )


def assert_live_research_supervisor_registry_v1() -> None:
    profile = LIVE_RESEARCH_SUPERVISOR_RUNTIME_PROFILE_V1
    if (
        profile.execution_mode != "LIVE"
        or profile.execution_profile != "LIVE_SHADOW"
        or profile.root_workflow_name != LIVE_RESEARCH_SUPERVISOR_WORKFLOW_V1
        or profile.child_workflow_name != LIVE_RESEARCH_TEAM_WORKFLOW_V2
        or profile.discovery_round_workflow_name != LIVE_RESEARCH_DISCOVERY_ROUND_WORKFLOW_V2
        or profile.product_truth_workflow_name != LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1
        or profile.root_task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
        or profile.child_task_queue != LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
        or profile.product_truth_task_queue != LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1
        or profile.source_verifier_workflow_name != SOURCE_VERIFIER_WORKFLOW_V3
        or profile.source_verifier_task_queue != SOURCE_VERIFIER_TASK_QUEUE_V3
        or profile.root_task_queue == profile.child_task_queue
        or len(
            {
                profile.root_task_queue,
                profile.product_truth_task_queue,
                profile.child_task_queue,
                profile.source_verifier_task_queue,
            }
        )
        != 4
        or profile.root_activity_names
        or profile.business_provider_names
        != (
            "cninfo_official_disclosure_lookup_v1",
            "official_public_document_v2",
        )
        or profile.catalog_read_provider_names != ("catalog_portfolio_http_v1",)
        or not profile.source_fetch_provider_registered
        or profile.page_provider_registered
        or profile.channel_provider_registered
        or profile.provider_sends_enabled
        or profile.customer_side_effects_enabled
    ):
        raise RuntimeError("LIVE research Supervisor registry crossed its root boundary")


def assert_approved_live_research_models_v1() -> None:
    """Require the approved real-model lane for the production command.

    Generic worker construction intentionally stays available with FunctionModel
    for replay and focused tests.  Only the production launcher invokes this
    gate, before it connects to Temporal or creates a PostgreSQL port.
    """

    provider = llm_provider().strip().lower()
    model_objects = tuple(
        agent.model
        for agent in (*LIVE_RESEARCH_PROPOSAL_AGENTS_V2, *SOURCE_VERIFIER_LIVE_AGENTS_V3)
    )
    test_model_loaded = any(
        isinstance(model, FunctionModel)
        or model.__class__.__module__.startswith("pydantic_ai.models.test")
        for model in model_objects
    )
    if not is_approved_live_llm_provider(provider) or test_model_loaded:
        raise LiveResearchApprovedModelRequired(
            "LIVE_RESEARCH_APPROVED_MODEL_REQUIRED: production LIVE research "
            "requires the approved real model; offline FunctionModel/TestModel is forbidden"
        )


def build_live_research_supervisor_worker_v1(
    client: Client,
    *,
    task_queue: str = LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1:
        raise ValueError("LIVE research Supervisor worker requires its dedicated root queue")
    assert_live_research_supervisor_registry_v1()
    resolved_build_id = (build_id or live_research_supervisor_build_id_v1()).strip()
    if not resolved_build_id:
        resolved_build_id = LIVE_RESEARCH_SUPERVISOR_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[LiveResearchSupervisorWorkflowV1],
        activities=[],
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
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


def build_live_research_runtime_workers_v1(
    client: Client,
    *,
    team_port: LiveResearchTeamRuntimePortV1,
    discovery_round_port: LiveResearchDiscoveryRoundRuntimePortV2 | None = None,
    source_verifier_port: SourceVerifierRuntimePortV3 | None = None,
    product_truth_port: LiveResearchProductTruthPortV1 | None = None,
    supervisor_build_id: str | None = None,
    product_truth_build_id: str | None = None,
    team_build_id: str | None = None,
    source_verifier_build_id: str | None = None,
) -> LiveResearchRuntimeWorkersV1:
    """Build root, Catalog preparation, Team, and proposal-only verifier pollers."""

    root_worker = build_live_research_supervisor_worker_v1(
        client,
        build_id=supervisor_build_id,
    )
    product_truth_worker = (
        build_live_research_product_truth_test_worker_v1(
            client,
            injected_port=product_truth_port,
            build_id=product_truth_build_id,
        )
        if product_truth_port is not None
        else build_live_research_product_truth_production_worker_v1(
            client,
            build_id=product_truth_build_id,
        )
    )
    child_kwargs: dict[str, object] = {
        "port": team_port,
        "task_queue": LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        "build_id": team_build_id,
    }
    if discovery_round_port is not None:
        child_kwargs["discovery_round_port"] = discovery_round_port
    child_worker = build_live_research_team_worker_v2(client, **child_kwargs)
    # Preserve the existing three-poller construction contract for callers that
    # do not opt into the isolated verifier lane.  The production management
    # command always supplies the PostgreSQL port explicitly.
    verifier_worker = (
        build_source_verifier_worker_v3(
            client,
            port=source_verifier_port,
            task_queue=SOURCE_VERIFIER_TASK_QUEUE_V3,
            build_id=source_verifier_build_id,
        )
        if source_verifier_port is not None
        else None
    )
    return LiveResearchRuntimeWorkersV1(
        supervisor_worker=root_worker,
        product_truth_worker=product_truth_worker,
        team_worker=child_worker,
        source_verifier_worker=verifier_worker,
    )


def build_django_source_verifier_port_v3() -> SourceVerifierRuntimePortV3:
    """Build the PostgreSQL verifier port; current missing evidence stays per-run DEFER."""

    from .source_verifier_django_port import build_django_source_verifier_runtime_port_v3

    port = build_django_source_verifier_runtime_port_v3()
    required_methods = (
        "admit_run",
        "load_verified_evidence_index",
        "persist_artifact",
        "apply_stage",
    )
    if any(not callable(getattr(port, method, None)) for method in required_methods):
        raise LiveResearchProductionPortUnavailable(
            "production SourceVerifier V3 Django port is incomplete"
        )
    return port


def build_django_live_research_team_port_v2() -> LiveResearchTeamRuntimePortV1:
    """Build the explicit production V2 port or fail closed.

    Both imports stay lazy so Workflow modules remain free of ORM code.  The
    deterministic projection is deliberately mandatory: LIVE must never fall
    back to an in-memory fixture or let an Agent reconstruct source facts from
    a bare reference.
    """

    from . import live_research_team_production

    try:
        from . import live_research_team_projection
    except ImportError as exc:
        raise LiveResearchProductionPortUnavailable(
            "production LIVE research Agent input projection is not wired"
        ) from exc

    projection_factory = getattr(
        live_research_team_projection,
        "build_live_research_agent_input_projection_service_v2",
        None,
    )
    if projection_factory is None or not callable(projection_factory):
        raise LiveResearchProductionPortUnavailable(
            "production LIVE research Agent input projection factory is not wired"
        )
    projection = projection_factory()
    from providers.doubao_loader import doubao_web_search_enabled

    from .live_research_doubao_search import (
        build_live_research_doubao_search_executor_v1,
    )
    from .live_research_official_search import (
        build_live_research_official_search_executor_v1,
    )

    official_search_executor = build_live_research_official_search_executor_v1()
    doubao_search_executor = (
        build_live_research_doubao_search_executor_v1() if doubao_web_search_enabled() else None
    )
    port = live_research_team_production.build_django_live_research_team_port_v2(
        agent_input_projection_service=projection,
        official_search_executor=official_search_executor,
        doubao_search_executor=doubao_search_executor,
    )
    required_methods = (
        "admit_run",
        "execute_role",
        "load_agent_input",
        "persist_agent_proposal",
        "apply_agent_stage",
        "execute_search_stage",
        "record_role_disposition",
        "finalize_run",
    )
    if any(not callable(getattr(port, method, None)) for method in required_methods):
        raise LiveResearchProductionPortUnavailable(
            "production LIVE research TeamRun V2 port is incomplete"
        )
    return port


def build_django_live_research_discovery_round_port_v2() -> LiveResearchDiscoveryRoundRuntimePortV2:
    """Build the one-round PostgreSQL/network port without proposal fallbacks."""

    from .live_research_discovery_round_django_port import (
        DjangoPostgresLiveResearchDiscoveryRoundPortV2,
    )
    from .live_research_official_batch_adapter import (
        build_live_research_official_batch_adapter_from_v1,
    )
    from .live_research_official_search import (
        build_live_research_official_search_executor_v1,
    )

    batch_executor = build_live_research_official_batch_adapter_from_v1(
        build_live_research_official_search_executor_v1()
    )
    port = DjangoPostgresLiveResearchDiscoveryRoundPortV2(official_batch_executor=batch_executor)
    required_methods = (
        "execute_round_batch",
        "claim_source_verifier",
        "record_source_verifier_terminal",
        "finalize_round",
        "terminalize_round",
    )
    if any(not callable(getattr(port, method, None)) for method in required_methods):
        raise LiveResearchProductionPortUnavailable(
            "production LIVE research discovery-round port is incomplete"
        )
    return port


__all__ = [
    "LIVE_RESEARCH_SUPERVISOR_BUILD_SOURCE_NAMES_V1",
    "LIVE_RESEARCH_SUPERVISOR_RUNTIME_PROFILE_V1",
    "LiveResearchApprovedModelRequired",
    "LiveResearchRuntimeWorkersV1",
    "LiveResearchProductionPortUnavailable",
    "LiveResearchSupervisorRuntimeProfileV1",
    "assert_live_research_supervisor_registry_v1",
    "assert_approved_live_research_models_v1",
    "build_live_research_runtime_workers_v1",
    "build_django_live_research_team_port_v2",
    "build_django_live_research_discovery_round_port_v2",
    "build_django_source_verifier_port_v3",
    "build_live_research_supervisor_worker_v1",
    "connect_live_research_runtime_client_v1",
    "live_research_supervisor_build_id_v1",
]
