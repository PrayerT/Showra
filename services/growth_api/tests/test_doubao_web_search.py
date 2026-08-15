from __future__ import annotations

import httpx
import pytest

from providers.doubao_web_search import (
    DoubaoWebSearchError,
    DoubaoWebSearchProvider,
    _sign_request,
)


def test_sign_request_produces_volcengine_authorization_headers() -> None:
    headers = _sign_request("AKLTtest", "secret", '{"Query":"x"}')
    assert headers["Authorization"].startswith("HMAC-SHA256 Credential=AKLTtest/")
    assert headers["X-Date"]
    assert headers["X-Content-Sha256"] == _sha256('{"Query":"x"}')
    assert headers["Host"] == "mercury.volcengineapi.com"
    assert headers["X-Traffic-Tag"] == "skill_web_search_common"


def _sha256(content: str) -> str:
    import hashlib

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _handler_success(request: httpx.Request) -> httpx.Response:
    assert request.url.host == "mercury.volcengineapi.com"
    assert request.headers["Authorization"].startswith("HMAC-SHA256")
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 2,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": "A 招标",
                        "Url": "https://a.example.com/x",
                        "SiteName": "招标网",
                        "Summary": "摘要",
                    },
                    {"Title": "B", "Url": "https://b.example.com/y", "SiteName": "1688"},
                ],
            },
        },
    )


def _provider(handler) -> DoubaoWebSearchProvider:
    return DoubaoWebSearchProvider(
        access_key_id="AKLTtest",
        secret_access_key="secret",
        transport=httpx.MockTransport(handler),
    )


def test_search_maps_web_results() -> None:
    provider = _provider(_handler_success)
    result = provider.search("粉末冶金 转子")
    assert result["ResultCount"] == 2
    items = provider.web_results(result)
    assert len(items) == 2
    assert items[0]["title"] == "A 招标"
    assert items[0]["url"] == "https://a.example.com/x"
    assert items[0]["site_name"] == "招标网"


def test_search_maps_auth_failure_to_stable_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"ResponseMetadata": {"Error": {"Code": "InvalidAccessKey"}}},
        )

    provider = _provider(handler)
    with pytest.raises(DoubaoWebSearchError, match="DOUBAO_SEARCH_AUTH_REJECTED"):
        provider.search("x")


def test_search_maps_quota_exhausted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ResponseMetadata": {"Error": {"Code": "10406"}}},
        )

    provider = _provider(handler)
    with pytest.raises(DoubaoWebSearchError, match="DOUBAO_SEARCH_QUOTA_EXHAUSTED"):
        provider.search("x")
