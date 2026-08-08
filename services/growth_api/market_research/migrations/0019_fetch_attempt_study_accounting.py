from django.db import migrations

"""Include SourceFetchAttempt in the study budget accounting guard.

The 0007 accounting trigger only sums ``market_research_searchattempt``;
once the source-fetch ledger (0018) mutates the same
``reserved_cost_micros`` / ``charged_cost_micros`` study fields, the guard
would reject every fetch settlement.  This migration re-creates the
validation function to add fetch attempts under the same status/clock
accounting rules, and attaches the constraint trigger to the new fetch
attempt table.
"""

FETCH_ATTEMPT_STUDY_ACCOUNTING_SQL = """
CREATE OR REPLACE FUNCTION public.growth_validate_market_research_study_accounting()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    target_study_id uuid;
    expected_reserved bigint;
    expected_charged bigint;
    actual public.market_research_liveshadowstudy%ROWTYPE;
BEGIN
    IF TG_TABLE_NAME = 'market_research_liveshadowstudy' THEN
        target_study_id := NEW.id;
    ELSE
        SELECT study_id INTO target_study_id
          FROM public.market_research_searchrun WHERE id = NEW.search_run_id;
    END IF;
    SELECT * INTO actual FROM public.market_research_liveshadowstudy
     WHERE id = target_study_id;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT
      COALESCE(sum(attempt.reserved_cost_micros) FILTER (
        WHERE attempt.status IN ('RESERVED', 'RUNNING')
      ), 0)
      + COALESCE((
          SELECT sum(attempt_fetch.reserved_cost_micros)
            FROM public.market_research_sourcefetchattempt AS attempt_fetch
            JOIN public.market_research_searchrun AS fetch_run
              ON fetch_run.id = attempt_fetch.search_run_id
           WHERE fetch_run.study_id = target_study_id
             AND attempt_fetch.status IN ('RESERVED', 'RUNNING')
      ), 0),
      COALESCE(sum(attempt.charged_cost_micros) FILTER (
        WHERE attempt.status IN (
          'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
        ) AND attempt.network_started_at IS NOT NULL
      ), 0)
      + COALESCE((
          SELECT sum(attempt_fetch.charged_cost_micros)
            FROM public.market_research_sourcefetchattempt AS attempt_fetch
            JOIN public.market_research_searchrun AS fetch_run
              ON fetch_run.id = attempt_fetch.search_run_id
           WHERE fetch_run.study_id = target_study_id
             AND attempt_fetch.status IN (
               'SUCCEEDED', 'FAILED_RETRYABLE', 'FAILED_TERMINAL', 'AMBIGUOUS'
             )
             AND attempt_fetch.network_started_at IS NOT NULL
      ), 0)
      INTO expected_reserved, expected_charged
      FROM public.market_research_searchattempt AS attempt
      JOIN public.market_research_searchrun AS run ON run.id = attempt.search_run_id
     WHERE run.study_id = target_study_id;
    IF ROW(actual.reserved_cost_micros, actual.charged_cost_micros)
       IS DISTINCT FROM ROW(expected_reserved, expected_charged) THEN
        RAISE EXCEPTION 'LIVE Shadow study budget accounting does not match attempts'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
"""

FETCH_ATTEMPT_ACCOUNTING_TRIGGER_SQL = """
DROP TRIGGER IF EXISTS growth_market_research_fetch_study_accounting
  ON public.market_research_sourcefetchattempt;
CREATE CONSTRAINT TRIGGER growth_market_research_fetch_study_accounting
  AFTER INSERT OR UPDATE ON public.market_research_sourcefetchattempt
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  EXECUTE FUNCTION public.growth_validate_market_research_study_accounting();
"""


def apply_fetch_attempt_study_accounting(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FETCH_ATTEMPT_STUDY_ACCOUNTING_SQL)
        cursor.execute(FETCH_ATTEMPT_ACCOUNTING_TRIGGER_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0018_sourcefetchattempt_and_more"),
    ]

    operations = [
        migrations.RunPython(
            apply_fetch_attempt_study_accounting,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
