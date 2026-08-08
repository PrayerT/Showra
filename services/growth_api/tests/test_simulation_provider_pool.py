from dataclasses import dataclass

import pytest

from growth_runtime.journey_django_port import DjangoJourneyRuntimePortV1
from growth_runtime.journey_django_port_v2 import DjangoProgramJourneyRuntimePortV2
from growth_runtime.simulation_provider_pool import (
    SimulationProviderPoolError,
    TenantScenarioProviderPool,
)
from journeys.slice3_scenario import SINTERA_SLICE3_SCENARIO_ID
from providers.program_fixture_contract import PROGRAM_PROVIDER_SCENARIO_REF_V1


@dataclass(frozen=True)
class _Fixture:
    scenario_id: str


@dataclass(frozen=True)
class _Bundle:
    fixture: _Fixture
    organization_id: str
    runtime_scenario_id: str


def test_pool_constructs_one_bundle_per_organization_and_persisted_scenario() -> None:
    created: list[tuple[str, str]] = []

    def factory(organization_id: str, runtime_scenario_id: str) -> _Bundle:
        created.append((organization_id, runtime_scenario_id))
        return _Bundle(
            fixture=_Fixture(scenario_id="provider-scenario-v1"),
            organization_id=organization_id,
            runtime_scenario_id=runtime_scenario_id,
        )

    pool = TenantScenarioProviderPool[_Bundle](
        provider_scenario_ref="provider-scenario-v1",
        factory=factory,
    )
    first_a = pool.resolve(
        organization_id="organization-a",
        scenario_id="persisted-scenario-a",
        provider_scenario_ref="provider-scenario-v1",
    )
    replay_a = pool.resolve(
        organization_id="organization-a",
        scenario_id="persisted-scenario-a",
        provider_scenario_ref="provider-scenario-v1",
    )
    second_a = pool.resolve(
        organization_id="organization-a",
        scenario_id="persisted-scenario-b",
        provider_scenario_ref="provider-scenario-v1",
    )
    first_b = pool.resolve(
        organization_id="organization-b",
        scenario_id="persisted-scenario-a",
        provider_scenario_ref="provider-scenario-v1",
    )

    assert first_a is replay_a
    assert first_a is not second_a
    assert first_a is not first_b
    assert created == [
        ("organization-a", "persisted-scenario-a"),
        ("organization-a", "persisted-scenario-b"),
        ("organization-b", "persisted-scenario-a"),
    ]
    assert pool.bundle_count == 3


def test_injected_bundle_is_bound_to_one_tenant_scenario() -> None:
    fixed = _Bundle(
        fixture=_Fixture(scenario_id="provider-scenario-v1"),
        organization_id="test-only",
        runtime_scenario_id="test-only",
    )
    pool = TenantScenarioProviderPool[_Bundle](
        provider_scenario_ref="provider-scenario-v1",
        factory=lambda organization_id, runtime_scenario_id: _Bundle(
            fixture=_Fixture(scenario_id="provider-scenario-v1"),
            organization_id=organization_id,
            runtime_scenario_id=runtime_scenario_id,
        ),
        fixed_bundle=fixed,
    )
    assert (
        pool.resolve(
            organization_id="organization-a",
            scenario_id="persisted-scenario-a",
            provider_scenario_ref="provider-scenario-v1",
        )
        is fixed
    )
    with pytest.raises(SimulationProviderPoolError) as caught:
        pool.resolve(
            organization_id="organization-b",
            scenario_id="persisted-scenario-a",
            provider_scenario_ref="provider-scenario-v1",
        )
    assert caught.value.code == "SIMULATION_PROVIDER_TENANT_SCOPE_MISMATCH"


def test_pool_rejects_provider_scenario_drift() -> None:
    pool = TenantScenarioProviderPool[_Bundle](
        provider_scenario_ref="provider-scenario-v1",
        factory=lambda organization_id, runtime_scenario_id: _Bundle(
            fixture=_Fixture(scenario_id="provider-scenario-v1"),
            organization_id=organization_id,
            runtime_scenario_id=runtime_scenario_id,
        ),
    )
    with pytest.raises(SimulationProviderPoolError) as caught:
        pool.resolve(
            organization_id="organization-a",
            scenario_id="persisted-scenario-a",
            provider_scenario_ref="provider-scenario-v2",
        )
    assert caught.value.code == "SIMULATION_PROVIDER_SCENARIO_MISMATCH"


@pytest.mark.parametrize(
    ("port", "provider_scenario_ref"),
    (
        (DjangoJourneyRuntimePortV1(), SINTERA_SLICE3_SCENARIO_ID),
        (DjangoProgramJourneyRuntimePortV2(), PROGRAM_PROVIDER_SCENARIO_REF_V1),
    ),
)
def test_shared_worker_port_resolves_distinct_bundles_per_tenant(
    port,
    provider_scenario_ref: str,
) -> None:
    first_a = port._providers_for(
        organization_id="00000000-0000-0000-0000-00000000000a",
        scenario_id="10000000-0000-0000-0000-00000000000a",
        provider_scenario_ref=provider_scenario_ref,
    )
    replay_a = port._providers_for(
        organization_id="00000000-0000-0000-0000-00000000000a",
        scenario_id="10000000-0000-0000-0000-00000000000a",
        provider_scenario_ref=provider_scenario_ref,
    )
    first_b = port._providers_for(
        organization_id="00000000-0000-0000-0000-00000000000b",
        scenario_id="10000000-0000-0000-0000-00000000000b",
        provider_scenario_ref=provider_scenario_ref,
    )

    assert first_a is replay_a
    assert first_a is not first_b
    assert first_a.channel is not first_b.channel
    assert first_a.page is not first_b.page
    assert first_a.event is not first_b.event
    assert first_a.fixture.scenario_id == first_b.fixture.scenario_id
    assert first_a.fixture.accounts[0].endpoint.endpoint_id == (
        first_b.fixture.accounts[0].endpoint.endpoint_id
    )
