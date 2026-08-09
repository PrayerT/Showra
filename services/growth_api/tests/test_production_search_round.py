"""Demo 验收：生产真实搜索轮次全链（PostgreSQL-only）。

覆盖 ``production_pilot.execute_production_search_round`` 的完整数据库链：
study → start run → admission → reserve dispatch → broker 3 RPC → 冻结请求 →
provider 搜索 → 签名 receipt → candidate 落账本（UNVERIFIED）→ finalize。
真实网络永远不触达（``httpx.MockTransport``）；真实 DashScope 轮次由
``run_production_search_round`` 管理命令在本地执行（任务 #20）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from django.conf import settings
from django.db import connection

from market_research.models import (
    LiveShadowStrategyDecision,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchPageReceipt,
    SearchRunStatus,
)
from market_research.production_pilot import (
    ProductionPilotError,
    build_dashscope_provider_binding,
    ensure_search_provider_admission,
    execute_production_search_round,
)
from market_research.services import create_live_shadow_study
from portfolio.live_hypothesis_services import select_live_research_hypothesis
from team_runtime.models import RuntimeObservedState
from tests.test_dashscope_loader import (
    API_KEY,
    RECEIPT_HMAC_KEY,
    SOURCE_HMAC_KEY,
    TERMS_HASH,
)
from tests.test_dashscope_web_search_provider import _response
from tests.test_live_hypothesis_services import _graph

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES

pytestmark = pytest.mark.django_db(
    databases=(
        ["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]
    ),
    transaction=True,
)


def _set_full_search_env(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_PROVIDER", "dashscope-web-search-v1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", API_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY", SOURCE_HMAC_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", RECEIPT_HMAC_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_TERMS_HASH", TERMS_HASH)
    _redirect_broker_database_to_test()


def _redirect_broker_database_to_test() -> None:
    """把 broker 库端点重定向到 Django test 库。

    pytest 运行期 default 数据库名被 test runner 前缀为 ``test_``，而
    ``GROWTH_LIVE_SHADOW_BROKER_DATABASE_URL``（.env）指向开发库
    ``showra_growth``。broker RPC 强制校验 default 与 broker 端点一致
    （``LIVE_SHADOW_BROKER_DATABASE_ENDPOINT_MISMATCH`` fail-closed），因此
    测试必须把 broker 连接改指 test 库。settings 在导入期已构建该 alias，
    直接改写配置并丢弃缓存连接（首次访问时按新配置重建）。
    """
    from django.conf import settings
    from django.db import connections

    if "live_shadow_broker" not in settings.DATABASES:
        return  # sqlite 测试路径不配置 broker alias，且全部 skip
    # pytest 运行期 default NAME 已被 test runner 改为 ``test_showra_growth``，
    # 直接沿用（不要再次拼 ``test_`` 前缀）。
    broker_config = dict(settings.DATABASES["live_shadow_broker"])
    broker_config["NAME"] = settings.DATABASES["default"]["NAME"]
    settings.DATABASES["live_shadow_broker"] = broker_config
    connections["live_shadow_broker"].close()


def _clear_search_env(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_PROVIDER", raising=False)


def _require_production_dispatch() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("Atomic dispatch capabilities require PostgreSQL")
    _wait_for_reservation_window()


def _wait_for_reservation_window() -> None:
    """等 DB 时钟离开 quota 窗口尾部。

    reserve 按整分钟对齐 quota 窗口并要求剩余窗口 >= 10s HEADROOM
    （``SEARCH_RESERVATION_WINDOW_UNAVAILABLE``）；DB 容器时钟每秒推进，
    若调用时刻落在每分钟最后 10s 内测试必然失败。等待至秒位 <= 45。
    """
    import time

    with connection.cursor() as cursor:
        cursor.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint % 60")
        second = int(cursor.fetchone()[0])
    if second > 45:
        time.sleep(float(60 - second + 2))
    with connection.cursor() as cursor:
        cursor.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint % 60")
        assert int(cursor.fetchone()[0]) <= 45


def _discovery_result() -> dict[str, object]:
    """常青企业页面（无时间字段）：discovery 归一化接受，buyer-evidence 拒绝。"""
    return {
        "title": "江苏真实精密零部件有限公司官方网站",
        "url": "https://www.real-precision.example.com/company/profile",
        "snippet": "江苏真实精密零部件有限公司生产传动件",
    }


def _handler(_request: httpx.Request) -> httpx.Response:
    return _response([_discovery_result()])


def _pilot_graph(*, slug: str):
    """完整建图：truth → hypothesis → binding/admission → 3 轮 study。"""
    _require_production_dispatch()
    graph = _graph(slug=slug)
    # ``_live_graph`` 的 mandate 是 RESEARCH_ONLY 零预算；为 demo 测试补足
    # 足额研究预算（100 元），否则 create_live_shadow_study 校验
    # ``LIVE_SHADOW_STUDY_BUDGET_INVALID``（budget_limit_micros > mandate 预算）。
    mandate = graph["mandate"]
    mandate.total_budget = Decimal("100.00")
    mandate.save(update_fields=["total_budget"])
    # ``authorize_live_shadow_research`` 生成的 binding 是 PROVISIONED；
    # 真实运行时由 Agent Worker/Supervisor 激活为 RUNNING（demo 形态下
    # 执行器即运行时），preflight 要求 desired/observed 均为 RUNNING。
    binding = graph["binding"]
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    selection_result = select_live_research_hypothesis(
        organization=graph["organization"],
        actor=graph["actor"],
        selection=graph["selection"],
        idempotency_key=f"select-pilot:{slug}:v1",
        request_id=f"select-pilot-{slug}",
    )
    provider_binding = build_dashscope_provider_binding(
        graph["organization"],
        transport=httpx.MockTransport(_handler),
    )
    ensure_search_provider_admission(graph["organization"], provider_binding)
    now = datetime.now(UTC)
    study = create_live_shadow_study(
        organization_id=graph["organization"].id,
        study_key=f"pilot:{slug}:study:v1",
        product_snapshot_id=graph["product"].id,
        product_promotion_assessment_id=graph["assessment"].id,
        product_market_hypothesis_id=selection_result.hypothesis.id,
        provider_binding_id=provider_binding.id,
        mandate_id=graph["mandate"].id,
        runtime_binding_id=graph["binding"].id,
        planned_round_count=3,
        schedule_document={
            "rounds": [
                {"round_number": 1, "scheduled_for": now.isoformat()},
                {
                    "round_number": 2,
                    "scheduled_for": (now + timedelta(days=1)).isoformat(),
                },
                {
                    "round_number": 3,
                    "scheduled_for": (now + timedelta(days=2)).isoformat(),
                },
            ]
        },
        initial_query_strategy_hash="sha256:" + "b" * 64,
        budget_limit_micros=10_000_000,
        admitted_at=now,
        expires_at=now + timedelta(days=3),
    )
    return {**graph, "study": study}


def test_round_executes_full_chain_and_persists_unverified_candidates(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    graph = _pilot_graph(slug="pilot-full-chain")

    result = execute_production_search_round(
        organization=graph["organization"],
        study=graph["study"],
        round_number=1,
        transport=httpx.MockTransport(_handler),
    )

    assert result["state"] == "COMMITTED"
    assert result["candidate_count"] == 1
    attempt = graph["study"].search_runs.get(round_number=1).attempts.get()
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert attempt.network_started_at is not None
    assert attempt.ledger_completed_at is not None
    run = attempt.search_run
    assert run.status == SearchRunStatus.COMPLETED
    receipt = SearchPageReceipt.objects.get(search_attempt=attempt)
    assert str(receipt.search_run_id) == str(run.id)
    assert receipt.accepted_hit_count == 1
    # 候选保持 UNVERIFIED 不变式（SourceVerifier 不得授予 VERIFIED_*）：
    # 未被解析为已确认企业、来源仅 SEARCH_METADATA_HINT、LIVE 且非模拟。
    candidate = SearchCandidateObservation.objects.get(search_run=run)
    assert candidate.organization_id == graph["organization"].id
    assert candidate.resolved_identity is None
    assert candidate.execution_mode == "LIVE"
    assert candidate.simulation is False
    assert all(
        ref.get("evidence_level") == "SEARCH_METADATA_HINT"
        for ref in candidate.source_ref_documents
    )
    assert candidate.observation_document["simulation"] is False
    # 轮次决策落账本
    decision = LiveShadowStrategyDecision.objects.get(search_run=run)
    assert decision.action in {"INCONCLUSIVE", "STOP"}
    # 无 Journey/Delivery 副作用
    from journeys.models import ProspectJourney

    assert ProspectJourney.objects.filter(organization_id=graph["organization"].id).count() == 0


def test_round_is_idempotent_on_retry(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    graph = _pilot_graph(slug="pilot-idempotent")
    transport = httpx.MockTransport(_handler)

    first = execute_production_search_round(
        organization=graph["organization"],
        study=graph["study"],
        round_number=1,
        transport=transport,
    )
    second = execute_production_search_round(
        organization=graph["organization"],
        study=graph["study"],
        round_number=1,
        transport=transport,
    )

    assert first["state"] == "COMMITTED"
    assert second["state"] == "ALREADY_COMMITTED"
    assert SearchPageReceipt.objects.count() == 1
    assert SearchCandidateObservation.objects.count() == 1


def test_round_fails_closed_without_provider_switch(monkeypatch) -> None:
    # 建图需要真实 provider 装载（binding/admission）；图建好后关掉
    # GROWTH_LIVE_SEARCH_PROVIDER，验证 execute 在创建任何 run 之前
    # fail closed（HARD-BLOCK）。
    _set_full_search_env(monkeypatch)
    graph = _pilot_graph(slug="pilot-fail-closed")
    _clear_search_env(monkeypatch)
    with pytest.raises(ProductionPilotError, match="HARD-BLOCK"):
        execute_production_search_round(
            organization=graph["organization"],
            study=graph["study"],
            round_number=1,
            transport=httpx.MockTransport(_handler),
        )
    assert graph["study"].search_runs.count() == 0
