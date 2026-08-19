from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("teams", "0003_company_growth_roster_v1"),
    ]

    operations = [
        migrations.AddField(
            model_name="growthmandate",
            name="auto_expand_policy",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
