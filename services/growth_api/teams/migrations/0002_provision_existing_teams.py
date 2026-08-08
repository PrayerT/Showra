from django.db import migrations


def provision_existing_teams(apps, schema_editor):
    Organization = apps.get_model("organizations", "Organization")
    CompanyGrowthTeam = apps.get_model("teams", "CompanyGrowthTeam")
    for organization_id in Organization.objects.values_list("id", flat=True).iterator():
        CompanyGrowthTeam.objects.get_or_create(
            organization_id=organization_id,
            defaults={
                "status": "READY",
                "agent_roster_version": "showra-growth-team-roster-v1",
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("team_runtime", "0002_initial"),
        ("teams", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(provision_existing_teams, migrations.RunPython.noop),
    ]
