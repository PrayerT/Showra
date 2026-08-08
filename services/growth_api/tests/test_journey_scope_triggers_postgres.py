from __future__ import annotations

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from experiments.models import AutopilotCampaign
from journeys.models import GateOutcome, GateResult, ProspectJourney
from organizations.models import Organization
from teams.models import ExecutionMode
from tests.test_experiment_services import _create, _prepared_graph

pytestmark = pytest.mark.django_db(transaction=True)


def _postgres_only() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("Journey scope triggers are PostgreSQL-only database guards.")


def _journey(slug: str) -> ProspectJourney:
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    created = _create(graph, binding, mandate, hypothesis)
    campaign = AutopilotCampaign.objects.get(id=created.campaign_id)
    return ProspectJourney.objects.create(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        campaign=campaign,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        product_snapshot=hypothesis.product_snapshot,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        normalized_account_key="example-buyer.invalid",
        account_profile={"legal_name": "Example Buyer"},
        account_type="POWER_TOOL_OEM",
    )


def _gate(journey: ProspectJourney, **overrides) -> GateResult:
    values = {
        "organization": journey.organization,
        "execution_mode": journey.execution_mode,
        "correlation_id": journey.correlation_id,
        "simulation": journey.simulation,
        "scenario": journey.scenario,
        "journey": journey,
        "gate_code": "DIRECT_PROCUREMENT_CHAIN",
        "critical": True,
        "outcome": GateOutcome.PASS,
        "required_predicates": [],
        "evidence_refs": [],
        "contrary_evidence_refs": [],
        "reason_codes": ["DIRECT_CHAIN_CONFIRMED"],
        "rule_version": "gate-rules-v1",
        "input_hash": f"sha256:{'a' * 64}",
        "evaluated_at": timezone.now(),
    }
    values.update(overrides)
    return GateResult(**values)


def test_postgres_rejects_cross_organization_and_mode_child_rows() -> None:
    _postgres_only()
    journey = _journey("journey-trigger-cross-scope")
    other = Organization.objects.create(
        name="Other Journey Trigger Organization",
        slug="other-journey-trigger-organization",
    )

    _gate(journey).save()

    cross_organization = _gate(
        journey,
        organization=other,
        simulation=False,
        scenario=None,
        gate_code="CROSS_ORGANIZATION",
        input_hash=f"sha256:{'b' * 64}",
    )
    with pytest.raises(IntegrityError, match="Journey child scope mismatch"), transaction.atomic():
        GateResult.objects.bulk_create([cross_organization])

    cross_mode = _gate(
        journey,
        execution_mode=ExecutionMode.SANDBOX,
        simulation=False,
        scenario=None,
        gate_code="CROSS_MODE",
        input_hash=f"sha256:{'c' * 64}",
    )
    with pytest.raises(IntegrityError, match="Journey child scope mismatch"), transaction.atomic():
        GateResult.objects.bulk_create([cross_mode])


def test_postgres_rejects_scenario_and_prospect_lineage_mismatch() -> None:
    _postgres_only()
    journey = _journey("journey-trigger-lineage")
    other = Organization.objects.create(
        name="Other Prospect Trigger Organization",
        slug="other-prospect-trigger-organization",
    )

    wrong_scenario_scope = _gate(
        journey,
        organization=other,
        gate_code="WRONG_SCENARIO_SCOPE",
        input_hash=f"sha256:{'d' * 64}",
    )
    with (
        pytest.raises(
            IntegrityError,
            match="Journey scenario scope mismatch",
        ),
        transaction.atomic(),
    ):
        GateResult.objects.bulk_create([wrong_scenario_scope])

    with (
        pytest.raises(IntegrityError, match="Journey execution context is immutable"),
        transaction.atomic(),
    ):
        ProspectJourney.objects.filter(id=journey.id).update(organization=other)
