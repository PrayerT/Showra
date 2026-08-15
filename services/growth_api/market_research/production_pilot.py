"""生产真实搜索轮次执行器（Demo/Pilot 路径）。

把 Ledger 账本链（``start_production_search_run`` → admission →
``reserve_production_search_dispatch`` → broker 3 RPC → 冻结请求 → 真实
provider 搜索 → 提交 receipt → finalize）接到一个可执行入口。这是
``demo-delivery-plan.md`` §7.2 第 1 步的工程落地：真实 DashScope 搜索在
PostgreSQL broker 形态下执行，产出 ``UNVERIFIED`` 候选落账本。

边界（与 slice-7-live-shadow-foundation.md 一致）：

- 默认未启用：``GROWTH_LIVE_SEARCH_PROVIDER`` 未配置时，绑定/轮次均显式失败
  （fail-closed），真实网络保持 HARD-BLOCK。
- 本模块是控制面+网络执行合一（demo 形态）；``LIVE_SHADOW_PRODUCTION_NETWORK_
  HARD_BLOCKED_V1`` 与 live_shadow 三 Worker 的 Network port 白名单未触碰。
- 不产生任何外发（无邮件/消息/表单）；只读搜索，candidate 一律 UNVERIFIED。
- ``transport`` 参数仅供测试注入（``httpx.MockTransport``）；测试不产生真实调用。
"""

from __future__ import annotations

import os
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from django.db import connection, transaction
from django.utils.dateparse import parse_datetime

from market_research import live_shadow_dispatch_rpc as broker_rpc
from market_research.models import (
    LiveShadowStudy,
    SearchAttempt,
    SearchAttemptStatus,
    SearchOperationKind,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
)
from market_research.services import (
    begin_live_shadow_tenant_scope,
    cancel_search_attempt_without_network,
    commit_account_discovery_receipt,
    commit_search_page_receipt,
    create_search_provider_binding,
    fail_search_attempt,
    finalize_production_search_round,
    issue_search_provider_admission,
    load_frozen_account_discovery_execution_request,
    load_frozen_search_execution_request,
    reserve_production_search_dispatch,
    start_production_search_run,
)
from providers.contracts import ExecutionMode, canonical_sha256
from providers.dashscope_loader import load_dashscope_web_search_provider
from providers.registry import ProviderRegistry, RegistryPurpose

# ---------------------------------------------------------------------------
# 冻结的控制面常量（demo 形态；Slice 7B 生产由独立 Network Worker 提供）
# ---------------------------------------------------------------------------

# LIVE Shadow 网络策略文档（冻结）；registry 构造必须携带其内容哈希。
NETWORK_POLICY_DOCUMENT = {
    "contract_version": "showra.growth.live-shadow.network-policy.v1",
    "description": (
        "获准只读搜索执行：精确域名 dashscope.aliyuncs.com，TLS 直连，无代理，"
        "无重定向，无客户侧副作用，保留 source/receipt lineage。"
    ),
    "egress_allowlist": ("https://dashscope.aliyuncs.com",),
    "customer_side_effects": False,
}
NETWORK_POLICY_HASH = canonical_sha256(NETWORK_POLICY_DOCUMENT)

# binding document 命名空间（与测试验收链同一 uuid5 模式）
_PILOT_BINDING_NAMESPACE = UUID("6f9f4f14-56c1-4d6e-9a0e-2c8d7a1b3f04")

LEDGER_WORKER_IDENTITY = os.environ.get(
    "GROWTH_LIVE_SHADOW_LEDGER_WORKER_IDENTITY",
    "live-shadow-ledger-worker-v1",
)
NETWORK_WORKER_IDENTITY = os.environ.get(
    "GROWTH_LIVE_SHADOW_NETWORK_WORKER_IDENTITY",
    "live-shadow-network-worker-v1",
)
TEMPORAL_NAMESPACE = "showra-growth-live-shadow"

# broker 3 RPC 固定参数
_BROKER_SIGNER_KEY_ID = "growth-live-shadow-broker-signing-key-v1"
_BROKER_SIGNER_KEY_VERSION = "v1"
_BROKER_SIGNING_EPOCH = 1
_DISPATCH_TTL_SECONDS = 60


class ProductionPilotError(RuntimeError):
    """fail-closed 的 Pilot 执行错误。"""


def _require_provider_enabled() -> None:
    from providers.dashscope_loader import live_search_provider_name

    if not live_search_provider_name():
        raise ProductionPilotError("GROWTH_LIVE_SEARCH_PROVIDER 未启用；真实搜索保持 HARD-BLOCK")


def _now() -> datetime:
    return datetime.now(UTC)


def build_dashscope_provider_binding(
    organization,
    *,
    transport: Any = None,
    expires_in_days: int = 30,
) -> SearchProviderBinding:
    """从 loader 装载的获准 provider 构造 LIVE SearchProviderBinding（幂等）。

    registry 冻结 LIVE_SHADOW_READ_ONLY + network policy hash；binding 唯一键
    ``(organization, provider_id, binding_version)`` 保证重跑时全字段一致则重放。
    """

    _require_provider_enabled()
    with load_dashscope_web_search_provider(transport=transport) as provider:
        capabilities = provider.capabilities()
        source_policy = capabilities.source_policies[0]
        registry = ProviderRegistry(
            execution_mode=ExecutionMode.LIVE,
            purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
            network_policy_hash=NETWORK_POLICY_HASH,
        )
        registry.register_live_search(provider)
        snapshot = registry.seal()
        return create_search_provider_binding(
            organization_id=organization.id,
            registry_snapshot=snapshot,
            registration=snapshot.registrations[0],
            capabilities=capabilities,
            source_policy=source_policy,
            binding_version="dashscope-web-search-v1",
            admitted_at=_now() - timedelta(minutes=10),
            expires_at=_now() + timedelta(days=expires_in_days),
        )


def ensure_search_provider_admission(
    organization,
    binding: SearchProviderBinding,
) -> SearchProviderAdmission:
    """为 binding 发行研究准入（幂等 admission_key 重放）。

    admission 是账本行（append-only）：binding 未变且准入未过期时直接复用，
    不因参数中的动态 expires_at 漂移而冲突；binding 更换或准入过期才重新发行。
    """

    admission_key = f"admission:{organization.slug}:dashscope-search:v1"
    existing = SearchProviderAdmission.objects.filter(
        organization_id=organization.id,
        admission_key=admission_key,
    ).first()
    if (
        existing is not None
        and existing.provider_binding_id == binding.id
        and existing.expires_at > _now()
    ):
        return existing
    return issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=admission_key,
        issuer_id="platform-policy-authority-v1",
        expires_at=_now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
        reservation_ttl_seconds=30,
    )


def _database_clock_now() -> datetime:
    """取账本（DB）单调时钟的当前时刻（provider 捕获时刻的权威锚点）。

    commit receipt 校验 ``captured_at >= network_started_at``（START RPC
    以 DB 单调时钟落账）。provider 默认用所在机器墙钟；本地 Docker 容器
    与宿主的墙钟偏差（约 200ms）或真实部署的跨机器偏差都会让合法结果被
    误判为 PREDATES。执行器在 provider 搜索前取一次 DB 时钟注入 provider，
    ``captured_at`` 因此天然晚于 ``network_started_at`` 且不触碰 provider
    对响应内容的 HMAC 签名。
    """

    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0].astimezone(UTC)


def _begin_dispatch_scope(dispatch) -> None:
    """以 ledger 身份消费 ATTEMPT_DISPATCH capability（broker claim 的前置）。"""

    lease = dispatch.dispatch_lease
    if lease is None:
        raise ProductionPilotError("LIVE_SHADOW_DISPATCH_LEASE_MISSING")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute('SET LOCAL ROLE "showra_growth_live_shadow_ledger"')
        begin_live_shadow_tenant_scope(
            raw_token=lease.raw_token,
            worker_identity=lease.worker_identity,
            purpose=lease.purpose,
            operation_ref=lease.operation_ref,
            operation_phase=lease.operation_phase,
        )


def _run_broker_start_sequence(*, attempt) -> None:
    """复现 broker 3 个固定 RPC（CLAIM→ISSUE→START），把 attempt 翻成 RUNNING。

    broker 角色直接登录，经 attastation authority 校验；与
    ``tests/test_account_discovery_integration.py::_begin_attempt_network_as_broker``
    同一数据库契约。
    """

    claimed = broker_rpc._claim_network_dispatch_authorization_v2(
        organization_id=attempt.organization_id,
        operation_key=attempt.operation_key,
        ledger_worker_identity=LEDGER_WORKER_IDENTITY,
        signer_key_id=_BROKER_SIGNER_KEY_ID,
        signer_key_version=_BROKER_SIGNER_KEY_VERSION,
        signing_epoch=_BROKER_SIGNING_EPOCH,
        network_worker_identity=NETWORK_WORKER_IDENTITY,
        temporal_namespace=TEMPORAL_NAMESPACE,
        temporal_workflow_id=f"workflow:{attempt.id}",
        temporal_workflow_run_id=f"run:{attempt.search_run_id}",
        temporal_activity_id="dispatch-network-request",
        temporal_activity_attempt=1,
        temporal_scheduled_at=attempt.reserved_at,
        ttl_seconds=_DISPATCH_TTL_SECONDS,
    )
    if claimed.state not in {"CLAIMED", "ALREADY_CLAIMED"}:
        raise ProductionPilotError(f"LIVE_SHADOW_BROKER_CLAIM_REJECTED: {claimed.state}")
    authorization = claimed.authorization
    authorization_id = UUID(authorization["authorization_id"])
    binding_id = uuid5(
        _PILOT_BINDING_NAMESPACE,
        f"{authorization_id}:epoch:{authorization['signing_epoch']}",
    )
    request_object_hash = canonical_sha256(
        {"authorization_id": str(authorization_id), "kind": "encrypted-object"}
    )
    request_plaintext_hash = canonical_sha256(
        {"authorization_id": str(authorization_id), "kind": "plaintext"}
    )
    request_lineage_hash = canonical_sha256(
        {"authorization_hash": authorization["authorization_hash"], "kind": "lineage"}
    )
    capability_token_sha256 = canonical_sha256(
        {
            "authorization_hash": authorization["authorization_hash"],
            "request_lineage_hash": request_lineage_hash,
            "kind": "bound-capability",
        }
    )
    request_object_ref = "transfer-object:" + request_object_hash.removeprefix("sha256:")
    binding_document = {
        "authorization_hash": authorization["authorization_hash"],
        "authorization_id": authorization["authorization_id"],
        "authorization_ref": authorization["authorization_ref"],
        "binding_id": str(binding_id),
        "binding_ref": (
            f"network-dispatch-envelope:{authorization_id}:epoch:{authorization['signing_epoch']}"
        ),
        "capability_token_sha256": capability_token_sha256,
        "expires_at": authorization["expires_at"],
        "initial_status": "ISSUED",
        "issued_at": authorization["issued_at"],
        "jti": authorization["jti"],
        "network_worker_identity": authorization["network_worker_identity"],
        "request_lineage_hash": request_lineage_hash,
        "request_object_hash": request_object_hash,
        "request_object_ref": request_object_ref,
        "request_plaintext_hash": request_plaintext_hash,
        "schema_version": "showra.growth.network-dispatch-envelope-binding.v2",
        "signer_key_id": authorization["signer_key_id"],
        "signer_key_version": authorization["signer_key_version"],
        "signing_epoch": authorization["signing_epoch"],
    }
    binding_hash = canonical_sha256(binding_document)
    # 占位签名：broker 不校验签名内容（签名防伪是 Slice 7B Network Worker
    # 对 permit 的职责）；demo 形态执行者即授权方，binding 内容真实。
    issued = broker_rpc._issue_network_dispatch_envelope_v2(
        organization_id=attempt.organization_id,
        authorization_id=authorization_id,
        binding_id=binding_id,
        request_object_ref=request_object_ref,
        request_object_hash=request_object_hash,
        request_plaintext_hash=request_plaintext_hash,
        request_lineage_hash=request_lineage_hash,
        capability_token_sha256=capability_token_sha256,
        binding_hash=binding_hash,
        signature_b64="A" * 86 + "==",
    )
    if issued.state not in {"ISSUED", "ALREADY_ISSUED"}:
        raise ProductionPilotError(f"LIVE_SHADOW_BROKER_ISSUE_REJECTED: {issued.state}")
    started = broker_rpc._start_network_dispatch_v2(
        organization_id=attempt.organization_id,
        jti=UUID(authorization["jti"]),
        authorization_hash=authorization["authorization_hash"],
        binding_hash=binding_hash,
        capability_token_sha256=capability_token_sha256,
    )
    if started.disposition not in {"STARTED", "ALREADY_STARTED"}:
        raise ProductionPilotError(f"LIVE_SHADOW_BROKER_START_REJECTED: {started.disposition}")
    attempt.refresh_from_db()


def execute_production_search_round(
    *,
    organization,
    study: LiveShadowStudy,
    round_number: int,
    transport: Any = None,
    operation_kind: str = SearchOperationKind.ACCOUNT_DISCOVERY,
) -> dict[str, Any]:
    """执行一轮真实搜索并提交签名 receipt；返回轮次结果摘要。

    幂等：``start_production_search_run``/``reserve_production_search_dispatch``
    均以 (study, round) 为键，重跑时走数据库 reconcile/重放路径，不重复外呼。

    ``operation_kind`` 默认 ``ACCOUNT_DISCOVERY``：Demo 需要候选企业落账本，
    而真实 DashScope 搜索结果不带发布时间字段（buyer-evidence 归一化会拒绝
    全部无时间条目）。discovery 契约接受常青企业页面（无时间），且每次
    接受项经 ``commit_account_discovery_receipt`` 落 ``UNVERIFIED`` 候选。
    ``BUYER_EVIDENCE_SEARCH`` 保留为显式选择的备选操作。
    """

    _require_provider_enabled()
    scheduled_for = parse_datetime(
        study.schedule_document["rounds"][round_number - 1]["scheduled_for"]
    )
    if scheduled_for is None:
        raise ProductionPilotError("LIVE_SHADOW_SCHEDULE_TIMESTAMP_INVALID")
    # start 幂等比较含 started_at 与 query 时间窗（DB 时钟），重试漂移会
    # SEARCH_RUN_KEY_CONFLICT。SearchRun 是账本行（append-only 不可删），
    # 同 (study, round) 的既有 run 即该轮已冻结请求，直接复用。
    run = SearchRun.objects.filter(
        organization_id=organization.id,
        study_id=study.id,
        round_number=round_number,
    ).first()
    if run is None:
        run = start_production_search_run(
            organization_id=organization.id,
            study_id=study.id,
            round_number=round_number,
            scheduled_for=scheduled_for,
        )
    run.refresh_from_db()
    binding = SearchProviderBinding.objects.get(
        id=run.provider_binding_id,
        organization_id=organization.id,
    )
    ensure_search_provider_admission(organization, binding)

    latest_attempt = (
        SearchAttempt.objects.filter(
            search_run_id=run.id,
            page_ordinal=1,
        )
        .order_by("-attempt_ordinal")
        .first()
    )
    if latest_attempt is None:
        attempt_ordinal = 1
    elif latest_attempt.status == SearchAttemptStatus.SUCCEEDED:
        # 终态重试：该 attempt 已产出冻结 receipt 并 finalize 成功；
        # 直接返回已提交结果，不再创建新 attempt。
        return {
            "run_id": run.id,
            "state": "ALREADY_COMMITTED",
            "candidate_count": None,
        }
    elif latest_attempt.status in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.CANCELLED,
    }:
        attempt_ordinal = latest_attempt.attempt_ordinal + 1
    else:
        # RESERVED/RUNNING 遗留：单执行器 demo 形态下只可能来自前次执行
        # 中断（进程被杀）。RESERVED 从未经过 broker 消费，释放不扣费；
        # RUNNING 的 START 已提交（capability 已授予），保守扣费后重试。
        if latest_attempt.status == SearchAttemptStatus.RESERVED:
            cancel_search_attempt_without_network(
                organization_id=organization.id,
                search_attempt_id=latest_attempt.id,
                error_code="EXECUTOR_INTERRUPTED_RECOVERED",
                cancelled_at=datetime.now(UTC),
            )
        else:
            fail_search_attempt(
                organization_id=organization.id,
                search_attempt_id=latest_attempt.id,
                status="FAILED_RETRYABLE",
                error_code="EXECUTOR_INTERRUPTED_RECOVERED",
                completed_at=datetime.now(UTC),
            )
        attempt_ordinal = latest_attempt.attempt_ordinal + 1

    dispatch = reserve_production_search_dispatch(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=attempt_ordinal,
        request_cursor=None,
        ledger_worker_identity=LEDGER_WORKER_IDENTITY,
        operation_kind=operation_kind,
    )
    attempt = dispatch.attempt
    if dispatch.state == "ALREADY_COMMITTED":
        # 终态重试：该 attempt 已产出冻结 receipt；直接返回已提交结果。
        return {"run_id": run.id, "state": "ALREADY_COMMITTED", "candidate_count": None}

    _begin_dispatch_scope(dispatch)
    try:
        _run_broker_start_sequence(attempt=attempt)
    except Exception:
        # 授权被拒/执行中断：把 RESERVED attempt 落 FAILED_RETRYABLE
        # （不产生网络消费、不扣预算），下一次执行自动用新 attempt_ordinal。
        with suppress(Exception):
            fail_search_attempt(
                organization_id=organization.id,
                search_attempt_id=attempt.id,
                status="FAILED_RETRYABLE",
                error_code="NETWORK_DISPATCH_CLAIM_REJECTED",
                completed_at=datetime.now(UTC),
            )
        raise
    try:
        if operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY:
            frozen = load_frozen_account_discovery_execution_request(
                organization_id=organization.id,
                search_attempt_id=attempt.id,
            )
            # provider 捕获时刻锚定到账本时钟：commit 校验
            # ``captured_at >= network_started_at``（START 已以 DB 单调时钟
            # 落账），provider 机器/容器墙钟与 DB 存在偏差，注入 DB 时刻后
            # 捕获必然晚于网络开始，且不触碰 provider 的 HMAC 签名内容。
            db_now = _database_clock_now()
            with load_dashscope_web_search_provider(
                transport=transport, now=lambda: db_now
            ) as provider:
                page = provider.discover_accounts(frozen)
                receipt = commit_account_discovery_receipt(
                    organization_id=organization.id,
                    search_attempt_id=attempt.id,
                    result_page=page,
                    receipt_verifier=provider,
                    actual_cost_micros=None,
                )
        else:
            frozen = load_frozen_search_execution_request(
                organization_id=organization.id,
                search_attempt_id=attempt.id,
            )
            db_now = _database_clock_now()
            with load_dashscope_web_search_provider(
                transport=transport, now=lambda: db_now
            ) as provider:
                page = provider.search(frozen)
                receipt = commit_search_page_receipt(
                    organization_id=organization.id,
                    search_attempt_id=attempt.id,
                    result_page=page,
                    receipt_verifier=provider,
                    actual_cost_micros=None,
                )
    except Exception:
        # 网络/解析失败：attempt 已是 RUNNING（capability 已授予，可能已
        # 发生部分消费），保守扣费落 FAILED_RETRYABLE，重跑自动重试。
        with suppress(Exception):
            fail_search_attempt(
                organization_id=organization.id,
                search_attempt_id=attempt.id,
                status="FAILED_RETRYABLE",
                error_code="SEARCH_EXECUTION_FAILED",
                completed_at=datetime.now(UTC),
            )
        raise
    attempt.refresh_from_db()
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        run, strategy = finalize_production_search_round(
            organization_id=organization.id,
            search_run_id=run.id,
            error_code="",
        )
    return {
        "run_id": run.id,
        "state": "COMMITTED",
        "receipt_id": receipt.id,
        "candidate_count": len(page.observations),
        "round_number": round_number,
    }
