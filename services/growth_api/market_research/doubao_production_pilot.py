"""火山引擎联网搜索（通用网页索引）的 canonical V2 落账本执行器。

把 DoubaoAccountDiscoveryProvider（V2 协议）接到 canonical 账本链
（Study → SearchRun → SearchAttempt → commit_account_discovery_receipt →
SearchCandidateObservation），产出永久 UNVERIFIED 的企业主体候选。

与 production_pilot（DashScope V1）同构，但走 V2 account-discovery 契约：
start_account_discovery_search_run_v2 → reserve_account_discovery_attempt_v2 →
begin_search_attempt_network → discover_accounts_v2 → commit_account_discovery_receipt。

边界：只读检索、零外发、候选一律 UNVERIFIED；不接 Journey/页面/渠道/发送。
本模块是控制面+网络执行合一的本地 Demo 形态；Slice 7B 生产 Network Worker
的 broker 3 RPC 加密分派不在此模块。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import connection

from market_research.models import (
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchProviderBinding,
    SearchRun,
)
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
from providers.doubao_loader import load_doubao_account_discovery_provider
from providers.live_account_discovery_contracts import LiveAccountDiscoveryQueryV2
from providers.registry import ProviderRegistry, RegistryPurpose

# 火山引擎联网搜索的网络策略文档（冻结）；registry 构造必须携带其内容哈希。
DOUBAO_NETWORK_POLICY_DOCUMENT = {
    "contract_version": "showra.growth.live-shadow.network-policy.doubao.v1",
    "description": (
        "获准只读搜索执行：精确域名 mercury.volcengineapi.com，TLS 直连，无代理，"
        "无重定向，无客户侧副作用，保留 source/receipt lineage。"
    ),
    "egress_allowlist": ("https://mercury.volcengineapi.com",),
    "customer_side_effects": False,
}
DOUBAO_NETWORK_POLICY_HASH = canonical_sha256(DOUBAO_NETWORK_POLICY_DOCUMENT)

_BINDING_VERSION = "doubao-account-discovery-v2"


class DoubaoProductionPilotError(RuntimeError):
    """fail-closed 的 Doubao Pilot 执行错误。"""


def build_doubao_binding_from_provider(
    organization,
    provider,
    *,
    expires_in_days: int = 30,
) -> SearchProviderBinding:
    """从给定 Doubao provider 构造 LIVE SearchProviderBinding（幂等、测试可注入）。

    registry 冻结 LIVE_SHADOW_READ_ONLY + Doubao 网络策略哈希；binding 唯一键
    (organization, provider_id, binding_version) 保证重跑时全字段一致则重放。
    """
    capabilities = provider.capabilities()
    source_policy = capabilities.source_policies[0]
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=DOUBAO_NETWORK_POLICY_HASH,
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


def build_doubao_provider_binding(
    organization,
    *,
    transport: Any = None,
    expires_in_days: int = 30,
) -> SearchProviderBinding:
    """从 loader 装载的 Doubao provider 构造 LIVE SearchProviderBinding（幂等）。"""
    with load_doubao_account_discovery_provider(transport=transport) as provider:
        return build_doubao_binding_from_provider(
            organization,
            provider,
            expires_in_days=expires_in_days,
        )


def _database_clock_now() -> datetime:
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0].astimezone(UTC)


def execute_doubao_account_discovery_round(
    *,
    organization,
    study: LiveShadowStudy,
    query: LiveAccountDiscoveryQueryV2,
    round_number: int,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """执行一轮 Doubao V2 account discovery 并落 canonical 账本（UNVERIFIED 候选）。

    幂等：start/reserve 以 (study, round) 为键，重跑时走数据库 reconcile 路径。
    不产生外发；候选一律 UNVERIFIED。
    """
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
        binding = build_doubao_provider_binding(organization, transport=transport)
        run = start_account_discovery_search_run_v2(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key=f"doubao-account-discovery:{organization.slug}:round{round_number}",
            round_number=round_number,
            scheduled_for=scheduled_for,
            query_strategy_hash=canonical_sha256(
                {"schema_version": "doubao-account-discovery-strategy-v1"}
            ),
            query=query,
            initial_cursor=None,
            started_at=_database_clock_now(),
        )
        run.refresh_from_db()

    # 终态重试：该轮已产出冻结 receipt 并 finalize 成功，直接返回。
    latest_attempt = (
        SearchAttempt.objects.filter(search_run_id=run.id, page_ordinal=1)
        .order_by("-attempt_ordinal")
        .first()
    )
    if latest_attempt is not None and latest_attempt.status == SearchAttemptStatus.SUCCEEDED:
        return {"run_id": run.id, "state": "ALREADY_COMMITTED"}

    with load_doubao_account_discovery_provider(transport=transport, now=now) as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        window_start = _database_clock_now().replace(second=0, microsecond=0)
        attempt = reserve_account_discovery_attempt_v2(
            organization_id=organization.id,
            search_run_id=run.id,
            reservation_key=f"reservation:{run.id}:doubao-v2",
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
            raise DoubaoProductionPilotError("DOUBAO_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED")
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


__all__ = [
    "DOUBAO_NETWORK_POLICY_DOCUMENT",
    "DOUBAO_NETWORK_POLICY_HASH",
    "DoubaoProductionPilotError",
    "build_doubao_binding_from_provider",
    "build_doubao_provider_binding",
    "execute_doubao_account_discovery_round",
]
