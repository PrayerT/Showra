"""Small, dependency-free safety helpers for read-only HTTP providers."""

from __future__ import annotations

import html
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from .errors import LiveProviderError, safety_error
from .pii_safety import contains_personal_data, redact_personal_data

_CONTROL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]")
_HTML_TAG = re.compile(r"<[^>]{1,512}>")
_WHITESPACE = re.compile(r"\s+")

_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata.aliyun.com",
        "100.100.100.200",
        "169.254.169.254",
    }
)
_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".home",
    ".lan",
    ".test",
    ".invalid",
)


@dataclass(frozen=True, slots=True)
class SanitizedSearchText:
    value: str | None
    removed_contact_count: int


def sanitize_search_text(value: str, *, max_length: int) -> SanitizedSearchText:
    """Remove markup and direct-contact data from untrusted search metadata."""

    redacted = redact_personal_data(value)
    clean = html.unescape(redacted.value)
    clean = _HTML_TAG.sub(" ", clean)
    clean = "".join(
        " " if ord(character) < 32 or ord(character) == 127 else character for character in clean
    )
    clean = _WHITESPACE.sub(" ", clean).strip()
    if not clean:
        return SanitizedSearchText(value=None, removed_contact_count=redacted.removed_count)
    clean = clean[:max_length].rstrip()
    if not clean or contains_personal_data(clean):
        return SanitizedSearchText(
            value=None,
            removed_contact_count=redacted.removed_count,
        )
    return SanitizedSearchText(value=clean, removed_contact_count=redacted.removed_count)


def validate_public_https_url(value: str, *, max_length: int = 2048) -> str:
    """Return a canonical public HTTPS URL or fail before any source fetch.

    Search result URLs are observations only.  This lexical/IP-literal gate is
    deliberately paired with a no-fetch adapter: a future source-specific
    fetcher must additionally pin DNS answers and revalidate every redirect.
    """

    if not isinstance(value, str) or not value or len(value) > max_length:
        raise safety_error("SOURCE_URL_INVALID", "source URL length is invalid")
    if _CONTROL_OR_SPACE.search(value):
        raise safety_error("SOURCE_URL_INVALID", "source URL contains control or space characters")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise safety_error("SOURCE_URL_INVALID", "source URL authority is invalid") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise safety_error("SOURCE_URL_HTTPS_REQUIRED", "source URL must use HTTPS")
    if parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise safety_error(
            "SOURCE_URL_AUTHORITY_FORBIDDEN",
            "source URL cannot contain credentials or fragments",
        )
    if port not in (None, 443):
        raise safety_error(
            "SOURCE_URL_PORT_FORBIDDEN",
            "source URL must use the default HTTPS port",
        )

    raw_host = parsed.hostname.rstrip(".").lower()
    if not raw_host or raw_host != parsed.hostname.lower():
        raise safety_error("SOURCE_URL_HOST_INVALID", "source URL host is not canonical")
    try:
        host = raw_host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise safety_error("SOURCE_URL_HOST_INVALID", "source URL host is invalid") from exc
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise safety_error("SOURCE_URL_SSRF_BLOCKED", "source URL host is not public")

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host:
            raise safety_error(
                "SOURCE_URL_SSRF_BLOCKED",
                "single-label source hosts are forbidden",
            ) from None
        authority = host
    else:
        if not address.is_global:
            raise safety_error("SOURCE_URL_SSRF_BLOCKED", "source URL IP is not globally routable")
        authority = f"[{host}]" if address.version == 6 else host

    if contains_personal_data(value):
        raise safety_error("SOURCE_URL_PERSONAL_DATA", "source URL contains personal data")

    canonical = urlunsplit(("https", authority, parsed.path, parsed.query, ""))
    if len(canonical) > max_length:
        raise safety_error("SOURCE_URL_INVALID", "canonical source URL is too long")
    return canonical


def require_safe_source_url(value: object) -> str | None:
    """Drop a single unsafe provider result without weakening the page gate."""

    if not isinstance(value, str):
        return None
    try:
        return validate_public_https_url(value)
    except LiveProviderError:
        return None
