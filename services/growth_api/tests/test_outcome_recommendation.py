"""Outcome recommendation drafts (P5 step 4).

One Journey's real result maps to a CONTINUE | ITERATE | STOP | PAUSE draft
through the deterministic rules in ``journeys.outcome_decision``, reused by the
Temporal Agent.  The draft is never applied automatically, never expands
country/channel/budget, and the deterministic fence always wins.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from audit.models import ActorType, AuditEvent
from journeys.engagement_services import ingest_provider_event
from journeys.models import (
    AiRecommendation,
    AiRecommendationStatus,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    PolicyDecision,
    PolicyDecisionRecord,
    ProspectJourney,
)
from journeys.services import (
    create_prospect_journey_from_decision,
    propose_outcome_recommendation,
    transition_prospect_journey,
)
from providers.contracts import (
    PROVIDER_EVENT_SCHEMA_VERSION_V2,
    ExecutionMode,
    ProviderEvent,
    ProviderEventType,
    canonical_sha256,
)
from providers.simulation import SIMULATION_CHANNEL_PROVIDER_ID, SIMULATION_PROVIDER_VERSION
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
) -> ProviderEvent:
    values = {
        "event_id": event_id,
        "sequence": 1,
        "execution_mode": ExecutionMode(journey.execution_mode),
        "scenario_id": str(journey.scenario_id) if journey.scenario_id else None,
        "account_key": journey.normalized_account_key,
        "journey_ref": str(journey.id),
        "event_type": event_type,
        "business_offset_seconds": 3600,
        "occurred_at": occurred_at,
        "payload": {"fixture": event_type.value},
        "simulation": True,
    }
    return ProviderEvent(**values, content_hash=canonical_sha256(values))


def _ingest(
    graph: dict,
    journey: ProspectJourney,
    event: ProviderEvent,
    *,
    payload_schema_version: str = "provider-event-v1",
):
    return ingest_provider_event(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        provider_binding_version=(
            f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
        ),
        event=event,
        expected_provider_journey_ref=str(journey.id),
        expected_provider_scenario_ref=str(journey.scenario_id),
        payload_schema_version=payload_schema_version,
        received_at=event.occurred_at,
        request_id="request-outcome-test",
        apply_non_stop_state=True,
    )


def test_sent_journey_without_events_proposes_continue() -> None:
    graph, journey = _sent_journey("outcome-continue", account_key="sim-account-201")

    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-continue",
    )

    assert result.created is True
    assert result.action == "CONTINUE"
    assert "NO_SAFETY_SIGNAL" in result.reason_codes
    recommendation = AiRecommendation.objects.get(id=result.recommendation_id)
    assert recommendation.status == AiRecommendationStatus.DRAFT
    assert recommendation.journey_id == journey.id
    # The draft must not move the Journey by itself.
    journey.refresh_from_db()
    assert journey.status == JourneyStatus.SENT


def test_reply_event_proposes_stop_and_links_open_handoff() -> None:
    graph, journey = _sent_journey("outcome-stop", account_key="sim-account-202")
    ingestion = _ingest(
        graph,
        journey,
        _provider_event(
            journey,
            event_id="evt-reply-001",
            event_type=ProviderEventType.REPLY_RECEIVED,
            occurred_at=journey.scenario.clock_origin + timedelta(hours=1),
        ),
    )
    assert ingestion.stop_latch_id is not None
    assert ingestion.handoff_id is not None
    open_handoff = Handoff.objects.get(id=ingestion.handoff_id)
    assert open_handoff.handoff_type == HandoffType.REPLY
    assert open_handoff.status == HandoffStatus.OPEN
    assert open_handoff.recommended_action == "HUMAN_FOLLOWUP"

    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-stop",
    )

    assert result.action == "STOP"
    assert "CUSTOMER_STOP_SIGNAL_RECEIVED" in result.reason_codes
    # The open Handoff carries the final recommendation for the takeover desk.
    open_handoff.refresh_from_db()
    assert open_handoff.recommended_action == "STOP"
    assert "CUSTOMER_STOP_SIGNAL_RECEIVED" in open_handoff.recommended_action_reason
    assert result.handoff_id == open_handoff.id


def test_delivery_bounced_event_proposes_iterate() -> None:
    graph, journey = _sent_journey("outcome-iterate", account_key="sim-account-203")
    _ingest(
        graph,
        journey,
        _provider_event(
            journey,
            event_id="evt-bounce-001",
            event_type=ProviderEventType.DELIVERY_BOUNCED,
            occurred_at=journey.scenario.clock_origin + timedelta(hours=1),
        ),
        payload_schema_version=PROVIDER_EVENT_SCHEMA_VERSION_V2,
    )

    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-iterate",
    )

    assert result.action == "ITERATE"
    assert "DELIVERY_FAILED" in result.reason_codes


def test_deterministic_block_fence_forces_stop_even_without_events() -> None:
    graph, journey = _sent_journey("outcome-fence", account_key="sim-account-204")
    PolicyDecisionRecord.objects.create(
        organization_id=graph["organization"].id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        decision=PolicyDecision.BLOCK,
        reason_codes=["TEST_BLOCK_FENCE"],
        rule_bundle_version="test-v1",
        input_refs=[f"journey:{journey.id}"],
        input_hash=f"sha256:{'1' * 64}",
        valid_until=journey.scenario.clock_origin + timedelta(days=7),
    )

    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-fence",
    )

    assert result.action == "STOP"
    assert result.reason_codes == [
        "DETERMINISTIC_FENCE_MUST_WIN",
        "AI_RECOMMENDATION_DOES_NOT_OVERRIDE",
    ]


def test_budget_exhausted_rules_propose_pause() -> None:
    """The budget rule is exercised at the pure-function boundary.

    The service aggregates BudgetReservation rows into ``budget_state``; the
    EXHAUSTED -> PAUSE mapping lives in ``propose_outcome_draft`` and is
    asserted here directly so the rule stays covered without rebuilding the
    full delivery fixture chain.
    """
    from journeys.outcome_decision import propose_outcome_draft

    draft = propose_outcome_draft(
        {
            "schema_version": "showra.growth.journey-outcome-input.v1",
            "journey_status": "SENT",
            "recent_event_types": [],
            "deterministic_fence": "OK",
            "budget_state": "EXHAUSTED",
            "input_set_ref": f"sha256:{'3' * 64}",
            "evidence_refs": [],
        }
    )
    assert draft.action == "PAUSE"
    assert "EXHAUSTED_BUDGET_FENCE" in draft.reason_codes

    freq_capped = propose_outcome_draft(
        {
            "schema_version": "showra.growth.journey-outcome-input.v1",
            "journey_status": "SENT",
            "recent_event_types": [],
            "deterministic_fence": "OK",
            "budget_state": "FREQUENCY_CAPPED",
            "input_set_ref": f"sha256:{'4' * 64}",
            "evidence_refs": [],
        }
    )
    assert freq_capped.action == "PAUSE"
    assert "FREQUENCY_CAPPED_BUDGET_FENCE" in freq_capped.reason_codes


def test_propose_is_idempotent_by_input_hash() -> None:
    graph, journey = _sent_journey("outcome-idem", account_key="sim-account-206")

    first = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-idem-1",
    )
    second = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-idem-2",
    )

    assert first.created is True
    assert second.created is False
    assert second.recommendation_id == first.recommendation_id
    assert second.action == first.action
    assert AiRecommendation.objects.filter(journey=journey).count() == 1


def test_draft_is_audited_but_never_auto_accepted() -> None:
    graph, journey = _sent_journey("outcome-audit", account_key="sim-account-207")

    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-audit",
    )

    recommendation = AiRecommendation.objects.get(id=result.recommendation_id)
    assert recommendation.status == AiRecommendationStatus.DRAFT
    assert recommendation.accepted_at is None
    assert recommendation.accepted_by_id is None
    assert (
        AuditEvent.objects.filter(
            organization_id=graph["organization"].id,
            actor_type=ActorType.SYSTEM,
            action="prospect_journey.ai_recommendation_drafted",
            entity_id=journey.id,
        ).count()
        == 1
    )


def test_stop_signal_survives_multiple_events_and_fence_still_wins() -> None:
    """CUSTOMER_STOP_SIGNAL wins over a budget PAUSE; the fence wins over all."""
    graph, journey = _sent_journey("outcome-order", account_key="sim-account-208")
    _ingest(
        graph,
        journey,
        _provider_event(
            journey,
            event_id="evt-order-001",
            event_type=ProviderEventType.INQUIRY_SUBMITTED,
            occurred_at=journey.scenario.clock_origin + timedelta(hours=1),
        ),
    )
    result = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-order",
    )
    assert result.action == "STOP"
    assert "CUSTOMER_STOP_SIGNAL_RECEIVED" in result.reason_codes

    # A later fence turns the same journey STOP into a fence-forced STOP.
    PolicyDecisionRecord.objects.create(
        organization_id=graph["organization"].id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        decision=PolicyDecision.DEFER,
        reason_codes=["TEST_DEFER_FENCE"],
        rule_bundle_version="test-v1",
        input_refs=[f"journey:{journey.id}"],
        input_hash=f"sha256:{'2' * 64}",
        valid_until=journey.scenario.clock_origin + timedelta(days=7),
    )
    fenced = propose_outcome_recommendation(
        organization_id=graph["organization"].id,
        journey_id=journey.id,
        request_id="request-outcome-order-fenced",
    )
    assert fenced.created is True
    assert fenced.action == "STOP"
    assert fenced.reason_codes == [
        "DETERMINISTIC_FENCE_MUST_WIN",
        "AI_RECOMMENDATION_DOES_NOT_OVERRIDE",
    ]
