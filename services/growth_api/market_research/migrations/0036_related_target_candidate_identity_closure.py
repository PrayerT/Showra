from importlib import import_module

from django.db import migrations

RELATED_TARGET_IDENTITY_CLOSURE_SQL = r"""
    SELECT target_run.status
      INTO candidate_run_status
      FROM public.market_research_searchrun AS target_run
     WHERE target_run.id = NEW.search_run_id
       AND target_run.organization_id = NEW.organization_id;
    IF TG_OP = 'UPDATE' THEN
        IF OLD.resolved_identity_id IS NULL
           AND NEW.resolved_identity_id IS NOT NULL
           AND candidate_run_status = 'COMPLETED' THEN
            SELECT EXISTS (
                SELECT 1
                  FROM public.market_research_searchrun AS target_run
                  JOIN public.market_research_searchpagereceipt AS page
                    ON page.id = NEW.page_receipt_id
                   AND page.organization_id = NEW.organization_id
                   AND page.search_run_id = target_run.id
                  JOIN public.market_research_relatedtargetdiscoveryattempt AS discovery
                    ON discovery.target_search_run_id = target_run.id
                   AND discovery.target_candidate_observation_id = NEW.id
                   AND discovery.organization_id = NEW.organization_id
                   AND discovery.execution_mode = 'LIVE'
                   AND NOT discovery.simulation
                   AND discovery.status = 'SUCCEEDED'
                   AND discovery.completed_at IS NOT NULL
                   AND discovery.target_candidate_observation_hash = NEW.observation_hash
                   AND discovery.lineage_hash =
                       public.growth_canonical_sha256(discovery.lineage_document)
                   AND discovery.result_hash =
                       public.growth_canonical_sha256(discovery.result_document)
                   AND discovery.result_document ->> 'receipt_lineage_kind' =
                       'RELATED_TARGET_DISCOVERY'
                   AND discovery.result_document ->>
                       'target_candidate_observation_ref' = NEW.id::text
                   AND discovery.result_document ->>
                       'target_candidate_observation_hash' = NEW.observation_hash
                   AND NOT discovery.customer_side_effects
                   AND NOT discovery.customer_write_operations
                  JOIN public.market_research_cninfoissuerprofileattempt AS profile
                    ON profile.id = discovery.target_profile_attempt_id
                   AND profile.organization_id = NEW.organization_id
                   AND profile.execution_mode = 'LIVE'
                   AND NOT profile.simulation
                   AND profile.parent_search_attempt_id = page.search_attempt_id
                   AND profile.search_provider_binding_id = target_run.provider_binding_id
                   AND profile.canonical_candidate_ref = NEW.provider_candidate_ref
                   AND profile.status = 'SUCCEEDED'
                   AND profile.completed_at IS NOT NULL
                   AND profile.provider_receipt_verified
                   AND profile.result_hash = discovery.target_profile_result_hash
                   AND profile.result_hash =
                       public.growth_canonical_sha256(profile.result_document)
                   AND profile.result_document ->> 'profile_attempt_ref' =
                       profile.id::text
                   AND profile.result_document ->> 'parent_search_attempt_ref' =
                       profile.parent_search_attempt_id::text
                   AND profile.result_document ->> 'provider_binding_ref' =
                       profile.search_provider_binding_id::text
                   AND profile.result_document ->> 'canonical_candidate_ref' =
                       NEW.provider_candidate_ref
                   AND profile.result_document ->> 'request_hash' = profile.request_hash
                   AND profile.result_document ->> 'allowlisted_profile_hash' =
                       discovery.target_profile_allowlist_hash
                   AND profile.result_document ->> 'allowlisted_profile_hash' =
                       public.growth_canonical_sha256(jsonb_build_object(
                           'schema_version',
                               'showra.cninfo-issuer-profile-allowlist.v1',
                           'legal_name', profile.result_document -> 'legal_name',
                           'security_short_name',
                               profile.result_document -> 'security_short_name',
                           'security_code', profile.result_document -> 'security_code',
                           'market', profile.result_document -> 'market',
                           'geographic_region',
                               profile.result_document -> 'geographic_region',
                           'official_domain_hint',
                               profile.result_document -> 'official_domain_hint',
                           'business_classification',
                               profile.result_document -> 'business_classification'
                       ))
                   AND profile.result_document ->> 'legal_name' = discovery.legal_name
                   AND profile.result_document ->> 'geographic_region' =
                       discovery.geographic_region
                   AND profile.result_document ->> 'official_domain_hint'
                       IS NOT DISTINCT FROM NULLIF(discovery.official_domain_hint, '')
                  JOIN public.market_research_jiangsuofficialregistryattempt AS registry
                    ON registry.candidate_observation_id = NEW.id
                   AND registry.issuer_profile_attempt_id = profile.id
                   AND registry.organization_id = NEW.organization_id
                   AND registry.execution_mode = 'LIVE'
                   AND NOT registry.simulation
                   AND registry.status = 'SUCCEEDED'
                   AND registry.completed_at IS NOT NULL
                   AND registry.provider_receipt_verified
                   AND registry.result_hash =
                       public.growth_canonical_sha256(registry.result_document)
                   AND registry.request_document ->> 'registry_attempt_ref' =
                       registry.id::text
                   AND registry.request_document ->> 'provider_binding_ref' =
                       registry.authority_ref
                   AND registry.request_document ->> 'legal_name' = registry.legal_name
                   AND registry.request_document ->> 'registration_identifier' =
                       registry.registration_identifier
                   AND registry.request_document ->> 'jurisdiction' =
                       registry.jurisdiction
                   AND registry.result_document ->> 'registry_attempt_ref' =
                       registry.id::text
                   AND registry.result_document ->> 'provider_binding_ref' =
                       registry.authority_ref
                   AND registry.result_document ->> 'request_hash' =
                       registry.request_hash
                   AND registry.result_document ->> 'legal_name' =
                       registry.legal_name
                   AND registry.result_document ->> 'registration_identifier' =
                       registry.registration_identifier
                   AND registry.result_document ->> 'jurisdiction' =
                       registry.jurisdiction
                   AND registry.result_document ->> 'evidence_level' =
                       'OFFICIAL_REGISTRY_RECORD'
                   AND registry.registry_document_hash =
                       registry.result_document ->> 'registry_document_hash'
                   AND registry.registry_document_hash =
                       public.growth_canonical_sha256(jsonb_build_object(
                           'schema_version',
                               'showra.jiangsu-official-registry-allowlist.v1',
                           'legal_name', registry.result_document -> 'legal_name',
                           'registration_identifier',
                               registry.result_document -> 'registration_identifier',
                           'jurisdiction', registry.result_document -> 'jurisdiction',
                           'operating_status',
                               registry.result_document -> 'operating_status',
                           'registry_status_label',
                               registry.result_document -> 'registry_status_label',
                           'registered_on', registry.result_document -> 'registered_on'
                       ))
                   AND registry.provider_receipt_payload_hash =
                       registry.result_document ->> 'provider_receipt_payload_hash'
                   AND registry.network_started_at <=
                       (registry.result_document ->> 'captured_at')::timestamptz
                   AND (registry.result_document ->> 'captured_at')::timestamptz <=
                       registry.completed_at
                   AND NOT registry.customer_side_effects
                   AND NOT registry.customer_write_operations
                  JOIN public.market_research_sourceevidencesnapshot AS snapshot
                    ON snapshot.official_registry_attempt_id = registry.id
                   AND snapshot.candidate_observation_id = NEW.id
                   AND snapshot.organization_id = NEW.organization_id
                   AND snapshot.execution_mode = 'LIVE'
                   AND NOT snapshot.simulation
                   AND snapshot.source_fetch_attempt_id IS NULL
                   AND snapshot.receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'
                   AND snapshot.evidence_level = 'OFFICIAL_REGISTRY_RECORD'
                   AND snapshot.fetch_receipt_verified
                   AND NOT snapshot.personal_data_present
                   AND snapshot.source_content_hash = registry.registry_document_hash
                   AND snapshot.source_document_hash = registry.registry_document_hash
                   AND snapshot.sanitized_content_hash = registry.registry_document_hash
                   AND snapshot.source_ref_document_hash = registry.request_hash
                   AND snapshot.captured_at =
                       (registry.result_document ->> 'captured_at')::timestamptz
                   AND snapshot.snapshot_document ->>
                       'official_registry_attempt_ref' = registry.id::text
                   AND snapshot.snapshot_document ->>
                       'official_registry_result_hash' = registry.result_hash
                   AND snapshot.snapshot_document ->>
                       'official_registry_document_hash' =
                       registry.registry_document_hash
                   AND snapshot.snapshot_hash =
                       public.growth_canonical_sha256(snapshot.snapshot_document)
                  JOIN public.market_research_legalentityidentity AS entity
                    ON entity.id = NEW.resolved_identity_id
                   AND entity.organization_id = NEW.organization_id
                   AND entity.execution_mode = 'LIVE'
                   AND NOT entity.simulation
                   AND entity.correlation_id = NEW.correlation_id
                   AND entity.verification_evidence_id = snapshot.id
                   AND entity.legal_name = registry.result_document ->> 'legal_name'
                   AND entity.registration_identifier =
                       registry.result_document ->> 'registration_identifier'
                   AND entity.jurisdiction = registry.result_document ->> 'jurisdiction'
                   AND entity.operating_status =
                       registry.result_document ->> 'operating_status'
                   AND entity.legal_name = discovery.legal_name
                   AND entity.jurisdiction = discovery.geographic_region
                   AND entity.official_domain IS NOT DISTINCT FROM
                       NULLIF(discovery.official_domain_hint, '')
                   AND entity.normalized_legal_name = registry.legal_name
                   AND entity.verified_at >=
                       (registry.result_document ->> 'captured_at')::timestamptz
                   AND entity.verified_at >=
                       (profile.result_document ->> 'captured_at')::timestamptz
                   AND entity.identity_hash = public.growth_canonical_sha256(
                       jsonb_build_object(
                           'jurisdiction', entity.jurisdiction,
                           'legal_name', entity.legal_name,
                           'normalized_legal_name', entity.normalized_legal_name,
                           'official_domain', entity.official_domain,
                           'operating_status', entity.operating_status,
                           'registration_identifier',
                               entity.registration_identifier,
                           'verification_evidence_id', snapshot.id::text,
                           'verified_at', entity.verified_at
                       )
                   )
                 WHERE target_run.id = NEW.search_run_id
                   AND target_run.organization_id = NEW.organization_id
                   AND target_run.execution_mode = 'LIVE'
                   AND NOT target_run.simulation
                   AND target_run.status = 'COMPLETED'
                   AND target_run.query_contract_version =
                       'live-related-target-search-query-v1'
                   AND discovery.study_id = target_run.study_id
                   AND discovery.target_round_number = target_run.round_number
                   AND NEW.legal_name_hint = discovery.legal_name
                   AND NEW.jurisdiction_hint = discovery.geographic_region
                   AND NEW.registration_identifier_hint = ''
                   AND NEW.official_domain_hint = ''
                   AND NEW.observation_hash =
                       public.growth_canonical_sha256(NEW.observation_document)
                   AND ROW(
                       OLD.id, OLD.organization_id, OLD.execution_mode,
                       OLD.simulation, OLD.correlation_id, OLD.created_at,
                       OLD.search_run_id, OLD.page_receipt_id,
                       OLD.provider_candidate_ref, OLD.source_id,
                       OLD.legal_name_hint, OLD.jurisdiction_hint,
                       OLD.registration_identifier_hint,
                       OLD.official_domain_hint, OLD.notice_identifier,
                       OLD.notice_title, OLD.buyer_signal_type_hint,
                       OLD.published_at, OLD.expires_at,
                       OLD.sanitized_snippet, OLD.captured_at,
                       OLD.observation_document, OLD.observation_hash,
                       OLD.source_ref_documents, OLD.source_ref_set_hash
                   ) IS NOT DISTINCT FROM ROW(
                       NEW.id, NEW.organization_id, NEW.execution_mode,
                       NEW.simulation, NEW.correlation_id, NEW.created_at,
                       NEW.search_run_id, NEW.page_receipt_id,
                       NEW.provider_candidate_ref, NEW.source_id,
                       NEW.legal_name_hint, NEW.jurisdiction_hint,
                       NEW.registration_identifier_hint,
                       NEW.official_domain_hint, NEW.notice_identifier,
                       NEW.notice_title, NEW.buyer_signal_type_hint,
                       NEW.published_at, NEW.expires_at,
                       NEW.sanitized_snippet, NEW.captured_at,
                       NEW.observation_document, NEW.observation_hash,
                       NEW.source_ref_documents, NEW.source_ref_set_hash
                   )
            ) INTO related_target_identity_resolution;
            IF NOT related_target_identity_resolution THEN
                RAISE EXCEPTION
                    'Completed related-target Candidate identity closure is invalid'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
    END IF;
"""


def _candidate_scope_sql_with_related_target_identity_closure() -> str:
    legacy = import_module(
        "market_research.migrations.0017_page_scope_operation_kind_branch"
    ).CANDIDATE_SCOPE_OPERATION_KIND_BRANCH_SQL
    begin_anchor = "AS $$\nBEGIN\n    PERFORM 1"
    status_anchor = "       AND run.status = 'RUNNING'"
    if legacy.count(begin_anchor) != 1 or legacy.count(status_anchor) != 1:
        raise RuntimeError("candidate scope function shape drifted before target closure")
    sql = legacy.replace(
        begin_anchor,
        "AS $$\nDECLARE\n"
        "    candidate_run_status text;\n"
        "    related_target_identity_resolution boolean := false;\n"
        "BEGIN\n" + RELATED_TARGET_IDENTITY_CLOSURE_SQL + "    PERFORM 1",
        1,
    ).replace(
        status_anchor,
        "       AND (run.status = 'RUNNING' OR related_target_identity_resolution)",
        1,
    )
    required_fragments = (
        "related_target_identity_resolution boolean := false",
        "market_research_relatedtargetdiscoveryattempt",
        "market_research_jiangsuofficialregistryattempt",
        "receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'",
        "OLD.resolved_identity_id IS NULL",
        "NEW.resolved_identity_id IS NOT NULL",
        "target_run.status = 'COMPLETED'",
        "target_run.query_contract_version =",
        "live-related-target-search-query-v1",
    )
    if any(fragment not in sql for fragment in required_fragments):
        raise RuntimeError("candidate target-identity closure is incomplete")
    return sql


CANDIDATE_SCOPE_RELATED_TARGET_IDENTITY_SQL = (
    _candidate_scope_sql_with_related_target_identity_closure()
)


def install_related_target_candidate_identity_closure(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(CANDIDATE_SCOPE_RELATED_TARGET_IDENTITY_SQL.replace("%", "%%"))


def reverse_fail_closed(apps, schema_editor) -> None:
    if schema_editor.connection.vendor == "postgresql":
        raise RuntimeError(
            "related-target Candidate identity closure cannot be removed automatically"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0035_page_receipt_monotonic_clock_authority"),
    ]

    operations = [
        migrations.RunPython(
            install_related_target_candidate_identity_closure,
            reverse_code=reverse_fail_closed,
        ),
    ]
