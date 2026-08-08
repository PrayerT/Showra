"""Short, reconstructable Celery tasks for the Journey domain.

Only rebuildable short jobs belong here (ADR-0004): outcome recommendation
drafts are derived from durable rows and are idempotent by input hash, so a
dropped execution simply re-runs.  Long-lived Timers, Signals and Agent runs
stay in Temporal.
"""

from __future__ import annotations

from uuid import UUID

from celery import shared_task

from .services import propose_outcome_recommendation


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
