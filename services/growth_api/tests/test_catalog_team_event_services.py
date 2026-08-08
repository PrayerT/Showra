from __future__ import annotations

from uuid import uuid4

import pytest
from django.utils import timezone

from team_runtime.catalog_event_services import (
    CatalogTeamEventError,
    record_applied_catalog_team_event,
)
from team_runtime.models import TeamEvent, TeamEventStatus
from tests.test_program_campaign_services import _promoted_program

pytestmark = pytest.mark.django_db


def test_applied_catalog_event_becomes_one_team_scoped_wake_and_replays() -> None:
    graph, providers, program = _promoted_program("catalog-team-event-wake")
    source_event_id = uuid4()
    product_id = program.product_snapshot.catalog_product_id
    command = {
        "organization_id": graph["organization"].id,
        "source_event_id": source_event_id,
        "event_type": "PRODUCT_CERTIFICATION_CHANGED",
        "product_id": product_id,
        "payload_ref": f"catalog-event-receipt:{uuid4()}",
        "occurred_at": timezone.now(),
    }

    first = record_applied_catalog_team_event(**command)
    replay = record_applied_catalog_team_event(**command)

    assert first.created is True
    assert replay.created is False
    assert replay.event_id == first.event_id
    event = TeamEvent.objects.get(id=first.event_id)
    assert event.status == TeamEventStatus.ACCEPTED
    assert event.organization_id == program.organization_id
    assert event.team_id == program.team_id
    assert event.execution_mode == program.execution_mode
    assert event.scenario_id == program.scenario_id
    assert event.source_event_id == str(source_event_id)
    assert event.event_type == "PRODUCT_CERTIFICATION_CHANGED"
    assert event.subject_type == "CATALOG_PRODUCT"
    assert event.subject_id == product_id
    assert event.target_runtime_binding_id is None
    assert event.target_generation is None
    assert TeamEvent.objects.filter(organization=graph["organization"]).count() == 1
    assert providers.external_side_effect_count == 0


def test_catalog_event_id_cannot_be_reused_for_a_different_fact() -> None:
    graph, providers, program = _promoted_program("catalog-team-event-conflict")
    source_event_id = uuid4()
    command = {
        "organization_id": graph["organization"].id,
        "source_event_id": source_event_id,
        "event_type": "PRODUCT_UPDATED",
        "product_id": program.product_snapshot.catalog_product_id,
        "payload_ref": f"catalog-event-receipt:{uuid4()}",
        "occurred_at": timezone.now(),
    }
    record_applied_catalog_team_event(**command)

    with pytest.raises(
        CatalogTeamEventError,
        match="CATALOG_TEAM_EVENT_ID_REUSED_WITH_DIFFERENT_SCOPE",
    ):
        record_applied_catalog_team_event(**{**command, "event_type": "PRODUCT_ARCHIVED"})

    assert TeamEvent.objects.filter(organization=graph["organization"]).count() == 1
    assert providers.external_side_effect_count == 0
