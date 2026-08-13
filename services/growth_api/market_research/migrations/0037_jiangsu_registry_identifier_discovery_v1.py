import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

IDENTIFIER_TABLE = "market_research_jiangsuregistryidentifierdiscoveryattempt"
REGISTRY_TABLE = "market_research_jiangsuofficialregistryattempt"
TENANT_POLICY = "growth_jiangsu_identifier_control_plane"
DENIED_WORKER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)


IDENTIFIER_GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_guard_jiangsu_identifier_attempt_v1()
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
       OR NEW.provider_id <> 'jiangsu-public-credit-identifier-discovery-v1'
       OR NEW.provider_version <> 'ucc-name-only-unique-table-v1'
       OR NEW.source_id <> 'jiangsu-public-credit-identifier-discovery'
       OR NEW.provider_config_hash <>
          'sha256:dbca9545294d7ebe85d5e23727471548840e1802ffc7750ce4aca39c41a91242'
       OR NEW.source_policy_hash <>
          'sha256:83593577edf45f5364785e1d44b29cdf34231c95f62c180ab5040633dba24590'
       OR NEW.network_policy_hash <>
          'sha256:b7362a56e0c0a81c9cf4bfebe113c01d5b393052ea447660e89a299e1fe763ba'
       OR NEW.jurisdiction <> 'CN-JS'
       OR NEW.correlation_id <> NEW.target_candidate_observation_id
       OR NEW.reservation_expires_at <= NEW.reserved_at
       OR jsonb_typeof(NEW.authority_document) <> 'object'
       OR public.growth_jsonb_object_length(NEW.authority_document) <> 17
       OR NOT NEW.authority_document ?& ARRAY[
          'schema_version', 'authority_ref', 'authority_hash', 'provider_id',
          'provider_version', 'source_id', 'jurisdiction', 'purpose',
          'provider_config_hash', 'source_policy_hash', 'network_policy_hash',
          'receipt_key_id', 'receipt_key_version', 'admitted_at', 'expires_at',
          'customer_side_effect_count', 'customer_write_operations'
       ]
       OR NEW.authority_document ->> 'schema_version' <>
          'showra.jiangsu-registry-identifier-authority.v1'
       OR NEW.authority_document ->> 'authority_ref' <> NEW.authority_ref
       OR NEW.authority_document ->> 'authority_hash' <> NEW.authority_hash
       OR NEW.authority_document ->> 'provider_id' <> NEW.provider_id
       OR NEW.authority_document ->> 'provider_version' <> NEW.provider_version
       OR NEW.authority_document ->> 'source_id' <> NEW.source_id
       OR NEW.authority_document ->> 'jurisdiction' <> NEW.jurisdiction
       OR NEW.authority_document ->> 'purpose' <>
          'registration-identifier-discovery'
       OR NEW.authority_document ->> 'provider_config_hash' <>
          NEW.provider_config_hash
       OR NEW.authority_document ->> 'source_policy_hash' <>
          NEW.source_policy_hash
       OR NEW.authority_document ->> 'network_policy_hash' <>
          NEW.network_policy_hash
       OR NEW.authority_document ->> 'receipt_key_id' <> NEW.receipt_key_id
       OR NEW.authority_document ->> 'receipt_key_version' <>
          NEW.receipt_key_version
       OR NEW.authority_document -> 'customer_side_effect_count' <> '0'::jsonb
       OR NEW.authority_document -> 'customer_write_operations' <> 'false'::jsonb
       OR NEW.authority_hash <> public.growth_canonical_sha256(
          NEW.authority_document - ARRAY['authority_ref', 'authority_hash']
       )
       OR NEW.authority_ref <> 'jiangsu-identifier-authority:' ||
          substr(NEW.authority_hash, 8)
       OR (NEW.authority_document ->> 'admitted_at')::timestamptz >=
          (NEW.authority_document ->> 'expires_at')::timestamptz
       OR (NEW.authority_document ->> 'expires_at')::timestamptz >
          (NEW.authority_document ->> 'admitted_at')::timestamptz + interval '24 hours'
       OR (NEW.authority_document ->> 'admitted_at')::timestamptz > NEW.reserved_at
       OR NEW.reserved_at >=
          (NEW.authority_document ->> 'expires_at')::timestamptz
       OR NEW.reservation_expires_at >
          (NEW.authority_document ->> 'expires_at')::timestamptz
       OR jsonb_typeof(NEW.request_document) <> 'object'
       OR public.growth_jsonb_object_length(NEW.request_document) <> 12
       OR NOT NEW.request_document ?& ARRAY[
          'contract_version', 'identifier_lookup_attempt_ref',
          'provider_binding_ref', 'related_entity_observation_ref',
          'related_entity_observation_hash', 'target_profile_attempt_ref',
          'target_profile_result_hash', 'target_candidate_observation_ref',
          'target_candidate_observation_hash', 'legal_name', 'jurisdiction',
          'request_nonce'
       ]
       OR NEW.request_document ->> 'contract_version' <>
          'jiangsu-registry-identifier-discovery-execution-v1'
       OR NEW.request_document ->> 'identifier_lookup_attempt_ref' <> NEW.id::text
       OR NEW.request_document ->> 'provider_binding_ref' <> NEW.authority_ref
       OR NEW.request_document ->> 'related_entity_observation_ref' <>
          NEW.related_entity_observation_id::text
       OR NEW.request_document ->> 'related_entity_observation_hash' <>
          NEW.related_entity_observation_result_hash
       OR NEW.request_document ->> 'target_profile_attempt_ref' <>
          NEW.target_profile_attempt_id::text
       OR NEW.request_document ->> 'target_profile_result_hash' <>
          NEW.target_profile_result_hash
       OR NEW.request_document ->> 'target_candidate_observation_ref' <>
          NEW.target_candidate_observation_id::text
       OR NEW.request_document ->> 'target_candidate_observation_hash' <>
          NEW.target_candidate_observation_hash
       OR NEW.request_document ->> 'legal_name' <> NEW.legal_name
       OR NEW.request_document ->> 'jurisdiction' <> NEW.jurisdiction
       OR NEW.request_document ->> 'request_nonce' <> NEW.request_nonce
       OR NEW.request_hash <> public.growth_canonical_sha256(NEW.request_document)
       OR NEW.request_nonce <> public.growth_canonical_sha256(
          jsonb_build_object(
              'schema_version', 'showra.jiangsu-registry-identifier-nonce.v1',
              'attempt_ref', NEW.id::text,
              'related_target_discovery_result_hash',
                NEW.related_target_discovery_result_hash,
              'target_candidate_observation_hash',
                NEW.target_candidate_observation_hash,
              'target_profile_result_hash', NEW.target_profile_result_hash,
              'authority_hash', NEW.authority_hash
          )
       )
       OR NEW.operation_key <> 'jiangsu-identifier:' || substr(
          public.growth_canonical_sha256(
              jsonb_build_object(
                  'schema_version',
                    'showra.jiangsu-registry-identifier-operation.v1',
                  'related_target_discovery_ref',
                    NEW.related_target_discovery_id::text,
                  'related_target_discovery_result_hash',
                    NEW.related_target_discovery_result_hash,
                  'target_candidate_observation_ref',
                    NEW.target_candidate_observation_id::text,
                  'target_candidate_observation_hash',
                    NEW.target_candidate_observation_hash,
                  'target_profile_attempt_ref', NEW.target_profile_attempt_id::text,
                  'target_profile_result_hash', NEW.target_profile_result_hash,
                  'legal_name', NEW.legal_name,
                  'jurisdiction', NEW.jurisdiction
              )
          ),
          8
       )
       OR NOT EXISTS (
          SELECT 1
            FROM public.market_research_relatedtargetdiscoveryattempt AS discovery
            JOIN public.market_research_relatedentityobservationattempt AS observation
              ON observation.id = discovery.related_entity_observation_id
             AND observation.organization_id = NEW.organization_id
             AND observation.status = 'SUCCEEDED'
             AND observation.result_hash = NEW.related_entity_observation_result_hash
             AND observation.result_hash =
                 public.growth_canonical_sha256(observation.result_document)
            JOIN public.market_research_searchcandidateobservation AS candidate
              ON candidate.id = discovery.target_candidate_observation_id
             AND candidate.organization_id = NEW.organization_id
             AND candidate.observation_hash = NEW.target_candidate_observation_hash
             AND candidate.observation_hash =
                 public.growth_canonical_sha256(candidate.observation_document)
            JOIN public.market_research_cninfoissuerprofileattempt AS profile
              ON profile.id = discovery.target_profile_attempt_id
             AND profile.organization_id = NEW.organization_id
             AND profile.status = 'SUCCEEDED'
             AND profile.provider_receipt_verified
             AND profile.result_hash = NEW.target_profile_result_hash
             AND profile.result_hash =
                 public.growth_canonical_sha256(profile.result_document)
             AND profile.result_document ->> 'legal_name' = NEW.legal_name
             AND profile.result_document ->> 'geographic_region' = NEW.jurisdiction
           WHERE discovery.id = NEW.related_target_discovery_id
             AND discovery.organization_id = NEW.organization_id
             AND discovery.execution_mode = 'LIVE'
             AND NOT discovery.simulation
             AND discovery.status = 'SUCCEEDED'
             AND discovery.related_entity_observation_id =
                 NEW.related_entity_observation_id
             AND discovery.target_candidate_observation_id =
                 NEW.target_candidate_observation_id
             AND discovery.target_profile_attempt_id = NEW.target_profile_attempt_id
             AND discovery.result_hash = NEW.related_target_discovery_result_hash
             AND discovery.result_hash =
                 public.growth_canonical_sha256(discovery.result_document)
             AND discovery.lineage_hash =
                 public.growth_canonical_sha256(discovery.lineage_document)
             AND discovery.legal_name = NEW.legal_name
             AND discovery.geographic_region = NEW.jurisdiction
             AND NOT discovery.customer_side_effects
             AND NOT discovery.customer_write_operations
       ) THEN
        RAISE EXCEPTION 'Jiangsu identifier authority/request lineage is invalid'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'RESERVED'
           OR NEW.network_started_at IS NOT NULL
           OR NEW.completed_at IS NOT NULL
           OR NEW.error_code <> ''
           OR NEW.result_document <> '{}'::jsonb
           OR NEW.result_hash <> ''
           OR NEW.identifier_document_hash <> ''
           OR NEW.provider_receipt_payload_hash <> ''
           OR NEW.provider_receipt_verified THEN
            RAISE EXCEPTION 'Jiangsu identifier attempt must begin RESERVED'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    immutable_old := to_jsonb(OLD) - ARRAY[
        'updated_at', 'network_started_at', 'completed_at', 'status',
        'error_code', 'result_document', 'result_hash',
        'identifier_document_hash', 'provider_receipt_payload_hash',
        'provider_receipt_verified'
    ];
    immutable_new := to_jsonb(NEW) - ARRAY[
        'updated_at', 'network_started_at', 'completed_at', 'status',
        'error_code', 'result_document', 'result_hash',
        'identifier_document_hash', 'provider_receipt_payload_hash',
        'provider_receipt_verified'
    ];
    IF immutable_new IS DISTINCT FROM immutable_old THEN
        RAISE EXCEPTION 'Jiangsu identifier immutable lineage changed'
            USING ERRCODE = '55000';
    END IF;

    IF OLD.status = 'RESERVED' AND NEW.status = 'RUNNING' THEN
        IF NEW.network_started_at IS NULL
           OR NEW.network_started_at < NEW.reserved_at
           OR NEW.network_started_at >= NEW.reservation_expires_at
           OR NEW.completed_at IS NOT NULL
           OR NEW.error_code <> ''
           OR NEW.result_document <> '{}'::jsonb
           OR NEW.result_hash <> ''
           OR NEW.identifier_document_hash <> ''
           OR NEW.provider_receipt_payload_hash <> ''
           OR NEW.provider_receipt_verified THEN
            RAISE EXCEPTION 'Jiangsu identifier START is invalid'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'RUNNING' AND NEW.status = 'SUCCEEDED' THEN
        IF NEW.completed_at IS NULL
           OR NEW.completed_at < NEW.network_started_at
           OR NEW.error_code <> ''
           OR jsonb_typeof(NEW.result_document) <> 'object'
           OR public.growth_jsonb_object_length(NEW.result_document) <> 32
           OR NOT NEW.result_document ?& ARRAY[
              'contract_version', 'provider_id', 'provider_version',
              'endpoint_origin', 'identifier_lookup_attempt_ref',
              'provider_binding_ref', 'related_entity_observation_ref',
              'related_entity_observation_hash', 'target_profile_attempt_ref',
              'target_profile_result_hash', 'target_candidate_observation_ref',
              'target_candidate_observation_hash', 'request_hash', 'legal_name',
              'registration_identifier', 'jurisdiction', 'operating_status',
              'registry_status_label', 'registered_on', 'evidence_level',
              'semantic_grants', 'official_domain', 'identifier_document_hash',
              'captured_at', 'receipt_key_id', 'receipt_key_version',
              'cookies_persisted', 'raw_html_persisted', 'simulation',
              'customer_side_effect_count', 'provider_receipt_payload_hash',
              'provider_receipt_hmac'
           ]
           OR NEW.result_document ->> 'contract_version' <>
              'jiangsu-registry-identifier-discovery-contract-v1'
           OR NEW.result_document ->> 'provider_id' <> NEW.provider_id
           OR NEW.result_document ->> 'provider_version' <> NEW.provider_version
           OR NEW.result_document ->> 'endpoint_origin' <>
              'https://credit.jiangsu.gov.cn/'
           OR NEW.result_document ->> 'identifier_lookup_attempt_ref' <> NEW.id::text
           OR NEW.result_document ->> 'provider_binding_ref' <> NEW.authority_ref
           OR NEW.result_document ->> 'related_entity_observation_ref' <>
              NEW.related_entity_observation_id::text
           OR NEW.result_document ->> 'related_entity_observation_hash' <>
              NEW.related_entity_observation_result_hash
           OR NEW.result_document ->> 'target_profile_attempt_ref' <>
              NEW.target_profile_attempt_id::text
           OR NEW.result_document ->> 'target_profile_result_hash' <>
              NEW.target_profile_result_hash
           OR NEW.result_document ->> 'target_candidate_observation_ref' <>
              NEW.target_candidate_observation_id::text
           OR NEW.result_document ->> 'target_candidate_observation_hash' <>
              NEW.target_candidate_observation_hash
           OR NEW.result_document ->> 'request_hash' <> NEW.request_hash
           OR NEW.result_document ->> 'legal_name' <> NEW.legal_name
           OR NEW.result_document ->> 'jurisdiction' <> NEW.jurisdiction
           OR NEW.result_document ->> 'evidence_level' <>
              'OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY'
           OR NEW.result_document -> 'semantic_grants' <> '[]'::jsonb
           OR NEW.result_document -> 'official_domain' <> 'null'::jsonb
           OR NEW.result_document ->> 'receipt_key_id' <> NEW.receipt_key_id
           OR NEW.result_document ->> 'receipt_key_version' <>
              NEW.receipt_key_version
           OR NEW.result_document -> 'cookies_persisted' <> 'false'::jsonb
           OR NEW.result_document -> 'raw_html_persisted' <> 'false'::jsonb
           OR NEW.result_document -> 'simulation' <> 'false'::jsonb
           OR NEW.result_document -> 'customer_side_effect_count' <> '0'::jsonb
           OR (NEW.result_document ->> 'captured_at')::timestamptz <
              NEW.network_started_at
           OR (NEW.result_document ->> 'captured_at')::timestamptz >=
              NEW.reservation_expires_at
           OR (NEW.result_document ->> 'captured_at')::timestamptz > NEW.completed_at
           OR NEW.identifier_document_hash <>
              NEW.result_document ->> 'identifier_document_hash'
           OR NEW.identifier_document_hash <> public.growth_canonical_sha256(
              jsonb_build_object(
                  'schema_version',
                    'showra.jiangsu-registry-identifier-allowlist.v1',
                  'legal_name', NEW.result_document -> 'legal_name',
                  'registration_identifier',
                    NEW.result_document -> 'registration_identifier',
                  'jurisdiction', NEW.result_document -> 'jurisdiction',
                  'operating_status', NEW.result_document -> 'operating_status',
                  'registry_status_label',
                    NEW.result_document -> 'registry_status_label',
                  'registered_on', NEW.result_document -> 'registered_on'
              )
           )
           OR NEW.provider_receipt_payload_hash <>
              NEW.result_document ->> 'provider_receipt_payload_hash'
           OR NEW.provider_receipt_payload_hash <>
              public.growth_canonical_sha256(
                  NEW.result_document - ARRAY[
                      'provider_receipt_payload_hash', 'provider_receipt_hmac'
                  ]
              )
           OR NEW.result_hash <>
              public.growth_canonical_sha256(NEW.result_document)
           OR NOT NEW.provider_receipt_verified THEN
            RAISE EXCEPTION 'Jiangsu identifier receipt is invalid'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'RUNNING'
       AND NEW.status IN (
          'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS', 'CANCELLED'
       ) THEN
        IF NEW.completed_at IS NULL OR NEW.error_code = ''
           OR NEW.result_document <> '{}'::jsonb
           OR NEW.result_hash <> ''
           OR NEW.identifier_document_hash <> ''
           OR NEW.provider_receipt_payload_hash <> ''
           OR NEW.provider_receipt_verified THEN
            RAISE EXCEPTION 'Jiangsu identifier failure settlement is invalid'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'Jiangsu identifier lifecycle transition is invalid'
        USING ERRCODE = '55000';
END
$function$;

CREATE OR REPLACE FUNCTION public.growth_reject_jiangsu_identifier_delete_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $function$
BEGIN
    RAISE EXCEPTION 'Jiangsu identifier attempts cannot be deleted'
        USING ERRCODE = '55000';
END
$function$;

DROP TRIGGER IF EXISTS market_jiangsu_identifier_guard
  ON public.market_research_jiangsuregistryidentifierdiscoveryattempt;
CREATE TRIGGER market_jiangsu_identifier_guard
BEFORE INSERT OR UPDATE
ON public.market_research_jiangsuregistryidentifierdiscoveryattempt
FOR EACH ROW EXECUTE FUNCTION public.growth_guard_jiangsu_identifier_attempt_v1();

DROP TRIGGER IF EXISTS market_jiangsu_identifier_reject_delete
  ON public.market_research_jiangsuregistryidentifierdiscoveryattempt;
CREATE TRIGGER market_jiangsu_identifier_reject_delete
BEFORE DELETE
ON public.market_research_jiangsuregistryidentifierdiscoveryattempt
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_jiangsu_identifier_delete_v1();
"""


REGISTRY_IDENTIFIER_LINEAGE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_guard_jiangsu_registry_identifier_lineage_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $function$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.identifier_lookup_attempt_id IS NULL THEN
        RAISE EXCEPTION 'New Jiangsu registry attempts require identifier receipt'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.identifier_lookup_attempt_id IS NULL THEN
        IF TG_OP = 'UPDATE'
           AND OLD.identifier_lookup_attempt_id IS NULL
           AND OLD.status IN (
              'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL',
              'AMBIGUOUS', 'CANCELLED'
           )
           AND NEW.status = OLD.status THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'Legacy Jiangsu registry attempt cannot continue without receipt'
            USING ERRCODE = '55000';
    END IF;
    IF NOT EXISTS (
        SELECT 1
          FROM public.market_research_jiangsuregistryidentifierdiscoveryattempt AS identifier
          JOIN public.market_research_relatedtargetdiscoveryattempt AS discovery
            ON discovery.id = identifier.related_target_discovery_id
           AND discovery.organization_id = NEW.organization_id
           AND discovery.status = 'SUCCEEDED'
           AND discovery.result_hash = identifier.related_target_discovery_result_hash
           AND discovery.result_hash =
               public.growth_canonical_sha256(discovery.result_document)
           AND discovery.lineage_hash =
               public.growth_canonical_sha256(discovery.lineage_document)
         WHERE identifier.id = NEW.identifier_lookup_attempt_id
           AND identifier.organization_id = NEW.organization_id
           AND identifier.execution_mode = 'LIVE'
           AND NOT identifier.simulation
           AND identifier.status = 'SUCCEEDED'
           AND identifier.completed_at IS NOT NULL
           AND identifier.provider_receipt_verified
           AND identifier.target_candidate_observation_id =
               NEW.candidate_observation_id
           AND identifier.target_profile_attempt_id = NEW.issuer_profile_attempt_id
           AND identifier.legal_name = NEW.legal_name
           AND identifier.jurisdiction = NEW.jurisdiction
           AND identifier.result_hash =
               public.growth_canonical_sha256(identifier.result_document)
           AND identifier.result_document ->> 'identifier_lookup_attempt_ref' =
               identifier.id::text
           AND identifier.result_document ->> 'request_hash' = identifier.request_hash
           AND identifier.result_document ->> 'legal_name' = NEW.legal_name
           AND identifier.result_document ->> 'registration_identifier' =
               NEW.registration_identifier
           AND identifier.result_document ->> 'jurisdiction' = NEW.jurisdiction
           AND identifier.result_document ->> 'evidence_level' =
               'OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY'
           AND identifier.result_document -> 'semantic_grants' = '[]'::jsonb
           AND identifier.identifier_document_hash =
               identifier.result_document ->> 'identifier_document_hash'
           AND NOT identifier.customer_side_effects
           AND NOT identifier.customer_write_operations
    ) THEN
        RAISE EXCEPTION 'Jiangsu registry identifier receipt lineage is invalid'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS market_jiangsu_registry_identifier_lineage
  ON public.market_research_jiangsuofficialregistryattempt;
CREATE TRIGGER market_jiangsu_registry_identifier_lineage
BEFORE INSERT OR UPDATE
ON public.market_research_jiangsuofficialregistryattempt
FOR EACH ROW
EXECUTE FUNCTION public.growth_guard_jiangsu_registry_identifier_lineage_v1();
"""


def _install_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    quoted_roles = ", ".join(f'"{role}"' for role in DENIED_WORKER_ROLES)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(IDENTIFIER_GUARD_SQL)
        cursor.execute(REGISTRY_IDENTIFIER_LINEAGE_SQL)
        cursor.execute(f"ALTER TABLE public.{IDENTIFIER_TABLE} ENABLE ROW LEVEL SECURITY")
        cursor.execute(f"ALTER TABLE public.{IDENTIFIER_TABLE} FORCE ROW LEVEL SECURITY")
        cursor.execute(f"DROP POLICY IF EXISTS {TENANT_POLICY} ON public.{IDENTIFIER_TABLE}")
        cursor.execute(
            f"""
            CREATE POLICY {TENANT_POLICY} ON public.{IDENTIFIER_TABLE}
            FOR ALL TO PUBLIC
            USING (
                execution_mode = 'LIVE' AND NOT simulation
                AND organization_id = CASE
                    WHEN current_setting('showra.organization_id', true) ~
                      '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
                    THEN current_setting('showra.organization_id', true)::uuid
                    ELSE NULL::uuid
                END
            )
            WITH CHECK (
                execution_mode = 'LIVE' AND NOT simulation
                AND organization_id = CASE
                    WHEN current_setting('showra.organization_id', true) ~
                      '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$'
                    THEN current_setting('showra.organization_id', true)::uuid
                    ELSE NULL::uuid
                END
            )
            """
        )
        cursor.execute(
            f"REVOKE ALL PRIVILEGES ON TABLE public.{IDENTIFIER_TABLE} FROM PUBLIC, {quoted_roles}"
        )


def _reverse_fail_closed(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError("Jiangsu identifier receipt security cannot be removed automatically")


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0036_related_target_candidate_identity_closure"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="JiangsuRegistryIdentifierDiscoveryAttempt",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                (
                    "related_target_discovery_result_hash",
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
                    "related_entity_observation_result_hash",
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
                    "target_candidate_observation_hash",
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
                    "target_profile_result_hash",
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
                ("legal_name", models.CharField(max_length=200)),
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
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
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "identifier_document_hash",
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
                (
                    "provider_receipt_payload_hash",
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
                    "related_entity_observation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registry_identifier_discovery_attempts",
                        to="market_research.relatedentityobservationattempt",
                    ),
                ),
                (
                    "related_target_discovery",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registry_identifier_discovery_attempt",
                        to="market_research.relatedtargetdiscoveryattempt",
                    ),
                ),
                (
                    "target_candidate_observation",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registry_identifier_discovery_attempt",
                        to="market_research.searchcandidateobservation",
                    ),
                ),
                (
                    "target_profile_attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="registry_identifier_discovery_attempt",
                        to="market_research.cninfoissuerprofileattempt",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.AddField(
            model_name="jiangsuofficialregistryattempt",
            name="identifier_lookup_attempt",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="exact_pair_registry_attempts",
                to="market_research.jiangsuregistryidentifierdiscoveryattempt",
            ),
        ),
        migrations.AddConstraint(
            model_name="jiangsuregistryidentifierdiscoveryattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_research_jiangsuregistryidentifierdiscoveryattempt_live_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="jiangsuregistryidentifierdiscoveryattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_research_jiangsuregistryidentifierdiscoveryattempt_not_simulated",
            ),
        ),
        migrations.AddConstraint(
            model_name="jiangsuregistryidentifierdiscoveryattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(("reservation_expires_at__gt", models.F("reserved_at"))),
                name="market_jiangsu_identifier_reservation_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="jiangsuregistryidentifierdiscoveryattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(("jurisdiction", "CN-JS")),
                name="market_jiangsu_identifier_jurisdiction_exact",
            ),
        ),
        migrations.AddConstraint(
            model_name="jiangsuregistryidentifierdiscoveryattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("customer_side_effects", False),
                    ("customer_write_operations", False),
                ),
                name="market_jiangsu_identifier_read_only",
            ),
        ),
        migrations.RunPython(
            _install_security,
            reverse_code=_reverse_fail_closed,
        ),
    ]
