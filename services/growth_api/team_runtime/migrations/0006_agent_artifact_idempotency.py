from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0005_agent_artifact_scope_trigger"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="agentartifact",
            constraint=models.UniqueConstraint(
                fields=("work_item", "artifact_type", "content_hash"),
                name="runtime_artifact_work_type_hash_uniq",
            ),
        ),
    ]
