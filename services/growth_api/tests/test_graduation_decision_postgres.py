from __future__ import annotations

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from experiments.models import GraduationDecision, MarketExperiment, MarketExperimentStatus
from portfolio.models import ProductMarketHypothesis
from tests.test_experiment_services import _create, _prepared_graph
from tests.test_graduation_decision_models import _decision_kwargs

pytestmark = pytest.mark.django_db(transaction=True)


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only RLS and trigger contract")


def _prepared_experiment(slug: str) -> MarketExperiment:
    graph, binding, mandate, hypothesis = _prepared_graph(slug)
    created = _create(graph, binding, mandate, hypothesis)
    MarketExperiment.objects.filter(id=created.experiment_id).update(
        status=MarketExperimentStatus.EVALUATING
    )
    return MarketExperiment.objects.get(id=created.experiment_id)


def test_graduation_table_rls_filters_mode_roles_and_grants_no_mutation() -> None:
    _require_postgresql()
    experiment = _prepared_experiment("graduation-postgres-rls")
    decision = GraduationDecision.objects.create(**_decision_kwargs(experiment))

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity FROM pg_class "
            "WHERE oid = 'public.experiments_graduationdecision'::regclass"
        )
        assert cursor.fetchone() == (True,)
        for role in (
            "showra_growth_dry_run",
            "showra_growth_sandbox",
            "showra_growth_live",
        ):
            cursor.execute(
                "SELECT "
                "has_table_privilege(%s, 'public.experiments_graduationdecision', 'SELECT'), "
                "has_table_privilege(%s, 'public.experiments_graduationdecision', 'INSERT'), "
                "has_table_privilege(%s, 'public.experiments_graduationdecision', 'UPDATE'), "
                "has_table_privilege(%s, 'public.experiments_graduationdecision', 'DELETE')",
                [role, role, role, role],
            )
            assert cursor.fetchone() == (True, True, False, False)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_dry_run"')
        cursor.execute(
            "SELECT count(*) FROM public.experiments_graduationdecision WHERE id = %s",
            [decision.id],
        )
        assert cursor.fetchone() == (1,)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_sandbox"')
        cursor.execute(
            "SELECT count(*) FROM public.experiments_graduationdecision WHERE id = %s",
            [decision.id],
        )
        assert cursor.fetchone() == (0,)


def test_graduation_database_trigger_rejects_cross_lineage_and_all_mutation() -> None:
    _require_postgresql()
    experiment = _prepared_experiment("graduation-postgres-scope")
    other_hypothesis = ProductMarketHypothesis.objects.exclude(id=experiment.hypothesis_id).first()
    assert other_hypothesis is not None
    decision = GraduationDecision.objects.create(**_decision_kwargs(experiment))

    mismatched = GraduationDecision(
        **{
            **_decision_kwargs(experiment),
            "hypothesis": other_hypothesis,
        }
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        GraduationDecision.objects.bulk_create([mismatched])

    with (
        pytest.raises(DatabaseError, match="GraduationDecision is immutable"),
        transaction.atomic(),
    ):
        GraduationDecision.objects.filter(id=decision.id).update(
            evidence_summary={"tampered": True}
        )

    with (
        pytest.raises(DatabaseError, match="GraduationDecision is immutable"),
        transaction.atomic(),
    ):
        GraduationDecision.objects.filter(id=decision.id).delete()

    assert GraduationDecision.objects.filter(id=decision.id).exists()
