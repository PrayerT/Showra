"""Short, reconstructable Celery tasks for the Journey domain.

Only rebuildable short jobs belong here (ADR-0004): outcome recommendation
drafts are derived from durable rows and are idempotent by input hash, so a
dropped execution simply re-runs.  Long-lived Timers, Signals and Agent runs
stay in Temporal.
"""

from __future__ import annotations

from dataclasses import asdict
from uuid import UUID

from celery import shared_task
from django.conf import settings

from .services import propose_outcome_recommendation


def _json_payload(value) -> dict:
    def encode(item):
        if isinstance(item, UUID):
            return str(item)
        return item.value if hasattr(item, "value") else item

    return {key: encode(item) for key, item in asdict(value).items()}


@shared_task(name="growth.journeys.apply_canonical_qualification")
def apply_canonical_qualification_task(
    organization_id: str,
    decision_id: str,
    request_id: str = "",
) -> dict:
    """Run one short deterministic exact-six qualification application."""

    if not settings.GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED:
        return {
            "organization_id": organization_id,
            "decision_id": decision_id,
            "status": "DISABLED",
            "journey_created": False,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .canonical_qualification_coordinator import (
        coordinate_canonical_qualification_journey,
    )

    result = coordinate_canonical_qualification_journey(
        organization_id=UUID(organization_id),
        decision_id=UUID(decision_id),
        request_id=request_id,
    )
    return _json_payload(result)


@shared_task(name="growth.journeys.reconcile_canonical_qualifications")
def reconcile_canonical_qualifications_task(limit: int = 50) -> dict:
    """Repair lost post-commit dispatches with bounded durable backoff."""

    if not settings.GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED:
        return {
            "examined_decision_count": 0,
            "applied_count": 0,
            "already_applied_count": 0,
            "not_ready_count": 0,
            "blocked_count": 0,
            "journey_created_count": 0,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "customer_side_effect_count": 0,
        }
    from .canonical_qualification_coordinator import (
        reconcile_canonical_qualification_journeys,
    )

    return _json_payload(reconcile_canonical_qualification_journeys(limit=limit))


@shared_task(name="growth.journeys.propose_outcome_recommendation")
def propose_outcome_recommendation_task(
    organization_id: str,
    journey_id: str,
    request_id: str = "",
) -> dict:
    """Draft an outcome recommendation from one Journey's real result.

    Idempotent by (journey, input_hash): re-runs after a crash return the
    already-persisted draft instead of creating a duplicate.
    """
    result = propose_outcome_recommendation(
        organization_id=UUID(organization_id),
        journey_id=UUID(journey_id),
        request_id=request_id,
    )
    return {
        "recommendation_id": str(result.recommendation_id),
        "journey_id": str(result.journey_id),
        "action": result.action,
        "status": result.status,
        "handoff_id": str(result.handoff_id) if result.handoff_id else None,
    }
