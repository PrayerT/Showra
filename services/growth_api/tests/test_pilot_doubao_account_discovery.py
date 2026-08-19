"""Doubao Agent QueryPlan → 全网搜索 batch 执行器测试。"""

from __future__ import annotations

import httpx

from growth_runtime.pilot_doubao_account_discovery import (
    DoubaoAccountDiscoveryBatch,
    run_doubao_account_discovery_batch,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from tests.test_pilot_account_discovery import _plan

TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-source-key-32bytes!"
RECEIPT_HMAC_KEY = b"separate-doubao-receipt-key-32bytes!"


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


def test_batch_runs_agent_variant_and_returns_unverified_candidates() -> None:
    def factory():
        return _provider(lambda _req: _corporate_web_results())

    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="5" * 64,
        provider_factory=factory,
    )

    assert isinstance(batch, DoubaoAccountDiscoveryBatch)
    assert batch.verified_receipt_count == 1
    assert batch.accepted_hit_count == 1
    assert batch.rejected_hit_count == 0
    assert batch.raw_hit_count == 1
    assert batch.customer_side_effect_count == 0
    assert len(batch.candidates) == 1
    candidate = batch.candidates[0]
    assert candidate.legal_name_hint == "常州精研粉末冶金有限公司"
    assert candidate.source_uri == "https://buyer.example.com/company/profile"
    assert candidate.variant_id == "query-variant:official-filings"


def test_batch_marks_unverified_and_zero_side_effects() -> None:
    def factory():
        return _provider(lambda _req: _corporate_web_results())

    batch = run_doubao_account_discovery_batch(
        _plan(),
        query_plan_artifact_ref="agent-artifact:doubao-plan",
        query_plan_artifact_hash="6" * 64,
        provider_factory=factory,
    )

    assert batch.execution_mode == "LIVE"
    assert batch.simulation is False
    assert batch.customer_side_effect_count == 0
    assert all(page.qualification_status == "UNVERIFIED" for page in batch.result_pages)
