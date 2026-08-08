from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from growth_runtime.autopilot_contracts import (
    AutopilotRootInputV1,
    AutopilotWakeCommandV1,
)
from growth_runtime.contracts import (
    RuntimeCancelCommandV1,
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorSnapshotV1,
    SupervisorStatus,
    TeamRunInputV1,
)
from organizations.models import Organization
from team_runtime import tasks
from team_runtime.models import (
    AgentRole,
    CommandActorType,
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from team_runtime.services import RuntimePersistenceConflict
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

pytestmark = pytest.mark.django_db


@dataclass(frozen=True, slots=True)
class RuntimeOutboxGraph:
    organization: Organization
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    team_run: TeamRun
    work_item: TeamWorkItem
    command: RuntimeCommand
    outbox: RuntimeOutboxMessage


@pytest.fixture(autouse=True)
def _runtime_settings(settings: Any) -> None:
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    settings.GROWTH_TEMPORAL_ADDRESS = "temporal.invalid:7233"
    settings.GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY = 7


def _create_graph(
    slug: str,
    *,
    command_type: str = RuntimeCommandType.START,
    max_attempts: int = 5,
    team_run_status: str = TeamRunStatus.QUEUED,
    work_item_status: str = TeamWorkItemStatus.QUEUED,
) -> RuntimeOutboxGraph:
    now = timezone.now()
    correlation_id = uuid.uuid4()
    organization = Organization.objects.create(name=slug, slug=slug)
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="runtime-probe-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MONTHLY",
        status=MandateStatus.ACTIVE,
        version=1,
    )
    desired_state = {
        RuntimeCommandType.PAUSE: RuntimeDesiredState.PAUSED,
        RuntimeCommandType.STOP: RuntimeDesiredState.STOPPED,
    }.get(command_type, RuntimeDesiredState.RUNNING)
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ExecutionProfile.RUNTIME_PROBE,
        activation_epoch=3,
        generation=5,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-runtime-probe-v1",
        workflow_id=f"growth-supervisor:{organization.id}:3",
        desired_state=desired_state,
        observed_state=RuntimeObservedState.PROVISIONED,
        last_domain_revision=11,
        correlation_id=correlation_id,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    team_run = TeamRun.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.DRY_RUN,
        trigger_type=TeamRunTriggerType.RUNTIME_PROBE,
        mandate=mandate,
        mandate_version=mandate.version,
        limits={"deadline_seconds": 45},
        status=team_run_status,
        child_workflow_id=f"growth-team-run:{organization.id}:1",
        deadline_at=now + timedelta(minutes=5),
        started_at=now if team_run_status == TeamRunStatus.RUNNING else None,
        correlation_id=correlation_id,
    )
    work_item = TeamWorkItem.objects.create(
        organization=organization,
        team_run=team_run,
        execution_mode=ExecutionMode.DRY_RUN,
        assigned_role=AgentRole.GROWTH_LEAD,
        work_type="RUNTIME_PROBE",
        subject_type="CompanyGrowthTeam",
        subject_id=team.id,
        idempotency_key=f"runtime-probe:{team_run.id}",
        status=work_item_status,
        attempt_count=1 if work_item_status == TeamWorkItemStatus.RUNNING else 0,
        max_attempts=3,
        not_before=now,
        deadline_at=now + timedelta(minutes=5),
        agent_definition_version="showra_growth_runtime_probe_v1",
        prompt_version="showra-growth-runtime-probe-prompt-v1",
        model_snapshot="showra-growth-runtime-probe-test-model-v1",
        toolset_version="showra-growth-no-business-providers-v1",
        correlation_id=correlation_id,
    )
    payload: dict[str, str] = {}
    if command_type in {RuntimeCommandType.START, RuntimeCommandType.WAKE}:
        payload = {
            "team_run_id": str(team_run.id),
            "work_item_id": str(work_item.id),
        }
    elif command_type == RuntimeCommandType.CANCEL_TEAM_RUN:
        payload = {"child_workflow_id": team_run.child_workflow_id}
    expected_state = {
        RuntimeCommandType.START: RuntimeObservedState.RUNNING,
        RuntimeCommandType.PAUSE: RuntimeObservedState.PAUSED,
        RuntimeCommandType.RESUME: RuntimeObservedState.RUNNING,
        RuntimeCommandType.STOP: RuntimeObservedState.STOPPED,
        RuntimeCommandType.WAKE: "RUN_COMPLETED",
        RuntimeCommandType.CANCEL_TEAM_RUN: TeamRunStatus.CANCELLED,
    }[command_type]
    command = RuntimeCommand.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        team_run=(
            team_run
            if command_type
            in {
                RuntimeCommandType.START,
                RuntimeCommandType.WAKE,
                RuntimeCommandType.CANCEL_TEAM_RUN,
            }
            else None
        ),
        execution_mode=ExecutionMode.DRY_RUN,
        command_type=command_type,
        idempotency_key=f"command:{slug}:{command_type}",
        request_hash=f"request:{slug}:{command_type}",
        payload=payload,
        target_generation=binding.generation,
        expected_state=expected_state,
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=binding.last_domain_revision,
        actor_type=CommandActorType.SYSTEM,
        actor_id="runtime-outbox-test",
        correlation_id=correlation_id,
    )
    outbox = RuntimeOutboxMessage.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        command=command,
        execution_mode=ExecutionMode.DRY_RUN,
        temporal_namespace=binding.temporal_namespace,
        workflow_id=binding.workflow_id,
        message_type=command_type,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{command.id}",
        payload_hash=f"payload:{command.id}",
        idempotency_key=f"runtime-command-delivery:{command.id}",
        status=OutboxStatus.PENDING,
        max_attempts=max_attempts,
        correlation_id=correlation_id,
    )
    return RuntimeOutboxGraph(
        organization=organization,
        team=team,
        binding=binding,
        team_run=team_run,
        work_item=work_item,
        command=command,
        outbox=outbox,
    )


def test_start_claim_builds_fenced_dtos_and_success_updates_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-start-success")
    captured: list[tasks.PreparedRuntimeDispatch] = []

    async def dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        captured.append(prepared)
        return {"workflow_run_id": "temporal-run-start-1"}

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", dispatch)

    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    assert response == {"status": "delivered", "message_id": str(graph.outbox.id)}
    assert len(captured) == 1
    prepared = captured[0]
    assert prepared.message_type == RuntimeCommandType.START
    assert prepared.workflow_id == graph.binding.workflow_id
    assert prepared.namespace == graph.binding.temporal_namespace
    assert prepared.task_queue == graph.binding.task_queue
    assert prepared.control_command is None
    assert prepared.wake_command is None
    supervisor_input = prepared.supervisor_input
    assert supervisor_input is not None
    assert supervisor_input.organization_id == str(graph.organization.id)
    assert supervisor_input.team_id == str(graph.team.id)
    assert supervisor_input.runtime_binding_id == str(graph.binding.id)
    assert supervisor_input.activation_epoch == graph.binding.activation_epoch
    assert supervisor_input.binding_generation == graph.binding.generation
    assert supervisor_input.domain_revision == graph.command.domain_revision
    assert supervisor_input.execution_profile == "RUNTIME_PROBE"
    assert supervisor_input.scenario_id is None
    assert supervisor_input.continue_as_new_every == 7
    probe = supervisor_input.initial_probe
    assert probe.team_run_id == str(graph.team_run.id)
    assert probe.work_item_id == str(graph.work_item.id)
    assert probe.child_workflow_id == graph.team_run.child_workflow_id
    assert probe.deadline_seconds == 45

    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    graph.binding.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.DELIVERED
    assert graph.outbox.attempt_count == 1
    assert graph.outbox.delivered_at is not None
    assert graph.outbox.leased_until is None
    assert graph.command.status == RuntimeCommandStatus.DELIVERED
    assert graph.command.delivered_at is not None
    assert graph.binding.observed_state == RuntimeObservedState.STARTING
    assert graph.binding.latest_workflow_run_id == "temporal-run-start-1"


def test_offline_replay_start_claim_builds_ref_only_autopilot_root_input() -> None:
    organization = Organization.objects.create(
        name="offline-root-outbox",
        slug="offline-root-outbox",
    )
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.ACTIVE,
        agent_roster_version="showra-growth-team-roster-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MONTHLY",
        status=MandateStatus.ACTIVE,
        version=2,
    )
    scenario_id = uuid.uuid4()
    correlation_id = uuid.uuid4()
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        simulation=True,
        scenario_id=scenario_id,
        scenario_version=3,
        scenario_content_hash=f"sha256:{'a' * 64}",
        activation_epoch=4,
        generation=2,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-portfolio-offline-replay-v1",
        workflow_id=f"growth-autopilot:{organization.id}:4:v1",
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.PROVISIONED,
        last_domain_revision=6,
        correlation_id=correlation_id,
    )
    team.active_runtime_binding = binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    command = RuntimeCommand.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=scenario_id,
        command_type=RuntimeCommandType.START,
        idempotency_key="offline-root-outbox:start",
        request_hash="offline-root-outbox:start:v1",
        payload={
            "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
            "scenario_id": str(scenario_id),
        },
        target_generation=binding.generation,
        expected_state=RuntimeObservedState.RUNNING,
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=binding.last_domain_revision,
        actor_type=CommandActorType.SYSTEM,
        actor_id="offline-root-test",
        correlation_id=correlation_id,
    )
    outbox = RuntimeOutboxMessage.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        command=command,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=scenario_id,
        temporal_namespace=binding.temporal_namespace,
        workflow_id=binding.workflow_id,
        message_type=RuntimeCommandType.START,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{command.id}",
        payload_hash=f"payload:{command.id}",
        idempotency_key=f"runtime-command-delivery:{command.id}",
        status=OutboxStatus.PENDING,
        correlation_id=correlation_id,
    )

    prepared = tasks._claim_and_prepare(outbox.id)

    assert prepared is not None
    assert prepared.execution_profile == ExecutionProfile.OFFLINE_REPLAY
    assert prepared.supervisor_input is None
    root_input = prepared.autopilot_input
    assert root_input is not None
    assert root_input.organization_id == str(organization.id)
    assert root_input.runtime_binding_id == str(binding.id)
    assert root_input.activation_epoch == binding.activation_epoch
    assert root_input.binding_generation == binding.generation
    assert root_input.domain_revision == binding.last_domain_revision
    assert root_input.scenario_id == str(scenario_id)
    assert root_input.scenario_version == 3
    assert root_input.scenario_content_hash == "a" * 64
    assert root_input.mandate_ref == f"growth-mandate:{mandate.id}:v2"
    assert root_input.initial_portfolio_team_run_id is None
    assert root_input.run_vertical_slice is True

    TeamRuntimeBinding.objects.filter(pk=binding.id).update(
        observed_state=RuntimeObservedState.RUNNING
    )
    tasks._record_dispatch_success(
        prepared,
        {"workflow_run_id": "offline-autopilot-root-run-v1"},
    )
    binding.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.RUNNING
    assert binding.latest_workflow_run_id == "offline-autopilot-root-run-v1"


def test_dispatch_failure_retries_then_dead_letters_at_max_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-dispatch-failure", max_attempts=2)

    async def fail_dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        raise RuntimeError(f"Temporal unavailable for {prepared.command_id}")

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", fail_dispatch)

    with pytest.raises(RuntimeError, match="Temporal unavailable"):
        tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.FAILED
    assert graph.outbox.attempt_count == 1
    assert graph.outbox.leased_until is None
    assert graph.outbox.available_at > timezone.now()
    assert graph.outbox.last_error.startswith("RuntimeError: Temporal unavailable")
    assert graph.command.status == RuntimeCommandStatus.OUTBOXED

    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))
    assert response == {"status": "dead_letter", "message_id": str(graph.outbox.id)}
    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.DEAD_LETTER
    assert graph.outbox.attempt_count == 2
    assert graph.command.status == RuntimeCommandStatus.FAILED
    assert graph.command.failed_at is not None
    assert graph.command.error_code == "TEMPORAL_DISPATCH_FAILED"
    assert "Temporal unavailable" in graph.command.error_details["message"]


@pytest.mark.parametrize("close_status", ["COMPLETED", "FAILED", "CANCELED"])
def test_stop_reconciles_an_exact_already_closed_temporal_execution(
    monkeypatch: pytest.MonkeyPatch,
    close_status: str,
) -> None:
    graph = _create_graph(
        f"runtime-stop-already-closed-{close_status.lower()}",
        command_type=RuntimeCommandType.STOP,
    )
    run_id = f"closed-run-{close_status.lower()}"
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id=run_id,
    )
    CompanyGrowthTeam.objects.filter(pk=graph.team.id).update(
        status=TeamStatus.PAUSED,
        pause_reason="STOP_REQUESTED",
    )
    RuntimeCommand.objects.filter(pk=graph.command.id).update(
        status=RuntimeCommandStatus.FAILED,
        failed_at=timezone.now(),
        error_code="TEMPORAL_DISPATCH_FAILED",
        error_details={"message": "workflow already completed"},
    )
    RuntimeOutboxMessage.objects.filter(pk=graph.outbox.id).update(
        status=OutboxStatus.FAILED,
        attempt_count=1,
        last_error="RPCError: workflow already completed",
    )

    async def fail_closed_dispatch(
        prepared: tasks.PreparedRuntimeDispatch,
    ) -> dict[str, str]:
        raise RuntimeError(f"workflow already closed: {prepared.workflow_id}")

    async def describe_closed(**kwargs: str) -> tasks.TemporalWorkflowExecutionDescription:
        return tasks.TemporalWorkflowExecutionDescription(
            workflow_id=kwargs["workflow_id"],
            workflow_run_id=run_id,
            close_status=close_status,
            closed_at=timezone.now().isoformat(),
        )

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", fail_closed_dispatch)
    monkeypatch.setattr(tasks, "_describe_workflow_execution", describe_closed)

    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    assert response == {
        "status": "already_closed",
        "message_id": str(graph.outbox.id),
        "close_status": close_status,
    }
    graph.binding.refresh_from_db()
    graph.team.refresh_from_db()
    graph.command.refresh_from_db()
    graph.outbox.refresh_from_db()
    assert graph.binding.desired_state == RuntimeDesiredState.STOPPED
    assert graph.binding.observed_state == RuntimeObservedState.STOPPED
    assert graph.binding.stopped_at is not None
    assert graph.binding.latest_workflow_run_id == run_id
    assert graph.team.active_runtime_binding_id is None
    assert graph.team.status == TeamStatus.READY
    assert graph.command.status == RuntimeCommandStatus.APPLIED
    assert graph.command.error_code == "TEMPORAL_WORKFLOW_ALREADY_CLOSED"
    assert graph.command.error_details["close_status"] == close_status
    assert graph.command.error_details["workflow_run_id"] == run_id
    assert graph.command.error_details["previous_dispatch_error"]["error_code"] == (
        "TEMPORAL_DISPATCH_FAILED"
    )
    assert graph.outbox.status == OutboxStatus.DELIVERED
    assert graph.outbox.leased_until is None
    assert graph.outbox.last_error == f"TEMPORAL_WORKFLOW_ALREADY_CLOSED:{close_status}"

    replay = tasks._try_reconcile_closed_execution(graph.binding.id)
    assert replay is not None and replay["created"] is False


def test_periodic_reconcile_closes_a_failed_execution_after_stop_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph(
        "runtime-periodic-reconcile-closed",
        command_type=RuntimeCommandType.STOP,
    )
    run_id = "periodic-closed-run"
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id=run_id,
    )

    async def fail_snapshot(**kwargs: str) -> object:
        raise RuntimeError(f"closed workflow has no snapshot: {kwargs['workflow_id']}")

    async def describe_closed(**kwargs: str) -> tasks.TemporalWorkflowExecutionDescription:
        return tasks.TemporalWorkflowExecutionDescription(
            workflow_id=kwargs["workflow_id"],
            workflow_run_id=run_id,
            close_status="FAILED",
            closed_at=timezone.now().isoformat(),
        )

    monkeypatch.setattr(tasks, "_query_supervisor", fail_snapshot)
    monkeypatch.setattr(tasks, "_describe_workflow_execution", describe_closed)

    response = tasks.reconcile_runtime_binding.run(str(graph.binding.id))

    assert response == {
        "status": "closed_reconciled",
        "binding_id": str(graph.binding.id),
        "close_status": "FAILED",
    }
    graph.binding.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.STOPPED
    assert graph.command.status == RuntimeCommandStatus.APPLIED


def test_periodic_reconcile_describes_closed_after_a_stale_running_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph(
        "runtime-periodic-stale-snapshot-closed",
        command_type=RuntimeCommandType.STOP,
    )
    run_id = "stale-snapshot-closed-run"
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id=run_id,
    )

    async def stale_running_snapshot(**_: str) -> SupervisorSnapshotV1:
        return _snapshot(graph, status=SupervisorStatus.RUNNING)

    async def describe_closed(**kwargs: str) -> tasks.TemporalWorkflowExecutionDescription:
        return tasks.TemporalWorkflowExecutionDescription(
            workflow_id=kwargs["workflow_id"],
            workflow_run_id=run_id,
            close_status="FAILED",
            closed_at=timezone.now().isoformat(),
        )

    monkeypatch.setattr(tasks, "_query_supervisor", stale_running_snapshot)
    monkeypatch.setattr(tasks, "_describe_workflow_execution", describe_closed)

    response = tasks.reconcile_runtime_binding.run(str(graph.binding.id))

    assert response["status"] == "closed_reconciled"
    graph.binding.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.STOPPED
    assert graph.command.status == RuntimeCommandStatus.APPLIED


@pytest.mark.parametrize("mismatch", ["workflow_id", "workflow_run_id"])
def test_closed_execution_reconciliation_rejects_workflow_and_run_fence_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    mismatch: str,
) -> None:
    graph = _create_graph(
        f"runtime-closed-fence-{mismatch.replace('_', '-')}",
        command_type=RuntimeCommandType.STOP,
    )
    run_id = "expected-closed-run"
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id=run_id,
    )

    async def describe_mismatch(**kwargs: str) -> tasks.TemporalWorkflowExecutionDescription:
        return tasks.TemporalWorkflowExecutionDescription(
            workflow_id=(
                "another-stable-workflow" if mismatch == "workflow_id" else kwargs["workflow_id"]
            ),
            workflow_run_id=("another-run" if mismatch == "workflow_run_id" else run_id),
            close_status="FAILED",
            closed_at=timezone.now().isoformat(),
        )

    monkeypatch.setattr(tasks, "_describe_workflow_execution", describe_mismatch)

    assert tasks._try_reconcile_closed_execution(graph.binding.id) is None
    graph.binding.refresh_from_db()
    graph.team.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.RUNNING
    assert graph.team.active_runtime_binding_id == graph.binding.id
    assert graph.command.status == RuntimeCommandStatus.OUTBOXED


@pytest.mark.parametrize(
    ("desired_state", "close_status", "closed_at"),
    [
        (RuntimeDesiredState.RUNNING, "FAILED", "2026-08-08T00:00:00+00:00"),
        (RuntimeDesiredState.STOPPED, "RUNNING", ""),
    ],
)
def test_closed_execution_reconciliation_fails_closed_without_both_intents(
    monkeypatch: pytest.MonkeyPatch,
    desired_state: str,
    close_status: str,
    closed_at: str,
) -> None:
    graph = _create_graph(
        f"runtime-closed-intent-{desired_state.lower()}-{close_status.lower()}",
        command_type=RuntimeCommandType.STOP,
    )
    run_id = "closed-intent-fence-run"
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        desired_state=desired_state,
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id=run_id,
    )

    async def describe_execution(
        **kwargs: str,
    ) -> tasks.TemporalWorkflowExecutionDescription:
        return tasks.TemporalWorkflowExecutionDescription(
            workflow_id=kwargs["workflow_id"],
            workflow_run_id=run_id,
            close_status=close_status,
            closed_at=closed_at,
        )

    monkeypatch.setattr(tasks, "_describe_workflow_execution", describe_execution)

    assert tasks._try_reconcile_closed_execution(graph.binding.id) is None
    graph.binding.refresh_from_db()
    graph.team.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.RUNNING
    assert graph.team.active_runtime_binding_id == graph.binding.id
    assert graph.command.status == RuntimeCommandStatus.OUTBOXED


def test_already_delivered_message_is_a_noop_without_second_temporal_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-delivered-noop")
    dispatch_count = 0

    async def dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        nonlocal dispatch_count
        dispatch_count += 1
        return {"workflow_run_id": f"run-for-{prepared.command_id}"}

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", dispatch)
    first = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))
    second = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    assert first["status"] == "delivered"
    assert second == {"status": "noop", "message_id": str(graph.outbox.id)}
    assert dispatch_count == 1
    graph.outbox.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.DELIVERED
    assert graph.outbox.attempt_count == 1


def test_stale_command_generation_is_dead_lettered_without_temporal_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-stale-generation", command_type=RuntimeCommandType.PAUSE)
    RuntimeCommand.objects.filter(pk=graph.command.id).update(
        target_generation=graph.binding.generation - 1
    )
    dispatched = False

    async def dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        nonlocal dispatched
        dispatched = True
        return {}

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", dispatch)
    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    assert response == {"status": "noop", "message_id": str(graph.outbox.id)}
    assert dispatched is False
    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.DEAD_LETTER
    assert graph.outbox.attempt_count == 1
    assert graph.outbox.leased_until is None
    assert graph.outbox.last_error == "RUNTIME_COMMAND_FENCE_MISMATCH"
    assert graph.command.status == RuntimeCommandStatus.FAILED
    assert graph.command.error_code == "RUNTIME_COMMAND_FENCE_MISMATCH"


def test_later_outbox_revision_waits_for_earlier_message_to_settle() -> None:
    graph = _create_graph("runtime-outbox-causal", command_type=RuntimeCommandType.PAUSE)
    graph.binding.desired_state = RuntimeDesiredState.RUNNING
    graph.binding.last_domain_revision = graph.command.domain_revision + 1
    graph.binding.save(update_fields=["desired_state", "last_domain_revision", "updated_at"])
    resume = RuntimeCommand.objects.create(
        organization=graph.organization,
        team=graph.team,
        runtime_binding=graph.binding,
        execution_mode=ExecutionMode.DRY_RUN,
        command_type=RuntimeCommandType.RESUME,
        idempotency_key="command:runtime-outbox-causal:RESUME",
        request_hash="request:runtime-outbox-causal:RESUME",
        target_generation=graph.binding.generation,
        expected_state=RuntimeObservedState.RUNNING,
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=graph.command.domain_revision + 1,
        actor_type=CommandActorType.SYSTEM,
        actor_id="runtime-outbox-test",
    )
    later = RuntimeOutboxMessage.objects.create(
        organization=graph.organization,
        team=graph.team,
        runtime_binding=graph.binding,
        command=resume,
        execution_mode=ExecutionMode.DRY_RUN,
        temporal_namespace=graph.binding.temporal_namespace,
        workflow_id=graph.binding.workflow_id,
        message_type=RuntimeCommandType.RESUME,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{resume.id}",
        payload_hash=f"payload:{resume.id}",
        idempotency_key=f"runtime-command-delivery:{resume.id}",
        status=OutboxStatus.PENDING,
    )

    assert tasks._claim_and_prepare(later.id) is None
    later.refresh_from_db()
    assert later.status == OutboxStatus.PENDING
    assert later.attempt_count == 0

    graph.outbox.status = OutboxStatus.DELIVERED
    graph.outbox.save(update_fields=["status", "updated_at"])
    prepared = tasks._claim_and_prepare(later.id)

    assert prepared is not None
    assert prepared.control_command is not None
    assert prepared.control_command.domain_revision == resume.domain_revision


def test_pause_wake_and_cancel_are_routed_to_only_the_expected_dispatcher_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = str(uuid.uuid4())
    team_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    control = RuntimeControlCommandV1(
        command_id=str(uuid.uuid4()),
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=binding_id,
        activation_epoch=2,
        binding_generation=4,
        domain_revision=12,
    )
    probe = TeamRunInputV1(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=binding_id,
        team_run_id=str(uuid.uuid4()),
        work_item_id=str(uuid.uuid4()),
        child_workflow_id="growth-team-run:routing:1",
        activation_epoch=2,
        binding_generation=4,
    )
    wake = RuntimeWakeCommandV1(
        **control.model_dump(exclude={"schema_version"}),
        probe=probe,
    )
    calls: list[tuple[str, tuple[object, ...]]] = []
    connections: list[object] = []

    async def connect(runtime_settings: object) -> object:
        connections.append(runtime_settings)
        return object()

    class FakeDispatcher:
        def __init__(self, client: object, *, task_queue: str) -> None:
            calls.append(("init", (client, task_queue)))

        async def pause(self, workflow_id: str, command: object) -> None:
            calls.append(("pause", (workflow_id, command)))

        async def wake(self, workflow_id: str, command: object) -> None:
            calls.append(("wake", (workflow_id, command)))

        async def cancel_team_run(self, workflow_id: str, command: object) -> None:
            calls.append(("cancel", (workflow_id, command)))

    monkeypatch.setattr(tasks, "connect_runtime_client", connect)
    monkeypatch.setattr(tasks, "TemporalRuntimeDispatcher", FakeDispatcher)

    pause = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.PAUSE,
        workflow_id="growth-supervisor:routing:1",
        namespace="routing-namespace",
        task_queue="routing-task-queue",
        control_command=control,
    )
    wake_dispatch = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.WAKE,
        workflow_id="growth-supervisor:routing:1",
        namespace="routing-namespace",
        task_queue="routing-task-queue",
        wake_command=wake,
    )
    cancel = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.CANCEL_TEAM_RUN,
        workflow_id="growth-supervisor:routing:1",
        namespace="routing-namespace",
        task_queue="routing-task-queue",
        cancel_command=RuntimeCancelCommandV1(
            **control.model_dump(exclude={"schema_version"}),
            team_run_id=probe.team_run_id,
            child_workflow_id=probe.child_workflow_id,
        ),
    )

    assert asyncio.run(tasks._dispatch_to_temporal(pause)) == {}
    assert asyncio.run(tasks._dispatch_to_temporal(wake_dispatch)) == {}
    assert asyncio.run(tasks._dispatch_to_temporal(cancel)) == {}

    routed = [call for call in calls if call[0] != "init"]
    assert routed == [
        ("pause", (pause.workflow_id, control)),
        ("wake", (wake_dispatch.workflow_id, wake)),
        ("cancel", (cancel.workflow_id, cancel.cancel_command)),
    ]
    assert len(connections) == 3
    assert all(connection.namespace == "routing-namespace" for connection in connections)
    assert all(connection.task_queue == "routing-task-queue" for connection in connections)


def test_offline_replay_start_and_wake_route_to_autopilot_root_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_input = AutopilotRootInputV1(
        organization_id="org-offline-routing",
        team_id="team-offline-routing",
        runtime_binding_id="binding-offline-routing",
        activation_epoch=3,
        binding_generation=2,
        domain_revision=7,
        scenario_id="scenario-offline-routing",
        scenario_version=4,
        scenario_content_hash="a" * 64,
        mandate_ref="growth-mandate:offline-routing:v1",
        mandate_version=1,
    )
    wake = AutopilotWakeCommandV1(
        command_id="offline-wake-command",
        organization_id=root_input.organization_id,
        team_id=root_input.team_id,
        runtime_binding_id=root_input.runtime_binding_id,
        activation_epoch=root_input.activation_epoch,
        binding_generation=root_input.binding_generation,
        domain_revision=8,
    )
    calls: list[tuple[str, tuple[object, ...]]] = []

    async def connect(runtime_settings: object) -> object:
        calls.append(("connect", (runtime_settings,)))
        return object()

    class FakeHandle:
        result_run_id = "offline-root-result-run"
        first_execution_run_id = "offline-root-first-run"

    class FakeAutopilotDispatcher:
        def __init__(self, client: object, *, task_queue: str) -> None:
            calls.append(("init", (client, task_queue)))

        async def start_root(self, workflow_id: str, value: object) -> FakeHandle:
            calls.append(("start_root", (workflow_id, value)))
            return FakeHandle()

        async def wake(self, workflow_id: str, value: object) -> None:
            calls.append(("wake", (workflow_id, value)))

        async def get_snapshot(self, workflow_id: str) -> object:
            calls.append(("snapshot", (workflow_id,)))
            return {"runtime": "autopilot-root"}

    monkeypatch.setattr(tasks, "connect_runtime_client", connect)
    monkeypatch.setattr(
        tasks,
        "AutopilotRuntimeDispatcherV1",
        FakeAutopilotDispatcher,
    )
    start = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.START,
        workflow_id="growth-autopilot:offline-routing:v1",
        namespace="offline-routing-namespace",
        task_queue="offline-routing-task-queue",
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        autopilot_input=root_input,
    )
    wake_dispatch = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.WAKE,
        workflow_id=start.workflow_id,
        namespace=start.namespace,
        task_queue=start.task_queue,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        autopilot_wake_command=wake,
    )

    assert asyncio.run(tasks._dispatch_to_temporal(start)) == {
        "workflow_run_id": "offline-root-result-run"
    }
    assert asyncio.run(tasks._dispatch_to_temporal(wake_dispatch)) == {}
    assert asyncio.run(
        tasks._query_supervisor(
            namespace=start.namespace,
            task_queue=start.task_queue,
            workflow_id=start.workflow_id,
            execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        )
    ) == {"runtime": "autopilot-root"}
    routed = [call for call in calls if call[0] in {"start_root", "wake"}]
    assert routed == [
        ("start_root", (start.workflow_id, root_input)),
        ("wake", (wake_dispatch.workflow_id, wake)),
    ]
    assert ("snapshot", (start.workflow_id,)) in calls


def test_cancel_success_marks_run_and_open_work_items_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph(
        "runtime-cancel-success",
        command_type=RuntimeCommandType.CANCEL_TEAM_RUN,
        team_run_status=TeamRunStatus.RUNNING,
        work_item_status=TeamWorkItemStatus.RUNNING,
    )
    captured: list[tasks.PreparedRuntimeDispatch] = []

    async def dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        captured.append(prepared)
        return {}

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", dispatch)
    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    assert response["status"] == "delivered"
    assert captured[0].cancel_command is not None
    assert captured[0].cancel_command.child_workflow_id == graph.team_run.child_workflow_id
    assert captured[0].cancel_command.domain_revision == graph.command.domain_revision
    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    graph.team_run.refresh_from_db()
    graph.work_item.refresh_from_db()
    assert graph.outbox.status == OutboxStatus.DELIVERED
    assert graph.command.status == RuntimeCommandStatus.APPLIED
    assert graph.command.delivered_at is not None
    assert graph.command.applied_at is not None
    assert graph.team_run.status == TeamRunStatus.CANCELLED
    assert graph.team_run.completed_at is not None
    assert graph.work_item.status == TeamWorkItemStatus.CANCELLED


def test_stop_success_closes_all_open_runs_before_reporting_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph(
        "runtime-stop-closes-runs",
        command_type=RuntimeCommandType.STOP,
        team_run_status=TeamRunStatus.RUNNING,
        work_item_status=TeamWorkItemStatus.RUNNING,
    )

    async def dispatch(prepared: tasks.PreparedRuntimeDispatch) -> dict[str, str]:
        assert prepared.message_type == RuntimeCommandType.STOP
        return {}

    monkeypatch.setattr(tasks, "_dispatch_to_temporal", dispatch)
    response = tasks.dispatch_runtime_outbox_message.run(str(graph.outbox.id))

    graph.outbox.refresh_from_db()
    graph.command.refresh_from_db()
    graph.team_run.refresh_from_db()
    graph.work_item.refresh_from_db()
    assert response["status"] == "delivered"
    assert graph.outbox.status == OutboxStatus.DELIVERED
    assert graph.command.status == RuntimeCommandStatus.DELIVERED
    assert graph.team_run.status == TeamRunStatus.CANCELLED
    assert graph.team_run.error_code == "TEMPORAL_SUPERVISOR_STOPPED"
    assert graph.work_item.status == TeamWorkItemStatus.CANCELLED


def _snapshot(
    graph: RuntimeOutboxGraph,
    *,
    status: SupervisorStatus = SupervisorStatus.PAUSED,
    generation: int | None = None,
) -> SupervisorSnapshotV1:
    return SupervisorSnapshotV1(
        organization_id=str(graph.organization.id),
        team_id=str(graph.team.id),
        runtime_binding_id=str(graph.binding.id),
        activation_epoch=graph.binding.activation_epoch,
        binding_generation=generation or graph.binding.generation,
        status=status,
        workflow_run_id="temporal-supervisor-run-1",
        continuation_count=0,
        completed_team_runs=0,
        pause_requested=status == SupervisorStatus.PAUSED,
        stop_requested=status in {SupervisorStatus.STOPPING, SupervisorStatus.STOPPED},
        duplicate_command_count=0,
        rejected_command_count=0,
        last_applied_revision=graph.command.domain_revision,
        causal_ordering_enabled=True,
    )


def test_reconcile_applies_only_a_matching_supervisor_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-reconcile-match", command_type=RuntimeCommandType.PAUSE)
    queries: list[tuple[str, str, str, str]] = []

    async def query(
        *,
        namespace: str,
        task_queue: str,
        workflow_id: str,
        execution_profile: str,
    ) -> SupervisorSnapshotV1:
        queries.append((namespace, task_queue, workflow_id, execution_profile))
        return _snapshot(graph)

    monkeypatch.setattr(tasks, "_query_supervisor", query)
    response = tasks.reconcile_runtime_binding.run(str(graph.binding.id))

    assert response == {"status": "reconciled", "binding_id": str(graph.binding.id)}
    assert queries == [
        (
            graph.binding.temporal_namespace,
            graph.binding.task_queue,
            graph.binding.workflow_id,
            graph.binding.execution_profile,
        )
    ]
    graph.binding.refresh_from_db()
    graph.team.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.PAUSED
    assert graph.binding.latest_workflow_run_id == "temporal-supervisor-run-1"
    assert graph.team.status == TeamStatus.PAUSED
    graph.command.refresh_from_db()
    assert graph.command.status == RuntimeCommandStatus.OUTBOXED


def test_reconcile_ignores_snapshot_older_than_current_desired_state_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-reconcile-old-revision", command_type=RuntimeCommandType.PAUSE)
    snapshot = _snapshot(graph).model_copy(
        update={"last_applied_revision": graph.command.domain_revision - 1}
    )

    async def query(**_: str) -> SupervisorSnapshotV1:
        return snapshot

    monkeypatch.setattr(tasks, "_query_supervisor", query)
    tasks.reconcile_runtime_binding.run(str(graph.binding.id))

    graph.binding.refresh_from_db()
    graph.team.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.PROVISIONED
    assert graph.team.status == TeamStatus.ACTIVE


def test_reconcile_rejects_stale_generation_snapshot_without_overwriting_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _create_graph("runtime-reconcile-stale", command_type=RuntimeCommandType.PAUSE)
    TeamRuntimeBinding.objects.filter(pk=graph.binding.id).update(
        observed_state=RuntimeObservedState.RUNNING,
        latest_workflow_run_id="current-run-before-stale-snapshot",
    )

    async def query(**kwargs: object) -> SupervisorSnapshotV1:
        assert kwargs["workflow_id"] == graph.binding.workflow_id
        return _snapshot(graph, generation=graph.binding.generation + 1)

    monkeypatch.setattr(tasks, "_query_supervisor", query)
    with pytest.raises(RuntimePersistenceConflict, match="binding fence"):
        tasks.reconcile_runtime_binding.run(str(graph.binding.id))

    graph.binding.refresh_from_db()
    assert graph.binding.observed_state == RuntimeObservedState.RUNNING
    assert graph.binding.latest_workflow_run_id == "current-run-before-stale-snapshot"
