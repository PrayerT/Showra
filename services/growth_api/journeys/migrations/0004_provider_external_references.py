from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("journeys", "0003_scope_triggers")]

    operations = [
        migrations.AddField(
            model_name="channelendpoint",
            name="provider_endpoint_ref",
            field=models.CharField(default="", max_length=512),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="personalizedpageversion",
            name="provider_page_version_ref",
            field=models.CharField(default="", max_length=512),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="deliveryattempt",
            name="prepared_delivery_ref",
            field=models.CharField(default="", max_length=512),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="deliveryattempt",
            name="provider_delivery_ref",
            field=models.CharField(blank=True, max_length=512),
        ),
    ]
