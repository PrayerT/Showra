from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("capture", "0003_audiotranscript_captureanswer"),
    ]

    operations = [
        migrations.AddField(
            model_name="audiotranscript",
            name="model_run_id",
            field=models.UUIDField(blank=True, null=True),
        ),
    ]
