from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("products", "0011_catalog_postgres_integrity_guards"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="pending_attributes",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
