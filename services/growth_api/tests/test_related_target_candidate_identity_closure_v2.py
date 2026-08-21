from importlib import import_module

MIGRATION = import_module(
    "market_research.migrations.0059_related_target_candidate_identity_closure_v2"
)


def _normalized(sql: str) -> str:
    return " ".join(sql.split())


def test_candidate_scope_v2_keeps_related_target_identity_closure() -> None:
    sql = _normalized(MIGRATION.CANDIDATE_SCOPE_V2_RELATED_TARGET_IDENTITY_SQL)

    for fragment in (
        "related_target_identity_resolution boolean := false",
        "OLD.resolved_identity_id IS NULL",
        "NEW.resolved_identity_id IS NOT NULL",
        "candidate_run_status = 'COMPLETED'",
        "market_research_relatedtargetdiscoveryattempt",
        "market_research_cninfoissuerprofileattempt",
        "market_research_jiangsuofficialregistryattempt",
        "market_research_sourceevidencesnapshot",
        "market_research_legalentityidentity",
        "discovery.lineage_hash = public.growth_canonical_sha256",
        "snapshot.receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'",
        "target_run.query_contract_version = 'live-related-target-search-query-v1'",
        "(run.status = 'RUNNING' OR related_target_identity_resolution)",
    ):
        assert fragment in sql


def test_candidate_scope_v2_preserves_v2_branching() -> None:
    sql = MIGRATION.CANDIDATE_SCOPE_V2_RELATED_TARGET_IDENTITY_SQL

    assert "PUBLIC_CORPORATE" in sql
    assert "live-account-discovery-contract-v2" in sql


def test_candidate_scope_v2_migration_depends_on_page_clock_fix() -> None:
    assert ("market_research", "0058_page_receipt_monotonic_clock_authority_v2") in (
        MIGRATION.Migration.dependencies
    )
