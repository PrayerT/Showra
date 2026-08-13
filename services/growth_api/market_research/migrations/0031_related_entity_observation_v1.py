from __future__ import annotations

import uuid

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

TABLE = "market_research_relatedentityobservationattempt"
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
            r"""
            CREATE OR REPLACE FUNCTION public.growth_guard_related_entity_observation_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            DECLARE
                evidence_row record;
                candidate_hash text;
                span_item jsonb;
                current_span jsonb;
                span_match_count integer := 0;
                span_start integer;
                span_end integer;
                target_text text;
                context_text text;
                derived_target_hash text;
                derived_context_hash text;
                derived_name_kind text;
                expected_selector jsonb;
                expected_result jsonb;
                immutable_old jsonb;
                immutable_new jsonb;
            BEGIN
                SELECT evidence.*, candidate.observation_hash AS candidate_hash_value
                  INTO evidence_row
                  FROM public.market_research_sourceevidencesnapshot AS evidence
                  JOIN public.market_research_searchcandidateobservation AS candidate
                    ON candidate.id = NEW.source_candidate_observation_id
                   AND candidate.id = evidence.candidate_observation_id
                   AND candidate.organization_id = NEW.organization_id
                  JOIN public.market_research_sourcefetchattempt AS fetch_attempt
                    ON fetch_attempt.id = evidence.source_fetch_attempt_id
                   AND fetch_attempt.organization_id = NEW.organization_id
                   AND fetch_attempt.status = 'SUCCEEDED'
                 WHERE evidence.id = NEW.source_evidence_snapshot_id
                   AND evidence.organization_id = NEW.organization_id
                   AND evidence.execution_mode = 'LIVE'
                   AND NOT evidence.simulation
                   AND evidence.fetch_receipt_verified
                   AND evidence.evidence_level = 'FETCHED_ORIGIN_SNAPSHOT'
                   AND evidence.snapshot_hash = NEW.source_snapshot_hash
                   AND evidence.sanitized_content_hash =
                       NEW.source_sanitized_content_hash
                   AND evidence.text_span_set_hash = NEW.source_text_span_set_hash;
                IF NOT FOUND
                   OR NEW.execution_mode <> 'LIVE'
                   OR NEW.simulation
                   OR NEW.customer_side_effects
                   OR NEW.customer_write_operations
                   OR NEW.relation_type <> 'DIRECT_CUSTOMER' THEN
                    RAISE EXCEPTION 'Related-entity source lineage is invalid'
                        USING ERRCODE = '23514';
                END IF;
                candidate_hash := evidence_row.candidate_hash_value;
                FOR span_item IN
                    SELECT value
                      FROM jsonb_array_elements(evidence_row.text_span_documents)
                LOOP
                    IF span_item ->> 'span_ref' = NEW.span_ref THEN
                        current_span := span_item;
                        span_match_count := span_match_count + 1;
                    END IF;
                END LOOP;
                IF span_match_count <> 1 THEN
                    RAISE EXCEPTION 'Related-entity span is not unique'
                        USING ERRCODE = '23514';
                END IF;
                span_start := (current_span ->> 'start_char_offset')::integer;
                span_end := (current_span ->> 'end_char_offset')::integer;
                IF NOT (
                    0 <= span_start
                    AND span_start <= NEW.relation_context_start_char_offset
                    AND NEW.relation_context_start_char_offset <=
                        NEW.target_mention_start_char_offset
                    AND NEW.target_mention_start_char_offset <
                        NEW.target_mention_end_char_offset
                    AND NEW.target_mention_end_char_offset <=
                        NEW.relation_context_end_char_offset
                    AND NEW.relation_context_end_char_offset <= span_end
                    AND span_end <= char_length(evidence_row.sanitized_content)
                    AND NEW.relation_context_end_char_offset -
                        NEW.relation_context_start_char_offset <= 2000
                ) THEN
                    RAISE EXCEPTION 'Related-entity offsets are invalid'
                        USING ERRCODE = '23514';
                END IF;
                target_text := substr(
                    evidence_row.sanitized_content,
                    NEW.target_mention_start_char_offset + 1,
                    NEW.target_mention_end_char_offset -
                        NEW.target_mention_start_char_offset
                );
                context_text := substr(
                    evidence_row.sanitized_content,
                    NEW.relation_context_start_char_offset + 1,
                    NEW.relation_context_end_char_offset -
                        NEW.relation_context_start_char_offset
                );
                IF char_length(target_text) < 2
                   OR char_length(target_text) > 500
                   OR target_text <> btrim(target_text)
                   OR target_text ~ E'[\n\r\t]'
                   OR target_text ~* 'https?://|@'
                   OR position(target_text IN context_text) = 0
                   OR (
                       char_length(context_text) -
                       char_length(replace(context_text, target_text, ''))
                      ) <> char_length(target_text)
                   OR position('客户' IN context_text) = 0 THEN
                    RAISE EXCEPTION 'Related-entity customer mention is not explicit'
                        USING ERRCODE = '23514';
                END IF;
                derived_target_hash := public.growth_text_sha256(target_text);
                derived_context_hash := public.growth_text_sha256(context_text);
                derived_name_kind := CASE
                    WHEN target_text ~ '(股份有限公司|有限责任公司|有限公司)$'
                    THEN 'FULL_LEGAL_NAME'
                    ELSE 'DISCLOSED_NAME'
                END;
                expected_selector := jsonb_build_object(
                    'schema_version', 'showra.related-entity-observation-selector.v1',
                    'observation_attempt_ref', NEW.id::text,
                    'source_evidence_snapshot_ref', NEW.source_evidence_snapshot_id::text,
                    'source_evidence_snapshot_hash', NEW.source_snapshot_hash,
                    'source_candidate_observation_ref',
                        NEW.source_candidate_observation_id::text,
                    'source_candidate_observation_hash', candidate_hash,
                    'source_sanitized_content_hash',
                        NEW.source_sanitized_content_hash,
                    'source_text_span_set_hash', NEW.source_text_span_set_hash,
                    'span_ref', NEW.span_ref,
                    'page_status', current_span ->> 'page_status',
                    'page_number', current_span -> 'page_number',
                    'target_mention_start_char_offset',
                        NEW.target_mention_start_char_offset,
                    'target_mention_end_char_offset',
                        NEW.target_mention_end_char_offset,
                    'relation_context_start_char_offset',
                        NEW.relation_context_start_char_offset,
                    'relation_context_end_char_offset',
                        NEW.relation_context_end_char_offset,
                    'relation_type', NEW.relation_type
                );
                IF NEW.selector_document IS DISTINCT FROM expected_selector
                   OR NEW.selector_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(expected_selector) THEN
                    RAISE EXCEPTION 'Related-entity selector hash mismatch'
                        USING ERRCODE = '23514';
                END IF;
                expected_result := expected_selector || jsonb_build_object(
                    'schema_version', 'showra.related-entity-observation-result.v1',
                    'target_mention', target_text,
                    'target_name_kind', derived_name_kind,
                    'target_mention_hash', derived_target_hash,
                    'relation_context_hash', derived_context_hash,
                    'assertion_scope', 'SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION',
                    'evidence_level', 'FETCHED_ORIGIN_SNAPSHOT',
                    'qualification_grants', jsonb_build_array(),
                    'customer_side_effect_count', 0,
                    'external_write_count', 0
                );

                IF TG_OP = 'INSERT' THEN
                    IF NEW.status <> 'RESERVED'
                       OR NEW.started_at IS NOT NULL
                       OR NEW.completed_at IS NOT NULL
                       OR NEW.error_code <> ''
                       OR NEW.target_mention <> ''
                       OR NEW.target_name_kind <> ''
                       OR NEW.target_mention_hash <> ''
                       OR NEW.relation_context_hash <> ''
                       OR NEW.result_document <> '{}'::jsonb
                       OR NEW.result_hash <> '' THEN
                        RAISE EXCEPTION 'Related-entity attempt must begin RESERVED'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;

                immutable_old := to_jsonb(OLD) - ARRAY[
                    'updated_at', 'started_at', 'completed_at', 'status',
                    'error_code', 'target_mention', 'target_name_kind',
                    'target_mention_hash', 'relation_context_hash',
                    'result_document', 'result_hash'
                ];
                immutable_new := to_jsonb(NEW) - ARRAY[
                    'updated_at', 'started_at', 'completed_at', 'status',
                    'error_code', 'target_mention', 'target_name_kind',
                    'target_mention_hash', 'relation_context_hash',
                    'result_document', 'result_hash'
                ];
                IF immutable_old IS DISTINCT FROM immutable_new THEN
                    RAISE EXCEPTION 'Related-entity preclaim is immutable'
                        USING ERRCODE = '55000';
                END IF;
                IF OLD.status = 'RESERVED' AND NEW.status = 'RUNNING' THEN
                    IF NEW.started_at IS NULL
                       OR NEW.started_at < NEW.reserved_at
                       OR NEW.completed_at IS NOT NULL
                       OR NEW.error_code <> ''
                       OR NEW.target_mention <> ''
                       OR NEW.target_name_kind <> ''
                       OR NEW.target_mention_hash <> ''
                       OR NEW.relation_context_hash <> ''
                       OR NEW.result_document <> '{}'::jsonb
                       OR NEW.result_hash <> '' THEN
                        RAISE EXCEPTION 'Related-entity START transition is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;
                IF OLD.status = 'RUNNING' AND NEW.status = 'SUCCEEDED' THEN
                    IF NEW.started_at IS DISTINCT FROM OLD.started_at
                       OR NEW.completed_at IS NULL
                       OR NEW.completed_at < NEW.started_at
                       OR NEW.error_code <> ''
                       OR NEW.target_mention IS DISTINCT FROM target_text
                       OR NEW.target_name_kind IS DISTINCT FROM derived_name_kind
                       OR NEW.target_mention_hash IS DISTINCT FROM derived_target_hash
                       OR NEW.relation_context_hash IS DISTINCT FROM derived_context_hash
                       OR NEW.result_document IS DISTINCT FROM expected_result
                       OR NEW.result_hash IS DISTINCT FROM
                          public.growth_canonical_sha256(expected_result) THEN
                        RAISE EXCEPTION 'Related-entity commit is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'Related-entity transition is forbidden'
                    USING ERRCODE = '55000';
            END
            $function$;

            CREATE OR REPLACE FUNCTION public.growth_reject_related_entity_delete_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                RAISE EXCEPTION 'Related-entity attempts cannot be deleted'
                    USING ERRCODE = '55000';
            END
            $function$;

            DROP TRIGGER IF EXISTS market_related_entity_guard
              ON public.market_research_relatedentityobservationattempt;
            CREATE TRIGGER market_related_entity_guard
            BEFORE INSERT OR UPDATE
            ON public.market_research_relatedentityobservationattempt
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_related_entity_observation_v1();

            DROP TRIGGER IF EXISTS market_related_entity_reject_delete
              ON public.market_research_relatedentityobservationattempt;
            CREATE TRIGGER market_related_entity_reject_delete
            BEFORE DELETE
            ON public.market_research_relatedentityobservationattempt
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_reject_related_entity_delete_v1();
            """
        )


def _remove_security(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"DROP TRIGGER IF EXISTS market_related_entity_guard ON public.{TABLE}")
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_related_entity_reject_delete ON public.{TABLE}"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_guard_related_entity_observation_v1()"
        )
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_reject_related_entity_delete_v1()")


SHA256_VALIDATOR = django.core.validators.RegexValidator(
    regex="^sha256:[0-9a-f]{64}$",
    message="Expected a canonical sha256:<64 lowercase hex> value.",
)
IDENTIFIER_VALIDATOR = django.core.validators.RegexValidator(
    regex="^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    message="Expected a typed opaque ledger identifier.",
)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0030_source_evidence_text_spans_v1"),
        ("organizations", "0002_add_operator_role"),
    ]

    operations = [
        migrations.CreateModel(
            name="RelatedEntityObservationAttempt",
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
                        validators=[IDENTIFIER_VALIDATOR],
                    ),
                ),
                (
                    "relation_type",
                    models.CharField(
                        choices=[("DIRECT_CUSTOMER", "Direct customer")],
                        default="DIRECT_CUSTOMER",
                        max_length=32,
                    ),
                ),
                (
                    "span_ref",
                    models.CharField(max_length=160, validators=[IDENTIFIER_VALIDATOR]),
                ),
                (
                    "source_snapshot_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "source_sanitized_content_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                (
                    "source_text_span_set_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("target_mention_start_char_offset", models.PositiveIntegerField()),
                ("target_mention_end_char_offset", models.PositiveIntegerField()),
                ("relation_context_start_char_offset", models.PositiveIntegerField()),
                ("relation_context_end_char_offset", models.PositiveIntegerField()),
                ("selector_document", models.JSONField()),
                (
                    "selector_hash",
                    models.CharField(max_length=71, validators=[SHA256_VALIDATOR]),
                ),
                ("reserved_at", models.DateTimeField()),
                ("started_at", models.DateTimeField(blank=True, null=True)),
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
                                regex="^[A-Z][A-Z0-9_]*$",
                                message=("Expected an uppercase machine-readable reason code."),
                            )
                        ],
                    ),
                ),
                ("target_mention", models.CharField(blank=True, max_length=500)),
                (
                    "target_name_kind",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("FULL_LEGAL_NAME", "Full legal name"),
                            ("DISCLOSED_NAME", "Disclosed name"),
                        ],
                        max_length=24,
                    ),
                ),
                (
                    "target_mention_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[SHA256_VALIDATOR],
                    ),
                ),
                (
                    "relation_context_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[SHA256_VALIDATOR],
                    ),
                ),
                ("result_document", models.JSONField(blank=True, default=dict)),
                (
                    "result_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[SHA256_VALIDATOR],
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "source_candidate_observation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="related_entity_observation_attempts",
                        to="market_research.searchcandidateobservation",
                    ),
                ),
                (
                    "source_evidence_snapshot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="related_entity_observation_attempts",
                        to="market_research.sourceevidencesnapshot",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("execution_mode", "LIVE")),
                        name=("market_research_relatedentityobservationattempt_live_only"),
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("simulation", False)),
                        name=("market_research_relatedentityobservationattempt_not_simulated"),
                    ),
                    models.UniqueConstraint(
                        fields=(
                            "source_evidence_snapshot",
                            "span_ref",
                            "target_mention_start_char_offset",
                            "target_mention_end_char_offset",
                            "relation_type",
                        ),
                        name="market_research_related_entity_exact_target_once",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("customer_side_effects", False),
                            ("customer_write_operations", False),
                            ("relation_type__in", ["DIRECT_CUSTOMER"]),
                        ),
                        name="market_research_related_entity_read_only",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("status", "RESERVED"),
                            ("status", "RUNNING"),
                            ("status", "SUCCEEDED"),
                            _connector="OR",
                        ),
                        name="market_research_related_entity_status_valid",
                    ),
                ],
            },
        ),
        migrations.RunPython(_install_security, _remove_security),
    ]
