from __future__ import annotations

import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

BUNDLE_TABLE = "market_research_legalentityidentityevidencebundle"
EVIDENCE_TABLE = "market_research_sourceevidencesnapshot"
DENIED_WORKER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)

SHA256_VALIDATOR = django.core.validators.RegexValidator(
    regex="^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)

LEGACY_EVIDENCE_SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_evidence_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $function$
BEGIN
    PERFORM 1
      FROM public.market_research_searchcandidateobservation AS candidate
      JOIN public.market_research_searchrun AS run
        ON run.id = candidate.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.source_id = NEW.source_id
       AND candidate.source_id = NEW.source_id
       AND run.source_policy_version = NEW.source_policy_version
       AND run.source_policy_hash = NEW.source_policy_hash
       AND run.authorization_basis = NEW.authorization_basis
       AND run.access_method = NEW.access_method
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = run.provider_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.supports_fetch
       AND NOT binding.persisted_personal_data
       AND binding.source_policy_document -> 'allowed_evidence_levels'
           ? NEW.evidence_level
      JOIN LATERAL jsonb_array_elements(candidate.source_ref_documents) AS ref
        ON ref ->> 'source_ref' = NEW.source_ref
       AND ref ->> 'source_id' = NEW.source_id
       AND ref ->> 'document_id' = NEW.document_id
       AND ref ->> 'source_uri' = NEW.source_uri
       AND ref ->> 'authorization_basis' = NEW.authorization_basis
       AND ref ->> 'access_method' = NEW.access_method
       AND ref ->> 'terms_content_hash'
           = binding.source_policy_document ->> 'terms_content_hash'
     WHERE candidate.id = NEW.candidate_observation_id
       AND candidate.organization_id = NEW.organization_id
       AND candidate.execution_mode = 'LIVE'
       AND NOT candidate.simulation
       AND NEW.evidence_level IN (
            'FETCHED_ORIGIN_SNAPSHOT', 'OFFICIAL_REGISTRY_RECORD'
       )
       AND NEW.source_ref_document_hash <>
           'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
       AND NEW.source_document_hash <>
           'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
       AND jsonb_typeof(NEW.source_document) = 'object'
       AND NEW.source_document ->> 'source_ref' = NEW.source_ref
       AND NEW.source_document ->> 'source_id' = NEW.source_id
       AND NEW.source_document ->> 'document_id' = NEW.document_id
       AND NEW.source_document ->> 'source_uri' = NEW.source_uri
       AND NEW.source_document ->> 'evidence_level' = NEW.evidence_level
       AND NEW.source_document ->> 'source_content_hash' = NEW.source_content_hash
       AND NEW.source_document ->> 'sanitized_content_hash' = NEW.sanitized_content_hash
       AND NEW.source_document -> 'persisted_personal_data' = 'false'::jsonb
       AND NEW.source_document ->> 'redaction_policy_version'
           = binding.redaction_policy_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SourceEvidenceSnapshot exact fetched-document lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$function$;
"""

REGISTRY_AWARE_EVIDENCE_SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_evidence_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $function$
DECLARE
    registry_row record;
    expected_registry_document jsonb;
BEGIN
    IF NEW.receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY' THEN
        SELECT registry.*
          INTO registry_row
          FROM public.market_research_jiangsuofficialregistryattempt AS registry
          JOIN public.market_research_searchcandidateobservation AS candidate
            ON candidate.id = registry.candidate_observation_id
           AND candidate.id = NEW.candidate_observation_id
           AND candidate.organization_id = NEW.organization_id
           AND candidate.execution_mode = 'LIVE'
           AND NOT candidate.simulation
         WHERE registry.id = NEW.official_registry_attempt_id
           AND registry.organization_id = NEW.organization_id
           AND registry.execution_mode = 'LIVE'
           AND NOT registry.simulation
           AND registry.status = 'SUCCEEDED'
           AND registry.provider_receipt_verified;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Official registry evidence scope mismatch'
                USING ERRCODE = '23503';
        END IF;
        expected_registry_document := jsonb_build_object(
            'schema_version', 'showra.jiangsu-official-registry-allowlist.v1',
            'legal_name', registry_row.result_document ->> 'legal_name',
            'registration_identifier',
                registry_row.result_document ->> 'registration_identifier',
            'jurisdiction', registry_row.result_document ->> 'jurisdiction',
            'operating_status', registry_row.result_document ->> 'operating_status',
            'registry_status_label',
                registry_row.result_document ->> 'registry_status_label',
            'registered_on', registry_row.result_document -> 'registered_on'
        );
        IF NEW.source_fetch_attempt_id IS NOT NULL
           OR NOT NEW.fetch_receipt_verified
           OR NEW.evidence_level <> 'OFFICIAL_REGISTRY_RECORD'
           OR NEW.source_ref <> 'jiangsu-registry-record:' || registry_row.id::text
           OR NEW.document_id <> 'jiangsu-registry-record:' || registry_row.id::text
           OR NEW.source_ref_document_hash <> registry_row.request_hash
           OR NEW.source_id <> registry_row.source_id
           OR NEW.source_policy_version <>
              'showra.jiangsu-registry-source-policy.v1'
           OR NEW.source_policy_hash <> registry_row.source_policy_hash
           OR NEW.authorization_basis <> 'PUBLIC_CORPORATE'
           OR NEW.access_method <> 'OFFICIAL_PUBLIC_API'
           OR NEW.source_uri <> 'https://credit.jiangsu.gov.cn/'
           OR NEW.published_at IS NOT NULL
           OR NEW.expires_at IS NOT NULL
           OR NEW.captured_at IS DISTINCT FROM
              (registry_row.result_document ->> 'captured_at')::timestamptz
           OR NEW.media_type <>
              'application/vnd.showra.official-registry-record+json'
           OR NEW.source_content_hash <> registry_row.registry_document_hash
           OR NEW.source_document IS DISTINCT FROM expected_registry_document
           OR NEW.source_document_hash <> registry_row.registry_document_hash
           OR NEW.sanitized_content_hash <> registry_row.registry_document_hash
           OR public.growth_text_sha256(NEW.sanitized_content) <>
              registry_row.registry_document_hash
           OR NEW.personal_data_present
           OR NEW.removed_contact_count <> 0
           OR NEW.text_span_documents <> '[]'::jsonb
           OR NEW.text_span_set_hash <>
              'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855' THEN
            RAISE EXCEPTION 'Official registry evidence projection mismatch'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    PERFORM 1
      FROM public.market_research_searchcandidateobservation AS candidate
      JOIN public.market_research_searchrun AS run
        ON run.id = candidate.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.source_id = NEW.source_id
       AND candidate.source_id = NEW.source_id
       AND run.source_policy_version = NEW.source_policy_version
       AND run.source_policy_hash = NEW.source_policy_hash
       AND run.authorization_basis = NEW.authorization_basis
       AND run.access_method = NEW.access_method
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = run.provider_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.supports_fetch
       AND NOT binding.persisted_personal_data
       AND binding.source_policy_document -> 'allowed_evidence_levels'
           ? NEW.evidence_level
      JOIN LATERAL jsonb_array_elements(candidate.source_ref_documents) AS ref
        ON ref ->> 'source_ref' = NEW.source_ref
       AND ref ->> 'source_id' = NEW.source_id
       AND ref ->> 'document_id' = NEW.document_id
       AND ref ->> 'source_uri' = NEW.source_uri
       AND ref ->> 'authorization_basis' = NEW.authorization_basis
       AND ref ->> 'access_method' = NEW.access_method
       AND ref ->> 'terms_content_hash'
           = binding.source_policy_document ->> 'terms_content_hash'
     WHERE candidate.id = NEW.candidate_observation_id
       AND candidate.organization_id = NEW.organization_id
       AND candidate.execution_mode = 'LIVE'
       AND NOT candidate.simulation
       AND NEW.evidence_level IN (
            'FETCHED_ORIGIN_SNAPSHOT', 'OFFICIAL_REGISTRY_RECORD'
       )
       AND NEW.source_ref_document_hash <>
           'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
       AND NEW.source_document_hash <>
           'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
       AND jsonb_typeof(NEW.source_document) = 'object'
       AND NEW.source_document ->> 'source_ref' = NEW.source_ref
       AND NEW.source_document ->> 'source_id' = NEW.source_id
       AND NEW.source_document ->> 'document_id' = NEW.document_id
       AND NEW.source_document ->> 'source_uri' = NEW.source_uri
       AND NEW.source_document ->> 'evidence_level' = NEW.evidence_level
       AND NEW.source_document ->> 'source_content_hash' = NEW.source_content_hash
       AND NEW.source_document ->> 'sanitized_content_hash' = NEW.sanitized_content_hash
       AND NEW.source_document -> 'persisted_personal_data' = 'false'::jsonb
       AND NEW.source_document ->> 'redaction_policy_version'
           = binding.redaction_policy_version;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SourceEvidenceSnapshot exact fetched-document lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$function$;
"""


def _backfill_source_fetch_lineage(apps, schema_editor) -> None:
    snapshot = apps.get_model("market_research", "SourceEvidenceSnapshot")
    snapshot.objects.filter(
        fetch_receipt_verified=True,
        source_fetch_attempt__isnull=False,
        official_registry_attempt__isnull=True,
    ).update(receipt_lineage_kind="SOURCE_FETCH")


def _reverse_source_fetch_lineage(apps, schema_editor) -> None:
    snapshot = apps.get_model("market_research", "SourceEvidenceSnapshot")
    snapshot.objects.filter(
        receipt_lineage_kind="SOURCE_FETCH",
        official_registry_attempt__isnull=True,
    ).update(receipt_lineage_kind="NONE")


def _install_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    quoted_roles = ", ".join(f'"{role}"' for role in DENIED_WORKER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{BUNDLE_TABLE} FROM {quoted_roles}")
        cursor.execute(REGISTRY_AWARE_EVIDENCE_SCOPE_SQL)
        cursor.execute(
            r"""
            CREATE OR REPLACE FUNCTION public.growth_guard_registry_evidence_lineage_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            DECLARE
                registry_row record;
                expected_snapshot_document jsonb;
            BEGIN
                IF NEW.receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY' THEN
                    SELECT registry.*
                      INTO registry_row
                      FROM public.market_research_jiangsuofficialregistryattempt AS registry
                     WHERE registry.id = NEW.official_registry_attempt_id
                       AND registry.organization_id = NEW.organization_id
                       AND registry.candidate_observation_id =
                           NEW.candidate_observation_id
                       AND registry.status = 'SUCCEEDED'
                       AND registry.provider_receipt_verified
                       AND registry.result_hash =
                           NEW.snapshot_document ->> 'official_registry_result_hash'
                       AND registry.registry_document_hash =
                           NEW.snapshot_document ->> 'official_registry_document_hash';
                    IF NOT FOUND
                       OR NEW.source_fetch_attempt_id IS NOT NULL
                       OR NOT NEW.fetch_receipt_verified
                       OR NEW.evidence_level <> 'OFFICIAL_REGISTRY_RECORD'
                       OR NEW.source_ref <> 'jiangsu-registry-record:' || registry_row.id::text
                       OR NEW.document_id <> 'jiangsu-registry-record:' || registry_row.id::text
                       OR NEW.source_ref_document_hash <> registry_row.request_hash
                       OR NEW.source_id <> registry_row.source_id
                       OR NEW.source_policy_hash <> registry_row.source_policy_hash
                       OR NEW.source_uri <> 'https://credit.jiangsu.gov.cn/'
                       OR NEW.source_content_hash <> registry_row.registry_document_hash
                       OR NEW.snapshot_document ->> 'receipt_lineage_kind' <>
                          'JIANGSU_OFFICIAL_REGISTRY'
                       OR NEW.snapshot_document ->> 'official_registry_attempt_ref' <>
                          registry_row.id::text
                       OR (NEW.snapshot_document ->> 'captured_at')::timestamptz
                          IS DISTINCT FROM NEW.captured_at
                       OR NEW.personal_data_present
                       OR NEW.removed_contact_count <> 0
                       OR NEW.text_span_documents <> '[]'::jsonb
                       OR NEW.text_span_set_hash <>
                          'sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
                    THEN
                        RAISE EXCEPTION 'Official registry snapshot lineage is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    expected_snapshot_document := jsonb_build_object(
                        'access_method', NEW.access_method,
                        'authorization_basis', NEW.authorization_basis,
                        'captured_at', NEW.snapshot_document -> 'captured_at',
                        'document_id', NEW.document_id,
                        'expires_at', 'null'::jsonb,
                        'fetch_receipt_verified', true,
                        'media_type', NEW.media_type,
                        'personal_data_present', false,
                        'published_at', 'null'::jsonb,
                        'removed_contact_count', 0,
                        'sanitized_content_hash', NEW.sanitized_content_hash,
                        'source_content_hash', NEW.source_content_hash,
                        'source_id', NEW.source_id,
                        'source_policy_hash', NEW.source_policy_hash,
                        'source_policy_version', NEW.source_policy_version,
                        'source_ref', NEW.source_ref,
                        'source_ref_document_hash', NEW.source_ref_document_hash,
                        'source_uri', NEW.source_uri,
                        'evidence_level', NEW.evidence_level,
                        'source_document_hash', NEW.source_document_hash,
                        'receipt_lineage_kind', 'JIANGSU_OFFICIAL_REGISTRY',
                        'official_registry_attempt_ref', registry_row.id::text,
                        'official_registry_result_hash', registry_row.result_hash,
                        'official_registry_document_hash',
                            registry_row.registry_document_hash
                    );
                    IF NEW.snapshot_document IS DISTINCT FROM expected_snapshot_document
                       OR NEW.snapshot_hash IS DISTINCT FROM
                          public.growth_canonical_sha256(expected_snapshot_document) THEN
                        RAISE EXCEPTION 'Official registry snapshot document mismatch'
                            USING ERRCODE = '23514';
                    END IF;
                ELSIF NEW.receipt_lineage_kind = 'SOURCE_FETCH' THEN
                    IF NEW.source_fetch_attempt_id IS NULL
                       OR NEW.official_registry_attempt_id IS NOT NULL
                       OR NOT NEW.fetch_receipt_verified THEN
                        RAISE EXCEPTION 'Source-fetch receipt lineage is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                ELSIF NEW.receipt_lineage_kind = 'NONE' THEN
                    IF NEW.source_fetch_attempt_id IS NOT NULL
                       OR NEW.official_registry_attempt_id IS NOT NULL
                       OR NEW.fetch_receipt_verified THEN
                        RAISE EXCEPTION 'Unverified evidence carries a receipt lineage'
                            USING ERRCODE = '23514';
                    END IF;
                ELSE
                    RAISE EXCEPTION 'Evidence receipt lineage kind is invalid'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END
            $function$;

            DROP TRIGGER IF EXISTS market_registry_evidence_lineage_guard
              ON public.market_research_sourceevidencesnapshot;
            CREATE TRIGGER market_registry_evidence_lineage_guard
            BEFORE INSERT OR UPDATE
            ON public.market_research_sourceevidencesnapshot
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_registry_evidence_lineage_v1();

            CREATE OR REPLACE FUNCTION public.growth_guard_identity_evidence_bundle_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            DECLARE
                expected_document jsonb;
            BEGIN
                IF TG_OP = 'UPDATE' THEN
                    RAISE EXCEPTION 'Identity evidence bundles are immutable'
                        USING ERRCODE = '55000';
                END IF;
                IF NEW.execution_mode <> 'LIVE'
                   OR NEW.simulation
                   OR NEW.customer_side_effects
                   OR NEW.customer_write_operations
                   OR NOT EXISTS (
                       SELECT 1
                         FROM public.market_research_jiangsuofficialregistryattempt AS registry
                         JOIN public.market_research_cninfoissuerprofileattempt AS profile
                           ON profile.id = NEW.issuer_profile_attempt_id
                          AND profile.id = registry.issuer_profile_attempt_id
                          AND profile.organization_id = NEW.organization_id
                          AND profile.status = 'SUCCEEDED'
                          AND profile.provider_receipt_verified
                         JOIN public.market_research_sourceevidencesnapshot AS snapshot
                           ON snapshot.id = NEW.registry_snapshot_id
                          AND snapshot.organization_id = NEW.organization_id
                          AND snapshot.official_registry_attempt_id = registry.id
                          AND snapshot.source_fetch_attempt_id IS NULL
                          AND snapshot.receipt_lineage_kind =
                              'JIANGSU_OFFICIAL_REGISTRY'
                          AND snapshot.fetch_receipt_verified
                          AND snapshot.evidence_level = 'OFFICIAL_REGISTRY_RECORD'
                          AND NOT snapshot.personal_data_present
                          AND snapshot.source_content_hash =
                              registry.registry_document_hash
                          AND snapshot.source_document_hash =
                              registry.registry_document_hash
                          AND snapshot.sanitized_content_hash =
                              registry.registry_document_hash
                          AND snapshot.snapshot_hash = NEW.registry_snapshot_hash
                         JOIN public.market_research_legalentityidentity AS entity
                           ON entity.id = NEW.legal_entity_id
                          AND entity.organization_id = NEW.organization_id
                          AND entity.verification_evidence_id = snapshot.id
                          AND entity.identity_hash = NEW.legal_entity_hash
                          AND entity.legal_name =
                              registry.result_document ->> 'legal_name'
                          AND entity.registration_identifier =
                              registry.result_document ->> 'registration_identifier'
                          AND entity.jurisdiction =
                              registry.result_document ->> 'jurisdiction'
                          AND entity.operating_status =
                              registry.result_document ->> 'operating_status'
                          AND entity.official_domain IS NOT DISTINCT FROM
                              profile.result_document ->> 'official_domain_hint'
                          AND entity.verified_at >=
                              (registry.result_document ->> 'captured_at')::timestamptz
                          AND entity.verified_at >=
                              (profile.result_document ->> 'captured_at')::timestamptz
                         JOIN public.market_research_searchcandidateobservation AS candidate
                           ON candidate.id = NEW.candidate_observation_id
                          AND candidate.organization_id = NEW.organization_id
                          AND candidate.id = registry.candidate_observation_id
                          AND candidate.resolved_identity_id = entity.id
                          AND candidate.observation_hash =
                              NEW.candidate_observation_hash
                        WHERE registry.id = NEW.registry_attempt_id
                          AND registry.organization_id = NEW.organization_id
                          AND registry.status = 'SUCCEEDED'
                          AND registry.provider_receipt_verified
                          AND registry.result_hash = NEW.registry_result_hash
                          AND registry.registry_document_hash =
                              NEW.registry_document_hash
                          AND profile.result_hash = NEW.issuer_profile_result_hash
                          AND profile.result_document ->> 'allowlisted_profile_hash' =
                              NEW.issuer_profile_allowlist_hash
                   ) THEN
                    RAISE EXCEPTION 'Identity evidence bundle lineage is invalid'
                        USING ERRCODE = '23514';
                END IF;
                expected_document := jsonb_build_object(
                    'schema_version', 'showra.jiangsu-registry-identity-application.v1',
                    'candidate_observation_ref', NEW.candidate_observation_id::text,
                    'candidate_observation_hash', NEW.candidate_observation_hash,
                    'registry_attempt_ref', NEW.registry_attempt_id::text,
                    'registry_result_hash', NEW.registry_result_hash,
                    'registry_document_hash', NEW.registry_document_hash,
                    'issuer_profile_attempt_ref', NEW.issuer_profile_attempt_id::text,
                    'issuer_profile_result_hash', NEW.issuer_profile_result_hash,
                    'issuer_profile_allowlist_hash', NEW.issuer_profile_allowlist_hash,
                    'registry_snapshot_ref', NEW.registry_snapshot_id::text,
                    'registry_snapshot_hash', NEW.registry_snapshot_hash,
                    'legal_entity_ref', NEW.legal_entity_id::text,
                    'legal_entity_hash', NEW.legal_entity_hash,
                    'receipt_lineage_kind', 'JIANGSU_OFFICIAL_REGISTRY',
                    'registry_fact_scope', jsonb_build_array(
                        'JURISDICTION', 'LEGAL_NAME', 'OPERATING_STATUS',
                        'REGISTRATION_IDENTIFIER'
                    ),
                    'issuer_profile_fact_scope', jsonb_build_array(
                        'GEOGRAPHIC_REGION', 'OFFICIAL_DOMAIN_HINT'
                    ),
                    'applied_at', NEW.application_document -> 'applied_at',
                    'customer_side_effect_count', 0,
                    'external_write_count', 0
                );
                IF (NEW.application_document ->> 'applied_at')::timestamptz
                      IS DISTINCT FROM NEW.applied_at
                   OR NEW.application_document IS DISTINCT FROM expected_document
                   OR NEW.application_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(expected_document) THEN
                    RAISE EXCEPTION 'Identity evidence application hash mismatch'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END
            $function$;

            CREATE OR REPLACE FUNCTION public.growth_reject_identity_bundle_delete_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                RAISE EXCEPTION 'Identity evidence bundles cannot be deleted'
                    USING ERRCODE = '55000';
            END
            $function$;

            DROP TRIGGER IF EXISTS market_identity_evidence_bundle_guard
              ON public.market_research_legalentityidentityevidencebundle;
            CREATE TRIGGER market_identity_evidence_bundle_guard
            BEFORE INSERT OR UPDATE
            ON public.market_research_legalentityidentityevidencebundle
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_identity_evidence_bundle_v1();

            DROP TRIGGER IF EXISTS market_identity_evidence_bundle_reject_delete
              ON public.market_research_legalentityidentityevidencebundle;
            CREATE TRIGGER market_identity_evidence_bundle_reject_delete
            BEFORE DELETE
            ON public.market_research_legalentityidentityevidencebundle
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_reject_identity_bundle_delete_v1();
            """
        )


def _remove_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(LEGACY_EVIDENCE_SCOPE_SQL)
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_registry_evidence_lineage_guard "
            f"ON public.{EVIDENCE_TABLE}"
        )
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_identity_evidence_bundle_guard ON public.{BUNDLE_TABLE}"
        )
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_identity_evidence_bundle_reject_delete "
            f"ON public.{BUNDLE_TABLE}"
        )
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_guard_registry_evidence_lineage_v1()")
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_guard_identity_evidence_bundle_v1()")
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_reject_identity_bundle_delete_v1()")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0031_related_entity_observation_v1"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="LegalEntityIdentityEvidenceBundle",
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
                    "candidate_observation_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "registry_result_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "registry_document_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "issuer_profile_result_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "issuer_profile_allowlist_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "registry_snapshot_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "legal_entity_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("application_document", models.JSONField()),
                (
                    "application_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("applied_at", models.DateTimeField()),
                (
                    "customer_side_effects",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "customer_write_operations",
                    models.BooleanField(default=False, editable=False),
                ),
            ],
        ),
        migrations.RemoveConstraint(
            model_name="sourceevidencesnapshot",
            name="market_research_evidence_fetch_receipt_lineage_valid",
        ),
        migrations.AddField(
            model_name="sourceevidencesnapshot",
            name="official_registry_attempt",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="canonical_source_evidence_snapshot",
                to="market_research.jiangsuofficialregistryattempt",
            ),
        ),
        migrations.AddField(
            model_name="sourceevidencesnapshot",
            name="receipt_lineage_kind",
            field=models.CharField(
                choices=[
                    ("NONE", "No verified receipt"),
                    ("SOURCE_FETCH", "Canonical source fetch"),
                    (
                        "JIANGSU_OFFICIAL_REGISTRY",
                        "Jiangsu official registry exact operation",
                    ),
                ],
                default="NONE",
                max_length=32,
            ),
        ),
        migrations.RunPython(_backfill_source_fetch_lineage, _reverse_source_fetch_lineage),
        migrations.AddConstraint(
            model_name="sourceevidencesnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("fetch_receipt_verified", False),
                        ("official_registry_attempt__isnull", True),
                        ("receipt_lineage_kind", "NONE"),
                        ("source_fetch_attempt__isnull", True),
                    ),
                    models.Q(
                        ("fetch_receipt_verified", True),
                        ("official_registry_attempt__isnull", True),
                        ("receipt_lineage_kind", "SOURCE_FETCH"),
                        ("source_fetch_attempt__isnull", False),
                    ),
                    models.Q(
                        ("fetch_receipt_verified", True),
                        ("official_registry_attempt__isnull", False),
                        ("receipt_lineage_kind", "JIANGSU_OFFICIAL_REGISTRY"),
                        ("source_fetch_attempt__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="market_research_evidence_fetch_receipt_lineage_valid",
            ),
        ),
        *[
            migrations.AddField(
                model_name="legalentityidentityevidencebundle",
                name=name,
                field=field,
            )
            for name, field in (
                (
                    "candidate_observation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identity_evidence_bundle",
                        to="market_research.searchcandidateobservation",
                    ),
                ),
                (
                    "issuer_profile_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identity_evidence_bundle",
                        to="market_research.cninfoissuerprofileattempt",
                    ),
                ),
                (
                    "legal_entity",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identity_evidence_bundle",
                        to="market_research.legalentityidentity",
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
                    "registry_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identity_evidence_bundle",
                        to="market_research.jiangsuofficialregistryattempt",
                    ),
                ),
                (
                    "registry_snapshot",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identity_evidence_bundle",
                        to="market_research.sourceevidencesnapshot",
                    ),
                ),
            )
        ],
        migrations.AddConstraint(
            model_name="legalentityidentityevidencebundle",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_research_legalentityidentityevidencebundle_live_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="legalentityidentityevidencebundle",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_research_legalentityidentityevidencebundle_not_simulated",
            ),
        ),
        migrations.AddConstraint(
            model_name="legalentityidentityevidencebundle",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("customer_side_effects", False),
                    ("customer_write_operations", False),
                ),
                name="market_research_identity_evidence_bundle_read_only",
            ),
        ),
        migrations.RunPython(_install_security, _remove_security),
    ]
