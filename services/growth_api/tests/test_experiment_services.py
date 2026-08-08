from __future__ import annotations

from datetime import UTC, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    GraduationDecision,
    GraduationDecisionActor,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from experiments.services import (
    ExperimentCreationError,
    _request_fingerprint,
    create_dry_run_experiment_campaign,
)
from organizations.models import Organization
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from team_runtime.models import ExecutionProfile, RuntimeObservedState, TeamRuntimeBinding
from teams.models import ExecutionMode, GrowthMandate
from tests.test_hypothesis_application_services import _application_graph, _apply

pytestmark = pytest.mark.django_db


def _prepared_graph(slug: str):
    graph = _application_graph(slug)
    result = _apply(graph)
    hypothesis = ProductMarketHypothesis.objects.get(id=result.selected_hypothesis_id)
    team_run = graph["team_run"]
    binding = team_run.runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    mandate = team_run.mandate
    mandate.allow_auto_create_experiment = True
    mandate.daily_delivery_limit = 10
    mandate.total_budget = Decimal("500.00")
    mandate.experiment_budget_cap = Decimal("100.00")
    mandate.program_budget_cap = Decimal("300.00")
    mandate.effective_from = graph["scenario"].clock_origin
    mandate.save(
        update_fields=[
            "allow_auto_create_experiment",
            "daily_delivery_limit",
            "total_budget",
            "experiment_budget_cap",
            "program_budget_cap",
            "effective_from",
            "updated_at",
        ]
    )
    graph["evaluation_due_at"] = graph["scenario"].clock_origin + timedelta(days=7)
    return graph, binding, mandate, hypothesis


def _creation_kwargs(
    graph,
    binding,
    mandate,
    hypothesis,
    *,
    operation_key: str = "experiment:1",
):
    return {
        "organization_id": graph["organization"].id,
        "team_id": graph["team"].id,
        "runtime_binding_id": binding.id,
        "mandate_id": mandate.id,
        "hypothesis_id": hypothesis.id,
        "operation_key": operation_key,
        "experiment_budget": Decimal("80.00"),
        "target_sample_size": 10,
        "daily_delivery_limit": 5,
        "success_criteria": {"minimum_deliveries": 5, "qualified_outcomes": 1},
        "stop_conditions": {"complaints": 1, "claim_violations": 1},
        "evaluation_due_at": graph["evaluation_due_at"],
        "execution_plan": {
            "provider_profile": "OFFLINE_REPLAY",
            "channel": "CORPORATE_EMAIL",
        },
        "target_count": 10,
        "campaign_budget_cap": Decimal("80.00"),
    }


def _create(graph, binding, mandate, hypothesis, *, operation_key: str = "experiment:1"):
    return create_dry_run_experiment_campaign(
        **_creation_kwargs(
            graph,
            binding,
            mandate,
            hypothesis,
            operation_key=operation_key,
        )
    )


def test_create_dry_run_experiment_campaign_is_atomic_and_idempotent() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-create")

    created = _create(graph, binding, mandate, hypothesis)
    replay = _create(graph, binding, mandate, hypothesis)

    experiment = MarketExperiment.objects.get(id=created.experiment_id)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    hypothesis.refresh_from_db()
    assert created.created is True
    assert replay.created is False
    assert replay.experiment_id == created.experiment_id
    assert replay.campaign_id == created.campaign_id
    assert MarketExperiment.objects.count() == 1
    assert AutopilotCampaign.objects.count() == 1
    assert experiment.status == MarketExperimentStatus.RUNNING
    assert campaign.status == "RUNNING"
    assert campaign.experiment_id == experiment.id
    assert campaign.growth_program_id is None
    assert hypothesis.status == ProductMarketHypothesisStatus.TESTING


def test_creation_fails_closed_before_any_domain_transition() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-inactive-binding")
    binding.observed_state = RuntimeObservedState.STARTING
    binding.save(update_fields=["observed_state", "updated_at"])

    with pytest.raises(
        ExperimentCreationError,
        match="RUNTIME_BINDING_NOT_OFFLINE_REPLAY",
    ):
        _create(graph, binding, mandate, hypothesis)

    hypothesis.refresh_from_db()
    assert hypothesis.status == ProductMarketHypothesisStatus.SELECTED
    assert not MarketExperiment.objects.exists()
    assert not AutopilotCampaign.objects.exists()


def test_operation_key_reuse_with_changed_inputs_is_blocked() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-key-reuse")
    _create(graph, binding, mandate, hypothesis)

    with pytest.raises(ExperimentCreationError, match="EXPERIMENT_OPERATION_KEY_REUSED"):
        create_dry_run_experiment_campaign(
            organization_id=graph["organization"].id,
            team_id=graph["team"].id,
            runtime_binding_id=binding.id,
            mandate_id=mandate.id,
            hypothesis_id=hypothesis.id,
            operation_key="experiment:1",
            experiment_budget=Decimal("79.00"),
            target_sample_size=10,
            daily_delivery_limit=5,
            success_criteria={"minimum_deliveries": 5},
            stop_conditions={"complaints": 1},
            evaluation_due_at=timezone.now() + timedelta(days=7),
            execution_plan={"provider_profile": "OFFLINE_REPLAY"},
            target_count=10,
        )


def test_frozen_decision_clock_survives_wall_clock_past_evaluation_due(monkeypatch) -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-frozen-clock")
    origin = graph["scenario"].clock_origin
    GrowthMandate.objects.filter(id=mandate.id).update(effective_from=origin)
    mandate.refresh_from_db()
    kwargs = _creation_kwargs(graph, binding, mandate, hypothesis)
    kwargs.update(
        decision_at=origin,
        evaluation_due_at=origin + timedelta(days=7),
    )
    monkeypatch.setattr(
        "experiments.services.timezone.now",
        lambda: origin + timedelta(days=30),
    )

    created = create_dry_run_experiment_campaign(**kwargs)
    monkeypatch.setattr(
        "experiments.services.timezone.now",
        lambda: origin + timedelta(days=60),
    )
    replay = create_dry_run_experiment_campaign(**kwargs)

    experiment = MarketExperiment.objects.get(id=created.experiment_id)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    assert replay.created is False
    assert experiment.started_at == origin
    assert campaign.started_at == origin
    assert experiment.evaluation_due_at == origin + timedelta(days=7)


def test_explicit_decision_clock_rejects_wrong_clock_and_non_replay_mode() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-clock-fence")
    origin = graph["scenario"].clock_origin
    kwargs = _creation_kwargs(graph, binding, mandate, hypothesis)
    kwargs.update(
        decision_at=origin + timedelta(seconds=1),
        evaluation_due_at=origin + timedelta(days=7),
    )
    with pytest.raises(ExperimentCreationError, match="EXPERIMENT_DECISION_CLOCK_MISMATCH"):
        create_dry_run_experiment_campaign(**kwargs)

    TeamRuntimeBinding.objects.filter(id=binding.id).update(
        execution_mode=ExecutionMode.SANDBOX,
        execution_profile=ExecutionProfile.SANDBOX_CONTROLLED,
    )
    kwargs["decision_at"] = origin
    with pytest.raises(ExperimentCreationError, match="EXPERIMENT_DECISION_CLOCK_NOT_ALLOWED"):
        create_dry_run_experiment_campaign(**kwargs)


def test_legacy_v1_fingerprint_replays_but_still_rejects_changed_inputs() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-legacy-v1")
    kwargs = _creation_kwargs(graph, binding, mandate, hypothesis)
    created = create_dry_run_experiment_campaign(**kwargs)
    legacy_fingerprint = _request_fingerprint(
        {
            "schema_version": "dry-run-experiment-campaign.v1",
            "organization_id": str(kwargs["organization_id"]),
            "team_id": str(kwargs["team_id"]),
            "runtime_binding_id": str(kwargs["runtime_binding_id"]),
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "scenario_id": str(binding.scenario_id),
            "mandate_id": str(kwargs["mandate_id"]),
            "mandate_version": mandate.version,
            "hypothesis_id": str(kwargs["hypothesis_id"]),
            "product_snapshot_id": str(hypothesis.product_snapshot_id),
            "operation_key": kwargs["operation_key"],
            "experiment_version": 1,
            "campaign_version": 1,
            "experiment_budget": "80.00",
            "campaign_budget_cap": "80.00",
            "target_sample_size": 10,
            "daily_delivery_limit": 5,
            "target_count": 10,
            "success_criteria": kwargs["success_criteria"],
            "stop_conditions": kwargs["stop_conditions"],
            "evaluation_due_at": kwargs["evaluation_due_at"].astimezone(UTC).isoformat(),
            "execution_plan": kwargs["execution_plan"],
        }
    )
    MarketExperiment.objects.filter(id=created.experiment_id).update(
        request_fingerprint=legacy_fingerprint
    )
    AutopilotCampaign.objects.filter(id=created.campaign_id).update(
        request_fingerprint=legacy_fingerprint
    )

    replay = create_dry_run_experiment_campaign(**kwargs)
    assert replay.created is False

    changed = dict(kwargs)
    changed["experiment_budget"] = Decimal("79.00")
    with pytest.raises(ExperimentCreationError, match="EXPERIMENT_OPERATION_KEY_REUSED"):
        create_dry_run_experiment_campaign(**changed)


def test_execution_context_is_immutable_and_campaign_parent_is_xor() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-context")
    created = _create(graph, binding, mandate, hypothesis)
    experiment = MarketExperiment.objects.get(id=created.experiment_id)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)

    experiment.execution_mode = ExecutionMode.SANDBOX
    with pytest.raises(ValidationError, match="immutable"):
        experiment.save()

    campaign.experiment = None
    with pytest.raises(ValidationError, match="exactly one"):
        campaign.full_clean()
    with pytest.raises(IntegrityError), transaction.atomic():
        AutopilotCampaign.objects.filter(id=campaign.id).update(experiment=None)


def test_cross_tenant_lineage_is_rejected() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-tenant")
    created = _create(graph, binding, mandate, hypothesis)
    other = Organization.objects.create(name="Other Supplier", slug="other-supplier")
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    campaign.organization = other

    with pytest.raises(ValidationError, match="same organization|immutable"):
        campaign.full_clean()


def test_database_allows_only_one_open_experiment_per_mode_scenario() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("experiment-one-open")
    created = _create(graph, binding, mandate, hypothesis)
    source = MarketExperiment.objects.get(id=created.experiment_id)
    duplicate = MarketExperiment(
        organization=source.organization,
        execution_mode=source.execution_mode,
        correlation_id=source.correlation_id,
        simulation=source.simulation,
        scenario=source.scenario,
        team=source.team,
        mandate=source.mandate,
        mandate_version=source.mandate_version,
        hypothesis=source.hypothesis,
        product_snapshot=source.product_snapshot,
        runtime_binding=source.runtime_binding,
        activation_epoch=source.activation_epoch,
        binding_generation=source.binding_generation,
        operation_key="experiment:concurrent",
        request_fingerprint=f"sha256:{'f' * 64}",
        version=2,
        experiment_budget=source.experiment_budget,
        target_sample_size=source.target_sample_size,
        daily_delivery_limit=source.daily_delivery_limit,
        success_criteria=source.success_criteria,
        stop_conditions=source.stop_conditions,
        started_at=source.started_at,
        evaluation_due_at=source.evaluation_due_at,
        status=MarketExperimentStatus.RUNNING,
    )

    with pytest.raises(IntegrityError), transaction.atomic():
        MarketExperiment.objects.bulk_create([duplicate])


def test_growth_program_schema_preserves_pause_and_review_origins() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("growth-program-schema")
    created = _create(graph, binding, mandate, hypothesis)
    now = timezone.now()
    MarketExperiment.objects.filter(id=created.experiment_id).update(
        status=MarketExperimentStatus.EVALUATING,
    )
    experiment = MarketExperiment.objects.get(id=created.experiment_id)
    GraduationDecision.objects.create(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        experiment=experiment,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        decision=GraduationDecisionType.PROMOTE,
        reason_codes=["SCHEMA_TEST_PROMOTE"],
        evidence_summary={"basis": "SCHEMA_TEST"},
        business_outcomes=[],
        risk_metrics={"basis": "SCHEMA_TEST"},
        unit_economics={"basis": "SCHEMA_TEST"},
        input_versions={"schema": 1},
        evidence_refs=[f"market-experiment:{experiment.id}"],
        result_refs=[f"market-experiment:{experiment.id}:PROMOTE"],
        decided_by=GraduationDecisionActor.RULE,
        policy_version="schema-test-v1",
        policy_input_hash=f"sha256:{'a' * 64}",
        policy_output_hash=f"sha256:{'b' * 64}",
        operation_key="schema-test-promote:v1",
        request_fingerprint=f"sha256:{'c' * 64}",
        decision_version=1,
        decision_at=now,
    )
    MarketExperiment.objects.filter(id=created.experiment_id).update(
        status=MarketExperimentStatus.PROMOTED,
        completed_at=now,
    )
    ProductMarketHypothesis.objects.filter(id=hypothesis.id).update(
        status=ProductMarketHypothesisStatus.VALIDATED
    )
    experiment.refresh_from_db()
    hypothesis.refresh_from_db()
    program = GrowthProgram.objects.create(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team=graph["team"],
        mandate=mandate,
        mandate_version=mandate.version,
        source_experiment=experiment,
        hypothesis=hypothesis,
        product_snapshot=hypothesis.product_snapshot,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        version=1,
        validated_playbook={"channel": "CORPORATE_EMAIL", "cta": "INQUIRY"},
        program_budget_cap=Decimal("200.00"),
        daily_delivery_limit=5,
        max_active_campaigns=1,
        revalidation_rules={"product_snapshot_changed": "REVIEW"},
        status=GrowthProgramStatus.RAMPING,
        started_at=now,
        last_validated_at=now,
    )

    program.status = GrowthProgramStatus.PAUSED
    with pytest.raises(ValidationError, match="resumable source"):
        program.save()

    program.status = GrowthProgramStatus.REVIEW
    program.review_from_status = GrowthProgramStatus.RAMPING
    program.save(update_fields=["status", "review_from_status", "updated_at"])
    program.refresh_from_db()
    assert program.review_from_status == GrowthProgramStatus.RAMPING
