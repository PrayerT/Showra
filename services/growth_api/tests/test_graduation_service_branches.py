from __future__ import annotations

from datetime import timedelta

import pytest

from experiments.clock_services import record_evaluation_deadline_clock_checkpoint
from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import graduate_dry_run_experiment
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GrowthProgram,
    MarketExperimentStatus,
)
from journeys.engagement_services import ingest_provider_event
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
)
from journeys.slice3_scenario import (
    SINTERA_SLICE3_SCENARIO_ID,
    SINTERA_SLICE3_SEND_ACCOUNT_KEYS,
    _approved_claim_refs,
    _prepare_and_deliver_initial,
    _schedule_once,
    discover_and_screen_sintera_slice3,
    prepare_and_deliver_sintera_slice3,
    run_sintera_slice3_scenario,
    schedule_sintera_slice3_followups,
)
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.contracts import (
    ExecutionMode,
    ProviderEvent,
    ProviderEventType,
    canonical_sha256,
)
from providers.simulation import (
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
)
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db


def _campaign_and_experiment(campaign_id):
    campaign = AutopilotCampaign.objects.select_related("experiment").get(id=campaign_id)
    assert campaign.experiment_id is not None
    return campaign, campaign.experiment


def _ingest_branch_event(
    *,
    organization_id,
    journey: ProspectJourney,
    providers,
    event_id: str,
    event_type: ProviderEventType,
    occurred_at,
) -> None:
    ordinal = journey.normalized_account_key.removeprefix("sim-account-")
    journey_ref = f"sim-journey-{ordinal}"
    values = {
        "event_id": event_id,
        "sequence": 100,
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": SINTERA_SLICE3_SCENARIO_ID,
        "account_key": journey.normalized_account_key,
        "journey_ref": journey_ref,
        "event_type": event_type,
        "business_offset_seconds": int((occurred_at - providers.fixture.origin).total_seconds()),
        "occurred_at": occurred_at,
        "payload": {
            "fixture": "graduation-branch-v1",
            "event_type": event_type.value,
        },
        "simulation": True,
    }
    event = ProviderEvent(**values, content_hash=canonical_sha256(values))
    provider_binding_version = (
        f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}:{organization_id}"
    )
    result = ingest_provider_event(
        organization_id=organization_id,
        journey_id=journey.id,
        provider_binding_version=provider_binding_version,
        event=event,
        expected_provider_journey_ref=journey_ref,
        expected_provider_scenario_ref=SINTERA_SLICE3_SCENARIO_ID,
        payload_ref=f"simulation://events/{event_id}",
        channel_scope="*",
        received_at=occurred_at,
        request_id=f"graduation-branch:{event_id}",
    )
    assert result.created is True


def _graduation_review_handoffs(experiment):
    return Handoff.objects.filter(
        organization_id=experiment.organization_id,
        subject_type="MARKET_EXPERIMENT",
        subject_id=experiment.id,
        handoff_type=HandoffType.GRADUATION_REVIEW,
    )


def test_complaint_on_complete_persisted_journey_stops_experiment() -> None:
    graph, campaign_id, providers = _subject("graduation-branch-stop")
    scenario_result = run_sintera_slice3_scenario(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    assert scenario_result.accepted is True
    assert scenario_result.external_side_effect_count == 0

    campaign, experiment = _campaign_and_experiment(campaign_id)
    journey = ProspectJourney.objects.get(
        campaign=campaign,
        normalized_account_key="sim-account-001",
    )
    existing_handoff_count = Handoff.objects.filter(journey__campaign=campaign).count()
    complaint_at = providers.fixture.origin + timedelta(hours=73)
    _ingest_branch_event(
        organization_id=graph["organization"].id,
        journey=journey,
        providers=providers,
        event_id="graduation-stop-complaint",
        event_type=ProviderEventType.COMPLAINT_RECEIVED,
        occurred_at=complaint_at,
    )

    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:branch-stop:v1",
        evaluation_at=complaint_at,
    )

    experiment.refresh_from_db()
    campaign.refresh_from_db()
    hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)

    assert result.decision is GraduationDecisionKind.STOP
    assert "COMPLAINT_RECORDED" in result.reason_codes
    assert result.growth_program_id is None
    assert result.review_handoff_id is None
    assert result.successor_hypothesis_id is None
    assert decision.decision == GraduationDecisionKind.STOP
    assert decision.risk_metrics["complaint_count"] == 1
    assert experiment.status == MarketExperimentStatus.STOPPED
    assert hypothesis.status == ProductMarketHypothesisStatus.INVALIDATED
    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert campaign.completed_at == complaint_at
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert not _graduation_review_handoffs(experiment).exists()
    assert Handoff.objects.filter(journey__campaign=campaign).count() == existing_handoff_count
    assert (
        EngagementEvent.objects.filter(
            journey=journey,
            event_type=EngagementEventType.COMPLAINT_RECEIVED,
        ).count()
        == 1
    )
    assert (
        SuppressionEntry.objects.filter(
            organization_id=experiment.organization_id,
            normalized_account_key=journey.normalized_account_key,
            status="ACTIVE",
        ).count()
        == 1
    )
    assert providers.external_side_effect_count == 0


def test_two_deeply_engaged_delivered_accounts_iterate_without_outcome() -> None:
    graph, campaign_id, providers = _subject("graduation-branch-iterate")
    stage_inputs = {
        "organization_id": graph["organization"].id,
        "campaign_id": campaign_id,
        "providers": providers,
    }
    discovery = discover_and_screen_sintera_slice3(**stage_inputs)
    delivery = prepare_and_deliver_sintera_slice3(**stage_inputs)
    scheduling = schedule_sintera_slice3_followups(**stage_inputs)
    assert (discovery.eligible_count, delivery.delivered_count, scheduling.scheduled_count) == (
        6,
        6,
        6,
    )

    campaign, experiment = _campaign_and_experiment(campaign_id)
    journeys = {
        item.normalized_account_key: item
        for item in ProspectJourney.objects.filter(campaign=campaign)
    }
    for index, (account_key, event_type) in enumerate(
        (
            ("sim-account-001", ProviderEventType.SPEC_VIEWED),
            ("sim-account-002", ProviderEventType.EVIDENCE_VIEWED),
        ),
        start=1,
    ):
        _ingest_branch_event(
            organization_id=graph["organization"].id,
            journey=journeys[account_key],
            providers=providers,
            event_id=f"graduation-iterate-deep-{index}",
            event_type=event_type,
            occurred_at=providers.fixture.origin + timedelta(hours=index),
        )

    evaluation_at = providers.fixture.origin + timedelta(hours=2)
    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:branch-iterate:v1",
        evaluation_at=evaluation_at,
    )

    experiment.refresh_from_db()
    campaign.refresh_from_db()
    source_hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)
    assert result.decision is GraduationDecisionKind.ITERATE
    assert result.reason_codes == ("MULTI_ACCOUNT_DEEP_ENGAGEMENT_WITHOUT_QUALIFIED_OUTCOME",)
    assert result.growth_program_id is None
    assert result.review_handoff_id is None
    assert result.successor_hypothesis_id is None

    assert decision.decision == GraduationDecisionKind.ITERATE
    assert decision.evidence_summary["distinct_delivered_account_count"] == 6
    assert decision.evidence_summary["deep_engagement_account_count"] == 2
    assert decision.evidence_summary["qualified_business_outcome_count"] == 0
    assert decision.business_outcomes == []
    assert experiment.status == MarketExperimentStatus.ITERATING
    assert source_hypothesis.status == ProductMarketHypothesisStatus.INCONCLUSIVE
    assert not ProductMarketHypothesis.objects.filter(supersedes=source_hypothesis).exists()
    source_backlog = source_hypothesis.backlog_item
    assert source_backlog.priority_reason_codes == ["GRADUATION_ITERATION_REQUESTED"]
    assert source_backlog.blocked_reason_codes == list(result.reason_codes)
    assert source_backlog.next_review_at == evaluation_at
    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert campaign.completed_at == evaluation_at
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert not _graduation_review_handoffs(experiment).exists()
    assert not Handoff.objects.filter(
        journey__campaign=campaign,
        handoff_type__in=[
            HandoffType.REPLY,
            HandoffType.INQUIRY,
            HandoffType.SAMPLE_REQUEST,
            HandoffType.SALES_OPPORTUNITY,
        ],
    ).exists()
    assert (
        FollowupSchedule.objects.filter(
            journey__campaign=campaign,
            status=FollowupStatus.CANCELLED,
            stop_reason="EXPERIMENT_EVALUATION_FROZEN",
        ).count()
        == 6
    )
    assert providers.external_side_effect_count == 0


def test_evaluation_deadline_with_four_persisted_deliveries_is_inconclusive() -> None:
    graph, campaign_id, providers = _subject("graduation-branch-inconclusive")
    discover_and_screen_sintera_slice3(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    campaign, experiment = _campaign_and_experiment(campaign_id)
    claim_refs = _approved_claim_refs(campaign)
    journeys = list(
        ProspectJourney.objects.filter(
            campaign=campaign,
            normalized_account_key__in=SINTERA_SLICE3_SEND_ACCOUNT_KEYS[:4],
        ).order_by("normalized_account_key")
    )
    assert len(journeys) == 4
    for journey in journeys:
        _prepare_and_deliver_initial(
            campaign=campaign,
            journey=journey,
            providers=providers,
            claim_refs=claim_refs,
        )
        _schedule_once(
            campaign=campaign,
            journey=journey,
            due_at=providers.fixture.origin + timedelta(hours=72),
        )

    assert (
        DeliveryAttempt.objects.filter(
            journey__campaign=campaign,
            status=DeliveryAttemptStatus.DELIVERED,
        ).count()
        == 4
    )
    evaluation_at = experiment.evaluation_due_at
    record_evaluation_deadline_clock_checkpoint(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
    )
    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:branch-inconclusive:v1",
        evaluation_at=evaluation_at,
    )

    experiment.refresh_from_db()
    campaign.refresh_from_db()
    hypothesis = ProductMarketHypothesis.objects.get(id=experiment.hypothesis_id)
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)

    assert result.decision is GraduationDecisionKind.INCONCLUSIVE
    assert result.reason_codes == ("MINIMUM_DELIVERED_SAMPLE_NOT_MET",)
    assert result.growth_program_id is None
    assert result.review_handoff_id is None
    assert result.successor_hypothesis_id is None
    assert decision.decision == GraduationDecisionKind.INCONCLUSIVE
    assert decision.evidence_summary["distinct_delivered_account_count"] == 4
    assert decision.evidence_summary["qualified_business_outcome_count"] == 0
    assert decision.evidence_summary["deep_engagement_account_count"] == 0
    assert experiment.status == MarketExperimentStatus.INCONCLUSIVE
    assert experiment.completed_at == evaluation_at
    assert hypothesis.status == ProductMarketHypothesisStatus.INCONCLUSIVE
    assert campaign.status == AutopilotCampaignStatus.COMPLETED
    assert campaign.completed_at == evaluation_at
    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()
    assert not _graduation_review_handoffs(experiment).exists()
    assert (
        FollowupSchedule.objects.filter(
            journey__campaign=campaign,
            status=FollowupStatus.CANCELLED,
            stop_reason="EXPERIMENT_EVALUATION_FROZEN",
        ).count()
        == 4
    )
    assert providers.external_side_effect_count == 0
