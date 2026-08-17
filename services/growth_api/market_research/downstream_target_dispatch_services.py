"""Durable outbox for downstream-target deterministic-evaluation dispatches.

The upstream discovery chain (fetch + match) stages a fully-frozen
``DownstreamTargetRunInputV1`` here before Temporal owns the deterministic
evaluate Activity.  Celery only drains this outbox into Temporal and reconciles
lost publishes; it never runs the Agent or the deterministic chain itself.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from teams.models import ExecutionMode

from .models import (
    DownstreamTargetDispatchIntent,
    DownstreamTargetDispatchStatus,
    SearchCandidateObservation,
)

_DOWNSTREAM_TARGET_DISPATCH_MAX_ATTEMPTS = 100
_DOWNSTREAM_TARGET_DISPATCH_RETRY_BACKOFF = timedelta(seconds=30)


class DownstreamTargetDispatchError(RuntimeError):
    pass


class DownstreamTargetDispatchConflict(DownstreamTargetDispatchError):
    pass


def _uuid(value: UUID | str, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise DownstreamTargetDispatchError(f"{field_name} must be a UUID") from exc


def _canonical_run_input(run_input: dict) -> str:
    return json.dumps(
        run_input,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _scoped_candidate(
    *,
    organization_id: UUID,
    candidate_observation_id: UUID,
) -> SearchCandidateObservation:
    try:
        return SearchCandidateObservation.objects.get(
            id=candidate_observation_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except SearchCandidateObservation.DoesNotExist as exc:
        raise DownstreamTargetDispatchError("CANDIDATE_OUTSIDE_LIVE_ORGANIZATION_SCOPE") from exc


@transaction.atomic
def stage_downstream_target_dispatch(
    *,
    organization_id: UUID | str,
    candidate_observation_id: UUID | str,
    workflow_id: str,
    run_input: dict,
    produced_at: datetime | None = None,
) -> DownstreamTargetDispatchIntent:
    """Idempotently stage one frozen downstream-target evaluation intent.

    One stable Workflow ID is frozen per candidate; the run input is write-once.
    Re-staging the same Workflow ID with the identical payload returns the
    existing intent; a differing payload is a conflict, never a silent overwrite.
    """
    organization_uuid = _uuid(organization_id, field_name="organization_id")
    candidate_uuid = _uuid(candidate_observation_id, field_name="candidate_observation_id")
    workflow_id = (workflow_id or "").strip()
    if not workflow_id or len(workflow_id) > 255:
        raise DownstreamTargetDispatchError("DISPATCH_WORKFLOW_ID_INVALID")
    if not isinstance(run_input, dict) or not run_input:
        raise DownstreamTargetDispatchError("DISPATCH_RUN_INPUT_INVALID")
    candidate = _scoped_candidate(
        organization_id=organization_uuid,
        candidate_observation_id=candidate_uuid,
    )
    canonical = _canonical_run_input(run_input)
    scheduled_at = produced_at or timezone.now()
    if scheduled_at.tzinfo is None:
        raise DownstreamTargetDispatchError("DISPATCH_TIME_MUST_BE_AWARE")

    existing = (
        DownstreamTargetDispatchIntent.objects.select_for_update()
        .filter(workflow_id=workflow_id)
        .first()
    )
    if existing is not None:
        if existing.candidate_observation_id != candidate.id:
            raise DownstreamTargetDispatchConflict("DISPATCH_WORKFLOW_ID_CANDIDATE_MISMATCH")
        if _canonical_run_input(existing.run_input) != canonical:
            raise DownstreamTargetDispatchConflict("DISPATCH_RUN_INPUT_CONFLICT")
        return existing

    intent = DownstreamTargetDispatchIntent(
        organization_id=organization_uuid,
        candidate_observation=candidate,
        workflow_id=workflow_id,
        run_input=run_input,
        status=DownstreamTargetDispatchStatus.PENDING,
        attempt_count=0,
        next_attempt_at=scheduled_at.astimezone(UTC),
    )
    intent.full_clean()
    intent.save()
    return intent


@transaction.atomic
def mark_downstream_target_dispatch_dispatched(
    *,
    intent_id: UUID | str,
    first_execution_run_id: str,
    dispatched_at: datetime | None = None,
) -> DownstreamTargetDispatchIntent:
    """Record a successful Temporal start/follow; the outbox row is terminal."""
    intent_uuid = _uuid(intent_id, field_name="intent_id")
    run_id = (first_execution_run_id or "").strip()
    if not run_id or len(run_id) > 255:
        raise DownstreamTargetDispatchError("DISPATCH_FIRST_EXECUTION_RUN_ID_INVALID")
    intent = DownstreamTargetDispatchIntent.objects.select_for_update().get(id=intent_uuid)
    intent.status = DownstreamTargetDispatchStatus.DISPATCHED
    intent.first_execution_run_id = run_id
    intent.dispatched_at = (dispatched_at or timezone.now()).astimezone(UTC)
    intent.last_error_code = ""
    intent.full_clean()
    intent.save(
        update_fields=[
            "status",
            "first_execution_run_id",
            "dispatched_at",
            "last_error_code",
            "updated_at",
        ]
    )
    return intent


@transaction.atomic
def mark_downstream_target_dispatch_failed(
    *,
    intent_id: UUID | str,
    error_code: str,
    now: datetime | None = None,
) -> DownstreamTargetDispatchIntent:
    """Record a failed dispatch with bounded retry backoff.

    The intent stays PENDING until attempts are exhausted, after which it is
    terminal FAILED and reconciliation stops selecting it.
    """
    intent_uuid = _uuid(intent_id, field_name="intent_id")
    checked_at = (now or timezone.now()).astimezone(UTC)
    intent = DownstreamTargetDispatchIntent.objects.select_for_update().get(id=intent_uuid)
    if intent.status == DownstreamTargetDispatchStatus.DISPATCHED:
        return intent
    intent.attempt_count += 1
    intent.last_error_code = (error_code or "").strip()[:120]
    if intent.attempt_count >= _DOWNSTREAM_TARGET_DISPATCH_MAX_ATTEMPTS:
        intent.status = DownstreamTargetDispatchStatus.FAILED
    else:
        intent.status = DownstreamTargetDispatchStatus.PENDING
        intent.next_attempt_at = checked_at + _DOWNSTREAM_TARGET_DISPATCH_RETRY_BACKOFF
    intent.full_clean()
    intent.save(
        update_fields=[
            "status",
            "attempt_count",
            "next_attempt_at",
            "last_error_code",
            "updated_at",
        ]
    )
    return intent


def select_due_downstream_target_dispatch_ids(
    *,
    limit: int = 50,
    now: datetime | None = None,
) -> tuple[UUID, ...]:
    """Select pending intents due for a bounded reconciliation pass."""
    checked_at = (now or timezone.now()).astimezone(UTC)
    bounded_limit = max(1, min(int(limit), 200))
    return tuple(
        DownstreamTargetDispatchIntent.objects.filter(
            status=DownstreamTargetDispatchStatus.PENDING,
            attempt_count__lt=_DOWNSTREAM_TARGET_DISPATCH_MAX_ATTEMPTS,
            next_attempt_at__lte=checked_at,
        )
        .order_by("next_attempt_at", "id")
        .values_list("id", flat=True)[:bounded_limit]
    )


__all__ = [
    "DownstreamTargetDispatchConflict",
    "DownstreamTargetDispatchError",
    "mark_downstream_target_dispatch_dispatched",
    "mark_downstream_target_dispatch_failed",
    "select_due_downstream_target_dispatch_ids",
    "stage_downstream_target_dispatch",
]
