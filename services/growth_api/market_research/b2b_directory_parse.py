"""Public B2B directory page parsing + personal-data redaction.

Reads a fetched public directory page (世界工厂网 / 中国制造网) and extracts
canonical evidence: company name, industry tags, and public corporate channels
(landline / address / website).  Personal contact data (mobile / QQ / email) is
redacted and only its count is retained — never its value, per the data boundary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_QQ_RE = re.compile(r"QQ\s*[:：]\s*\d{5,12}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LANDLINE_RE = re.compile(r"(?<!\d)0\d{2,3}-?\d{7,8}(?!\d)")


@dataclass(frozen=True)
class ParsedB2bDirectory:
    company_name: str
    industry_tags: tuple[str, ...]
    public_contact: tuple[dict, ...]
    removed_contact_count: int


def redact_personal_contact(text: str) -> tuple[str, int]:
    """Remove mobile / QQ / email occurrences; return (redacted text, removed count)."""
    removed = 0
    redacted = _MOBILE_RE.sub("", text)
    removed += len(_MOBILE_RE.findall(text))
    redacted = _QQ_RE.sub("", redacted)
    removed += len(_QQ_RE.findall(text))
    redacted = _EMAIL_RE.sub("", redacted)
    removed += len(_EMAIL_RE.findall(text))
    return redacted, removed


def _industry_tags(text: str) -> tuple[str, ...]:
    # 真实世界工厂网详情页字段为「主　营：」（NBSP 分隔，非「主营产品」）。
    match = re.search(r"主\s*营(?:产品)?\s*[:：]\s*([^。\n]+)", text)
    if not match:
        return ()
    value = match.group(1)
    return tuple(tag for tag in re.split(r"[,，、\s/]+", value) if tag)


def _landlines(text: str) -> tuple[dict, ...]:
    # 同一座机在页面多处出现时去重（保持首次出现顺序）。
    unique = dict.fromkeys(_LANDLINE_RE.findall(text))
    return tuple({"kind": "LANDLINE", "value": number} for number in unique)


def _address(text: str) -> tuple[dict, ...]:
    # 真实详情页字段为「地　址：」（NBSP 分隔）。
    match = re.search(r"(?:公司)?地\s*址\s*[:：]\s*([^\n，,。]+)", text)
    if not match:
        return ()
    return ({"kind": "ADDRESS", "value": match.group(1).strip()},)


def parse_b2b_directory_page(text: str, *, company_name: str) -> ParsedB2bDirectory:
    """Parse a redacted public B2B page into canonical evidence."""
    redacted, removed = redact_personal_contact(text)
    return ParsedB2bDirectory(
        company_name=company_name,
        industry_tags=_industry_tags(redacted),
        public_contact=(*_landlines(redacted), *_address(redacted)),
        removed_contact_count=removed,
    )


__all__ = [
    "ParsedB2bDirectory",
    "redact_personal_contact",
    "parse_b2b_directory_page",
]
