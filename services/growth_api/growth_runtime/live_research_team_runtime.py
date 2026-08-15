"""Worker construction for the integrated nine-role LIVE Shadow TeamRun.

V1 remains the frozen receipt-shaped coordinator with four Activities.  V2
registers its typed Workflow, six durable proposal Agents, nine bounded
Activities, and the explicit read-only official Search/PDF bridge after Risk.
Page, channel, send, and customer-side-effect Providers remain absent.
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

from .live_research_discovery_round_activities import (
    LiveResearchDiscoveryRoundActivitiesV2,
    LiveResearchDiscoveryRoundRuntimePortV2,
)
from .live_research_discovery_round_names import (
    CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
)
from .live_research_discovery_round_workflows import (
    LiveResearchDiscoveryRoundWorkflowV2,
)
from .live_research_team_activities import (
    LiveResearchTeamRuntimeActivitiesV1,
    LiveResearchTeamRuntimePortV1,
)
from .live_research_team_agents import (
    LIVE_RESEARCH_PROPOSAL_AGENTS_V2,
    LIVE_RESEARCH_PROPOSAL_MODEL_ACTIVITIES_V2,
)
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchTeamRoleV1,
)
from .live_research_team_names import (
    ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
    CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1,
    EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V1,
    LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V2,
    LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V1,
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
    LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
    PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
)
from .live_research_team_workflows import (
    LiveResearchTeamRunWorkflowV1,
    LiveResearchTeamRunWorkflowV2,
)
from .llm import LLM_PROVIDER_OFFLINE, SUPPORTED_LLM_PROVIDERS, llm_provider

LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V1 = (
    ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    EXECUTE_LIVE_RESEARCH_ROLE_ACTIVITY_V1,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
    FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
)
LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V2 = (
    *LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V1,
    LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
    PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
    LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
    CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
)
LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1 = (
    "growth_runtime/live_research_team_contracts.py",
    "growth_runtime/live_research_team_names.py",
    "growth_runtime/live_research_team_activities.py",
    "growth_runtime/live_research_team_workflows.py",
    "growth_runtime/live_research_team_runtime.py",
    "growth_runtime/llm.py",
    "pyproject.toml",
    "uv.lock",
)
LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V2 = (
    *LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1,
    "growth_runtime/live_research_official_document_authority.py",
    "growth_runtime/live_research_agent_contracts.py",
    "growth_runtime/live_research_team_agents.py",
    "growth_runtime/live_research_initial_round_contracts.py",
    "growth_runtime/live_research_initial_source_verifier_port.py",
    # V2 Activities execute the production PostgreSQL/projection adapters in
    # this same Worker process.  A pinned build must therefore change when
    # those deterministic boundaries change, not only when the Workflow DTOs
    # change.
    "growth_runtime/live_research_team_django_port.py",
    "growth_runtime/live_research_team_production.py",
    "growth_runtime/live_research_team_projection.py",
    "growth_runtime/live_research_product_truth_contracts.py",
    "growth_runtime/source_verifier_contracts.py",
    "growth_runtime/source_verifier_names.py",
    "growth_runtime/source_verifier_workflows.py",
    "growth_runtime/live_research_official_batch.py",
    "growth_runtime/live_research_official_batch_adapter.py",
    "growth_runtime/live_research_official_search.py",
    "growth_runtime/pilot_account_discovery.py",
    "growth_runtime/pilot_official_evidence.py",
    "growth_runtime/source_verifier_team_run_port.py",
    "growth_runtime/live_research_discovery_round_contracts.py",
    "growth_runtime/live_research_discovery_round_names.py",
    "growth_runtime/live_research_discovery_round_activities.py",
    "growth_runtime/live_research_discovery_round_workflows.py",
    "growth_runtime/live_research_discovery_round_django_port.py",
    "growth_runtime/live_research_discovery_source_verifier_port.py",
    "growth_runtime/live_research_round_planning.py",
    "growth_runtime/live_research_round_strategy.py",
    "growth_runtime/live_research_round_scheduler.py",
    "providers/live_source_fetch_contracts.py",
    "providers/official_disclosure_lookup.py",
    "providers/official_public_document.py",
)


@dataclass(frozen=True, slots=True)
class LiveResearchTeamCoordinatorProfileV1:
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    stage: Literal["NINE_ROLE_RESEARCH_PROPOSAL_COORDINATOR"] = (
        "NINE_ROLE_RESEARCH_PROPOSAL_COORDINATOR"
    )
    roles: tuple[LiveResearchTeamRoleV1, ...] = LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    coordinator_activity_names: tuple[str, ...] = (
        LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V1
    )
    business_provider_names: tuple[str, ...] = ()
    tool_names: tuple[str, ...] = ()
    search_provider_registered: Literal[False] = False
    source_fetch_provider_registered: Literal[False] = False
    page_provider_registered: Literal[False] = False
    channel_provider_registered: Literal[False] = False
    coordinator_activity_model_network_enabled: Literal[False] = False
    provider_sends_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V1 = LiveResearchTeamCoordinatorProfileV1()


@dataclass(frozen=True, slots=True)
class LiveResearchTeamCoordinatorProfileV2:
    execution_mode: Literal["LIVE"] = "LIVE"
    execution_profile: Literal["LIVE_SHADOW"] = "LIVE_SHADOW"
    stage: Literal["TYPED_RESEARCH_PROPOSAL_COORDINATOR"] = "TYPED_RESEARCH_PROPOSAL_COORDINATOR"
    roles: tuple[LiveResearchTeamRoleV1, ...] = LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    coordinator_activity_names: tuple[str, ...] = (
        LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V2
    )
    proposal_agent_names: tuple[str, ...] = tuple(
        str(agent.name) for agent in LIVE_RESEARCH_PROPOSAL_AGENTS_V2
    )
    proposal_model_activity_names: tuple[str, ...] = LIVE_RESEARCH_PROPOSAL_MODEL_ACTIVITIES_V2
    business_provider_names: tuple[str, ...] = (
        "cninfo_official_disclosure_lookup_v1",
        "official_public_document_v2",
    )
    tool_names: tuple[str, ...] = ()
    search_provider_registered: Literal[True] = True
    source_fetch_provider_registered: Literal[True] = True
    page_provider_registered: Literal[False] = False
    channel_provider_registered: Literal[False] = False
    proposal_model_activity_enabled: Literal[True] = True
    provider_sends_enabled: Literal[False] = False
    customer_side_effects_enabled: Literal[False] = False


LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V2 = LiveResearchTeamCoordinatorProfileV2()


def live_research_team_pydantic_ai_plugin_v1() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def live_research_team_pydantic_ai_plugin_v2() -> PydanticAIPlugin:
    return PydanticAIPlugin()


def _live_research_team_build_sources(service_root: Path) -> tuple[Path, ...]:
    return tuple(service_root / name for name in LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1)


def _live_research_team_build_sources_v2(service_root: Path) -> tuple[Path, ...]:
    return tuple(service_root / name for name in LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V2)


def live_research_team_build_id_v1() -> str:
    configured = os.environ.get(
        "GROWTH_LIVE_RESEARCH_TEAM_RUNTIME_BUILD_ID",
        "",
    ).strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _live_research_team_build_sources(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"live-research-team-v1-{digest.hexdigest()[:16]}"


def live_research_team_build_id_v2() -> str:
    configured = os.environ.get(
        "GROWTH_LIVE_RESEARCH_TEAM_RUNTIME_BUILD_ID_V2",
        "",
    ).strip()
    if configured:
        return configured
    service_root = Path(__file__).resolve().parent.parent
    digest = hashlib.sha256()
    for source in _live_research_team_build_sources_v2(service_root):
        digest.update(source.relative_to(service_root).as_posix().encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"live-research-team-v2-{digest.hexdigest()[:16]}"


async def connect_live_research_team_runtime_client_v1(
    *,
    address: str,
    namespace: str,
) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        plugins=[live_research_team_pydantic_ai_plugin_v1()],
    )


def assert_live_research_team_coordinator_registry_v1() -> None:
    profile = LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V1
    if (
        profile.execution_mode != "LIVE"
        or profile.execution_profile != "LIVE_SHADOW"
        or profile.roles != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        or len(profile.roles) != 9
        or profile.coordinator_activity_names
        != LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V1
    ):
        raise RuntimeError("LIVE research coordinator roster/profile drifted")
    if len(profile.coordinator_activity_names) != len(set(profile.coordinator_activity_names)):
        raise RuntimeError("LIVE research coordinator Activity names must be unique")
    if profile.business_provider_names or profile.tool_names:
        raise RuntimeError("LIVE research coordinator must not register Providers or tools")
    if any(
        (
            profile.search_provider_registered,
            profile.source_fetch_provider_registered,
            profile.page_provider_registered,
            profile.channel_provider_registered,
            profile.coordinator_activity_model_network_enabled,
            profile.provider_sends_enabled,
            profile.customer_side_effects_enabled,
        )
    ):
        raise RuntimeError("LIVE research coordinator crossed its proposal-only boundary")


def assert_live_research_team_coordinator_registry_v2() -> None:
    profile = LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V2
    if (
        profile.execution_mode != "LIVE"
        or profile.execution_profile != "LIVE_SHADOW"
        or profile.roles != LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        or len(profile.roles) != 9
        or profile.coordinator_activity_names
        != LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V2
        or profile.proposal_agent_names
        != tuple(str(agent.name) for agent in LIVE_RESEARCH_PROPOSAL_AGENTS_V2)
        or profile.proposal_model_activity_names != LIVE_RESEARCH_PROPOSAL_MODEL_ACTIVITIES_V2
    ):
        raise RuntimeError("LIVE research V2 coordinator roster/profile drifted")
    if len(profile.coordinator_activity_names) != len(set(profile.coordinator_activity_names)):
        raise RuntimeError("LIVE research V2 Activity names must be unique")
    if (
        profile.business_provider_names
        != (
            "cninfo_official_disclosure_lookup_v1",
            "official_public_document_v2",
        )
        or profile.tool_names
    ):
        raise RuntimeError("LIVE research V2 official Provider registry drifted")
    if (
        any(
            (
                profile.page_provider_registered,
                profile.channel_provider_registered,
                profile.provider_sends_enabled,
                profile.customer_side_effects_enabled,
            )
        )
        or not profile.search_provider_registered
        or not profile.source_fetch_provider_registered
        or not profile.proposal_model_activity_enabled
    ):
        raise RuntimeError("LIVE research V2 crossed its proposal-only boundary")
    if llm_provider() == LLM_PROVIDER_OFFLINE and any(
        not isinstance(agent.model, FunctionModel) for agent in LIVE_RESEARCH_PROPOSAL_AGENTS_V2
    ):
        raise RuntimeError("offline LIVE research proposals accept only FunctionModel Agents")


def build_live_research_team_worker_v1(
    client: Client,
    *,
    port: LiveResearchTeamRuntimePortV1,
    task_queue: str = LIVE_RESEARCH_TEAM_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_RESEARCH_TEAM_TASK_QUEUE_V1:
        raise ValueError("LIVE research TeamRun worker must use its dedicated task queue")
    provider = llm_provider()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise RuntimeError(
            f"unsupported GROWTH_LLM_PROVIDER={provider}; "
            f"allowed: {', '.join(SUPPORTED_LLM_PROVIDERS)}"
        )
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_live_research_team_coordinator_registry_v1()
    activities = LiveResearchTeamRuntimeActivitiesV1(port)
    resolved_build_id = (build_id or live_research_team_build_id_v1()).strip()
    if not resolved_build_id:
        resolved_build_id = LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V1
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[LiveResearchTeamRunWorkflowV1],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V1,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=False,
            default_versioning_behavior=VersioningBehavior.UNSPECIFIED,
        ),
    )


def build_live_research_team_worker_v2(
    client: Client,
    *,
    port: LiveResearchTeamRuntimePortV1,
    discovery_round_port: LiveResearchDiscoveryRoundRuntimePortV2 | None = None,
    task_queue: str = LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_RESEARCH_TEAM_TASK_QUEUE_V2:
        raise ValueError("LIVE research TeamRun V2 worker must use its dedicated task queue")
    provider = llm_provider()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise RuntimeError(
            f"unsupported GROWTH_LLM_PROVIDER={provider}; "
            f"allowed: {', '.join(SUPPORTED_LLM_PROVIDERS)}"
        )
    models.ALLOW_MODEL_REQUESTS = provider != LLM_PROVIDER_OFFLINE
    assert_live_research_team_coordinator_registry_v2()
    activities = LiveResearchTeamRuntimeActivitiesV1(port)
    discovery_activities = (
        LiveResearchDiscoveryRoundActivitiesV2(discovery_round_port)
        if discovery_round_port is not None
        else None
    )
    resolved_build_id = (build_id or live_research_team_build_id_v2()).strip()
    if not resolved_build_id:
        resolved_build_id = LIVE_RESEARCH_TEAM_BUILD_ID_FALLBACK_V2
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[LiveResearchTeamRunWorkflowV2, LiveResearchDiscoveryRoundWorkflowV2],
        activities=[
            *activities.registered_activities_v2,
            *(
                discovery_activities.registered_activities
                if discovery_activities is not None
                else ()
            ),
        ],
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=8,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=WorkerDeploymentConfig(
            version=WorkerDeploymentVersion(
                deployment_name=LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
                build_id=resolved_build_id,
            ),
            use_worker_versioning=False,
            default_versioning_behavior=VersioningBehavior.UNSPECIFIED,
        ),
    )


__all__ = [
    "LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V1",
    "LIVE_RESEARCH_TEAM_BUILD_SOURCE_NAMES_V2",
    "LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V1",
    "LIVE_RESEARCH_TEAM_COORDINATOR_ACTIVITY_ALLOWLIST_V2",
    "LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V1",
    "LIVE_RESEARCH_TEAM_COORDINATOR_PROFILE_V2",
    "assert_live_research_team_coordinator_registry_v1",
    "assert_live_research_team_coordinator_registry_v2",
    "build_live_research_team_worker_v1",
    "build_live_research_team_worker_v2",
    "connect_live_research_team_runtime_client_v1",
    "live_research_team_build_id_v1",
    "live_research_team_build_id_v2",
    "live_research_team_pydantic_ai_plugin_v1",
    "live_research_team_pydantic_ai_plugin_v2",
]
