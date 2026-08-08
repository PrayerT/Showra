from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("organizations", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="membership",
            name="role",
            field=models.CharField(
                choices=[
                    ("ORG_ADMIN", "Organization admin"),
                    ("OPERATOR", "Growth operator"),
                    ("SALES_MANAGER", "Sales manager"),
                    ("SALES_REP", "Sales representative"),
                    ("TECH_REVIEWER", "Technical reviewer"),
                    ("DATA_REVIEWER", "Data reviewer"),
                    ("VIEWER", "Viewer"),
                ],
                default="VIEWER",
                max_length=32,
            ),
        )
    ]
