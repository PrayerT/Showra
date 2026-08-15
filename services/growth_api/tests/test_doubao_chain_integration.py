"""Doubao 全链（找企业→筛选）canonical 集成测试：发现 → 候选 → CNInfo 复取。

证明同一 canonical Study-bound 账本链能串起来：Doubao 全网发现落

SearchCandidateObservation（UNVERIFIED）→ 独立 SourceVerifier 用该候选的
legal_name_hint 调 CNInfo 官方披露 lookup → receipt 校验通过的官方 PDF 目标。
全程 MockTransport，无真实网络，零外发。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from django.utils import timezone

from market_research.doubao_production_pilot import build_doubao_binding_from_provider
from market_research.doubao_source_verifier_bridge import (
    lookup_official_disclosure_for_candidate,
)
from market_research.models import SearchCandidateObservation
from market_research.services import (
    begin_search_attempt_network,
    commit_account_discovery_receipt,
    load_frozen_account_discovery_execution_request,
    reserve_account_discovery_attempt_v2,
    start_account_discovery_search_run_v2,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.official_disclosure_lookup import (
    OfficialDisclosureDocumentKind,
    OfficialDisclosureLookup,
)
from tests.test_account_discovery_v2_ledger import _wait_for_quota_window_headroom
from tests.test_market_research_ledger import HASH_A, _organization, _study

NOW = datetime(2026, 8, 15, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-source-key-32bytes!"
RECEIPT_HMAC_KEY = b"separate-doubao-receipt-key-32bytes!"
CNINFO_RECEIPT_KEY = b"doubao-chain-cninfo-receipt-key-32bytes!"
LEGAL_NAME = "常州精研粉末冶金有限公司"

pytestmark = pytest.mark.django_db(transaction=True)


def _doubao_provider(handler) -> DoubaoAccountDiscoveryProvider:
    return DoubaoAccountDiscoveryProvider(
        access_key_id="AKLTtest",
        secret_access_key="test-secret",
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN",),
        transport=httpx.MockTransport(handler),
        now=lambda: timezone.now(),
    )


def _doubao_web_results() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 1,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": f"{LEGAL_NAME}官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": f"{LEGAL_NAME}生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def _cninfo_provider(handler) -> OfficialDisclosureLookup:
    return OfficialDisclosureLookup(
        receipt_hmac_key=CNINFO_RECEIPT_KEY,
        receipt_key_id="doubao-chain-cninfo-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _cninfo_half_year() -> httpx.Response:
    announcements = [
        {
            "secCode": "603319",
            "secName": "精研股份",
            "orgId": "9900028874",
            "announcementId": "1224602867",
            "shortTitle": "<em>2025年</em><em>半年度报告</em>",
            "announcementTime": 1756396800000,
            "adjunctUrl": "finalpage/2025-08-29/1224602867.PDF",
            "adjunctType": "PDF",
        }
    ]
    return httpx.Response(
        200,
        headers={"content-type": "application/json;charset=UTF-8"},
        content=json.dumps(
            {"totalRecordNum": 1, "announcements": announcements},
            ensure_ascii=False,
        ).encode(),
    )


def _query(study, binding) -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id=f"account-discovery-query:{study.id}:doubao-chain",
        query_plan_ref=f"account-query-plan:{study.id}",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:doubao-plan",
        query_plan_artifact_hash="2" * 64,
        variant_id=f"query-variant:{study.id}:whole-web",
        intent_code="WHOLE_WEB_BUYER_DISCOVERY",
        product_snapshot_ref=str(study.product_snapshot_id),
        product_snapshot_hash=study.product_snapshot_hash.removeprefix("sha256:"),
        source_ids=(binding.source_id,),
        product_terms=("粉末冶金齿轮",),
        application_terms=("无刷电钻传动",),
        direct_account_role_terms=("电动工具OEM",),
        negative_terms=("贸易中间商",),
        regions=("CN-JS",),
        language="zh-CN",
        source_types=(
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
        ),
        page_size=10,
        max_pages=1,
        max_calls=1,
        max_cost_micros=100,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("CORPORATE_IDENTITY", "DIRECT_ACCOUNT_ROLE"),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )


def test_doubao_discovery_chains_into_cninfo_refetch() -> None:
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("doubao-chain")
    doubao_provider = _doubao_provider(lambda _req: _doubao_web_results())
    binding = build_doubao_binding_from_provider(organization, doubao_provider)
    assert binding.source_id == DOUBAO_WEB_SEARCH_SOURCE_ID

    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    query = _query(study, binding)
    run = start_account_discovery_search_run_v2(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key="doubao-chain-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query=query,
        initial_cursor=None,
        started_at=now,
    )
    window_start = now.replace(second=0, microsecond=0)
    attempt = reserve_account_discovery_attempt_v2(
        organization_id=organization.id,
        search_run_id=run.id,
        reservation_key=f"reservation:{run.id}:doubao-chain",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=100,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=10,
        quota_cost_limit_micros=1_000_000,
        reserved_at=now,
        provider_capabilities=doubao_provider.account_discovery_capabilities_v2(),
    )
    running = begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=timezone.now(),
    )
    frozen = load_frozen_account_discovery_execution_request(
        organization_id=organization.id,
        search_attempt_id=running.id,
    )
    page = doubao_provider.discover_accounts_v2(frozen)
    assert doubao_provider.verify_account_discovery_receipt_v2(page) is True
    commit_account_discovery_receipt(
        organization_id=organization.id,
        search_attempt_id=running.id,
        result_page=page,
        receipt_verifier=doubao_provider,
        actual_cost_micros=None,
    )

    candidate = SearchCandidateObservation.objects.get(
        organization_id=organization.id,
        search_run=run,
    )
    assert candidate.legal_name_hint == LEGAL_NAME
    assert candidate.execution_mode == "LIVE"
    assert candidate.simulation is False

    # 筛选：独立 SourceVerifier 用该候选的 legal_name_hint 做 CNInfo 官方复取。
    with _cninfo_provider(lambda _req: _cninfo_half_year()) as cninfo:
        targets = lookup_official_disclosure_for_candidate(
            candidate=candidate,
            lookup_provider=cninfo,
        )

    assert [t.document_kind for t in targets] == [OfficialDisclosureDocumentKind.HALF_YEAR_REPORT]
    assert targets[0].official_pdf_url == (
        "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"
    )
    assert all(t.legal_name == LEGAL_NAME for t in targets)
