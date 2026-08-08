import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from providers.contracts import (
    AccountSearchQuery,
    ChannelProvider,
    ChannelWebhookEnvelope,
    ChannelWebhookEnvelopeV2,
    ClockAtRequest,
    EventProvider,
    ExecutionMode,
    JourneyDeliveryContext,
    PageCreateRequest,
    PageModule,
    ProviderEvent,
    ProviderEventType,
    SearchProvider,
    ShowraPageProvider,
    SimulationClock,
    canonical_sha256,
)
from providers.simulation import (
    DEFAULT_SIMULATION_SCENARIO_ID,
    DEFAULT_SIMULATION_SEED,
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
)


def _query_payload() -> dict[str, object]:
    return {
        "query_id": "query-1",
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": DEFAULT_SIMULATION_SCENARIO_ID,
        "geographic_region": "CN-JS",
        "target_account_type": "电动工具 OEM",
        "downstream_industry": "电动工具",
        "keywords": ("粉末冶金",),
        "limit": 2,
        "cursor": None,
    }


def test_provider_dtos_reject_extras_and_python_coercion_and_are_frozen() -> None:
    payload = _query_payload()
    query = AccountSearchQuery.model_validate(payload)

    with pytest.raises(ValidationError, match="extra_forbidden"):
        AccountSearchQuery.model_validate({**payload, "unexpected": True})

    with pytest.raises(ValidationError, match="int_type"):
        AccountSearchQuery.model_validate({**payload, "limit": "2"})

    with pytest.raises(ValidationError, match="frozen"):
        query.limit = 3


def test_contract_json_schemas_are_closed() -> None:
    for contract in (AccountSearchQuery, PageCreateRequest, PageModule, ClockAtRequest):
        schema = contract.model_json_schema()
        assert schema["additionalProperties"] is False


def test_mode_and_scenario_are_strictly_coupled() -> None:
    payload = _query_payload()
    with pytest.raises(ValidationError, match="require scenario_id"):
        AccountSearchQuery.model_validate({**payload, "scenario_id": None})

    with pytest.raises(ValidationError, match="cannot carry a scenario_id"):
        AccountSearchQuery.model_validate(
            {
                **payload,
                "execution_mode": ExecutionMode.LIVE,
                "scenario_id": "not-allowed",
            }
        )


def test_simulation_implementations_satisfy_sdk_neutral_protocols() -> None:
    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    search = SimulationSearchProvider(fixture)
    channel = SimulationChannelProvider(fixture, clock)
    page = SimulationShowraPageProvider(fixture, clock)
    event = SimulationEventProvider(fixture)

    assert isinstance(search, SearchProvider)
    assert isinstance(channel, ChannelProvider)
    assert isinstance(page, ShowraPageProvider)
    assert isinstance(event, EventProvider)
    assert isinstance(clock, SimulationClock)


def test_default_slice3_fixture_matches_the_frozen_journey_scenario() -> None:
    fixture = build_default_simulation_fixture()

    assert fixture.scenario_id == "sintera-slice3-journey-v1"
    assert fixture.seed == DEFAULT_SIMULATION_SEED == 2026080603
    assert fixture.origin.isoformat() == "2026-08-06T08:00:00+08:00"
    assert len(fixture.accounts) == 8
    assert [item.account.account_key for item in fixture.accounts] == [
        f"sim-account-{ordinal:03d}" for ordinal in range(1, 9)
    ]
    assert all("EXPECTED_GATE_PASS" in item.stable_labels for item in fixture.accounts[:6])
    assert fixture.accounts[6].stable_labels == (
        "TECHNICAL_GATE_FAIL",
        "EXPECTED_EXCLUDED",
    )
    assert fixture.accounts[7].stable_labels == (
        "CRITICAL_GATE_UNKNOWN",
        "EXPECTED_REVIEW",
    )
    assert all(
        ",".join(item.stable_labels) in item.source_document.content for item in fixture.accounts
    )
    event_account_keys = {event.account_key for event in fixture.events}
    assert event_account_keys.isdisjoint({"sim-account-001", "sim-account-007", "sim-account-008"})
    assert [(event.account_key, event.event_type.value) for event in fixture.events] == [
        ("sim-account-003", "PAGE_OPENED"),
        ("sim-account-005", "PAGE_OPENED"),
        ("sim-account-003", "SPEC_VIEWED"),
        ("sim-account-002", "INQUIRY_SUBMITTED"),
        ("sim-account-004", "UNSUBSCRIBE_RECEIVED"),
        ("sim-account-006", "SAMPLE_REQUESTED"),
    ]


def test_clock_contract_requires_aware_origin() -> None:
    fixture = build_default_simulation_fixture()
    payload = simulation_clock_for(fixture).config().model_dump()
    payload["origin"] = datetime(2026, 8, 6)

    with pytest.raises(ValidationError, match="timezone info"):
        type(simulation_clock_for(fixture).config()).model_validate(payload)

    payload["origin"] = datetime(2026, 8, 6, tzinfo=UTC)
    assert type(simulation_clock_for(fixture).config()).model_validate(payload).origin.tzinfo is UTC


def test_v1_delivery_context_without_business_offset_decodes_to_origin() -> None:
    legacy_payload = {
        "execution_mode": "DRY_RUN",
        "scenario_id": DEFAULT_SIMULATION_SCENARIO_ID,
        "organization_id": "organization-1",
        "journey_id": "journey-1",
        "campaign_id": "campaign-1",
        "channel_endpoint_id": "endpoint-1",
        "runtime_binding_id": "binding-1",
        "activation_epoch": 1,
        "binding_generation": 1,
        "logical_operation_id": "operation-1",
        "action_version": 1,
        "idempotency_key": "idempotency-1",
    }

    decoded = JourneyDeliveryContext.model_validate_json(json.dumps(legacy_payload))

    assert decoded.business_offset_seconds == 0


def test_channel_webhook_v1_is_frozen_while_v2_adds_hard_bounce() -> None:
    payload = {"bounce_class": "HARD", "smtp_status": "5.1.1"}
    values = {
        "event_id": "channel-bounce-1",
        "provider_id": "channel-provider-1",
        "delivery_id": "delivery-1",
        "event_type": ProviderEventType.DELIVERY_BOUNCED,
        "occurred_at": datetime(2026, 8, 6, tzinfo=UTC),
        "payload": payload,
        "payload_hash": canonical_sha256(payload),
    }

    with pytest.raises(ValidationError):
        ChannelWebhookEnvelope.model_validate(values)

    decoded = ChannelWebhookEnvelopeV2.model_validate(values)
    assert decoded.event_type is ProviderEventType.DELIVERY_BOUNCED


def test_legacy_provider_event_json_still_decodes_after_additive_bounce_enum() -> None:
    values = {
        "event_id": "legacy-page-open-1",
        "sequence": 1,
        "execution_mode": "DRY_RUN",
        "scenario_id": DEFAULT_SIMULATION_SCENARIO_ID,
        "account_key": "sim-account-003",
        "journey_ref": "journey-legacy-1",
        "event_type": "PAGE_OPENED",
        "business_offset_seconds": 1_800,
        "occurred_at": "2026-08-06T08:30:00+08:00",
        "payload": {"depth": "OPEN"},
        "simulation": True,
    }
    values["content_hash"] = canonical_sha256(values)

    decoded = ProviderEvent.model_validate_json(json.dumps(values))

    assert decoded.event_type is ProviderEventType.PAGE_OPENED
