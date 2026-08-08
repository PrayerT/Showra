from django.db import migrations

EXACT_OPERATION_KIND_CANONICAL_HASH_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_canonical_hash()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_TABLE_NAME = 'market_research_searchproviderbinding' THEN
        IF NEW.source_policy_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.source_policy_document) THEN
            RAISE EXCEPTION 'SearchProviderBinding source policy canonical hash mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_searchrun' THEN
        IF NEW.query_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.query_document) THEN
            RAISE EXCEPTION 'SearchRun query canonical hash mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_searchcandidateobservation' THEN
        IF NEW.observation_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.observation_document)
           OR NEW.source_ref_set_hash IS DISTINCT FROM public.growth_canonical_sha256(
               jsonb_build_object('source_refs', NEW.source_ref_documents)
           ) THEN
            RAISE EXCEPTION 'SearchCandidateObservation canonical hash mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_sourceevidencesnapshot' THEN
        IF NEW.source_document_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.source_document)
           OR NEW.snapshot_hash IS DISTINCT FROM
              public.growth_canonical_sha256(NEW.snapshot_document)
           OR NEW.sanitized_content_hash IS DISTINCT FROM
              public.growth_text_sha256(NEW.sanitized_content) THEN
            RAISE EXCEPTION 'SourceEvidenceSnapshot canonical hash mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_searchattempt' THEN
        IF NEW.reservation_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.reservation_document)
           OR jsonb_typeof(NEW.reservation_document) <> 'object'
           OR public.growth_jsonb_object_length(NEW.reservation_document) <> 14
           OR NEW.reservation_document ->> 'request_nonce'
              IS DISTINCT FROM NEW.request_nonce
           OR NEW.reservation_document ->> 'search_run_id' IS DISTINCT FROM NEW.search_run_id::text
           OR NEW.reservation_document ->> 'quota_window_id'
              IS DISTINCT FROM NEW.quota_window_id::text
           OR NEW.reservation_document ->> 'reservation_key'
              IS DISTINCT FROM NEW.reservation_key
           OR (NEW.reservation_document ->> 'page_ordinal')::integer
              IS DISTINCT FROM NEW.page_ordinal
           OR (NEW.reservation_document ->> 'attempt_ordinal')::integer
              IS DISTINCT FROM NEW.attempt_ordinal
           OR NEW.reservation_document ->> 'query_hash' IS DISTINCT FROM NEW.query_hash
           OR NEW.reservation_document ->> 'provider_id' IS DISTINCT FROM NEW.provider_id
           OR NEW.reservation_document ->> 'provider_version'
              IS DISTINCT FROM NEW.provider_version
           OR NEW.reservation_document ->> 'source_id' IS DISTINCT FROM NEW.source_id
           OR NEW.reservation_document ->> 'source_policy_hash'
              IS DISTINCT FROM NEW.source_policy_hash
           OR (NEW.reservation_document ->> 'reserved_cost_micros')::bigint
              IS DISTINCT FROM NEW.reserved_cost_micros
           OR (NEW.reservation_document ->> 'reserved_at')::timestamptz
              IS DISTINCT FROM NEW.reserved_at
           OR NEW.execution_request_hash IS DISTINCT FROM
              public.growth_canonical_sha256(NEW.execution_request_document)
           OR jsonb_typeof(NEW.execution_request_document) <> 'object'
           OR public.growth_jsonb_object_length(NEW.execution_request_document) <> 7
           OR NOT NEW.execution_request_document ?& ARRAY[
              'contract_version', 'search_attempt_ref', 'provider_binding_ref',
              'request_nonce', 'provider_capabilities_hash', 'query_hash', 'query'
           ]
           OR NEW.execution_request_document ->> 'contract_version'
              IS DISTINCT FROM (CASE NEW.operation_kind
                  WHEN 'ACCOUNT_DISCOVERY'
                  THEN 'live-account-discovery-execution-v1'
                  ELSE 'live-search-execution-v1'
              END)
           OR NEW.execution_request_document ->> 'search_attempt_ref'
              IS DISTINCT FROM NEW.id::text
           OR NEW.execution_request_document ->> 'request_nonce'
              IS DISTINCT FROM NEW.request_nonce
           OR NEW.execution_request_document ->> 'query_hash'
              IS DISTINCT FROM NEW.query_hash
           OR NEW.execution_request_document -> 'query' IS DISTINCT FROM (
              SELECT run.query_document
                FROM public.market_research_searchrun AS run
               WHERE run.id = NEW.search_run_id
           )
           OR NEW.execution_request_document ->> 'provider_binding_ref'
              IS DISTINCT FROM (
                 SELECT run.provider_binding_id::text
                   FROM public.market_research_searchrun AS run
                  WHERE run.id = NEW.search_run_id
              )
           OR NEW.execution_request_document ->> 'provider_capabilities_hash'
              IS DISTINCT FROM (
                 SELECT binding.capability_hash
                   FROM public.market_research_searchrun AS run
                   JOIN public.market_research_searchproviderbinding AS binding
                     ON binding.id = run.provider_binding_id
                  WHERE run.id = NEW.search_run_id
              ) THEN
            RAISE EXCEPTION 'SearchAttempt reservation canonical lineage mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_searchpagereceipt' THEN
        IF NEW.receipt_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.receipt_document)
           OR NEW.receipt_document ->> 'result_page_hash' IS DISTINCT FROM
              public.growth_canonical_sha256(NEW.result_page_document)
           OR NEW.receipt_document ->> 'search_run_id' IS DISTINCT FROM NEW.search_run_id::text
           OR NEW.receipt_document ->> 'search_attempt_id'
              IS DISTINCT FROM NEW.search_attempt_id::text
           OR (NEW.receipt_document ->> 'page_ordinal')::integer
              IS DISTINCT FROM NEW.page_ordinal
           OR (NEW.receipt_document ->> 'raw_hit_count')::integer
              IS DISTINCT FROM NEW.raw_hit_count
           OR (NEW.receipt_document ->> 'accepted_hit_count')::integer
              IS DISTINCT FROM NEW.accepted_hit_count
           OR (NEW.receipt_document ->> 'rejected_hit_count')::integer
              IS DISTINCT FROM NEW.rejected_hit_count
           OR NEW.receipt_document -> 'rejection_reason_counts'
              IS DISTINCT FROM NEW.rejection_reason_counts
           OR NEW.receipt_document ->> 'provider_response_hash'
              IS DISTINCT FROM NEW.provider_response_hash
           OR NEW.receipt_document ->> 'result_set_hash'
              IS DISTINCT FROM NEW.result_set_hash
           OR NEW.receipt_document ->> 'execution_request_hash'
              IS DISTINCT FROM NEW.execution_request_hash
           OR NEW.receipt_document ->> 'provider_receipt_payload_hash'
              IS DISTINCT FROM NEW.provider_receipt_payload_hash
           OR NEW.receipt_document ->> 'provider_receipt_hmac'
              IS DISTINCT FROM NEW.provider_receipt_hmac
           OR (NEW.receipt_document ->> 'provider_receipt_verified_at')::timestamptz
              IS DISTINCT FROM NEW.provider_receipt_verified_at
           OR NEW.receipt_document ->> 'response_receipt_key_id'
              IS DISTINCT FROM NEW.response_receipt_key_id
           OR NEW.receipt_document ->> 'response_receipt_key_version'
              IS DISTINCT FROM NEW.response_receipt_key_version
           OR NEW.result_page_document ->> 'result_set_hash'
              IS DISTINCT FROM NEW.result_set_hash
           OR NEW.result_page_document ->> 'provider_response_hash'
              IS DISTINCT FROM NEW.provider_response_hash
           OR NEW.result_page_document ->> 'provider_receipt_payload_hash'
              IS DISTINCT FROM NEW.provider_receipt_payload_hash
           OR NEW.result_page_document ->> 'provider_receipt_hmac'
              IS DISTINCT FROM NEW.provider_receipt_hmac
           OR NEW.provider_receipt_hmac !~ '^hmac-sha256:[a-f0-9]{64}$'
           OR NEW.result_set_hash IS DISTINCT FROM public.growth_canonical_sha256(
              jsonb_build_object(
                 'contract_version', NEW.result_page_document -> 'contract_version',
                 'query_id', NEW.result_page_document -> 'query_id',
                 'provider_id', NEW.result_page_document -> 'provider_id',
                 'execution_mode', NEW.result_page_document -> 'execution_mode',
                 'scenario_id', NEW.result_page_document -> 'scenario_id',
                 'observations', NEW.result_page_document -> 'observations',
                 'next_cursor', NEW.result_page_document -> 'next_cursor',
                 'raw_hit_count', NEW.result_page_document -> 'raw_hit_count',
                 'accepted_hit_count', NEW.result_page_document -> 'accepted_hit_count',
                 'rejected_hit_count', NEW.result_page_document -> 'rejected_hit_count',
                 'rejection_reason_counts',
                    NEW.result_page_document -> 'rejection_reason_counts',
                 'provider_response_hash',
                    NEW.result_page_document -> 'provider_response_hash'
              )
           )
           OR NEW.provider_receipt_payload_hash IS DISTINCT FROM
              public.growth_canonical_sha256(
                 NEW.result_page_document
                    - 'provider_receipt_payload_hash'
                    - 'provider_receipt_hmac'
              ) THEN
            RAISE EXCEPTION 'SearchPageReceipt canonical lineage mismatch'
                USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'market_research_liveshadowstrategydecision' THEN
        IF NEW.decision_input_hash IS DISTINCT FROM
           public.growth_canonical_sha256(NEW.decision_input_document)
           OR NEW.decision_hash IS DISTINCT FROM
              public.growth_canonical_sha256(NEW.decision_document)
           OR NEW.decision_document ->> 'decision_input_hash'
              IS DISTINCT FROM NEW.decision_input_hash
           OR NEW.decision_document ->> 'action' IS DISTINCT FROM NEW.action
           OR (NEW.decision_document ->> 'round_number')::integer
              IS DISTINCT FROM NEW.round_number
           OR NEW.decision_document ->> 'search_run_id'
              IS DISTINCT FROM NEW.search_run_id::text
           OR NEW.decision_document ->> 'study_id'
              IS DISTINCT FROM NEW.study_id::text
           OR NEW.decision_document -> 'reason_codes'
              IS DISTINCT FROM NEW.reason_codes THEN
            RAISE EXCEPTION 'LiveShadowStrategyDecision canonical lineage mismatch'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_search_attempt_production_v1()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    canonical_operation_key text;
    admission_ttl integer;
BEGIN
    IF NEW.operation_key IS NULL THEN
        RETURN NEW;
    END IF;
    canonical_operation_key := (CASE NEW.operation_kind
        WHEN 'ACCOUNT_DISCOVERY' THEN 'live-account-discovery:'
        ELSE 'live-search:' END)
        || NEW.search_run_id::text
        || ':page:' || NEW.page_ordinal::text
        || ':attempt:' || NEW.attempt_ordinal::text;
    SELECT admission.reservation_ttl_seconds
      INTO admission_ttl
      FROM public.market_research_searchprovideradmission AS admission
      JOIN public.market_research_searchrun AS run
        ON run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.provider_binding_id = admission.provider_binding_id
     WHERE admission.id = NEW.provider_admission_id
       AND admission.organization_id = NEW.organization_id
       AND admission.operation_scope = 'SEARCH_ONLY'
       AND admission.max_source_fetches = 0
       AND admission.issued_at <= NEW.reserved_at
       AND admission.expires_at > NEW.reserved_at;
    IF NOT FOUND
       OR NEW.operation_key <> canonical_operation_key
       OR NEW.reservation_key <> canonical_operation_key
       OR NEW.reservation_expires_at <= NEW.reserved_at
       OR NEW.reservation_expires_at > NEW.reserved_at + make_interval(secs => admission_ttl)
       OR (TG_OP = 'INSERT'
           AND abs(extract(epoch FROM (clock_timestamp() - NEW.reserved_at))) > 5) THEN
        RAISE EXCEPTION 'SearchAttempt production reservation is not canonical'
            USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.operation_key IS DISTINCT FROM OLD.operation_key
           OR NEW.provider_admission_id IS DISTINCT FROM OLD.provider_admission_id
           OR NEW.reservation_expires_at IS DISTINCT FROM OLD.reservation_expires_at THEN
            RAISE EXCEPTION 'SearchAttempt production lineage is immutable'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.ledger_completed_at IS DISTINCT FROM OLD.ledger_completed_at
           AND (
                OLD.ledger_completed_at IS NOT NULL
                OR NEW.ledger_completed_at IS NULL
                OR abs(extract(epoch FROM
                    (clock_timestamp() - NEW.ledger_completed_at))) > 5
           ) THEN
            RAISE EXCEPTION 'SearchAttempt ledger completion must use database time once'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
"""


def apply_operation_kind_canonical_hash(apps, schema_editor):
    """PostgreSQL-only: branch canonical guards on operation kind.

    0007 froze 'live-search-execution-v1' as the only accepted execution
    contract; 0010 froze the 'live-search:' operation-key grammar.  Both are
    branched on operation_kind so account-discovery attempts carry the
    sibling discovery contract and key.  Both triggers reject anything else
    (including cross-kind swaps).
    """

    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(EXACT_OPERATION_KIND_CANONICAL_HASH_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0014_exact_operation_kind_branch"),
    ]

    operations = [
        migrations.RunPython(
            apply_operation_kind_canonical_hash,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
