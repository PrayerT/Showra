"""Control-plane materialization for Doubao whole-web team-run continuations.

The Doubao lane has no date-window CNInfo cycle ledger, so this is the minimal
continuation path: copy the completed run's frozen TeamRun input into a new
deterministic TeamRun id and enqueue a SYSTEM WAKE command + Temporal outbox.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from common.idempotency import canonical_request_hash
from team_runtime.models import (
    CommandActorType,
    IdempotencyRecord,
    IdempotencyStatus,
    OutboxDestination,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
    TeamRunTriggerType,
)
from teams.models import ExecutionMode

from .live_research_supervisor_names import live_research_team_child_workflow_id_v2
from .live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
)
from .live_research_team_django_port import (
    LIVE_RESEARCH_DOUBAO_ROUND_NUMBER_USAGE_KEY_V1,
    LIVE_RESEARCH_EXECUTION_INTENTS_USAGE_KEY_V1,
    LIVE_RESEARCH_PERSISTENCE_SCHEMA_V1,
    LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1,
)

LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1 = "live_research_doubao_continuation_v1"
LIVE_RESEARCH_DOUBAO_CONTINUATION_MATERIALIZED_USAGE_KEY_V1 = (
    "live_research_doubao_continuation_materialized_v1"
)


def materialize_doubao_team_run_continuation(source_run_id) -> bool:
    source_run = (
        TeamRun.objects.select_related("team", "runtime_binding", "mandate")
        .filter(id=source_run_id, status=TeamRunStatus.COMPLETED)
        .first()
    )
    if source_run is None:
        return False
    decision = source_run.usage.get(LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1)
    if not isinstance(decision, dict) or decision.get("action") != "ITERATE":
        return False
    if source_run.usage.get(LIVE_RESEARCH_DOUBAO_CONTINUATION_MATERIALIZED_USAGE_KEY_V1):
        return False
    run_input = source_run.usage.get("run_input")
    if not isinstance(run_input, dict):
        return False

    binding = source_run.runtime_binding
    team = source_run.team
    mandate = source_run.mandate
    organization = source_run.organization

    if TeamRun.objects.filter(
        runtime_binding=binding,
        status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
    ).exclude(pk=source_run.id).exists():
        return False

    next_run_id = uuid.uuid5(uuid.NAMESPACE_URL, f"doubao-continuation:{source_run.id}")
    next_ref = f"team-run:{next_run_id}"
    parsed = LiveResearchTeamRunInputV1.model_validate(run_input)
    role_work_items = tuple(
        LiveResearchRoleWorkItemRefV1(
            role=role,
            work_item_ref=(
                f"team-work-item:"
                f"{uuid.uuid5(uuid.NAMESPACE_URL, f'{next_ref}:{role.value.lower()}')}"
            ),
        )
        for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    )
    next_input = parsed.model_copy(
        update={
            "team_run_id": next_ref,
            "product_truth_receipt": None,
            "role_work_items": role_work_items,
        }
    )
    child_workflow_id = live_research_team_child_workflow_id_v2(
        team_id=f"company-growth-team:{team.id}",
        activation_epoch=binding.activation_epoch,
        team_run_id=next_ref,
    )

    now = timezone.now()
    if TeamRun.objects.filter(id=next_run_id).exists():
        return False
    source_round_number = int(
        source_run.usage.get(LIVE_RESEARCH_DOUBAO_ROUND_NUMBER_USAGE_KEY_V1, 1) or 1
    )
    resolved_subject = {
        "subject_ref": next_input.mandate_ref,
        "subject_content_hash": next_input.mandate_content_hash,
        "subject_type": "GROWTH_MANDATE",
        "subject_id": str(mandate.id),
        "subject_version": mandate.version,
    }
    next_run = TeamRun(
        id=next_run_id,
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate=mandate,
        mandate_version=mandate.version,
        input_cursor=next_input.mandate_ref,
        limits=next_input.limits.model_dump(mode="json"),
        status=TeamRunStatus.QUEUED,
        outcome="",
        child_workflow_id=child_workflow_id,
        usage={
            "schema_version": LIVE_RESEARCH_PERSISTENCE_SCHEMA_V1,
            "run_input": next_input.model_dump(mode="json"),
            "resolved_subject": resolved_subject,
            LIVE_RESEARCH_TIMELINE_USAGE_KEY_V1: {"entries": []},
            LIVE_RESEARCH_EXECUTION_INTENTS_USAGE_KEY_V1: [],
            LIVE_RESEARCH_DOUBAO_ROUND_NUMBER_USAGE_KEY_V1: source_round_number + 1,
            "source_doubao_continuation_ref": f"team-run:{source_run.id}",
        },
        result_refs=[],
        deadline_at=now + timedelta(seconds=next_input.limits.deadline_seconds),
    )
    next_run.full_clean()
    next_run.save(force_insert=True)

    command_key = f"system:doubao-continuation:{source_run.id}"[:255]
    request_hash = canonical_request_hash(
        operation="company_growth_team.doubao_continuation.v1",
        payload={
            "team_run_id": str(next_run_id),
            "source_team_run_id": str(source_run.id),
        },
    )
    binding.last_domain_revision += 1
    binding.save(update_fields=["last_domain_revision", "updated_at"])
    command = RuntimeCommand(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        team_run=next_run,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key=command_key,
        request_hash=request_hash,
        payload={
            "wake_ref": f"doubao-continuation:{source_run.id}",
            "live_research_run_input": next_input.model_dump(mode="json"),
        },
        target_generation=binding.generation,
        expected_state="WAKE_ACCEPTED",
        status=RuntimeCommandStatus.OUTBOXED,
        domain_revision=binding.last_domain_revision,
        actor_type=CommandActorType.SYSTEM,
        actor_id="live-research-doubao-materializer-v1",
    )
    command.full_clean()
    command.save()
    outbox_payload = {
        "command_id": str(command.id),
        "command_type": RuntimeCommandType.WAKE,
    }
    outbox = RuntimeOutboxMessage(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        runtime_binding=binding,
        command=command,
        destination=OutboxDestination.TEMPORAL,
        temporal_namespace=binding.temporal_namespace,
        workflow_id=binding.workflow_id,
        message_type=RuntimeCommandType.WAKE,
        schema_version="showra.growth.runtime-command-outbox.v1",
        payload_ref=f"runtime-command:{command.id}",
        payload_hash=canonical_request_hash(
            operation="runtime_command_outbox.v1",
            payload=outbox_payload,
        ),
        idempotency_key=f"runtime-command-delivery:{command.id}",
        status=OutboxStatus.PENDING,
    )
    outbox.full_clean()
    outbox.save()
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        logical_operation_id=f"runtime-command:{command.id}",
        action_version=1,
        idempotency_key=command_key,
        operation_type=RuntimeCommandType.WAKE,
        target_entity_type="RuntimeCommand",
        target_entity_id=command.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"runtime-command:{command.id}",
        completed_at=now,
    )
    TeamEvent.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=binding.correlation_id,
        simulation=False,
        scenario_id=None,
        team=team,
        source_system="GROWTH_CONTROL_PLANE",
        source_event_id=f"runtime-command:{command.id}",
        event_type="TEAM_WAKE",
        subject_type="CompanyGrowthTeam",
        subject_id=team.id,
        payload_ref=f"runtime-command:{command.id}",
        target_runtime_binding=binding,
        target_generation=binding.generation,
        causation_id=command.id,
        occurred_at=now,
        status=TeamEventStatus.ACCEPTED,
    )
    usage = dict(source_run.usage)
    usage[LIVE_RESEARCH_DOUBAO_CONTINUATION_MATERIALIZED_USAGE_KEY_V1] = {
        "schema_version": (
            "showra.growth.live-research-doubao-continuation-materialized.v1"
        ),
        "next_team_run_ref": next_ref,
        "runtime_command_ref": f"runtime-command:{command.id}",
    }
    source_run.usage = usage
    source_run.save(update_fields=["usage", "updated_at"])
    return True


def reconcile_pending_doubao_team_run_continuations(*, batch_size: int = 100) -> int:
    candidate_ids = list(
        TeamRun.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            status=TeamRunStatus.COMPLETED,
            usage__has_key=LIVE_RESEARCH_DOUBAO_CONTINUATION_USAGE_KEY_V1,
        )
        .exclude(usage__has_key=LIVE_RESEARCH_DOUBAO_CONTINUATION_MATERIALIZED_USAGE_KEY_V1)
        .order_by("completed_at", "id")
        .values_list("id", flat=True)[:batch_size]
    )
    count = 0
    for run_id in candidate_ids:
        try:
            with transaction.atomic():
                if materialize_doubao_team_run_continuation(run_id):
                    count += 1
        except Exception:  # transient DB/runtime failures remain retryable next tick
            continue
    return count
