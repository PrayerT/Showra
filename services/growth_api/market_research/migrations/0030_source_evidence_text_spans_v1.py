from __future__ import annotations

import django.core.validators
from django.db import migrations, models

TABLE = "market_research_sourceevidencesnapshot"
EMPTY_SHA256 = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _install_span_guard(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"""
            CREATE OR REPLACE FUNCTION public.growth_guard_source_evidence_text_spans_v1()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY INVOKER
            SET search_path = pg_catalog, public
            AS $function$
            DECLARE
                item jsonb;
                index integer;
                span_count integer;
                start_offset integer;
                end_offset integer;
                previous_end integer := -1;
                page_number integer;
                previous_page integer := 0;
                seen_span_refs text[] := ARRAY[]::text[];
            BEGIN
                IF jsonb_typeof(NEW.text_span_documents) <> 'array' THEN
                    RAISE EXCEPTION 'Source evidence text spans must be an array'
                        USING ERRCODE = '23514';
                END IF;
                span_count := jsonb_array_length(NEW.text_span_documents);
                IF span_count = 0 THEN
                    IF NEW.text_span_set_hash <> '{EMPTY_SHA256}'
                       OR NEW.snapshot_document ? 'text_spans'
                       OR NEW.snapshot_document ? 'text_span_set_hash' THEN
                        RAISE EXCEPTION 'Empty source evidence text spans are not canonical'
                            USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END IF;
                IF span_count > 256
                   OR NEW.text_span_set_hash IS DISTINCT FROM
                      public.growth_canonical_sha256(
                          jsonb_build_object(
                              'schema_version', 'showra.source-evidence-text-spans.v1',
                              'text_spans', NEW.text_span_documents
                          )
                      )
                   OR NEW.snapshot_document -> 'text_spans'
                      IS DISTINCT FROM NEW.text_span_documents
                   OR NEW.snapshot_document ->> 'text_span_set_hash'
                      IS DISTINCT FROM NEW.text_span_set_hash THEN
                    RAISE EXCEPTION 'Source evidence text-span set hash mismatch'
                        USING ERRCODE = '23514';
                END IF;

                FOR index IN 0..span_count - 1 LOOP
                    item := NEW.text_span_documents -> index;
                    IF jsonb_typeof(item) <> 'object'
                       OR public.growth_jsonb_object_length(item) <> 6
                       OR NOT item ?& ARRAY[
                           'span_ref', 'page_status', 'page_number',
                           'start_char_offset', 'end_char_offset', 'text_hash'
                       ]
                       OR length(item ->> 'span_ref') > 160
                       OR item ->> 'span_ref' !~ '^[A-Za-z0-9][A-Za-z0-9._:-]*$'
                       OR item ->> 'span_ref' = ANY(seen_span_refs)
                       OR item ->> 'page_status' NOT IN (
                           'SINGLE_PAGE_DOCUMENT', 'EXACT_PAGE', 'UNKNOWN'
                       )
                       OR jsonb_typeof(item -> 'start_char_offset') <> 'number'
                       OR item ->> 'start_char_offset' !~ '^(0|[1-9][0-9]*)$'
                       OR jsonb_typeof(item -> 'end_char_offset') <> 'number'
                       OR item ->> 'end_char_offset' !~ '^[1-9][0-9]*$'
                       OR item ->> 'text_hash' !~ '^sha256:[0-9a-f]{{64}}$' THEN
                        RAISE EXCEPTION 'Source evidence text-span schema is invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    start_offset := (item ->> 'start_char_offset')::integer;
                    end_offset := (item ->> 'end_char_offset')::integer;
                    IF start_offset < 0 OR end_offset <= start_offset
                       OR end_offset > char_length(NEW.sanitized_content)
                       OR (index = 0 AND start_offset <> 0)
                       OR start_offset < previous_end
                       OR (
                           index > 0
                           AND substr(
                               NEW.sanitized_content,
                               previous_end + 1,
                               start_offset - previous_end
                           ) <> E'\n'
                       )
                       OR item ->> 'text_hash' IS DISTINCT FROM
                          public.growth_text_sha256(
                              substr(
                                  NEW.sanitized_content,
                                  start_offset + 1,
                                  end_offset - start_offset
                              )
                          ) THEN
                        RAISE EXCEPTION 'Source evidence text-span offsets/hash are invalid'
                            USING ERRCODE = '23514';
                    END IF;
                    IF item ->> 'page_status' = 'SINGLE_PAGE_DOCUMENT' THEN
                        IF item -> 'page_number' IS DISTINCT FROM '1'::jsonb THEN
                            RAISE EXCEPTION 'Single-page evidence span page is invalid'
                                USING ERRCODE = '23514';
                        END IF;
                    ELSIF item ->> 'page_status' = 'EXACT_PAGE' THEN
                        IF jsonb_typeof(item -> 'page_number') <> 'number'
                           OR item ->> 'page_number' !~ '^[1-9][0-9]*$' THEN
                            RAISE EXCEPTION 'Exact-page evidence span page is missing'
                                USING ERRCODE = '23514';
                        END IF;
                    ELSIF item -> 'page_number' IS DISTINCT FROM 'null'::jsonb THEN
                        RAISE EXCEPTION 'Unknown-page evidence span carries a page'
                            USING ERRCODE = '23514';
                    END IF;
                    IF item -> 'page_number' <> 'null'::jsonb THEN
                        page_number := (item ->> 'page_number')::integer;
                        IF page_number < 1 OR page_number > 200
                           OR page_number <= previous_page THEN
                            RAISE EXCEPTION 'Source evidence page order is invalid'
                                USING ERRCODE = '23514';
                        END IF;
                        previous_page := page_number;
                    END IF;
                    previous_end := end_offset;
                    seen_span_refs := array_append(seen_span_refs, item ->> 'span_ref');
                END LOOP;
                IF previous_end <> char_length(NEW.sanitized_content) THEN
                    RAISE EXCEPTION 'Source evidence text spans do not cover projection'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END
            $function$;

            DROP TRIGGER IF EXISTS market_source_evidence_text_span_guard
              ON public.{TABLE};
            CREATE TRIGGER market_source_evidence_text_span_guard
            BEFORE INSERT OR UPDATE ON public.{TABLE}
            FOR EACH ROW
            EXECUTE FUNCTION public.growth_guard_source_evidence_text_spans_v1();
            """
        )


def _remove_span_guard(apps, schema_editor) -> None:
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"DROP TRIGGER IF EXISTS market_source_evidence_text_span_guard ON public.{TABLE}"
        )
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_guard_source_evidence_text_spans_v1()"
        )


class Migration(migrations.Migration):
    dependencies = [("market_research", "0029_jiangsuofficialregistryattempt")]

    operations = [
        migrations.AddField(
            model_name="sourceevidencesnapshot",
            name="text_span_documents",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="sourceevidencesnapshot",
            name="text_span_set_hash",
            field=models.CharField(
                default=EMPTY_SHA256,
                max_length=71,
                validators=[
                    django.core.validators.RegexValidator(
                        message="Expected a canonical sha256:<64 lowercase hex> value.",
                        regex="^sha256:[0-9a-f]{64}$",
                    )
                ],
            ),
        ),
        migrations.RunPython(_install_span_guard, _remove_span_guard),
    ]
