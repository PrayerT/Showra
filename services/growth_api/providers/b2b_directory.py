"""B2B directory public-page fetch (世界工厂网 / 中国制造网), fail-closed.

Mirrors providers/spic_public_pdf.py: one frozen host + path, a bounded query
(the search term comes from the frozen research scope), pinned DNS transport,
no login / captcha / redirects, and personal-data redaction downstream.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import Field, StrictInt

from .contracts import AwareDatetime, ContentHash, Identifier, StrictProviderDTO
from .errors import safety_error
from .live_source_fetch_contracts import ExactHostnameText, HttpsUrlText
from .network_egress import build_pinned_httpx_transport
from .pii_safety import redact_personal_data

B2B_GONGCHANG_HOST = "chanpin.gongchang.com"
B2B_GONGCHANG_SEARCH_PATH = "/search.php"
B2B_GONGCHANG_PROFILE_HOST = "qiye.gongchang.com"
B2B_MADE_IN_CHINA_HOST = "cn.made-in-china.com"
_B2B_PROFILE_HOSTS = frozenset({B2B_GONGCHANG_PROFILE_HOST, B2B_MADE_IN_CHINA_HOST})

_SEARCH_TERM = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9\-]{1,64}$")


def validate_b2b_search_term(term: str) -> str:
    """Bounded search term: no control chars, no query/path injection, no personal data."""
    value = (term or "").strip()
    if not _SEARCH_TERM.fullmatch(value):
        raise safety_error("B2B_SEARCH_TERM_INVALID", "search term contains forbidden characters")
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


def assert_b2b_profile_url(url: str) -> str:
    """Return the canonical allowlisted B2B profile page URL, fail-closed on deviation."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise safety_error("B2B_PROFILE_URL_INVALID", "profile URL is invalid")
    if not url.startswith("https://") or any(ord(c) <= 32 for c in url):
        raise safety_error("B2B_PROFILE_URL_INVALID", "profile URL is not canonical HTTPS")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise safety_error("B2B_PROFILE_URL_INVALID", "profile URL authority is invalid") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _B2B_PROFILE_HOSTS
        or parsed.netloc != parsed.hostname
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not parsed.path
    ):
        raise safety_error("B2B_PROFILE_URL_NOT_ALLOWLISTED", "profile URL is not allowlisted")
    return url


def fetch_b2b_directory_profile(client: httpx.Client, profile_url: str) -> str:
    """GET an allowlisted B2B directory profile page and return its text (read-only)."""
    url = assert_b2b_profile_url(profile_url)
    response = client.get(url)
    response.raise_for_status()
    return response.text


__all__ = [
    "B2B_GONGCHANG_HOST",
    "B2B_GONGCHANG_PROFILE_HOST",
    "B2B_GONGCHANG_SEARCH_PATH",
    "B2B_MADE_IN_CHINA_HOST",
    "assert_b2b_gongchang_search_url",
    "assert_b2b_profile_url",
    "build_b2b_gongchang_search_url",
    "fetch_b2b_directory_profile",
    "fetch_b2b_gongchang_search",
    "validate_b2b_search_term",
]


B2B_DIRECTORY_PROVIDER_ID = "b2b-directory-public-page-v1"


class B2bDirectorySnapshot(StrictProviderDTO):
    """A fetched + redacted public B2B directory page (HTML), zero personal data."""

    provider_id: Identifier
    source_uri: HttpsUrlText
    source_host: ExactHostnameText
    fetched_at: AwareDatetime
    content_hash: ContentHash
    sanitized_text: str = Field(max_length=200_000)
    removed_personal_data_count: StrictInt = Field(ge=0)
    persisted_personal_data: Literal[False] = False
    customer_side_effects: Literal[False] = False


class B2bDirectoryProvider:
    """Bounded read-only B2B directory search provider (pinned DNS + fail-closed route)."""

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(
            transport=transport or build_pinned_httpx_transport(),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, connect=10.0),
        )

    def fetch_search(
        self, search_term: str, *, now: datetime | None = None
    ) -> B2bDirectorySnapshot:
        """GET the allowlisted search page and return a redacted snapshot."""
        url = build_b2b_gongchang_search_url(search_term)
        response = self._client.get(url)
        response.raise_for_status()
        text = response.text
        redacted = redact_personal_data(text)
        fetched_at = now or datetime.now(UTC)
        return B2bDirectorySnapshot(
            provider_id=B2B_DIRECTORY_PROVIDER_ID,
            source_uri=url,
            source_host=B2B_GONGCHANG_HOST,
            fetched_at=fetched_at,
            content_hash="sha256:" + hashlib.sha256(text.encode()).hexdigest(),
            sanitized_text=redacted.value,
            removed_personal_data_count=redacted.removed_count,
        )

    def fetch_profile(
        self, profile_url: str, *, now: datetime | None = None
    ) -> B2bDirectorySnapshot:
        """GET an allowlisted profile page and return a redacted snapshot."""
        url = assert_b2b_profile_url(profile_url)
        response = self._client.get(url)
        response.raise_for_status()
        text = response.text
        redacted = redact_personal_data(text)
        fetched_at = now or datetime.now(UTC)
        return B2bDirectorySnapshot(
            provider_id=B2B_DIRECTORY_PROVIDER_ID,
            source_uri=url,
            source_host=urlsplit(url).hostname or "",
            fetched_at=fetched_at,
            content_hash="sha256:" + hashlib.sha256(text.encode()).hexdigest(),
            sanitized_text=redacted.value,
            removed_personal_data_count=redacted.removed_count,
        )

    def close(self) -> None:
        self._client.close()


__all__ = [
    "B2B_GONGCHANG_HOST",
    "B2B_GONGCHANG_SEARCH_PATH",
    "B2B_MADE_IN_CHINA_HOST",
    "B2B_DIRECTORY_PROVIDER_ID",
    "B2bDirectoryProvider",
    "B2bDirectorySnapshot",
    "assert_b2b_gongchang_search_url",
    "build_b2b_gongchang_search_url",
    "fetch_b2b_gongchang_search",
    "validate_b2b_search_term",
]
