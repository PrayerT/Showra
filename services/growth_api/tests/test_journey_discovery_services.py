import pytest

from experiments.models import AutopilotCampaign
from journeys.discovery_services import discover_and_screen_simulation_accounts
from journeys.models import GateOutcome, JourneyStatus, ProspectJourney
from journeys.services import JourneyApplicationError
from providers.contracts import ExecutionMode
from providers.registry import ProviderRegistry
from providers.simulation import (
    SIMULATION_SEARCH_PROVIDER_ID,
    SimulationProviderError,
    SimulationSearchProvider,
    build_default_simulation_fixture,
)
from tests.test_experiment_services import _create, _prepared_graph

pytestmark = pytest.mark.django_db
SCENARIO_ID = "sintera-slice3-journey-v1"


def _campaign(slug: str):
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    created = _create(graph, binding, mandate, hypothesis)
    return graph, created.campaign_id


def _registry(*, sealed: bool = True):
    registry = ProviderRegistry(execution_mode=ExecutionMode.DRY_RUN)
    registry.register_search(
        SimulationSearchProvider(build_default_simulation_fixture(scenario_id=SCENARIO_ID))
    )
    if sealed:
        registry.seal()
    return registry


def test_frozen_search_creates_eight_real_journey_records_through_hard_gates() -> None:
    graph, campaign_id = _campaign("journey-discovery-eight")
    registry = _registry()

    result = discover_and_screen_simulation_accounts(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        registry=registry,
        search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
        provider_scenario_id=SCENARIO_ID,
        operation_key="slice3-discover-eight-v1",
    )
    replay = discover_and_screen_simulation_accounts(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        registry=registry,
        search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
        provider_scenario_id=SCENARIO_ID,
        operation_key="slice3-discover-eight-v1",
    )

    assert result == replay
    assert result.eligible_count == 6
    assert result.excluded_count == 1
    assert result.review_count == 1
    assert ProspectJourney.objects.filter(campaign_id=campaign_id).count() == 8

    excluded = ProspectJourney.objects.get(
        campaign_id=campaign_id,
        normalized_account_key="sim-account-007",
    )
    review = ProspectJourney.objects.get(
        campaign_id=campaign_id,
        normalized_account_key="sim-account-008",
    )
    assert excluded.status == JourneyStatus.EXCLUDED
    assert excluded.account_gate_status == GateOutcome.FAIL
    assert review.status == JourneyStatus.REVIEW
    assert review.account_gate_status == GateOutcome.UNKNOWN
    assert all(
        item.account_match_score == 76
        for item in ProspectJourney.objects.filter(campaign_id=campaign_id)
    )


def test_frozen_search_accepts_formatting_only_account_type_drift() -> None:
    graph, campaign_id = _campaign("journey-discovery-account-type-format")
    mandate = AutopilotCampaign.objects.select_related("mandate").get(id=campaign_id).mandate
    mandate.allowed_account_types = ["电动工具OEM"]
    mandate.save(update_fields=["allowed_account_types", "updated_at"])

    result = discover_and_screen_simulation_accounts(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        registry=_registry(),
        search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
        provider_scenario_id=SCENARIO_ID,
        operation_key="slice3-discover-account-type-format-v1",
    )

    assert result.eligible_count == 6
    assert len(result.journey_ids) == 8


def test_discovery_fails_closed_for_unsealed_registry_or_scenario_mismatch() -> None:
    graph, campaign_id = _campaign("journey-discovery-guards")
    with pytest.raises(JourneyApplicationError, match="PROVIDER_REGISTRY_NOT_SEALED"):
        discover_and_screen_simulation_accounts(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
            registry=_registry(sealed=False),
            search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
            provider_scenario_id=SCENARIO_ID,
            operation_key="slice3-discover-unsealed-v1",
        )
    assert not ProspectJourney.objects.filter(campaign_id=campaign_id).exists()

    with pytest.raises(SimulationProviderError) as error:
        discover_and_screen_simulation_accounts(
            organization_id=graph["organization"].id,
            campaign_id=campaign_id,
            registry=_registry(),
            search_provider_id=SIMULATION_SEARCH_PROVIDER_ID,
            provider_scenario_id="wrong-scenario",
            operation_key="slice3-discover-wrong-scenario-v1",
        )
    assert error.value.code == "SIMULATION_SCENARIO_MISMATCH"
    assert not ProspectJourney.objects.filter(campaign_id=campaign_id).exists()
