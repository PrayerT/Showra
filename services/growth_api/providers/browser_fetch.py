"""Browser-rendered fetch for JS-challenged public pages (read-only).

世界工厂网/中国制造网 的搜索页与详情页返回 JS challenge（页面加载中 + 浏览器计算 SHA256），
httpx 直连只能拿到验证页。这里用 headless Chromium 执行页面 JS 后取回渲染内容。
只读：无凭据、无写操作、无客户侧副作用。
"""

from __future__ import annotations

from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from .errors import safety_error
from .http_safety import validate_public_https_url
from .network_egress import resolve_and_pin_https_host

_MAX_RENDERED_BYTES = 2_000_000
_BLOCKED_RESOURCE_TYPES = {"font", "image", "media"}


def _fetch_rendered(
    url: str,
    *,
    wait_ms: int,
    timeout_ms: int,
    body_text: bool,
) -> str:
    canonical = validate_public_https_url(url)
    host = urlsplit(canonical).hostname
    if host is None:
        raise safety_error("BROWSER_FETCH_HOST_INVALID", "browser target has no host")
    pinned = resolve_and_pin_https_host(host)
    blocked_reason: list[str] = []

    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(
            headless=True,
            args=[f"--host-resolver-rules=MAP {host} {pinned[0]},EXCLUDE localhost"],
        )
        try:
            context = browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                service_workers="block",
            )

            def admit_request(route) -> None:
                request = route.request
                try:
                    request_url = validate_public_https_url(request.url)
                    request_host = urlsplit(request_url).hostname
                    if request_host != host or request.method not in {"GET", "HEAD"}:
                        raise ValueError("request escaped the read-only host fence")
                    if request.resource_type in _BLOCKED_RESOURCE_TYPES:
                        route.abort("blockedbyclient")
                    else:
                        route.continue_()
                except Exception:
                    blocked_reason.append("BROWSER_FETCH_SUBREQUEST_BLOCKED")
                    route.abort("blockedbyclient")

            context.route("**/*", admit_request)
            page = context.new_page()
            response = page.goto(canonical, wait_until="domcontentloaded", timeout=timeout_ms)
            if response is None or response.status != 200:
                raise safety_error(
                    "BROWSER_FETCH_RESPONSE_INVALID",
                    "browser target did not return HTTP 200",
                )
            if urlsplit(validate_public_https_url(page.url)).hostname != host:
                raise safety_error(
                    "BROWSER_FETCH_CROSS_HOST_REDIRECT_BLOCKED",
                    "browser target redirected to another host",
                )
            page.wait_for_timeout(wait_ms)
            if blocked_reason:
                raise safety_error(blocked_reason[0], "browser subrequest escaped the read fence")
            rendered = page.inner_text("body") if body_text else page.content()
            if len(rendered.encode()) > _MAX_RENDERED_BYTES:
                raise safety_error(
                    "BROWSER_FETCH_RESPONSE_TOO_LARGE",
                    "rendered browser response exceeded the byte limit",
                )
            context.clear_cookies()
            return rendered
        finally:
            browser.close()
    finally:
        playwright.stop()


def fetch_rendered_html(url: str, *, wait_ms: int = 4000, timeout_ms: int = 30_000) -> str:
    """Return rendered HTML (for anchor/link extraction, e.g. search results)."""
    return _fetch_rendered(
        url,
        wait_ms=wait_ms,
        timeout_ms=timeout_ms,
        body_text=False,
    )


def fetch_rendered_text(url: str, *, wait_ms: int = 4000, timeout_ms: int = 30_000) -> str:
    """Return rendered body text (for field parsing, e.g. profile pages)."""
    return _fetch_rendered(
        url,
        wait_ms=wait_ms,
        timeout_ms=timeout_ms,
        body_text=True,
    )


__all__ = ["fetch_rendered_html", "fetch_rendered_text"]
