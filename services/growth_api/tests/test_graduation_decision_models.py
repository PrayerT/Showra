from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from experiments.models import (
    GraduationDecision,
    GraduationDecisionActor,
    GraduationDecisionType,
    MarketExperiment,
    MarketExperimentStatus,
)
from organizations.models import Organization
from portfolio.models import ProductMarketHypothesis
from teams.models import GrowthMandate
from tests.test_experiment_services import _create, _prepared_graph

pytestmark = pytest.mark.django_db

_HASH_A = "sha256:" + "a" * 64
_HASH_B = "sha256:" + "b" * 64
_HASH_C = "sha256:" + "c" * 64


def _prepared_experiment(slug: str) -> MarketExperiment:
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    created = _create(graph, binding, mandate, hypothesis)
    MarketExperiment.objects.filter(id=created.experiment_id).update(
        status=MarketExperimentStatus.EVALUATING
    )
    return MarketExperiment.objects.get(id=created.experiment_id)


def _decision_kwargs(
    experiment: MarketExperiment,
    decision: str = GraduationDecisionType.PROMOTE,
) -> dict[str, object]:
    return {
        "organization": experiment.organization,
        "execution_mode": experiment.execution_mode,
        "correlation_id": experiment.correlation_id,
        "simulation": experiment.simulation,
        "scenario": experiment.scenario,
        "experiment": experiment,
        "mandate": experiment.mandate,
        "mandate_version": experiment.mandate_version,
        "hypothesis": experiment.hypothesis,
        "decision": decision,
        "reason_codes": ["GRADUATION_POLICY_EVALUATED"],
        "evidence_summary": {"successful_deliveries": 6, "unique_accounts": 6},
        "business_outcomes": [{"type": "INQUIRY_SUBMITTED", "count": 1}],
        "risk_metrics": {
            "complaints": 0,
            "claim_violations": 0,
            "duplicate_deliveries": 0,
        },
        "unit_economics": {"spent": "80.00", "budget": "100.00"},
        "input_versions": {
            "graduation_policy": "graduation-policy-v1",
            "thresholds": "graduation-thresholds-v1",
        },
        "evidence_refs": [f"experiment:{experiment.id}:evidence:v1"],
        "result_refs": [f"experiment:{experiment.id}:policy-result:v1"],
        "decided_by": GraduationDecisionActor.RULE,
        "policy_version": "graduation-policy-v1",
        "policy_input_hash": _HASH_A,
        "policy_output_hash": _HASH_B,
        "operation_key": "graduation:decision:v1",
        "request_fingerprint": _HASH_C,
        "decision_version": 1,
        "decision_at": experiment.started_at or timezone.now(),
    }


@pytest.mark.parametrize("decision", GraduationDecisionType.values)
def test_all_graduation_branches_persist_as_immutable_rule_decisions(decision: str) -> None:
    experiment = _prepared_experiment(f"graduation-{decision.lower()}")

    record = GraduationDecision.objects.create(**_decision_kwargs(experiment, decision))

    assert record.decision == decision
    assert record.decision_version == 1
    assert record.decided_by == GraduationDecisionActor.RULE
    assert record.experiment_id == experiment.id
    assert record.mandate_id == experiment.mandate_id
    assert record.hypothesis_id == experiment.hypothesis_id
    assert record.execution_mode == experiment.execution_mode
    assert record.scenario_id == experiment.scenario_id


def test_graduation_decision_rejects_cross_lineage_records() -> None:
    experiment = _prepared_experiment("graduation-lineage-primary")
    other_hypothesis = ProductMarketHypothesis.objects.exclude(id=experiment.hypothesis_id).first()
    assert other_hypothesis is not None
    other_mandate = GrowthMandate.objects.create(
        organization=experiment.organization,
        company_growth_team=experiment.team,
        execution_mode=experiment.execution_mode,
        budget_period="MONTHLY",
        version=experiment.mandate_version + 1,
        status="DRAFT",
    )
    other_organization = Organization.objects.create(
        name="Other graduation organization",
        slug="graduation-lineage-other",
    )

    wrong_hypothesis = GraduationDecision(
        **{
            **_decision_kwargs(experiment),
            "hypothesis": other_hypothesis,
        }
    )
    with pytest.raises(ValidationError):
        wrong_hypothesis.full_clean()

    wrong_mandate = GraduationDecision(
        **{
            **_decision_kwargs(experiment),
            "mandate": other_mandate,
            "mandate_version": other_mandate.version,
        }
    )
    with pytest.raises(ValidationError):
        wrong_mandate.full_clean()

    wrong_organization = GraduationDecision(
        **{
            **_decision_kwargs(experiment),
            "organization": other_organization,
        }
    )
    with pytest.raises(ValidationError):
        wrong_organization.full_clean()


def test_human_decision_can_only_supersede_the_next_rule_review_version() -> None:
    experiment = _prepared_experiment("graduation-human-review")
    review = GraduationDecision.objects.create(
        **_decision_kwargs(experiment, GraduationDecisionType.REVIEW)
    )
    MarketExperiment.objects.filter(id=experiment.id).update(status=MarketExperimentStatus.REVIEW)
    experiment.refresh_from_db()

    human_kwargs = {
        **_decision_kwargs(experiment),
        "decision": GraduationDecisionType.PROMOTE,
        "decided_by": GraduationDecisionActor.HUMAN,
        "decision_version": 2,
        "supersedes": review,
        "operation_key": "graduation:human-review:v2",
        "policy_input_hash": _HASH_B,
        "policy_output_hash": _HASH_C,
        "request_fingerprint": _HASH_A,
        "decision_at": review.decision_at + timedelta(seconds=1),
    }
    resolved = GraduationDecision.objects.create(**human_kwargs)

    assert resolved.supersedes_id == review.id
    assert resolved.decision == GraduationDecisionType.PROMOTE
    assert resolved.decided_by == GraduationDecisionActor.HUMAN


def test_human_review_or_skipped_review_version_is_rejected() -> None:
    experiment = _prepared_experiment("graduation-invalid-human")
    review = GraduationDecision.objects.create(
        **_decision_kwargs(experiment, GraduationDecisionType.REVIEW)
    )
    MarketExperiment.objects.filter(id=experiment.id).update(status=MarketExperimentStatus.REVIEW)
    experiment.refresh_from_db()
    base = {
        **_decision_kwargs(experiment),
        "decided_by": GraduationDecisionActor.HUMAN,
        "supersedes": review,
        "operation_key": "graduation:invalid-human",
    }

    with pytest.raises(ValidationError):
        GraduationDecision(
            **{
                **base,
                "decision": GraduationDecisionType.REVIEW,
                "decision_version": 2,
            }
        ).full_clean()

    with pytest.raises(ValidationError):
        GraduationDecision(
            **{
                **base,
                "decision": GraduationDecisionType.STOP,
                "decision_version": 3,
            }
        ).full_clean()


def test_graduation_decision_model_save_and_delete_are_immutable() -> None:
    experiment = _prepared_experiment("graduation-immutable")
    decision = GraduationDecision.objects.create(**_decision_kwargs(experiment))

    decision.evidence_summary = {"tampered": True}
    with pytest.raises(ValidationError, match="immutable"):
        decision.save()
    with pytest.raises(ValidationError, match="immutable"):
        decision.delete()

    stored = GraduationDecision.objects.get(id=decision.id)
    assert stored.evidence_summary["successful_deliveries"] == 6


def test_graduation_decision_version_and_operation_key_are_idempotent() -> None:
    experiment = _prepared_experiment("graduation-idempotency")
    kwargs = _decision_kwargs(experiment)
    GraduationDecision.objects.create(**kwargs)

    duplicate = GraduationDecision(**kwargs)
    with pytest.raises(IntegrityError), transaction.atomic():
        GraduationDecision.objects.bulk_create([duplicate])


def test_rule_and_human_decisions_require_their_expected_experiment_state() -> None:
    graph, binding, mandate, hypothesis = _prepared_graph("graduation-state-fence")
    created = _create(graph, binding, mandate, hypothesis)
    experiment = MarketExperiment.objects.get(id=created.experiment_id)

    with pytest.raises(ValidationError):
        GraduationDecision(**_decision_kwargs(experiment)).full_clean()

    MarketExperiment.objects.filter(id=experiment.id).update(
        status=MarketExperimentStatus.EVALUATING
    )
    experiment.refresh_from_db()
    review = GraduationDecision.objects.create(
        **_decision_kwargs(experiment, GraduationDecisionType.REVIEW)
    )
    invalid_human = GraduationDecision(
        **{
            **_decision_kwargs(experiment),
            "decision": GraduationDecisionType.STOP,
            "decided_by": GraduationDecisionActor.HUMAN,
            "decision_version": 2,
            "supersedes": review,
            "operation_key": "graduation:human-before-review-state",
        }
    )
    with pytest.raises(ValidationError):
        invalid_human.full_clean()
