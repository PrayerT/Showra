from __future__ import annotations

import httpx
import pytest

from providers.b2b_directory import (
    assert_b2b_gongchang_search_url,
    build_b2b_gongchang_search_url,
    fetch_b2b_gongchang_search,
    validate_b2b_search_term,
)
from providers.errors import LiveProviderError


def test_build_canonical_search_url():
    url = build_b2b_gongchang_search_url("齿轮泵")
    assert url == "https://chanpin.gongchang.com/search.php?kw=%E9%BD%BF%E8%BD%AE%E6%B3%B5"


def test_assert_url_accepts_canonical():
    url = build_b2b_gongchang_search_url("齿轮泵")
    assert assert_b2b_gongchang_search_url(url) == url


def test_assert_url_rejects_wrong_host():
    with pytest.raises(LiveProviderError):
        assert_b2b_gongchang_search_url("https://evil.example.com/search.php?kw=x")


def test_assert_url_rejects_extra_query_key():
    url = build_b2b_gongchang_search_url("齿轮泵") + "&page=2"
    with pytest.raises(LiveProviderError):
        assert_b2b_gongchang_search_url(url)


def test_search_term_rejects_injection():
    with pytest.raises(LiveProviderError):
        validate_b2b_search_term("齿轮泵?x=1")


def test_fetch_returns_text():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>找到633结果</html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = fetch_b2b_gongchang_search(client, "齿轮泵")
    assert text == "<html>找到633结果</html>"
