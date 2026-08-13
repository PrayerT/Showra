"""Exact-ref preflight for one persisted Agent-led LIVE START outbox.

The normal control-plane transaction remains the sole writer of RuntimeCommand
and RuntimeOutboxMessage.  This module only gives an operator a bounded way to
select the already-authorized START by tenant + command ID before the existing
outbox dispatcher claims it.  No payload field, workflow ID, or outbox ID is
accepted from the caller.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal, NoReturn
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from common.idempotency import canonical_request_hash
from growth_runtime.live_research_official_document_authority import (
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from team_runtime.models import (
    CommandActorType,
    ExecutionProfile,
    IdempotencyRecord,
    IdempotencyStatus,
    OutboxDestination,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRuntimeBinding,
)
from team_runtime.tasks import (
    LIVE_RESEARCH_RUNTIME_LANE_V2,
    _assert_command_runtime_lane,
    _claim_and_prepare,
    _dispatch_to_temporal,
    _live_research_supervisor_input,
    _live_shadow_runtime_lane,
    _record_dispatch_failure,
    _record_dispatch_success,
)
from teams.live_research_team_services import (
    LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2,
    LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2,
    _supervisor_input_from_command,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V2


class ExplicitLiveResearchDispatchConflict(RuntimeError):
    """Stable sanitized preflight failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class LiveResearchStartDispatchPreflightV1:
    organization_id: str
    command_id: str
    outbox_id: str
    runtime_binding_id: str
    mandate_id: str
    mandate_version: int
    command_status: str
    outbox_status: str
    outbox_attempt_count: int
    outbox_max_attempts: int
    state: Literal["READY", "ALREADY_DELIVERED"]
    provider_send_count: int = 0
    customer_side_effect_count: int = 0
    third_party_write_count: int = 0
    temporal_start_count: int = 0


@dataclass(frozen=True, slots=True)
class LiveResearchStartDispatchResultV1:
    preflight: LiveResearchStartDispatchPreflightV1
    dispatch_status: Literal["DELIVERED", "ALREADY_DELIVERED"]
    workflow_run_id: str
    provider_send_count: int = 0
    customer_side_effect_count: int = 0
    third_party_write_count: int = 0
    temporal_start_count: int = 0


def _fail(code: str) -> NoReturn:
    raise ExplicitLiveResearchDispatchConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _load_exact_start_dispatch_v1(
    *,
    organization_id: UUID | str,
    command_id: UUID | str,
    lock: bool,
) -> LiveResearchStartDispatchPreflightV1:
    organization_uuid = _uuid(
        organization_id,
        code="LIVE_RESEARCH_START_DISPATCH_ORGANIZATION_INVALID",
    )
    command_uuid = _uuid(
        command_id,
        code="LIVE_RESEARCH_START_DISPATCH_COMMAND_INVALID",
    )
    try:
        command = RuntimeCommand.objects.select_related(
            "organization",
            "team",
        ).get(id=command_uuid, organization_id=organization_uuid)
    except RuntimeCommand.DoesNotExist:
        _fail("LIVE_RESEARCH_START_DISPATCH_COMMAND_NOT_FOUND")
    if command.runtime_binding_id is None:
        _fail("LIVE_RESEARCH_START_DISPATCH_FENCE_MISMATCH")
    # Keep the same lock order as the generic dispatcher and settlement path:
    # outbox -> binding -> command.  This makes a concurrent Celery claim wait
    # at the linearization row instead of deadlocking the exact operation.
    outbox_query = RuntimeOutboxMessage.objects
    if lock:
        outbox_query = outbox_query.select_for_update(of=("self",))
    outboxes = tuple(
        outbox_query.filter(organization_id=organization_uuid, command=command).order_by(
            "created_at"
        )
    )
    if len(outboxes) != 1:
        _fail("LIVE_RESEARCH_START_DISPATCH_OUTBOX_NOT_UNIQUE")
    outbox = outboxes[0]
    binding_query = TeamRuntimeBinding.objects
    if lock:
        binding_query = binding_query.select_for_update(of=("self",))
    binding = binding_query.select_related("mandate", "team").get(
        id=command.runtime_binding_id,
        organization_id=organization_uuid,
    )
    if lock:
        command = (
            RuntimeCommand.objects.select_for_update(of=("self",))
            .select_related("organization", "team")
            .get(id=command_uuid, organization_id=organization_uuid)
        )
        if command.runtime_binding_id != binding.id:
            _fail("LIVE_RESEARCH_START_DISPATCH_FENCE_MISMATCH")
    team = binding.team
    mandate = binding.mandate
    try:
        command.full_clean()
        outbox.full_clean()
        binding.full_clean()
        team.full_clean()
        mandate.full_clean()
    except ValidationError:
        _fail("LIVE_RESEARCH_START_DISPATCH_LEDGER_INVALID")

    now = timezone.now()
    expected_request_hash = canonical_request_hash(
        operation=LIVE_RESEARCH_TEAM_START_OPERATION_VERSION_V2,
        payload={"mandate_id": str(mandate.id)},
    )
    expected_payload_hash = canonical_request_hash(
        operation="runtime_command_outbox.v1",
        payload={
            "command_id": str(command.id),
            "command_type": RuntimeCommandType.START,
        },
    )
    try:
        runtime_lane = _live_shadow_runtime_lane(binding.task_queue)
        _assert_command_runtime_lane(command, runtime_lane=runtime_lane)
        supervisor_input = _live_research_supervisor_input(command)
        stronger_supervisor_input = _supervisor_input_from_command(command)
        document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
            mandate.portfolio_scope
        )
    except Exception as error:
        raise ExplicitLiveResearchDispatchConflict(
            "LIVE_RESEARCH_START_DISPATCH_SUPERVISOR_INPUT_INVALID"
        ) from error
    expected_payload = {
        "mandate_id": str(mandate.id),
        "execution_profile": ExecutionProfile.LIVE_SHADOW,
        "runtime_lane": LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2,
        "live_research_supervisor_input": stronger_supervisor_input.model_dump(mode="json"),
    }
    if (
        command.command_type != RuntimeCommandType.START
        or command.organization_id != organization_uuid
        or command.team_id != binding.team_id
        or command.runtime_binding_id != binding.id
        or command.target_generation != binding.generation
        or command.team_run_id is not None
        or command.expected_state != RuntimeObservedState.RUNNING
        or command.actor_type != CommandActorType.USER
        or not command.actor_id
        or command.request_hash != expected_request_hash
        or command.payload != expected_payload
        or command.execution_mode != ExecutionMode.LIVE
        or command.simulation
        or command.scenario_id is not None
        or binding.execution_mode != ExecutionMode.LIVE
        or binding.simulation
        or binding.scenario_id is not None
        or binding.execution_profile != ExecutionProfile.LIVE_SHADOW
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.last_domain_revision != command.domain_revision
        or binding.mandate_id is None
        or binding.mandate_version != binding.mandate.version
        or binding.mandate_id != mandate.id
        or binding.team_id != team.id
        or binding.correlation_id != mandate.correlation_id
        or team.organization_id != organization_uuid
        or team.active_runtime_binding_id != binding.id
        or team.status != TeamStatus.ACTIVE
        or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V2
        or mandate.organization_id != organization_uuid
        or mandate.company_growth_team_id != team.id
        or mandate.status != MandateStatus.ACTIVE
        or mandate.execution_mode != ExecutionMode.LIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or outbox.command_id != command.id
        or outbox.runtime_binding_id != binding.id
        or outbox.organization_id != organization_uuid
        or outbox.team_id != binding.team_id
        or outbox.execution_mode != ExecutionMode.LIVE
        or outbox.simulation
        or outbox.scenario_id is not None
        or outbox.destination != OutboxDestination.TEMPORAL
        or outbox.message_type != RuntimeCommandType.START
        or outbox.temporal_namespace != binding.temporal_namespace
        or outbox.workflow_id != binding.workflow_id
        or outbox.schema_version != "showra.growth.runtime-command-outbox.v1"
        or outbox.payload_ref != f"runtime-command:{command.id}"
        or outbox.payload_hash != expected_payload_hash
        or outbox.idempotency_key != f"runtime-command-delivery:{command.id}"
        or command.correlation_id != binding.correlation_id
        or outbox.correlation_id != binding.correlation_id
    ):
        _fail("LIVE_RESEARCH_START_DISPATCH_FENCE_MISMATCH")

    if (
        runtime_lane != LIVE_RESEARCH_RUNTIME_LANE_V2
        or runtime_lane != LIVE_RESEARCH_TEAM_RUNTIME_LANE_V2
        or supervisor_input != stronger_supervisor_input
        or supervisor_input.initial_run_input.mandate_ref
        != f"growth-mandate:{binding.mandate_id}:v{binding.mandate_version}"
        or supervisor_input.initial_run_input.mandate_content_hash
        != mandate_content_hash(binding.mandate)
        or supervisor_input.mandate_content_hash != mandate_content_hash(mandate)
        or supervisor_input.initial_run_input.subject_ref
        != f"growth-mandate:{mandate.id}:v{mandate.version}"
        or supervisor_input.initial_run_input.subject_content_hash != mandate_content_hash(mandate)
        or supervisor_input.initial_run_input.official_public_document_fetch_authority
        != document_authority
        or supervisor_input.initial_run_input.official_public_document_fetch_authority_hash
        != document_authority.content_hash
        or cycle_authority is None
        or supervisor_input.official_research_cycle_authority != cycle_authority
        or supervisor_input.official_research_cycle_authority_hash != cycle_authority.content_hash
    ):
        _fail("LIVE_RESEARCH_START_DISPATCH_SUPERVISOR_INPUT_INVALID")

    idempotency_matches = IdempotencyRecord.objects.filter(
        organization_id=organization_uuid,
        idempotency_key=command.idempotency_key,
        operation_type=RuntimeCommandType.START,
        target_entity_type="RuntimeCommand",
        target_entity_id=command.id,
        request_hash=expected_request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"runtime-command:{command.id}",
    ).count()
    if idempotency_matches != 1:
        _fail("LIVE_RESEARCH_START_DISPATCH_AUTHORIZATION_RECEIPT_INVALID")

    earlier_unsettled = RuntimeOutboxMessage.objects.filter(
        runtime_binding=binding,
        command__domain_revision__lt=command.domain_revision,
    ).exclude(status__in=(OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER))
    if earlier_unsettled.exists():
        _fail("LIVE_RESEARCH_START_DISPATCH_EARLIER_REVISION_PENDING")
    if RuntimeCommand.objects.filter(
        runtime_binding=binding,
        domain_revision__gt=command.domain_revision,
    ).exists():
        _fail("LIVE_RESEARCH_START_DISPATCH_SUPERSEDED")

    delivered = outbox.status == OutboxStatus.DELIVERED and command.status in {
        RuntimeCommandStatus.DELIVERED,
        RuntimeCommandStatus.APPLIED,
    }
    if delivered:
        state: Literal["READY", "ALREADY_DELIVERED"] = "ALREADY_DELIVERED"
    else:
        if (
            command.status != RuntimeCommandStatus.OUTBOXED
            or outbox.status not in {OutboxStatus.PENDING, OutboxStatus.FAILED}
            or outbox.available_at > now
            or (outbox.leased_until is not None and outbox.leased_until > now)
            or outbox.attempt_count >= outbox.max_attempts
            or binding.observed_state
            not in {RuntimeObservedState.PROVISIONED, RuntimeObservedState.STARTING}
        ):
            _fail("LIVE_RESEARCH_START_DISPATCH_NOT_READY")
        state = "READY"

    return LiveResearchStartDispatchPreflightV1(
        organization_id=str(organization_uuid),
        command_id=str(command.id),
        outbox_id=str(outbox.id),
        runtime_binding_id=str(binding.id),
        mandate_id=str(binding.mandate_id),
        mandate_version=binding.mandate_version,
        command_status=command.status,
        outbox_status=outbox.status,
        outbox_attempt_count=outbox.attempt_count,
        outbox_max_attempts=outbox.max_attempts,
        state=state,
    )


@transaction.atomic
def preflight_live_research_start_dispatch_v1(
    *,
    organization_id: UUID | str,
    command_id: UUID | str,
) -> LiveResearchStartDispatchPreflightV1:
    """Rebuild one START target without claiming its outbox or contacting Temporal."""

    return _load_exact_start_dispatch_v1(
        organization_id=organization_id,
        command_id=command_id,
        lock=False,
    )


@transaction.atomic
def _claim_live_research_start_dispatch_v1(
    *,
    organization_id: UUID | str,
    command_id: UUID | str,
):
    preview = _load_exact_start_dispatch_v1(
        organization_id=organization_id,
        command_id=command_id,
        lock=True,
    )
    if preview.state == "ALREADY_DELIVERED":
        return preview, None
    prepared = _claim_and_prepare(UUID(preview.outbox_id))
    if prepared is None:
        # A no-op from the generic claim is deliberately not interpreted as
        # success.  Only the immutable delivered state above is replayable.
        _fail("LIVE_RESEARCH_START_DISPATCH_CLAIM_FAILED")
    if (
        str(prepared.outbox_id) != preview.outbox_id
        or str(prepared.command_id) != preview.command_id
        or prepared.message_type != RuntimeCommandType.START
        or prepared.execution_profile != ExecutionProfile.LIVE_SHADOW
        or prepared.live_research_supervisor_input is None
    ):
        _fail("LIVE_RESEARCH_START_DISPATCH_CLAIM_FENCE_MISMATCH")
    return preview, prepared


def execute_live_research_start_dispatch_v1(
    *,
    organization_id: UUID | str,
    command_id: UUID | str,
) -> LiveResearchStartDispatchResultV1:
    """Claim exactly once, then contact Temporal outside the ledger transaction."""

    preview, prepared = _claim_live_research_start_dispatch_v1(
        organization_id=organization_id,
        command_id=command_id,
    )
    if prepared is None:
        binding = TeamRuntimeBinding.objects.only("latest_workflow_run_id").get(
            pk=preview.runtime_binding_id
        )
        return LiveResearchStartDispatchResultV1(
            preflight=preview,
            dispatch_status="ALREADY_DELIVERED",
            workflow_run_id=binding.latest_workflow_run_id,
            temporal_start_count=0,
        )
    try:
        runtime_result = asyncio.run(_dispatch_to_temporal(prepared))
        workflow_run_id = str(runtime_result.get("workflow_run_id") or "")
        if not workflow_run_id:
            raise RuntimeError("LIVE_RESEARCH_START_WORKFLOW_RUN_ID_MISSING")
        _record_dispatch_success(prepared, runtime_result)
    except Exception as error:
        try:
            _record_dispatch_failure(prepared.outbox_id, error)
        except Exception as settlement_error:
            raise ExplicitLiveResearchDispatchConflict(
                "LIVE_RESEARCH_START_DISPATCH_SETTLEMENT_FAILED"
            ) from settlement_error
        raise ExplicitLiveResearchDispatchConflict(
            "LIVE_RESEARCH_START_DISPATCH_TEMPORAL_FAILED"
        ) from error
    settled = preflight_live_research_start_dispatch_v1(
        organization_id=preview.organization_id,
        command_id=preview.command_id,
    )
    if settled.state != "ALREADY_DELIVERED" or settled.outbox_id != preview.outbox_id:
        _fail("LIVE_RESEARCH_START_DISPATCH_SETTLEMENT_MISMATCH")
    return LiveResearchStartDispatchResultV1(
        preflight=settled,
        dispatch_status="DELIVERED",
        workflow_run_id=workflow_run_id,
        temporal_start_count=1,
    )


__all__ = [
    "ExplicitLiveResearchDispatchConflict",
    "LiveResearchStartDispatchPreflightV1",
    "LiveResearchStartDispatchResultV1",
    "execute_live_research_start_dispatch_v1",
    "preflight_live_research_start_dispatch_v1",
]
