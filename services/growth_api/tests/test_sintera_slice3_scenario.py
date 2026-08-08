from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from experiments.services import create_dry_run_experiment_campaign
from journeys.models import (
    AutomationStopLatch,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffType,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    SuppressionEntry,
)
from journeys.slice3_scenario import (
    SINTERA_SLICE3_SCENARIO_ID,
    Slice3ScenarioError,
    apply_events_and_followup_sintera_slice3,
    build_sintera_slice3_provider_bundle,
    discover_and_screen_sintera_slice3,
    prepare_and_deliver_sintera_slice3,
    run_sintera_slice3_scenario,
    schedule_sintera_slice3_followups,
)
from providers.contracts import ProviderKind
from tests.test_experiment_services import _prepared_graph

pytestmark = pytest.mark.django_db


def _subject(slug: str):
    providers = build_sintera_slice3_provider_bundle()
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    mandate.max_followups = 1
    mandate.allowed_claim_policy = {"approved_claims_only": True}
    mandate.effective_from = providers.fixture.origin - timedelta(days=1)
    mandate.save(
        update_fields=[
            "max_followups",
            "allowed_claim_policy",
            "effective_from",
            "updated_at",
        ]
    )
    created = create_dry_run_experiment_campaign(
        organization_id=graph["organization"].id,
        team_id=graph["team"].id,
        runtime_binding_id=binding.id,
        mandate_id=mandate.id,
        hypothesis_id=hypothesis.id,
        operation_key="slice3-sintera-experiment:v1",
        experiment_budget=Decimal("80.00"),
        target_sample_size=10,
        daily_delivery_limit=10,
        success_criteria={"minimum_deliveries": 6, "qualified_outcomes": 1},
        stop_conditions={"complaints": 1, "claim_violations": 1},
        evaluation_due_at=graph["evaluation_due_at"],
        execution_plan={
            "provider_profile": "OFFLINE_REPLAY",
            "channel": "CORPORATE_EMAIL",
        },
        target_count=10,
        campaign_budget_cap=Decimal("80.00"),
    )
    return graph, created.campaign_id, providers


def test_frozen_sintera_slice3_runs_all_available_application_services_idempotently() -> None:
    graph, campaign_id, providers = _subject("sintera-slice3-application-runner")

    first = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    replay = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )

    assert first == replay
    assert first.accepted is True
    assert first.blocker_code == ""
    assert first.journey_count == 8
    assert first.initial_delivery_count == 6
    assert first.followup_delivery_count == 1
    assert first.sales_handoff_count == 2
    assert first.suppression_count == 1
    assert first.provider_receipt_count == 7
    assert first.external_side_effect_count == 0
    assert len(first.engagement_event_ids) == 6
    assert dict(first.branch_statuses) == {
        "sim-account-001": JourneyStatus.SENT,
        "sim-account-002": JourneyStatus.HANDOFF,
        "sim-account-003": JourneyStatus.ENGAGED,
        "sim-account-004": JourneyStatus.DO_NOT_CONTACT,
        "sim-account-005": JourneyStatus.ENGAGED,
        "sim-account-006": JourneyStatus.HANDOFF,
        "sim-account-007": JourneyStatus.EXCLUDED,
        "sim-account-008": JourneyStatus.REVIEW,
    }
    assert dict(first.followup_decisions) == {
        "sim-account-001": "SEND_FOLLOWUP",
        "sim-account-002": "CANCEL",
        "sim-account-003": "WAIT",
        "sim-account-004": "CANCEL",
        "sim-account-005": "WAIT",
        "sim-account-006": "CANCEL",
    }

    journeys = {
        item.normalized_account_key: item
        for item in ProspectJourney.objects.filter(campaign_id=campaign_id)
    }
    schedules = {
        account: FollowupSchedule.objects.get(journey=journey)
        for account, journey in journeys.items()
        if account <= "sim-account-006"
    }
    assert schedules["sim-account-001"].status == FollowupStatus.EXECUTED
    assert schedules["sim-account-003"].status == FollowupStatus.DUE
    assert schedules["sim-account-005"].status == FollowupStatus.DUE
    assert all(
        schedules[account].status == FollowupStatus.CANCELLED
        for account in ("sim-account-002", "sim-account-004", "sim-account-006")
    )
    assert schedules["sim-account-001"].completed_followups == 1
    assert all(
        schedules[account].completed_followups == 0
        for account in (
            "sim-account-002",
            "sim-account-003",
            "sim-account-004",
            "sim-account-005",
            "sim-account-006",
        )
    )
    assert (
        AutomationStopLatch.objects.filter(
            journey__campaign_id=campaign_id,
        ).count()
        == 3
    )
    assert (
        Handoff.objects.filter(
            journey__campaign_id=campaign_id,
            handoff_type__in=[
                HandoffType.INQUIRY,
                HandoffType.SAMPLE_REQUEST,
            ],
        ).count()
        == 2
    )
    assert (
        SuppressionEntry.objects.filter(
            organization=graph["organization"],
            scenario_id=graph["scenario"].id,
        ).count()
        == 1
    )

    assert ProspectJourney.objects.filter(campaign_id=campaign_id).count() == 8
    assert PersonalizedPageVersion.objects.filter(journey__campaign_id=campaign_id).count() == 6
    assert MessageVersion.objects.filter(journey__campaign_id=campaign_id).count() == 7
    assert PolicyDecisionRecord.objects.filter(journey__campaign_id=campaign_id).count() == 7
    assert DeliveryAttempt.objects.filter(journey__campaign_id=campaign_id).count() == 7
    assert EngagementEvent.objects.filter(journey__campaign_id=campaign_id).count() == 6
    assert FollowupSchedule.objects.filter(journey__campaign_id=campaign_id).count() == 6
    assert (
        DeliveryAttempt.objects.filter(
            journey__campaign_id=campaign_id,
            status=DeliveryAttemptStatus.DELIVERED,
        ).count()
        == 7
    )
    assert first.followup_delivery_attempt_id is not None
    assert (
        DeliveryAttempt.objects.get(id=first.followup_delivery_attempt_id).journey_id
        == journeys["sim-account-001"].id
    )
    assert len(providers.channel.delivery_ledger()) == 7
    assert providers.page.external_side_effect_count == 0
    assert providers.channel.external_side_effect_count == 0

    snapshot = providers.registry.snapshot()
    assert snapshot.sealed is True
    assert {item.provider_kind for item in snapshot.registrations} == {
        ProviderKind.SEARCH,
        ProviderKind.SHOWRA_PAGE,
        ProviderKind.CHANNEL,
        ProviderKind.EVENT,
    }


def test_public_sintera_slice3_stages_are_independently_idempotent() -> None:
    graph, campaign_id, providers = _subject("sintera-slice3-public-stages")
    inputs = {
        "organization_id": graph["organization"].id,
        "campaign_id": campaign_id,
        "providers": providers,
    }

    discovery = discover_and_screen_sintera_slice3(**inputs)
    assert discover_and_screen_sintera_slice3(**inputs) == discovery
    assert (
        discovery.journey_count,
        discovery.eligible_count,
        discovery.excluded_count,
        discovery.review_count,
    ) == (8, 6, 1, 1)

    delivery = prepare_and_deliver_sintera_slice3(**inputs)
    assert prepare_and_deliver_sintera_slice3(**inputs) == delivery
    assert delivery.delivered_count == 6

    scheduling = schedule_sintera_slice3_followups(**inputs)
    assert schedule_sintera_slice3_followups(**inputs) == scheduling
    assert scheduling.scheduled_count == 6

    engagement = apply_events_and_followup_sintera_slice3(**inputs)
    assert apply_events_and_followup_sintera_slice3(**inputs) == engagement
    assert engagement.followup_delivery_count == 1
    assert engagement.sales_handoff_count == 2
    assert engagement.suppression_count == 1
    assert len(providers.channel.delivery_ledger()) == 7
    assert providers.external_side_effect_count == 0


def test_runner_fails_before_discovery_when_followup_is_not_authorized() -> None:
    graph, campaign_id, providers = _subject("sintera-slice3-followup-guard")
    mandate = graph["team_run"].mandate
    mandate.max_followups = 0
    mandate.save(update_fields=["max_followups", "updated_at"])

    with pytest.raises(Slice3ScenarioError, match="SLICE3_FOLLOWUP_NOT_AUTHORIZED"):
        run_sintera_slice3_scenario(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
            providers=providers,
        )

    assert not ProspectJourney.objects.filter(campaign_id=campaign_id).exists()
    assert providers.fixture.scenario_id == SINTERA_SLICE3_SCENARIO_ID
    assert providers.external_side_effect_count == 0
