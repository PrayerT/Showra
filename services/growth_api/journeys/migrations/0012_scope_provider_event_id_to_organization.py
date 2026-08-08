from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("journeys", "0011_delivery_provider_receipt_hash_permission"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="engagementevent",
            name="journey_provider_event_uniq",
        ),
        migrations.AddConstraint(
            model_name="engagementevent",
            constraint=models.UniqueConstraint(
                fields=(
                    "organization",
                    "provider_binding_version",
                    "provider_event_id",
                ),
                name="journey_provider_event_uniq",
            ),
        ),
    ]
