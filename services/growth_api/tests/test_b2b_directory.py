from __future__ import annotations

import httpx
import pytest

from providers.b2b_directory import (
    assert_b2b_gongchang_search_url,
    assert_b2b_profile_url,
    build_b2b_gongchang_search_url,
    fetch_b2b_directory_profile,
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


def test_assert_profile_url_accepts_allowlisted_hosts():
    assert (
        assert_b2b_profile_url("https://qiye.gongchang.com/jinanyy/")
        == "https://qiye.gongchang.com/jinanyy/"
    )
    assert (
        assert_b2b_profile_url("https://cn.made-in-china.com/showroom/x")
        == "https://cn.made-in-china.com/showroom/x"
    )


def test_assert_profile_url_rejects_wrong_host():
    with pytest.raises(LiveProviderError):
        assert_b2b_profile_url("https://evil.example.com/profile")


def test_assert_profile_url_rejects_search_page_host():
    with pytest.raises(LiveProviderError):
        assert_b2b_profile_url("https://chanpin.gongchang.com/search.php?kw=x")


def test_fetch_profile_returns_text():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>主营产品：液压泵</html>")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = fetch_b2b_directory_profile(client, "https://qiye.gongchang.com/jinanyy/")
    assert text == "<html>主营产品：液压泵</html>"


def test_provider_fetch_search_returns_redacted_snapshot():
    from datetime import UTC, datetime

    from providers.b2b_directory import B2bDirectoryProvider

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "<html>济南元懿液压设备有限公司 主营产品：液压泵 "
                "电话：0151-54196819 手机：15169082723 QQ：2412127800 邮箱：a@qq.com</html>"
            ),
        )

    provider = B2bDirectoryProvider(transport=httpx.MockTransport(handler))
    snapshot = provider.fetch_search("齿轮泵", now=datetime(2026, 8, 17, tzinfo=UTC))

    assert (
        snapshot.source_uri
        == "https://chanpin.gongchang.com/search.php?kw=%E9%BD%BF%E8%BD%AE%E6%B3%B5"
    )
    assert snapshot.source_host == "chanpin.gongchang.com"
    assert "15169082723" not in snapshot.sanitized_text
    assert "2412127800" not in snapshot.sanitized_text
    assert "a@qq.com" not in snapshot.sanitized_text
    assert snapshot.removed_personal_data_count >= 3
    assert snapshot.persisted_personal_data is False
    provider.close()
