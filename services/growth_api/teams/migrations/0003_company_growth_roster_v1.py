from django.db import migrations

OLD_ROSTER = "portfolio-roster-v1"
NEW_ROSTER = "company-growth-roster-v1"


def upgrade_company_growth_roster(apps, schema_editor):
    CompanyGrowthTeam = apps.get_model("teams", "CompanyGrowthTeam")
    CompanyGrowthTeam.objects.filter(agent_roster_version=OLD_ROSTER).update(
        agent_roster_version=NEW_ROSTER
    )


def restore_portfolio_roster(apps, schema_editor):
    CompanyGrowthTeam = apps.get_model("teams", "CompanyGrowthTeam")
    CompanyGrowthTeam.objects.filter(agent_roster_version=NEW_ROSTER).update(
        agent_roster_version=OLD_ROSTER
    )


class Migration(migrations.Migration):
    dependencies = [("teams", "0002_provision_existing_teams")]

    operations = [
        migrations.RunPython(
            upgrade_company_growth_roster,
            restore_portfolio_roster,
        )
    ]
