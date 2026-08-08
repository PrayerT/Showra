from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("portfolio", "0002_mode_rls_least_privilege"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="productmarkethypothesis",
            constraint=models.UniqueConstraint(
                condition=models.Q(("simulation", True)),
                fields=("team", "execution_mode", "scenario", "content_hash"),
                name="pf_hyp_sim_content_hash_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="productmarkethypothesis",
            constraint=models.UniqueConstraint(
                condition=models.Q(("simulation", False)),
                fields=("team", "execution_mode", "content_hash"),
                name="pf_hyp_live_content_hash_uniq",
            ),
        ),
    ]
