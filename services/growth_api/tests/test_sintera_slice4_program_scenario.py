from __future__ import annotations

from datetime import timedelta

import pytest

from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from journeys.models import (
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
)
from journeys.slice4_program_scenario import (
    SINTERA_SLICE4_PROGRAM_SCENARIO_ID,
    SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS,
    SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS,
    apply_events_and_followup_sintera_slice4_program,
    build_sintera_slice4_program_provider_bundle,
    discover_and_screen_sintera_slice4_program,
    prepare_and_deliver_sintera_slice4_program,
    schedule_sintera_slice4_program_followups,
)
from portfolio.contracts import canonical_sha256
from providers.program_fixture_contract import (
    PROGRAM_ACCOUNT_BATCH_HASH_V1,
    program_account_batch_document,
)
from tests.test_program_campaign_services import _command, _promoted_program

pytestmark = pytest.mark.django_db


def test_program_provider_fixture_is_the_frozen_009_016_batch_after_graduation() -> None:
    providers = build_sintera_slice4_program_provider_bundle()
    fixture = providers.fixture
    account_document = {
        "schema_version": "showra.growth.sintera-account-batch.v1",
        "provider_scenario_ref": fixture.scenario_id,
        "seed": fixture.seed,
        "accounts": [item.model_dump(mode="json") for item in fixture.accounts],
    }

    assert fixture.scenario_id == SINTERA_SLICE4_PROGRAM_SCENARIO_ID
    assert account_document == program_account_batch_document()
    assert canonical_sha256(account_document) == PROGRAM_ACCOUNT_BATCH_HASH_V1
    assert tuple(item.account.account_key for item in fixture.accounts) == tuple(
        f"sim-account-{index:03d}" for index in range(9, 17)
    )
    assert {event.account_key for event in fixture.events}.issubset(
        set(SINTERA_SLICE4_PROGRAM_SEND_ACCOUNT_KEYS)
    )
    assert all(
        event.business_offset_seconds > SINTERA_SLICE4_PROGRAM_START_OFFSET_SECONDS + 60
        and event.occurred_at == fixture.origin + timedelta(seconds=event.business_offset_seconds)
        for event in fixture.events
    )
    assert providers.external_side_effect_count == 0
    assert providers.registry.snapshot().sealed is True
    assert providers.registry.live_send_enabled is False


def test_program_campaign_runs_new_accounts_on_post_graduation_business_time() -> None:
    graph, source_providers, program = _promoted_program("slice4-program-second-batch")
    created = create_dry_run_growth_program_campaign(**_command(graph, program))
    providers = build_sintera_slice4_program_provider_bundle()

    discovery = discover_and_screen_sintera_slice4_program(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )
    delivery = prepare_and_deliver_sintera_slice4_program(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )
    schedules = schedule_sintera_slice4_program_followups(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )
    engagement = apply_events_and_followup_sintera_slice4_program(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )

    assert (
        discovery.journey_count,
        discovery.eligible_count,
        discovery.excluded_count,
        discovery.review_count,
    ) == (8, 6, 1, 1)
    assert delivery.delivered_count == 6
    assert schedules.scheduled_count == 6
    assert engagement.followup_delivery_count == 1
    assert engagement.sales_handoff_count == 2
    assert engagement.suppression_count == 1
    assert len(engagement.engagement_event_ids) == 6
    assert providers.external_side_effect_count == 0
    assert source_providers.external_side_effect_count == 0

    journeys = ProspectJourney.objects.filter(campaign_id=created.campaign_id)
    assert set(journeys.values_list("normalized_account_key", flat=True)) == {
        f"sim-account-{index:03d}" for index in range(9, 17)
    }
    attempts = DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id)
    assert attempts.filter(status=DeliveryAttemptStatus.DELIVERED).count() == 7
    assert all(
        attempt.completed_at is not None and attempt.completed_at >= program.started_at
        for attempt in attempts
    )
    assert not attempts.filter(
        journey__normalized_account_key__in=["sim-account-001", "sim-account-004"]
    ).exists()

    # Every preparation receipt for the Program batch is expressed on the
    # post-graduation Scenario timeline; host wall-clock time is not authority.
    assert not ChannelEndpoint.objects.filter(
        journey__campaign_id=created.campaign_id,
        validated_at__lt=program.started_at,
    ).exists()
    assert not PersonalizedPageVersion.objects.filter(
        campaign_id=created.campaign_id,
        ready_at__lt=program.started_at,
    ).exists()
    assert not MessageVersion.objects.filter(
        journey__campaign_id=created.campaign_id,
        audited_at__lt=program.started_at,
    ).exists()
    assert not PolicyDecisionRecord.objects.filter(
        journey__campaign_id=created.campaign_id,
        valid_until__lte=program.started_at,
    ).exists()

    # Model a post-domain/pre-Activity-receipt retry.  The exact same logical
    # fences and provider receipts must be reconstructed without another send.
    before_attempt_ids = set(attempts.values_list("id", flat=True))
    replay_delivery = prepare_and_deliver_sintera_slice4_program(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )
    replay_schedules = schedule_sintera_slice4_program_followups(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )
    replay_engagement = apply_events_and_followup_sintera_slice4_program(
        organization_id=graph["organization"].id,
        campaign_id=created.campaign_id,
        providers=providers,
    )

    assert replay_delivery == delivery
    assert replay_schedules == schedules
    assert replay_engagement == engagement
    assert (
        set(
            DeliveryAttempt.objects.filter(journey__campaign_id=created.campaign_id).values_list(
                "id", flat=True
            )
        )
        == before_attempt_ids
    )
    assert providers.external_side_effect_count == 0
