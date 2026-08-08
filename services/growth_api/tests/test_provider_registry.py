import pytest

from providers.contracts import (
    ChannelCapabilities,
    DataAuthorizationBasis,
    DeliveryCapability,
    ExecutionMode,
    PageCapabilities,
    ProviderDescriptor,
    ProviderKind,
    SearchCapabilities,
)
from providers.registry import ProviderRegistry, ProviderRegistryError
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_SEARCH_PROVIDER_ID,
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    build_default_simulation_fixture,
    simulation_clock_for,
)


def _providers():
    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    return (
        SimulationSearchProvider(fixture),
        SimulationChannelProvider(fixture, clock),
        SimulationShowraPageProvider(fixture, clock),
        SimulationEventProvider(fixture),
    )


def test_dry_run_registry_accepts_only_simulation_capabilities_and_seals() -> None:
    search, channel, page, event = _providers()
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)

    registry.register_search(search)
    registry.register_channel(channel)
    registry.register_page(page)
    registry.register_event(event)
    snapshot = registry.seal()

    assert registry.search(SIMULATION_SEARCH_PROVIDER_ID) is search
    assert (
        registry.channel(
            SIMULATION_CHANNEL_PROVIDER_ID,
            required_delivery_capability=DeliveryCapability.SIMULATION_LEDGER,
        )
        is channel
    )
    assert registry.page(SIMULATION_PAGE_PROVIDER_ID) is page
    assert registry.event(SIMULATION_EVENT_PROVIDER_ID) is event
    assert snapshot.execution_mode is ExecutionMode.DRY_RUN
    assert snapshot.sealed is True
    assert len(snapshot.registrations) == 4
    assert snapshot.content_hash.startswith("sha256:")

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_search(search)
    assert caught.value.code == "PROVIDER_REGISTRY_SEALED"


def test_registry_fails_closed_on_missing_or_wrong_send_capability() -> None:
    _, channel, _, _ = _providers()
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_channel(channel)

    with pytest.raises(ProviderRegistryError) as caught:
        registry.channel(
            SIMULATION_CHANNEL_PROVIDER_ID,
            required_delivery_capability=DeliveryCapability.LIVE_SEND,
        )
    assert caught.value.code == "CHANNEL_DELIVERY_CAPABILITY_MISMATCH"

    with pytest.raises(ProviderRegistryError) as caught:
        registry.search("not-registered")
    assert caught.value.code == "PROVIDER_NOT_REGISTERED"


def test_live_registry_rejects_simulation_providers() -> None:
    search, _, _, _ = _providers()
    registry = ProviderRegistry(execution_mode=ExecutionMode.LIVE)

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_search(search)
    assert caught.value.code == "PROVIDER_MODE_MISMATCH"


class MislabelledDryRunSearch(SimulationSearchProvider):
    def capabilities(self) -> SearchCapabilities:
        original = super().capabilities()
        return SearchCapabilities(
            descriptor=ProviderDescriptor(
                provider_id="mislabelled-search-v1",
                provider_version="provider-contract-v1",
                provider_kind=ProviderKind.SEARCH,
                supported_modes=(ExecutionMode.DRY_RUN,),
                simulation=False,
                network_access=False,
                customer_side_effects=False,
            ),
            authorization_bases=(DataAuthorizationBasis.PUBLIC_CORPORATE,),
            regions=original.regions,
            languages=original.languages,
            supports_fetch=True,
            max_page_size=10,
            retention_days=1,
        )


def test_dry_run_rejects_non_simulation_and_network_capabilities() -> None:
    fixture = build_default_simulation_fixture()
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_search(MislabelledDryRunSearch(fixture))
    assert caught.value.code == "DRY_RUN_REQUIRES_SIMULATION_PROVIDER"


class PublicSimulationPage(SimulationShowraPageProvider):
    def capabilities(self) -> PageCapabilities:
        original = super().capabilities()
        return original.model_copy(update={"supports_public_publish": True})


def test_dry_run_rejects_public_page_capability() -> None:
    fixture = build_default_simulation_fixture()
    clock = simulation_clock_for(fixture)
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_page(PublicSimulationPage(fixture, clock))
    assert caught.value.code == "DRY_RUN_PUBLIC_PAGE_CAPABILITY"


class LiveSendChannel(SimulationChannelProvider):
    def capabilities(self) -> ChannelCapabilities:
        return ChannelCapabilities(
            descriptor=ProviderDescriptor(
                provider_id="live-email-v1",
                provider_version="provider-contract-v1",
                provider_kind=ProviderKind.CHANNEL,
                supported_modes=(ExecutionMode.LIVE,),
                simulation=False,
                network_access=True,
                customer_side_effects=True,
            ),
            delivery_capability=DeliveryCapability.LIVE_SEND,
            official_or_authorized_interface=True,
            requires_human_login=False,
            requires_captcha=False,
            supports_delivery_status=True,
            supports_reply=True,
            supports_unsubscribe=True,
            daily_limit=10,
            regions=("CN-JS",),
            fee_micros_per_send=1,
        )


def test_live_shadow_registry_cannot_load_send_capability() -> None:
    fixture = build_default_simulation_fixture()
    channel = LiveSendChannel(fixture, simulation_clock_for(fixture))
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        live_send_enabled=False,
    )

    with pytest.raises(ProviderRegistryError) as caught:
        registry.register_channel(channel)
    assert caught.value.code == "LIVE_SEND_NOT_ADMITTED"


def test_live_send_switch_is_invalid_outside_live() -> None:
    with pytest.raises(ProviderRegistryError) as caught:
        ProviderRegistry(
            execution_mode=ExecutionMode.DRY_RUN,
            live_send_enabled=True,
        )
    assert caught.value.code == "LIVE_SEND_MODE_MISMATCH"
