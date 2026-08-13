"""获准真实搜索 Provider 的装载与执行（DashScope Web Search）。

默认未启用：保持 LIVE Shadow 真实 Network 的 HARD-BLOCK 语义（
``docs/growth/slice-7-live-shadow-foundation.md``）。设置
``GROWTH_LIVE_SEARCH_PROVIDER=dashscope-web-search-v1`` 后，从
``os.environ`` 装载 ``DashScopeWebSearchProvider``；缺少任何必需凭据时
**显式失败**，绝不静默回退到 simulation 或 fixture 数据（与
``growth_runtime.llm`` 的 deepseek 缺 key 显式失败同一约束）。

配置只从 ``os.environ`` 读取（与 ``growth_runtime.llm`` 同一约定）；本模块
可能在 Temporal workflow 沙箱外的 Network/Worker 进程导入，但保持同样的
环境变量约定，不读取 ``django.conf.settings``。
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .dashscope_web_search import (
    DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
    AccountDiscoveryLocatorHandoffV1,
    DashScopeWebSearchProvider,
)
from .live_search_contracts import (
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
)

LIVE_SEARCH_PROVIDER_OFF = ""
LIVE_SEARCH_PROVIDER_DASHSCOPE = DASHSCOPE_WEB_SEARCH_PROVIDER_ID
SUPPORTED_LIVE_SEARCH_PROVIDERS = (LIVE_SEARCH_PROVIDER_DASHSCOPE,)

DEFAULT_LIVE_SEARCH_REGIONS = ("CN",)
DEFAULT_LIVE_SEARCH_LANGUAGES = ("zh-CN",)

# 至少 32 字节；source-ref 与 receipt 两条 key 必须彼此分离，也
# 必须与 DASHSCOPE_API_KEY 分离（provider 构造强校验）。
_MIN_HMAC_KEY_BYTES = 32


def live_search_provider_name() -> str:
    """返回配置的 LIVE 搜索 Provider 名；空串表示未启用（保持 HARD-BLOCK）。"""
    return os.environ.get("GROWTH_LIVE_SEARCH_PROVIDER", LIVE_SEARCH_PROVIDER_OFF).strip()


def _required_secret(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} 未配置；拒绝静默回退到 mock/fixture 数据")
    return value


def _required_hmac_key(name: str) -> bytes:
    value = _required_secret(name).encode("utf-8")
    if len(value) < _MIN_HMAC_KEY_BYTES:
        raise RuntimeError(
            f"{name} 必须包含至少 {_MIN_HMAC_KEY_BYTES} 字节；当前 {len(value)} 字节"
        )
    return value


def _dashscope_regions() -> tuple[str, ...]:
    raw = os.environ.get("GROWTH_LIVE_SEARCH_REGIONS", "").strip()
    if not raw:
        return DEFAULT_LIVE_SEARCH_REGIONS
    regions = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not regions:
        return DEFAULT_LIVE_SEARCH_REGIONS
    return regions


def _dashscope_languages() -> tuple[str, ...]:
    raw = os.environ.get("GROWTH_LIVE_SEARCH_LANGUAGES", "").strip()
    if not raw:
        return DEFAULT_LIVE_SEARCH_LANGUAGES
    languages = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not languages:
        return DEFAULT_LIVE_SEARCH_LANGUAGES
    return languages


def load_dashscope_web_search_provider(
    *,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
    operator_locator_handoff: bool = False,
    operator_locator_sink: (
        Callable[[tuple[AccountDiscoveryLocatorHandoffV1, ...]], None] | None
    ) = None,
) -> DashScopeWebSearchProvider:
    """按 env 装载真实 DashScope 搜索 Provider；缺凭据时显式失败。

    ``transport`` 仅供测试注入（``httpx.MockTransport``）；生产调用保持默认
    httpx.Client。Provider 由调用方负责 ``close()``（支持 context manager）。

    ``now`` 覆盖 provider 的捕获时钟：账本执行器把 provider 的解析时刻
    锚定到 DB 单调时钟（commit receipt 要求 ``captured_at >=
    network_started_at``，而 provider 所在机器与 DB 机器/容器的墙钟存在
    偏差），默认 ``datetime.now(UTC)`` 仅用于无 DB 时钟的独立环境。
    """
    provider_name = live_search_provider_name()
    if not provider_name:
        raise RuntimeError("GROWTH_LIVE_SEARCH_PROVIDER 未启用；真实搜索保持 HARD-BLOCK")
    if provider_name not in SUPPORTED_LIVE_SEARCH_PROVIDERS:
        raise RuntimeError(
            f"未知 GROWTH_LIVE_SEARCH_PROVIDER={provider_name}；"
            f"允许 {', '.join(SUPPORTED_LIVE_SEARCH_PROVIDERS)}"
        )
    api_key = _required_secret("DASHSCOPE_API_KEY")
    source_ref_hmac_key = _required_hmac_key("GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY")
    response_receipt_hmac_key = _required_hmac_key("GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY")
    terms_content_hash = _required_secret("GROWTH_LIVE_SEARCH_TERMS_HASH")
    return DashScopeWebSearchProvider(
        api_key=api_key,
        source_ref_hmac_key=source_ref_hmac_key,
        response_receipt_hmac_key=response_receipt_hmac_key,
        response_receipt_key_id="dashscope-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=terms_content_hash,
        regions=_dashscope_regions(),
        languages=_dashscope_languages(),
        transport=transport,
        now=now,
        operator_locator_handoff=operator_locator_handoff,
        operator_locator_sink=operator_locator_sink,
    )


def execute_real_search(
    request: LiveSearchExecutionRequestV1,
    *,
    transport: Any = None,
) -> LiveSearchResultPageV1:
    """执行一次真实搜索并返回签名结果页。

    未启用 Provider 或缺少凭据时显式失败（fail-closed），绝不静默回退。
    Provider 自身的 lineage/收据校验在 ``search`` 内执行；结果页的持久化与
    candidate observation 由 market_research 的 ``commit_search_page_receipt``
    等 Ledger 服务继续处理。
    """
    with load_dashscope_web_search_provider(transport=transport) as provider:
        return provider.search(request)
