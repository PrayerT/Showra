"""Project applied Catalog facts into the durable company-team event inbox."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import transaction

from teams.models import CompanyGrowthTeam, ExecutionMode, TeamStatus

from .models import (
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamEvent,
    TeamEventStatus,
    TeamRuntimeBinding,
)

CATALOG_TEAM_EVENT_SOURCE = "SHOWRA_CATALOG"
CATALOG_TEAM_EVENT_SUBJECT = "CATALOG_PRODUCT"


class CatalogTeamEventError(ValueError):
    """Raised when an existing event ID is replayed across a different fence."""


@dataclass(frozen=True, slots=True)
class CatalogTeamEventProjection:
    event_id: UUID | None
    created: bool
    reason_code: str


def _same_event(
    event: TeamEvent,
    *,
    team_id: UUID,
    source_event_id: str,
    event_type: str,
    product_id: UUID,
    payload_ref: str,
) -> bool:
    return (
        event.team_id == team_id
        and event.source_system == CATALOG_TEAM_EVENT_SOURCE
        and event.source_event_id == source_event_id
        and event.event_type == event_type
        and event.subject_type == CATALOG_TEAM_EVENT_SUBJECT
        and event.subject_id == product_id
        and event.payload_ref == payload_ref
        and event.target_runtime_binding_id is None
        and event.target_generation is None
    )


@transaction.atomic
def record_applied_catalog_team_event(
    *,
    organization_id: UUID,
    source_event_id: UUID,
    event_type: str,
    product_id: UUID,
    payload_ref: str,
    occurred_at: datetime,
) -> CatalogTeamEventProjection:
    """Create one team-scoped wake stimulus for one applied Catalog event.

    Catalog remains the product-fact owner.  This record only says that the
    active company team must reconsider its pinned work.  It deliberately has
    no target binding/generation so a safe future activation in the same mode
    may consume it; the eventual dispatcher still resolves the current
    binding and sends by stable Workflow ID.
    """

    source_key = str(source_event_id)
    existing = (
        TeamEvent.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            source_system=CATALOG_TEAM_EVENT_SOURCE,
            source_event_id=source_key,
        )
        .first()
    )
    if existing is not None:
        if not _same_event(
            existing,
            team_id=existing.team_id,
            source_event_id=source_key,
            event_type=event_type,
            product_id=product_id,
            payload_ref=payload_ref,
        ):
            raise CatalogTeamEventError("CATALOG_TEAM_EVENT_ID_REUSED_WITH_DIFFERENT_SCOPE")
        return CatalogTeamEventProjection(
            event_id=existing.id,
            created=False,
            reason_code="CATALOG_TEAM_EVENT_IDEMPOTENT_REPLAY",
        )

    team = (
        CompanyGrowthTeam.objects.select_for_update()
        .filter(organization_id=organization_id)
        .exclude(status=TeamStatus.RETIRED)
        .first()
    )
    if team is None or team.active_runtime_binding_id is None:
        return CatalogTeamEventProjection(
            event_id=None,
            created=False,
            reason_code="CATALOG_TEAM_EVENT_NO_ACTIVE_RUNTIME",
        )
    binding = TeamRuntimeBinding.objects.select_for_update().get(id=team.active_runtime_binding_id)
    if (
        binding.organization_id != organization_id
        or binding.team_id != team.id
        or binding.execution_mode not in {ExecutionMode.DRY_RUN, ExecutionMode.SANDBOX}
        or not binding.simulation
        or binding.scenario_id is None
        or binding.desired_state == RuntimeDesiredState.STOPPED
        or binding.observed_state
        not in {
            RuntimeObservedState.STARTING,
            RuntimeObservedState.RUNNING,
            RuntimeObservedState.DRAINING,
            RuntimeObservedState.PAUSED,
            RuntimeObservedState.DEGRADED,
        }
    ):
        return CatalogTeamEventProjection(
            event_id=None,
            created=False,
            reason_code="CATALOG_TEAM_EVENT_RUNTIME_NOT_WAKEABLE",
        )

    event = TeamEvent(
        organization_id=organization_id,
        execution_mode=binding.execution_mode,
        correlation_id=binding.correlation_id,
        simulation=binding.simulation,
        scenario_id=binding.scenario_id,
        team=team,
        source_system=CATALOG_TEAM_EVENT_SOURCE,
        source_event_id=source_key,
        event_type=event_type,
        subject_type=CATALOG_TEAM_EVENT_SUBJECT,
        subject_id=product_id,
        payload_ref=payload_ref,
        # Catalog facts are team-scoped stimuli.  Control-plane events remain
        # generation-targeted; this one is resolved against the active binding
        # only when dispatched.
        target_runtime_binding=None,
        target_generation=None,
        occurred_at=occurred_at,
        status=TeamEventStatus.ACCEPTED,
    )
    event.full_clean()
    event.save()
    return CatalogTeamEventProjection(
        event_id=event.id,
        created=True,
        reason_code="CATALOG_TEAM_EVENT_ACCEPTED",
    )
