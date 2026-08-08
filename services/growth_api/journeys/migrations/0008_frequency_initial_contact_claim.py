from django.db import migrations, models


def classify_historical_contacts(apps, schema_editor):
    FrequencyReservation = apps.get_model("journeys", "FrequencyReservation")
    followup_ids = []
    for reservation in (
        FrequencyReservation.objects.select_related("delivery_attempt__message_version")
        .order_by("id")
        .iterator()
    ):
        if reservation.delivery_attempt.message_version.message_type.startswith("FOLLOWUP"):
            followup_ids.append(reservation.id)
    if followup_ids:
        FrequencyReservation.objects.filter(id__in=followup_ids).update(contact_kind="FOLLOWUP")


def reset_historical_contacts(apps, schema_editor):
    apps.get_model("journeys", "FrequencyReservation").objects.update(contact_kind="INITIAL")


class Migration(migrations.Migration):
    dependencies = [("journeys", "0007_delivery_reservation_attempt_link")]

    operations = [
        migrations.AddField(
            model_name="frequencyreservation",
            name="contact_kind",
            field=models.CharField(
                choices=[("INITIAL", "Initial outreach"), ("FOLLOWUP", "Follow-up")],
                default="INITIAL",
                max_length=16,
            ),
            preserve_default=False,
        ),
        migrations.RunPython(classify_historical_contacts, reset_historical_contacts),
        migrations.AddConstraint(
            model_name="frequencyreservation",
            constraint=models.UniqueConstraint(
                condition=models.Q(contact_kind="INITIAL", simulation=True),
                fields=(
                    "organization",
                    "execution_mode",
                    "scenario",
                    "normalized_account_key",
                ),
                name="jrny_sim_initial_contact_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="frequencyreservation",
            constraint=models.UniqueConstraint(
                condition=models.Q(contact_kind="INITIAL", simulation=False),
                fields=("organization", "execution_mode", "normalized_account_key"),
                name="jrny_live_initial_contact_uniq",
            ),
        ),
    ]
