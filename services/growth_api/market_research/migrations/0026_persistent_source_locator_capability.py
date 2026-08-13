from __future__ import annotations

import datetime
import uuid
from importlib import import_module

import django.core.validators
import django.db.models.deletion
import django.db.models.expressions
from django.db import migrations, models

LOCATOR_TABLE = "market_research_encryptedsourcelocator"
REDEMPTION_TABLE = "market_research_sourcelocatorredemptiongrant"
REVOCATION_TABLE = "market_research_sourcelocatorrevocation"
LOCATOR_PRIVATE_TABLES = (LOCATOR_TABLE, REDEMPTION_TABLE, REVOCATION_TABLE)
DENIED_WORKER_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    "showra_growth_live_shadow_broker",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)


def _locator_aware_canonical_hash_sql() -> str:
    """Keep the 0020 full guard while separating locator and source-ref hashes."""

    base = import_module(
        "market_research.migrations.0020_sourcefetchattempt_live_shadow_fence"
    ).FETCH_CANONICAL_HASH_BRANCH_SQL
    legacy = (
        "           OR NEW.execution_request_document ->> 'source_ref_document_hash'\n"
        "              IS DISTINCT FROM NEW.source_locator_capability_hash\n"
    )
    replacement = (
        "           OR NEW.execution_request_document ->> 'source_ref_document_hash'\n"
        "              IS DISTINCT FROM (\n"
        "                  SELECT public.growth_canonical_sha256(ref)\n"
        "                    FROM public.market_research_searchcandidateobservation AS cand,\n"
        "                         LATERAL jsonb_array_elements(cand.source_ref_documents) AS ref\n"
        "                   WHERE cand.id = NEW.candidate_observation_id\n"
        "                     AND ref ->> 'source_ref' = NEW.source_ref\n"
        "              )\n"
    )
    if base.count(legacy) != 1:
        raise RuntimeError("0020 source-fetch locator/source-ref hash anchor drifted")
    return base.replace(legacy, replacement)


LOCATOR_AWARE_CANONICAL_HASH_SQL = _locator_aware_canonical_hash_sql()

LOCATOR_FENCE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_source_locator_rfc3339_v2(value timestamptz)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = pg_catalog, public
AS $$
    SELECT CASE
        WHEN extract(microseconds FROM value)::bigint % 1000000 = 0
        THEN to_char(value AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
        ELSE to_char(value AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    END
$$;

CREATE OR REPLACE FUNCTION public.growth_source_locator_insert_guard_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    expected_binding_hash text;
    expected_locator_hash text;
    expected_capability_hash text;
BEGIN
    IF TG_TABLE_NAME = 'market_research_encryptedsourcelocator' THEN
        SELECT public.growth_canonical_sha256(jsonb_build_object(
                   'schema_version', 'showra.growth.persistent-source-locator-binding.v2',
                   'organization_id', NEW.organization_id::text,
                   'runtime_binding_ref', NEW.runtime_binding_id::text,
                   'binding_epoch', NEW.runtime_activation_epoch,
                   'binding_generation', NEW.runtime_generation,
                   'study_ref', NEW.study_id::text,
                   'search_attempt_ref', NEW.search_attempt_id::text,
                   'search_result_ref', NEW.search_result_id::text,
                   'candidate_ref', NEW.candidate_observation_id::text,
                   'source_ref', NEW.source_ref,
                   'source_ref_document_hash', NEW.source_document_hash,
                   'provider_binding_ref', NEW.search_provider_binding_id::text,
                   'provider_id', NEW.provider_id,
                   'provider_version', NEW.provider_version,
                   'provider_config_hash', NEW.provider_config_hash,
                   'provider_registry_hash', NEW.provider_registry_hash,
                   'source_policy_set_hash', NEW.source_policy_set_hash,
                   'source_policy_hash', NEW.source_policy_hash,
                   'network_policy_hash', NEW.network_policy_hash,
                   'revocation_epoch', NEW.revocation_epoch,
                   'rotation_ordinal', NEW.rotation_ordinal
               ))
          INTO expected_binding_hash;
        SELECT public.growth_canonical_sha256(jsonb_build_object(
                   'schema_version', 'showra.growth.persistent-source-locator.v2',
                   'locator_ref', NEW.locator_ref,
                   'binding_hash', NEW.binding_hash,
                   'issued_at', public.growth_source_locator_rfc3339_v2(NEW.issued_at),
                   'expires_at', public.growth_source_locator_rfc3339_v2(NEW.expires_at),
                   'encryption_nonce_b64',
                       replace(encode(NEW.encryption_nonce, 'base64'), E'\n', ''),
                   'ciphertext_b64', replace(encode(NEW.ciphertext, 'base64'), E'\n', '')
               ))
          INTO expected_locator_hash;
        IF NEW.execution_mode <> 'LIVE' OR NEW.simulation
           OR NEW.binding_hash IS DISTINCT FROM expected_binding_hash
           OR NEW.locator_hash IS DISTINCT FROM expected_locator_hash
           OR octet_length(NEW.encryption_nonce) <> 12
           OR octet_length(NEW.ciphertext) <= 16
           OR NEW.expires_at <= NEW.issued_at
           OR NEW.expires_at > NEW.issued_at + interval '7 days'
           OR NEW.rotation_ordinal < 1
           OR NOT (
               (
                   NEW.rotation_ordinal = 1
                   AND NEW.revocation_epoch = 1
                   AND NOT EXISTS (
                       SELECT 1
                         FROM public.market_research_encryptedsourcelocator AS prior
                        WHERE prior.organization_id = NEW.organization_id
                          AND prior.candidate_observation_id = NEW.candidate_observation_id
                          AND prior.source_ref = NEW.source_ref
                          AND prior.source_document_hash = NEW.source_document_hash
                   )
               )
               OR (
                   NEW.rotation_ordinal > 1
                   AND EXISTS (
                       SELECT 1
                         FROM public.market_research_encryptedsourcelocator AS prior
                         LEFT JOIN public.market_research_sourcelocatorrevocation AS revoked
                           ON revoked.source_locator_id = prior.id
                        WHERE prior.organization_id = NEW.organization_id
                          AND prior.candidate_observation_id = NEW.candidate_observation_id
                          AND prior.source_ref = NEW.source_ref
                          AND prior.source_document_hash = NEW.source_document_hash
                          AND prior.rotation_ordinal = NEW.rotation_ordinal - 1
                          AND (
                              (
                                  revoked.id IS NULL
                                  AND prior.expires_at <= NEW.issued_at
                                  AND NEW.revocation_epoch = prior.revocation_epoch
                              )
                              OR (
                                  revoked.id IS NOT NULL
                                  AND revoked.revoked_at <= NEW.issued_at
                                  AND NEW.revocation_epoch = revoked.revocation_epoch
                              )
                          )
                   )
               )
           )
           OR NOT EXISTS (
               SELECT 1
                 FROM public.market_research_searchcandidateobservation AS candidate
                 JOIN public.market_research_searchpagereceipt AS result
                   ON result.id = candidate.page_receipt_id
                  AND result.organization_id = NEW.organization_id
                 JOIN public.market_research_searchattempt AS attempt
                   ON attempt.id = result.search_attempt_id
                  AND attempt.search_run_id = candidate.search_run_id
                  AND attempt.status = 'SUCCEEDED'
                 JOIN public.market_research_searchrun AS run
                   ON run.id = candidate.search_run_id
                  AND run.study_id = NEW.study_id
                  AND run.provider_binding_id = NEW.search_provider_binding_id
                 JOIN public.market_research_liveshadowstudy AS study
                   ON study.id = run.study_id
                  AND study.runtime_binding_id = NEW.runtime_binding_id
                  AND study.runtime_activation_epoch = NEW.runtime_activation_epoch
                  AND study.runtime_generation = NEW.runtime_generation
                  AND study.lineage_state = 'BOUND'
                  AND study.search_provider_binding_id = NEW.search_provider_binding_id
                  AND study.provider_registry_snapshot_hash = NEW.provider_registry_hash
                  AND study.provider_capability_hash = NEW.provider_config_hash
                  AND study.source_policy_set_hash = NEW.source_policy_set_hash
                  AND study.source_policy_hash = NEW.source_policy_hash
                  AND study.network_policy_hash = NEW.network_policy_hash
                  AND study.admitted_at <= NEW.issued_at
                  AND NEW.expires_at <= study.expires_at
                 JOIN public.team_runtime_teamruntimebinding AS runtime
                   ON runtime.id = study.runtime_binding_id
                  AND runtime.organization_id = NEW.organization_id
                  AND runtime.execution_mode = 'LIVE'
                  AND NOT runtime.simulation
                  AND runtime.activation_epoch = NEW.runtime_activation_epoch
                  AND runtime.generation = NEW.runtime_generation
                  AND runtime.desired_state = 'RUNNING'
                  AND runtime.observed_state = 'RUNNING'
                WHERE candidate.id = NEW.candidate_observation_id
                  AND result.id = NEW.search_result_id
                  AND attempt.id = NEW.search_attempt_id
                  AND candidate.organization_id = NEW.organization_id
           )
           OR NOT EXISTS (
               SELECT 1
                 FROM public.market_research_searchproviderbinding AS binding
                WHERE binding.id = NEW.search_provider_binding_id
                  AND binding.organization_id = NEW.organization_id
                  AND binding.provider_id = NEW.provider_id
                  AND binding.provider_version = NEW.provider_version
                  AND binding.capability_hash = NEW.provider_config_hash
                  AND binding.registry_snapshot_hash = NEW.provider_registry_hash
                  AND binding.source_policy_set_hash = NEW.source_policy_set_hash
                  AND binding.source_policy_hash = NEW.source_policy_hash
                  AND binding.network_policy_hash = NEW.network_policy_hash
                  AND binding.admitted_at <= NEW.issued_at
                  AND (binding.expires_at IS NULL OR NEW.expires_at <= binding.expires_at)
                  AND (
                      binding.source_policy_expires_at IS NULL
                      OR NEW.expires_at <= binding.source_policy_expires_at
                  )
           )
           OR NOT EXISTS (
               SELECT 1
                 FROM public.market_research_searchcandidateobservation AS candidate,
                      LATERAL jsonb_array_elements(candidate.source_ref_documents) AS source
                WHERE candidate.id = NEW.candidate_observation_id
                  AND source ->> 'source_ref' = NEW.source_ref
                  AND NEW.source_document_hash = public.growth_canonical_sha256(
                      jsonb_build_object(
                          'document_id', source ->> 'document_id',
                          'source_id', source ->> 'source_id',
                          'source_policy_hash', NEW.source_policy_hash,
                          'source_ref', source ->> 'source_ref',
                          'source_uri', source ->> 'source_uri'
                      )
                  )
           ) THEN
            RAISE EXCEPTION 'EncryptedSourceLocator lineage rejected'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_sourcelocatorredemptiongrant' THEN
        SELECT public.growth_canonical_sha256(jsonb_build_object(
                   'schema_version',
                       'showra.growth.source-locator-redemption-capability.v2',
                   'organization_id', NEW.organization_id::text,
                   'capability_ref', NEW.capability_ref,
                   'issuance_nonce', NEW.issuance_nonce,
                   'locator_ref', locator.locator_ref,
                   'locator_hash', locator.locator_hash,
                   'runtime_binding_ref', locator.runtime_binding_id::text,
                   'binding_epoch', NEW.runtime_activation_epoch,
                   'binding_generation', NEW.runtime_generation,
                   'locator_revocation_epoch', NEW.locator_revocation_epoch,
                   'candidate_ref', locator.candidate_observation_id::text,
                   'source_ref', locator.source_ref,
                   'source_ref_document_hash', locator.source_document_hash,
                   'fetch_attempt_ref', attempt.id::text,
                   'fetch_attempt_reservation_hash', NEW.fetch_attempt_reservation_hash,
                   'fetch_execution_request_hash', NEW.fetch_execution_request_hash,
                   'fetch_provider_binding_ref', attempt.fetch_provider_binding_id::text,
                   'audience', NEW.audience,
                   'issued_at', public.growth_source_locator_rfc3339_v2(NEW.issued_at),
                   'expires_at', public.growth_source_locator_rfc3339_v2(NEW.expires_at)
               ))
          INTO expected_capability_hash
          FROM public.market_research_encryptedsourcelocator AS locator
          JOIN public.market_research_sourcefetchattempt AS attempt
            ON attempt.id = NEW.source_fetch_attempt_id
          JOIN public.team_runtime_teamruntimebinding AS runtime
            ON runtime.id = locator.runtime_binding_id
           AND runtime.organization_id = NEW.organization_id
           AND runtime.execution_mode = 'LIVE'
           AND NOT runtime.simulation
           AND runtime.activation_epoch = locator.runtime_activation_epoch
           AND runtime.generation = locator.runtime_generation
           AND runtime.desired_state = 'RUNNING'
           AND runtime.observed_state = 'RUNNING'
         WHERE locator.id = NEW.source_locator_id
           AND locator.organization_id = NEW.organization_id
           AND attempt.organization_id = NEW.organization_id
           AND attempt.candidate_observation_id = locator.candidate_observation_id
           AND attempt.source_ref = locator.source_ref
           AND attempt.source_document_hash = locator.source_document_hash
           AND attempt.source_locator_capability_ref = locator.locator_ref
           AND attempt.source_locator_capability_hash = locator.locator_hash
           AND attempt.status = 'RESERVED'
           AND attempt.operation_key IS NOT NULL
           AND attempt.provider_admission_id IS NOT NULL
           AND NEW.runtime_activation_epoch = locator.runtime_activation_epoch
           AND NEW.runtime_generation = locator.runtime_generation
           AND NEW.locator_revocation_epoch = locator.revocation_epoch
           AND NEW.issued_at >= locator.issued_at
           AND NEW.expires_at <= locator.expires_at
           AND NEW.issued_at >= attempt.reserved_at
           AND attempt.reservation_expires_at IS NOT NULL
           AND NEW.expires_at <= attempt.reservation_expires_at
           AND NOT EXISTS (
               SELECT 1
                 FROM public.market_research_sourcelocatorrevocation AS revoked
                WHERE revoked.source_locator_id = locator.id
           );
        IF expected_capability_hash IS NULL
           OR NEW.execution_mode <> 'LIVE' OR NEW.simulation
           OR NEW.capability_hash IS DISTINCT FROM expected_capability_hash
           OR NEW.terminal_at IS NOT NULL OR NEW.terminal_reason <> ''
           OR NEW.expires_at <= NEW.issued_at
           OR NEW.expires_at > NEW.issued_at + interval '10 minutes'
           OR NEW.fetch_attempt_reservation_hash IS DISTINCT FROM (
               SELECT reservation_hash
                 FROM public.market_research_sourcefetchattempt
                WHERE id = NEW.source_fetch_attempt_id
           )
           OR NEW.fetch_execution_request_hash IS DISTINCT FROM (
               SELECT execution_request_hash
                 FROM public.market_research_sourcefetchattempt
                WHERE id = NEW.source_fetch_attempt_id
           ) THEN
            RAISE EXCEPTION 'SourceLocatorRedemptionGrant lineage rejected'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_sourcelocatorrevocation' THEN
        IF NEW.execution_mode <> 'LIVE' OR NEW.simulation
           OR NOT EXISTS (
               SELECT 1
                 FROM public.market_research_encryptedsourcelocator AS locator
                WHERE locator.id = NEW.source_locator_id
                  AND locator.organization_id = NEW.organization_id
                  AND NEW.revocation_epoch = locator.revocation_epoch + 1
                  AND NEW.revoked_at >= locator.issued_at
                  AND NOT EXISTS (
                      SELECT 1
                        FROM public.market_research_encryptedsourcelocator AS newer
                       WHERE newer.organization_id = locator.organization_id
                         AND newer.candidate_observation_id = locator.candidate_observation_id
                         AND newer.source_ref = locator.source_ref
                         AND newer.source_document_hash = locator.source_document_hash
                         AND newer.rotation_ordinal > locator.rotation_ordinal
                  )
           ) THEN
            RAISE EXCEPTION 'SourceLocatorRevocation lineage rejected'
                USING ERRCODE = '23514';
        END IF;
    ELSE
        RAISE EXCEPTION 'Unexpected source locator table'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_source_locator_mutation_guard_v2()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Source locator records cannot be deleted'
            USING ERRCODE = '55000';
    END IF;
    IF TG_TABLE_NAME <> 'market_research_sourcelocatorredemptiongrant' THEN
        RAISE EXCEPTION 'Source locator records are append-only'
            USING ERRCODE = '55000';
    END IF;
    IF OLD.terminal_at IS NOT NULL
       OR NEW.terminal_at IS NULL
       OR NEW.terminal_reason NOT IN ('REDEEMED', 'EXPIRED', 'REVOKED')
       OR NEW.terminal_at < OLD.issued_at
       OR (to_jsonb(NEW) - ARRAY['terminal_at','terminal_reason','updated_at'])
          IS DISTINCT FROM
          (to_jsonb(OLD) - ARRAY['terminal_at','terminal_reason','updated_at']) THEN
        RAISE EXCEPTION 'Source locator redemption terminal transition rejected'
            USING ERRCODE = '55000';
    END IF;
    RETURN NEW;
END;
$$;
"""

TRIGGER_SQL = f"""
DROP TRIGGER IF EXISTS growth_source_locator_insert_guard_v2 ON public.{LOCATOR_TABLE};
CREATE TRIGGER growth_source_locator_insert_guard_v2
  BEFORE INSERT ON public.{LOCATOR_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_insert_guard_v2();
DROP TRIGGER IF EXISTS growth_source_locator_mutation_guard_v2 ON public.{LOCATOR_TABLE};
CREATE TRIGGER growth_source_locator_mutation_guard_v2
  BEFORE UPDATE OR DELETE ON public.{LOCATOR_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_mutation_guard_v2();

DROP TRIGGER IF EXISTS growth_source_locator_insert_guard_v2 ON public.{REDEMPTION_TABLE};
CREATE TRIGGER growth_source_locator_insert_guard_v2
  BEFORE INSERT ON public.{REDEMPTION_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_insert_guard_v2();
DROP TRIGGER IF EXISTS growth_source_locator_mutation_guard_v2 ON public.{REDEMPTION_TABLE};
CREATE TRIGGER growth_source_locator_mutation_guard_v2
  BEFORE UPDATE OR DELETE ON public.{REDEMPTION_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_mutation_guard_v2();

DROP TRIGGER IF EXISTS growth_source_locator_insert_guard_v2 ON public.{REVOCATION_TABLE};
CREATE TRIGGER growth_source_locator_insert_guard_v2
  BEFORE INSERT ON public.{REVOCATION_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_insert_guard_v2();
DROP TRIGGER IF EXISTS growth_source_locator_mutation_guard_v2 ON public.{REVOCATION_TABLE};
CREATE TRIGGER growth_source_locator_mutation_guard_v2
  BEFORE UPDATE OR DELETE ON public.{REVOCATION_TABLE}
  FOR EACH ROW EXECUTE FUNCTION public.growth_source_locator_mutation_guard_v2();
"""


def install_locator_fence(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.connection.ops.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(DENIED_WORKER_ROLES)],
        )
        present = {row[0] for row in cursor.fetchall()}
        missing = sorted(set(DENIED_WORKER_ROLES) - present)
        if missing:
            raise RuntimeError(
                "Source locator fence requires initialized Growth DB roles: " + ", ".join(missing)
            )
        cursor.execute(LOCATOR_AWARE_CANONICAL_HASH_SQL)
        cursor.execute(LOCATOR_FENCE_SQL)
        cursor.execute(TRIGGER_SQL)
        for table in LOCATOR_PRIVATE_TABLES:
            table_sql = quote(table)
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM PUBLIC")
            for role in DENIED_WORKER_ROLES:
                cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {quote(role)}")


def uninstall_locator_fence(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.connection.ops.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table in LOCATOR_PRIVATE_TABLES:
            table_sql = quote(table)
            cursor.execute(
                f"DROP TRIGGER IF EXISTS growth_source_locator_insert_guard_v2 ON {table_sql}"
            )
            cursor.execute(
                f"DROP TRIGGER IF EXISTS growth_source_locator_mutation_guard_v2 ON {table_sql}"
            )
        cursor.execute(
            import_module(
                "market_research.migrations.0020_sourcefetchattempt_live_shadow_fence"
            ).FETCH_CANONICAL_HASH_BRANCH_SQL
        )


SHA256_VALIDATOR = django.core.validators.RegexValidator(
    message="Expected a canonical sha256:<64 lowercase hex> value.",
    regex=r"^sha256:[0-9a-f]{64}$",
)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0025_live_shadow_operation_context_planner_fence"),
        ("organizations", "0002_add_operator_role"),
        ("team_runtime", "0013_source_verifier_roster_v2"),
    ]

    operations = [
        migrations.CreateModel(
            name="EncryptedSourceLocator",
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
                ("runtime_activation_epoch", models.PositiveBigIntegerField()),
                ("runtime_generation", models.PositiveBigIntegerField()),
                ("source_ref", models.CharField(max_length=255)),
                (
                    "source_document_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("provider_id", models.CharField(max_length=128)),
                ("provider_version", models.CharField(max_length=128)),
                (
                    "provider_config_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "provider_registry_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "source_policy_set_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "source_policy_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "network_policy_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("revocation_epoch", models.PositiveBigIntegerField()),
                ("rotation_ordinal", models.PositiveBigIntegerField()),
                (
                    "locator_ref",
                    models.CharField(
                        max_length=80,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected one opaque encrypted source locator ref.",
                                regex=r"^source-locator:[A-Za-z0-9_-]{32}$",
                            )
                        ],
                    ),
                ),
                (
                    "locator_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "binding_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("encryption_nonce", models.BinaryField(max_length=12)),
                ("ciphertext", models.BinaryField(max_length=12_288)),
                ("issued_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                (
                    "candidate_observation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="market_research.searchcandidateobservation",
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
                    "runtime_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="team_runtime.teamruntimebinding",
                    ),
                ),
                (
                    "search_attempt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="market_research.searchattempt",
                    ),
                ),
                (
                    "search_provider_binding",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="market_research.searchproviderbinding",
                    ),
                ),
                (
                    "search_result",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="market_research.searchpagereceipt",
                    ),
                ),
                (
                    "study",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="encrypted_source_locators",
                        to="market_research.liveshadowstudy",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="SourceLocatorRedemptionGrant",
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
                    "capability_ref",
                    models.CharField(
                        max_length=96,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected one opaque source locator redemption ref.",
                                regex=r"^source-locator-redemption:[A-Za-z0-9_-]{32}$",
                            )
                        ],
                    ),
                ),
                (
                    "capability_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "issuance_nonce",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "audience",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a typed opaque ledger identifier.",
                                regex=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
                            )
                        ],
                    ),
                ),
                ("runtime_activation_epoch", models.PositiveBigIntegerField()),
                ("runtime_generation", models.PositiveBigIntegerField()),
                ("locator_revocation_epoch", models.PositiveBigIntegerField()),
                (
                    "fetch_attempt_reservation_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "fetch_execution_request_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("issued_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                ("terminal_at", models.DateTimeField(blank=True, null=True)),
                (
                    "terminal_reason",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("REDEEMED", "Redeemed"),
                            ("EXPIRED", "Expired"),
                            ("REVOKED", "Revoked"),
                        ],
                        max_length=16,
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
                        related_name="source_locator_redemption_grant",
                        to="market_research.sourcefetchattempt",
                    ),
                ),
                (
                    "source_locator",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="redemption_grants",
                        to="market_research.encryptedsourcelocator",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="SourceLocatorRevocation",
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
                ("revocation_epoch", models.PositiveBigIntegerField()),
                ("revoked_at", models.DateTimeField()),
                (
                    "reason_code",
                    models.CharField(
                        max_length=128,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected an uppercase machine-readable reason code.",
                                regex=r"^[A-Z][A-Z0-9_]*$",
                            )
                        ],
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
                    "source_locator",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revocation",
                        to="market_research.encryptedsourcelocator",
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="encryptedsourcelocator",
            index=models.Index(
                fields=["organization", "candidate_observation", "expires_at"],
                name="market_locator_candidate_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="encryptedsourcelocator",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_research_encryptedsourcelocator_live_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="encryptedsourcelocator",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_research_encryptedsourcelocator_not_simulated",
            ),
        ),
        migrations.AddConstraint(
            model_name="encryptedsourcelocator",
            constraint=models.UniqueConstraint(
                fields=(
                    "organization",
                    "candidate_observation",
                    "source_ref",
                    "source_document_hash",
                    "rotation_ordinal",
                ),
                name="market_research_unique_encrypted_source_locator",
            ),
        ),
        migrations.AddConstraint(
            model_name="encryptedsourcelocator",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("runtime_activation_epoch__gte", 1),
                    ("runtime_generation__gte", 1),
                    ("revocation_epoch__gte", 1),
                    ("rotation_ordinal__gte", 1),
                ),
                name="market_research_locator_fences_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="encryptedsourcelocator",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expires_at__gt", models.F("issued_at")),
                    (
                        "expires_at__lte",
                        django.db.models.expressions.CombinedExpression(
                            models.F("issued_at"),
                            "+",
                            models.Value(value=datetime.timedelta(days=7)),
                        ),
                    ),
                ),
                name="market_research_locator_ttl_bounded",
            ),
        ),
        migrations.AddIndex(
            model_name="sourcelocatorredemptiongrant",
            index=models.Index(
                fields=["organization", "source_locator", "expires_at"],
                name="market_locator_grant_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorredemptiongrant",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_research_sourcelocatorredemptiongrant_live_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorredemptiongrant",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_research_sourcelocatorredemptiongrant_not_simulated",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorredemptiongrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("runtime_activation_epoch__gte", 1),
                    ("runtime_generation__gte", 1),
                    ("locator_revocation_epoch__gte", 1),
                ),
                name="market_research_redemption_fences_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorredemptiongrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expires_at__gt", models.F("issued_at")),
                    (
                        "expires_at__lte",
                        django.db.models.expressions.CombinedExpression(
                            models.F("issued_at"),
                            "+",
                            models.Value(value=datetime.timedelta(seconds=600)),
                        ),
                    ),
                ),
                name="market_research_redemption_ttl_bounded",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorredemptiongrant",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("terminal_at__isnull", True), ("terminal_reason", "")),
                    models.Q(
                        ("terminal_at__isnull", False),
                        ("terminal_reason__in", ["REDEEMED", "EXPIRED", "REVOKED"]),
                    ),
                    _connector="OR",
                ),
                name="market_research_redemption_terminal_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorrevocation",
            constraint=models.CheckConstraint(
                condition=models.Q(("execution_mode", "LIVE")),
                name="market_research_sourcelocatorrevocation_live_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorrevocation",
            constraint=models.CheckConstraint(
                condition=models.Q(("simulation", False)),
                name="market_research_sourcelocatorrevocation_not_simulated",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocatorrevocation",
            constraint=models.CheckConstraint(
                condition=models.Q(("revocation_epoch__gte", 2)),
                name="market_research_locator_revocation_positive",
            ),
        ),
        migrations.RunPython(
            install_locator_fence,
            reverse_code=uninstall_locator_fence,
        ),
    ]
