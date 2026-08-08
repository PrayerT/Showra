from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone

from experiments.models import AutopilotCampaign, AutopilotCampaignStatus
from journeys.engagement_services import (
    EngagementApplicationError,
    FollowupDecision,
    FollowupFinalizeOutcome,
    execute_due_followup_decision,
    finalize_followup_delivery,
    ingest_provider_event,
    schedule_initial_followup,
)
from journeys.models import (
    AutomationStopLatch,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    FollowupStatus,
    Handoff,
    HandoffType,
    JourneyStatus,
    ProspectJourney,
    StopReason,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from journeys.services import (
    create_prospect_journey_from_decision,
    transition_prospect_journey,
)
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    load_sintera_slice2_fixture,
)
from portfolio.sintera_fixture_variant import rebase_sintera_slice2_fixture
from providers.contracts import (
    PROVIDER_EVENT_SCHEMA_VERSION_V2,
    ExecutionMode,
    ProviderEvent,
    ProviderEventType,
    canonical_sha256,
)
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
    build_default_simulation_fixture,
)
from tests.test_journey_services import _account_and_decision, _campaign_graph

pytestmark = pytest.mark.django_db


def _sent_journey(slug: str, *, account_key: str) -> tuple[dict, ProspectJourney]:
    graph, hypothesis, campaign_id = _campaign_graph(slug)
    mandate = graph["team_run"].mandate
    mandate.max_followups = 1
    mandate.save(update_fields=["max_followups", "updated_at"])
    account, decision, evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key=account_key,
    )
    result = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    journey = ProspectJourney.objects.get(id=result.journey_id)
    for target in (
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
        JourneyStatus.SENT,
    ):
        journey = transition_prospect_journey(
            organization_id=graph["organization"].id,
            journey_id=journey.id,
            expected_version=journey.version,
            target_status=target,
            reason_code=f"TEST_{target}",
        )
    return graph, journey


def _provider_event(
    journey: ProspectJourney,
    *,
    event_id: str,
    event_type: ProviderEventType,
    occurred_at,
    account_key: str | None = None,
    journey_ref: str | None = None,
    scenario_ref: str | None = None,
    execution_mode: ExecutionMode = ExecutionMode.DRY_RUN,
) -> ProviderEvent:
    values = {
        "event_id": event_id,
        "sequence": 1,
        "execution_mode": execution_mode,
        "scenario_id": scenario_ref or str(journey.scenario_id),
        "account_key": account_key or journey.normalized_account_key,
        "journey_ref": journey_ref or str(journey.id),
        "event_type": event_type,
        "business_offset_seconds": 3600,
        "occurred_at": occurred_at,
        "payload": {"fixture": event_type.value},
        "simulation": True,
    }
    return ProviderEvent(**values, content_hash=canonical_sha256(values))


def _schedule(journey: ProspectJourney, *, base_time):
    return schedule_initial_followup(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        due_at=base_time + timedelta(hours=72),
        policy_version="followup-policy-v1",
    )


def _sibling_sent_journey(
    *, graph: dict, source: ProspectJourney, account_key: str
) -> ProspectJourney:
    source_campaign = source.campaign
    sibling = AutopilotCampaign.objects.create(
        organization_id=source_campaign.organization_id,
        execution_mode=source_campaign.execution_mode,
        correlation_id=source_campaign.correlation_id,
        simulation=source_campaign.simulation,
        scenario_id=source_campaign.scenario_id,
        team_id=source_campaign.team_id,
        mandate_id=source_campaign.mandate_id,
        mandate_version=source_campaign.mandate_version,
        hypothesis_id=source_campaign.hypothesis_id,
        experiment_id=source_campaign.experiment_id,
        growth_program_id=None,
        product_snapshot_id=source_campaign.product_snapshot_id,
        runtime_binding_id=source_campaign.runtime_binding_id,
        activation_epoch=source_campaign.activation_epoch,
        binding_generation=source_campaign.binding_generation,
        operation_key=f"{source_campaign.operation_key}:sibling",
        request_fingerprint=canonical_sha256(
            {
                "schema_version": "engagement-cross-campaign-test.v1",
                "source_campaign_id": str(source_campaign.id),
            }
        ),
        version=1,
        batch_ordinal=source_campaign.batch_ordinal + 1,
        execution_plan=source_campaign.execution_plan,
        target_count=source_campaign.target_count,
        budget_cap=source_campaign.budget_cap,
        status=AutopilotCampaignStatus.RUNNING,
        started_at=source_campaign.started_at,
    )
    account, decision, evidence = _account_and_decision(
        hypothesis=source_campaign.hypothesis,
        account_key=account_key,
    )
    created = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=sibling.id,
        account=account,
        decision=decision,
        evidence=evidence,
    )
    journey = ProspectJourney.objects.get(id=created.journey_id)
    for target in (
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
        JourneyStatus.SENT,
    ):
        journey = transition_prospect_journey(
            organization_id=graph["organization"].id,
            journey_id=journey.id,
            expected_version=journey.version,
            target_status=target,
            reason_code=f"TEST_SIBLING_{target}",
        )
    return journey


@pytest.mark.parametrize(
    ("provider_type", "expected_handoff", "expected_stop"),
    [
        (ProviderEventType.REPLY_RECEIVED, HandoffType.REPLY, StopReason.REPLY),
        (ProviderEventType.INQUIRY_SUBMITTED, HandoffType.INQUIRY, StopReason.INQUIRY),
        (
            ProviderEventType.SAMPLE_REQUESTED,
            HandoffType.SAMPLE_REQUEST,
            StopReason.SAMPLE_REQUEST,
        ),
    ],
)
def test_sales_event_latches_cancels_followup_and_creates_one_typed_handoff_on_replay(
    provider_type: ProviderEventType,
    expected_handoff: HandoffType,
    expected_stop: StopReason,
) -> None:
    suffix = provider_type.value.lower().replace("_", "-")
    graph, journey = _sent_journey(
        f"engagement-sales-{suffix}",
        account_key=f"sim-{suffix}",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)
    event = _provider_event(
        journey,
        event_id=f"event-{suffix}",
        event_type=provider_type,
        occurred_at=base_time + timedelta(hours=1),
    )

    first = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )
    replay = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )

    journey.refresh_from_db()
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    latch = AutomationStopLatch.objects.get(journey=journey)
    handoff = Handoff.objects.get(id=first.handoff_id)
    assert first.created is True
    assert replay.created is False
    assert replay.engagement_event_id == first.engagement_event_id
    assert journey.status == JourneyStatus.HANDOFF
    assert journey.latest_engagement_event_id == first.engagement_event_id
    assert latch.reason == expected_stop
    assert schedule.status == FollowupStatus.CANCELLED
    assert handoff.handoff_type == expected_handoff
    assert handoff.subject_id == journey.id
    assert EngagementEvent.objects.filter(journey=journey).count() == 1
    assert AutomationStopLatch.objects.filter(journey=journey).count() == 1
    assert Handoff.objects.filter(journey=journey).count() == 1

    blocked = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=schedule.id,
        decision_at=base_time + timedelta(hours=80),
    )
    assert blocked.decision == FollowupDecision.CANCEL
    assert blocked.completed_followups == 0


@pytest.mark.parametrize(
    ("provider_type", "expected_event_type", "expected_stop"),
    [
        (
            ProviderEventType.REJECTION_RECEIVED,
            EngagementEventType.REJECTED,
            StopReason.REJECTION,
        ),
        (
            ProviderEventType.UNSUBSCRIBE_RECEIVED,
            EngagementEventType.UNSUBSCRIBED,
            StopReason.UNSUBSCRIBE,
        ),
        (
            ProviderEventType.COMPLAINT_RECEIVED,
            EngagementEventType.COMPLAINT_RECEIVED,
            StopReason.COMPLAINT,
        ),
    ],
)
def test_rejection_unsubscribe_and_complaint_create_permanent_scenario_suppression(
    provider_type: ProviderEventType,
    expected_event_type: EngagementEventType,
    expected_stop: StopReason,
) -> None:
    suffix = provider_type.value.lower().replace("_", "-")
    graph, journey = _sent_journey(
        f"engagement-suppress-{suffix}",
        account_key=f"sim-{suffix}",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)
    event = _provider_event(
        journey,
        event_id=f"event-{suffix}",
        event_type=provider_type,
        occurred_at=base_time + timedelta(hours=2),
    )

    result = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )
    replay = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )

    journey.refresh_from_db()
    persisted_event = EngagementEvent.objects.get(id=result.engagement_event_id)
    latch = AutomationStopLatch.objects.get(journey=journey)
    suppression = SuppressionEntry.objects.get(id=result.suppression_id)
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    assert replay.created is False
    assert persisted_event.event_type == expected_event_type
    assert latch.reason == expected_stop
    assert journey.status == JourneyStatus.DO_NOT_CONTACT
    assert schedule.status == FollowupStatus.CANCELLED
    assert suppression.status == SuppressionStatus.ACTIVE
    assert suppression.permanence == SuppressionPermanence.PERMANENT
    assert suppression.normalized_account_key == journey.normalized_account_key
    assert suppression.scenario_id == journey.scenario_id
    assert (
        SuppressionEntry.objects.filter(
            organization=journey.organization,
            normalized_account_key=journey.normalized_account_key,
        ).count()
        == 1
    )


def test_unsubscribe_cancels_same_account_followups_across_campaigns() -> None:
    graph, original = _sent_journey(
        "engagement-cross-campaign-unsubscribe",
        account_key="sim-cross-campaign-unsubscribe",
    )
    sibling = _sibling_sent_journey(
        graph=graph,
        source=original,
        account_key=original.normalized_account_key,
    )
    base_time = original.scenario.clock_origin
    original_schedule = _schedule(original, base_time=base_time)
    sibling_schedule = _schedule(sibling, base_time=base_time)
    event = _provider_event(
        original,
        event_id="event-cross-campaign-unsubscribe",
        event_type=ProviderEventType.UNSUBSCRIBE_RECEIVED,
        occurred_at=base_time + timedelta(hours=2),
    )

    ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=original.id,
        provider_binding_version=(
            "simulation-event-v1@provider-contract-v1:cross-campaign-unsubscribe"
        ),
        event=event,
        received_at=event.occurred_at,
    )

    assert set(
        FollowupSchedule.objects.filter(
            id__in=[original_schedule.schedule_id, sibling_schedule.schedule_id]
        ).values_list("status", flat=True)
    ) == {FollowupStatus.CANCELLED}
    with pytest.raises(EngagementApplicationError, match="ACCOUNT_SUPPRESSED"):
        schedule_initial_followup(
            organization_id=sibling.organization_id,
            journey_id=sibling.id,
            due_at=base_time + timedelta(hours=96),
            policy_version="followup-policy-v1",
        )


def test_frozen_unsubscribe_received_fixture_maps_to_unsubscribed_model_enum() -> None:
    graph, journey = _sent_journey(
        "engagement-frozen-unsubscribe",
        account_key="sim-account-004",
    )
    frozen = next(
        item
        for item in build_default_simulation_fixture().events
        if item.event_type is ProviderEventType.UNSUBSCRIBE_RECEIVED
    )
    values = frozen.model_dump(mode="python", exclude={"content_hash"})
    values.update(
        {
            "scenario_id": str(journey.scenario_id),
            "journey_ref": str(journey.id),
            "account_key": journey.normalized_account_key,
        }
    )
    mapped = ProviderEvent(**values, content_hash=canonical_sha256(values))

    result = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version="simulation-event-v1@provider-contract-v1:frozen-unsubscribe",
        event=mapped,
    )

    assert result.event_type == EngagementEventType.UNSUBSCRIBED
    assert EngagementEvent.objects.get(id=result.engagement_event_id).event_type == (
        EngagementEventType.UNSUBSCRIBED
    )


def test_hard_bounce_requires_v2_mapping_and_closes_delivery_without_customer_latch() -> None:
    graph, journey = _sent_journey(
        "engagement-hard-bounce-v2",
        account_key="sim-hard-bounce-v2",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)
    event = _provider_event(
        journey,
        event_id="event-hard-bounce-v2",
        event_type=ProviderEventType.DELIVERY_BOUNCED,
        occurred_at=base_time + timedelta(minutes=10),
    )
    # A bounce is emitted by the pinned Channel Provider. Its payload schema
    # advances independently to v2 while the adapter binding stays frozen.
    binding = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"

    with pytest.raises(EngagementApplicationError, match="PROVIDER_EVENT_TYPE_UNSUPPORTED"):
        ingest_provider_event(
            organization_id=graph["organization"].id,
            journey_id=journey.id,
            provider_binding_version=binding,
            event=event,
        )

    first = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=binding,
        event=event,
        payload_schema_version=PROVIDER_EVENT_SCHEMA_VERSION_V2,
    )
    replay = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=binding,
        event=event,
        payload_schema_version=PROVIDER_EVENT_SCHEMA_VERSION_V2,
    )

    journey.refresh_from_db()
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    persisted = EngagementEvent.objects.get(id=first.engagement_event_id)
    assert first.created is True
    assert first.followup_cancelled is True
    assert replay.created is False
    assert replay.followup_cancelled is True
    assert persisted.event_type == EngagementEventType.DELIVERY_BOUNCED
    assert persisted.payload_schema_version == PROVIDER_EVENT_SCHEMA_VERSION_V2
    assert journey.status == JourneyStatus.DELIVERY_FAILED
    assert schedule.status == FollowupStatus.CANCELLED
    assert schedule.stop_reason == "DELIVERY_BOUNCED"
    assert not AutomationStopLatch.objects.filter(journey=journey).exists()
    assert not SuppressionEntry.objects.filter(
        organization=journey.organization,
        normalized_account_key=journey.normalized_account_key,
    ).exists()


@pytest.mark.parametrize(
    "provider_type",
    [
        ProviderEventType.PAGE_OPENED,
        ProviderEventType.PRODUCT_VIEWED,
        ProviderEventType.SPEC_VIEWED,
        ProviderEventType.EVIDENCE_VIEWED,
        ProviderEventType.CTA_CLICKED,
    ],
)
def test_page_and_view_events_engage_but_wait_instead_of_following_up(
    provider_type: ProviderEventType,
) -> None:
    suffix = provider_type.value.lower().replace("_", "-")
    graph, journey = _sent_journey(
        f"engagement-view-{suffix}",
        account_key=f"sim-{suffix}",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)
    event = _provider_event(
        journey,
        event_id=f"event-{suffix}",
        event_type=provider_type,
        occurred_at=base_time + timedelta(minutes=30),
    )

    result = ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=f"simulation-event-v1@provider-contract-v1:{suffix}",
        event=event,
    )
    decision = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=72),
    )

    journey.refresh_from_db()
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    assert result.stop_latch_id is None
    assert result.handoff_id is None
    assert journey.status == JourneyStatus.ENGAGED
    assert decision.decision == FollowupDecision.WAIT
    assert decision.reason_codes == ("CUSTOMER_ENGAGEMENT_OBSERVED",)
    assert schedule.status == FollowupStatus.DUE
    assert schedule.completed_followups == 0


def test_72h_without_customer_event_claims_one_operation_and_rejects_forged_success() -> None:
    _graph, journey = _sent_journey(
        "engagement-one-followup",
        account_key="sim-account-no-event",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)

    early = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=71),
    )
    due = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=72),
    )
    replay_before_delivery = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=80),
    )
    failed = finalize_followup_delivery(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        logical_operation_id=due.logical_operation_id,
        action_version=due.action_version,
        idempotency_key=due.idempotency_key,
        delivered=False,
    )
    retry = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=81),
    )
    with pytest.raises(
        EngagementApplicationError,
        match="FOLLOWUP_DELIVERY_RECEIPT_MISSING",
    ):
        finalize_followup_delivery(
            organization_id=journey.organization_id,
            schedule_id=scheduled.schedule_id,
            logical_operation_id=due.logical_operation_id,
            action_version=due.action_version,
            idempotency_key=due.idempotency_key,
            delivered=True,
        )

    assert early.decision == FollowupDecision.WAIT
    assert due.decision == FollowupDecision.SEND_FOLLOWUP
    assert due.status == FollowupStatus.DUE
    assert due.completed_followups == 0
    assert due.action_version == 1
    assert due.idempotency_key == f"followup:{journey.id}:v1"
    assert replay_before_delivery.decision == FollowupDecision.SEND_FOLLOWUP
    assert replay_before_delivery.logical_operation_id == due.logical_operation_id
    assert replay_before_delivery.idempotency_key == due.idempotency_key
    assert failed.outcome == FollowupFinalizeOutcome.RETRYABLE
    assert failed.retryable is True
    assert retry.decision == FollowupDecision.SEND_FOLLOWUP
    assert retry.logical_operation_id == due.logical_operation_id
    assert retry.idempotency_key == due.idempotency_key
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    assert schedule.status == FollowupStatus.DUE
    assert schedule.completed_followups == 0


def test_stop_event_after_due_claim_blocks_retry_and_rejects_unreceipted_late_success() -> None:
    graph, journey = _sent_journey(
        "engagement-followup-stop-race",
        account_key="sim-account-stop-race",
    )
    base_time = journey.scenario.clock_origin
    scheduled = _schedule(journey, base_time=base_time)
    claim = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=72),
    )
    event = _provider_event(
        journey,
        event_id="event-followup-stop-race",
        event_type=ProviderEventType.REPLY_RECEIVED,
        occurred_at=base_time + timedelta(hours=72, minutes=1),
    )
    ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version="simulation-event-v1@provider-contract-v1:stop-race",
        event=event,
    )

    cancelled = execute_due_followup_decision(
        organization_id=journey.organization_id,
        schedule_id=scheduled.schedule_id,
        decision_at=base_time + timedelta(hours=73),
    )
    with pytest.raises(
        EngagementApplicationError,
        match="FOLLOWUP_DELIVERY_RECEIPT_MISSING",
    ):
        finalize_followup_delivery(
            organization_id=journey.organization_id,
            schedule_id=scheduled.schedule_id,
            logical_operation_id=claim.logical_operation_id,
            action_version=claim.action_version,
            idempotency_key=claim.idempotency_key,
            delivered=True,
        )

    assert claim.decision == FollowupDecision.SEND_FOLLOWUP
    assert cancelled.decision == FollowupDecision.CANCEL
    schedule = FollowupSchedule.objects.get(id=scheduled.schedule_id)
    assert schedule.status == FollowupStatus.CANCELLED
    assert schedule.completed_followups == 0
    assert AutomationStopLatch.objects.filter(journey=journey).exists()


def test_schedule_is_idempotent_but_changed_inputs_fail_closed() -> None:
    _graph, journey = _sent_journey(
        "engagement-schedule-idempotent",
        account_key="sim-account-schedule",
    )
    due_at = journey.scenario.clock_origin + timedelta(hours=72)
    first = schedule_initial_followup(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        due_at=due_at,
        policy_version="followup-policy-v1",
    )
    replay = schedule_initial_followup(
        organization_id=journey.organization_id,
        journey_id=journey.id,
        due_at=due_at,
        policy_version="followup-policy-v1",
    )

    assert first.created is True
    assert replay.created is False
    assert replay.schedule_id == first.schedule_id
    with pytest.raises(EngagementApplicationError, match="FOLLOWUP_SCHEDULE_REUSED"):
        schedule_initial_followup(
            organization_id=journey.organization_id,
            journey_id=journey.id,
            due_at=due_at + timedelta(minutes=1),
            policy_version="followup-policy-v1",
        )


@pytest.mark.parametrize(
    "mutator,reason_code",
    [
        (lambda event: event.model_copy(update={"account_key": "other-account"}), "ACCOUNT"),
        (lambda event: event.model_copy(update={"journey_ref": "other-journey"}), "JOURNEY"),
        (lambda event: event.model_copy(update={"scenario_id": "other-scenario"}), "SCENARIO"),
        (lambda event: event.model_copy(update={"content_hash": "sha256:" + "f" * 64}), "HASH"),
    ],
)
def test_provider_event_scope_or_hash_mismatch_fails_without_partial_state(
    mutator,
    reason_code: str,
) -> None:
    suffix = reason_code.lower()
    graph, journey = _sent_journey(
        f"engagement-invalid-{suffix}",
        account_key=f"sim-invalid-{suffix}",
    )
    base = _provider_event(
        journey,
        event_id=f"event-invalid-{suffix}",
        event_type=ProviderEventType.UNSUBSCRIBE_RECEIVED,
        occurred_at=timezone.now(),
    )

    with pytest.raises(EngagementApplicationError, match=reason_code):
        ingest_provider_event(
            organization_id=graph["organization"].id,
            journey_id=journey.id,
            provider_binding_version=(f"simulation-event-v1@provider-contract-v1:invalid-{suffix}"),
            event=mutator(base),
        )

    journey.refresh_from_db()
    assert journey.status == JourneyStatus.SENT
    assert not EngagementEvent.objects.filter(journey=journey).exists()
    assert not AutomationStopLatch.objects.filter(journey=journey).exists()
    assert not SuppressionEntry.objects.filter(
        organization=journey.organization,
        normalized_account_key=journey.normalized_account_key,
    ).exists()


def test_provider_event_mode_mismatch_fails_closed() -> None:
    graph, journey = _sent_journey(
        "engagement-invalid-mode",
        account_key="sim-invalid-mode",
    )
    values = {
        "event_id": "event-invalid-mode",
        "sequence": 1,
        "execution_mode": ExecutionMode.SANDBOX,
        "scenario_id": str(journey.scenario_id),
        "account_key": journey.normalized_account_key,
        "journey_ref": str(journey.id),
        "event_type": ProviderEventType.UNSUBSCRIBE_RECEIVED,
        "business_offset_seconds": 3600,
        "occurred_at": timezone.now(),
        "payload": {"scope": "ACCOUNT"},
        "simulation": True,
    }
    event = ProviderEvent(**values, content_hash=canonical_sha256(values))

    with pytest.raises(EngagementApplicationError, match="MODE_MISMATCH"):
        ingest_provider_event(
            organization_id=graph["organization"].id,
            journey_id=journey.id,
            provider_binding_version="simulation-event-v1@provider-contract-v1:invalid-mode",
            event=event,
        )

    assert not EngagementEvent.objects.filter(journey=journey).exists()


def test_provider_event_idempotency_is_scoped_to_the_organization(
    monkeypatch,
) -> None:
    first_graph, first_journey = _sent_journey(
        "engagement-event-scope-first",
        account_key="sim-event-scope-first",
    )
    base_fixture_dir = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"
    variant = rebase_sintera_slice2_fixture(
        load_sintera_slice2_fixture(base_fixture_dir),
        "engagement-event-scope-second",
    )
    monkeypatch.setattr(
        "tests.test_portfolio_scan_services._fixture_documents",
        lambda: (
            variant.manifest.model_dump(mode="json"),
            variant.overrides.model_dump(mode="json"),
            variant.catalog.model_dump(mode="json"),
        ),
    )
    second_graph, second_journey = _sent_journey(
        "engagement-event-scope-second",
        account_key="sim-event-scope-second",
    )
    binding_version = "simulation-event-v1@provider-contract-v1:shared-tenant-id"
    event_id = "provider-event-id-reused-by-two-tenants"

    first = ingest_provider_event(
        organization_id=first_graph["organization"].id,
        journey_id=first_journey.id,
        provider_binding_version=binding_version,
        event=_provider_event(
            first_journey,
            event_id=event_id,
            event_type=ProviderEventType.PAGE_OPENED,
            occurred_at=first_journey.scenario.clock_origin + timedelta(hours=1),
        ),
    )
    second = ingest_provider_event(
        organization_id=second_graph["organization"].id,
        journey_id=second_journey.id,
        provider_binding_version=binding_version,
        event=_provider_event(
            second_journey,
            event_id=event_id,
            event_type=ProviderEventType.PAGE_OPENED,
            occurred_at=second_journey.scenario.clock_origin + timedelta(hours=1),
        ),
    )

    assert first.created is True
    assert second.created is True
    assert first.engagement_event_id != second.engagement_event_id
    assert (
        EngagementEvent.objects.filter(
            provider_binding_version=binding_version,
            provider_event_id=event_id,
        ).count()
        == 2
    )
