"""火山引擎联网搜索（通用网页索引）Provider 客户端。

对应台账「通用网页索引精确短语检索」：官方 API、AK/SK HMAC-SHA256 签名、
返回真实网页 Title/Url/Summary/SiteName，中文长尾召回优于 DashScope，作为
「CNInfo 官方披露优先 → 通用网页索引补充 → DashScope fallback」的中间层。

只做有界、只读的网页检索；不抓取无接口平台、不绕验证码、不写业务状态。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

DOUBAO_WEB_SEARCH_PROVIDER_ID = "doubao-web-search-v1"
DOUBAO_WEB_SEARCH_SOURCE_ID = "doubao-authorized-web-search"

_SERVICE = "volc_torchlight_api"
_VERSION = "2025-01-01"
_REGION = "cn-beijing"
_HOST = "mercury.volcengineapi.com"
_ACTION = "WebSearch"
_TRAFFIC_TAG_HEADER = "X-Traffic-Tag"
_TRAFFIC_TAG_VALUE = "skill_web_search_common"

# 官方错误码（仅用于稳定映射，不返回原始鉴权信息）。
_AUTH_FAILURE_CODES = frozenset(
    {"InvalidAccessKey", "InvalidSecretKey", "SignatureDoesNotMatch", "100009"}
)


class DoubaoWebSearchError(RuntimeError):
    """Fail-closed error；只携带稳定 code，绝不回显 Key 或 token。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _hmac_sha256(key: bytes, content: str) -> bytes:
    return hmac.new(key, content.encode("utf-8"), hashlib.sha256).digest()


def _sha256_hex(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _normalize_query(params: Mapping[str, str]) -> str:
    parts = [
        quote(key, safe="-_.~") + "=" + quote(str(params[key]), safe="-_.~")
        for key in sorted(params)
    ]
    return "&".join(parts).replace("+", "%20")


def _sign_request(access_key_id: str, secret_access_key: str, body: str) -> dict[str, str]:
    """按火山引擎官方 SigV4 风格对 WebSearch 请求签名（与官方示例一致）。"""
    now = datetime.now(UTC)
    x_date = now.strftime("%Y%m%dT%H%M%SZ")
    short_date = x_date[:8]
    x_content_sha256 = _sha256_hex(body)
    content_type = "application/json"
    query_params = {"Action": _ACTION, "Version": _VERSION}
    signed_headers = ["content-type", "host", "x-content-sha256", "x-date", "x-traffic-tag"]
    signed_headers_str = ";".join(signed_headers)
    header_lines = [
        f"content-type:{content_type}",
        f"host:{_HOST}",
        f"x-content-sha256:{x_content_sha256}",
        f"x-date:{x_date}",
        f"x-traffic-tag:{_TRAFFIC_TAG_VALUE}",
    ]
    canonical_request = "\n".join(
        [
            "POST",
            "/",
            _normalize_query(query_params),
            "\n".join(header_lines),
            "",
            signed_headers_str,
            x_content_sha256,
        ]
    )
    scope = f"{short_date}/{_REGION}/{_SERVICE}/request"
    string_to_sign = "\n".join(["HMAC-SHA256", x_date, scope, _sha256_hex(canonical_request)])
    k_date = _hmac_sha256(secret_access_key.encode("utf-8"), short_date)
    k_region = _hmac_sha256(k_date, _REGION)
    k_service = _hmac_sha256(k_region, _SERVICE)
    k_signing = _hmac_sha256(k_service, "request")
    signature = _hmac_sha256(k_signing, string_to_sign).hex()
    authorization = (
        f"HMAC-SHA256 Credential={access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers_str}, Signature={signature}"
    )
    return {
        "Content-Type": content_type,
        "Host": _HOST,
        "X-Date": x_date,
        "X-Content-Sha256": x_content_sha256,
        _TRAFFIC_TAG_HEADER: _TRAFFIC_TAG_VALUE,
        "Authorization": authorization,
    }


class DoubaoWebSearchProvider:
    """有界、只读的火山引擎联网搜索客户端（AK/SK 签名）。"""

    def __init__(
        self,
        *,
        access_key_id: str,
        secret_access_key: str,
        transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
    ) -> None:
        if not access_key_id or not secret_access_key:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_CREDENTIALS_MISSING")
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._transport = transport

    def search(
        self,
        query: str,
        *,
        count: int = 10,
        time_range: str | None = None,
        query_rewrite: bool = False,
    ) -> dict[str, Any]:
        """执行一次有界网页检索并返回解析后的 Result（含 WebResults）。"""
        if not query or not query.strip():
            raise DoubaoWebSearchError("DOUBAO_SEARCH_QUERY_INVALID")
        if len(query) > 100:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_QUERY_TOO_LONG")
        if count < 1 or count > 20:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_COUNT_INVALID")

        body_obj: dict[str, Any] = {
            "Query": query,
            "SearchType": "web",
            "Count": count,
            "NeedSummary": True,
        }
        if time_range:
            body_obj["TimeRange"] = time_range
        if query_rewrite:
            body_obj["QueryControl"] = {"QueryRewrite": True}
        body = json.dumps(body_obj, ensure_ascii=False)

        headers = _sign_request(self._access_key_id, self._secret_access_key, body)
        url = f"https://{_HOST}?Action={_ACTION}&Version={_VERSION}"

        try:
            with httpx.Client(transport=self._transport) as client:
                response = client.post(
                    url, headers=headers, content=body.encode("utf-8"), timeout=30
                )
        except httpx.HTTPError as exc:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_TRANSPORT_FAILED") from exc

        if response.status_code == 401:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_AUTH_REJECTED")
        if response.status_code != 200:
            raise DoubaoWebSearchError("DOUBAO_SEARCH_HTTP_ERROR")
        try:
            data = response.json()
        except (ValueError, json.JSONDecodeError):
            raise DoubaoWebSearchError("DOUBAO_SEARCH_RESPONSE_INVALID") from None

        error = (data.get("ResponseMetadata") or {}).get("Error")
        if error is not None:
            code = str(error.get("Code") or error.get("CodeN") or "Unknown")
            if code in _AUTH_FAILURE_CODES:
                raise DoubaoWebSearchError("DOUBAO_SEARCH_AUTH_REJECTED")
            if code == "10406":
                raise DoubaoWebSearchError("DOUBAO_SEARCH_QUOTA_EXHAUSTED")
            if code in {"10402", "10400"}:
                raise DoubaoWebSearchError("DOUBAO_SEARCH_REQUEST_INVALID")
            raise DoubaoWebSearchError("DOUBAO_SEARCH_PROVIDER_ERROR")

        result = data.get("Result")
        if not isinstance(result, dict):
            raise DoubaoWebSearchError("DOUBAO_SEARCH_RESPONSE_INVALID")
        return result

    def web_results(self, result: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
        """归一化网页结果（Title/Url/Summary/SiteName），只保留安全字段。"""
        items: list[dict[str, Any]] = []
        for raw in result.get("WebResults") or ():
            if not isinstance(raw, dict):
                continue
            url = raw.get("Url")
            title = raw.get("Title")
            if not isinstance(url, str) or not isinstance(title, str):
                continue
            items.append(
                {
                    "title": title.strip(),
                    "url": url.strip(),
                    "summary": (raw.get("Summary") or raw.get("Snippet") or "")
                    if isinstance(raw.get("Summary") or raw.get("Snippet"), str)
                    else "",
                    "site_name": (raw.get("SiteName") or "")
                    if isinstance(raw.get("SiteName"), str)
                    else "",
                    "auth_info": (raw.get("AuthInfoDes") or "")
                    if isinstance(raw.get("AuthInfoDes"), str)
                    else "",
                }
            )
        return tuple(items)


__all__ = [
    "DOUBAO_WEB_SEARCH_PROVIDER_ID",
    "DOUBAO_WEB_SEARCH_SOURCE_ID",
    "DoubaoWebSearchError",
    "DoubaoWebSearchProvider",
]
