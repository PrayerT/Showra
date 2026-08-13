from __future__ import annotations

from copy import copy
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from growth_runtime.contracts import (
    RuntimeProbeArtifactV1,
    RuntimeProbeUsageV1,
    SupervisorSnapshotV1,
    SupervisorStatus,
    TeamRunInputV1,
    TeamRunRecoveryV1,
    TeamRunResultV1,
    TeamRunTerminalV1,
)
from organizations.models import Organization, OrganizationType
from team_runtime.models import (
    AgentArtifact,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItemStatus,
)
from team_runtime.services import (
    RuntimePersistenceConflict,
    apply_supervisor_snapshot,
    cancel_open_runtime_probe_runs,
    finalize_runtime_probe_terminal,
    mark_runtime_probe_started,
    persist_runtime_probe_result,
    record_runtime_probe_recovery,
)
from teams.models import ExecutionMode, TeamStatus
from teams.services import activate_growth_mandate, create_growth_mandate, start_team

pytestmark = pytest.mark.django_db

RUNTIME_PROBE_CHECKS = (
    "TEST_MODEL_ONLY",
    "TEMPORAL_DURABILITY_ACTIVE",
    "NO_BUSINESS_PROVIDERS",
    "NO_CUSTOMER_SIDE_EFFECTS",
)


def _runtime_graph(*, slug: str):
    actor = get_user_model().objects.create_user(
        username=f"{slug}@example.com",
        email=f"{slug}@example.com",
        password="test-password",
    )
    organization = Organization.objects.create(
        name=slug,
        slug=slug,
        type=OrganizationType.SUPPLIER,
    )
    mandate = create_growth_mandate(
        organization=organization,
        actor=actor,
        values={
            "execution_mode": ExecutionMode.DRY_RUN,
            "budget_period": "MANDATE",
            "daily_delivery_limit": 1,
            "total_budget": "1.00",
        },
    )
    mandate = activate_growth_mandate(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
    )
    command = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=f"start-{slug}",
    )
    team_run = command.team_run
    binding = command.runtime_binding
    work_item = team_run.work_items.get()
    run_input = TeamRunInputV1(
        organization_id=str(organization.id),
        team_id=str(command.team_id),
        runtime_binding_id=str(binding.id),
        team_run_id=str(team_run.id),
        work_item_id=str(work_item.id),
        child_workflow_id=team_run.child_workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
    )
    return organization, command, binding, team_run, work_item, run_input


def _result(run_input: TeamRunInputV1) -> TeamRunResultV1:
    return TeamRunResultV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        work_item_id=run_input.work_item_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        artifact=RuntimeProbeArtifactV1(checks=RUNTIME_PROBE_CHECKS),
        usage=RuntimeProbeUsageV1(
            request_count=1,
            input_tokens=32,
            output_tokens=16,
            tool_call_count=0,
        ),
    )


def _terminal(
    run_input: TeamRunInputV1,
    *,
    final_status: str,
    error_code: str,
) -> TeamRunTerminalV1:
    return TeamRunTerminalV1(
        **run_input.model_dump(exclude={"schema_version"}),
        final_status=final_status,
        error_code=error_code,
    )


def _recovery(run_input: TeamRunInputV1, count: int = 1) -> TeamRunRecoveryV1:
    return TeamRunRecoveryV1(
        **run_input.model_dump(exclude={"schema_version"}),
        recovery_count=count,
    )


def test_runtime_recovery_accounting_is_retry_idempotent():
    _, _, binding, team_run, work_item, run_input = _runtime_graph(
        slug="runtime-recovery-accounting"
    )
    mark_runtime_probe_started(run_input=run_input)

    assert record_runtime_probe_recovery(recovery=_recovery(run_input)) == 1
    assert record_runtime_probe_recovery(recovery=_recovery(run_input)) == 1

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    binding.refresh_from_db()
    assert team_run.status == TeamRunStatus.RUNNING
    assert team_run.recovery_count == 1
    assert work_item.attempt_count == 2
    assert binding.last_heartbeat_at is not None


def test_runtime_recovery_accounting_accepts_only_activity_retry_counts():
    _, _, binding, team_run, work_item, run_input = _runtime_graph(
        slug="runtime-recovery-attempt-budget"
    )
    mark_runtime_probe_started(run_input=run_input)

    assert record_runtime_probe_recovery(recovery=_recovery(run_input, count=2)) == 2
    assert record_runtime_probe_recovery(recovery=_recovery(run_input, count=1)) == 2

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    binding.refresh_from_db()
    assert team_run.recovery_count == 2
    assert work_item.attempt_count == 3

    invalid_recovery = run_input.model_dump(exclude={"schema_version"})
    invalid_recovery["recovery_count"] = 3
    with pytest.raises(RuntimePersistenceConflict, match="invalid runtime recovery count"):
        record_runtime_probe_recovery(recovery=invalid_recovery)

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert team_run.recovery_count == 2
    assert work_item.attempt_count == 3


def test_activity_started_and_result_persistence_are_retry_idempotent():
    organization, command, binding, team_run, work_item, run_input = _runtime_graph(
        slug="runtime-persistence-idempotent"
    )

    initial_domain_revision = binding.last_domain_revision
    mark_runtime_probe_started(run_input=run_input)
    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert team_run.status == TeamRunStatus.RUNNING
    assert team_run.started_at is not None
    assert work_item.status == TeamWorkItemStatus.RUNNING
    assert work_item.attempt_count == 1

    started_at = team_run.started_at
    mark_runtime_probe_started(run_input=run_input)
    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert team_run.started_at == started_at
    assert work_item.attempt_count == 1

    result = _result(run_input)
    artifact = persist_runtime_probe_result(result=result)
    retry = persist_runtime_probe_result(result=result)
    assert retry.id == artifact.id
    assert AgentArtifact.objects.filter(organization=organization).count() == 1

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    binding.refresh_from_db()
    command.refresh_from_db()
    team_run.team.refresh_from_db()
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.outcome == TeamRunOutcome.PROGRESSED
    assert team_run.result_refs == [f"agent-artifact:{artifact.id}"]
    assert team_run.usage == {
        "request_count": 1,
        "input_tokens": 32,
        "output_tokens": 16,
        "tool_call_count": 0,
    }
    assert work_item.status == TeamWorkItemStatus.SUCCEEDED
    assert work_item.output_artifact_ids == [str(artifact.id)]
    assert binding.last_domain_revision == initial_domain_revision
    assert command.status == RuntimeCommandStatus.APPLIED
    assert team_run.team.last_team_run_id is None

    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=SupervisorSnapshotV1(
            organization_id=f"organization:{run_input.organization_id}",
            team_id=f"company-growth-team:{run_input.team_id}",
            runtime_binding_id=f"runtime-binding:{run_input.runtime_binding_id}",
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            status=SupervisorStatus.RUNNING,
            continuation_count=0,
            completed_team_runs=1,
            last_team_run_id=f"team-run:{team_run.id}",
            last_artifact_status="READY",
            pause_requested=False,
            stop_requested=False,
            duplicate_command_count=0,
            rejected_command_count=0,
            last_applied_revision=binding.last_domain_revision,
            causal_ordering_enabled=True,
        ),
    )
    team_run.team.refresh_from_db()
    assert team_run.team.last_team_run_id == team_run.id

    mismatched = copy(artifact)
    mismatched.pk = None
    mismatched.id = uuid4()
    mismatched._state.adding = True
    mismatched.correlation_id = uuid4()
    with pytest.raises(ValidationError, match="execution context"):
        mismatched.full_clean()


def test_causally_applied_wake_command_does_not_wait_for_a_fake_observed_state():
    _, command, binding, _, _, run_input = _runtime_graph(slug="runtime-wake-causal-ack")
    command.command_type = RuntimeCommandType.WAKE
    command.expected_state = "WAKE_ACCEPTED"
    command.status = RuntimeCommandStatus.DELIVERED
    command.domain_revision = binding.last_domain_revision
    command.save(
        update_fields=[
            "command_type",
            "expected_state",
            "status",
            "domain_revision",
            "updated_at",
        ]
    )

    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=SupervisorSnapshotV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            status=SupervisorStatus.RUNNING,
            continuation_count=0,
            completed_team_runs=0,
            pause_requested=False,
            stop_requested=False,
            duplicate_command_count=0,
            rejected_command_count=0,
            last_applied_revision=command.domain_revision,
            causal_ordering_enabled=True,
        ),
    )

    command.refresh_from_db()
    assert command.status == RuntimeCommandStatus.APPLIED
    assert command.applied_at is not None


@pytest.mark.parametrize(
    ("field", "prefix"),
    [
        ("organization_id", "organization-wrong"),
        ("team_id", "team-wrong"),
        ("runtime_binding_id", "binding-wrong"),
    ],
)
def test_supervisor_snapshot_rejects_wrong_scope_ref_prefix(field: str, prefix: str):
    _, _, binding, _, _, run_input = _runtime_graph(
        slug=f"runtime-snapshot-wrong-ref-{field.replace('_', '-')}"
    )
    snapshot = SupervisorSnapshotV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        status=SupervisorStatus.RUNNING,
        continuation_count=0,
        completed_team_runs=0,
        pause_requested=False,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
    ).model_dump(mode="json")
    snapshot[field] = f"{prefix}:{snapshot[field]}"

    with pytest.raises(RuntimePersistenceConflict, match=f"invalid {field}"):
        apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)


def test_started_and_result_callbacks_reject_organization_and_generation_fence_mismatch():
    _, _, _, team_run, _, run_input = _runtime_graph(slug="runtime-persistence-fence")
    valid_result = _result(run_input).model_dump(mode="json")

    valid_input = run_input.model_dump(mode="json")
    invalid_inputs = []
    for key, value in (
        ("binding_generation", run_input.binding_generation + 1),
        ("organization_id", str(uuid4())),
        ("execution_mode", "LIVE"),
        ("scenario_id", str(uuid4())),
    ):
        payload = dict(valid_input)
        payload[key] = value
        invalid_inputs.append(payload)
    for invalid_input in invalid_inputs:
        with pytest.raises(RuntimePersistenceConflict):
            mark_runtime_probe_started(run_input=invalid_input)

    invalid_results = []
    for key, value in (
        ("binding_generation", run_input.binding_generation + 1),
        ("organization_id", str(uuid4())),
        ("execution_mode", "LIVE"),
        ("scenario_id", str(uuid4())),
    ):
        payload = dict(valid_result)
        payload[key] = value
        invalid_results.append(payload)
    for invalid_result in invalid_results:
        with pytest.raises(RuntimePersistenceConflict):
            persist_runtime_probe_result(result=invalid_result)

    team_run.refresh_from_db()
    assert team_run.status == TeamRunStatus.QUEUED
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 0


@pytest.mark.parametrize(
    ("counter", "value"),
    [
        ("business_provider_call_count", 1),
        ("external_side_effect_count", 1),
    ],
)
def test_runtime_probe_result_fails_closed_on_any_side_effect(counter, value):
    _, _, _, team_run, work_item, run_input = _runtime_graph(
        slug=f"runtime-zero-side-effect-{counter}"
    )
    mark_runtime_probe_started(run_input=run_input)
    payload = _result(run_input).model_dump(mode="json")
    payload["artifact"][counter] = value

    with pytest.raises(RuntimePersistenceConflict, match="zero-side-effect"):
        persist_runtime_probe_result(result=payload)

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert team_run.status == TeamRunStatus.RUNNING
    assert work_item.status == TeamWorkItemStatus.RUNNING
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 0


@pytest.mark.parametrize(
    ("final_status", "error_code", "work_item_status", "outcome"),
    [
        (
            TeamRunStatus.CANCELLED,
            "TEMPORAL_CHILD_CANCELLED",
            TeamWorkItemStatus.CANCELLED,
            TeamRunOutcome.NOOP,
        ),
        (
            TeamRunStatus.FAILED,
            "TEMPORAL_CHILD_FAILED",
            TeamWorkItemStatus.FAILED,
            TeamRunOutcome.DEGRADED,
        ),
        (
            TeamRunStatus.TIMED_OUT,
            "TEMPORAL_CHILD_TIMED_OUT",
            TeamWorkItemStatus.FAILED,
            TeamRunOutcome.DEGRADED,
        ),
    ],
)
def test_terminal_callback_is_idempotent_and_late_result_cannot_revive_run(
    final_status,
    error_code,
    work_item_status,
    outcome,
):
    organization, command, binding, team_run, work_item, run_input = _runtime_graph(
        slug=f"runtime-terminal-{final_status.lower()}"
    )
    initial_domain_revision = binding.last_domain_revision
    mark_runtime_probe_started(run_input=run_input)
    terminal = _terminal(
        run_input,
        final_status=final_status,
        error_code=error_code,
    )

    assert finalize_runtime_probe_terminal(terminal=terminal) == final_status
    assert finalize_runtime_probe_terminal(terminal=terminal) == final_status
    with pytest.raises(RuntimePersistenceConflict, match="late result"):
        persist_runtime_probe_result(result=_result(run_input))

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    binding.refresh_from_db()
    command.refresh_from_db()
    assert team_run.status == final_status
    assert team_run.outcome == outcome
    assert team_run.error_code == error_code
    assert team_run.completed_at is not None
    assert work_item.status == work_item_status
    assert work_item.error_code == error_code
    assert binding.last_domain_revision == initial_domain_revision
    assert command.status == RuntimeCommandStatus.APPLIED
    assert AgentArtifact.objects.filter(organization=organization).count() == 0


def test_first_completed_terminal_state_wins_over_late_cancellation():
    _, _, _, team_run, work_item, run_input = _runtime_graph(
        slug="runtime-completion-wins-cancel-race"
    )
    mark_runtime_probe_started(run_input=run_input)
    artifact = persist_runtime_probe_result(result=_result(run_input))

    actual_status = finalize_runtime_probe_terminal(
        terminal=_terminal(
            run_input,
            final_status="CANCELLED",
            error_code="TEAM_RUN_CANCEL_REQUESTED",
        )
    )

    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert actual_status == TeamRunStatus.COMPLETED
    assert team_run.status == TeamRunStatus.COMPLETED
    assert team_run.result_refs == [f"agent-artifact:{artifact.id}"]
    assert work_item.status == TeamWorkItemStatus.SUCCEEDED


def test_stop_closes_all_open_runs_and_stopped_binding_rejects_late_callbacks():
    _, _, binding, team_run, work_item, run_input = _runtime_graph(
        slug="runtime-stop-closes-open-runs"
    )
    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.save(update_fields=["desired_state", "updated_at"])

    assert cancel_open_runtime_probe_runs(binding_id=binding.id) == 1
    team_run.refresh_from_db()
    work_item.refresh_from_db()
    assert team_run.status == TeamRunStatus.CANCELLED
    assert work_item.status == TeamWorkItemStatus.CANCELLED
    with pytest.raises(RuntimePersistenceConflict, match="terminal team run"):
        mark_runtime_probe_started(run_input=run_input)
    with pytest.raises(RuntimePersistenceConflict, match="late result"):
        persist_runtime_probe_result(result=_result(run_input))


def test_delayed_snapshot_updates_only_the_still_active_binding_projection():
    _, _, binding, _, _, run_input = _runtime_graph(slug="runtime-old-binding-snapshot")
    team = binding.team
    binding.desired_state = RuntimeDesiredState.PAUSED
    binding.save(update_fields=["desired_state", "updated_at"])
    team.active_runtime_binding = None
    team.status = TeamStatus.READY
    team.save(update_fields=["active_runtime_binding", "status", "updated_at"])
    snapshot = SupervisorSnapshotV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        status=SupervisorStatus.PAUSED,
        workflow_run_id="old-binding-run",
        continuation_count=0,
        completed_team_runs=0,
        pause_requested=True,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
    )

    apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)

    binding.refresh_from_db()
    team.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.PAUSED
    assert team.active_runtime_binding_id is None
    assert team.status == TeamStatus.READY


def test_stopped_binding_cannot_regress_to_running_from_a_delayed_snapshot():
    _, _, binding, _, _, run_input = _runtime_graph(slug="runtime-stopped-snapshot")
    team = binding.team
    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.observed_state = RuntimeObservedState.STOPPED
    binding.save(update_fields=["desired_state", "observed_state", "updated_at"])
    team.status = TeamStatus.READY
    team.save(update_fields=["status", "updated_at"])
    snapshot = SupervisorSnapshotV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        status=SupervisorStatus.RUNNING,
        workflow_run_id="delayed-running-run",
        continuation_count=0,
        completed_team_runs=0,
        pause_requested=False,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
    )

    apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)

    binding.refresh_from_db()
    team.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.STOPPED
    assert team.status == TeamStatus.READY


@pytest.mark.parametrize(
    ("desired_state", "snapshot_status"),
    [
        (RuntimeDesiredState.PAUSED, SupervisorStatus.RUNNING),
        (RuntimeDesiredState.RUNNING, SupervisorStatus.PAUSED),
    ],
)
def test_snapshot_cannot_override_the_current_postgres_desired_state(
    desired_state,
    snapshot_status,
):
    _, _, binding, _, _, run_input = _runtime_graph(
        slug=f"runtime-desired-fence-{desired_state.lower()}"
    )
    original_observed_state = binding.observed_state
    binding.desired_state = desired_state
    binding.save(update_fields=["desired_state", "updated_at"])
    snapshot = SupervisorSnapshotV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        status=snapshot_status,
        continuation_count=0,
        completed_team_runs=0,
        pause_requested=snapshot_status == SupervisorStatus.PAUSED,
        stop_requested=False,
        duplicate_command_count=0,
        rejected_command_count=0,
        last_applied_revision=binding.last_domain_revision,
        causal_ordering_enabled=True,
    )

    apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)

    binding.refresh_from_db()
    assert binding.observed_state == original_observed_state
