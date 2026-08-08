import socket
from dataclasses import dataclass

import pytest

from providers.contracts import (
    AccountSearchQuery,
    ChannelProvider,
    ChannelWebhookEnvelope,
    ClockAtRequest,
    DeliveryCapability,
    DeliveryContent,
    DurationMapRequest,
    EventPollRequest,
    EventProvider,
    EventReplayRequest,
    ExecutionMode,
    JourneyDeliveryContext,
    PageCreateRequest,
    PageModule,
    PageStatus,
    PageWebhookEnvelope,
    ProviderEventType,
    SearchProvider,
    ShowraPageProvider,
    SimulationClock,
    TargetAccount,
    canonical_sha256,
)
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    DeterministicSimulationClock,
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationFixtureBundle,
    SimulationProviderError,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
    simulation_provider_scope_for,
)

HASH_A = "sha256:" + ("a" * 64)


@dataclass(frozen=True)
class ProviderConformanceSubject:
    fixture: SimulationFixtureBundle
    search: SearchProvider
    page: ShowraPageProvider
    channel: ChannelProvider
    event: EventProvider
    clock: SimulationClock


@pytest.fixture
def subject() -> ProviderConformanceSubject:
    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    return ProviderConformanceSubject(
        fixture=fixture,
        search=SimulationSearchProvider(fixture),
        page=SimulationShowraPageProvider(fixture, clock),
        channel=SimulationChannelProvider(fixture, clock),
        event=SimulationEventProvider(fixture),
        clock=clock,
    )


def _search_query(
    subject: ProviderConformanceSubject,
    *,
    cursor: str | None = None,
) -> AccountSearchQuery:
    return AccountSearchQuery(
        query_id="search-query-1",
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=subject.fixture.scenario_id,
        geographic_region="CN-JS",
        target_account_type="电动工具 OEM",
        downstream_industry="电动工具",
        keywords=("粉末冶金", "齿轮"),
        limit=2,
        cursor=cursor,
    )


def _target_account(subject: ProviderConformanceSubject, account_index: int = 0) -> TargetAccount:
    account = subject.fixture.accounts[account_index].account
    return TargetAccount(
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=subject.fixture.scenario_id,
        account_key=account.account_key,
        legal_name=account.legal_name,
        geographic_region=account.geographic_region,
        account_type=account.account_type,
        evidence_refs=tuple(item.source_ref for item in account.source_refs),
    )


def _page_request(
    subject: ProviderConformanceSubject,
    *,
    organization_id: str = "organization-1",
) -> PageCreateRequest:
    return PageCreateRequest(
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=subject.fixture.scenario_id,
        organization_id=organization_id,
        journey_id="journey-1",
        campaign_id="campaign-1",
        product_snapshot_id="product-snapshot-1",
        template_version="sintera-pm-dfm-v1",
        approved_claim_refs=("claim-density-v1",),
        modules=(
            PageModule(
                module_key="application-fit",
                heading="适配建议",
                body="该粉末冶金齿轮可能适用于电动工具传动场景，建议验证图纸。",
                evidence_refs=("evidence-density-v1",),
            ),
        ),
        logical_operation_id="page-operation-1",
        action_version=1,
        idempotency_key="page-idempotency-1",
        recipient_name="模拟精密传动一厂",
        recipient_label="电动工具 OEM",
        language="zh-CN",
    )


def _delivery_context(
    subject: ProviderConformanceSubject,
    endpoint_id: str,
    *,
    organization_id: str = "organization-1",
) -> JourneyDeliveryContext:
    return JourneyDeliveryContext(
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id=subject.fixture.scenario_id,
        organization_id=organization_id,
        journey_id="journey-1",
        campaign_id="campaign-1",
        channel_endpoint_id=endpoint_id,
        runtime_binding_id="runtime-binding-1",
        activation_epoch=1,
        binding_generation=1,
        logical_operation_id="delivery-operation-1",
        action_version=1,
        idempotency_key="delivery-idempotency-1",
        business_offset_seconds=3_600,
    )


def _delivery_content(page_version_id: str) -> DeliveryContent:
    return DeliveryContent(
        page_version_id=page_version_id,
        page_content_hash=HASH_A,
        message_version_id="message-version-1",
        message_content_hash=HASH_A,
        approved_claim_refs=("claim-density-v1",),
        sender_identity_ref="sender-identity-1",
        unsubscribe_supported=True,
    )


def test_capabilities_are_explicit_mode_bound_and_side_effect_free(
    subject: ProviderConformanceSubject,
) -> None:
    capabilities = (
        subject.search.capabilities(),
        subject.page.capabilities(),
        subject.channel.capabilities(),
        subject.event.capabilities(),
    )

    for item in capabilities:
        assert item.descriptor.supported_modes == (ExecutionMode.DRY_RUN,)
        assert item.descriptor.simulation is True
        assert item.descriptor.network_access is False
        assert item.descriptor.customer_side_effects is False

    assert (
        subject.channel.capabilities().delivery_capability is DeliveryCapability.SIMULATION_LEDGER
    )
    assert subject.page.capabilities().supports_public_publish is False
    assert subject.page.capabilities().supports_controlled_preview is True
    assert subject.event.capabilities().supports_replay is True
    assert subject.event.capabilities().deterministic is True


def test_search_contract_is_deterministic_paginated_and_fetchable(
    subject: ProviderConformanceSubject,
) -> None:
    first = subject.search.search(_search_query(subject))
    repeated = subject.search.search(_search_query(subject))

    assert first == repeated
    assert first.next_cursor is not None
    pages = [first]
    while pages[-1].next_cursor is not None:
        pages.append(subject.search.search(_search_query(subject, cursor=pages[-1].next_cursor)))
    results = tuple(result for page in pages for result in page.results)
    assert len(pages) == 4
    assert pages[-1].next_cursor is None
    assert len(results) == 8
    assert len({item.account_key for item in results}) == 8
    assert all(item.simulation for item in results)
    assert all(
        ref.authorization_basis.value == "SIMULATION_FIXTURE"
        for item in results
        for ref in item.source_refs
    )

    document = subject.search.fetch(first.results[0])
    assert document.simulation is True
    assert "SIMULATION FIXTURE" in document.content

    tampered = first.results[0].model_copy(update={"legal_name": "被篡改企业"})
    with pytest.raises(SimulationProviderError) as caught:
        subject.search.fetch(tampered)
    assert caught.value.code == "SEARCH_RESULT_CONTENT_MISMATCH"


def test_search_provider_rejects_execution_mode_and_scenario_mismatch(
    subject: ProviderConformanceSubject,
) -> None:
    live_query = _search_query(subject).model_copy(
        update={"execution_mode": ExecutionMode.LIVE, "scenario_id": None}
    )
    with pytest.raises(SimulationProviderError) as caught:
        subject.search.search(live_query)
    assert caught.value.code == "SIMULATION_MODE_MISMATCH"

    wrong_scenario = _search_query(subject).model_copy(update={"scenario_id": "other"})
    with pytest.raises(SimulationProviderError) as caught:
        subject.search.search(wrong_scenario)
    assert caught.value.code == "SIMULATION_SCENARIO_MISMATCH"


def test_page_create_publish_validate_disable_and_webhook_replay_are_idempotent(
    subject: ProviderConformanceSubject,
) -> None:
    request = _page_request(subject)
    created = subject.page.create(request)
    assert subject.page.create(request) == created
    assert created.public_access is False
    assert created.status is PageStatus.GENERATED

    before_publish = subject.page.validate(created.page_version_id)
    assert before_publish.status is PageStatus.BLOCKED
    assert before_publish.reachable is False

    published = subject.page.publish(created.page_version_id)
    assert subject.page.publish(created.page_version_id) == published
    assert published.public_access is False
    assert published.controlled_preview_ref.startswith("simulation://")
    ready = subject.page.validate(created.page_version_id)
    assert subject.page.create(request) == created
    assert ready.status is PageStatus.READY
    assert ready.reachable is True
    assert ready.public_access is False

    payload = {"journey_ref": "journey-1", "depth": "SPEC"}
    webhook = PageWebhookEnvelope(
        event_id="page-webhook-1",
        provider_id=SIMULATION_PAGE_PROVIDER_ID,
        page_version_id=created.page_version_id,
        event_type=ProviderEventType.SPEC_VIEWED,
        occurred_at=subject.clock.at(ClockAtRequest(business_offset_seconds=3_600)).simulated_at,
        payload=payload,
        payload_hash=canonical_sha256(payload),
    )
    event = subject.page.handle_webhook(webhook)
    assert subject.page.handle_webhook(webhook) == event
    assert event.simulation is True

    conflicting_payload = {"journey_ref": "journey-1", "depth": "OTHER"}
    conflict = webhook.model_copy(
        update={
            "payload": conflicting_payload,
            "payload_hash": canonical_sha256(conflicting_payload),
        }
    )
    with pytest.raises(SimulationProviderError) as caught:
        subject.page.handle_webhook(conflict)
    assert caught.value.code == "PAGE_WEBHOOK_REPLAY_CONFLICT"

    subject.page.disable(created.page_version_id, "SCENARIO_COMPLETE")
    disabled = subject.page.validate(created.page_version_id)
    assert disabled.status is PageStatus.DISABLED
    assert disabled.reachable is False


def test_page_create_detects_idempotency_content_conflict(
    subject: ProviderConformanceSubject,
) -> None:
    request = _page_request(subject)
    subject.page.create(request)
    changed = request.model_copy(
        update={"modules": (request.modules[0].model_copy(update={"body": "不同页面正文"}),)}
    )

    with pytest.raises(SimulationProviderError) as caught:
        subject.page.create(changed)
    assert caught.value.code == "PAGE_IDEMPOTENCY_CONFLICT"


def test_channel_discover_validate_prepare_send_poll_and_webhook_are_idempotent(
    subject: ProviderConformanceSubject,
) -> None:
    target = _target_account(subject)
    endpoint = subject.channel.discover(target)[0]
    validation = subject.channel.validate(endpoint)
    assert validation.status.value == "VALID"

    page = subject.page.create(_page_request(subject))
    prepared = subject.channel.prepare(
        _delivery_context(subject, endpoint.endpoint_id),
        _delivery_content(page.page_version_id),
    )
    repeated_prepared = subject.channel.prepare(
        _delivery_context(subject, endpoint.endpoint_id),
        _delivery_content(page.page_version_id),
    )
    assert repeated_prepared == prepared
    assert prepared.business_offset_seconds == 3_600
    delivery = subject.channel.send(prepared)
    assert subject.channel.send(prepared) == delivery
    assert delivery.status.value == "DELIVERED"
    assert delivery.customer_side_effect_count == 0
    assert (
        delivery.accepted_at
        == subject.clock.at(ClockAtRequest(business_offset_seconds=3_600)).simulated_at
    )
    status = subject.channel.poll(delivery.delivery_id)
    assert status.status == delivery.status
    assert status.checked_at == delivery.accepted_at

    payload = {"reply_kind": "TECHNICAL_QUESTION"}
    webhook = ChannelWebhookEnvelope(
        event_id="channel-webhook-1",
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        delivery_id=delivery.delivery_id,
        event_type=ProviderEventType.REPLY_RECEIVED,
        occurred_at=subject.clock.at(ClockAtRequest(business_offset_seconds=7_200)).simulated_at,
        payload=payload,
        payload_hash=canonical_sha256(payload),
    )
    event = subject.channel.handle_webhook(webhook)
    assert subject.channel.handle_webhook(webhook) == event
    assert event.event_type is ProviderEventType.REPLY_RECEIVED

    assert isinstance(subject.channel, SimulationChannelProvider)
    assert len(subject.channel.delivery_ledger()) == 1
    assert subject.channel.external_side_effect_count == 0


def test_channel_requires_validation_and_detects_prepare_conflict(
    subject: ProviderConformanceSubject,
) -> None:
    endpoint = subject.channel.discover(_target_account(subject, account_index=1))[0]
    page = subject.page.create(_page_request(subject))
    context = _delivery_context(subject, endpoint.endpoint_id)
    content = _delivery_content(page.page_version_id)

    with pytest.raises(SimulationProviderError) as caught:
        subject.channel.prepare(context, content)
    assert caught.value.code == "CHANNEL_ENDPOINT_NOT_VALIDATED"

    subject.channel.validate(endpoint)
    subject.channel.prepare(context, content)
    changed = content.model_copy(update={"message_version_id": "message-version-2"})
    with pytest.raises(SimulationProviderError) as caught:
        subject.channel.prepare(context, changed)
    assert caught.value.code == "DELIVERY_PREPARE_IDEMPOTENCY_CONFLICT"


def test_event_cursor_poll_and_replay_are_stable_and_deduplicated(
    subject: ProviderConformanceSubject,
) -> None:
    first_request = EventPollRequest(
        scenario_id=subject.fixture.scenario_id,
        through_business_offset_seconds=1_800,
        cursor=None,
        limit=10,
    )
    first = subject.event.poll(first_request)
    assert subject.event.poll(first_request) == first
    assert len(first.events) == 1
    assert first.events[0].account_key == "sim-account-003"
    assert first.events[0].event_type is ProviderEventType.PAGE_OPENED
    assert first.next_cursor is not None
    assert first.next_cursor.startswith("event-cursor-")
    assert first.next_cursor.endswith("-1")

    second = subject.event.poll(
        EventPollRequest(
            scenario_id=subject.fixture.scenario_id,
            through_business_offset_seconds=3_600,
            cursor=first.next_cursor,
            limit=10,
        )
    )
    assert [event.sequence for event in second.events] == [2, 3]
    assert [event.account_key for event in second.events] == [
        "sim-account-005",
        "sim-account-003",
    ]
    assert [event.event_type for event in second.events] == [
        ProviderEventType.PAGE_OPENED,
        ProviderEventType.SPEC_VIEWED,
    ]

    replay_request = EventReplayRequest(
        scenario_id=subject.fixture.scenario_id,
        event_ids=(second.events[-1].event_id, first.events[0].event_id),
    )
    replayed = subject.event.replay(replay_request)
    assert subject.event.replay(replay_request) == replayed
    assert [event.sequence for event in replayed.events] == [1, 3]

    with pytest.raises(SimulationProviderError) as caught:
        subject.event.replay(
            EventReplayRequest(
                scenario_id=subject.fixture.scenario_id,
                event_ids=("missing-event",),
            )
        )
    assert caught.value.code == "EVENT_REPLAY_NOT_FOUND"


def test_clock_is_frozen_deterministic_and_only_maps_duration(
    subject: ProviderConformanceSubject,
) -> None:
    assert subject.clock.now() == subject.clock.now()
    assert subject.clock.now().simulated_at.isoformat() == "2026-08-06T08:00:00+08:00"
    after_72_hours = subject.clock.at(ClockAtRequest(business_offset_seconds=72 * 60 * 60))
    mapped = subject.clock.map_duration(DurationMapRequest(business_duration_seconds=72 * 60 * 60))

    assert after_72_hours.business_offset_seconds == 259_200
    assert mapped.wall_duration_microseconds == 259_200_000
    assert after_72_hours.wall_delay_microseconds == mapped.wall_duration_microseconds
    assert isinstance(subject.clock, DeterministicSimulationClock)

    same_clock = simulation_clock_for(subject.fixture)
    assert same_clock.now() == subject.clock.now()
    assert same_clock.at(ClockAtRequest(business_offset_seconds=123)) == subject.clock.at(
        ClockAtRequest(business_offset_seconds=123)
    )


def test_same_seed_and_fixture_produce_identical_contract_documents() -> None:
    first = build_default_simulation_fixture(seed=1234)
    second = build_default_simulation_fixture(seed=1234)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    assert canonical_sha256(first) == canonical_sha256(second)


def _scoped_subject(
    fixture: SimulationFixtureBundle,
    *,
    organization_id: str,
    runtime_scenario_id: str | None = None,
) -> ProviderConformanceSubject:
    clock = simulation_clock_for(fixture)
    scope = simulation_provider_scope_for(
        fixture,
        organization_id=organization_id,
        runtime_scenario_id=runtime_scenario_id,
    )
    return ProviderConformanceSubject(
        fixture=fixture,
        search=SimulationSearchProvider(fixture, scope=scope),
        page=SimulationShowraPageProvider(fixture, clock, scope=scope),
        channel=SimulationChannelProvider(fixture, clock, scope=scope),
        event=SimulationEventProvider(fixture, scope=scope),
        clock=clock,
    )


def test_scoped_channel_state_cannot_cross_organizations() -> None:
    fixture = build_default_simulation_fixture()
    organization_a = "organization-a"
    organization_b = "organization-b"
    subject_a = _scoped_subject(fixture, organization_id=organization_a)
    subject_b = _scoped_subject(fixture, organization_id=organization_b)
    endpoint = fixture.accounts[0].endpoint

    subject_a.channel.validate(endpoint)
    page_a = subject_a.page.create(_page_request(subject_a, organization_id=organization_a))
    prepared_a = subject_a.channel.prepare(
        _delivery_context(
            subject_a,
            endpoint.endpoint_id,
            organization_id=organization_a,
        ),
        _delivery_content(page_a.page_version_id),
    )
    delivery_a = subject_a.channel.send(prepared_a)

    with pytest.raises(SimulationProviderError) as caught:
        subject_b.channel.prepare(
            _delivery_context(
                subject_b,
                endpoint.endpoint_id,
                organization_id=organization_b,
            ),
            _delivery_content(page_a.page_version_id),
        )
    assert caught.value.code == "CHANNEL_ENDPOINT_NOT_VALIDATED"

    with pytest.raises(SimulationProviderError) as caught:
        subject_b.channel.send(prepared_a)
    assert caught.value.code == "SIMULATION_ORGANIZATION_SCOPE_MISMATCH"

    subject_b.channel.validate(endpoint)
    page_b = subject_b.page.create(_page_request(subject_b, organization_id=organization_b))
    prepared_b = subject_b.channel.prepare(
        _delivery_context(
            subject_b,
            endpoint.endpoint_id,
            organization_id=organization_b,
        ),
        _delivery_content(page_b.page_version_id),
    )
    delivery_b = subject_b.channel.send(prepared_b)
    assert delivery_b.delivery_id != delivery_a.delivery_id

    payload = {"reply_kind": "TECHNICAL_QUESTION"}
    webhook_a = ChannelWebhookEnvelope(
        event_id="shared-channel-event-id",
        provider_id=SIMULATION_CHANNEL_PROVIDER_ID,
        delivery_id=delivery_a.delivery_id,
        event_type=ProviderEventType.REPLY_RECEIVED,
        occurred_at=subject_a.clock.at(ClockAtRequest(business_offset_seconds=7_200)).simulated_at,
        payload=payload,
        payload_hash=canonical_sha256(payload),
    )
    webhook_b = webhook_a.model_copy(update={"delivery_id": delivery_b.delivery_id})
    assert subject_a.channel.handle_webhook(webhook_a).delivery_id == delivery_a.delivery_id
    assert subject_b.channel.handle_webhook(webhook_b).delivery_id == delivery_b.delivery_id
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.channel.handle_webhook(webhook_a)
    assert caught.value.code == "CHANNEL_WEBHOOK_DELIVERY_UNKNOWN"


def test_scoped_page_state_and_webhook_replay_cannot_cross_organizations() -> None:
    fixture = build_default_simulation_fixture()
    subject_a = _scoped_subject(fixture, organization_id="organization-a")
    subject_b = _scoped_subject(fixture, organization_id="organization-b")
    page_a = subject_a.page.create(_page_request(subject_a, organization_id="organization-a"))

    with pytest.raises(SimulationProviderError) as caught:
        subject_a.page.create(_page_request(subject_a, organization_id="organization-b"))
    assert caught.value.code == "SIMULATION_ORGANIZATION_SCOPE_MISMATCH"
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.page.publish(page_a.page_version_id)
    assert caught.value.code == "PAGE_NOT_FOUND"

    page_b = subject_b.page.create(_page_request(subject_b, organization_id="organization-b"))
    payload = {"depth": "SPEC"}
    webhook_a = PageWebhookEnvelope(
        event_id="shared-page-event-id",
        provider_id=SIMULATION_PAGE_PROVIDER_ID,
        page_version_id=page_a.page_version_id,
        event_type=ProviderEventType.SPEC_VIEWED,
        occurred_at=subject_a.clock.at(ClockAtRequest(business_offset_seconds=3_600)).simulated_at,
        payload=payload,
        payload_hash=canonical_sha256(payload),
    )
    webhook_b = webhook_a.model_copy(update={"page_version_id": page_b.page_version_id})
    assert subject_a.page.handle_webhook(webhook_a).page_version_id == page_a.page_version_id
    assert subject_b.page.handle_webhook(webhook_b).page_version_id == page_b.page_version_id
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.page.handle_webhook(webhook_a)
    assert caught.value.code == "PAGE_NOT_FOUND"


def test_scoped_search_and_event_cursors_cannot_cross_organizations() -> None:
    fixture = build_default_simulation_fixture()
    subject_a = _scoped_subject(fixture, organization_id="organization-a")
    subject_b = _scoped_subject(fixture, organization_id="organization-b")
    search_cursor = subject_a.search.search(_search_query(subject_a)).next_cursor
    assert search_cursor is not None
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.search.search(_search_query(subject_b, cursor=search_cursor))
    assert caught.value.code == "SEARCH_CURSOR_INVALID"

    event_page = subject_a.event.poll(
        EventPollRequest(
            scenario_id=fixture.scenario_id,
            through_business_offset_seconds=1_800,
            cursor=None,
            limit=10,
        )
    )
    assert event_page.next_cursor is not None
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.event.poll(
            EventPollRequest(
                scenario_id=fixture.scenario_id,
                through_business_offset_seconds=3_600,
                cursor=event_page.next_cursor,
                limit=10,
            )
        )
    assert caught.value.code == "EVENT_CURSOR_INVALID"


def test_scoped_cursors_cannot_cross_persisted_scenarios() -> None:
    fixture = build_default_simulation_fixture()
    subject_a = _scoped_subject(
        fixture,
        organization_id="organization-a",
        runtime_scenario_id="persisted-scenario-a",
    )
    subject_b = _scoped_subject(
        fixture,
        organization_id="organization-a",
        runtime_scenario_id="persisted-scenario-b",
    )
    search_cursor = subject_a.search.search(_search_query(subject_a)).next_cursor
    assert search_cursor is not None
    with pytest.raises(SimulationProviderError) as caught:
        subject_b.search.search(_search_query(subject_b, cursor=search_cursor))
    assert caught.value.code == "SEARCH_CURSOR_INVALID"


def test_full_simulation_conformance_uses_no_network(
    subject: ProviderConformanceSubject,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_network(*_args, **_kwargs):
        raise AssertionError("simulation provider attempted network access")

    monkeypatch.setattr(socket, "socket", deny_network)
    monkeypatch.setattr(socket, "create_connection", deny_network)

    result = subject.search.search(_search_query(subject))
    subject.search.fetch(result.results[0])
    target = _target_account(subject)
    endpoint = subject.channel.discover(target)[0]
    subject.channel.validate(endpoint)
    page = subject.page.create(_page_request(subject))
    subject.page.publish(page.page_version_id)
    subject.page.validate(page.page_version_id)
    prepared = subject.channel.prepare(
        _delivery_context(subject, endpoint.endpoint_id),
        _delivery_content(page.page_version_id),
    )
    delivery = subject.channel.send(prepared)
    subject.channel.poll(delivery.delivery_id)
    subject.event.poll(
        EventPollRequest(
            scenario_id=subject.fixture.scenario_id,
            through_business_offset_seconds=100_000,
            cursor=None,
            limit=100,
        )
    )

    assert isinstance(subject.page, SimulationShowraPageProvider)
    assert subject.page.external_side_effect_count == 0
    assert isinstance(subject.channel, SimulationChannelProvider)
    assert subject.channel.external_side_effect_count == 0
