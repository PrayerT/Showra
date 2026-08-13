from __future__ import annotations

import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

TABLE = "market_research_jiangsuofficialregistryattempt"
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
            CREATE OR REPLACE FUNCTION public.growth_guard_jiangsu_registry_attempt_v1()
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
                   OR NEW.provider_id <> 'jiangsu-public-credit-registry-v1'
                   OR NEW.provider_version <> 'ucc-exact-company-table-v1'
                   OR NEW.source_id <> 'jiangsu-public-credit-registry'
                   OR NEW.jurisdiction <> 'CN-JS'
                   OR NEW.provider_config_hash <>
                      'sha256:83f199260136e2e160741b0b7bc6cd8df469954e10fc1e5232891ad76eb1ca47'
                   OR NEW.source_policy_hash <>
                      'sha256:af22e1bd63348ab234edc0b5cd35a649deb8393b723b8ae5d90ca0e868d85e14'
                   OR NEW.network_policy_hash <>
                      'sha256:1de38afadc512ddf117879dad8e44aaa318f3463d11b5c220a744536169abb37'
                   OR jsonb_typeof(NEW.authority_document) <> 'object'
                   OR public.growth_jsonb_object_length(NEW.authority_document) <> 17
                   OR NOT NEW.authority_document ?& ARRAY[
                       'schema_version', 'authority_ref', 'authority_hash',
                       'provider_id', 'provider_version', 'source_id',
                       'jurisdiction', 'purpose', 'provider_config_hash',
                       'source_policy_hash', 'network_policy_hash',
                       'receipt_key_id', 'receipt_key_version', 'admitted_at',
                       'expires_at', 'customer_side_effect_count',
                       'customer_write_operations'
                   ]
                   OR NEW.authority_document ->> 'schema_version'
                      IS DISTINCT FROM 'showra.jiangsu-registry-authority.v1'
                   OR NEW.authority_document ->> 'authority_ref'
                      IS DISTINCT FROM NEW.authority_ref
                   OR NEW.authority_document ->> 'authority_hash'
                      IS DISTINCT FROM NEW.authority_hash
                   OR NEW.authority_document ->> 'provider_id'
                      IS DISTINCT FROM NEW.provider_id
                   OR NEW.authority_document ->> 'provider_version'
                      IS DISTINCT FROM NEW.provider_version
                   OR NEW.authority_document ->> 'source_id'
                      IS DISTINCT FROM NEW.source_id
                   OR NEW.authority_document ->> 'jurisdiction'
                      IS DISTINCT FROM NEW.jurisdiction
                   OR NEW.authority_document ->> 'purpose'
                      IS DISTINCT FROM 'legal-entity-verification'
                   OR NEW.authority_document ->> 'provider_config_hash'
                      IS DISTINCT FROM NEW.provider_config_hash
                   OR NEW.authority_document ->> 'source_policy_hash'
                      IS DISTINCT FROM NEW.source_policy_hash
                   OR NEW.authority_document ->> 'network_policy_hash'
                      IS DISTINCT FROM NEW.network_policy_hash
                   OR NEW.authority_document ->> 'receipt_key_id'
                      IS DISTINCT FROM NEW.receipt_key_id
                   OR NEW.authority_document ->> 'receipt_key_version'
                      IS DISTINCT FROM NEW.receipt_key_version
                   OR NEW.authority_document -> 'customer_side_effect_count'
                      IS DISTINCT FROM '0'::jsonb
                   OR NEW.authority_document -> 'customer_write_operations'
                      IS DISTINCT FROM 'false'::jsonb
                   OR NEW.authority_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(
                          NEW.authority_document - ARRAY['authority_ref', 'authority_hash']
                      )
                   OR NEW.authority_ref IS DISTINCT FROM
                      'jiangsu-registry-authority:' || substring(NEW.authority_hash from 8)
                   OR (NEW.authority_document ->> 'admitted_at')::timestamptz
                      > NEW.reserved_at
                   OR NEW.reserved_at >=
                      (NEW.authority_document ->> 'expires_at')::timestamptz
                   OR NEW.reservation_expires_at >
                      (NEW.authority_document ->> 'expires_at')::timestamptz
                   OR (NEW.authority_document ->> 'expires_at')::timestamptz
                      - (NEW.authority_document ->> 'admitted_at')::timestamptz
                      > interval '24 hours'
                   OR NEW.reservation_expires_at <= NEW.reserved_at
                   OR jsonb_typeof(NEW.request_document) <> 'object'
                   OR public.growth_jsonb_object_length(NEW.request_document) <> 7
                   OR NOT NEW.request_document ?& ARRAY[
                       'contract_version', 'registry_attempt_ref',
                       'provider_binding_ref', 'legal_name',
                       'registration_identifier', 'jurisdiction', 'request_nonce'
                   ]
                   OR NEW.request_document ->> 'contract_version'
                      IS DISTINCT FROM 'jiangsu-official-registry-execution-v1'
                   OR NEW.request_document ->> 'registry_attempt_ref'
                      IS DISTINCT FROM NEW.id::text
                   OR NEW.request_document ->> 'provider_binding_ref'
                      IS DISTINCT FROM NEW.authority_ref
                   OR NEW.request_document ->> 'legal_name'
                      IS DISTINCT FROM NEW.legal_name
                   OR NEW.request_document ->> 'registration_identifier'
                      IS DISTINCT FROM NEW.registration_identifier
                   OR NEW.request_document ->> 'jurisdiction'
                      IS DISTINCT FROM NEW.jurisdiction
                   OR NEW.request_document ->> 'request_nonce'
                      IS DISTINCT FROM NEW.request_nonce
                   OR NEW.request_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(NEW.request_document)
                   OR NOT EXISTS (
                       SELECT 1
                         FROM public.market_research_cninfoissuerprofileattempt AS profile
                         JOIN public.market_research_searchcandidateobservation AS candidate
                           ON candidate.id = NEW.candidate_observation_id
                          AND candidate.organization_id = NEW.organization_id
                          AND candidate.provider_candidate_ref =
                              profile.canonical_candidate_ref
                          AND candidate.legal_name_hint = NEW.legal_name
                          AND candidate.jurisdiction_hint = NEW.jurisdiction
                          AND candidate.registration_identifier_hint = ''
                          AND candidate.official_domain_hint = ''
                        WHERE profile.id = NEW.issuer_profile_attempt_id
                          AND profile.organization_id = NEW.organization_id
                          AND profile.status = 'SUCCEEDED'
                          AND profile.provider_receipt_verified
                          AND profile.result_document ->> 'legal_name' = NEW.legal_name
                          AND profile.result_document ->> 'geographic_region' =
                              NEW.jurisdiction
                          AND profile.result_document ->> 'evidence_level' =
                              'ISSUER_PROFILE_ORIGIN_ONLY'
                          AND profile.result_document -> 'semantic_grants' = '[]'::jsonb
                   ) THEN
                    RAISE EXCEPTION 'Jiangsu registry request lineage is invalid'
                        USING ERRCODE = '23514';
                END IF;

                IF TG_OP = 'INSERT' THEN
                    IF NEW.status <> 'RESERVED'
                       OR NEW.network_started_at IS NOT NULL
                       OR NEW.completed_at IS NOT NULL
                       OR NEW.error_code <> ''
                       OR NEW.result_document <> '{{}}'::jsonb
                       OR NEW.result_hash <> ''
                       OR NEW.registry_document_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'Jiangsu registry attempt must begin RESERVED'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                immutable_old := to_jsonb(OLD) - ARRAY[
                    'updated_at', 'network_started_at', 'completed_at', 'status',
                    'error_code', 'result_document', 'result_hash',
                    'registry_document_hash', 'provider_receipt_payload_hash',
                    'provider_receipt_verified'
                ];
                immutable_new := to_jsonb(NEW) - ARRAY[
                    'updated_at', 'network_started_at', 'completed_at', 'status',
                    'error_code', 'result_document', 'result_hash',
                    'registry_document_hash', 'provider_receipt_payload_hash',
                    'provider_receipt_verified'
                ];
                IF immutable_new IS DISTINCT FROM immutable_old THEN
                    RAISE EXCEPTION 'Jiangsu registry immutable lineage changed'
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
                       OR NEW.registry_document_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'Jiangsu registry START is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                IF OLD.status = 'RUNNING' AND NEW.status = 'SUCCEEDED' THEN
                    IF NEW.completed_at IS NULL
                       OR NEW.completed_at < NEW.network_started_at
                       OR NEW.error_code <> ''
                       OR jsonb_typeof(NEW.result_document) <> 'object'
                       OR public.growth_jsonb_object_length(NEW.result_document) <> 27
                       OR NOT NEW.result_document ?& ARRAY[
                           'contract_version', 'provider_id', 'provider_version',
                           'endpoint_origin', 'registry_attempt_ref',
                           'provider_binding_ref', 'request_hash', 'legal_name',
                           'registration_identifier', 'jurisdiction',
                           'operating_status', 'registry_status_label',
                           'registered_on', 'evidence_level', 'verified_fact_codes',
                           'semantic_grants', 'official_domain',
                           'registry_document_hash', 'captured_at', 'receipt_key_id',
                           'receipt_key_version', 'cookies_persisted',
                           'raw_html_persisted', 'simulation',
                           'customer_side_effect_count',
                           'provider_receipt_payload_hash', 'provider_receipt_hmac'
                       ]
                       OR NEW.result_document ->> 'contract_version'
                          IS DISTINCT FROM 'jiangsu-official-registry-contract-v1'
                       OR NEW.result_document ->> 'provider_id'
                          IS DISTINCT FROM NEW.provider_id
                       OR NEW.result_document ->> 'provider_version'
                          IS DISTINCT FROM NEW.provider_version
                       OR NEW.result_document ->> 'endpoint_origin'
                          IS DISTINCT FROM 'https://credit.jiangsu.gov.cn/'
                       OR NEW.result_document ->> 'registry_attempt_ref'
                          IS DISTINCT FROM NEW.id::text
                       OR NEW.result_document ->> 'provider_binding_ref'
                          IS DISTINCT FROM NEW.authority_ref
                       OR NEW.result_document ->> 'request_hash'
                          IS DISTINCT FROM NEW.request_hash
                       OR NEW.result_document ->> 'legal_name'
                          IS DISTINCT FROM NEW.legal_name
                       OR NEW.result_document ->> 'registration_identifier'
                          IS DISTINCT FROM NEW.registration_identifier
                       OR NEW.result_document ->> 'jurisdiction'
                          IS DISTINCT FROM NEW.jurisdiction
                       OR NEW.result_document ->> 'evidence_level'
                          IS DISTINCT FROM 'OFFICIAL_REGISTRY_RECORD'
                       OR NEW.result_document -> 'verified_fact_codes'
                          IS DISTINCT FROM
                          '["LEGAL_NAME","REGISTRATION_IDENTIFIER",\
                            "OPERATING_STATUS","JURISDICTION"]'::jsonb
                       OR NEW.result_document -> 'semantic_grants'
                          IS DISTINCT FROM '[]'::jsonb
                       OR NEW.result_document -> 'official_domain'
                          IS DISTINCT FROM 'null'::jsonb
                       OR NEW.result_document ->> 'receipt_key_id'
                          IS DISTINCT FROM NEW.receipt_key_id
                       OR NEW.result_document ->> 'receipt_key_version'
                          IS DISTINCT FROM NEW.receipt_key_version
                       OR NEW.result_document -> 'cookies_persisted'
                          IS DISTINCT FROM 'false'::jsonb
                       OR NEW.result_document -> 'raw_html_persisted'
                          IS DISTINCT FROM 'false'::jsonb
                       OR NEW.result_document -> 'simulation'
                          IS DISTINCT FROM 'false'::jsonb
                       OR NEW.result_document -> 'customer_side_effect_count'
                          IS DISTINCT FROM '0'::jsonb
                       OR (NEW.result_document ->> 'captured_at')::timestamptz
                          < NEW.network_started_at
                       OR (NEW.result_document ->> 'captured_at')::timestamptz
                          >= NEW.reservation_expires_at
                       OR (NEW.result_document ->> 'captured_at')::timestamptz
                          > NEW.completed_at
                       OR NEW.registry_document_hash IS DISTINCT FROM
                          NEW.result_document ->> 'registry_document_hash'
                       OR NEW.registry_document_hash IS DISTINCT FROM
                          public.growth_canonical_sha256(
                              jsonb_build_object(
                                  'schema_version',
                                  'showra.jiangsu-official-registry-allowlist.v1',
                                  'legal_name', NEW.result_document -> 'legal_name',
                                  'registration_identifier',
                                  NEW.result_document -> 'registration_identifier',
                                  'jurisdiction', NEW.result_document -> 'jurisdiction',
                                  'operating_status',
                                  NEW.result_document -> 'operating_status',
                                  'registry_status_label',
                                  NEW.result_document -> 'registry_status_label',
                                  'registered_on', NEW.result_document -> 'registered_on'
                              )
                          )
                       OR NEW.result_hash IS DISTINCT FROM
                          public.growth_canonical_sha256(NEW.result_document)
                       OR NEW.provider_receipt_payload_hash IS DISTINCT FROM
                          NEW.result_document ->> 'provider_receipt_payload_hash'
                       OR NOT NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'Jiangsu registry receipt is invalid'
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
                       OR NEW.registry_document_hash <> ''
                       OR NEW.provider_receipt_payload_hash <> ''
                       OR NEW.provider_receipt_verified THEN
                        RAISE EXCEPTION 'Jiangsu registry failure settlement is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                RAISE EXCEPTION 'Jiangsu registry lifecycle transition is invalid'
                    USING ERRCODE = '55000';
            END
            $function$;

            CREATE OR REPLACE FUNCTION public.growth_reject_jiangsu_registry_delete_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                RAISE EXCEPTION 'Jiangsu registry attempts cannot be deleted'
                    USING ERRCODE = '55000';
            END
            $function$;

            DROP TRIGGER IF EXISTS market_jiangsu_registry_guard ON public.{TABLE};
            CREATE TRIGGER market_jiangsu_registry_guard
            BEFORE INSERT OR UPDATE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_jiangsu_registry_attempt_v1();

            DROP TRIGGER IF EXISTS market_jiangsu_registry_reject_delete
              ON public.{TABLE};
            CREATE TRIGGER market_jiangsu_registry_reject_delete
            BEFORE DELETE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_reject_jiangsu_registry_delete_v1();
            """
        )


def _remove_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP TRIGGER IF EXISTS market_jiangsu_registry_guard ON public.{TABLE}")
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_jiangsu_registry_reject_delete ON public.{TABLE}"
        )
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_guard_jiangsu_registry_attempt_v1()")
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_reject_jiangsu_registry_delete_v1()")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0028_cninfoissuerprofileattempt"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="JiangsuOfficialRegistryAttempt",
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
                ("correlation_id", models.UUIDField(default=uuid.uuid4, editable=False)),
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
                    "authority_ref",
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
                ("authority_document", models.JSONField()),
                (
                    "authority_hash",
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
                ("provider_id", models.CharField(max_length=128)),
                ("provider_version", models.CharField(max_length=128)),
                ("source_id", models.CharField(max_length=128)),
                (
                    "provider_config_hash",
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
                    "source_policy_hash",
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
                    "network_policy_hash",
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
                    "receipt_key_id",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                (
                    "receipt_key_version",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("legal_name", models.CharField(max_length=200)),
                ("registration_identifier", models.CharField(max_length=18)),
                (
                    "jurisdiction",
                    models.CharField(default="CN-JS", editable=False, max_length=16),
                ),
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
                                message="Expected an uppercase machine-readable reason code.",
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
                    "registry_document_hash",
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
                    "candidate_observation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="jiangsu_registry_attempts",
                        to="market_research.searchcandidateobservation",
                    ),
                ),
                (
                    "issuer_profile_attempt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="jiangsu_registry_attempts",
                        to="market_research.cninfoissuerprofileattempt",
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
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("execution_mode", "LIVE")),
                        name=("market_research_jiangsuofficialregistryattempt_live_only"),
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("simulation", False)),
                        name=("market_research_jiangsuofficialregistryattempt_not_simulated"),
                    ),
                    models.UniqueConstraint(
                        fields=("candidate_observation", "registration_identifier"),
                        name="market_research_jiangsu_registry_candidate_uscc_once",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reservation_expires_at__gt", models.F("reserved_at"))),
                        name="market_research_jiangsu_registry_reservation_valid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("jurisdiction", "CN-JS")),
                        name="market_research_jiangsu_registry_jurisdiction_exact",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("customer_side_effects", False),
                            ("customer_write_operations", False),
                        ),
                        name="market_research_jiangsu_registry_read_only",
                    ),
                ]
            },
        ),
        migrations.RunPython(_install_security, _remove_security),
    ]
