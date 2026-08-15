"""火山引擎联网搜索（通用网页索引）→ canonical 账本（SearchCandidateObservation）集成。

用真实 DoubaoAccountDiscoveryProvider（MockTransport，无真实网络）走完整 V2
canonical 账本链：binding → study → SearchRun → SearchAttempt → discover_accounts_v2
→ commit_account_discovery_receipt → SearchCandidateObservation。候选永久 UNVERIFIED、
零外发。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from django.utils import timezone

from market_research.doubao_production_pilot import build_doubao_binding_from_provider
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
from tests.test_account_discovery_v2_ledger import _wait_for_quota_window_headroom
from tests.test_market_research_ledger import HASH_A, _organization, _study

NOW = datetime(2026, 8, 15, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-source-key-32bytes!"
RECEIPT_HMAC_KEY = b"separate-doubao-receipt-key-32bytes!"

pytestmark = pytest.mark.django_db(transaction=True)


def _wait_for_headroom() -> None:
    _wait_for_quota_window_headroom(minimum_seconds=20.0)


def _provider(handler) -> DoubaoAccountDiscoveryProvider:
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


def _corporate_web_results() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 1,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": "常州精研粉末冶金有限公司官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": "常州精研粉末冶金有限公司生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def _query(study, binding) -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id=f"account-discovery-query:{study.id}:doubao",
        query_plan_ref=f"account-query-plan:{study.id}",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:doubao-plan",
        query_plan_artifact_hash="2" * 64,
        variant_id=f"query-variant:{study.id}:doubao-whole-web",
        intent_code="DIRECT_ACCOUNT_DISCOVERY",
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


def test_doubao_discovery_lands_unverified_candidate_in_canonical_ledger() -> None:
    _wait_for_headroom()
    organization = _organization("doubao-canonical-ledger")
    provider = _provider(lambda _req: _corporate_web_results())
    binding = build_doubao_binding_from_provider(organization, provider)
    assert binding.source_id == DOUBAO_WEB_SEARCH_SOURCE_ID

    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    query = _query(study, binding)
    run = start_account_discovery_search_run_v2(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key="doubao-canonical-ledger-round-1",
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
        reservation_key=f"reservation:{run.id}:doubao-v2",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=100,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=10,
        quota_cost_limit_micros=1_000_000,
        reserved_at=now,
        provider_capabilities=provider.account_discovery_capabilities_v2(),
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
    page = provider.discover_accounts_v2(frozen)
    assert provider.verify_account_discovery_receipt_v2(page) is True

    receipt = commit_account_discovery_receipt(
        organization_id=organization.id,
        search_attempt_id=running.id,
        result_page=page,
        receipt_verifier=provider,
        actual_cost_micros=None,
    )

    candidates = SearchCandidateObservation.objects.filter(
        organization_id=organization.id,
        search_run=run,
    )
    assert list(candidates) != []
    candidate = candidates.get()
    assert candidate.legal_name_hint == "常州精研粉末冶金有限公司"
    assert candidate.source_id == DOUBAO_WEB_SEARCH_SOURCE_ID
    assert candidate.execution_mode == "LIVE"
    assert candidate.simulation is False
    assert receipt.candidate_count == 1
