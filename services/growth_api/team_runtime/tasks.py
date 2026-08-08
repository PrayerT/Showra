from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from growth_runtime.autopilot_contracts import (
    AutopilotRootInputV1,
    AutopilotWakeCommandV1,
)
from growth_runtime.autopilot_dispatcher import AutopilotRuntimeDispatcherV1
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.contracts import (
    RuntimeCancelCommandV1,
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorInputV1,
    TeamRunInputV1,
    TeamRunTerminalV1,
)
from growth_runtime.dispatcher import TemporalRuntimeDispatcher
from growth_runtime.runtime import (
    TemporalWorkflowExecutionDescription,
    connect_runtime_client,
    describe_workflow_execution,
)

from .models import (
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItemStatus,
)
from .services import (
    apply_supervisor_snapshot,
    cancel_open_runtime_probe_runs,
    finalize_runtime_probe_terminal,
    reconcile_closed_workflow_terminal,
)


@dataclass(frozen=True, slots=True)
class PreparedRuntimeDispatch:
    outbox_id: uuid.UUID
    command_id: uuid.UUID
    message_type: str
    workflow_id: str
    namespace: str
    task_queue: str
    execution_profile: str = ExecutionProfile.RUNTIME_PROBE
    supervisor_input: SupervisorInputV1 | None = None
    autopilot_input: AutopilotRootInputV1 | None = None
    control_command: RuntimeControlCommandV1 | None = None
    wake_command: RuntimeWakeCommandV1 | None = None
    autopilot_wake_command: AutopilotWakeCommandV1 | None = None
    cancel_command: RuntimeCancelCommandV1 | None = None
    terminal: TeamRunTerminalV1 | None = None


@shared_task(bind=True, max_retries=4, name="growth.runtime.dispatch_outbox")
def dispatch_runtime_outbox_message(self, message_id: str) -> dict[str, str]:
    prepared = _claim_and_prepare(uuid.UUID(message_id))
    if prepared is None:
        return {"status": "noop", "message_id": message_id}
    try:
        if prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
            assert prepared.terminal is not None
            finalize_runtime_probe_terminal(terminal=prepared.terminal)
        runtime_result = asyncio.run(_dispatch_to_temporal(prepared))
    except Exception as exc:
        if prepared.message_type == RuntimeCommandType.STOP:
            try:
                binding_id = (
                    RuntimeOutboxMessage.objects.filter(pk=prepared.outbox_id)
                    .values_list("runtime_binding_id", flat=True)
                    .get()
                )
                reconciliation = _try_reconcile_closed_execution(binding_id)
            except Exception:
                reconciliation = None
            if reconciliation is not None:
                return {
                    "status": "already_closed",
                    "message_id": message_id,
                    "close_status": str(reconciliation["close_status"]),
                }
        terminal = _record_dispatch_failure(prepared.outbox_id, exc)
        if terminal:
            return {"status": "dead_letter", "message_id": message_id}
        raise self.retry(exc=exc, countdown=2) from exc
    _record_dispatch_success(prepared, runtime_result)
    return {"status": "delivered", "message_id": message_id}


@shared_task(name="growth.runtime.dispatch_pending_outbox")
def dispatch_pending_runtime_outbox(*, batch_size: int = 100) -> int:
    message_ids = list(
        RuntimeOutboxMessage.objects.filter(
            status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED],
            available_at__lte=timezone.now(),
        )
        .order_by("available_at", "created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    for message_id in message_ids:
        dispatch_runtime_outbox_message.delay(str(message_id))
    return len(message_ids)


@shared_task(bind=True, max_retries=4, name="growth.runtime.reconcile_binding")
def reconcile_runtime_binding(self, binding_id: str) -> dict[str, str]:
    binding = TeamRuntimeBinding.objects.get(pk=binding_id)
    try:
        snapshot = asyncio.run(
            _query_supervisor(
                namespace=binding.temporal_namespace,
                task_queue=binding.task_queue,
                workflow_id=binding.workflow_id,
                execution_profile=binding.execution_profile,
            )
        )
        apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)
        binding.refresh_from_db(fields=["desired_state", "observed_state"])
        if (
            binding.desired_state == RuntimeDesiredState.STOPPED
            and binding.observed_state != RuntimeObservedState.STOPPED
        ):
            reconciliation = _try_reconcile_closed_execution(binding.id)
            if reconciliation is not None:
                return {
                    "status": "closed_reconciled",
                    "binding_id": binding_id,
                    "close_status": str(reconciliation["close_status"]),
                }
    except Exception as exc:
        reconciliation = _try_reconcile_closed_execution(binding.id)
        if reconciliation is not None:
            return {
                "status": "closed_reconciled",
                "binding_id": binding_id,
                "close_status": str(reconciliation["close_status"]),
            }
        raise self.retry(exc=exc, countdown=3) from exc
    return {"status": "reconciled", "binding_id": binding_id}


async def _describe_workflow_execution(
    *,
    namespace: str,
    task_queue: str,
    workflow_id: str,
) -> TemporalWorkflowExecutionDescription:
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=namespace,
        task_queue=task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    return await describe_workflow_execution(client, workflow_id=workflow_id)


def _try_reconcile_closed_execution(
    binding_id: uuid.UUID | str,
) -> dict[str, Any] | None:
    """Describe and settle only the exact closed execution for a STOPPED binding."""

    try:
        binding = TeamRuntimeBinding.objects.get(pk=binding_id)
        expected = {
            "organization_id": str(binding.organization_id),
            "team_id": str(binding.team_id),
            "runtime_binding_id": str(binding.id),
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "expected_workflow_run_id": binding.latest_workflow_run_id,
        }
        description = asyncio.run(
            _describe_workflow_execution(
                namespace=binding.temporal_namespace,
                task_queue=binding.task_queue,
                workflow_id=binding.workflow_id,
            )
        )
        return reconcile_closed_workflow_terminal(
            binding_id=binding.id,
            receipt={
                **expected,
                "workflow_id": description.workflow_id,
                "workflow_run_id": description.workflow_run_id,
                "close_status": description.close_status,
                "closed_at": description.closed_at,
            },
        )
    except Exception:
        # The normal retry/dead-letter path remains authoritative for network
        # errors, RUNNING executions, stale Runs, and every fence mismatch.
        return None


@shared_task(name="growth.runtime.reconcile_open_bindings")
def reconcile_open_runtime_bindings(*, batch_size: int = 100) -> int:
    binding_ids = list(
        TeamRuntimeBinding.objects.exclude(observed_state=RuntimeObservedState.STOPPED)
        .order_by("last_heartbeat_at", "created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    for binding_id in binding_ids:
        reconcile_runtime_binding.delay(str(binding_id))
    return len(binding_ids)


@transaction.atomic
def _claim_and_prepare(message_id: uuid.UUID) -> PreparedRuntimeDispatch | None:
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related(
            "command",
            "runtime_binding",
            "command__team_run",
            "command__team_run__team",
        )
        .get(pk=message_id)
    )
    if message.status in [OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER]:
        return None
    now = timezone.now()
    if (
        message.status == OutboxStatus.DISPATCHING
        and message.leased_until
        and message.leased_until > now
    ):
        return None
    if message.attempt_count >= message.max_attempts:
        message.status = OutboxStatus.DEAD_LETTER
        message.last_error = "OUTBOX_ATTEMPTS_EXHAUSTED"
        message.save(update_fields=["status", "last_error", "updated_at"])
        if message.command_id:
            _mark_command_failed(message.command, "OUTBOX_ATTEMPTS_EXHAUSTED")
        return None
    if message.command is None or message.runtime_binding is None:
        message.status = OutboxStatus.DEAD_LETTER
        message.last_error = "OUTBOX_TARGET_MISSING"
        message.save(update_fields=["status", "last_error", "updated_at"])
        return None

    command = message.command
    binding = TeamRuntimeBinding.objects.select_for_update().get(pk=message.runtime_binding_id)
    if (
        RuntimeOutboxMessage.objects.filter(
            runtime_binding=binding,
            command__domain_revision__lt=command.domain_revision,
        )
        .exclude(status__in=[OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER])
        .exists()
    ):
        # Claiming the binding row serializes workers. A later causal revision
        # remains pending until every earlier outbox message is settled.
        return None

    message.status = OutboxStatus.DISPATCHING
    message.attempt_count += 1
    message.leased_until = now + timedelta(seconds=30)
    message.save(update_fields=["status", "attempt_count", "leased_until", "updated_at"])
    if (
        command.runtime_binding_id != binding.id
        or command.organization_id != message.organization_id
        or command.team_id != message.team_id
        or command.execution_mode != message.execution_mode
        or command.target_generation != binding.generation
    ):
        message.status = OutboxStatus.DEAD_LETTER
        message.leased_until = None
        message.last_error = "RUNTIME_COMMAND_FENCE_MISMATCH"
        message.save(update_fields=["status", "leased_until", "last_error", "updated_at"])
        _mark_command_failed(command, "RUNTIME_COMMAND_FENCE_MISMATCH")
        return None
    base = {
        "outbox_id": message.id,
        "command_id": command.id,
        "message_type": message.message_type,
        "workflow_id": message.workflow_id,
        "namespace": message.temporal_namespace,
        "task_queue": binding.task_queue,
        "execution_profile": binding.execution_profile,
    }
    if message.message_type == RuntimeCommandType.START:
        if binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
            return PreparedRuntimeDispatch(
                **base,
                autopilot_input=_autopilot_input(command),
            )
        if binding.execution_profile != ExecutionProfile.RUNTIME_PROBE:
            raise RuntimeError(
                f"unsupported runtime execution profile: {binding.execution_profile}"
            )
        probe = _probe_input(command)
        return PreparedRuntimeDispatch(
            **base,
            supervisor_input=SupervisorInputV1(
                organization_id=str(binding.organization_id),
                team_id=str(binding.team_id),
                runtime_binding_id=str(binding.id),
                activation_epoch=binding.activation_epoch,
                binding_generation=binding.generation,
                domain_revision=command.domain_revision,
                initial_probe=probe,
                continue_as_new_every=int(
                    getattr(settings, "GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY", 100)
                ),
            ),
        )
    control = RuntimeControlCommandV1(
        command_id=str(command.id),
        organization_id=str(binding.organization_id),
        team_id=str(binding.team_id),
        runtime_binding_id=str(binding.id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
    )
    if message.message_type == RuntimeCommandType.WAKE:
        if binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
            return PreparedRuntimeDispatch(
                **base,
                autopilot_wake_command=AutopilotWakeCommandV1(
                    **control.model_dump(exclude={"schema_version"}),
                ),
            )
        return PreparedRuntimeDispatch(
            **base,
            wake_command=RuntimeWakeCommandV1(
                **control.model_dump(exclude={"schema_version"}),
                probe=_probe_input(command),
            ),
        )
    if message.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
        probe = _probe_input(command)
        return PreparedRuntimeDispatch(
            **base,
            cancel_command=RuntimeCancelCommandV1(
                **control.model_dump(exclude={"schema_version"}),
                team_run_id=probe.team_run_id,
                child_workflow_id=probe.child_workflow_id,
                desired_state=_desired_state_at_revision(command),
            ),
            terminal=TeamRunTerminalV1(
                **probe.model_dump(exclude={"schema_version"}),
                final_status="CANCELLED",
                error_code="TEAM_RUN_CANCEL_REQUESTED",
            ),
        )
    return PreparedRuntimeDispatch(**base, control_command=control)


def _autopilot_input(command) -> AutopilotRootInputV1:
    binding = command.runtime_binding
    if (
        binding.execution_mode != "DRY_RUN"
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id is None
        or binding.scenario_version is None
        or not binding.scenario_content_hash
        or command.payload.get("execution_profile") != ExecutionProfile.OFFLINE_REPLAY
        or str(command.payload.get("scenario_id")) != str(binding.scenario_id)
    ):
        raise RuntimeError("OFFLINE_REPLAY START command failed its binding fence")
    team_run = command.team_run
    if team_run is not None and (
        team_run.organization_id != binding.organization_id
        or team_run.team_id != binding.team_id
        or team_run.runtime_binding_id != binding.id
        or team_run.execution_mode != binding.execution_mode
        or team_run.scenario_id != binding.scenario_id
    ):
        raise RuntimeError("OFFLINE_REPLAY START TeamRun failed its binding fence")
    return AutopilotRootInputV1(
        organization_id=str(binding.organization_id),
        team_id=str(binding.team_id),
        runtime_binding_id=str(binding.id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
        scenario_id=str(binding.scenario_id),
        scenario_version=binding.scenario_version,
        scenario_content_hash=binding.scenario_content_hash.removeprefix("sha256:"),
        mandate_ref=f"growth-mandate:{binding.mandate_id}:v{binding.mandate_version}",
        mandate_version=binding.mandate_version,
        initial_portfolio_team_run_id=str(team_run.id) if team_run is not None else None,
        run_vertical_slice=True,
        continue_as_new_every=int(getattr(settings, "GROWTH_AUTOPILOT_CONTINUE_AS_NEW_EVERY", 20)),
    )


def _probe_input(command) -> TeamRunInputV1:
    team_run = command.team_run
    if team_run is None:
        raise RuntimeError("runtime probe command has no TeamRun")
    work_item_id = command.payload.get("work_item_id")
    work_items = team_run.work_items.filter(organization=command.organization)
    work_item = work_items.get(pk=work_item_id) if work_item_id else work_items.get()
    binding = command.runtime_binding
    return TeamRunInputV1(
        organization_id=str(command.organization_id),
        team_id=str(command.team_id),
        runtime_binding_id=str(binding.id),
        team_run_id=str(team_run.id),
        work_item_id=str(work_item.id),
        child_workflow_id=team_run.child_workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        deadline_seconds=int(team_run.limits.get("deadline_seconds", 60)),
        recovery_delay_seconds=int(team_run.limits.get("recovery_delay_seconds", 0)),
    )


def _desired_state_at_revision(command) -> str:
    state_command = (
        RuntimeCommand.objects.filter(
            runtime_binding_id=command.runtime_binding_id,
            domain_revision__lte=command.domain_revision,
            command_type__in=[
                RuntimeCommandType.START,
                RuntimeCommandType.PAUSE,
                RuntimeCommandType.RESUME,
                RuntimeCommandType.STOP,
            ],
        )
        .order_by("-domain_revision", "-created_at")
        .values_list("command_type", flat=True)
        .first()
    )
    return {
        RuntimeCommandType.PAUSE: "PAUSED",
        RuntimeCommandType.STOP: "STOPPED",
    }.get(state_command, "RUNNING")


async def _dispatch_to_temporal(prepared: PreparedRuntimeDispatch) -> dict[str, Any]:
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=prepared.namespace,
        task_queue=prepared.task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    if prepared.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
        dispatcher = AutopilotRuntimeDispatcherV1(client, task_queue=prepared.task_queue)
        if prepared.message_type == RuntimeCommandType.START:
            assert prepared.autopilot_input is not None
            handle = await dispatcher.start_root(
                prepared.workflow_id,
                prepared.autopilot_input,
            )
            return {
                "workflow_run_id": (handle.result_run_id or handle.first_execution_run_id or "")
            }
        if prepared.message_type == RuntimeCommandType.PAUSE:
            assert prepared.control_command is not None
            await dispatcher.pause(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.RESUME:
            assert prepared.control_command is not None
            await dispatcher.resume(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.STOP:
            assert prepared.control_command is not None
            await dispatcher.stop(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.WAKE:
            assert prepared.autopilot_wake_command is not None
            await dispatcher.wake(
                prepared.workflow_id,
                prepared.autopilot_wake_command,
            )
        else:
            raise RuntimeError(
                f"unsupported OFFLINE_REPLAY runtime message type: {prepared.message_type}"
            )
        return {}
    if prepared.execution_profile != ExecutionProfile.RUNTIME_PROBE:
        raise RuntimeError(f"unsupported runtime execution profile: {prepared.execution_profile}")
    dispatcher = TemporalRuntimeDispatcher(client, task_queue=prepared.task_queue)
    if prepared.message_type == RuntimeCommandType.START:
        assert prepared.supervisor_input is not None
        handle = await dispatcher.start_supervisor(
            prepared.workflow_id,
            prepared.supervisor_input,
        )
        return {"workflow_run_id": handle.result_run_id or handle.first_execution_run_id or ""}
    if prepared.message_type == RuntimeCommandType.PAUSE:
        assert prepared.control_command is not None
        await dispatcher.pause(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.RESUME:
        assert prepared.control_command is not None
        await dispatcher.resume(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.STOP:
        assert prepared.control_command is not None
        await dispatcher.stop(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.WAKE:
        assert prepared.wake_command is not None
        await dispatcher.wake(prepared.workflow_id, prepared.wake_command)
    elif prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
        assert prepared.cancel_command is not None
        await dispatcher.cancel_team_run(prepared.workflow_id, prepared.cancel_command)
    else:
        raise RuntimeError(f"unsupported runtime message type: {prepared.message_type}")
    return {}


async def _query_supervisor(
    *,
    namespace: str,
    task_queue: str,
    workflow_id: str,
    execution_profile: str,
):
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=namespace,
        task_queue=task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    if execution_profile == ExecutionProfile.OFFLINE_REPLAY:
        dispatcher = AutopilotRuntimeDispatcherV1(client, task_queue=task_queue)
        return await dispatcher.get_snapshot(workflow_id)
    if execution_profile != ExecutionProfile.RUNTIME_PROBE:
        raise RuntimeError(f"unsupported runtime execution profile: {execution_profile}")
    dispatcher = TemporalRuntimeDispatcher(client, task_queue=task_queue)
    return await dispatcher.get_snapshot(workflow_id)


@transaction.atomic
def _record_dispatch_success(
    prepared: PreparedRuntimeDispatch,
    runtime_result: dict[str, Any],
) -> None:
    now = timezone.now()
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related(
            "command",
            "runtime_binding",
            "command__team_run",
        )
        .get(pk=prepared.outbox_id)
    )
    if message.status == OutboxStatus.DELIVERED:
        return
    message.status = OutboxStatus.DELIVERED
    message.delivered_at = now
    message.leased_until = None
    message.last_error = ""
    message.save(
        update_fields=[
            "status",
            "delivered_at",
            "leased_until",
            "last_error",
            "updated_at",
        ]
    )
    command = message.command
    if command.status not in [RuntimeCommandStatus.APPLIED, RuntimeCommandStatus.FAILED]:
        command.status = RuntimeCommandStatus.DELIVERED
    command.delivered_at = now
    command.save(update_fields=["status", "delivered_at", "updated_at"])
    binding = message.runtime_binding
    if prepared.message_type == RuntimeCommandType.START:
        if binding.desired_state != RuntimeDesiredState.STOPPED and binding.observed_state in {
            RuntimeObservedState.PROVISIONED,
            RuntimeObservedState.STARTING,
        }:
            binding.observed_state = RuntimeObservedState.STARTING
        binding.latest_workflow_run_id = str(runtime_result.get("workflow_run_id", ""))
        binding.started_at = binding.started_at or now
        binding.last_heartbeat_at = now
        binding.save(
            update_fields=[
                "observed_state",
                "latest_workflow_run_id",
                "started_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )
    elif prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN and command.team_run_id:
        team_run = command.team_run
        if team_run.status in [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING]:
            team_run.status = TeamRunStatus.CANCELLED
            team_run.completed_at = now
            team_run.save(update_fields=["status", "completed_at", "updated_at"])
            team_run.work_items.filter(
                status__in=[TeamWorkItemStatus.QUEUED, TeamWorkItemStatus.RUNNING]
            ).update(status=TeamWorkItemStatus.CANCELLED)
        command.status = RuntimeCommandStatus.APPLIED
        command.applied_at = now
        command.save(update_fields=["status", "applied_at", "updated_at"])
    elif (
        prepared.message_type == RuntimeCommandType.STOP
        and binding.execution_profile == ExecutionProfile.RUNTIME_PROBE
    ):
        cancel_open_runtime_probe_runs(binding_id=binding.id)

    if getattr(settings, "GROWTH_RUNTIME_AUTODISPATCH", True):
        transaction.on_commit(lambda: reconcile_runtime_binding.delay(str(binding.id)))


@transaction.atomic
def _record_dispatch_failure(message_id: uuid.UUID, exc: Exception) -> bool:
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related("command")
        .get(pk=message_id)
    )
    if message.status == OutboxStatus.DELIVERED:
        return True
    terminal = message.attempt_count >= message.max_attempts
    message.status = OutboxStatus.DEAD_LETTER if terminal else OutboxStatus.FAILED
    message.leased_until = None
    message.available_at = timezone.now() + timedelta(seconds=min(30, 2**message.attempt_count))
    message.last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
    message.save(
        update_fields=[
            "status",
            "leased_until",
            "available_at",
            "last_error",
            "updated_at",
        ]
    )
    if terminal and message.command is not None:
        _mark_command_failed(message.command, "TEMPORAL_DISPATCH_FAILED", message.last_error)
    return terminal


def _mark_command_failed(command, error_code: str, details: str = "") -> None:
    command.status = RuntimeCommandStatus.FAILED
    command.failed_at = timezone.now()
    command.error_code = error_code
    command.error_details = {"message": details[:500]} if details else {}
    command.save(
        update_fields=[
            "status",
            "failed_at",
            "error_code",
            "error_details",
            "updated_at",
        ]
    )
