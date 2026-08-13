from __future__ import annotations

import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

TABLE = "market_research_canonicalsourcefetchv2authoritypin"
_DENIED_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)


def _install_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    quoted_roles = ", ".join(f'"{role}"' for role in _DENIED_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{TABLE} FROM {quoted_roles}")
        cursor.execute(
            f"""
            CREATE OR REPLACE FUNCTION public.growth_reject_canonical_fetch_v2_pin_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                RAISE EXCEPTION 'Canonical SourceFetch V2 authority pins are immutable'
                    USING ERRCODE = '55000';
            END
            $function$;

            CREATE TRIGGER market_canonical_fetch_v2_pin_immutable
            BEFORE UPDATE OR DELETE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_reject_canonical_fetch_v2_pin_mutation();
            """
        )


def _remove_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_canonical_fetch_v2_pin_immutable ON public.{TABLE}"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_reject_canonical_fetch_v2_pin_mutation()"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0026_persistent_source_locator_capability"),
    ]

    operations = [
        migrations.CreateModel(
            name="CanonicalSourceFetchV2AuthorityPin",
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
                        choices=[("LIVE", "Live")],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                ("registry_snapshot_document", models.JSONField()),
                (
                    "registry_snapshot_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("provider_config_document", models.JSONField()),
                (
                    "provider_capabilities_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("source_fetch_admission_document", models.JSONField()),
                (
                    "source_fetch_admission_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("authority_pin_document", models.JSONField()),
                (
                    "authority_pin_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "customer_side_effects",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "customer_write_operations",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "fetch_provider_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="canonical_v2_source_fetch_authority_pins",
                        to="market_research.searchproviderbinding",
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
                    "source_fetch_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="canonical_v2_authority_pin",
                        to="market_research.sourcefetchattempt",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("execution_mode", "LIVE")),
                        name=("market_research_canonicalsourcefetchv2authoritypin_live_only"),
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("simulation", False)),
                        name=("market_research_canonicalsourcefetchv2authoritypin_not_simulated"),
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("customer_side_effects", False),
                            ("customer_write_operations", False),
                        ),
                        name="market_research_canonical_fetch_v2_pin_read_only",
                    ),
                ]
            },
        ),
        migrations.RunPython(_install_security, _remove_security),
    ]
