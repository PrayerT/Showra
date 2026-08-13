from __future__ import annotations

import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

TABLE = "market_research_cninfoissuerprofileattempt"
DENIED_WORKER_ROLES = (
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
    quoted_roles = ", ".join(f'"{role}"' for role in DENIED_WORKER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{TABLE} FROM {quoted_roles}")
        cursor.execute(
            f"""
            CREATE OR REPLACE FUNCTION public.growth_guard_cninfo_issuer_profile_attempt_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            DECLARE
                immutable_old jsonb;
                immutable_new jsonb;
            BEGIN
                IF NEW.execution_mode <> 'LIVE' OR NEW.simulation
                   OR NEW.customer_side_effects OR NEW.customer_write_operations
                   OR jsonb_typeof(NEW.request_document) <> 'object'
                   OR public.growth_jsonb_object_length(NEW.request_document) <> 12
                   OR NOT NEW.request_document ?& ARRAY[
                       'contract_version', 'profile_attempt_ref',
                       'parent_search_attempt_ref', 'provider_binding_ref',
                       'target_ref', 'target_hash', 'canonical_candidate_ref',
                       'security_code',
                       'cninfo_organization_id', 'issuer_name_hint',
                       'geographic_regions', 'request_nonce'
                   ]
                   OR NEW.request_document ->> 'contract_version'
                      IS DISTINCT FROM 'cninfo-issuer-profile-execution-v1'
                   OR NEW.request_document ->> 'profile_attempt_ref'
                      IS DISTINCT FROM NEW.id::text
                   OR NEW.request_document ->> 'parent_search_attempt_ref'
                      IS DISTINCT FROM NEW.parent_search_attempt_id::text
                   OR NEW.request_document ->> 'provider_binding_ref'
                      IS DISTINCT FROM NEW.search_provider_binding_id::text
                   OR NEW.request_document ->> 'target_ref'
                      IS DISTINCT FROM NEW.target_ref
                   OR NEW.request_document ->> 'target_hash'
                      IS DISTINCT FROM NEW.target_hash
                   OR NEW.request_document ->> 'canonical_candidate_ref'
                      IS DISTINCT FROM NEW.canonical_candidate_ref
                   OR NEW.request_document ->> 'security_code'
                      IS DISTINCT FROM NEW.security_code
                   OR NEW.request_document ->> 'cninfo_organization_id'
                      IS DISTINCT FROM NEW.cninfo_organization_id
                   OR NEW.request_document ->> 'issuer_name_hint'
                      IS DISTINCT FROM NEW.issuer_name_hint
                   OR NEW.request_document -> 'geographic_regions'
                      IS DISTINCT FROM NEW.geographic_regions
                   OR NEW.request_document ->> 'request_nonce'
                      IS DISTINCT FROM NEW.request_nonce
                   OR jsonb_typeof(NEW.geographic_regions) <> 'array'
                   OR jsonb_array_length(NEW.geographic_regions) NOT BETWEEN 1 AND 16
                   OR NEW.request_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(NEW.request_document)
                   OR NEW.reservation_expires_at <= NEW.reserved_at
                   OR NOT EXISTS (
                       SELECT 1
                         FROM public.market_research_searchattempt AS attempt
                         JOIN public.market_research_searchrun AS run
                           ON run.id = attempt.search_run_id
                          AND run.organization_id = NEW.organization_id
                          AND run.provider_binding_id = NEW.search_provider_binding_id
                         JOIN public.market_research_liveshadowstudy AS study
                           ON study.id = run.study_id
                          AND study.organization_id = NEW.organization_id
                          AND study.admitted_at <= NEW.reserved_at
                          AND NEW.reserved_at < study.expires_at
                         JOIN public.market_research_searchprovideradmission AS admission
                           ON admission.id = NEW.provider_admission_id
                          AND admission.organization_id = NEW.organization_id
                          AND admission.provider_binding_id = NEW.search_provider_binding_id
                          AND admission.issued_at <= NEW.reserved_at
                          AND NEW.reserved_at < admission.expires_at
                        WHERE attempt.id = NEW.parent_search_attempt_id
                          AND attempt.organization_id = NEW.organization_id
                          AND attempt.provider_admission_id = NEW.provider_admission_id
                          AND attempt.status IN ('RUNNING', 'SUCCEEDED')
                   ) THEN
                    RAISE EXCEPTION 'CNInfo issuer profile request lineage is invalid'
                        USING ERRCODE = '23514';
                END IF;

                IF TG_OP = 'INSERT' THEN
                    IF NEW.status <> 'RESERVED'
                       OR NEW.network_started_at IS NOT NULL
                       OR NEW.completed_at IS NOT NULL
                       OR NEW.error_code <> ''
                       OR NEW.result_document <> '{{}}'::jsonb
                       OR NEW.result_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'CNInfo issuer profile must begin RESERVED'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                immutable_old := to_jsonb(OLD) - ARRAY[
                    'updated_at', 'network_started_at', 'completed_at', 'status',
                    'error_code', 'result_document', 'result_hash',
                    'provider_receipt_payload_hash', 'provider_receipt_verified'
                ];
                immutable_new := to_jsonb(NEW) - ARRAY[
                    'updated_at', 'network_started_at', 'completed_at', 'status',
                    'error_code', 'result_document', 'result_hash',
                    'provider_receipt_payload_hash', 'provider_receipt_verified'
                ];
                IF immutable_new IS DISTINCT FROM immutable_old THEN
                    RAISE EXCEPTION 'CNInfo issuer profile immutable lineage changed'
                        USING ERRCODE = '55000';
                END IF;

                IF OLD.status = 'RESERVED' AND NEW.status = 'RUNNING' THEN
                    IF NEW.network_started_at IS NULL
                       OR NEW.network_started_at < NEW.reserved_at
                       OR NEW.network_started_at >= NEW.reservation_expires_at
                       OR NEW.completed_at IS NOT NULL
                       OR NEW.error_code <> ''
                       OR NEW.result_document <> '{{}}'::jsonb
                       OR NEW.result_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'CNInfo issuer profile START is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                IF OLD.status = 'RUNNING' AND NEW.status = 'SUCCEEDED' THEN
                    IF NEW.completed_at IS NULL
                       OR NEW.completed_at < NEW.network_started_at
                       OR NEW.error_code <> ''
                       OR jsonb_typeof(NEW.result_document) <> 'object'
                       OR public.growth_jsonb_object_length(NEW.result_document) <> 31
                       OR NOT NEW.result_document ?& ARRAY[
                           'contract_version', 'provider_id', 'provider_version',
                           'endpoint_origin', 'profile_attempt_ref',
                           'parent_search_attempt_ref', 'provider_binding_ref',
                           'target_ref', 'target_hash', 'canonical_candidate_ref',
                           'request_hash',
                           'security_code', 'cninfo_organization_id',
                           'issuer_name_hint', 'legal_name', 'security_short_name',
                           'market', 'geographic_region', 'official_domain_hint',
                           'business_classification', 'evidence_level',
                           'semantic_grants', 'allowlisted_profile_hash',
                           'captured_at', 'receipt_key_id', 'receipt_key_version',
                           'cookies_persisted', 'simulation',
                           'customer_side_effect_count',
                           'provider_receipt_payload_hash', 'provider_receipt_hmac'
                       ]
                       OR NEW.result_document ->> 'contract_version'
                          IS DISTINCT FROM 'cninfo-issuer-profile-contract-v1'
                       OR NEW.result_document ->> 'profile_attempt_ref'
                          IS DISTINCT FROM NEW.id::text
                       OR NEW.result_document ->> 'parent_search_attempt_ref'
                          IS DISTINCT FROM NEW.parent_search_attempt_id::text
                       OR NEW.result_document ->> 'provider_binding_ref'
                          IS DISTINCT FROM NEW.search_provider_binding_id::text
                       OR NEW.result_document ->> 'target_ref'
                          IS DISTINCT FROM NEW.target_ref
                       OR NEW.result_document ->> 'target_hash'
                          IS DISTINCT FROM NEW.target_hash
                       OR NEW.result_document ->> 'canonical_candidate_ref'
                          IS DISTINCT FROM NEW.canonical_candidate_ref
                       OR NEW.result_document ->> 'request_hash'
                          IS DISTINCT FROM NEW.request_hash
                       OR NEW.result_document ->> 'security_code'
                          IS DISTINCT FROM NEW.security_code
                       OR NEW.result_document ->> 'cninfo_organization_id'
                          IS DISTINCT FROM NEW.cninfo_organization_id
                       OR NEW.result_document ->> 'issuer_name_hint'
                          IS DISTINCT FROM NEW.issuer_name_hint
                       OR NEW.result_document ->> 'evidence_level'
                          IS DISTINCT FROM 'ISSUER_PROFILE_ORIGIN_ONLY'
                       OR NEW.result_document -> 'semantic_grants' <> '[]'::jsonb
                       OR NEW.result_document -> 'cookies_persisted' <> 'false'::jsonb
                       OR NEW.result_document -> 'simulation' <> 'false'::jsonb
                       OR NEW.result_document -> 'customer_side_effect_count' <> '0'::jsonb
                       OR NEW.result_hash IS DISTINCT FROM
                          public.growth_canonical_sha256(NEW.result_document)
                       OR NEW.provider_receipt_payload_hash IS DISTINCT FROM
                          NEW.result_document ->> 'provider_receipt_payload_hash'
                       OR NOT NEW.provider_receipt_verified
                       OR NEW.result_document ->> 'allowlisted_profile_hash'
                          IS DISTINCT FROM public.growth_canonical_sha256(
                              jsonb_build_object(
                                  'schema_version',
                                  'showra.cninfo-issuer-profile-allowlist.v1',
                                  'legal_name', NEW.result_document -> 'legal_name',
                                  'security_short_name',
                                  NEW.result_document -> 'security_short_name',
                                  'security_code', NEW.result_document -> 'security_code',
                                  'market', NEW.result_document -> 'market',
                                  'geographic_region',
                                  NEW.result_document -> 'geographic_region',
                                  'official_domain_hint',
                                  NEW.result_document -> 'official_domain_hint',
                                  'business_classification',
                                  NEW.result_document -> 'business_classification'
                              )
                          ) THEN
                        RAISE EXCEPTION 'CNInfo issuer profile receipt is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                IF OLD.status = 'RUNNING'
                   AND NEW.status IN (
                       'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS', 'CANCELLED'
                   ) THEN
                    IF NEW.completed_at IS NULL OR NEW.error_code = ''
                       OR NEW.result_document <> '{{}}'::jsonb
                       OR NEW.result_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'CNInfo issuer profile failure settlement is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                RAISE EXCEPTION 'CNInfo issuer profile lifecycle transition is invalid'
                    USING ERRCODE = '55000';
            END
            $function$;

            CREATE OR REPLACE FUNCTION public.growth_reject_cninfo_issuer_profile_delete_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                RAISE EXCEPTION 'CNInfo issuer profile attempts cannot be deleted'
                    USING ERRCODE = '55000';
            END
            $function$;

            DROP TRIGGER IF EXISTS market_cninfo_issuer_profile_guard
              ON public.{TABLE};
            CREATE TRIGGER market_cninfo_issuer_profile_guard
            BEFORE INSERT OR UPDATE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_cninfo_issuer_profile_attempt_v1();

            DROP TRIGGER IF EXISTS market_cninfo_issuer_profile_reject_delete
              ON public.{TABLE};
            CREATE TRIGGER market_cninfo_issuer_profile_reject_delete
            BEFORE DELETE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_reject_cninfo_issuer_profile_delete_v1();
            """
        )


def _remove_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_cninfo_issuer_profile_guard ON public.{TABLE}"
        )
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_cninfo_issuer_profile_reject_delete ON public.{TABLE}"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_guard_cninfo_issuer_profile_attempt_v1()"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_reject_cninfo_issuer_profile_delete_v1()"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0027_canonical_source_fetch_v2_authority_pin"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="CninfoIssuerProfileAttempt",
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
                (
                    "operation_key",
                    models.CharField(
                        max_length=180,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "target_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "target_hash",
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
                    "canonical_candidate_ref",
                    models.CharField(
                        max_length=180,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("security_code", models.CharField(max_length=16)),
                ("cninfo_organization_id", models.CharField(max_length=32)),
                ("issuer_name_hint", models.CharField(max_length=80)),
                ("geographic_regions", models.JSONField()),
                (
                    "request_nonce",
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
                ("request_document", models.JSONField()),
                (
                    "request_hash",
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
                ("reserved_at", models.DateTimeField()),
                ("reservation_expires_at", models.DateTimeField()),
                ("network_started_at", models.DateTimeField(blank=True, null=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("RESERVED", "Reserved"),
                            ("RUNNING", "Running"),
                            ("SUCCEEDED", "Succeeded"),
                            ("FAILED_RETRYABLE", "Failed retryable"),
                            ("FAILED_TERMINAL", "Failed terminal"),
                            ("AMBIGUOUS", "Ambiguous"),
                            ("CANCELLED", "Cancelled"),
                        ],
                        default="RESERVED",
                        max_length=24,
                    ),
                ),
                (
                    "error_code",
                    models.CharField(
                        blank=True,
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected an uppercase machine-readable reason code."),
                                regex="^[A-Z][A-Z0-9_]*$",
                            )
                        ],
                    ),
                ),
                ("result_document", models.JSONField(blank=True, default=dict)),
                (
                    "result_hash",
                    models.CharField(
                        blank=True,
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
                    "provider_receipt_payload_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message=("Expected a canonical sha256:<64 lowercase hex> value."),
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("provider_receipt_verified", models.BooleanField(default=False)),
                (
                    "customer_side_effects",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "customer_write_operations",
                    models.BooleanField(default=False, editable=False),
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
                    "parent_search_attempt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cninfo_issuer_profile_attempts",
                        to="market_research.searchattempt",
                    ),
                ),
                (
                    "provider_admission",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cninfo_issuer_profile_attempts",
                        to="market_research.searchprovideradmission",
                    ),
                ),
                (
                    "search_provider_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cninfo_issuer_profile_attempts",
                        to="market_research.searchproviderbinding",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("execution_mode", "LIVE")),
                        name="market_research_cninfoissuerprofileattempt_live_only",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("simulation", False)),
                        name="market_research_cninfoissuerprofileattempt_not_simulated",
                    ),
                    models.UniqueConstraint(
                        fields=("parent_search_attempt", "target_ref"),
                        name="market_research_cninfo_profile_target_once",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reservation_expires_at__gt", models.F("reserved_at"))),
                        name="market_research_cninfo_profile_reservation_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("customer_side_effects", False),
                            ("customer_write_operations", False),
                        ),
                        name="market_research_cninfo_profile_read_only",
                    ),
                ]
            },
        ),
        migrations.RunPython(_install_security, _remove_security),
    ]
