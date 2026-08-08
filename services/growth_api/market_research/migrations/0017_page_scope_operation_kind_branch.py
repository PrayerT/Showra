from django.db import migrations

# 0007 froze the search page contract into growth_enforce_market_research_page_scope:
# it accepts exactly 'live-search-contract-v1' and the buyer-evidence
# observation vocabulary.  Account-discovery pages (0014) carry the sibling
# 'live-account-discovery-contract-v1' contract with the same 23-key page
# shape and the same 14-key observation shape, but a distinct notice title
# and a permanently UNKNOWN buyer signal.  Branch the frozen scope guard on
# the attempt operation kind so discovery pages cannot smuggle a non-UNKNOWN
# signal and search pages cannot regress to the discovery contract.
PAGE_SCOPE_OPERATION_KIND_BRANCH_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_page_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    run_page_count integer;
    run_initial_cursor text;
    run_output_cursor text;
    run_source_id text;
    run_authorization_basis text;
    run_access_method text;
    run_terms_content_hash text;
    run_provider_binding_id text;
    attempt_request_nonce text;
    attempt_execution_request_hash text;
    attempt_operation_kind text;
    binding_capability_hash text;
    binding_receipt_key_id text;
    binding_receipt_key_version text;
BEGIN
    SELECT run.page_count, run.initial_cursor, run.output_cursor, run.source_id,
           run.authorization_basis, run.access_method,
           binding.source_policy_document ->> 'terms_content_hash',
           run.provider_binding_id::text, attempt.request_nonce,
           attempt.execution_request_hash, attempt.operation_kind,
           binding.capability_hash,
           binding.response_receipt_key_id, binding.response_receipt_key_version
      INTO run_page_count, run_initial_cursor, run_output_cursor, run_source_id,
           run_authorization_basis, run_access_method, run_terms_content_hash,
           run_provider_binding_id, attempt_request_nonce,
           attempt_execution_request_hash, attempt_operation_kind,
           binding_capability_hash,
           binding_receipt_key_id, binding_receipt_key_version
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_liveshadowstudy AS study
        ON study.id = run.study_id
       AND study.organization_id = NEW.organization_id
       AND study.admitted_at <= NEW.provider_receipt_verified_at
       AND NEW.provider_receipt_verified_at < study.expires_at
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = study.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = 'LIVE'
       AND mandate.status = 'ACTIVE'
       AND mandate.version = study.mandate_version
      JOIN public.team_runtime_teamruntimebinding AS runtime_binding
        ON runtime_binding.id = study.runtime_binding_id
       AND runtime_binding.organization_id = NEW.organization_id
       AND runtime_binding.execution_mode = 'LIVE'
       AND NOT runtime_binding.simulation
       AND runtime_binding.execution_profile = 'LIVE_SHADOW'
       AND runtime_binding.desired_state = 'RUNNING'
       AND runtime_binding.observed_state = 'RUNNING'
       AND runtime_binding.activation_epoch = study.runtime_activation_epoch
       AND runtime_binding.generation = study.runtime_generation
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = run.provider_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.admitted_at <= NEW.provider_receipt_verified_at
       AND (binding.expires_at IS NULL
            OR NEW.provider_receipt_verified_at < binding.expires_at)
       AND (binding.source_policy_expires_at IS NULL
            OR NEW.provider_receipt_verified_at < binding.source_policy_expires_at)
      JOIN public.market_research_searchattempt AS attempt
        ON attempt.id = NEW.search_attempt_id
       AND attempt.search_run_id = run.id
       AND attempt.organization_id = NEW.organization_id
       AND attempt.execution_mode = 'LIVE'
       AND NOT attempt.simulation
       AND attempt.status = 'SUCCEEDED'
       AND attempt.page_ordinal = NEW.page_ordinal
       AND attempt.execution_request_hash = NEW.execution_request_hash
       AND attempt.network_started_at <= NEW.captured_at
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND run.status = 'RUNNING'
       AND run.query_hash = NEW.query_hash
       AND run.provider_id = NEW.provider_id
       AND run.provider_version = NEW.provider_version
       AND run.source_policy_hash = NEW.source_policy_hash
     FOR UPDATE OF run;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchPageReceipt requires its unique successful attempt'
            USING ERRCODE = '23503';
    END IF;
    IF jsonb_typeof(NEW.result_page_document) <> 'object'
       OR public.growth_jsonb_object_length(NEW.result_page_document) <> 23
       OR NOT NEW.result_page_document ?& ARRAY[
         'contract_version', 'query_id', 'provider_id', 'search_attempt_ref',
         'provider_binding_ref', 'request_nonce', 'provider_capabilities_hash',
         'query_hash', 'captured_at', 'response_receipt_key_id',
         'response_receipt_key_version', 'execution_mode', 'scenario_id',
         'observations', 'next_cursor', 'raw_hit_count', 'accepted_hit_count',
         'rejected_hit_count', 'rejection_reason_counts', 'provider_response_hash',
         'result_set_hash', 'provider_receipt_payload_hash', 'provider_receipt_hmac'
       ]
       OR NEW.result_page_document ->> 'contract_version'
          IS DISTINCT FROM (
             CASE WHEN attempt_operation_kind = 'ACCOUNT_DISCOVERY'
                  THEN 'live-account-discovery-contract-v1'
                  ELSE 'live-search-contract-v1' END
          )
       OR NEW.result_page_document ->> 'query_id' IS DISTINCT FROM (
          SELECT query_document ->> 'query_id'
            FROM public.market_research_searchrun WHERE id = NEW.search_run_id
       )
       OR NEW.result_page_document ->> 'provider_id' IS DISTINCT FROM NEW.provider_id
       OR NEW.result_page_document ->> 'search_attempt_ref'
          IS DISTINCT FROM NEW.search_attempt_id::text
       OR NEW.result_page_document ->> 'provider_binding_ref'
          IS DISTINCT FROM run_provider_binding_id
       OR NEW.result_page_document ->> 'request_nonce'
          IS DISTINCT FROM attempt_request_nonce
       OR NEW.result_page_document ->> 'provider_capabilities_hash'
          IS DISTINCT FROM binding_capability_hash
       OR NEW.result_page_document ->> 'query_hash' IS DISTINCT FROM NEW.query_hash
       OR (NEW.result_page_document ->> 'captured_at')::timestamptz
          IS DISTINCT FROM NEW.captured_at
       OR NEW.result_page_document ->> 'response_receipt_key_id'
          IS DISTINCT FROM binding_receipt_key_id
       OR NEW.result_page_document ->> 'response_receipt_key_version'
          IS DISTINCT FROM binding_receipt_key_version
       OR NEW.response_receipt_key_id IS DISTINCT FROM binding_receipt_key_id
       OR NEW.response_receipt_key_version IS DISTINCT FROM binding_receipt_key_version
       OR NEW.execution_request_hash IS DISTINCT FROM attempt_execution_request_hash
       OR NEW.provider_receipt_verified_at < NEW.captured_at
       OR NEW.provider_receipt_verified_at < statement_timestamp() - interval '5 minutes'
       OR NEW.provider_receipt_verified_at > clock_timestamp()
       OR NEW.result_page_document ->> 'execution_mode' IS DISTINCT FROM 'LIVE'
       OR NEW.result_page_document -> 'scenario_id' IS DISTINCT FROM 'null'::jsonb
       OR NEW.result_page_document ->> 'next_cursor' IS DISTINCT FROM NEW.next_cursor
       OR jsonb_typeof(NEW.result_page_document -> 'observations') <> 'array'
       OR jsonb_typeof(NEW.result_page_document -> 'rejection_reason_counts') <> 'array'
       OR (NEW.result_page_document ->> 'raw_hit_count')::integer
          IS DISTINCT FROM NEW.raw_hit_count
       OR (NEW.result_page_document ->> 'accepted_hit_count')::integer
          IS DISTINCT FROM NEW.accepted_hit_count
       OR (NEW.result_page_document ->> 'rejected_hit_count')::integer
          IS DISTINCT FROM NEW.rejected_hit_count
       OR jsonb_array_length(NEW.result_page_document -> 'observations')
          <> NEW.accepted_hit_count
       OR EXISTS (
          SELECT 1
            FROM jsonb_array_elements(
                NEW.result_page_document -> 'observations'
            ) AS observation
           WHERE jsonb_typeof(observation) <> 'object'
              OR public.growth_jsonb_object_length(observation) <> 14
              OR NOT observation ?& ARRAY[
                  'candidate_ref', 'source_id', 'legal_name_hint',
                  'jurisdiction_hint', 'registration_identifier_hint',
                  'official_domain_hint', 'notice_identifier', 'notice_title',
                  'buyer_signal_type_hint', 'published_at', 'expires_at',
                  'sanitized_snippet', 'source_refs', 'simulation'
              ]
              OR observation ->> 'source_id' IS DISTINCT FROM run_source_id
              OR observation ->> 'candidate_ref'
                 !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
              OR observation ->> 'source_id'
                 !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
              OR observation ->> 'notice_identifier'
                 !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
              OR COALESCE(observation ->> 'jurisdiction_hint', 'CN')
                 !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
              OR COALESCE(observation ->> 'registration_identifier_hint', 'NONE')
                 !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
              OR observation -> 'official_domain_hint' IS DISTINCT FROM 'null'::jsonb
              OR (
                  observation ->> 'registration_identifier_hint' IS NOT NULL
                  AND NOT public.growth_is_valid_cn_uscc(
                      observation ->> 'registration_identifier_hint'
                  )
              )
              OR (
                  observation ->> 'legal_name_hint' IS NOT NULL
                  AND observation ->> 'legal_name_hint' !~
                      '(股份有限公司|有限责任公司|集团有限公司|专业合作社|有限合伙企业|普通合伙企业|有限公司|集团公司|分公司|总公司|合作社|联合社|研究院|研究所|事务所|总厂|工厂|公司|集团|企业|厂)$'
                  AND observation ->> 'legal_name_hint' !~*
                      '[,[:space:]]+(co\.?[,]?[[:space:]]*(ltd\.?|limited)|pty\.?[[:space:]]+(ltd\.?|limited)|pte\.?[[:space:]]+(ltd\.?|limited)|gmbh([[:space:]]*&[[:space:]]*co\.?[[:space:]]*kg)?|s\.?[[:space:]]*p\.?[[:space:]]*a\.?|s\.?[[:space:]]*r\.?[[:space:]]*l\.?|sp\.?[[:space:]]*z[[:space:]]*o\.?[[:space:]]*o\.?|corporation|corp\.?|incorporated|inc\.?|limited|ltd\.?|l\.?[[:space:]]*l\.?[[:space:]]*c\.?|l\.?[[:space:]]*l\.?[[:space:]]*p\.?|p\.?[[:space:]]*l\.?[[:space:]]*c\.?|kgaa|kg|s\.?[[:space:]]*a\.?[[:space:]]*s\.?|s\.?[[:space:]]*a\.?|b\.?[[:space:]]*v\.?|n\.?[[:space:]]*v\.?|a[[:space:]]*/[[:space:]]*s|ag|se|oy|ab|as)$'
              )
              OR (
                  observation ->> 'legal_name_hint' IS NULL
                  AND observation ->> 'registration_identifier_hint' IS NULL
              )
              OR observation ->> 'notice_title' IS DISTINCT FROM (
                  CASE WHEN attempt_operation_kind = 'ACCOUNT_DISCOVERY'
                       THEN 'Public corporate identity metadata'
                       ELSE 'Public corporate procurement metadata' END
              )
              OR observation -> 'sanitized_snippet' IS DISTINCT FROM 'null'::jsonb
              OR observation -> 'simulation' IS DISTINCT FROM 'false'::jsonb
              OR (
                  attempt_operation_kind = 'ACCOUNT_DISCOVERY'
                  AND observation ->> 'buyer_signal_type_hint'
                      IS DISTINCT FROM 'UNKNOWN'
              )
              OR concat_ws(' ', observation ->> 'legal_name_hint',
                                 observation ->> 'official_domain_hint',
                                 observation ->> 'registration_identifier_hint',
                                 observation ->> 'candidate_ref',
                                 observation ->> 'notice_identifier')
                 ~* '([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$))'
              OR concat_ws(' ', observation ->> 'legal_name_hint',
                                 observation ->> 'official_domain_hint')
                 ~* '(项目负责人|项目经理|监督人|法定代表人|授权代表|委托代理人|代理联系人)'
              OR concat_ws(' ', observation ->> 'legal_name_hint',
                                 observation ->> 'official_domain_hint')
                 ~* '(project[[:space:]]+manager|legal[[:space:]]+representative)'
              OR jsonb_typeof(observation -> 'source_refs') <> 'array'
              OR jsonb_array_length(observation -> 'source_refs') < 1
              OR jsonb_array_length(observation -> 'source_refs') > 8
              OR EXISTS (
                  SELECT 1
                    FROM jsonb_array_elements(observation -> 'source_refs') AS ref
                   WHERE jsonb_typeof(ref) <> 'object'
                      OR public.growth_jsonb_object_length(ref) <> 13
                      OR NOT ref ?& ARRAY[
                          'source_ref', 'source_id', 'document_id', 'source_uri',
                          'source_locator_receipt', 'authorization_basis',
                          'access_method', 'terms_content_hash', 'published_at',
                          'expires_at', 'captured_at', 'evidence_level',
                          'search_metadata_hash'
                      ]
                      OR ref ->> 'source_id' IS DISTINCT FROM run_source_id
                      OR ref ->> 'authorization_basis'
                         IS DISTINCT FROM run_authorization_basis
                      OR ref ->> 'access_method' IS DISTINCT FROM run_access_method
                      OR ref ->> 'terms_content_hash'
                         IS DISTINCT FROM run_terms_content_hash
                      OR ref ->> 'evidence_level'
                         IS DISTINCT FROM 'SEARCH_METADATA_HINT'
                      OR ref ->> 'source_ref'
                         !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
                      OR ref ->> 'document_id'
                         !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$'
                      OR ref ->> 'source_locator_receipt'
                         !~ '^hmac-sha256:[a-f0-9]{64}$'
                      OR ref ->> 'source_uri'
                         !~ '^https://(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?::[0-9]{1,5})?/?$'
                      OR ref ->> 'source_uri' ~ '[@?#]'
              )
       ) THEN
        RAISE EXCEPTION 'SearchPageReceipt frozen ResultPage V1 schema or scope invalid'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.page_ordinal <> run_page_count + 1
       OR NEW.request_cursor IS DISTINCT FROM (
          CASE WHEN NEW.page_ordinal = 1 THEN run_initial_cursor ELSE run_output_cursor END
       )
       OR NEW.candidate_count <> NEW.accepted_hit_count
       OR NEW.raw_hit_count <> NEW.accepted_hit_count + NEW.rejected_hit_count
       OR COALESCE((
           SELECT sum((item ->> 'count')::integer)
             FROM jsonb_array_elements(NEW.rejection_reason_counts) AS item
       ), 0) <> NEW.rejected_hit_count THEN
        RAISE EXCEPTION 'SearchPageReceipt cursor or hit/rejection counts invalid'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
"""

# The candidate-scope guard from 0007 hard-codes the buyer-evidence notice
# title.  Branch it on the page attempt operation kind the same way.
CANDIDATE_SCOPE_OPERATION_KIND_BRANCH_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_candidate_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.market_research_searchrun AS run
      JOIN public.market_research_searchproviderbinding AS binding
        ON binding.id = run.provider_binding_id
       AND binding.organization_id = NEW.organization_id
      JOIN public.market_research_searchpagereceipt AS page
        ON page.id = NEW.page_receipt_id
       AND page.search_run_id = run.id
       AND page.organization_id = NEW.organization_id
       AND page.execution_mode = 'LIVE'
       AND NOT page.simulation
      JOIN public.market_research_searchattempt AS attempt
        ON attempt.id = page.search_attempt_id
     WHERE run.id = NEW.search_run_id
       AND run.organization_id = NEW.organization_id
       AND run.execution_mode = 'LIVE'
       AND NOT run.simulation
       AND run.status = 'RUNNING'
       AND NEW.source_id = run.source_id
       AND NEW.provider_candidate_ref = NEW.observation_document ->> 'candidate_ref'
       AND NEW.source_id = NEW.observation_document ->> 'source_id'
       AND NEW.notice_identifier = NEW.observation_document ->> 'notice_identifier'
       AND NEW.notice_title = NEW.observation_document ->> 'notice_title'
       AND NEW.notice_title = (
           CASE WHEN attempt.operation_kind = 'ACCOUNT_DISCOVERY'
                THEN 'Public corporate identity metadata'
                ELSE 'Public corporate procurement metadata' END
       )
       AND NEW.legal_name_hint = COALESCE(
           NEW.observation_document ->> 'legal_name_hint', ''
       )
       AND NEW.jurisdiction_hint = COALESCE(
           NEW.observation_document ->> 'jurisdiction_hint', ''
       )
       AND NEW.registration_identifier_hint = COALESCE(
           NEW.observation_document ->> 'registration_identifier_hint', ''
       )
       AND NEW.official_domain_hint = ''
       AND NEW.observation_document -> 'official_domain_hint' = 'null'::jsonb
       AND NEW.buyer_signal_type_hint =
           NEW.observation_document ->> 'buyer_signal_type_hint'
       AND NEW.published_at IS NOT DISTINCT FROM
           (NEW.observation_document ->> 'published_at')::timestamptz
       AND NEW.expires_at IS NOT DISTINCT FROM
           (NEW.observation_document ->> 'expires_at')::timestamptz
       AND NEW.captured_at = page.captured_at
       AND NEW.observation_document -> 'sanitized_snippet' = 'null'::jsonb
       AND NEW.sanitized_snippet = ''
       AND NEW.observation_document -> 'simulation' = 'false'::jsonb
       AND NEW.source_ref_documents = NEW.observation_document -> 'source_refs'
       AND jsonb_typeof(NEW.source_ref_documents) = 'array'
       AND jsonb_array_length(NEW.source_ref_documents) > 0
       AND EXISTS (
           SELECT 1
             FROM jsonb_array_elements(
                 page.result_page_document -> 'observations'
             ) AS accepted
            WHERE accepted = NEW.observation_document
              AND accepted ->> 'candidate_ref' = NEW.provider_candidate_ref
       )
       AND NOT EXISTS (
            SELECT 1
              FROM jsonb_array_elements(NEW.source_ref_documents) AS ref
             WHERE ref ->> 'source_id' IS DISTINCT FROM NEW.source_id
                OR ref ->> 'evidence_level' IS DISTINCT FROM 'SEARCH_METADATA_HINT'
                OR ref ->> 'authorization_basis'
                   IS DISTINCT FROM run.authorization_basis
                OR ref ->> 'access_method' IS DISTINCT FROM run.access_method
                OR ref ->> 'terms_content_hash'
                   IS DISTINCT FROM binding.source_policy_document ->> 'terms_content_hash'
                OR ref ->> 'source_ref' IS NULL
                OR ref ->> 'document_id' IS NULL
                OR ref ->> 'source_uri' IS NULL
                OR ref ->> 'search_metadata_hash' IS NULL
                OR (ref ->> 'captured_at')::timestamptz IS DISTINCT FROM page.captured_at
       );
    IF NOT FOUND THEN
        RAISE EXCEPTION 'SearchCandidateObservation is not an exact accepted ResultPage item'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.resolved_identity_id IS NOT NULL THEN
        PERFORM 1 FROM public.market_research_legalentityidentity AS entity
         WHERE entity.id = NEW.resolved_identity_id
           AND entity.organization_id = NEW.organization_id
           AND entity.execution_mode = 'LIVE'
           AND NOT entity.simulation;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Candidate resolved identity scope mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF ROW(
            OLD.search_run_id, OLD.page_receipt_id, OLD.provider_candidate_ref,
            OLD.source_id, OLD.legal_name_hint, OLD.jurisdiction_hint,
            OLD.registration_identifier_hint, OLD.official_domain_hint,
            OLD.notice_identifier, OLD.notice_title, OLD.buyer_signal_type_hint,
            OLD.published_at, OLD.expires_at, OLD.sanitized_snippet,
            OLD.captured_at, OLD.observation_document, OLD.observation_hash,
            OLD.source_ref_documents, OLD.source_ref_set_hash
        ) IS DISTINCT FROM ROW(
            NEW.search_run_id, NEW.page_receipt_id, NEW.provider_candidate_ref,
            NEW.source_id, NEW.legal_name_hint, NEW.jurisdiction_hint,
            NEW.registration_identifier_hint, NEW.official_domain_hint,
            NEW.notice_identifier, NEW.notice_title, NEW.buyer_signal_type_hint,
            NEW.published_at, NEW.expires_at, NEW.sanitized_snippet,
            NEW.captured_at, NEW.observation_document, NEW.observation_hash,
            NEW.source_ref_documents, NEW.source_ref_set_hash
        ) THEN
            RAISE EXCEPTION 'SearchCandidateObservation source fields are immutable'
                USING ERRCODE = '23514';
        END IF;
        IF OLD.resolved_identity_id IS NOT NULL
           AND OLD.resolved_identity_id IS DISTINCT FROM NEW.resolved_identity_id THEN
            RAISE EXCEPTION 'Candidate identity resolution is write-once'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
"""


def apply_page_scope_operation_kind_branch(apps, schema_editor):
    """Branch the frozen page-scope guard on the attempt operation kind.

    The account-discovery contract (0014) shares the 23-key page shape and
    the 14-key observation shape with the buyer-evidence contract, so the
    guards branch only where the vocabularies differ: the contract version,
    the notice title, and the permanently-UNKNOWN discovery buyer signal.
    """

    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(PAGE_SCOPE_OPERATION_KIND_BRANCH_SQL)
        cursor.execute(CANDIDATE_SCOPE_OPERATION_KIND_BRANCH_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0016_network_dispatch_authority_freshness_fix"),
    ]

    operations = [
        migrations.RunPython(
            apply_page_scope_operation_kind_branch,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
