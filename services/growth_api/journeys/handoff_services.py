from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from common.idempotency import canonical_request_hash
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from team_runtime.models import IdempotencyRecord, IdempotencyStatus
from teams.models import ExecutionMode

from .models import (
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    ProspectJourney,
)
from .state_machines import (
    HandoffResolutionAction,
    JourneyTransitionError,
    assert_journey_transition,
    resolve_handoff_target,
)

HANDOFF_OPERATOR_ROLES = frozenset(
    {
        OrganizationRole.ORG_ADMIN,
        OrganizationRole.OPERATOR,
    }
)
REVIEW_HANDOFF_TYPES = frozenset(
    {
        HandoffType.ACCOUNT_REVIEW,
        HandoffType.DATA_REVIEW,
        HandoffType.TECHNICAL_REVIEW,
        HandoffType.POLICY_REVIEW,
    }
)
SALES_HANDOFF_TYPES = frozenset(
    {
        HandoffType.REPLY,
        HandoffType.INQUIRY,
        HandoffType.SAMPLE_REQUEST,
        HandoffType.SALES_OPPORTUNITY,
    }
)


class HandoffApplicationError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        self.message = message
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class HandoffCommandResult:
    handoff_id: UUID
    journey_id: UUID | None
    handoff_status: str
    journey_status: str | None
    resolution_code: str
    replayed: bool


def _fail(reason_code: str, message: str) -> None:
    raise HandoffApplicationError(reason_code, message)


def _uuid(value, *, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise HandoffApplicationError(
            "HANDOFF_INPUT_INVALID",
            f"{field} must be a UUID",
        ) from exc


def _validated_scope(
    *, execution_mode: str, scenario_id: UUID | str | None
) -> tuple[str, UUID | None]:
    if execution_mode not in ExecutionMode.values:
        _fail("HANDOFF_SCOPE_INVALID", "execution_mode is not supported")
    normalized_scenario_id = (
        _uuid(scenario_id, field="scenario_id") if scenario_id is not None else None
    )
    if execution_mode == ExecutionMode.LIVE:
        if normalized_scenario_id is not None:
            _fail("HANDOFF_SCOPE_INVALID", "LIVE commands cannot use a simulation scenario")
    elif normalized_scenario_id is None:
        _fail(
            "HANDOFF_SCOPE_INVALID",
            "DRY_RUN and SANDBOX commands require an explicit scenario",
        )
    return execution_mode, normalized_scenario_id


def _scope_filter(*, execution_mode: str, scenario_id: UUID | None) -> dict[str, object]:
    if execution_mode == ExecutionMode.LIVE:
        return {
            "execution_mode": ExecutionMode.LIVE,
            "simulation": False,
            "scenario__isnull": True,
        }
    return {
        "execution_mode": execution_mode,
        "simulation": True,
        "scenario_id": scenario_id,
    }


def _lock_organization_and_membership(*, organization_id: UUID, actor) -> Organization:
    try:
        organization = Organization.objects.select_for_update().get(id=organization_id)
    except Organization.DoesNotExist:
        _fail("HANDOFF_ORGANIZATION_NOT_FOUND", "organization was not found")
    if (
        organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        _fail(
            "HANDOFF_ORGANIZATION_INACTIVE",
            "handoff commands require an active supplier organization",
        )
    if getattr(actor, "pk", None) is None:
        _fail("HANDOFF_MEMBERSHIP_REQUIRED", "an authenticated organization member is required")
    membership = (
        Membership.objects.select_for_update()
        .filter(
            organization=organization,
            user=actor,
            is_active=True,
            role__in=HANDOFF_OPERATOR_ROLES,
        )
        .first()
    )
    if membership is None:
        _fail(
            "HANDOFF_MEMBERSHIP_REQUIRED",
            "an active ORG_ADMIN or OPERATOR membership is required",
        )
    return organization


def _lock_scoped_handoff(
    *,
    organization: Organization,
    handoff_id: UUID,
    execution_mode: str,
    scenario_id: UUID | None,
) -> tuple[Handoff, ProspectJourney | None]:
    filters = {
        "id": handoff_id,
        "organization": organization,
        **_scope_filter(execution_mode=execution_mode, scenario_id=scenario_id),
    }
    candidate = Handoff.objects.filter(**filters).values("journey_id").first()
    if candidate is None:
        _fail("HANDOFF_NOT_FOUND", "handoff was not found in the requested scope")

    journey = None
    if candidate["journey_id"] is not None:
        try:
            journey = ProspectJourney.objects.select_for_update().get(
                id=candidate["journey_id"],
                organization=organization,
                **_scope_filter(execution_mode=execution_mode, scenario_id=scenario_id),
            )
        except ProspectJourney.DoesNotExist:
            _fail("HANDOFF_LINEAGE_INVALID", "handoff Journey is outside the requested scope")

    try:
        handoff = (
            Handoff.objects.select_for_update(of=("self",))
            .select_related("journey", "assigned_to")
            .get(**filters)
        )
    except Handoff.DoesNotExist:
        _fail("HANDOFF_NOT_FOUND", "handoff was not found in the requested scope")
    if handoff.journey_id != (journey.id if journey is not None else None):
        _fail("HANDOFF_LINEAGE_CHANGED", "handoff Journey changed while acquiring locks")
    if journey is not None and (
        handoff.subject_type != "PROSPECT_JOURNEY"
        or handoff.subject_id != journey.id
        or journey.handoff_id != handoff.id
    ):
        _fail("HANDOFF_LINEAGE_INVALID", "handoff does not own the current Journey handoff")
    return handoff, journey


def _assert_subject_state(*, handoff: Handoff, journey: ProspectJourney | None) -> None:
    if handoff.handoff_type == HandoffType.GRADUATION_REVIEW:
        return
    if journey is None:
        _fail("HANDOFF_LINEAGE_INVALID", "Journey handoff is missing its Journey")
    if handoff.handoff_type in REVIEW_HANDOFF_TYPES:
        if journey.status != JourneyStatus.REVIEW:
            _fail(
                "REVIEW_HANDOFF_STATE_INVALID",
                "review handoff requires a Journey in REVIEW",
            )
        return
    if handoff.handoff_type in SALES_HANDOFF_TYPES:
        if journey.status != JourneyStatus.HANDOFF:
            _fail(
                "SALES_HANDOFF_STATE_INVALID",
                "sales handoff requires a Journey in HANDOFF",
            )
        return
    _fail("HANDOFF_TYPE_UNSUPPORTED", "handoff type is not supported")


def _request_hash(
    *,
    operation: str,
    handoff_id: UUID,
    execution_mode: str,
    scenario_id: UUID | None,
    resolution_action: str | None,
) -> str:
    return canonical_request_hash(
        operation=operation,
        payload={
            "handoff_id": str(handoff_id),
            "execution_mode": execution_mode,
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
            "resolution_action": resolution_action,
        },
    )


def _lock_idempotency_replay(
    *,
    organization: Organization,
    idempotency_key: str,
    operation_type: str,
    handoff_id: UUID,
    request_hash: str,
    execution_mode: str,
    scenario_id: UUID | None,
) -> IdempotencyRecord | None:
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(organization=organization, idempotency_key=idempotency_key)
        .first()
    )
    if record is None:
        return None
    expected_simulation = execution_mode != ExecutionMode.LIVE
    if (
        record.operation_type != operation_type
        or record.target_entity_type != "Handoff"
        or record.target_entity_id != handoff_id
        or record.request_hash != request_hash
        or record.execution_mode != execution_mode
        or record.simulation != expected_simulation
        or record.scenario_id != scenario_id
    ):
        _fail("IDEMPOTENCY_KEY_REUSED", "Idempotency-Key was already used for another request")
    if record.status != IdempotencyStatus.SUCCEEDED:
        _fail("IDEMPOTENCY_RESULT_UNAVAILABLE", "previous handoff command did not complete")
    return record


def _record_idempotency(
    *,
    organization: Organization,
    handoff: Handoff,
    idempotency_key: str,
    operation_type: str,
    request_hash: str,
) -> None:
    IdempotencyRecord.objects.create(
        organization=organization,
        execution_mode=handoff.execution_mode,
        correlation_id=handoff.correlation_id,
        simulation=handoff.simulation,
        scenario_id=handoff.scenario_id,
        logical_operation_id=f"handoff:{handoff.id}:{operation_type}:{idempotency_key}",
        action_version=1,
        idempotency_key=idempotency_key,
        operation_type=operation_type,
        target_entity_type="Handoff",
        target_entity_id=handoff.id,
        request_hash=request_hash,
        status=IdempotencyStatus.SUCCEEDED,
        result_ref=f"handoff:{handoff.id}",
        completed_at=timezone.now(),
    )


def _result(
    handoff: Handoff,
    journey: ProspectJourney | None,
    *,
    replayed: bool,
) -> HandoffCommandResult:
    return HandoffCommandResult(
        handoff_id=handoff.id,
        journey_id=journey.id if journey is not None else None,
        handoff_status=handoff.status,
        journey_status=journey.status if journey is not None else None,
        resolution_code=handoff.resolution_code,
        replayed=replayed,
    )


def _audit_success(
    *,
    organization: Organization,
    actor,
    action: str,
    handoff: Handoff,
    before: dict[str, object],
    after: dict[str, object],
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization=organization,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action=action,
        entity_type="Handoff",
        entity_id=handoff.id,
        before=before,
        after=after,
        request_id=request_id,
    )


def _audit_rejection(
    *,
    organization_id: UUID,
    actor,
    operation: str,
    handoff_id: UUID,
    execution_mode: str,
    scenario_id: UUID | None,
    resolution_action: str | None,
    reason_code: str,
    request_id: str,
) -> None:
    if not Organization.objects.filter(id=organization_id).exists():
        return
    AuditEvent.objects.create(
        organization_id=organization_id,
        actor_type=ActorType.USER,
        actor_id=str(getattr(actor, "pk", "") or ""),
        action=f"handoff.{operation.lower()}_rejected",
        entity_type="Handoff",
        entity_id=handoff_id,
        before=None,
        after={
            "reason_code": reason_code,
            "execution_mode": execution_mode,
            "scenario_id": str(scenario_id) if scenario_id is not None else None,
            "resolution_action": resolution_action,
        },
        request_id=request_id,
    )


def _accept_handoff_atomic(
    *,
    organization_id: UUID,
    handoff_id: UUID,
    execution_mode: str,
    scenario_id: UUID | None,
    actor,
    idempotency_key: str,
    request_id: str,
) -> HandoffCommandResult:
    with transaction.atomic():
        organization = _lock_organization_and_membership(
            organization_id=organization_id,
            actor=actor,
        )
        request_hash = _request_hash(
            operation="handoff.accept.v1",
            handoff_id=handoff_id,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
            resolution_action=None,
        )
        replay = _lock_idempotency_replay(
            organization=organization,
            idempotency_key=idempotency_key,
            operation_type="HANDOFF_ACCEPT",
            handoff_id=handoff_id,
            request_hash=request_hash,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        handoff, journey = _lock_scoped_handoff(
            organization=organization,
            handoff_id=handoff_id,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        if replay is not None:
            return _result(handoff, journey, replayed=True)

        _assert_subject_state(handoff=handoff, journey=journey)
        if handoff.status == HandoffStatus.ACCEPTED:
            if handoff.assigned_to_id != actor.pk:
                _fail("HANDOFF_ALREADY_ASSIGNED", "handoff is assigned to another member")
            _record_idempotency(
                organization=organization,
                handoff=handoff,
                idempotency_key=idempotency_key,
                operation_type="HANDOFF_ACCEPT",
                request_hash=request_hash,
            )
            return _result(handoff, journey, replayed=True)
        if handoff.status != HandoffStatus.OPEN:
            _fail("HANDOFF_ACCEPT_STATE_INVALID", "only an OPEN handoff can be accepted")

        now = timezone.now()
        before = {
            "status": handoff.status,
            "assigned_to_id": None,
            "accepted_at": None,
        }
        handoff.status = HandoffStatus.ACCEPTED
        handoff.assigned_to = actor
        handoff.accepted_at = now
        handoff.save(update_fields=["status", "assigned_to", "accepted_at", "updated_at"])
        _record_idempotency(
            organization=organization,
            handoff=handoff,
            idempotency_key=idempotency_key,
            operation_type="HANDOFF_ACCEPT",
            request_hash=request_hash,
        )
        _audit_success(
            organization=organization,
            actor=actor,
            action="handoff.accepted",
            handoff=handoff,
            before=before,
            after={
                "status": handoff.status,
                "assigned_to_id": str(actor.pk),
                "accepted_at": now.isoformat(),
            },
            request_id=request_id,
        )
        return _result(handoff, journey, replayed=False)


def accept_handoff(
    *,
    organization_id: UUID | str,
    handoff_id: UUID | str,
    execution_mode: str,
    scenario_id: UUID | str | None,
    actor,
    idempotency_key: str,
    request_id: str = "",
) -> HandoffCommandResult:
    normalized_organization_id = _uuid(organization_id, field="organization_id")
    normalized_handoff_id = _uuid(handoff_id, field="handoff_id")
    normalized_mode = execution_mode
    normalized_scenario_id: UUID | None = None
    try:
        normalized_mode, normalized_scenario_id = _validated_scope(
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        return _accept_handoff_atomic(
            organization_id=normalized_organization_id,
            handoff_id=normalized_handoff_id,
            execution_mode=normalized_mode,
            scenario_id=normalized_scenario_id,
            actor=actor,
            idempotency_key=idempotency_key,
            request_id=request_id,
        )
    except HandoffApplicationError as exc:
        _audit_rejection(
            organization_id=normalized_organization_id,
            actor=actor,
            operation="accept",
            handoff_id=normalized_handoff_id,
            execution_mode=normalized_mode,
            scenario_id=normalized_scenario_id,
            resolution_action=None,
            reason_code=exc.reason_code,
            request_id=request_id,
        )
        raise


def _resolve_handoff_atomic(
    *,
    organization_id: UUID,
    handoff_id: UUID,
    execution_mode: str,
    scenario_id: UUID | None,
    actor,
    idempotency_key: str,
    resolution_action: HandoffResolutionAction,
    request_id: str,
) -> HandoffCommandResult:
    with transaction.atomic():
        organization = _lock_organization_and_membership(
            organization_id=organization_id,
            actor=actor,
        )
        request_hash = _request_hash(
            operation="handoff.resolve.v1",
            handoff_id=handoff_id,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
            resolution_action=resolution_action,
        )
        replay = _lock_idempotency_replay(
            organization=organization,
            idempotency_key=idempotency_key,
            operation_type="HANDOFF_RESOLVE",
            handoff_id=handoff_id,
            request_hash=request_hash,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        handoff, journey = _lock_scoped_handoff(
            organization=organization,
            handoff_id=handoff_id,
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        if replay is not None:
            return _result(handoff, journey, replayed=True)

        if handoff.handoff_type == HandoffType.GRADUATION_REVIEW:
            _fail(
                "GRADUATION_REVIEW_REQUIRES_SPECIALIZED_COMMAND",
                "graduation review must use the experiment graduation-review command",
            )
        if handoff.status == HandoffStatus.RESOLVED:
            if (
                handoff.assigned_to_id == actor.pk
                and handoff.resolution_code == resolution_action
                and journey is not None
            ):
                try:
                    expected_target = resolve_handoff_target(
                        journey_status=(
                            JourneyStatus.REVIEW
                            if handoff.handoff_type in REVIEW_HANDOFF_TYPES
                            else JourneyStatus.HANDOFF
                        ),
                        handoff_type=handoff.handoff_type,
                        action=resolution_action,
                    )
                except JourneyTransitionError as exc:  # pragma: no cover - guarded below
                    _fail(exc.reason_code, str(exc))
                if journey.status == expected_target:
                    _record_idempotency(
                        organization=organization,
                        handoff=handoff,
                        idempotency_key=idempotency_key,
                        operation_type="HANDOFF_RESOLVE",
                        request_hash=request_hash,
                    )
                    return _result(handoff, journey, replayed=True)
            _fail("HANDOFF_RESOLUTION_CONFLICT", "handoff was resolved with another outcome")
        if handoff.status != HandoffStatus.ACCEPTED:
            _fail("HANDOFF_RESOLVE_STATE_INVALID", "only an ACCEPTED handoff can be resolved")
        if handoff.assigned_to_id != actor.pk:
            _fail("HANDOFF_ASSIGNEE_MISMATCH", "only the assigned member can resolve the handoff")
        _assert_subject_state(handoff=handoff, journey=journey)
        if journey is None:  # pragma: no cover - non-graduation subject check above
            _fail("HANDOFF_LINEAGE_INVALID", "handoff is missing its Journey")
        try:
            target = resolve_handoff_target(
                journey_status=journey.status,
                handoff_type=handoff.handoff_type,
                action=resolution_action,
            )
            assert_journey_transition(
                journey.status,
                target,
                reason_code=f"HANDOFF_{resolution_action}",
            )
        except JourneyTransitionError as exc:
            _fail(exc.reason_code, exc.args[0])

        now = timezone.now()
        journey_before = {"status": journey.status, "version": journey.version}
        journey.status = target
        journey.version += 1
        if target == JourneyStatus.CONVERTED:
            journey.outcome = JourneyStatus.CONVERTED
        elif target == JourneyStatus.CLOSED_NOT_CONVERTED:
            journey.outcome = JourneyStatus.CLOSED_NOT_CONVERTED
        journey_update_fields = ["status", "version", "updated_at"]
        if target in {JourneyStatus.CONVERTED, JourneyStatus.CLOSED_NOT_CONVERTED}:
            journey_update_fields.append("outcome")
            FollowupSchedule.objects.filter(
                journey=journey,
                status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE],
            ).update(
                status=FollowupStatus.CANCELLED,
                stop_reason="HANDOFF_RESOLVED",
                updated_at=now,
            )
        journey.save(update_fields=journey_update_fields)

        handoff_before = {
            "status": handoff.status,
            "resolution_code": handoff.resolution_code,
            "resolved_at": None,
        }
        handoff.status = HandoffStatus.RESOLVED
        handoff.resolution_code = resolution_action
        handoff.resolved_at = now
        handoff.save(update_fields=["status", "resolution_code", "resolved_at", "updated_at"])
        _record_idempotency(
            organization=organization,
            handoff=handoff,
            idempotency_key=idempotency_key,
            operation_type="HANDOFF_RESOLVE",
            request_hash=request_hash,
        )
        AuditEvent.objects.create(
            organization=organization,
            actor_type=ActorType.USER,
            actor_id=str(actor.pk),
            action="prospect_journey.transitioned",
            entity_type="ProspectJourney",
            entity_id=journey.id,
            before=journey_before,
            after={
                "status": journey.status,
                "version": journey.version,
                "reason_code": f"HANDOFF_{resolution_action}",
                "handoff_id": str(handoff.id),
            },
            request_id=request_id,
        )
        _audit_success(
            organization=organization,
            actor=actor,
            action="handoff.resolved",
            handoff=handoff,
            before=handoff_before,
            after={
                "status": handoff.status,
                "resolution_code": handoff.resolution_code,
                "resolved_at": now.isoformat(),
                "journey_status": journey.status,
                "journey_version": journey.version,
            },
            request_id=request_id,
        )
        return _result(handoff, journey, replayed=False)


def resolve_handoff(
    *,
    organization_id: UUID | str,
    handoff_id: UUID | str,
    execution_mode: str,
    scenario_id: UUID | str | None,
    actor,
    idempotency_key: str,
    resolution_action: HandoffResolutionAction | str,
    request_id: str = "",
) -> HandoffCommandResult:
    normalized_organization_id = _uuid(organization_id, field="organization_id")
    normalized_handoff_id = _uuid(handoff_id, field="handoff_id")
    normalized_mode = execution_mode
    normalized_scenario_id: UUID | None = None
    normalized_action = str(resolution_action)
    try:
        normalized_mode, normalized_scenario_id = _validated_scope(
            execution_mode=execution_mode,
            scenario_id=scenario_id,
        )
        try:
            action = HandoffResolutionAction(resolution_action)
        except ValueError as exc:
            raise HandoffApplicationError(
                "HANDOFF_RESOLUTION_ACTION_INVALID",
                "resolution action is not supported",
            ) from exc
        normalized_action = action.value
        return _resolve_handoff_atomic(
            organization_id=normalized_organization_id,
            handoff_id=normalized_handoff_id,
            execution_mode=normalized_mode,
            scenario_id=normalized_scenario_id,
            actor=actor,
            idempotency_key=idempotency_key,
            resolution_action=action,
            request_id=request_id,
        )
    except HandoffApplicationError as exc:
        _audit_rejection(
            organization_id=normalized_organization_id,
            actor=actor,
            operation="resolve",
            handoff_id=normalized_handoff_id,
            execution_mode=normalized_mode,
            scenario_id=normalized_scenario_id,
            resolution_action=normalized_action,
            reason_code=exc.reason_code,
            request_id=request_id,
        )
        raise
