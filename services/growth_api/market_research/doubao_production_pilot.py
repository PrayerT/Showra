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
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from django.db import connection
from django.utils import timezone

from market_research.models import (
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
)
from market_research.services import (
    begin_search_attempt_network,
    cancel_search_attempt_without_network,
    commit_account_discovery_receipt,
    create_search_provider_binding,
    fail_search_attempt,
    finalize_production_search_round,
    issue_search_provider_admission,
    load_frozen_account_discovery_execution_request,
    reserve_account_discovery_attempt_v2,
    start_account_discovery_search_run_v2,
)
from providers.contracts import ExecutionMode, canonical_sha256
from providers.doubao_loader import load_doubao_account_discovery_provider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_PROVIDER_ID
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
        binding_version=(
            f"{_BINDING_VERSION}-{datetime.now(UTC):%Y%m%d}-{canonical_sha256(capabilities)[7:19]}"
        ),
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


def ensure_doubao_search_authority(
    organization,
) -> tuple[SearchProviderBinding, SearchProviderAdmission]:
    """Ensure one current read-only Doubao binding/admission for a LIVE run."""

    now = _database_clock_now()
    active = list(
        SearchProviderAdmission.objects.select_related("provider_binding")
        .filter(
            organization=organization,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_scope="SEARCH_ONLY",
            issued_at__lte=now,
            expires_at__gt=now,
            provider_binding__admitted_at__lte=now,
            provider_binding__expires_at__gt=now,
            provider_binding__customer_side_effects=False,
            provider_binding__customer_write_operations=False,
        )
        .order_by("id")[:2]
    )
    if len(active) > 1:
        raise DoubaoProductionPilotError("ACTIVE_SEARCH_AUTHORITY_NOT_UNIQUE")
    if active:
        admission = active[0]
        if admission.provider_binding.provider_id != DOUBAO_WEB_SEARCH_PROVIDER_ID:
            raise DoubaoProductionPilotError("ACTIVE_SEARCH_AUTHORITY_IS_NOT_DOUBAO")
        return admission.provider_binding, admission

    binding = build_doubao_provider_binding(organization)
    expires_at = min(binding.expires_at, now + timedelta(days=7))
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-live-research:{binding.binding_version}",
        issuer_id="platform-public-research-authority-v1",
        expires_at=expires_at,
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    return binding, admission


def _database_clock_now() -> datetime:
    if connection.vendor != "postgresql":
        return timezone.now().astimezone(UTC)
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
        binding = study.search_provider_binding
        run = start_account_discovery_search_run_v2(
            organization_id=organization.id,
            study_id=study.id,
            provider_binding_id=binding.id,
            run_key=(
                f"doubao-account-discovery:{organization.slug}:{study.id}:round{round_number}"
            ),
            round_number=round_number,
            scheduled_for=scheduled_for,
            query_strategy_hash=study.initial_query_strategy_hash,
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
    if latest_attempt is None:
        attempt_ordinal = 1
    elif latest_attempt.status == SearchAttemptStatus.SUCCEEDED:
        return {"run_id": run.id, "state": "ALREADY_COMMITTED"}
    elif latest_attempt.status in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
        SearchAttemptStatus.CANCELLED,
    }:
        attempt_ordinal = latest_attempt.attempt_ordinal + 1
    else:
        # 上次进程可能在 RESERVED/RUNNING 后被中断。先结算遗留 attempt，
        # 再以递增 ordinal 建立新账本行；绝不复用旧 reservation key。
        if latest_attempt.status == SearchAttemptStatus.RESERVED:
            cancel_search_attempt_without_network(
                organization_id=organization.id,
                search_attempt_id=latest_attempt.id,
                error_code="EXECUTOR_INTERRUPTED_RECOVERED",
                cancelled_at=_database_clock_now(),
            )
        else:
            fail_search_attempt(
                organization_id=organization.id,
                search_attempt_id=latest_attempt.id,
                status=SearchAttemptStatus.FAILED_RETRYABLE,
                error_code="EXECUTOR_INTERRUPTED_RECOVERED",
                completed_at=_database_clock_now(),
            )
        attempt_ordinal = latest_attempt.attempt_ordinal + 1

    with load_doubao_account_discovery_provider(transport=transport, now=now) as provider:
        capabilities = provider.account_discovery_capabilities_v2()
        window_start = _database_clock_now().replace(second=0, microsecond=0)
        attempt = reserve_account_discovery_attempt_v2(
            organization_id=organization.id,
            search_run_id=run.id,
            reservation_key=f"reservation:{run.id}:doubao-v2:{attempt_ordinal}",
            page_ordinal=1,
            attempt_ordinal=attempt_ordinal,
            request_cursor=None,
            reserved_cost_micros=query.max_cost_micros,
            quota_window_start=window_start,
            quota_window_end=window_start + timedelta(minutes=1),
            quota_request_limit=10,
            quota_cost_limit_micros=2_000_000,
            reserved_at=_database_clock_now(),
            provider_capabilities=capabilities,
        )
        try:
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
                raise DoubaoProductionPilotError(
                    "DOUBAO_ACCOUNT_DISCOVERY_RECEIPT_VERIFICATION_FAILED"
                )
            receipt = commit_account_discovery_receipt(
                organization_id=organization.id,
                search_attempt_id=running.id,
                result_page=page,
                receipt_verifier=provider,
                actual_cost_micros=None,
            )
        except Exception:
            attempt.refresh_from_db()
            if attempt.status == SearchAttemptStatus.RESERVED:
                with suppress(Exception):
                    cancel_search_attempt_without_network(
                        organization_id=organization.id,
                        search_attempt_id=attempt.id,
                        error_code="SEARCH_EXECUTION_FAILED",
                        cancelled_at=_database_clock_now(),
                    )
            elif attempt.status == SearchAttemptStatus.RUNNING:
                with suppress(Exception):
                    fail_search_attempt(
                        organization_id=organization.id,
                        search_attempt_id=attempt.id,
                        status=SearchAttemptStatus.FAILED_RETRYABLE,
                        error_code="SEARCH_EXECUTION_FAILED",
                        completed_at=_database_clock_now(),
                    )
            raise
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
    "ensure_doubao_search_authority",
    "execute_doubao_account_discovery_round",
]
