"""Doubao 全网搜索 Agent 工具测试（MockTransport，无真实网络）。"""

from __future__ import annotations

import asyncio
from contextlib import AbstractContextManager

import httpx
import pytest

import growth_runtime.doubao_search_tool as tool_module
from growth_runtime.doubao_search_tool import (
    DoubaoWebSearchToolResultV1,
    doubao_whole_web_search,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider

TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-tool-source-key-32!"
RECEIPT_HMAC_KEY = b"separate-doubao-tool-receipt-key-32!"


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


def _mock_factory(handler) -> AbstractContextManager[DoubaoAccountDiscoveryProvider]:
    return _provider(handler)


def test_tool_returns_unverified_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tool_module,
        "_default_provider_factory",
        lambda: _mock_factory(lambda _req: _corporate_web_results()),
    )

    result = asyncio.run(
        doubao_whole_web_search(
            product_terms=("粉末冶金齿轮",),
            application_terms=("无刷电钻传动",),
            role_terms=("电动工具OEM",),
        )
    )

    assert isinstance(result, DoubaoWebSearchToolResultV1)
    assert result.qualification_status == "UNVERIFIED"
    assert result.receipt_verified is True
    assert result.customer_side_effect_count == 0
    assert result.raw_hit_count == 1
    assert result.accepted_hit_count == 1
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.legal_name_hint == "常州精研粉末冶金有限公司"
    assert candidate.source_uri == "https://buyer.example.com/company/profile"


def test_tool_rejects_empty_terms(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tool_module,
        "_default_provider_factory",
        lambda: _mock_factory(lambda _req: _corporate_web_results()),
    )

    with pytest.raises(ValueError, match="product_terms"):
        asyncio.run(
            doubao_whole_web_search(
                product_terms=(),
                application_terms=(),
                role_terms=(),
            )
        )
