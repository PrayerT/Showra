"""Staging operation for the downstream-target deterministic-evaluation lane.

The upstream discovery chain calls ``stage_downstream_target_dispatch_v1`` to
freeze a stable Workflow ID and durably stage the run input before Temporal
owns the deterministic evaluate Activity.  This module performs no network or
model I/O.
"""

from __future__ import annotations

from datetime import datetime

from market_research.downstream_target_dispatch_services import (
    stage_downstream_target_dispatch,
)
from market_research.models import DownstreamTargetDispatchIntent

from .downstream_target_contracts import DownstreamTargetRunInputV1
from .downstream_target_dispatcher import downstream_target_workflow_id


def stage_downstream_target_dispatch_v1(
    run_input: DownstreamTargetRunInputV1,
) -> DownstreamTargetDispatchIntent:
    """Stage one frozen downstream-target evaluation intent.

    The Workflow ID is derived deterministically from the candidate scope, so
    re-staging the same candidate is idempotent and a differing payload is a
    conflict rather than a silent overwrite.
    """
    return stage_downstream_target_dispatch(
        organization_id=run_input.organization_id,
        candidate_observation_id=run_input.candidate_observation_id,
        workflow_id=downstream_target_workflow_id(run_input),
        run_input=run_input.model_dump(mode="json"),
        produced_at=run_input.produced_at,
    )


def load_downstream_target_run_input_v1(document: dict) -> DownstreamTargetRunInputV1:
    """Reconstruct a frozen run input from its outbox JSON document.

    ``StrictProviderDTO`` refuses ISO-8601 strings for its AwareDatetime field,
    so the single datetime field is round-tripped back to an aware datetime
    before validation.
    """
    prepared = dict(document)
    produced_at = prepared.get("produced_at")
    if isinstance(produced_at, str):
        prepared["produced_at"] = datetime.fromisoformat(produced_at)
    return DownstreamTargetRunInputV1.model_validate(prepared)


def dispatch_downstream_target_v1(
    *,
    organization_id: str,
    candidate_observation_id: str,
    platform: str,
    company_name: str,
    profile_url: str,
    produced_at: datetime,
    enqueue=None,
) -> DownstreamTargetDispatchIntent:
    """Stage the outbox intent and enqueue the Celery dispatch task.

    The upstream discovery chain calls this once per candidate; the Workflow
    then fetches, matches, and evaluates it in Temporal.  This function performs
    no network or model I/O.  ``enqueue`` is injectable for tests and defaults
    to the Celery task's ``delay``.
    """
    run_input = DownstreamTargetRunInputV1(
        organization_id=organization_id,
        candidate_observation_id=candidate_observation_id,
        platform=platform,
        company_name=company_name,
        profile_url=profile_url,
        produced_at=produced_at,
    )
    intent = stage_downstream_target_dispatch_v1(run_input)
    if enqueue is None:
        from growth_runtime.tasks import dispatch_downstream_target_task

        enqueue = dispatch_downstream_target_task.delay
    enqueue(str(intent.id))
    return intent


__all__ = [
    "dispatch_downstream_target_v1",
    "load_downstream_target_run_input_v1",
    "stage_downstream_target_dispatch_v1",
]
