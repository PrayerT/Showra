"""B2B directory public-page fetch (世界工厂网 / 中国制造网), fail-closed.

Mirrors providers/spic_public_pdf.py: one frozen host + path, a bounded query
(the search term comes from the frozen research scope), pinned DNS transport,
no login / captcha / redirects, and personal-data redaction downstream.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .errors import safety_error

B2B_GONGCHANG_HOST = "chanpin.gongchang.com"
B2B_GONGCHANG_SEARCH_PATH = "/search.php"
B2B_MADE_IN_CHINA_HOST = "cn.made-in-china.com"

_SEARCH_TERM = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9\-]{1,64}$")


def validate_b2b_search_term(term: str) -> str:
    """Bounded search term: no control chars, no query/path injection, no personal data."""
    value = (term or "").strip()
    if not _SEARCH_TERM.fullmatch(value):
        raise safety_error(
            "B2B_SEARCH_TERM_INVALID", "search term contains forbidden characters"
        )
    return value


def build_b2b_gongchang_search_url(search_term: str) -> str:
    """Canonical allowlisted 世界工厂网 search URL (host + frozen path + bounded kw)."""
    term = validate_b2b_search_term(search_term)
    return urlunsplit(
        ("https", B2B_GONGCHANG_HOST, B2B_GONGCHANG_SEARCH_PATH, urlencode({"kw": term}), "")
    )


def assert_b2b_gongchang_search_url(url: str) -> str:
    """Return the canonical allowlisted search URL, fail-closed on any deviation."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise safety_error("B2B_SEARCH_URL_INVALID", "search URL is invalid")
    if not url.startswith("https://") or any(ord(c) <= 32 for c in url):
        raise safety_error("B2B_SEARCH_URL_INVALID", "search URL is not canonical HTTPS")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise safety_error("B2B_SEARCH_URL_INVALID", "search URL authority is invalid") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != B2B_GONGCHANG_HOST
        or parsed.netloc != B2B_GONGCHANG_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.path != B2B_GONGCHANG_SEARCH_PATH
    ):
        raise safety_error("B2B_SEARCH_URL_NOT_ALLOWLISTED", "search URL is not allowlisted")
    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise safety_error("B2B_SEARCH_QUERY_INVALID", "search query is invalid") from exc
    keys = tuple(key for key, _value in pairs)
    if keys != ("kw",):
        raise safety_error("B2B_SEARCH_QUERY_INVALID", "search query must be exactly kw")
    return build_b2b_gongchang_search_url(dict(pairs)["kw"])


def fetch_b2b_gongchang_search(client: httpx.Client, search_term: str) -> str:
    """GET the allowlisted 世界工厂网 search page and return its text (read-only)."""
    url = build_b2b_gongchang_search_url(search_term)
    response = client.get(url)
    response.raise_for_status()
    return response.text


__all__ = [
    "B2B_GONGCHANG_HOST",
    "B2B_GONGCHANG_SEARCH_PATH",
    "B2B_MADE_IN_CHINA_HOST",
    "assert_b2b_gongchang_search_url",
    "build_b2b_gongchang_search_url",
    "fetch_b2b_gongchang_search",
    "validate_b2b_search_term",
]
