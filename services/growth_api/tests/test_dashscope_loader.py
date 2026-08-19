"""Real search provider loading: off by default, fail-closed when enabled.

Tests only verify env → provider wiring and fail-closed behaviour; search
execution uses ``httpx.MockTransport`` and never hits the network (the project
gate requires explicit mocks in tests).
"""

from __future__ import annotations

import httpx
import pytest

from providers.dashscope_loader import (
    LIVE_SEARCH_PROVIDER_DASHSCOPE,
    execute_real_search,
    live_search_provider_name,
    load_dashscope_web_search_provider,
)
from providers.dashscope_web_search import (
    DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
    DashScopeWebSearchProvider,
)
from providers.live_search_contracts import LiveSearchProviderV1
from tests.test_dashscope_web_search_provider import (
    _execution_request,
    _provider,
    _response,
    _result,
)

TERMS_HASH = f"sha256:{'a' * 64}"
API_KEY = "test-dashscope-key-must-never-be-logged"
# 与 test_dashscope_web_search_provider 的 HMAC_KEY / RECEIPT_HMAC_KEY 一致，
# 使 loader 装载出的 provider 能互相验证收据签名
SOURCE_HMAC_KEY = "separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = "separate-response-receipt-key-32bytes!"


def _set_full_search_env(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_PROVIDER", LIVE_SEARCH_PROVIDER_DASHSCOPE)
    monkeypatch.setenv("DASHSCOPE_API_KEY", API_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY", SOURCE_HMAC_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", RECEIPT_HMAC_KEY)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_TERMS_HASH", TERMS_HASH)


def _clear_search_env(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY", raising=False)
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY", raising=False)
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_TERMS_HASH", raising=False)


def test_provider_off_by_default(monkeypatch) -> None:
    _clear_search_env(monkeypatch)
    assert live_search_provider_name() == ""


def test_load_without_switch_fails_closed(monkeypatch) -> None:
    _clear_search_env(monkeypatch)
    with pytest.raises(RuntimeError, match="GROWTH_LIVE_SEARCH_PROVIDER 未配置"):
        load_dashscope_web_search_provider()


def test_unknown_provider_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_PROVIDER", "mystery-vendor")
    with pytest.raises(RuntimeError, match="未知 GROWTH_LIVE_SEARCH_PROVIDER"):
        load_dashscope_web_search_provider()


@pytest.mark.parametrize(
    "missing_env",
    [
        "DASHSCOPE_API_KEY",
        "GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY",
        "GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY",
        "GROWTH_LIVE_SEARCH_TERMS_HASH",
    ],
)
def test_missing_required_secret_fails_closed(monkeypatch, missing_env: str) -> None:
    _set_full_search_env(monkeypatch)
    monkeypatch.delenv(missing_env)
    with pytest.raises(RuntimeError, match=missing_env):
        load_dashscope_web_search_provider()


def test_short_hmac_key_fails_closed(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY", "too-short")
    with pytest.raises(RuntimeError, match="至少 32 字节"):
        load_dashscope_web_search_provider()


def test_full_config_loads_provider(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    with load_dashscope_web_search_provider(transport=httpx.MockTransport(_handler)) as provider:
        assert isinstance(provider, DashScopeWebSearchProvider)
        assert isinstance(provider, LiveSearchProviderV1)
        assert provider.capabilities().descriptor.provider_id == DASHSCOPE_WEB_SEARCH_PROVIDER_ID


def test_optional_regions_and_languages_defaults(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_REGIONS", raising=False)
    monkeypatch.delenv("GROWTH_LIVE_SEARCH_LANGUAGES", raising=False)
    with load_dashscope_web_search_provider(transport=httpx.MockTransport(_handler)) as provider:
        policy = provider.capabilities().source_policies[0]
        assert policy.regions == ("CN",)
        assert policy.languages == ("zh-CN",)


def test_optional_regions_and_languages_custom(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_REGIONS", "CN, HK")
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_LANGUAGES", "zh-CN, zh-HK")
    with load_dashscope_web_search_provider(transport=httpx.MockTransport(_handler)) as provider:
        policy = provider.capabilities().source_policies[0]
        assert policy.regions == ("CN", "HK")
        assert policy.languages == ("zh-CN", "zh-HK")


def test_execute_real_search_without_switch_fails_closed(monkeypatch) -> None:
    _clear_search_env(monkeypatch)
    request = _execution_request(_provider(lambda _r: _response([])))
    with pytest.raises(RuntimeError, match="GROWTH_LIVE_SEARCH_PROVIDER 未配置"):
        execute_real_search(request, transport=httpx.MockTransport(_handler))


def test_execute_real_search_returns_signed_page(monkeypatch) -> None:
    _set_full_search_env(monkeypatch)
    provider = _provider(lambda _r: _response([_result()]))
    request = _execution_request(provider)

    page = execute_real_search(request, transport=httpx.MockTransport(_handler))

    assert page.observations
    # 真实执行路径产出的结果页必须能通过 provider 的收据校验（签名完整）
    assert provider.verify_search_receipt(page) is True


def _handler(_request: httpx.Request) -> httpx.Response:
    return _response([_result()])
