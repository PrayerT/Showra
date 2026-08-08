from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from importlib import import_module
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.db import (
    DatabaseError,
    IntegrityError,
    close_old_connections,
    connection,
    connections,
    transaction,
)
from django.utils import timezone

from experiments.graduation_services import (
    ExperimentGraduationResult,
    GraduationServiceError,
    graduate_dry_run_experiment,
)
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
    SimulationClockCheckpoint,
)
from journeys import preparation_services as journey_preparation_services
from journeys import slice3_scenario
from journeys.slice3_scenario import (
    Slice3ProviderBundle,
    _ingest_frozen_events,
    discover_and_screen_sintera_slice3,
    prepare_and_deliver_sintera_slice3,
)
from portfolio.contracts import canonical_sha256 as portfolio_sha256
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.contracts import (
    ChannelEndpoint,
    ProviderEvent,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.contracts import (
    canonical_sha256 as provider_sha256,
)
from providers.registry import ProviderRegistry
from providers.simulation import (
    SimulationAccountFixture,
    SimulationChannelProvider,
    SimulationEventProvider,
    SimulationFixtureBundle,
    SimulationSearchProvider,
    SimulationShowraPageProvider,
    simulation_clock_for,
)
from teams.models import GrowthMandate
from tests import test_sintera_slice3_scenario as sintera_scenario_tests
from tests.test_graduation_decision_models import _decision_kwargs, _prepared_experiment
from tests.test_graduation_services import _completed_subject
from tests.test_sintera_slice3_scenario import _subject

pytestmark = pytest.mark.django_db(transaction=True)


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only graduation locking and trigger contract")


def _graduate_after_barrier(
    *,
    barrier: Barrier,
    organization_id,
    experiment_id,
    operation_key: str,
    evaluation_at,
) -> ExperimentGraduationResult:
    """Run one command on a thread-owned connection after both contenders are ready."""

    close_old_connections()
    try:
        barrier.wait(timeout=10)
        return graduate_dry_run_experiment(
            organization_id=organization_id,
            experiment_id=experiment_id,
            operation_key=operation_key,
            evaluation_at=evaluation_at,
        )
    finally:
        connections.close_all()


def _growth_program_candidate(experiment, *, started_at) -> GrowthProgram:
    return GrowthProgram(
        organization_id=experiment.organization_id,
        execution_mode=experiment.execution_mode,
        correlation_id=experiment.correlation_id,
        simulation=experiment.simulation,
        scenario_id=experiment.scenario_id,
        team_id=experiment.team_id,
        mandate_id=experiment.mandate_id,
        mandate_version=experiment.mandate_version,
        source_experiment_id=experiment.id,
        hypothesis_id=experiment.hypothesis_id,
        product_snapshot_id=experiment.product_snapshot_id,
        runtime_binding_id=experiment.runtime_binding_id,
        activation_epoch=experiment.activation_epoch,
        binding_generation=experiment.binding_generation,
        version=1,
        validated_playbook={"schema_version": "test-playbook.v1"},
        program_budget_cap=Decimal("100.00"),
        daily_delivery_limit=1,
        max_active_campaigns=1,
        revalidation_rules={"schema_version": "test-revalidation.v1"},
        status=GrowthProgramStatus.RAMPING,
        started_at=started_at,
        last_validated_at=started_at,
    )


def _constraint(model, name: str):
    return next(item for item in model._meta.constraints if item.name == name)


@contextmanager
def _parallel_experiment_fixture_window():
    """Relax Demo's single-experiment indexes only for the capacity race fixture.

    Production keeps these indexes.  The test temporarily models the already
    specified future state where multiple eligible Experiments may contend for
    one Program slot; the service's binding-first lock must remain sufficient.
    """

    experiment_constraint = _constraint(MarketExperiment, "exp_one_sim_active")
    hypothesis_constraint = _constraint(
        ProductMarketHypothesis,
        "portfolio_one_sim_selected_hyp",
    )
    with connection.schema_editor() as schema_editor:
        schema_editor.remove_constraint(MarketExperiment, experiment_constraint)
        schema_editor.remove_constraint(ProductMarketHypothesis, hypothesis_constraint)
    try:
        yield
    finally:
        # Keep teardown recoverable if setup/assertion failed before graduation
        # reduced both partial-unique scopes back to one open row.
        open_experiments = list(
            MarketExperiment.objects.filter(
                simulation=True,
                status__in=[
                    MarketExperimentStatus.PLANNED,
                    MarketExperimentStatus.READY,
                    MarketExperimentStatus.RUNNING,
                    MarketExperimentStatus.EVALUATING,
                    MarketExperimentStatus.PAUSED,
                    MarketExperimentStatus.REVIEW,
                ],
            ).order_by("created_at", "id")
        )
        for stale in open_experiments[1:]:
            MarketExperiment.objects.filter(id=stale.id).update(
                status=MarketExperimentStatus.CANCELLED,
                completed_at=timezone.now(),
            )
        open_hypotheses = list(
            ProductMarketHypothesis.objects.filter(
                simulation=True,
                status__in=[
                    ProductMarketHypothesisStatus.SELECTED,
                    ProductMarketHypothesisStatus.TESTING,
                ],
            ).order_by("created_at", "id")
        )
        for stale in open_hypotheses[1:]:
            ProductMarketHypothesis.objects.filter(id=stale.id).update(
                status=ProductMarketHypothesisStatus.INCONCLUSIVE
            )
        with connection.schema_editor() as schema_editor:
            schema_editor.add_constraint(ProductMarketHypothesis, hypothesis_constraint)
            schema_editor.add_constraint(MarketExperiment, experiment_constraint)


def _offset_provider_bundle(providers: Slice3ProviderBundle) -> Slice3ProviderBundle:
    """Create a second frozen ledger with accounts 009-016, never real contacts."""

    # Both contenders are bound to the same immutable Scenario timeline.  The
    # second ledger varies account/result/event identities, not clock origin.
    second_origin = providers.fixture.origin
    account_key_map: dict[str, str] = {}
    accounts: list[SimulationAccountFixture] = []
    for index, item in enumerate(providers.fixture.accounts, start=9):
        suffix = f"{index:03d}"
        account_key = f"sim-account-{suffix}"
        account_key_map[item.account.account_key] = account_key
        source_ref = f"sim-source-{suffix}"
        source_document = item.source_document.model_copy(update={"source_ref": source_ref})
        source = item.account.source_refs[0].model_copy(
            update={
                "source_ref": source_ref,
                "source_uri": f"simulation://accounts/{account_key}",
                "content_hash": source_document.content_hash,
            }
        )
        account = item.account.model_copy(
            update={
                "result_ref": f"sim-result-{suffix}",
                "account_key": account_key,
                "website": f"https://{account_key}.example.invalid",
                "source_refs": (source,),
            }
        )
        endpoint_values = item.endpoint.model_dump(mode="python", exclude={"content_hash"})
        endpoint_values.update(
            {
                "endpoint_id": f"sim-endpoint-{suffix}",
                "account_key": account_key,
                "normalized_endpoint": f"procurement+{suffix}@example.invalid",
                "source_ref": source_ref,
            }
        )
        endpoint = ChannelEndpoint(
            **endpoint_values,
            content_hash=provider_sha256(endpoint_values),
        )
        accounts.append(
            SimulationAccountFixture(
                account=account,
                source_document=source_document,
                endpoint=endpoint,
                search_terms=item.search_terms,
                stable_labels=item.stable_labels,
            )
        )

    events: list[ProviderEvent] = []
    for event in providers.fixture.events:
        values = event.model_dump(mode="python", exclude={"content_hash"})
        account_key = account_key_map[event.account_key]
        suffix = account_key.removeprefix("sim-account-")
        values.update(
            {
                "event_id": f"sim-event-capacity-{event.event_id}",
                "account_key": account_key,
                "journey_ref": f"sim-journey-{suffix}",
                "occurred_at": event.occurred_at,
            }
        )
        events.append(ProviderEvent(**values, content_hash=provider_sha256(values)))

    fixture = SimulationFixtureBundle(
        scenario_id=providers.fixture.scenario_id,
        seed=providers.fixture.seed,
        origin=second_origin,
        accounts=tuple(accounts),
        events=tuple(events),
    )
    clock = simulation_clock_for(fixture)
    search = SimulationSearchProvider(fixture)
    page = SimulationShowraPageProvider(fixture, clock)
    # Channel receipts are projected from the same immutable Scenario clock;
    # only account and event identities differ between the two ledgers.
    delivery_clock = simulation_clock_for(
        fixture.model_copy(update={"origin": providers.fixture.origin})
    )
    channel = SimulationChannelProvider(fixture, delivery_clock)
    channel_capabilities = channel.capabilities()
    channel.capabilities = lambda: channel_capabilities.model_copy(update={"daily_limit": 12})
    event = SimulationEventProvider(fixture)
    registry = ProviderRegistry(execution_mode=ProviderExecutionMode.DRY_RUN)
    registry.register_search(search)
    registry.register_page(page)
    registry.register_channel(channel)
    registry.register_event(event)
    registry.seal()
    return Slice3ProviderBundle(
        fixture=fixture,
        clock=clock,
        registry=registry,
        search=search,
        page=page,
        channel=channel,
        event=event,
    )


def _first_capacity_experiment(slug: str, monkeypatch):
    create_experiment = sintera_scenario_tests.create_dry_run_experiment_campaign

    def create_with_two_ledger_daily_capacity(**kwargs):
        GrowthMandate.objects.filter(id=kwargs["mandate_id"]).update(daily_delivery_limit=12)
        kwargs["daily_delivery_limit"] = 12
        return create_experiment(**kwargs)

    monkeypatch.setattr(
        sintera_scenario_tests,
        "create_dry_run_experiment_campaign",
        create_with_two_ledger_daily_capacity,
    )
    graph, campaign_id, providers = _subject(slug)
    campaign = AutopilotCampaign.objects.get(id=campaign_id)
    experiment = campaign.experiment
    mandate = experiment.mandate
    assert mandate.daily_delivery_limit == 12
    assert experiment.daily_delivery_limit == 12
    channel_capabilities = providers.channel.capabilities()
    monkeypatch.setattr(
        providers.channel,
        "capabilities",
        lambda: channel_capabilities.model_copy(update={"daily_limit": 12}),
    )
    monkeypatch.setattr(
        journey_preparation_services,
        "timezone",
        SimpleNamespace(now=lambda: providers.fixture.origin),
    )
    delivery_clock = simulation_clock_for(providers.fixture)
    providers.channel._clock = delivery_clock
    discovery = discover_and_screen_sintera_slice3(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    delivery = prepare_and_deliver_sintera_slice3(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        providers=providers,
    )
    event_ids = _ingest_frozen_events(campaign=campaign, providers=providers)
    mandate.allow_auto_promote = True
    mandate.save(update_fields=["allow_auto_promote", "updated_at"])
    assert discovery.eligible_count == 6
    assert delivery.delivered_count == 6
    assert len(event_ids) == 6
    assert providers.external_side_effect_count == 0
    evaluation_at = (
        SimulationClockCheckpoint.objects.filter(experiment=experiment)
        .order_by("-checkpoint_at", "-checkpoint_version")
        .values_list("checkpoint_at", flat=True)
        .first()
    )
    assert evaluation_at is not None
    return graph, providers, experiment, mandate, evaluation_at


def _second_experiment_ledger(
    *,
    first: MarketExperiment,
    providers: Slice3ProviderBundle,
    monkeypatch,
) -> tuple[MarketExperiment, object, Slice3ProviderBundle]:
    first_hypothesis = first.hypothesis
    second_hypothesis = ProductMarketHypothesis.objects.create(
        organization_id=first_hypothesis.organization_id,
        execution_mode=first_hypothesis.execution_mode,
        correlation_id=first_hypothesis.correlation_id,
        simulation=first_hypothesis.simulation,
        scenario_id=first_hypothesis.scenario_id,
        team_id=first_hypothesis.team_id,
        mandate_id=first_hypothesis.mandate_id,
        mandate_version=first_hypothesis.mandate_version,
        portfolio_snapshot_id=first_hypothesis.portfolio_snapshot_id,
        product_snapshot_id=first_hypothesis.product_snapshot_id,
        product_promotion_assessment_id=first_hypothesis.product_promotion_assessment_id,
        application_scenario=f"{first_hypothesis.application_scenario} / capacity contender",
        downstream_industry=first_hypothesis.downstream_industry,
        target_account_type=first_hypothesis.target_account_type,
        geographic_region=first_hypothesis.geographic_region,
        preferred_channel=first_hypothesis.preferred_channel,
        value_proposition=first_hypothesis.value_proposition,
        conversion_action=first_hypothesis.conversion_action,
        supporting_evidence=first_hypothesis.supporting_evidence,
        assumptions=first_hypothesis.assumptions,
        unknowns=first_hypothesis.unknowns,
        risks=first_hypothesis.risks,
        product_market_gates=first_hypothesis.product_market_gates,
        product_market_score=first_hypothesis.product_market_score,
        score_version=first_hypothesis.score_version,
        selection_rationale={"fixture": "program-capacity-contender"},
        confidence=first_hypothesis.confidence,
        status=ProductMarketHypothesisStatus.TESTING,
        version=1,
        stale_reason_codes=[],
        source_artifact_ids=first_hypothesis.source_artifact_ids,
        content_hash=portfolio_sha256(
            {
                "source_hypothesis_id": str(first_hypothesis.id),
                "fixture": "program-capacity-contender",
            }
        ),
    )
    second_fingerprint = portfolio_sha256(
        {
            "source_experiment_id": str(first.id),
            "fixture": "program-capacity-contender",
        }
    )
    second = MarketExperiment(
        organization_id=first.organization_id,
        execution_mode=first.execution_mode,
        correlation_id=first.correlation_id,
        simulation=first.simulation,
        scenario_id=first.scenario_id,
        team_id=first.team_id,
        mandate_id=first.mandate_id,
        mandate_version=first.mandate_version,
        hypothesis=second_hypothesis,
        product_snapshot_id=first.product_snapshot_id,
        runtime_binding_id=first.runtime_binding_id,
        activation_epoch=first.activation_epoch,
        binding_generation=first.binding_generation,
        operation_key="experiment:program-capacity-contender:v1",
        request_fingerprint=second_fingerprint,
        version=1,
        experiment_budget=first.experiment_budget,
        target_sample_size=first.target_sample_size,
        daily_delivery_limit=first.daily_delivery_limit,
        success_criteria=first.success_criteria,
        stop_conditions=first.stop_conditions,
        started_at=first.started_at,
        evaluation_due_at=first.evaluation_due_at,
        statistics={},
        status=MarketExperimentStatus.RUNNING,
    )
    MarketExperiment.objects.bulk_create([second])
    first_campaign = AutopilotCampaign.objects.get(experiment=first)
    campaign = AutopilotCampaign.objects.create(
        organization_id=first.organization_id,
        execution_mode=first.execution_mode,
        correlation_id=first.correlation_id,
        simulation=first.simulation,
        scenario_id=first.scenario_id,
        team_id=first.team_id,
        mandate_id=first.mandate_id,
        mandate_version=first.mandate_version,
        hypothesis=second_hypothesis,
        experiment=second,
        growth_program=None,
        product_snapshot_id=first.product_snapshot_id,
        runtime_binding_id=first.runtime_binding_id,
        activation_epoch=first.activation_epoch,
        binding_generation=first.binding_generation,
        operation_key="campaign:program-capacity-contender:v1",
        request_fingerprint=second_fingerprint,
        version=1,
        batch_ordinal=1,
        execution_plan=first_campaign.execution_plan,
        target_count=first_campaign.target_count,
        budget_cap=first_campaign.budget_cap,
        status=AutopilotCampaignStatus.RUNNING,
        started_at=first_campaign.started_at,
        statistics={},
    )
    second_providers = _offset_provider_bundle(providers)
    second_send_keys = tuple(f"sim-account-{index:03d}" for index in range(9, 15))
    monkeypatch.setattr(
        slice3_scenario,
        "SINTERA_SLICE3_SEND_ACCOUNT_KEYS",
        second_send_keys,
    )
    monkeypatch.setattr(
        journey_preparation_services,
        "timezone",
        SimpleNamespace(now=lambda: second_providers.fixture.origin),
    )
    discovery = discover_and_screen_sintera_slice3(
        organization_id=first.organization_id,
        campaign_id=campaign.id,
        providers=second_providers,
    )
    delivery = prepare_and_deliver_sintera_slice3(
        organization_id=first.organization_id,
        campaign_id=campaign.id,
        providers=second_providers,
    )
    event_ids = _ingest_frozen_events(campaign=campaign, providers=second_providers)
    assert discovery.eligible_count == 6
    assert delivery.delivered_count == 6
    assert len(event_ids) == 6
    assert second_providers.external_side_effect_count == 0
    evaluation_at = (
        SimulationClockCheckpoint.objects.filter(experiment=second)
        .order_by("-checkpoint_at", "-checkpoint_version")
        .values_list("checkpoint_at", flat=True)
        .first()
    )
    assert evaluation_at is not None
    return second, evaluation_at, second_providers


def test_same_operation_concurrently_creates_one_decision_and_one_program() -> None:
    _require_postgresql()
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-postgres-same-operation"
    )
    command = {
        "organization_id": graph["organization"].id,
        "experiment_id": experiment.id,
        "operation_key": "graduation:postgres:same-operation:v1",
        "evaluation_at": evaluation_at,
    }
    barrier = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(_graduate_after_barrier, barrier=barrier, **command) for _ in range(2)
        ]
        results = [future.result(timeout=30) for future in futures]

    assert sorted(result.created for result in results) == [False, True]
    assert len({result.graduation_decision_id for result in results}) == 1
    assert len({result.growth_program_id for result in results}) == 1
    assert all(result.growth_program_id is not None for result in results)
    assert GraduationDecision.objects.filter(experiment=experiment).count() == 1
    assert GrowthProgram.objects.filter(source_experiment=experiment).count() == 1
    assert providers.external_side_effect_count == 0


def test_different_operations_concurrently_allow_exactly_one_winner() -> None:
    _require_postgresql()
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-postgres-different-operations"
    )
    barrier = Barrier(2)

    def contend(operation_key: str):
        try:
            return _graduate_after_barrier(
                barrier=barrier,
                organization_id=graph["organization"].id,
                experiment_id=experiment.id,
                operation_key=operation_key,
                evaluation_at=evaluation_at,
            )
        except GraduationServiceError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(contend, "graduation:postgres:contender-a:v1"),
            executor.submit(contend, "graduation:postgres:contender-b:v1"),
        ]
        outcomes = [future.result(timeout=30) for future in futures]

    winners = [item for item in outcomes if isinstance(item, ExperimentGraduationResult)]
    losers = [item for item in outcomes if isinstance(item, GraduationServiceError)]
    assert len(winners) == 1
    assert winners[0].created is True
    assert len(losers) == 1
    assert losers[0].reason_code in {
        "GRADUATION_ALREADY_DECIDED",
        "GRADUATION_OPERATION_KEY_REUSED",
    }
    assert GraduationDecision.objects.filter(experiment=experiment).count() == 1
    assert GrowthProgram.objects.filter(source_experiment=experiment).count() == 1
    assert providers.external_side_effect_count == 0


def test_two_eligible_experiments_compete_for_the_last_program_slot(
    monkeypatch,
) -> None:
    _require_postgresql()
    with _parallel_experiment_fixture_window():
        graph, providers, first, mandate, first_evaluation_at = _first_capacity_experiment(
            "graduation-postgres-program-capacity",
            monkeypatch,
        )
        assert mandate.max_active_programs == 1
        assert not GrowthProgram.objects.filter(
            team=first.team,
            execution_mode=first.execution_mode,
        ).exists()
        second, second_evaluation_at, second_providers = _second_experiment_ledger(
            first=first,
            providers=providers,
            monkeypatch=monkeypatch,
        )
        original_full_clean = MarketExperiment.full_clean

        def validate_with_parallel_fixture(
            instance,
            exclude=None,
            validate_unique=True,
            validate_constraints=True,
        ):
            return original_full_clean(
                instance,
                exclude=exclude,
                validate_unique=validate_unique,
                validate_constraints=False,
            )

        monkeypatch.setattr(MarketExperiment, "full_clean", validate_with_parallel_fixture)
        barrier = Barrier(2)
        commands = (
            {
                "organization_id": graph["organization"].id,
                "experiment_id": first.id,
                "operation_key": "graduation:postgres:program-capacity-a:v1",
                "evaluation_at": first_evaluation_at,
            },
            {
                "organization_id": graph["organization"].id,
                "experiment_id": second.id,
                "operation_key": "graduation:postgres:program-capacity-b:v1",
                "evaluation_at": second_evaluation_at,
            },
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_graduate_after_barrier, barrier=barrier, **command)
                for command in commands
            ]
            results = [future.result(timeout=60) for future in futures]

        assert sorted(result.decision.value for result in results) == ["PROMOTE", "REVIEW"], [
            (result.decision.value, result.reason_codes) for result in results
        ]
        promoted = next(result for result in results if result.decision.value == "PROMOTE")
        rejected = next(result for result in results if result.decision.value == "REVIEW")
        assert promoted.growth_program_id is not None
        assert rejected.growth_program_id is None
        assert rejected.reason_codes == ("PROGRAM_CAPACITY_UNAVAILABLE",)
        assert (
            GrowthProgram.objects.filter(
                team=first.team,
                execution_mode=first.execution_mode,
            ).count()
            == 1
        )
        assert (
            GraduationDecision.objects.filter(
                experiment_id__in=[first.id, second.id],
                decision=GraduationDecisionType.PROMOTE,
            ).count()
            == 1
        )
        assert (
            GraduationDecision.objects.filter(
                experiment_id__in=[first.id, second.id],
                decision=GraduationDecisionType.REVIEW,
                reason_codes=["PROGRAM_CAPACITY_UNAVAILABLE"],
            ).count()
            == 1
        )
        first.refresh_from_db()
        second.refresh_from_db()
        assert {first.status, second.status} == {
            MarketExperimentStatus.PROMOTED,
            MarketExperimentStatus.REVIEW,
        }
        assert providers.external_side_effect_count == 0
        assert second_providers.external_side_effect_count == 0


def test_database_trigger_rejects_service_decision_update_and_delete_with_recovery() -> None:
    _require_postgresql()
    graph, providers, experiment, _mandate, evaluation_at = _completed_subject(
        "graduation-postgres-immutable-recovery"
    )
    result = graduate_dry_run_experiment(
        organization_id=graph["organization"].id,
        experiment_id=experiment.id,
        operation_key="graduation:postgres:immutable-recovery:v1",
        evaluation_at=evaluation_at,
    )
    decision = GraduationDecision.objects.get(id=result.graduation_decision_id)
    original_evidence = decision.evidence_summary

    with transaction.atomic():
        with (
            pytest.raises(DatabaseError, match="GraduationDecision is immutable"),
            transaction.atomic(),
        ):
            GraduationDecision.objects.filter(id=decision.id).update(
                evidence_summary={"tampered": True}
            )

        assert transaction.get_rollback() is False
        decision.refresh_from_db()
        assert decision.evidence_summary == original_evidence

        with (
            pytest.raises(DatabaseError, match="GraduationDecision is immutable"),
            transaction.atomic(),
        ):
            GraduationDecision.objects.filter(id=decision.id).delete()

        assert transaction.get_rollback() is False
        assert GraduationDecision.objects.filter(id=decision.id).exists()
        assert GrowthProgram.objects.filter(source_experiment=experiment).count() == 1

    decision.refresh_from_db()
    assert decision.evidence_summary == original_evidence
    assert providers.external_side_effect_count == 0


@pytest.mark.parametrize(
    "missing_proof",
    [
        "PROMOTED_EXPERIMENT",
        "VALIDATED_HYPOTHESIS",
        "GRADUATION_DECISION",
        "PROMOTE_DECISION",
    ],
)
def test_growth_program_trigger_rejects_incomplete_promotion_proof(missing_proof: str) -> None:
    _require_postgresql()
    experiment = _prepared_experiment(f"program-proof-{missing_proof.lower().replace('_', '-')}")
    if missing_proof != "GRADUATION_DECISION":
        decision_kind = (
            GraduationDecisionType.STOP
            if missing_proof == "PROMOTE_DECISION"
            else GraduationDecisionType.PROMOTE
        )
        GraduationDecision.objects.create(**_decision_kwargs(experiment, decision_kind))

    now = timezone.now()
    if missing_proof != "PROMOTED_EXPERIMENT":
        MarketExperiment.objects.filter(id=experiment.id).update(
            status=MarketExperimentStatus.PROMOTED,
            completed_at=now,
        )
    if missing_proof != "VALIDATED_HYPOTHESIS":
        ProductMarketHypothesis.objects.filter(id=experiment.hypothesis_id).update(
            status=ProductMarketHypothesisStatus.VALIDATED
        )

    candidate = _growth_program_candidate(experiment, started_at=now)
    with (
        pytest.raises(IntegrityError, match="GrowthProgram promotion proof mismatch"),
        transaction.atomic(),
    ):
        GrowthProgram.objects.bulk_create([candidate])

    assert not GrowthProgram.objects.filter(source_experiment=experiment).exists()


def test_growth_program_guard_reverse_executes_and_transactionally_restores_forward_guard() -> None:
    _require_postgresql()
    migration = import_module("experiments.migrations.0003_growth_program_promotion_guard")
    schema_editor = SimpleNamespace(connection=connection)

    def function_definition() -> str:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_get_functiondef("
                "'public.growth_enforce_growth_program_scope()'::regprocedure)"
            )
            row = cursor.fetchone()
        assert row is not None
        return row[0]

    assert "source.status = 'PROMOTED'" in function_definition()
    with transaction.atomic():
        migration.restore_initial_growth_program_scope(None, schema_editor)
        restored = function_definition()
        assert "source.status = 'PROMOTED'" not in restored
        assert "experiments_graduationdecision" not in restored
        transaction.set_rollback(True)

    strengthened = function_definition()
    assert "source.status = 'PROMOTED'" in strengthened
    assert "graduation.decision = 'PROMOTE'" in strengthened
