"""Doubao whole-web 候选 → CNInfo 官方复取 SourceVerifier 执行器测试（MockTransport）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from growth_runtime.live_research_doubao_source_verifier import (
    DoubaoWholeWebSourceVerifierExecutorV1,
    LiveResearchDoubaoSourceVerifierRequestV1,
    LiveResearchDoubaoSourceVerifierResultV1,
)
from growth_runtime.pilot_doubao_account_discovery import (
    run_doubao_account_discovery_batch,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.official_disclosure_lookup import (
    OfficialDisclosureDocumentKind,
    OfficialDisclosureLookup,
)
from tests.test_pilot_account_discovery import _plan

NOW = datetime(2026, 8, 15, 10, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-wholeweb-source-32!"
RECEIPT_HMAC_KEY = b"separate-doubao-wholeweb-receipt-32!"
CNINFO_RECEIPT_KEY = b"doubao-source-verifier-bridge-test-key"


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
                        "Title": "常州精研粉末冶金有限公司官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": "常州精研粉末冶金有限公司生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def _cninfo_provider(handler) -> OfficialDisclosureLookup:
    return OfficialDisclosureLookup(
        receipt_hmac_key=CNINFO_RECEIPT_KEY,
        receipt_key_id="doubao-bridge-test-key",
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


def test_source_verifier_refetches_selected_candidate_via_cninfo() -> None:
    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="7" * 64,
        provider_factory=lambda: _doubao_provider(lambda _req: _doubao_web_results()),
    )
    assert len(batch.candidates) == 1
    candidate = batch.candidates[0]

    request = LiveResearchDoubaoSourceVerifierRequestV1(
        organization_id="organization:whole-web",
        team_run_id="team-run:whole-web",
        batch=batch,
        selected_candidate_ref=candidate.candidate_ref,
    )
    executor = DoubaoWholeWebSourceVerifierExecutorV1(
        lookup_provider_factory=lambda: _cninfo_provider(lambda _req: _cninfo_half_year())
    )
    result = executor.execute(request)

    assert isinstance(result, LiveResearchDoubaoSourceVerifierResultV1)
    assert result.selected_candidate_ref == candidate.candidate_ref
    assert result.legal_name_hint == "常州精研粉末冶金有限公司"
    assert result.candidate_identity_status == "UNVERIFIED"
    assert result.candidate_region_scope_status == "UNKNOWN"
    assert result.source_fetch_attempt_count == 0
    assert result.qualification_grant_count == 0
    assert result.customer_side_effect_count == 0
    assert [t.document_kind for t in result.official_targets] == [
        OfficialDisclosureDocumentKind.HALF_YEAR_REPORT
    ]
    assert result.official_targets[0].official_pdf_url == (
        "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"
    )


def test_request_rejects_candidate_outside_batch() -> None:
    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="8" * 64,
        provider_factory=lambda: _doubao_provider(lambda _req: _doubao_web_results()),
    )
    with pytest.raises(Exception, match="absent from the Doubao batch"):
        LiveResearchDoubaoSourceVerifierRequestV1(
            organization_id="organization:whole-web",
            team_run_id="team-run:whole-web",
            batch=batch,
            selected_candidate_ref="doubaoaccount:deadbeef",
        )
