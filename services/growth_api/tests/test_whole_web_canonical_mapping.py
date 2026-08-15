"""whole-web canonical mapping helper tests (full legal name recovery)."""

from __future__ import annotations

import pytest

from market_research.whole_web_canonical_mapping import (
    extract_legal_name_from_sanitized_text,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        (
            "湖南美湖智造股份有限公司 2025 年半年度报告全文",
            "湖南美湖智造股份有限公司",
        ),
        (
            "扬州海昌新材股份有限公司 2023 年半年度报告全文",
            "扬州海昌新材股份有限公司",
        ),
        ("粉末冶金内外转子组件采购公告 公告编号 x", None),
        ("", None),
    ),
)
def test_extract_legal_name_from_sanitized_text(text: str, expected: str | None) -> None:
    assert extract_legal_name_from_sanitized_text(text) == expected


__all__ = []
