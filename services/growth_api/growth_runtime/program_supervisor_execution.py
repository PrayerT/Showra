"""Callable Temporal execution helpers for Slice 4 acceptance and tests."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError

from team_runtime.models import RuntimeCommand, RuntimeCommandStatus

from .program_supervisor_contracts import (
    ProgramSupervisorResultV2,
    ProgramSupervisorSnapshotV2,
)
from .program_supervisor_dispatcher import ProgramSupervisorDispatcherV2
from .program_supervisor_django_port import (
    PreparedProgramSupervisorCatalogWakeV2,
    PreparedProgramSupervisorV2,
    ProgramSupervisorCompletionPersistenceV2,
    load_program_supervisor_completion_persistence_v2,
    load_program_supervisor_start_receipt_v2,
    prepare_program_supervisor_stop_v2,
    record_program_supervisor_started_v2,
    record_program_supervisor_stopped_v2,
)


@dataclass(frozen=True, slots=True)
class ProgramSupervisorExecutionV2:
    workflow_id: str
    first_execution_run_id: str
    result_run_id: str
    child_workflow_id: str
    child_workflow_run_id: str
    child_team_run_id: str
    campaign_ref: str
    start_receipt_hash: str
    completion_receipt_hash: str
    continuation_count: int
    completed_snapshot: ProgramSupervisorSnapshotV2
    result: ProgramSupervisorResultV2
    external_side_effect_count: int = 0


@dataclass(frozen=True, slots=True)
class ProgramSupervisorCatalogWakeExecutionV2:
    workflow_id: str
    command_id: str
    snapshot: ProgramSupervisorSnapshotV2
    external_side_effect_count: int = 0


async def _wait_for_snapshot(
    dispatcher: ProgramSupervisorDispatcherV2,
    *,
    workflow_id: str,
    predicate,
    timeout_seconds: float,
) -> ProgramSupervisorSnapshotV2:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        try:
            snapshot = await dispatcher.get_snapshot(workflow_id)
        except RPCError:
            # A query can race the exact Continue-As-New transition.  The
            # stable ID remains authoritative, so retry within the caller's
            # bounded deadline instead of pinning or reinterpreting a Run.
            await asyncio.sleep(0.05)
            continue
        if predicate(snapshot):
            return snapshot
        try:
            status = await dispatcher.get_status(workflow_id)
        except RPCError:
            await asyncio.sleep(0.05)
            continue
        if status not in {
            WorkflowExecutionStatus.RUNNING,
            WorkflowExecutionStatus.CONTINUED_AS_NEW,
        }:
            # Surface the original Temporal failure immediately.  Querying the
            # last snapshot of a failed execution can otherwise spin until the
            # outer acceptance timeout even though the Workflow is terminal.
            await dispatcher.get_result(workflow_id)
            raise RuntimeError(
                "Program Supervisor closed before the requested snapshot settled: "
                f"workflow_id={workflow_id} status={status.name}"
            )
        await asyncio.sleep(0.05)
    raise TimeoutError(f"Program Supervisor did not settle: workflow_id={workflow_id}")


async def _describe_run_ids(handle) -> tuple[str, str]:
    description = await handle.describe()
    info = description.raw_description.workflow_execution_info
    first_run_id = info.first_run_id or info.execution.run_id
    result_run_id = info.execution.run_id
    if not first_run_id or not result_run_id:
        raise RuntimeError("Temporal did not expose the Program Supervisor Run IDs")
    return first_run_id, result_run_id


async def execute_program_supervisor_v2(
    client: Client,
    *,
    prepared: PreparedProgramSupervisorV2,
    completed_campaign_runs: int = 1,
    minimum_continuation_count: int = 0,
    timeout_seconds: float = 180,
    stop_after_completion: bool = True,
) -> ProgramSupervisorExecutionV2:
    """Start/reuse the stable v2 chain, wait for PG completion, then stop it.

    The registered Worker owns the Timer, Program Journey child, and completion
    Activity.  This helper never invokes a Provider itself.
    """

    if completed_campaign_runs < 1:
        raise ValueError("completed_campaign_runs must be positive")
    if minimum_continuation_count < 0:
        raise ValueError("minimum_continuation_count must not be negative")
    dispatcher = ProgramSupervisorDispatcherV2(client, task_queue=prepared.task_queue)
    handle = await dispatcher.start_supervisor(prepared.workflow_id, prepared.run_input)
    first_run_id, _current_run_id = await _describe_run_ids(handle)
    existing_start = await sync_to_async(
        load_program_supervisor_start_receipt_v2,
        thread_sensitive=True,
    )(
        organization_id=prepared.organization_id,
        growth_program_id=prepared.growth_program_id,
    )
    if existing_start is not None and existing_start.first_execution_run_id != first_run_id:
        raise RuntimeError("Temporal first Run ID drifted from the PostgreSQL receipt")
    start_receipt = await sync_to_async(
        record_program_supervisor_started_v2,
        thread_sensitive=True,
    )(
        organization_id=prepared.organization_id,
        growth_program_id=prepared.growth_program_id,
        workflow_id=prepared.workflow_id,
        first_execution_run_id=first_run_id,
    )
    completed = await _wait_for_snapshot(
        dispatcher,
        workflow_id=prepared.workflow_id,
        predicate=lambda value: (
            value.completed_campaign_runs >= completed_campaign_runs
            and value.continuation_count >= minimum_continuation_count
            and value.active_child_workflow_id is None
            and not value.reconciliation_pending
            and value.last_completion_fingerprint is not None
        ),
        timeout_seconds=timeout_seconds,
    )
    if completed.last_team_run_id is None:
        raise RuntimeError("settled Program Supervisor has no completed child TeamRun")
    completion: ProgramSupervisorCompletionPersistenceV2 = await sync_to_async(
        load_program_supervisor_completion_persistence_v2,
        thread_sensitive=True,
    )(
        organization_id=prepared.organization_id,
        growth_program_id=prepared.growth_program_id,
        team_run_id=UUID(completed.last_team_run_id),
    )
    if stop_after_completion:
        stop = await sync_to_async(
            prepare_program_supervisor_stop_v2,
            thread_sensitive=True,
        )(
            organization_id=prepared.organization_id,
            growth_program_id=prepared.growth_program_id,
        )
        if completed.status.value != "STOPPED":
            await dispatcher.stop(prepared.workflow_id, stop.control_command)
            await sync_to_async(_mark_runtime_command_delivered, thread_sensitive=True)(
                organization_id=stop.organization_id,
                runtime_binding_id=stop.runtime_binding_id,
                runtime_command_id=stop.runtime_command_id,
            )
        result = await asyncio.wait_for(
            dispatcher.get_result(prepared.workflow_id),
            timeout=timeout_seconds,
        )
        # Close the post-signal/pre-receipt crash window.  A retry may observe
        # an already STOPPED chain while its PG command is still PENDING.
        await sync_to_async(_mark_runtime_command_delivered, thread_sensitive=True)(
            organization_id=stop.organization_id,
            runtime_binding_id=stop.runtime_binding_id,
            runtime_command_id=stop.runtime_command_id,
        )
        _first_run_id, result_run_id = await _describe_run_ids(handle)
        await sync_to_async(record_program_supervisor_stopped_v2, thread_sensitive=True)(
            prepared=stop,
            result_run_id=result_run_id,
            result=result,
        )
    else:
        raise ValueError("Slice 4 acceptance must explicitly stop the long-lived test chain")
    return ProgramSupervisorExecutionV2(
        workflow_id=prepared.workflow_id,
        first_execution_run_id=first_run_id,
        result_run_id=result_run_id,
        child_workflow_id=completion.child_workflow_id,
        child_workflow_run_id=completion.child_workflow_run_id,
        child_team_run_id=str(completion.team_run_id),
        campaign_ref=completion.campaign_ref,
        start_receipt_hash=start_receipt.content_hash,
        completion_receipt_hash=completion.content_hash,
        continuation_count=result.continuation_count,
        completed_snapshot=completed,
        result=result,
    )


@transaction.atomic
def _mark_runtime_command_delivered(
    *,
    organization_id,
    runtime_binding_id,
    runtime_command_id,
) -> None:
    try:
        command = RuntimeCommand.objects.select_for_update().get(
            id=runtime_command_id,
            organization_id=organization_id,
            runtime_binding_id=runtime_binding_id,
        )
    except RuntimeCommand.DoesNotExist as exc:
        raise RuntimeError("Program Supervisor runtime command disappeared") from exc
    if command.status in {RuntimeCommandStatus.DELIVERED, RuntimeCommandStatus.APPLIED}:
        return
    if command.status not in {
        RuntimeCommandStatus.PENDING,
        RuntimeCommandStatus.OUTBOXED,
    }:
        raise RuntimeError("Program Supervisor runtime command is not deliverable")
    command.status = RuntimeCommandStatus.DELIVERED
    command.delivered_at = command.delivered_at or timezone.now()
    command.save(update_fields=["status", "delivered_at", "updated_at"])


@transaction.atomic
def _mark_catalog_wake_applied(
    *,
    prepared: PreparedProgramSupervisorCatalogWakeV2,
) -> None:
    try:
        command = RuntimeCommand.objects.select_for_update().get(
            id=prepared.runtime_command_id,
            organization_id=prepared.organization_id,
            runtime_binding_id=prepared.runtime_binding_id,
        )
    except RuntimeCommand.DoesNotExist as exc:
        raise RuntimeError("Program Supervisor Catalog wake command disappeared") from exc
    if (
        command.domain_revision != prepared.wake_command.domain_revision
        or command.payload.get("team_event_ref") != prepared.wake_command.event_ref
    ):
        raise RuntimeError("Program Supervisor Catalog wake command drifted")
    if command.status == RuntimeCommandStatus.APPLIED:
        return
    if command.status not in {
        RuntimeCommandStatus.PENDING,
        RuntimeCommandStatus.OUTBOXED,
        RuntimeCommandStatus.DELIVERED,
    }:
        raise RuntimeError("Program Supervisor Catalog wake command is not dispatchable")
    command.status = RuntimeCommandStatus.APPLIED
    command.delivered_at = command.delivered_at or timezone.now()
    command.applied_at = timezone.now()
    command.save(
        update_fields=[
            "status",
            "delivered_at",
            "applied_at",
            "updated_at",
        ]
    )


async def dispatch_catalog_team_event_wake_v2(
    client: Client,
    *,
    prepared: PreparedProgramSupervisorCatalogWakeV2,
    timeout_seconds: float = 30,
) -> ProgramSupervisorCatalogWakeExecutionV2:
    """Signal one durable TeamEvent by stable ID and await causal application."""

    dispatcher = ProgramSupervisorDispatcherV2(client, task_queue=prepared.task_queue)
    await dispatcher.wake(prepared.workflow_id, prepared.wake_command)
    await sync_to_async(_mark_runtime_command_delivered, thread_sensitive=True)(
        organization_id=prepared.organization_id,
        runtime_binding_id=prepared.runtime_binding_id,
        runtime_command_id=prepared.runtime_command_id,
    )
    snapshot = await _wait_for_snapshot(
        dispatcher,
        workflow_id=prepared.workflow_id,
        predicate=lambda value: (
            value.last_applied_revision >= prepared.wake_command.domain_revision
            and value.status.value in {"PAUSED", "DRAINING"}
        ),
        timeout_seconds=timeout_seconds,
    )
    await sync_to_async(_mark_catalog_wake_applied, thread_sensitive=True)(prepared=prepared)
    return ProgramSupervisorCatalogWakeExecutionV2(
        workflow_id=prepared.workflow_id,
        command_id=str(prepared.runtime_command_id),
        snapshot=snapshot,
    )
