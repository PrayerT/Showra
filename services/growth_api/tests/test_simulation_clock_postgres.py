from __future__ import annotations

import copy
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from experiments.models import SimulationClockCheckpoint
from journeys.models import DeliveryAttempt, DeliveryAttemptStatus
from tests.test_graduation_services import _completed_subject

pytestmark = pytest.mark.django_db(transaction=True)


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL-only clock trigger contract")


def test_postgres_rejects_clock_receipt_update_delete_and_scope_drift() -> None:
    _require_postgresql()
    _graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(
        "clock-postgres-guards"
    )
    receipt = SimulationClockCheckpoint.objects.filter(experiment=experiment).first()
    assert receipt is not None

    with transaction.atomic():
        with (
            pytest.raises(DatabaseError, match="SimulationClockCheckpoint is immutable"),
            transaction.atomic(),
        ):
            SimulationClockCheckpoint.objects.filter(id=receipt.id).update(source_state="MUTATED")
        assert transaction.get_rollback() is False

        with (
            pytest.raises(DatabaseError, match="SimulationClockCheckpoint is immutable"),
            transaction.atomic(),
        ):
            SimulationClockCheckpoint.objects.filter(id=receipt.id).delete()
        assert transaction.get_rollback() is False

    forged = copy.copy(receipt)
    forged.id = uuid4()
    forged._state.adding = True
    forged.source_ref = f"forged-source:{forged.id}"
    forged.source_hash = f"sha256:{'a' * 64}"
    forged.content_hash = f"sha256:{'b' * 64}"
    forged.business_offset_seconds += 1
    with (
        pytest.raises(IntegrityError, match="SimulationClockCheckpoint scope mismatch"),
        transaction.atomic(),
    ):
        SimulationClockCheckpoint.objects.bulk_create([forged])

    assert SimulationClockCheckpoint.objects.filter(id=receipt.id).exists()
    assert not SimulationClockCheckpoint.objects.filter(id=forged.id).exists()
    assert providers.external_side_effect_count == 0


def test_postgres_rejects_terminal_delivery_receipt_hash_replacement() -> None:
    _require_postgresql()
    _graph, providers, experiment, _mandate, _evaluation_at = _completed_subject(
        "clock-postgres-delivery-receipt-guard"
    )
    attempt = DeliveryAttempt.objects.filter(
        journey__campaign__experiment=experiment,
        status=DeliveryAttemptStatus.DELIVERED,
    ).first()
    assert attempt is not None
    assert attempt.provider_receipt_hash

    with (
        pytest.raises(DatabaseError, match="provider receipt hash is immutable"),
        transaction.atomic(),
    ):
        DeliveryAttempt.objects.filter(id=attempt.id).update(
            provider_receipt_hash=f"sha256:{'f' * 64}"
        )

    attempt.refresh_from_db()
    assert attempt.provider_receipt_hash != f"sha256:{'f' * 64}"
    assert providers.external_side_effect_count == 0
