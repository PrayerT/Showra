import django.db.models.deletion
from django.db import migrations, models


def _matching_attempts(DeliveryAttempt, reservation):
    return list(
        DeliveryAttempt.objects.filter(
            organization_id=reservation.organization_id,
            execution_mode=reservation.execution_mode,
            logical_operation_id=reservation.logical_operation_id,
        )
        .select_related("journey")
        .order_by("id")[:2]
    )


def _validate_reservation_lineage(*, reservation, attempt, kind: str) -> None:
    journey = attempt.journey
    mismatches = []
    for field in ("organization_id", "execution_mode", "simulation", "scenario_id"):
        if getattr(reservation, field) != getattr(attempt, field):
            mismatches.append(field)
    if reservation.journey_id != attempt.journey_id:
        mismatches.append("journey_id")
    if reservation.campaign_id != journey.campaign_id:
        mismatches.append("campaign_id")
    if reservation.logical_operation_id != attempt.logical_operation_id:
        mismatches.append("logical_operation_id")
    if kind == "budget" and reservation.mandate_id != journey.mandate_id:
        mismatches.append("mandate_id")
    if kind == "frequency" and (
        reservation.normalized_account_key != journey.normalized_account_key
    ):
        mismatches.append("normalized_account_key")
    if mismatches:
        raise RuntimeError(
            f"Cannot link {kind} reservation {reservation.id} to DeliveryAttempt "
            f"{attempt.id}: lineage mismatch in {', '.join(sorted(mismatches))}"
        )


def backfill_delivery_attempt_links(apps, schema_editor):
    DeliveryAttempt = apps.get_model("journeys", "DeliveryAttempt")
    reservation_models = (
        (apps.get_model("journeys", "BudgetReservation"), "budget"),
        (apps.get_model("journeys", "FrequencyReservation"), "frequency"),
    )
    for model, kind in reservation_models:
        for reservation in model.objects.select_related("journey").order_by("id").iterator():
            attempts = _matching_attempts(DeliveryAttempt, reservation)
            if len(attempts) != 1:
                raise RuntimeError(
                    f"Cannot link {kind} reservation {reservation.id}: expected exactly one "
                    "DeliveryAttempt for organization/execution_mode/logical_operation_id, "
                    f"found {len(attempts)}"
                )
            attempt = attempts[0]
            _validate_reservation_lineage(
                reservation=reservation,
                attempt=attempt,
                kind=kind,
            )
            model.objects.filter(id=reservation.id).update(delivery_attempt_id=attempt.id)


def clear_delivery_attempt_links(apps, schema_editor):
    for model_name in ("BudgetReservation", "FrequencyReservation"):
        apps.get_model("journeys", model_name).objects.update(delivery_attempt_id=None)


class Migration(migrations.Migration):
    dependencies = [("journeys", "0006_delivery_provider_ref_permission")]

    operations = [
        migrations.AddField(
            model_name="budgetreservation",
            name="delivery_attempt",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="budget_reservation",
                to="journeys.deliveryattempt",
            ),
        ),
        migrations.AddField(
            model_name="frequencyreservation",
            name="delivery_attempt",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="frequency_reservation",
                to="journeys.deliveryattempt",
            ),
        ),
        migrations.RunPython(backfill_delivery_attempt_links, clear_delivery_attempt_links),
        migrations.AlterField(
            model_name="budgetreservation",
            name="delivery_attempt",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="budget_reservation",
                to="journeys.deliveryattempt",
            ),
        ),
        migrations.AlterField(
            model_name="frequencyreservation",
            name="delivery_attempt",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="frequency_reservation",
                to="journeys.deliveryattempt",
            ),
        ),
    ]
