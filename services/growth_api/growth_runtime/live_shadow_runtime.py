"""Worker construction for the physically separate LIVE Shadow deployment."""

from __future__ import annotations

import hashlib
import os
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path

from temporalio.client import Client
from temporalio.common import WorkerDeploymentVersion
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker, WorkerDeploymentConfig

from .live_shadow_activities import (
    InMemoryLiveShadowRuntimePortV1,
    LiveShadowLedgerActivitiesV1,
    LiveShadowLedgerPortV1,
    LiveShadowNetworkActivitiesV1,
    LiveShadowNetworkPortV1,
)
from .live_shadow_names import (
    BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    LIVE_SHADOW_BUILD_ID_FALLBACK_V1,
    LIVE_SHADOW_LEDGER_DEPLOYMENT_NAME_V1,
    LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
    LIVE_SHADOW_NETWORK_DEPLOYMENT_NAME_V1,
    LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    LIVE_SHADOW_TASK_QUEUE_V1,
    LIVE_SHADOW_WORKFLOW_DEPLOYMENT_NAME_V1,
    LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
    PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
    RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
)
from .live_shadow_postgres_port import NoSocketConformanceLiveShadowNetworkPortV1
from .live_shadow_workflows import (
    LiveShadowRoundWorkflowV1,
    LiveShadowSupervisorWorkflowV1,
)

LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1 = (
    RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    COMMIT_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
    RESERVE_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    COMMIT_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
    FAIL_LIVE_SOURCE_FETCH_ATTEMPT_ACTIVITY_V1,
    FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
)
LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1 = (
    EXECUTE_LIVE_SHADOW_SEARCH_ACTIVITY_V1,
    FETCH_LIVE_SOURCE_EVIDENCE_ACTIVITY_V1,
)
LIVE_SHADOW_SEARCH_ONLY_LEDGER_ACTIVITY_ALLOWLIST_V1 = (
    RECONCILE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    PLAN_LIVE_SHADOW_ROUND_ACTIVITY_V1,
    RESERVE_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    BEGIN_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    FAIL_LIVE_SHADOW_SEARCH_ATTEMPT_ACTIVITY_V1,
    PLAN_LIVE_SOURCE_FETCHES_ACTIVITY_V1,
    FINALIZE_LIVE_SHADOW_ROUND_ACTIVITY_V1,
)
LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1 = (
    *LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1,
    *LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1,
)

# Search results still lack the encrypted, tenant-bound locator sidecar needed
# to hand a full source URL to SourceFetch without exposing it in Temporal or
# PostgreSQL.  Until that production transfer store exists, only the
# socket-free in-memory conformance port may be registered.
LIVE_SHADOW_PRODUCTION_NETWORK_HARD_BLOCKED_V1 = True

_FORBIDDEN_CAPABILITY_TERMS = (
    "channel",
    "delivery",
    "send",
    "publish",
    "message",
    "webhook",
)


def assert_live_shadow_activity_allowlist() -> None:
    if len(LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1) != len(set(LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1)):
        raise RuntimeError("LIVE Shadow Activity names must be unique")
    forbidden = {
        name
        for name in LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1
        if any(term in name.casefold() for term in _FORBIDDEN_CAPABILITY_TERMS)
    }
    if forbidden:
        raise RuntimeError(f"LIVE Shadow Activity allowlist exposes writes: {sorted(forbidden)}")
    if set(LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1) & set(
        LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1
    ):
        raise RuntimeError("LIVE Shadow ledger and network Activity sets must be disjoint")
    queues = {
        LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
        LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
        LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    }
    if len(queues) != 3:
        raise RuntimeError("LIVE Shadow trust zones require three distinct task queues")


def live_shadow_build_id() -> str:
    configured = os.environ.get("GROWTH_LIVE_SHADOW_BUILD_ID", "").strip()
    if configured:
        return configured
    runtime_root = Path(__file__).resolve().parent
    source_names = (
        "live_shadow_names.py",
        "live_shadow_contracts.py",
        "live_shadow_activities.py",
        "live_shadow_workflows.py",
        "live_shadow_runtime.py",
    )
    digest = hashlib.sha256()
    for source_name in source_names:
        source = runtime_root / source_name
        digest.update(source_name.encode())
        digest.update(b"\0")
        digest.update(source.read_bytes())
        digest.update(b"\0")
    return f"live-shadow-{digest.hexdigest()[:16]}"


async def connect_live_shadow_client(*, address: str, namespace: str) -> Client:
    return await Client.connect(
        address,
        namespace=namespace,
        data_converter=pydantic_data_converter,
    )


def _resolved_build_id(build_id: str | None) -> str:
    resolved = (build_id or live_shadow_build_id()).strip()
    return resolved or LIVE_SHADOW_BUILD_ID_FALLBACK_V1


def _deployment_config(*, deployment_name: str, build_id: str) -> WorkerDeploymentConfig:
    return WorkerDeploymentConfig(
        version=WorkerDeploymentVersion(
            deployment_name=deployment_name,
            build_id=build_id,
        ),
        use_worker_versioning=True,
    )


def build_live_shadow_workflow_worker(
    client: Client,
    *,
    task_queue: str = LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1:
        raise ValueError("LIVE Shadow Workflow worker must use its dedicated task queue")
    assert_live_shadow_activity_allowlist()
    resolved_build_id = _resolved_build_id(build_id)
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[LiveShadowSupervisorWorkflowV1, LiveShadowRoundWorkflowV1],
        activities=[],
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=_deployment_config(
            deployment_name=LIVE_SHADOW_WORKFLOW_DEPLOYMENT_NAME_V1,
            build_id=resolved_build_id,
        ),
    )


def build_live_shadow_ledger_worker(
    client: Client,
    *,
    port: LiveShadowLedgerPortV1,
    task_queue: str = LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_SHADOW_LEDGER_TASK_QUEUE_V1:
        raise ValueError("LIVE Shadow ledger worker must use its dedicated task queue")
    if getattr(port, "requires_live_shadow_ledger_identity", False):
        startup_gate = getattr(port, "assert_startup_identity", None)
        if not callable(startup_gate):
            raise RuntimeError("production LIVE Shadow ledger port lacks an identity gate")
        startup_gate()
    assert_live_shadow_activity_allowlist()
    activities = LiveShadowLedgerActivitiesV1(port)
    registered_activities = (
        activities.search_only_registered_activities
        if getattr(port, "max_source_fetches", None) == 0
        and getattr(port, "requires_live_shadow_ledger_identity", False)
        else activities.registered_activities
    )
    resolved_build_id = _resolved_build_id(build_id)
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[],
        activities=list(registered_activities),
        max_cached_workflows=0,
        max_concurrent_activities=4,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=_deployment_config(
            deployment_name=LIVE_SHADOW_LEDGER_DEPLOYMENT_NAME_V1,
            build_id=resolved_build_id,
        ),
    )


def build_live_shadow_network_worker(
    client: Client,
    *,
    port: LiveShadowNetworkPortV1,
    task_queue: str = LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> Worker:
    if task_queue != LIVE_SHADOW_NETWORK_TASK_QUEUE_V1:
        raise ValueError("LIVE Shadow network worker must use its dedicated task queue")
    if LIVE_SHADOW_PRODUCTION_NETWORK_HARD_BLOCKED_V1 and type(port) not in {
        InMemoryLiveShadowRuntimePortV1,
        NoSocketConformanceLiveShadowNetworkPortV1,
    }:
        raise RuntimeError(
            "LIVE Shadow production network is hard-blocked until the signed "
            "transfer store and source-locator capability path are complete"
        )
    assert_live_shadow_activity_allowlist()
    activities = LiveShadowNetworkActivitiesV1(port)
    resolved_build_id = _resolved_build_id(build_id)
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_activities=2,
        graceful_shutdown_timeout=timedelta(seconds=10),
        deployment_config=_deployment_config(
            deployment_name=LIVE_SHADOW_NETWORK_DEPLOYMENT_NAME_V1,
            build_id=resolved_build_id,
        ),
    )


class LiveShadowWorkerBundle:
    """Test/dev convenience wrapper; production deploys each worker separately."""

    def __init__(self, workers: tuple[Worker, Worker, Worker]) -> None:
        self.workers = workers
        self._stack: AsyncExitStack | None = None

    async def __aenter__(self) -> LiveShadowWorkerBundle:
        stack = AsyncExitStack()
        try:
            for worker in self.workers:
                await stack.enter_async_context(worker)
        except BaseException:
            await stack.aclose()
            raise
        self._stack = stack
        return self

    async def __aexit__(self, *exc_info: object) -> bool | None:
        if self._stack is None:
            return None
        try:
            return await self._stack.__aexit__(*exc_info)
        finally:
            self._stack = None


def build_live_shadow_worker(
    client: Client,
    *,
    port: InMemoryLiveShadowRuntimePortV1,
    task_queue: str = LIVE_SHADOW_TASK_QUEUE_V1,
    build_id: str | None = None,
) -> LiveShadowWorkerBundle:
    """Build all three trust-zone workers for local tests and development only."""

    if type(port) is not InMemoryLiveShadowRuntimePortV1:
        raise TypeError(
            "combined LIVE Shadow worker bundle accepts only the exact in-memory test port"
        )
    if task_queue != LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1:
        raise ValueError("LIVE Shadow bundle must use the dedicated Workflow task queue")
    return LiveShadowWorkerBundle(
        (
            build_live_shadow_workflow_worker(
                client,
                task_queue=task_queue,
                build_id=build_id,
            ),
            build_live_shadow_ledger_worker(client, port=port, build_id=build_id),
            build_live_shadow_network_worker(client, port=port, build_id=build_id),
        )
    )
