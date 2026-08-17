"""Browser-rendered fetch for JS-challenged public pages (read-only).

世界工厂网/中国制造网 的搜索页与详情页返回 JS challenge（页面加载中 + 浏览器计算 SHA256），
httpx 直连只能拿到验证页。这里用 headless Chromium 执行页面 JS 后取回渲染内容。
只读：无凭据、无写操作、无客户侧副作用。
"""

from __future__ import annotations

from playwright.sync_api import sync_playwright


def fetch_rendered_html(url: str, *, wait_ms: int = 4000, timeout_ms: int = 30_000) -> str:
    """Return rendered HTML (for anchor/link extraction, e.g. search results)."""
    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
            return page.content()
        finally:
            browser.close()
    finally:
        playwright.stop()


def fetch_rendered_text(url: str, *, wait_ms: int = 4000, timeout_ms: int = 30_000) -> str:
    """Return rendered body text (for field parsing, e.g. profile pages)."""
    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
            return page.inner_text("body")
        finally:
            browser.close()
    finally:
        playwright.stop()


__all__ = ["fetch_rendered_html", "fetch_rendered_text"]
