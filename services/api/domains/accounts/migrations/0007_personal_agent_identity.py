from django.db import migrations


def move_tanchi_identities(apps, schema_editor):
    ExternalIdentity = apps.get_model("accounts", "ExternalIdentity")
    ExternalIdentity.objects.filter(provider="tanchi").update(provider="personal_agent")


def restore_tanchi_identities(apps, schema_editor):
    ExternalIdentity = apps.get_model("accounts", "ExternalIdentity")
    ExternalIdentity.objects.filter(provider="personal_agent").update(provider="tanchi")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0006_externalidentity")]

    operations = [
        migrations.RunPython(move_tanchi_identities, restore_tanchi_identities),
    ]
