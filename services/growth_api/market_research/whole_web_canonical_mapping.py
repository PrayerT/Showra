"""Whole-web discovery bundle -> canonical persistence DTO mapping (出页 helper)."""

from __future__ import annotations

import re

_LEGAL_NAME_HEAD = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9（）()·&\-]{2,40}"
    r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)"
)


def extract_legal_name_from_sanitized_text(sanitized_text: str) -> str | None:
    """Recover the full corporate legal name from the head of the PDF text."""

    text = sanitized_text.strip()
    match = _LEGAL_NAME_HEAD.match(text)
    if match is None:
        return None
    name = match.group(0).strip()
    if len(name) < 4:
        return None
    return name


__all__ = ["extract_legal_name_from_sanitized_text"]
