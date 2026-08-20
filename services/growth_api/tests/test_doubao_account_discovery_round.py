"""execute_doubao_account_discovery_round（canonical Study-bound 找企业入口）测试。

用 monkeypatch 的 MockTransport Doubao provider 走通一次 canonical 发现轮次：
Study → SearchRun → SearchAttempt → discover → commit → SearchCandidateObservation。
候选永久 UNVERIFIED、零外发。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime

import httpx
import pytest
from django.utils import timezone

import market_research.doubao_production_pilot as pilot
from market_research.doubao_production_pilot import (
    build_doubao_binding_from_provider,
    ensure_doubao_search_authority,
    execute_doubao_account_discovery_round,
)
from market_research.models import SearchAttempt, SearchAttemptStatus, SearchCandidateObservation
from providers.contracts import canonical_sha256
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from providers.errors import LiveProviderError
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from tests.test_account_discovery_v2_ledger import _wait_for_quota_window_headroom
from tests.test_market_research_ledger import _organization, _study

NOW = datetime(2026, 8, 15, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-source-key-32bytes!"
RECEIPT_HMAC_KEY = b"separate-doubao-receipt-key-32bytes!"
LEGAL_NAME = "常州精研粉末冶金有限公司"

pytestmark = pytest.mark.django_db(transaction=True)


def _doubao_provider(handler, now=None) -> DoubaoAccountDiscoveryProvider:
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
        now=now or (lambda: timezone.now()),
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


def _query(study) -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id=f"account-discovery-query:{study.id}:doubao-round",
        query_plan_ref=f"account-query-plan:{study.id}",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:doubao-plan",
        query_plan_artifact_hash="2" * 64,
        variant_id=f"query-variant:{study.id}:whole-web",
        intent_code="WHOLE_WEB_BUYER_DISCOVERY",
        product_snapshot_ref=str(study.product_snapshot_id),
        product_snapshot_hash=study.product_snapshot_hash.removeprefix("sha256:"),
        source_ids=(DOUBAO_WEB_SEARCH_SOURCE_ID,),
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


def test_execute_doubao_account_discovery_round_lands_candidate(monkeypatch) -> None:
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("doubao-round")
    build_doubao_binding_from_provider(
        organization,
        _doubao_provider(lambda _req: _doubao_web_results()),
    )
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "doubao-account-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    @contextmanager
    def _mock_loader(*, transport=None, now=None):
        yield _doubao_provider(lambda _req: _doubao_web_results(), now=now)

    monkeypatch.setattr(pilot, "load_doubao_account_discovery_provider", _mock_loader)
    monkeypatch.setattr(pilot, "_database_clock_now", lambda: timezone.now())

    result = execute_doubao_account_discovery_round(
        organization=organization,
        study=study,
        query=_query(study),
        round_number=1,
    )

    assert result["state"] == "COMMITTED"
    assert result["candidate_count"] == 1
    candidates = SearchCandidateObservation.objects.filter(organization=organization)
    assert candidates.count() == 1
    candidate = candidates.get()
    assert candidate.legal_name_hint == LEGAL_NAME
    assert candidate.source_id == DOUBAO_WEB_SEARCH_SOURCE_ID
    assert candidate.execution_mode == "LIVE"
    assert candidate.simulation is False


def test_execute_doubao_account_discovery_round_recovers_interrupted_attempt(
    monkeypatch,
) -> None:
    _wait_for_quota_window_headroom(minimum_seconds=20.0)
    organization = _organization("doubao-round-retry")
    calls = 0

    def _handler(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("temporary search outage")
        return _doubao_web_results()

    build_doubao_binding_from_provider(organization, _doubao_provider(_handler))
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    study.__class__.objects.filter(id=study.id).update(
        initial_query_strategy_hash=canonical_sha256(
            {"schema_version": "doubao-account-discovery-strategy-v1"}
        )
    )
    study.refresh_from_db()

    @contextmanager
    def _mock_loader(*, transport=None, now=None):
        yield _doubao_provider(_handler, now=now)

    monkeypatch.setattr(pilot, "load_doubao_account_discovery_provider", _mock_loader)
    monkeypatch.setattr(pilot, "_database_clock_now", lambda: timezone.now())

    with pytest.raises(LiveProviderError):
        execute_doubao_account_discovery_round(
            organization=organization,
            study=study,
            query=_query(study),
            round_number=1,
        )

    recovered = execute_doubao_account_discovery_round(
        organization=organization,
        study=study,
        query=_query(study),
        round_number=1,
    )

    assert recovered["state"] == "COMMITTED"
    attempts = list(
        SearchAttempt.objects.filter(search_run__study=study).order_by("attempt_ordinal")
    )
    assert [attempt.attempt_ordinal for attempt in attempts] == [1, 2]
    assert [attempt.status for attempt in attempts] == [
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.SUCCEEDED,
    ]
    assert attempts[0].reservation_key != attempts[1].reservation_key


def test_ensure_doubao_authority_is_current_and_idempotent(monkeypatch) -> None:
    organization = _organization("doubao-authority")

    @contextmanager
    def _mock_loader(*, transport=None, now=None):
        yield _doubao_provider(lambda _req: _doubao_web_results(), now=now)

    monkeypatch.setattr(pilot, "load_doubao_account_discovery_provider", _mock_loader)

    first_binding, first_admission = ensure_doubao_search_authority(organization)
    second_binding, second_admission = ensure_doubao_search_authority(organization)

    assert second_binding.id == first_binding.id
    assert second_admission.id == first_admission.id
    assert first_admission.operation_scope == "SEARCH_ONLY"
    assert first_admission.max_source_fetches == 0
    assert first_binding.customer_side_effects is False
