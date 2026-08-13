from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from common.exceptions import GrowthConflict
from organizations.models import Organization, OrganizationStatus, OrganizationType
from teams.models import TeamStatus

from .models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    EpistemicClassification,
    IdempotencyRecord,
    IdempotencyStatus,
    MemoryRecord,
    MemoryRecordStatus,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)

RUNTIME_PROBE_ARTIFACT_TYPE = "RUNTIME_PROBE"
RUNTIME_PROBE_MODEL = "showra-growth-runtime-probe-test-model-v1"
RUNTIME_PROBE_PROMPT_VERSION = "showra-growth-runtime-probe-prompt-v1"
RUNTIME_PROBE_TOOLSET_VERSION = "showra-growth-no-business-providers-v1"
RUNTIME_PROBE_POLICY_VERSION = "showra-growth-runtime-probe-policy-v1"
TEMPORAL_CLOSED_EXECUTION_STATUSES = frozenset(
    {"COMPLETED", "FAILED", "CANCELED", "TERMINATED", "TIMED_OUT"}
)
TEMPORAL_WORKFLOW_ALREADY_CLOSED = "TEMPORAL_WORKFLOW_ALREADY_CLOSED"


class RuntimePersistenceConflict(RuntimeError):
    """The Temporal result does not match the fenced PostgreSQL runtime scope."""


def _as_dict(value: Mapping[str, Any] | Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    model_dump = getattr(value, "model_dump", None)
    if model_dump is None:
        raise TypeError("runtime payload must be a mapping or a Pydantic model")
    return model_dump(mode="json")


def _uuid(value: Any, *, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise RuntimePersistenceConflict(f"invalid {field}") from exc


def _uuid_reference(value: Any, *, prefix: str, field: str) -> uuid.UUID:
    """Parse either a canonical UUID or one exact versioned-runtime ref."""

    rendered = str(value)
    marker = f"{prefix}:"
    if rendered.startswith(marker):
        rendered = rendered.removeprefix(marker)
        if ":" in rendered:
            raise RuntimePersistenceConflict(f"invalid {field}")
    parsed = _uuid(rendered, field=field)
    if rendered != str(parsed):
        raise RuntimePersistenceConflict(f"invalid {field}")
    return parsed


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _locked_probe_run(payload: Mapping[str, Any]) -> tuple[TeamRun, TeamWorkItem]:
    organization_id = _uuid(payload.get("organization_id"), field="organization_id")
    team_id = _uuid(payload.get("team_id"), field="team_id")
    binding_id = _uuid(payload.get("runtime_binding_id"), field="runtime_binding_id")
    team_run_id = _uuid(payload.get("team_run_id"), field="team_run_id")
    work_item_id = _uuid(payload.get("work_item_id"), field="work_item_id")

    try:
        team_run = (
            TeamRun.objects.select_for_update(of=("self",))
            .select_related("runtime_binding")
            .get(pk=team_run_id, organization_id=organization_id)
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            pk=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
    except (TeamRun.DoesNotExist, TeamWorkItem.DoesNotExist) as exc:
        raise RuntimePersistenceConflict("runtime probe target was not found") from exc

    binding = team_run.runtime_binding
    if (
        payload.get("execution_mode") != "DRY_RUN"
        or payload.get("execution_profile") != "RUNTIME_PROBE"
        or payload.get("scenario_id") is not None
        or payload.get("scenario_version") is not None
        or payload.get("scenario_content_hash") not in {None, ""}
        or team_run.team_id != team_id
        or binding.id != binding_id
        or binding.team_id != team_id
        or binding.organization_id != organization_id
        or binding.activation_epoch != payload.get("activation_epoch")
        or binding.generation != payload.get("binding_generation")
        or team_run.execution_mode != "DRY_RUN"
        or binding.execution_mode != "DRY_RUN"
        or binding.execution_profile != "RUNTIME_PROBE"
        or binding.scenario_id is not None
        or bool(binding.simulation)
        or team_run.correlation_id != binding.correlation_id
        or team_run.simulation
        or team_run.scenario_id is not None
        or work_item.execution_mode != team_run.execution_mode
        or work_item.correlation_id != team_run.correlation_id
        or work_item.simulation != team_run.simulation
        or work_item.scenario_id != team_run.scenario_id
        or work_item.assigned_role != AgentRole.GROWTH_LEAD
    ):
        raise RuntimePersistenceConflict("runtime probe scope or generation fence mismatch")
    return team_run, work_item


@transaction.atomic
def mark_runtime_probe_started(*, run_input: Mapping[str, Any] | Any) -> None:
    payload = _as_dict(run_input)
    team_run, work_item = _locked_probe_run(payload)
    if team_run.status in {
        TeamRunStatus.COMPLETED,
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }:
        if team_run.status == TeamRunStatus.COMPLETED:
            return
        raise RuntimePersistenceConflict("terminal team run cannot be restarted")

    binding = team_run.runtime_binding
    team = team_run.team
    if (
        binding.desired_state == RuntimeDesiredState.STOPPED
        or binding.observed_state == RuntimeObservedState.STOPPED
        or team.active_runtime_binding_id != binding.id
    ):
        raise RuntimePersistenceConflict("inactive or stopped runtime cannot start a team run")

    now = timezone.now()
    if team_run.status == TeamRunStatus.QUEUED:
        team_run.status = TeamRunStatus.RUNNING
        team_run.started_at = now
        team_run.save(update_fields=["status", "started_at", "updated_at"])
    if work_item.status == TeamWorkItemStatus.QUEUED:
        work_item.status = TeamWorkItemStatus.RUNNING
        work_item.attempt_count = max(1, work_item.attempt_count)
        work_item.save(update_fields=["status", "attempt_count", "updated_at"])

    binding.observed_state = (
        RuntimeObservedState.DRAINING
        if binding.desired_state == RuntimeDesiredState.PAUSED
        else RuntimeObservedState.RUNNING
    )
    binding.started_at = binding.started_at or now
    binding.last_heartbeat_at = now
    binding.save(
        update_fields=[
            "observed_state",
            "started_at",
            "last_heartbeat_at",
            "updated_at",
        ]
    )


@transaction.atomic
def record_runtime_probe_recovery(*, recovery: Mapping[str, Any] | Any) -> int:
    """Record the highest observed Temporal retry count without double increments."""

    payload = _as_dict(recovery)
    team_run, work_item = _locked_probe_run(payload)
    try:
        observed_count = int(payload.get("recovery_count", 0))
    except (TypeError, ValueError) as exc:
        raise RuntimePersistenceConflict("invalid runtime recovery count") from exc
    if observed_count < 1 or observed_count > 2:
        raise RuntimePersistenceConflict("invalid runtime recovery count")
    if team_run.status != TeamRunStatus.RUNNING:
        raise RuntimePersistenceConflict("runtime recovery requires a running team run")

    binding = team_run.runtime_binding
    team = team_run.team
    if (
        binding.desired_state == RuntimeDesiredState.STOPPED
        or binding.observed_state == RuntimeObservedState.STOPPED
        or team.active_runtime_binding_id != binding.id
    ):
        raise RuntimePersistenceConflict("inactive or stopped runtime cannot record recovery")

    next_recovery_count = max(team_run.recovery_count, observed_count)
    next_attempt_count = max(work_item.attempt_count, next_recovery_count + 1)
    if next_recovery_count != team_run.recovery_count:
        team_run.recovery_count = next_recovery_count
        team_run.save(update_fields=["recovery_count", "updated_at"])
    if next_attempt_count != work_item.attempt_count:
        work_item.attempt_count = next_attempt_count
        work_item.save(update_fields=["attempt_count", "updated_at"])

    now = timezone.now()
    binding.last_heartbeat_at = now
    binding.save(update_fields=["last_heartbeat_at", "updated_at"])
    return next_recovery_count


@transaction.atomic
def persist_runtime_probe_result(*, result: Mapping[str, Any] | Any) -> AgentArtifact:
    payload = _as_dict(result)
    team_run, work_item = _locked_probe_run(payload)
    artifact_payload = _as_dict(payload.get("artifact", {}))
    usage_payload = _as_dict(payload.get("usage", {}))

    if (
        payload.get("final_status") != "COMPLETED"
        or artifact_payload.get("artifact_type") != RUNTIME_PROBE_ARTIFACT_TYPE
        or artifact_payload.get("business_provider_call_count") != 0
        or artifact_payload.get("external_side_effect_count") != 0
    ):
        raise RuntimePersistenceConflict(
            "runtime probe result violates the zero-side-effect contract"
        )

    artifact_hash = _canonical_hash(artifact_payload)
    artifact = AgentArtifact.objects.filter(
        organization=team_run.organization,
        work_item=work_item,
        artifact_type=RUNTIME_PROBE_ARTIFACT_TYPE,
        content_hash=artifact_hash,
    ).first()
    if team_run.status == TeamRunStatus.COMPLETED:
        if artifact is None or f"agent-artifact:{artifact.id}" not in team_run.result_refs:
            raise RuntimePersistenceConflict("completed team run result does not match retry")
        return artifact
    if team_run.status in {
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }:
        raise RuntimePersistenceConflict("terminal team run cannot accept a late result")
    if team_run.status != TeamRunStatus.RUNNING:
        raise RuntimePersistenceConflict("runtime probe result requires a running team run")

    binding = team_run.runtime_binding
    team = team_run.team
    if (
        binding.desired_state == RuntimeDesiredState.STOPPED
        or binding.observed_state == RuntimeObservedState.STOPPED
        or team.active_runtime_binding_id != binding.id
    ):
        raise RuntimePersistenceConflict("inactive or stopped runtime cannot accept a result")

    if artifact is None:
        artifact = AgentArtifact(
            organization=team_run.organization,
            execution_mode=team_run.execution_mode,
            correlation_id=team_run.correlation_id,
            simulation=team_run.simulation,
            scenario_id=team_run.scenario_id,
            team_run=team_run,
            work_item=work_item,
            producer_role=AgentRole.GROWTH_LEAD,
            artifact_type=RUNTIME_PROBE_ARTIFACT_TYPE,
            schema_version=str(artifact_payload.get("schema_version", "")),
            structured_payload=artifact_payload,
            source_refs=[
                f"runtime-binding:{team_run.runtime_binding_id}",
                f"team-run:{team_run.id}",
                f"work-item:{work_item.id}",
            ],
            evidence_refs=[],
            epistemic_classification=EpistemicClassification.VERIFIED_FACT,
            model_snapshot=RUNTIME_PROBE_MODEL,
            prompt_version=RUNTIME_PROBE_PROMPT_VERSION,
            toolset_version=RUNTIME_PROBE_TOOLSET_VERSION,
            policy_version=RUNTIME_PROBE_POLICY_VERSION,
            status=AgentArtifactStatus.ACCEPTED,
            reason_codes=list(artifact_payload.get("checks", [])),
            content_hash=artifact_hash,
        )
        artifact.full_clean()
        artifact.save()

    now = timezone.now()
    work_item.status = TeamWorkItemStatus.SUCCEEDED
    work_item.output_artifact_ids = [str(artifact.id)]
    work_item.error_code = ""
    work_item.save(update_fields=["status", "output_artifact_ids", "error_code", "updated_at"])

    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.usage = usage_payload
    team_run.result_refs = [f"agent-artifact:{artifact.id}"]
    team_run.error_code = ""
    team_run.completed_at = now
    team_run.save(
        update_fields=[
            "status",
            "outcome",
            "usage",
            "result_refs",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )

    binding.observed_state = (
        RuntimeObservedState.PAUSED
        if binding.desired_state == RuntimeDesiredState.PAUSED
        else RuntimeObservedState.RUNNING
    )
    binding.last_heartbeat_at = now
    binding.save(
        update_fields=[
            "observed_state",
            "last_heartbeat_at",
            "updated_at",
        ]
    )
    RuntimeCommand.objects.filter(
        team_run=team_run,
        command_type__in=[RuntimeCommandType.START, RuntimeCommandType.WAKE],
        status__in=[
            RuntimeCommandStatus.PENDING,
            RuntimeCommandStatus.OUTBOXED,
            RuntimeCommandStatus.DELIVERED,
        ],
    ).update(status=RuntimeCommandStatus.APPLIED, applied_at=now)
    return artifact


@transaction.atomic
def finalize_runtime_probe_terminal(*, terminal: Mapping[str, Any] | Any) -> str:
    """Close a bounded TeamRun exactly once without reviving another terminal state."""

    payload = _as_dict(terminal)
    team_run, work_item = _locked_probe_run(payload)
    requested_status = str(payload.get("final_status", ""))
    if requested_status not in {
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }:
        raise RuntimePersistenceConflict("invalid runtime probe terminal status")
    error_code = str(payload.get("error_code", ""))
    if not error_code or len(error_code) > 120:
        raise RuntimePersistenceConflict("invalid runtime probe terminal error code")

    if team_run.status in {
        TeamRunStatus.COMPLETED,
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }:
        return str(team_run.status)
    if team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        raise RuntimePersistenceConflict("runtime probe has an invalid non-terminal state")

    now = timezone.now()
    team_run.status = requested_status
    team_run.outcome = (
        TeamRunOutcome.NOOP
        if requested_status == TeamRunStatus.CANCELLED
        else TeamRunOutcome.DEGRADED
    )
    team_run.error_code = error_code
    team_run.completed_at = now
    team_run.save(
        update_fields=[
            "status",
            "outcome",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )

    work_item.status = (
        TeamWorkItemStatus.CANCELLED
        if requested_status == TeamRunStatus.CANCELLED
        else TeamWorkItemStatus.FAILED
    )
    work_item.error_code = error_code
    work_item.save(update_fields=["status", "error_code", "updated_at"])

    RuntimeCommand.objects.filter(
        team_run=team_run,
        command_type__in=[RuntimeCommandType.START, RuntimeCommandType.WAKE],
        status__in=[
            RuntimeCommandStatus.PENDING,
            RuntimeCommandStatus.OUTBOXED,
            RuntimeCommandStatus.DELIVERED,
        ],
    ).update(status=RuntimeCommandStatus.APPLIED, applied_at=now)

    binding = team_run.runtime_binding
    binding.last_heartbeat_at = now
    binding.save(update_fields=["last_heartbeat_at", "updated_at"])
    return requested_status


def cancel_open_runtime_probe_runs(
    *,
    binding_id: uuid.UUID | str,
    error_code: str = "TEMPORAL_SUPERVISOR_STOPPED",
) -> int:
    """Fail closed all queued/running probe rows after a STOP signal is delivered."""

    from .models import TeamRuntimeBinding

    binding = TeamRuntimeBinding.objects.get(pk=binding_id)
    open_runs = list(
        TeamRun.objects.filter(
            runtime_binding=binding,
            status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
        )
        .order_by("created_at")
        .values(
            "id",
            "team_id",
            "organization_id",
            "child_workflow_id",
        )
    )
    cancelled = 0
    for run in open_runs:
        work_item_id = (
            TeamWorkItem.objects.filter(team_run_id=run["id"]).values_list("id", flat=True).get()
        )
        actual_status = finalize_runtime_probe_terminal(
            terminal={
                "organization_id": str(run["organization_id"]),
                "team_id": str(run["team_id"]),
                "runtime_binding_id": str(binding.id),
                "team_run_id": str(run["id"]),
                "work_item_id": str(work_item_id),
                "child_workflow_id": run["child_workflow_id"],
                "activation_epoch": binding.activation_epoch,
                "binding_generation": binding.generation,
                "execution_mode": "DRY_RUN",
                "execution_profile": "RUNTIME_PROBE",
                "scenario_id": None,
                "scenario_version": None,
                "scenario_content_hash": None,
                "final_status": "CANCELLED",
                "error_code": error_code,
            }
        )
        if actual_status == TeamRunStatus.CANCELLED:
            cancelled += 1
    return cancelled


@transaction.atomic
def apply_supervisor_snapshot(
    *,
    binding_id: uuid.UUID | str,
    snapshot: Mapping[str, Any] | Any,
) -> None:
    from .models import TeamRuntimeBinding

    payload = _as_dict(snapshot)
    binding = (
        TeamRuntimeBinding.objects.select_for_update().select_related("team").get(pk=binding_id)
    )
    if (
        _uuid_reference(
            payload.get("organization_id"),
            prefix="organization",
            field="organization_id",
        )
        != binding.organization_id
        or _uuid_reference(
            payload.get("team_id"),
            prefix="company-growth-team",
            field="team_id",
        )
        != binding.team_id
        or _uuid_reference(
            payload.get("runtime_binding_id"),
            prefix="runtime-binding",
            field="runtime_binding_id",
        )
        != binding.id
        or binding.activation_epoch != payload.get("activation_epoch")
        or binding.generation != payload.get("binding_generation")
    ):
        raise RuntimePersistenceConflict("Temporal snapshot failed the binding fence")

    raw_status = str(payload.get("status"))
    observed_by_runtime = {
        "STARTING": RuntimeObservedState.STARTING,
        "RUNNING": RuntimeObservedState.RUNNING,
        # The Agent-led LIVE Supervisor is healthy and idle while waiting for
        # an evidence/timer/manual wake; PostgreSQL observes that as RUNNING.
        "WAITING": RuntimeObservedState.RUNNING,
        "DRAINING": RuntimeObservedState.DRAINING,
        "PAUSED": RuntimeObservedState.PAUSED,
        "STOPPING": RuntimeObservedState.STOPPING,
        "STOPPED": RuntimeObservedState.STOPPED,
        "DEGRADED": RuntimeObservedState.DEGRADED,
    }
    try:
        observed_state = observed_by_runtime[raw_status]
    except KeyError as exc:
        raise RuntimePersistenceConflict("unknown Temporal supervisor status") from exc

    snapshot_revision = int(payload.get("last_applied_revision") or 0)
    causal_ordering_enabled = bool(payload.get("causal_ordering_enabled", False))
    required_revision = _desired_state_command_revision(binding)
    if causal_ordering_enabled:
        if snapshot_revision > binding.last_domain_revision:
            raise RuntimePersistenceConflict("Temporal snapshot revision is ahead of PostgreSQL")
        if snapshot_revision < required_revision:
            return

    compatible_states = {
        RuntimeDesiredState.RUNNING: {
            RuntimeObservedState.STARTING,
            RuntimeObservedState.RUNNING,
            RuntimeObservedState.DEGRADED,
            RuntimeObservedState.STOPPED,
        },
        RuntimeDesiredState.PAUSED: {
            RuntimeObservedState.DRAINING,
            RuntimeObservedState.PAUSED,
            RuntimeObservedState.DEGRADED,
            RuntimeObservedState.STOPPED,
        },
        RuntimeDesiredState.STOPPED: {
            RuntimeObservedState.STOPPING,
            RuntimeObservedState.STOPPED,
        },
    }
    if observed_state not in compatible_states[binding.desired_state]:
        return

    if (
        binding.observed_state == RuntimeObservedState.STOPPED
        and observed_state != RuntimeObservedState.STOPPED
    ):
        return
    if (
        binding.observed_state == RuntimeObservedState.PAUSED
        and observed_state == RuntimeObservedState.DRAINING
    ):
        return
    if (
        binding.observed_state == RuntimeObservedState.RUNNING
        and observed_state == RuntimeObservedState.STARTING
    ):
        return
    if binding.desired_state == RuntimeDesiredState.STOPPED and observed_state not in {
        RuntimeObservedState.STOPPING,
        RuntimeObservedState.STOPPED,
    }:
        return

    now = timezone.now()
    binding.observed_state = observed_state
    binding.latest_workflow_run_id = str(payload.get("workflow_run_id") or "")
    binding.last_heartbeat_at = now
    update_fields = [
        "observed_state",
        "latest_workflow_run_id",
        "last_heartbeat_at",
        "updated_at",
    ]
    team = binding.team
    binding_is_active = team.active_runtime_binding_id == binding.id
    if observed_state == RuntimeObservedState.STOPPED:
        if binding.stopped_at is None:
            binding.stopped_at = now
            update_fields.append("stopped_at")
        if binding_is_active:
            team.active_runtime_binding = None
            team.status = TeamStatus.READY
            team.pause_reason = ""
    elif binding_is_active:
        if observed_state == RuntimeObservedState.PAUSED:
            team.status = TeamStatus.PAUSED
        elif observed_state == RuntimeObservedState.DEGRADED:
            team.status = TeamStatus.DEGRADED
            team.degraded_reason = "TEMPORAL_SUPERVISOR_DEGRADED"
        else:
            team.status = TeamStatus.ACTIVE
            if observed_state in {
                RuntimeObservedState.STARTING,
                RuntimeObservedState.RUNNING,
            }:
                team.degraded_reason = ""
    binding.save(update_fields=update_fields)
    if binding_is_active:
        snapshot_team_run_id = payload.get("last_team_run_id")
        if snapshot_team_run_id:
            projected_run = TeamRun.objects.filter(
                pk=_uuid_reference(
                    snapshot_team_run_id,
                    prefix="team-run",
                    field="last_team_run_id",
                ),
                organization_id=binding.organization_id,
                team_id=binding.team_id,
                runtime_binding=binding,
                status__in=[
                    TeamRunStatus.COMPLETED,
                    TeamRunStatus.CANCELLED,
                    TeamRunStatus.FAILED,
                    TeamRunStatus.TIMED_OUT,
                ],
            ).first()
            if projected_run is None:
                raise RuntimePersistenceConflict(
                    "Temporal snapshot last TeamRun failed the binding fence"
                )
            team.last_team_run = projected_run
        team.last_progress_at = now
        team.version += 1
        team.save(
            update_fields=[
                "active_runtime_binding",
                "status",
                "pause_reason",
                "degraded_reason",
                "last_team_run",
                "last_progress_at",
                "version",
                "updated_at",
            ]
        )
    acknowledged_commands = RuntimeCommand.objects.filter(
        runtime_binding=binding,
        status=RuntimeCommandStatus.DELIVERED,
    )
    if causal_ordering_enabled:
        acknowledged_commands = acknowledged_commands.filter(
            Q(expected_state=observed_state)
            | Q(
                command_type=RuntimeCommandType.WAKE,
                expected_state="WAKE_ACCEPTED",
            ),
            domain_revision__lte=snapshot_revision,
        )
    else:
        acknowledged_commands = acknowledged_commands.filter(expected_state=observed_state)
    acknowledged_commands.update(status=RuntimeCommandStatus.APPLIED, applied_at=now)


@transaction.atomic
def reconcile_closed_workflow_terminal(
    *,
    binding_id: uuid.UUID | str,
    receipt: Mapping[str, Any] | Any,
) -> dict[str, Any]:
    """Settle an explicit STOP intent when its exact Temporal execution is closed.

    A failed Workflow cannot answer its snapshot query, and signaling STOP to a
    closed execution is expected to fail.  DescribeWorkflow is authoritative
    only for execution liveness; PostgreSQL remains authoritative for intent
    and tenancy.  Consequently this path requires both an existing STOP intent
    and exact organization/team/epoch/generation/workflow/run fences.  It must
    never reinterpret an unexpected close while the desired state is RUNNING.
    """

    from .models import TeamRuntimeBinding

    payload = _as_dict(receipt)
    binding = (
        TeamRuntimeBinding.objects.select_for_update().select_related("team").get(pk=binding_id)
    )
    close_status = str(payload.get("close_status") or "")
    workflow_id = str(payload.get("workflow_id") or "")
    workflow_run_id = str(payload.get("workflow_run_id") or "")
    expected_run_id = str(payload.get("expected_workflow_run_id") or "")
    closed_at = str(payload.get("closed_at") or "")
    if (
        str(binding.organization_id) != str(payload.get("organization_id"))
        or str(binding.team_id) != str(payload.get("team_id"))
        or str(binding.id) != str(payload.get("runtime_binding_id"))
        or binding.activation_epoch != payload.get("activation_epoch")
        or binding.generation != payload.get("binding_generation")
    ):
        raise RuntimePersistenceConflict("closed Temporal execution failed the binding scope fence")
    if binding.desired_state != RuntimeDesiredState.STOPPED:
        raise RuntimePersistenceConflict(
            "closed Temporal execution cannot override a non-STOPPED desired state"
        )
    if (
        not workflow_id
        or workflow_id != binding.workflow_id
        or not workflow_run_id
        or not expected_run_id
        or expected_run_id != binding.latest_workflow_run_id
        or workflow_run_id != expected_run_id
    ):
        raise RuntimePersistenceConflict(
            "closed Temporal execution failed the workflow or run ID fence"
        )
    if close_status not in TEMPORAL_CLOSED_EXECUTION_STATUSES or not closed_at:
        raise RuntimePersistenceConflict("Temporal execution is not a supported closed execution")

    stop_command = (
        RuntimeCommand.objects.select_for_update()
        .filter(
            runtime_binding=binding,
            command_type=RuntimeCommandType.STOP,
        )
        .order_by("-domain_revision", "-created_at")
        .first()
    )
    if (
        stop_command is None
        or stop_command.organization_id != binding.organization_id
        or stop_command.team_id != binding.team_id
        or stop_command.target_generation != binding.generation
        or stop_command.domain_revision != binding.last_domain_revision
        or stop_command.expected_state != RuntimeObservedState.STOPPED
    ):
        raise RuntimePersistenceConflict(
            "closed Temporal execution has no exact current STOP command"
        )

    outboxes = list(RuntimeOutboxMessage.objects.select_for_update().filter(command=stop_command))
    if not outboxes or any(
        outbox.runtime_binding_id != binding.id
        or outbox.workflow_id != binding.workflow_id
        or outbox.message_type != RuntimeCommandType.STOP
        for outbox in outboxes
    ):
        raise RuntimePersistenceConflict(
            "closed Temporal execution STOP outbox failed its target fence"
        )

    already_reconciled = (
        binding.observed_state == RuntimeObservedState.STOPPED
        and stop_command.status == RuntimeCommandStatus.APPLIED
        and all(outbox.status == OutboxStatus.DELIVERED for outbox in outboxes)
    )
    if already_reconciled:
        return {
            "created": False,
            "binding_id": str(binding.id),
            "workflow_id": workflow_id,
            "workflow_run_id": workflow_run_id,
            "close_status": close_status,
            "stop_command_id": str(stop_command.id),
        }

    now = timezone.now()
    before = {
        "desired_state": binding.desired_state,
        "observed_state": binding.observed_state,
        "team_status": binding.team.status,
        "stop_command_status": stop_command.status,
    }
    binding.observed_state = RuntimeObservedState.STOPPED
    binding.last_heartbeat_at = now
    binding.stopped_at = binding.stopped_at or now
    binding.save(
        update_fields=[
            "observed_state",
            "last_heartbeat_at",
            "stopped_at",
            "updated_at",
        ]
    )

    team = binding.team
    if team.active_runtime_binding_id == binding.id:
        team.active_runtime_binding = None
        team.status = TeamStatus.READY
        team.pause_reason = ""
        team.degraded_reason = ""
        team.last_progress_at = now
        team.version += 1
        team.save(
            update_fields=[
                "active_runtime_binding",
                "status",
                "pause_reason",
                "degraded_reason",
                "last_progress_at",
                "version",
                "updated_at",
            ]
        )

    previous_error = {
        "error_code": stop_command.error_code,
        "error_details": stop_command.error_details,
    }
    stop_command.status = RuntimeCommandStatus.APPLIED
    stop_command.delivered_at = stop_command.delivered_at or now
    stop_command.applied_at = stop_command.applied_at or now
    stop_command.error_code = TEMPORAL_WORKFLOW_ALREADY_CLOSED
    stop_command.error_details = {
        "resolution": "STOP_INTENT_SATISFIED_BY_CLOSED_EXECUTION",
        "close_status": close_status,
        "closed_at": closed_at,
        "workflow_id": workflow_id,
        "workflow_run_id": workflow_run_id,
        "previous_dispatch_error": previous_error,
    }
    stop_command.save(
        update_fields=[
            "status",
            "delivered_at",
            "applied_at",
            "error_code",
            "error_details",
            "updated_at",
        ]
    )
    resolution = f"{TEMPORAL_WORKFLOW_ALREADY_CLOSED}:{close_status}"
    for outbox in outboxes:
        outbox.status = OutboxStatus.DELIVERED
        outbox.delivered_at = outbox.delivered_at or now
        outbox.leased_until = None
        outbox.last_error = resolution
        outbox.save(
            update_fields=[
                "status",
                "delivered_at",
                "leased_until",
                "last_error",
                "updated_at",
            ]
        )

    AuditEvent.objects.create(
        organization_id=binding.organization_id,
        execution_mode=binding.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-runtime-reconciler",
        action="runtime_binding.temporal_closed_stop_reconciled",
        entity_type="TeamRuntimeBinding",
        entity_id=binding.id,
        before=before,
        after={
            "desired_state": binding.desired_state,
            "observed_state": RuntimeObservedState.STOPPED,
            "team_status": team.status,
            "stop_command_status": RuntimeCommandStatus.APPLIED,
            "resolution": resolution,
            "workflow_id": workflow_id,
            "workflow_run_id": workflow_run_id,
            "closed_at": closed_at,
        },
    )
    return {
        "created": True,
        "binding_id": str(binding.id),
        "workflow_id": workflow_id,
        "workflow_run_id": workflow_run_id,
        "close_status": close_status,
        "stop_command_id": str(stop_command.id),
    }


def _desired_state_command_revision(binding) -> int:
    command_types = {
        RuntimeDesiredState.RUNNING: [
            RuntimeCommandType.START,
            RuntimeCommandType.RESUME,
        ],
        RuntimeDesiredState.PAUSED: [RuntimeCommandType.PAUSE],
        RuntimeDesiredState.STOPPED: [RuntimeCommandType.STOP],
    }[binding.desired_state]
    revision = (
        RuntimeCommand.objects.filter(
            runtime_binding=binding,
            command_type__in=command_types,
        )
        .order_by("-domain_revision", "-created_at")
        .values_list("domain_revision", flat=True)
        .first()
    )
    return int(revision or 0)


@transaction.atomic
def invalidate_memory_record(
    *,
    organization,
    memory_record_id: uuid.UUID | str,
    actor,
    idempotency_key: str,
    reason: str,
    request_id: str = "",
) -> MemoryRecord:
    locked_organization = (
        Organization.objects.select_for_update()
        .only("pk", "status", "type")
        .get(pk=organization.pk)
    )
    if locked_organization.status != OrganizationStatus.ACTIVE:
        raise GrowthConflict(
            "该组织已暂停，不能修改团队记忆。",
            code="organization_inactive",
        )
    if locked_organization.type != OrganizationType.SUPPLIER:
        raise GrowthConflict(
            "只有供应商组织可以修改团队记忆。",
            code="supplier_organization_required",
        )
    request_hash = _canonical_hash(
        {
            "operation": "team_memory.invalidate.v1",
            "memory_record_id": str(memory_record_id),
            "reason": reason,
        }
    )
    replay = IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key=idempotency_key,
    ).first()
    if replay is not None:
        if (
            replay.request_hash != request_hash
            or replay.operation_type != "INVALIDATE_MEMORY"
            or replay.target_entity_type != "MemoryRecord"
            or replay.target_entity_id != _uuid(memory_record_id, field="memory_record_id")
        ):
            raise GrowthConflict(
                "Idempotency-Key 已用于不同请求。",
                code="idempotency_key_reused",
            )
        return MemoryRecord.objects.get(pk=memory_record_id, organization=organization)

    memory = MemoryRecord.objects.select_for_update().get(
        pk=memory_record_id,
        organization=organization,
    )
    if memory.status == MemoryRecordStatus.INVALIDATED:
        _record_memory_invalidation_idempotency(
            organization=organization,
            memory=memory,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        return memory
    previous_status = memory.status
    if memory.status != MemoryRecordStatus.ACTIVE:
        raise GrowthConflict(
            "只有 ACTIVE 记忆可以失效。",
            code="memory_transition_invalid",
        )
    memory.status = MemoryRecordStatus.INVALIDATED
    memory.save(update_fields=["status", "updated_at"])
    _record_memory_invalidation_idempotency(
        organization=organization,
        memory=memory,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
    )
    AuditEvent.objects.create(
        organization=organization,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action="team_memory.invalidated",
        entity_type="MemoryRecord",
        entity_id=memory.id,
        before={"status": previous_status},
        after={"status": MemoryRecordStatus.INVALIDATED, "reason": reason},
        request_id=request_id,
    )
    return memory


def _record_memory_invalidation_idempotency(
    *,
    organization,
    memory: MemoryRecord,
    idempotency_key: str,
    request_hash: str,
) -> None:
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=memory.execution_mode,
        correlation_id=memory.correlation_id,
        simulation=memory.simulation,
        scenario_id=memory.scenario_id,
        logical_operation_id=f"memory-invalidation:{memory.id}:{idempotency_key}"[:255],
        action_version=memory.version,
        idempotency_key=idempotency_key,
        operation_type="INVALIDATE_MEMORY",
        target_entity_type="MemoryRecord",
        target_entity_id=memory.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"memory-record:{memory.id}",
        completed_at=timezone.now(),
    )
