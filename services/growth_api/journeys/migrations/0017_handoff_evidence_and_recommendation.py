"""Handoff evidence snapshot and recommended action fields.

``evidence`` is an immutable deterministic snapshot of the verified Provider
event (raw payload, payload ref/hash, event/occurred/received timestamps), and
``recommended_action``/``recommended_action_reason`` carry the takeover-centre
recommendation: a deterministic human-action default at creation, refined by
the AI decision activity (CONTINUE | ITERATE | STOP | PAUSE) without ever
expanding country, channel or budget.

The Worker role already owns SELECT/INSERT/RLS on ``journeys_handoff`` (0002);
this migration only extends the column-level UPDATE grant for the two
recommendation columns the AI decision activity moves.
"""

from django.db import migrations, models

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}

TABLE = "journeys_handoff"

UPDATE_COLUMNS = ("recommended_action", "recommended_action_reason")


def grant_recommendation_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        table_sql = quote(TABLE)
        columns_sql = ", ".join(quote(column) for column in UPDATE_COLUMNS)
        for role in MODE_ROLES:
            cursor.execute(f"GRANT UPDATE ({columns_sql}) ON TABLE {table_sql} TO {quote(role)}")


def revoke_recommendation_update(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        table_sql = quote(TABLE)
        columns_sql = ", ".join(quote(column) for column in UPDATE_COLUMNS)
        for role in MODE_ROLES:
            cursor.execute(f"REVOKE UPDATE ({columns_sql}) ON TABLE {table_sql} FROM {quote(role)}")


class Migration(migrations.Migration):
    dependencies = [
        ("journeys", "0016_campaigndeliveryauthorization_mode_isolation"),
    ]

    operations = [
        migrations.AddField(
            model_name="handoff",
            name="evidence",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="handoff",
            name="recommended_action",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AddField(
            model_name="handoff",
            name="recommended_action_reason",
            field=models.CharField(blank=True, max_length=512),
        ),
        migrations.RunPython(
            grant_recommendation_update,
            revoke_recommendation_update,
        ),
    ]
