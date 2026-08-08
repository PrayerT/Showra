import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

MODE_ROLES = {
    "showra_growth_dry_run": "DRY_RUN",
    "showra_growth_sandbox": "SANDBOX",
    "showra_growth_live": "LIVE",
}
TABLE = "experiments_simulationclockcheckpoint"

SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_simulation_clock_checkpoint_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.experiments_marketexperiment AS experiment
      JOIN public.portfolio_simulationscenario AS scenario
        ON scenario.id = NEW.scenario_id
       AND scenario.organization_id = NEW.organization_id
       AND scenario.execution_mode = NEW.execution_mode
       AND scenario.version = NEW.scenario_version
       AND scenario.content_hash = NEW.scenario_content_hash
       AND scenario.provider_fixture_versions = NEW.provider_fixture_versions
       AND scenario.status = 'ACTIVE'
       AND scenario.execution_profile = 'OFFLINE_REPLAY'
     WHERE experiment.id = NEW.experiment_id
       AND experiment.organization_id = NEW.organization_id
       AND experiment.execution_mode = 'DRY_RUN'
       AND experiment.execution_mode = NEW.execution_mode
       AND experiment.simulation = TRUE
       AND NEW.simulation = TRUE
       AND experiment.scenario_id = NEW.scenario_id
       AND experiment.correlation_id = NEW.correlation_id
       AND NEW.checkpoint_at >= scenario.clock_origin
       AND EXTRACT(MICROSECONDS FROM (NEW.checkpoint_at - scenario.clock_origin))::bigint
           % 1000000 = 0
       AND NEW.business_offset_seconds =
           EXTRACT(EPOCH FROM (NEW.checkpoint_at - scenario.clock_origin))::bigint;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SimulationClockCheckpoint scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_reject_simulation_clock_checkpoint_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION 'SimulationClockCheckpoint is immutable'
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS growth_simulation_clock_checkpoint_scope
    ON public.experiments_simulationclockcheckpoint;
CREATE TRIGGER growth_simulation_clock_checkpoint_scope
BEFORE INSERT ON public.experiments_simulationclockcheckpoint
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_simulation_clock_checkpoint_scope();

DROP TRIGGER IF EXISTS growth_simulation_clock_checkpoint_immutable
    ON public.experiments_simulationclockcheckpoint;
CREATE TRIGGER growth_simulation_clock_checkpoint_immutable
BEFORE UPDATE OR DELETE ON public.experiments_simulationclockcheckpoint
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_simulation_clock_checkpoint_mutation();
"""

DROP_SQL = r"""
DROP TRIGGER IF EXISTS growth_simulation_clock_checkpoint_immutable
    ON public.experiments_simulationclockcheckpoint;
DROP TRIGGER IF EXISTS growth_simulation_clock_checkpoint_scope
    ON public.experiments_simulationclockcheckpoint;
DROP FUNCTION IF EXISTS public.growth_reject_simulation_clock_checkpoint_mutation();
DROP FUNCTION IF EXISTS public.growth_enforce_simulation_clock_checkpoint_scope();
"""


def install_rls_scope_and_grants(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, "
            "rolinherit, rolreplication, rolbypassrls, rolcanlogin "
            "FROM pg_roles WHERE rolname = ANY(%s)",
            [list(MODE_ROLES)],
        )
        roles = {row[0]: row[1:] for row in cursor.fetchall()}
        missing = sorted(set(MODE_ROLES) - set(roles))
        if missing:
            raise RuntimeError(
                "Growth mode roles are missing; run make growth-mode-role-init first: "
                + ", ".join(missing)
            )
        safe_attributes = (False, False, False, False, False, False, True)
        unsafe = sorted(role for role, attrs in roles.items() if attrs != safe_attributes)
        if unsafe:
            raise RuntimeError("Growth mode roles are not fail-closed: " + ", ".join(unsafe))

        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        table_sql = quote(TABLE)
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {roles_sql}")
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
        cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
        for role, mode in MODE_ROLES.items():
            policy = quote(f"growth_clock_mode_{mode.lower()}")
            cursor.execute(f"DROP POLICY IF EXISTS {policy} ON {table_sql}")
            cursor.execute(
                f"CREATE POLICY {policy} ON {table_sql} FOR ALL TO {quote(role)} "
                f"USING (execution_mode = '{mode}') "
                f"WITH CHECK (execution_mode = '{mode}')"
            )
        cursor.execute(SCOPE_SQL)
        cursor.execute(f"GRANT SELECT, INSERT ON TABLE {table_sql} TO {roles_sql}")


def remove_rls_scope_and_grants(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        roles_sql = ", ".join(quote(role) for role in MODE_ROLES)
        table_sql = quote(TABLE)
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {roles_sql}")
        cursor.execute(DROP_SQL)
        for mode in MODE_ROLES.values():
            cursor.execute(
                f"DROP POLICY IF EXISTS {quote(f'growth_clock_mode_{mode.lower()}')} ON {table_sql}"
            )
        cursor.execute(f"ALTER TABLE {table_sql} DISABLE ROW LEVEL SECURITY")


class Migration(migrations.Migration):
    dependencies = [
        ("experiments", "0003_growth_program_promotion_guard"),
        ("journeys", "0007_delivery_reservation_attempt_link"),
    ]

    operations = [
        migrations.CreateModel(
            name="SimulationClockCheckpoint",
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
                (
                    "checkpoint_kind",
                    models.CharField(
                        choices=[
                            ("DELIVERY", "Delivery"),
                            ("ENGAGEMENT_EVENT", "Engagement event"),
                            ("FOLLOWUP_TIMER", "Follow-up timer"),
                            ("EVALUATION_DEADLINE", "Evaluation deadline"),
                        ],
                        max_length=32,
                    ),
                ),
                ("checkpoint_at", models.DateTimeField()),
                ("business_offset_seconds", models.PositiveBigIntegerField()),
                ("source_ref", models.CharField(max_length=512)),
                ("source_state", models.CharField(max_length=64)),
                ("source_receipt_ref", models.CharField(max_length=1024)),
                (
                    "source_hash",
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
                ("timeline_ref", models.CharField(max_length=1024)),
                (
                    "timeline_content_hash",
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
                ("scenario_version", models.PositiveBigIntegerField()),
                (
                    "scenario_content_hash",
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
                ("provider_fixture_versions", models.JSONField(default=dict)),
                ("checkpoint_version", models.PositiveBigIntegerField(default=1)),
                (
                    "content_hash",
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
                    "experiment",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="simulation_clock_checkpoints",
                        to="experiments.marketexperiment",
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
            options={
                "abstract": False,
                "indexes": [
                    models.Index(
                        fields=["experiment", "checkpoint_at"],
                        name="exp_sim_clock_exp_time_idx",
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(execution_mode__in=["DRY_RUN", "SANDBOX", "LIVE"]),
                        name="experiments_simulationclockcheckpoint_mode_valid",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(simulation=False, scenario__isnull=True)
                            | models.Q(
                                simulation=True,
                                scenario__isnull=False,
                                execution_mode__in=["DRY_RUN", "SANDBOX"],
                            )
                        ),
                        name="experiments_simulationclockcheckpoint_sim_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            checkpoint_kind__in=[
                                "DELIVERY",
                                "ENGAGEMENT_EVENT",
                                "FOLLOWUP_TIMER",
                                "EVALUATION_DEADLINE",
                            ]
                        ),
                        name="exp_sim_clock_kind_valid",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(checkpoint_version__gte=1) & models.Q(scenario_version__gte=1)
                        ),
                        name="exp_sim_clock_versions_positive",
                    ),
                    models.UniqueConstraint(
                        fields=("experiment", "source_ref", "source_hash"),
                        name="exp_sim_clock_source_hash_uniq",
                    ),
                    models.UniqueConstraint(
                        fields=("experiment", "source_ref", "checkpoint_version"),
                        name="exp_sim_clock_source_ver_uniq",
                    ),
                ],
            },
        ),
        migrations.RunPython(install_rls_scope_and_grants, remove_rls_scope_and_grants),
    ]
