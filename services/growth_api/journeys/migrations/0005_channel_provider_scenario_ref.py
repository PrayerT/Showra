from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("journeys", "0004_provider_external_references")]

    operations = [
        migrations.AddField(
            model_name="channelendpoint",
            name="provider_scenario_ref",
            field=models.CharField(default="", max_length=512),
            preserve_default=False,
        )
    ]
