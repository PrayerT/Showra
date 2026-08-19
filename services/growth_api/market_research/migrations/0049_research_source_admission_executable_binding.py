from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0048_researchsourceadmission"),
    ]

    operations = [
        migrations.AddField(
            model_name="researchsourceadmission",
            name="provider_id",
            field=models.CharField(blank=True, default="", max_length=160),
        ),
        migrations.AddField(
            model_name="researchsourceadmission",
            name="source_types",
            field=models.JSONField(default=list),
        ),
    ]
