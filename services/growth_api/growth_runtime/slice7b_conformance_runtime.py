"""Three dedicated, logically isolated Workers for Slice 7B conformance."""

from __future__ import annotations

from datetime import timedelta

from temporalio.client import Client
from temporalio.worker import Worker

from .slice7b_conformance_activities import (
    Slice7BLedgerConformanceActivitiesV1,
    Slice7BNetworkConformanceActivitiesV1,
)
from .slice7b_conformance_names import (
    SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
    SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
    SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1,
    assert_slice7b_conformance_names,
)
from .slice7b_conformance_workflow import (
    Slice7BEncryptedNoSocketConformanceWorkflowV1,
)


def build_slice7b_conformance_workflow_worker(
    client: Client,
    *,
    task_queue: str = SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1,
) -> Worker:
    if task_queue != SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1:
        raise ValueError("Slice 7B Workflow worker must use its dedicated task queue")
    assert_slice7b_conformance_names()
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[Slice7BEncryptedNoSocketConformanceWorkflowV1],
        activities=[],
        max_cached_workflows=0,
        max_concurrent_workflow_tasks=2,
        graceful_shutdown_timeout=timedelta(seconds=5),
    )


def build_slice7b_conformance_ledger_worker(
    client: Client,
    *,
    activities: Slice7BLedgerConformanceActivitiesV1,
    task_queue: str = SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
) -> Worker:
    if task_queue != SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1:
        raise ValueError("Slice 7B Ledger worker must use its dedicated task queue")
    if not isinstance(activities, Slice7BLedgerConformanceActivitiesV1):
        raise TypeError("Slice 7B Ledger worker requires its exact Activity boundary")
    assert_slice7b_conformance_names()
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_activities=1,
        graceful_shutdown_timeout=timedelta(seconds=5),
    )


def build_slice7b_conformance_network_worker(
    client: Client,
    *,
    activities: Slice7BNetworkConformanceActivitiesV1,
    task_queue: str = SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
) -> Worker:
    if task_queue != SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1:
        raise ValueError("Slice 7B Network worker must use its dedicated task queue")
    if not isinstance(activities, Slice7BNetworkConformanceActivitiesV1):
        raise TypeError("Slice 7B Network worker requires its exact Activity boundary")
    assert_slice7b_conformance_names()
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        max_concurrent_activities=1,
        graceful_shutdown_timeout=timedelta(seconds=5),
    )
