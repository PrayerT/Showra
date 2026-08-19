"""从环境变量装载火山引擎联网搜索 Provider（正式接口、AK/SK 签名）。

缺少凭据时显式失败（fail-closed），绝不回退到测试 key 或 fixture。
"""

from __future__ import annotations

import os

from .doubao_account_discovery import DoubaoAccountDiscoveryProvider
from .doubao_web_search import DoubaoWebSearchProvider
from .network_egress import build_pinned_httpx_transport

_ACCESS_KEY_ENV = "DOUBAO_SEARCH_ACCESS_KEY_ID"
_SECRET_KEY_ENV = "DOUBAO_SEARCH_SECRET_ACCESS_KEY"

# 内部签名 key 与 DashScope 共用（provider 无关，仅用于 source-ref 与 receipt HMAC）。
_SOURCE_HMAC_ENV = "GROWTH_LIVE_SEARCH_SOURCE_HMAC_KEY"
_RECEIPT_HMAC_ENV = "GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY"
_TERMS_HASH_ENV = "GROWTH_LIVE_SEARCH_TERMS_HASH"


def doubao_web_search_enabled() -> bool:
    """返回火山引擎联网搜索（通用网页索引）是否已配置 AK/SK（即是否启用全网发现）。"""
    return bool(
        os.environ.get(_ACCESS_KEY_ENV, "").strip() and os.environ.get(_SECRET_KEY_ENV, "").strip()
    )


def doubao_account_discovery_enabled() -> bool:
    """Return whether the canonical provider has every credential and signing key."""

    return bool(
        doubao_web_search_enabled()
        and len(os.environ.get(_SOURCE_HMAC_ENV, "").encode("utf-8")) >= 32
        and len(os.environ.get(_RECEIPT_HMAC_ENV, "").encode("utf-8")) >= 32
        and os.environ.get(_TERMS_HASH_ENV, "").strip()
    )


def _pinned_or_injected(transport):
    """生产（未注入测试 transport）时使用 DNS 固定连接池，测试仍可注入 MockTransport。"""
    if transport is not None:
        return transport
    return build_pinned_httpx_transport()


def load_doubao_web_search_provider(
    *,
    transport=None,
) -> DoubaoWebSearchProvider:
    access_key_id = os.environ.get(_ACCESS_KEY_ENV, "").strip()
    secret_access_key = os.environ.get(_SECRET_KEY_ENV, "").strip()
    if not access_key_id or not secret_access_key:
        raise RuntimeError("DOUBAO_SEARCH_CREDENTIALS_MISSING：未配置火山引擎联网搜索 AK/SK")
    return DoubaoWebSearchProvider(
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        transport=_pinned_or_injected(transport),
    )


def load_doubao_account_discovery_provider(
    *,
    transport=None,
    now=None,
) -> DoubaoAccountDiscoveryProvider:
    """装载 canonical account-discovery Provider（V2 协议，AK/SK + 内部 HMAC）。

    缺少火山引擎 AK/SK 或内部签名 key 时显式失败（fail-closed），绝不回退到
    fixture。transport 仅供测试注入（httpx.MockTransport）。
    """
    access_key_id = os.environ.get(_ACCESS_KEY_ENV, "").strip()
    secret_access_key = os.environ.get(_SECRET_KEY_ENV, "").strip()
    if not access_key_id or not secret_access_key:
        raise RuntimeError("DOUBAO_SEARCH_CREDENTIALS_MISSING：未配置火山引擎联网搜索 AK/SK")
    source_ref_hmac_key = os.environ.get(_SOURCE_HMAC_ENV, "").encode("utf-8")
    response_receipt_hmac_key = os.environ.get(_RECEIPT_HMAC_ENV, "").encode("utf-8")
    if len(source_ref_hmac_key) < 32 or len(response_receipt_hmac_key) < 32:
        raise RuntimeError(
            "DOUBAO_SEARCH_HMAC_KEY_MISSING：内部 source-ref/receipt 签名 key 缺失或过短"
        )
    terms_content_hash = os.environ.get(_TERMS_HASH_ENV, "").strip()
    if not terms_content_hash:
        raise RuntimeError("DOUBAO_SEARCH_TERMS_HASH_MISSING：未配置通用网页索引服务条款哈希")
    return DoubaoAccountDiscoveryProvider(
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        source_ref_hmac_key=source_ref_hmac_key,
        response_receipt_hmac_key=response_receipt_hmac_key,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=terms_content_hash,
        transport=_pinned_or_injected(transport),
        now=now,
    )


__all__ = [
    "doubao_web_search_enabled",
    "doubao_account_discovery_enabled",
    "load_doubao_web_search_provider",
    "load_doubao_account_discovery_provider",
]
