"""B2B 目录 canonical account-discovery 账本执行器（世界工厂网/中国制造网公开页）。

把 B2bDirectoryDiscoveryProvider（PUBLIC_WEB 公开页 + 浏览器渲染）接到 canonical 账本链
（Study → SearchRun → SearchAttempt → commit_account_discovery_receipt →
SearchCandidateObservation），产出永久 UNVERIFIED 的候选。类比 doubao_production_pilot。
只读、零发送、候选一律 UNVERIFIED。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import connection

from market_research.b2b_directory_discovery import (
    B2B_DIRECTORY_DISCOVERY_TERMS_URI,
    B2bDirectoryDiscoveryProvider,
)
from market_research.b2b_directory_search_parse import B2bSearchCandidate
from market_research.models import (
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchProviderBinding,
    SearchRun,
)
from market_research.selectors import list_live_shadow_studies
from market_research.services import (
    begin_search_attempt_network,
    commit_account_discovery_receipt,
    create_search_provider_binding,
    finalize_production_search_round,
    load_frozen_account_discovery_execution_request,
    reserve_account_discovery_attempt_v2,
    start_account_discovery_search_run_v2,
)
from providers.contracts import ExecutionMode, canonical_sha256
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.registry import ProviderRegistry, RegistryPurpose

# 公开网页 egress 白名单（世界工厂网/中国制造网）；registry 构造必须携带其内容哈希。
B2B_DIRECTORY_NETWORK_POLICY_DOCUMENT = {
    "contract_version": "showra.growth.live-shadow.network-policy.b2b-directory.v1",
    "description": "获准只读公开页复取：世界工厂网/中国制造网，无代理，无重定向，零副作用。",
    "egress_allowlist": (
        "https://chanpin.gongchang.com",
        "https://qiye.gongchang.com",
        "https://cn.made-in-china.com",
    ),
    "customer_side_effects": False,
}
B2B_DIRECTORY_NETWORK_POLICY_HASH = canonical_sha256(B2B_DIRECTORY_NETWORK_POLICY_DOCUMENT)

_BINDING_VERSION = "b2b-directory-discovery-v1"

B2B_DIRECTORY_TERMS_DOCUMENT = {
    "schema_version": "showra.growth.b2b-directory-terms.v1",
    "terms_uri": B2B_DIRECTORY_DISCOVERY_TERMS_URI,
    "description": "世界工厂网/中国制造网公开页只读复取（Demo）：只读、零发送、脱敏个人联系方式。",
}


def build_b2b_directory_binding_from_provider(
    organization,
    provider,
    *,
    expires_in_days: int = 30,
) -> SearchProviderBinding:
    """构造 LIVE SearchProviderBinding（PUBLIC_WEB 公开页复取许可，幂等）。"""
    capabilities = provider.capabilities()
    source_policy = capabilities.source_policies[0]
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=B2B_DIRECTORY_NETWORK_POLICY_HASH,
    )
    registry.register_live_search(provider)
    snapshot = registry.seal()
    return create_search_provider_binding(
        organization_id=organization.id,
        registry_snapshot=snapshot,
        registration=snapshot.registrations[0],
        capabilities=capabilities,
        source_policy=source_policy,
        binding_version=_BINDING_VERSION,
        admitted_at=datetime.now(UTC) - timedelta(minutes=10),
        expires_at=datetime.now(UTC) + timedelta(days=expires_in_days),
    )


def _database_clock_now() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0].astimezone(UTC)


def _provider_from_env(**overrides) -> B2bDirectoryDiscoveryProvider:
    return B2bDirectoryDiscoveryProvider(
        source_ref_hmac_key=os.environ.get("GROWTH_B2B_SEARCH_SOURCE_HMAC_KEY", "s" * 32),
        response_receipt_hmac_key=os.environ.get("GROWTH_B2B_SEARCH_RECEIPT_HMAC_KEY", "r" * 32),
        response_receipt_key_id="b2b-directory-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=canonical_sha256(B2B_DIRECTORY_TERMS_DOCUMENT),
        **overrides,
    )


@contextmanager
def _provider_context(provider_factory):
    provider = provider_factory()
    try:
        yield provider
    finally:
        provider.close()


def execute_b2b_directory_discovery_round(
    *,
    organization,
    study: LiveShadowStudy,
    query: LiveAccountDiscoveryQueryV2,
    round_number: int,
    provider_factory: Callable[[], B2bDirectoryDiscoveryProvider] = _provider_from_env,
) -> dict[str, Any]:
    """执行一轮 B2B 目录 canonical discovery 并落账（UNVERIFIED 候选）。"""
    scheduled_for = study.schedule_document["rounds"][round_number - 1]["scheduled_for"]
    scheduled_for = datetime.fromisoformat(str(scheduled_for).replace("Z", "+00:00"))

    run = SearchRun.objects.filter(
        organization_id=organization.id,
        study_id=study.id,
        round_number=round_number,
    ).first()
    if run is not None:
        run.refresh_from_db()
        binding = SearchProviderBinding.objects.get(
            id=run.provider_binding_id, organization_id=organization.id
        )
    else:
        with _provider_context(provider_factory) as provider:
            binding = build_b2b_directory_binding_from_provider(organization, provider)
        run = start_account_discovery_search_run_v2(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key=f"b2b-directory-discovery:{organization.slug}:round{round_number}",
            round_number=round_number,
            scheduled_for=scheduled_for,
            query_strategy_hash=canonical_sha256(
                {"schema_version": "b2b-directory-discovery-strategy-v1"}
            ),
            query=query,
            initial_cursor=None,
            started_at=_database_clock_now(),
        )
        run.refresh_from_db()

    latest_attempt = (
        SearchAttempt.objects.filter(search_run_id=run.id, page_ordinal=1)
        .order_by("-attempt_ordinal")
        .first()
    )
    if latest_attempt is not None and latest_attempt.status == SearchAttemptStatus.SUCCEEDED:
        return {"run_id": run.id, "state": "ALREADY_COMMITTED"}

    with _provider_context(provider_factory) as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        window_start = _database_clock_now().replace(second=0, microsecond=0)
        attempt = reserve_account_discovery_attempt_v2(
            organization_id=organization.id,
            search_run_id=run.id,
            reservation_key=f"reservation:{run.id}:b2b-directory-v1",
            page_ordinal=1,
            attempt_ordinal=1,
            request_cursor=None,
            reserved_cost_micros=query.max_cost_micros,
            quota_window_start=window_start,
            quota_window_end=window_start + timedelta(minutes=1),
            quota_request_limit=10,
            quota_cost_limit_micros=1_000_000,
            reserved_at=_database_clock_now(),
            provider_capabilities=capabilities,
        )
        running = begin_search_attempt_network(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            network_started_at=_database_clock_now(),
        )
        frozen = load_frozen_account_discovery_execution_request(
            organization_id=organization.id,
            search_attempt_id=running.id,
        )
        page = provider.discover_accounts_v2(frozen)
        if not provider.verify_account_discovery_receipt_v2(page):
            raise RuntimeError("B2B_DIRECTORY_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED")
        receipt = commit_account_discovery_receipt(
            organization_id=organization.id,
            search_attempt_id=running.id,
            result_page=page,
            receipt_verifier=provider,
            actual_cost_micros=None,
        )
    run, _ = finalize_production_search_round(
        organization_id=organization.id,
        search_run_id=run.id,
        error_code="",
    )
    return {
        "run_id": run.id,
        "state": "COMMITTED",
        "receipt_id": receipt.id,
        "candidate_count": receipt.candidate_count,
        "round_number": round_number,
    }


def build_b2b_candidate_factory(
    *,
    organization,
    study: LiveShadowStudy,
    query: LiveAccountDiscoveryQueryV2,
    round_number: int = 1,
    provider_factory=None,
):
    """Return a candidate_factory callback that lands candidates via the canonical ledger.

    On first call it runs ``execute_b2b_directory_discovery_round`` (batch commit),
    then caches ``{legal_name_hint: candidate_observation_id}``; subsequent calls
    only look up the already-committed candidate.  This lets
    ``discover_downstream_targets_v1`` keep its single-candidate callback shape
    while the ledger writes the whole batch once.
    """
    mapping: dict[str, str] = {}

    def factory(candidate: B2bSearchCandidate) -> str:
        if not mapping:
            result = execute_b2b_directory_discovery_round(
                organization=organization,
                study=study,
                query=query,
                round_number=round_number,
                provider_factory=provider_factory or _provider_from_env,
            )
            committed = SearchCandidateObservation.objects.filter(
                organization=organization,
                search_run_id=result["run_id"],
            )
            mapping.update(
                {candidate.legal_name_hint: str(candidate.id) for candidate in committed}
            )
        if candidate.company_name not in mapping:
            raise RuntimeError("B2B_DIRECTORY_CANDIDATE_NOT_COMMITTED")
        return mapping[candidate.company_name]

    return factory


def _freeze_b2b_directory_query(
    study: LiveShadowStudy, search_term: str
) -> LiveAccountDiscoveryQueryV2:
    """从 Study 的研究范围派生一个 B2B 目录 discovery query（source 跟随 Study）。"""
    scope = study.research_scope_document
    return LiveAccountDiscoveryQueryV2(
        query_id=f"b2b-discovery-query:{study.id}",
        query_plan_ref=f"b2b-query-plan:{study.id}",
        query_plan_hash="b" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:b2b-plan",
        query_plan_artifact_hash="0" * 64,
        variant_id=f"query-variant:{study.id}:gongchang",
        intent_code="B2B_DIRECTORY_DISCOVERY",
        product_snapshot_ref=scope["product_snapshot_ref"],
        product_snapshot_hash=study.product_snapshot_hash.removeprefix("sha256:"),
        source_ids=(scope["source_id"],),
        product_terms=(search_term,),
        application_terms=(search_term,),
        direct_account_role_terms=(search_term,),
        negative_terms=(),
        regions=tuple(scope["geographic_regions"]),
        language="zh-CN",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        page_size=20,
        max_pages=1,
        max_calls=1,
        max_cost_micros=1_000_000,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("CORPORATE_IDENTITY",),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )


def b2b_directory_candidate_factory(
    *,
    organization_id: str,
    search_term: str,
    round_number: int = 1,
    provider_factory=None,
):
    """Return a candidate_factory that lands via the canonical ledger.

    从 organization 的 active LIVE Study 派生研究范围并冻结 B2B 目录 query，再委托
    build_b2b_candidate_factory。这是 GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY
    的真实实现（discover_downstream_targets_task 通过 module.attr 加载它）。
    """
    from organizations.models import Organization

    organization = Organization.objects.get(id=organization_id)
    study = list_live_shadow_studies(organization_id=organization_id).first()
    if study is None:
        raise RuntimeError("B2B_DIRECTORY_ACTIVE_STUDY_NOT_FOUND")
    query = _freeze_b2b_directory_query(study, search_term)
    return build_b2b_candidate_factory(
        organization=organization,
        study=study,
        query=query,
        round_number=round_number,
        provider_factory=provider_factory,
    )


def resolve_downstream_candidate_factory(
    *,
    organization_id: str,
    search_term: str,
) -> Callable[[B2bSearchCandidate], str]:
    """目录驱动的「来源 → candidate factory」解析（替代硬编码 B2B 回退）。

    读取 active Study 的 downstream_industry，从研究来源目录选择覆盖该行业的
    OFFICIAL_WEBSITE 来源，再映射到对应 candidate factory。当前唯一带行业覆盖的
    目录候选工厂是 B2B 黄页；新增行业来源 = 在目录登记一条条目 + 在此注册 factory
    映射，不改发现链代码。
    """
    from market_research.research_source_directory import (
        B2B_DIRECTORY_SOURCE_ID,
        lookup_research_source,
        select_research_sources,
    )
    from organizations.models import Organization
    from providers.live_account_discovery_contracts import (
        LiveAccountDiscoverySourceTypeV2,
    )

    Organization.objects.get(id=organization_id)
    study = list_live_shadow_studies(organization_id=organization_id).first()
    if study is None:
        raise RuntimeError("DOWNSTREAM_ACTIVE_STUDY_NOT_FOUND")

    hypothesis = study.product_market_hypothesis
    industry = hypothesis.downstream_industry if hypothesis is not None else ""
    selected = None
    if industry:
        candidates = select_research_sources(
            industry=industry,
            source_type=LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
        )
        industry_specific = [entry for entry in candidates if entry.industries]
        if industry_specific:
            selected = industry_specific[0]
    if selected is None:
        selected = lookup_research_source(B2B_DIRECTORY_SOURCE_ID)

    if selected.source_id == B2B_DIRECTORY_SOURCE_ID:
        return b2b_directory_candidate_factory(
            organization_id=organization_id,
            search_term=search_term,
        )
    raise RuntimeError(
        f"DOWNSTREAM_CANDIDATE_FACTORY_NOT_REGISTERED:{selected.source_id}"
    )


__all__ = [
    "B2B_DIRECTORY_NETWORK_POLICY_DOCUMENT",
    "B2B_DIRECTORY_NETWORK_POLICY_HASH",
    "B2B_DIRECTORY_TERMS_DOCUMENT",
    "b2b_directory_candidate_factory",
    "build_b2b_candidate_factory",
    "build_b2b_directory_binding_from_provider",
    "execute_b2b_directory_discovery_round",
    "resolve_downstream_candidate_factory",
]
