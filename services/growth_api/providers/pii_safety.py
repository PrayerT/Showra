"""Deterministic personal-data gates for LIVE read-only providers.

The helpers in this module deliberately prefer false-positive redaction over
letting contact data enter a provider DTO, stable hash projection, Temporal
history, or PostgreSQL.  They are dependency-free so every provider adapter
can apply the same gate before constructing its versioned contract objects.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlsplit

_MAX_DECODE_ROUNDS = 8
_REDACTION = "[已移除个人数据]"
_HTML_TAG = re.compile(r"<[^>]{1,512}>")

_EMAIL = re.compile(
    r"(?i)(?<![\w.+-])[\w.!#$%&'*+/=?^`{|}~-]+\s*@\s*"
    r"(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\s*\.\s*)+[A-Z]{2,63}"
)
_OBFUSCATED_EMAIL = re.compile(
    r"(?i)(?<![\w.+-])[A-Z0-9._%+-]+\s*(?:\[at\]|\(at\)|\sat\s)\s*"
    r"[A-Z0-9-]+(?:\s*(?:\[dot\]|\(dot\)|\sdot\s)\s*[A-Z0-9-]+)+"
)
_CN_CITIZEN_ID = re.compile(
    r"(?<![A-Z0-9])\d{6}(?:18|19|20)\d{2}"
    r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dX](?![A-Z0-9])",
    re.IGNORECASE,
)
_WECHAT = re.compile(
    r"(?i)(?:微信(?:号|号码)?|wechat(?:\s*id)?|weixin|wx)"
    r"\s*[:：=]?\s*[A-Z][-_A-Z0-9]{5,19}"
)
_QQ = re.compile(r"(?i)(?:腾讯\s*)?QQ(?:号|号码)?\s*[:：=]?\s*[1-9]\d{4,11}")
_CONTACT_PERSON = re.compile(
    r"(?i)(?:联系人|联络人|经办人|contact(?:\s+person)?)\s*[:：=]?\s*"
    r"(?:[\u3400-\u9fff·]{2,8}|[A-Z][A-Z .'-]{1,48})"
)
_SENSITIVE_PERSON_ROLE = re.compile(
    r"(?i)(?:项目负责人|项目经理|监督联系人|法定代表人|法人代表|"
    r"授权代表|委托代理人|代理联系人|招标代理联系人|采购代理联系人|"
    r"采购人代表|招标人代表|监督人|责任人|负责人|"
    r"project\s+manager|project\s+lead|legal\s+representative|authorized\s+representative)"
    r"\s*[:：=\-—–]?\s*"
    r"(?:[\u3400-\u9fff·]{2,8}|[A-Z][A-Z .'-]{1,48})"
)
_LABELLED_PHONE = re.compile(
    r"(?i)(?:联系电话|联系手机|手机号|手机号码|固定电话|座机|电话|"
    r"tel(?:ephone)?|mobile|phone)\s*[:：=]?\s*"
    r"(?:\+?\d[\d\s().-]{5,24}\d)"
)
_CN_MOBILE = re.compile(r"(?<!\d)(?:(?:\+?86|0086)[\s().-]*)?1[3-9](?:[\s().-]*\d){9}(?!\d)")
_CN_FIXED_PHONE = re.compile(
    r"(?<!\d)(?:(?:\+?86|0086)[\s().-]*)?0\d{2,3}[\s().-]*\d{7,8}"
    r"(?:[\s-]*(?:转|ext\.?)\s*\d{1,6})?(?!\d)",
    re.IGNORECASE,
)
_SERVICE_PHONE = re.compile(r"(?<!\d)(?:400|800)[\s.-]*\d{3}[\s.-]*\d{4}(?!\d)")
_INTERNATIONAL_PHONE = re.compile(r"(?<![\w])(?:\+|00)\d{1,3}(?:[\s().-]*\d){6,14}(?!\d)")
_PARENTHESIZED_PHONE = re.compile(r"(?<![\w])\(\d{2,4}\)[\s.-]*(?:\d[\s.-]*){6,11}\d(?!\d)")
_CONTACT_LABEL = re.compile(
    r"(?i)(?:联系人|联络人|经办人|contact(?:\s+person)?|"
    r"联系电话|联系手机|手机号|手机号码|固定电话|座机|电话|"
    r"tel(?:ephone)?|mobile|phone|微信(?:号|号码)?|"
    r"wechat(?:\s*id)?|weixin|QQ(?:号|号码)?)\s*[:：=]?"
)

_PERSONAL_DATA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EMAIL", _EMAIL),
    ("OBFUSCATED_EMAIL", _OBFUSCATED_EMAIL),
    ("CN_CITIZEN_ID", _CN_CITIZEN_ID),
    ("WECHAT", _WECHAT),
    ("QQ", _QQ),
    ("CONTACT_PERSON", _CONTACT_PERSON),
    ("SENSITIVE_PERSON_ROLE", _SENSITIVE_PERSON_ROLE),
    ("LABELLED_PHONE", _LABELLED_PHONE),
    ("CN_MOBILE", _CN_MOBILE),
    ("CN_FIXED_PHONE", _CN_FIXED_PHONE),
    ("SERVICE_PHONE", _SERVICE_PHONE),
    ("INTERNATIONAL_PHONE", _INTERNATIONAL_PHONE),
    ("PARENTHESIZED_PHONE", _PARENTHESIZED_PHONE),
    ("CONTACT_LABEL", _CONTACT_LABEL),
)

_USCC_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_VALUES = {character: index for index, character in enumerate(_USCC_ALPHABET)}
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
_USCC_PATTERN = re.compile(rf"^[{_USCC_ALPHABET}]{{18}}$")
_UUID_V4_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
_UUID_IDENTIFIER_COMPONENT = re.compile(
    rf"(?<![0-9a-f]){_UUID_V4_PATTERN}(?![0-9a-f])",
    re.IGNORECASE,
)
_SAFE_OPAQUE_IDENTIFIER = re.compile(
    r"^(?:"
    r"dss1:[a-f0-9]{24}:[A-Za-z0-9_-]{43}|"
    r"(?:dashdoc|dashcandidate|dashnotice):[a-f0-9]{64}|"
    r"dbso1:[a-f0-9]{24}:[A-Za-z0-9_-]{43}|"
    r"(?:doubaoaccountdoc|doubaoaccount|doubaoaccountnotice):[a-f0-9]{64}|"
    rf"cninfo-no-result-(?:study|admission):{_UUID_V4_PATTERN}:[a-f0-9]{{64}}|"
    rf"cninfo-no-result-successor:{_UUID_V4_PATTERN}:[a-f0-9]{{64}}|"
    r"[a-f0-9]{32}|[a-f0-9]{40}|[a-f0-9]{64}|sha256:[a-f0-9]{64}|hmac-sha256:[a-f0-9]{64}|"
    rf"{_UUID_V4_PATTERN}|source-fetch-request:{_UUID_V4_PATTERN}"
    r")$"
)
_PHONE_CATEGORIES = frozenset(
    {
        "CN_MOBILE",
        "CN_FIXED_PHONE",
        "SERVICE_PHONE",
        "INTERNATIONAL_PHONE",
        "PARENTHESIZED_PHONE",
    }
)


@dataclass(frozen=True, slots=True)
class PersonalDataRedaction:
    value: str
    removed_count: int
    categories: tuple[str, ...]


def normalized_personal_data_view(value: str) -> str:
    """Decode common concealment layers into one bounded scan-only view."""

    normalized = unicodedata.normalize("NFKC", value)
    for _ in range(_MAX_DECODE_ROUNDS):
        decoded = unicodedata.normalize("NFKC", html.unescape(unquote(normalized)))
        decoded = _HTML_TAG.sub("", decoded)
        decoded = "".join(
            character
            for character in decoded
            if not unicodedata.category(character).startswith("C")
        )
        if decoded == normalized:
            break
        normalized = decoded
    return normalized


def redact_personal_data(value: str) -> PersonalDataRedaction:
    """Return a normalized value in which supported personal data is removed."""

    clean = normalized_personal_data_view(value)
    removed = 0
    categories: list[str] = []
    for category, pattern in _PERSONAL_DATA_PATTERNS:
        clean, count = pattern.subn(f" {_REDACTION} ", clean)
        if count:
            removed += count
            categories.append(category)
    return PersonalDataRedaction(
        value=clean,
        removed_count=removed,
        categories=tuple(categories),
    )


def contains_personal_data(value: str) -> bool:
    """Return whether text contains supported personal/contact data."""

    return redact_personal_data(value).removed_count > 0


def contains_personal_data_in_identifier(value: str) -> bool:
    """PII check for identifiers with exact, auditable opaque-token exemptions."""

    if _SAFE_OPAQUE_IDENTIFIER.fullmatch(value):
        return False
    # UUID components are server-owned opaque identifiers.  Scan every other
    # component normally so a phone number next to a UUID remains blocked,
    # while random UUID digits cannot intermittently look like a phone number.
    scan_value = _UUID_IDENTIFIER_COMPONENT.sub("uuid", value)
    categories = set(redact_personal_data(scan_value).categories)
    return bool(categories - _PHONE_CATEGORIES - {"CONTACT_LABEL"}) or bool(
        categories & _PHONE_CATEGORIES
    )


def contains_personal_data_in_url(value: str) -> bool:
    """Inspect decoded URL components without mistaking a safe hex document ID for PII."""

    try:
        parsed = urlsplit(value)
        query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    except ValueError:
        return True
    components = (
        parsed.hostname or "",
        *unquote(parsed.path).split("/"),
        *(item for pair in query_pairs for item in pair),
        unquote(parsed.fragment),
    )
    return any(
        component and contains_personal_data_in_identifier(component) for component in components
    )


def is_valid_cn_unified_social_credit_code(value: str) -> bool:
    """Validate the 18-character PRC USCC charset and MOD 31 check digit."""

    candidate = unicodedata.normalize("NFKC", value).strip().upper()
    if not _USCC_PATTERN.fullmatch(candidate) or contains_personal_data(candidate):
        return False
    total = sum(
        _USCC_VALUES[character] * weight
        for character, weight in zip(candidate[:17], _USCC_WEIGHTS, strict=True)
    )
    expected = _USCC_ALPHABET[(31 - total % 31) % 31]
    return candidate[-1] == expected
