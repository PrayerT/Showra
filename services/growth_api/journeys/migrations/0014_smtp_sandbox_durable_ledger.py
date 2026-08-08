import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}
TABLES = (
    "journeys_smtpauditedmessagepayload",
    "journeys_smtpdeliveryledgerentry",
)
UPDATE_COLUMNS = {
    "journeys_smtpdeliveryledgerentry": (
        "state",
        "delivery_id",
        "provider_receipt_ref",
        "result_document",
        "result_hash",
        "send_claimed_at",
        "terminal_at",
        "updated_at",
    ),
}


SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_smtp_audited_payload_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND ROW(
        OLD.organization_id,
        OLD.execution_mode,
        OLD.simulation,
        OLD.scenario_id,
        OLD.journey_id,
        OLD.message_version_id,
        OLD.channel_endpoint_id,
        OLD.schema_version,
        OLD.message_document,
        OLD.message_document_hash,
        OLD.page_url,
        OLD.unsubscribe_url,
        OLD.sender_identity_ref,
        OLD.content_audit_receipt_ref,
        OLD.content_audit_receipt_hash,
        OLD.payload_hash,
        OLD.frozen_at
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id,
        NEW.journey_id,
        NEW.message_version_id,
        NEW.channel_endpoint_id,
        NEW.schema_version,
        NEW.message_document,
        NEW.message_document_hash,
        NEW.page_url,
        NEW.unsubscribe_url,
        NEW.sender_identity_ref,
        NEW.content_audit_receipt_ref,
        NEW.content_audit_receipt_hash,
        NEW.payload_hash,
        NEW.frozen_at
    ) THEN
        RAISE EXCEPTION 'SMTP audited payload is immutable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.journeys_messageversion AS message
        ON message.id = NEW.message_version_id
       AND message.journey_id = journey.id
       AND message.organization_id = journey.organization_id
       AND message.execution_mode = journey.execution_mode
       AND message.simulation = journey.simulation
       AND message.scenario_id IS NOT DISTINCT FROM journey.scenario_id
       AND message.content_hash = NEW.message_document_hash
      JOIN public.journeys_channelendpoint AS endpoint
        ON endpoint.id = NEW.channel_endpoint_id
       AND endpoint.journey_id = journey.id
       AND endpoint.organization_id = journey.organization_id
       AND endpoint.execution_mode = journey.execution_mode
       AND endpoint.simulation = journey.simulation
       AND endpoint.scenario_id IS NOT DISTINCT FROM journey.scenario_id
     WHERE journey.id = NEW.journey_id
       AND journey.organization_id = NEW.organization_id
       AND journey.execution_mode = NEW.execution_mode
       AND journey.simulation = NEW.simulation
       AND journey.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SMTP audited payload scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_smtp_delivery_ledger_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND ROW(
        OLD.organization_id,
        OLD.execution_mode,
        OLD.simulation,
        OLD.scenario_id,
        OLD.journey_id,
        OLD.message_payload_id,
        OLD.channel_endpoint_id,
        OLD.provider_id,
        OLD.provider_version,
        OLD.prepared_delivery_id,
        OLD.idempotency_key,
        OLD.request_hash,
        OLD.envelope_document,
        OLD.envelope_hash
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id,
        NEW.journey_id,
        NEW.message_payload_id,
        NEW.channel_endpoint_id,
        NEW.provider_id,
        NEW.provider_version,
        NEW.prepared_delivery_id,
        NEW.idempotency_key,
        NEW.request_hash,
        NEW.envelope_document,
        NEW.envelope_hash
    ) THEN
        RAISE EXCEPTION 'SMTP delivery ledger intent is immutable'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE' AND NOT (
        OLD.state = NEW.state
        OR (OLD.state = 'PREPARED' AND NEW.state = 'SENDING')
        OR (OLD.state = 'SENDING' AND NEW.state IN ('ACCEPTED', 'FAILED', 'UNKNOWN'))
    ) THEN
        RAISE EXCEPTION 'SMTP delivery ledger transition is invalid'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'UPDATE'
       AND OLD.state IN ('ACCEPTED', 'FAILED', 'UNKNOWN')
       AND ROW(
           OLD.delivery_id,
           OLD.provider_receipt_ref,
           OLD.result_document,
           OLD.result_hash,
           OLD.send_claimed_at,
           OLD.terminal_at
       ) IS DISTINCT FROM ROW(
           NEW.delivery_id,
           NEW.provider_receipt_ref,
           NEW.result_document,
           NEW.result_hash,
           NEW.send_claimed_at,
           NEW.terminal_at
       ) THEN
        RAISE EXCEPTION 'SMTP delivery terminal outcome is immutable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.journeys_smtpauditedmessagepayload AS payload
        ON payload.id = NEW.message_payload_id
       AND payload.journey_id = journey.id
       AND payload.channel_endpoint_id = NEW.channel_endpoint_id
       AND payload.organization_id = journey.organization_id
       AND payload.execution_mode = journey.execution_mode
       AND payload.simulation = journey.simulation
       AND payload.scenario_id IS NOT DISTINCT FROM journey.scenario_id
      JOIN public.journeys_channelendpoint AS endpoint
        ON endpoint.id = NEW.channel_endpoint_id
       AND endpoint.journey_id = journey.id
       AND endpoint.organization_id = journey.organization_id
       AND endpoint.execution_mode = journey.execution_mode
       AND endpoint.simulation = journey.simulation
       AND endpoint.scenario_id IS NOT DISTINCT FROM journey.scenario_id
     WHERE journey.id = NEW.journey_id
       AND journey.organization_id = NEW.organization_id
       AND journey.execution_mode = NEW.execution_mode
       AND journey.simulation = NEW.simulation
       AND journey.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SMTP delivery ledger scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_smtp_audited_payload_scope
ON public.journeys_smtpauditedmessagepayload;
CREATE TRIGGER growth_smtp_audited_payload_scope
BEFORE INSERT OR UPDATE ON public.journeys_smtpauditedmessagepayload
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_smtp_audited_payload_scope();

DROP TRIGGER IF EXISTS growth_smtp_delivery_ledger_scope
ON public.journeys_smtpdeliveryledgerentry;
CREATE TRIGGER growth_smtp_delivery_ledger_scope
BEFORE INSERT OR UPDATE ON public.journeys_smtpdeliveryledgerentry
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_smtp_delivery_ledger_scope();
"""


DROP_SCOPE_SQL = r"""
DROP TRIGGER IF EXISTS growth_smtp_delivery_ledger_scope
ON public.journeys_smtpdeliveryledgerentry;
DROP TRIGGER IF EXISTS growth_smtp_audited_payload_scope
ON public.journeys_smtpauditedmessagepayload;
DROP FUNCTION IF EXISTS public.growth_enforce_smtp_delivery_ledger_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_smtp_audited_payload_scope();
"""


def install_smtp_sandbox_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(MODE_ROLES)],
        )
        available = {row[0] for row in cursor.fetchall()}
        missing = sorted(set(MODE_ROLES) - available)
        if missing:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")
        for table in TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
            for role, mode in MODE_ROLES.items():
                role_sql = quote(role)
                policy_sql = quote(f"growth_journey_mode_{mode.lower()}")
                cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
                cursor.execute(
                    f"CREATE POLICY {policy_sql} ON {table_sql} "
                    f"FOR ALL TO {role_sql} "
                    f"USING (execution_mode = '{mode}') "
                    f"WITH CHECK (execution_mode = '{mode}')"
                )
            cursor.execute(
                f"GRANT SELECT, INSERT ON TABLE {table_sql} TO {quote('showra_growth_sandbox')}"
            )
        ledger_sql = quote("journeys_smtpdeliveryledgerentry")
        sandbox_role_sql = quote("showra_growth_sandbox")
        update_columns = ", ".join(
            quote(column) for column in UPDATE_COLUMNS["journeys_smtpdeliveryledgerentry"]
        )
        cursor.execute(
            f"GRANT UPDATE ({update_columns}) ON TABLE {ledger_sql} TO {sandbox_role_sql}"
        )
        cursor.execute(SCOPE_SQL)


def remove_smtp_sandbox_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(DROP_SCOPE_SQL)
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        for table in TABLES:
            table_sql = quote(table)
            for mode in MODE_ROLES.values():
                policy_sql = quote(f"growth_journey_mode_{mode.lower()}")
                cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
            cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")


class Migration(migrations.Migration):
    dependencies = [
        ("journeys", "0013_delivery_authorization_fence_v2"),
        ("organizations", "0002_add_operator_role"),
        ("portfolio", "0006_live_readiness_pre_mandate_ledger"),
    ]

    operations = [
        migrations.CreateModel(
            name="SmtpAuditedMessagePayload",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        max_length=16,
                    ),
                ),
                ("correlation_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("simulation", models.BooleanField(default=False)),
                ("schema_version", models.CharField(max_length=64)),
                ("message_document", models.JSONField()),
                (
                    "message_document_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("page_url", models.CharField(max_length=2048)),
                ("unsubscribe_url", models.CharField(max_length=2048)),
                ("sender_identity_ref", models.CharField(max_length=160)),
                ("content_audit_receipt_ref", models.CharField(max_length=160, unique=True)),
                (
                    "content_audit_receipt_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "payload_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("frozen_at", models.DateTimeField()),
                (
                    "channel_endpoint",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="smtp_audited_message_payloads",
                        to="journeys.channelendpoint",
                    ),
                ),
                (
                    "journey",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="smtp_audited_message_payloads",
                        to="journeys.prospectjourney",
                    ),
                ),
                (
                    "message_version",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="smtp_audited_payload",
                        to="journeys.messageversion",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "scenario",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="portfolio.simulationscenario",
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.CreateModel(
            name="SmtpDeliveryLedgerEntry",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        max_length=16,
                    ),
                ),
                ("correlation_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("simulation", models.BooleanField(default=False)),
                ("provider_id", models.CharField(max_length=160)),
                ("provider_version", models.CharField(max_length=160)),
                ("prepared_delivery_id", models.CharField(max_length=160)),
                ("idempotency_key", models.CharField(max_length=160)),
                (
                    "request_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("envelope_document", models.JSONField()),
                (
                    "envelope_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("PREPARED", "Prepared"),
                            ("SENDING", "Sending"),
                            ("ACCEPTED", "Accepted"),
                            ("FAILED", "Failed"),
                            ("UNKNOWN", "Unknown"),
                        ],
                        default="PREPARED",
                        max_length=16,
                    ),
                ),
                ("delivery_id", models.CharField(blank=True, max_length=160)),
                ("provider_receipt_ref", models.CharField(blank=True, max_length=160)),
                ("result_document", models.JSONField(blank=True, default=dict)),
                (
                    "result_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("send_claimed_at", models.DateTimeField(blank=True, null=True)),
                ("terminal_at", models.DateTimeField(blank=True, null=True)),
                (
                    "channel_endpoint",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="smtp_delivery_ledger_entries",
                        to="journeys.channelendpoint",
                    ),
                ),
                (
                    "journey",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="smtp_delivery_ledger_entries",
                        to="journeys.prospectjourney",
                    ),
                ),
                (
                    "message_payload",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="delivery_ledger_entries",
                        to="journeys.smtpauditedmessagepayload",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "scenario",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="portfolio.simulationscenario",
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.AddConstraint(
            model_name="smtpauditedmessagepayload",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode__in", ["DRY_RUN", "SANDBOX", "LIVE"])),
                name="journeys_smtpauditedmessagepayload_mode_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpauditedmessagepayload",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("scenario__isnull", True), ("simulation", False)),
                    models.Q(
                        ("execution_mode__in", ["DRY_RUN", "SANDBOX"]),
                        ("scenario__isnull", False),
                        ("simulation", True),
                    ),
                    _connector="OR",
                ),
                name="journeys_smtpauditedmessagepayload_sim_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpauditedmessagepayload",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "SANDBOX"), ("simulation", True)),
                name="journey_smtp_payload_sandbox_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode__in", ["DRY_RUN", "SANDBOX", "LIVE"])),
                name="journeys_smtpdeliveryledgerentry_mode_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("scenario__isnull", True), ("simulation", False)),
                    models.Q(
                        ("execution_mode__in", ["DRY_RUN", "SANDBOX"]),
                        ("scenario__isnull", False),
                        ("simulation", True),
                    ),
                    _connector="OR",
                ),
                name="journeys_smtpdeliveryledgerentry_sim_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "SANDBOX"), ("simulation", True)),
                name="journey_smtp_ledger_sandbox_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.UniqueConstraint(
                fields=("organization", "prepared_delivery_id"),
                name="journey_smtp_prepared_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.UniqueConstraint(
                fields=(
                    "organization",
                    "execution_mode",
                    "scenario",
                    "idempotency_key",
                ),
                name="journey_smtp_idempotency_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="smtpdeliveryledgerentry",
            constraint=models.UniqueConstraint(
                condition=~models.Q(("delivery_id", "")),
                fields=("organization", "delivery_id"),
                name="journey_smtp_delivery_uniq",
            ),
        ),
        migrations.RunPython(install_smtp_sandbox_guards, remove_smtp_sandbox_guards),
    ]
