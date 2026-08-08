from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import migrations


class _AttemptQuery(list):
    def select_related(self, *fields):
        assert fields == ("journey",)
        return self

    def order_by(self, *fields):
        assert fields == ("id",)
        return self


class _DeliveryAttemptManager:
    def __init__(self, attempts) -> None:
        self.attempts = attempts

    def filter(self, **lookup):
        return _AttemptQuery(
            [
                attempt
                for attempt in self.attempts
                if all(getattr(attempt, field) == value for field, value in lookup.items())
            ]
        )


class _ReservationUpdate:
    def __init__(self, manager, reservation_id) -> None:
        self.manager = manager
        self.reservation_id = reservation_id

    def update(self, **values):
        self.manager.updates[self.reservation_id] = values


class _ReservationManager:
    def __init__(self, reservations) -> None:
        self.reservations = reservations
        self.updates = {}

    def select_related(self, *fields):
        assert fields == ("journey",)
        return self

    def order_by(self, *fields):
        assert fields == ("id",)
        return self

    def iterator(self):
        return iter(self.reservations)

    def filter(self, **lookup):
        assert set(lookup) == {"id"}
        return _ReservationUpdate(self, lookup["id"])


class _HistoricalModel:
    def __init__(self, manager) -> None:
        self.objects = manager


class _HistoricalApps:
    def __init__(self, *, attempts, budget=(), frequency=()) -> None:
        self.delivery_manager = _DeliveryAttemptManager(attempts)
        self.budget_manager = _ReservationManager(budget)
        self.frequency_manager = _ReservationManager(frequency)

    def get_model(self, app_label, model_name):
        assert app_label == "journeys"
        managers = {
            "DeliveryAttempt": self.delivery_manager,
            "BudgetReservation": self.budget_manager,
            "FrequencyReservation": self.frequency_manager,
        }
        return _HistoricalModel(managers[model_name])


def _attempt_and_reservation():
    organization_id = uuid4()
    scenario_id = uuid4()
    journey_id = uuid4()
    campaign_id = uuid4()
    mandate_id = uuid4()
    operation_id = uuid4()
    journey = SimpleNamespace(
        id=journey_id,
        campaign_id=campaign_id,
        mandate_id=mandate_id,
        normalized_account_key="buyer.example",
    )
    attempt = SimpleNamespace(
        id=uuid4(),
        organization_id=organization_id,
        execution_mode="DRY_RUN",
        simulation=True,
        scenario_id=scenario_id,
        journey_id=journey_id,
        journey=journey,
        logical_operation_id=operation_id,
    )
    common = {
        "organization_id": organization_id,
        "execution_mode": "DRY_RUN",
        "simulation": True,
        "scenario_id": scenario_id,
        "journey_id": journey_id,
        "campaign_id": campaign_id,
        "logical_operation_id": operation_id,
    }
    budget = SimpleNamespace(id=uuid4(), mandate_id=mandate_id, **common)
    frequency = SimpleNamespace(
        id=uuid4(),
        normalized_account_key="buyer.example",
        **common,
    )
    return attempt, budget, frequency


def test_migration_adds_nullable_links_backfills_then_makes_them_required() -> None:
    migration = import_module("journeys.migrations.0007_delivery_reservation_attempt_link")
    operations = migration.Migration.operations

    assert [type(operation) for operation in operations] == [
        migrations.AddField,
        migrations.AddField,
        migrations.RunPython,
        migrations.AlterField,
        migrations.AlterField,
    ]
    assert operations[0].field.null is True
    assert operations[1].field.null is True
    assert operations[3].field.null is False
    assert operations[4].field.null is False
    assert operations[3].field.unique is True
    assert operations[4].field.unique is True


def test_backfill_links_both_reservation_types_to_the_exact_attempt() -> None:
    migration = import_module("journeys.migrations.0007_delivery_reservation_attempt_link")
    attempt, budget, frequency = _attempt_and_reservation()
    apps = _HistoricalApps(attempts=[attempt], budget=[budget], frequency=[frequency])

    migration.backfill_delivery_attempt_links(apps, None)

    assert apps.budget_manager.updates == {budget.id: {"delivery_attempt_id": attempt.id}}
    assert apps.frequency_manager.updates == {frequency.id: {"delivery_attempt_id": attempt.id}}


@pytest.mark.parametrize("attempt_count", [0, 2])
def test_backfill_fails_closed_when_attempt_is_missing_or_ambiguous(attempt_count: int) -> None:
    migration = import_module("journeys.migrations.0007_delivery_reservation_attempt_link")
    attempt, budget, _frequency = _attempt_and_reservation()
    attempts = [attempt]
    if attempt_count == 0:
        attempts = []
    elif attempt_count == 2:
        duplicate = vars(attempt).copy()
        duplicate["id"] = uuid4()
        attempts.append(SimpleNamespace(**duplicate))
    apps = _HistoricalApps(attempts=attempts, budget=[budget])

    with pytest.raises(RuntimeError, match=f"found {attempt_count}"):
        migration.backfill_delivery_attempt_links(apps, None)


def test_backfill_fails_closed_on_lineage_mismatch() -> None:
    migration = import_module("journeys.migrations.0007_delivery_reservation_attempt_link")
    attempt, budget, _frequency = _attempt_and_reservation()
    budget.campaign_id = uuid4()
    apps = _HistoricalApps(attempts=[attempt], budget=[budget])

    with pytest.raises(RuntimeError, match="campaign_id"):
        migration.backfill_delivery_attempt_links(apps, None)


def test_initial_contact_migration_adds_typed_cross_campaign_uniqueness() -> None:
    migration = import_module("journeys.migrations.0008_frequency_initial_contact_claim")
    operations = migration.Migration.operations

    assert [type(operation) for operation in operations] == [
        migrations.AddField,
        migrations.RunPython,
        migrations.AddConstraint,
        migrations.AddConstraint,
    ]
    assert operations[0].name == "contact_kind"
    constraints = {operation.constraint.name: operation.constraint for operation in operations[2:]}
    assert set(constraints) == {
        "jrny_sim_initial_contact_uniq",
        "jrny_live_initial_contact_uniq",
    }
    assert constraints["jrny_sim_initial_contact_uniq"].fields == (
        "organization",
        "execution_mode",
        "scenario",
        "normalized_account_key",
    )
    assert constraints["jrny_live_initial_contact_uniq"].fields == (
        "organization",
        "execution_mode",
        "normalized_account_key",
    )


def test_postgres_reservation_guard_binds_claim_to_exact_attempt_and_message_kind() -> None:
    migration = import_module("journeys.migrations.0009_reservation_attempt_scope_guard")

    assert "attempt.id = NEW.delivery_attempt_id" in migration.FORWARD_SQL
    assert "attempt.logical_operation_id = NEW.logical_operation_id" in migration.FORWARD_SQL
    assert "message.id = attempt.message_version_id" in migration.FORWARD_SQL
    assert "NEW.contact_kind = 'INITIAL'" in migration.FORWARD_SQL
    assert "message.message_type = 'INITIAL_OUTREACH'" in migration.FORWARD_SQL
    assert "NEW.contact_kind = 'FOLLOWUP'" in migration.FORWARD_SQL
    assert "message.message_type LIKE 'FOLLOWUP%'" in migration.FORWARD_SQL
    assert "delivery_attempt_id" not in migration.REVERSE_SQL
