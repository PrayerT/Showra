"""B2B 目录搜索页候选提取（世界工厂网 / 中国制造网）。

从搜索页 HTML 提取候选企业（company_name + 商铺详情页 profile_url），带确定性去噪：
过滤产品标题片段（非企业名）、同行粉末冶金厂，按企业名去重。只读、零副作用。
真实页面结构需用真实数据校准正则（§见 downstream-target-verification-draft.md 原型结果）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

_LEGAL_NAME = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9（）()·&\-]{2,80}"
    r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司)"
)

# <a href="..." ...>企业名</a>（企业名是 anchor 文本，href 是商铺详情页）
_ANCHOR = re.compile(
    r'<a\s[^>]*href="(?P<href>[^"]+)"[^>]*>(?P<text>.*?)</a>',
    re.DOTALL,
)
_TAG = re.compile(r"<[^>]+>")

_GONGCHANG_PROFILE_HOST = "qiye.gongchang.com"
_MADE_IN_CHINA_HOST = "cn.made-in-china.com"
_PROFILE_HOSTS = frozenset({_GONGCHANG_PROFILE_HOST, _MADE_IN_CHINA_HOST})

# 同行粉末冶金厂（自身就是粉末冶金厂，非下游采购方）：企业名含「粉末冶金」
_POWDER_METALLURGY = re.compile(r"粉末冶金")


@dataclass(frozen=True, slots=True)
class B2bSearchCandidate:
    company_name: str
    profile_url: str


def _strip_tags(text: str) -> str:
    return _TAG.sub("", text)


def _extract_legal_name(text: str) -> str | None:
    """Return the full legal name if the anchor text is an exact company name."""
    cleaned = _strip_tags(text).strip()
    match = _LEGAL_NAME.fullmatch(cleaned)
    if match is None:
        return None
    return match.group(0)


def _is_profile_url(href: str) -> bool:
    """True only for a商铺详情页 URL (not the search page or product page)."""
    if not href or len(href) > 2048:
        return False
    try:
        parsed = urlsplit(href)
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname in _PROFILE_HOSTS


def _is_powder_metallurgy_peer(company_name: str) -> bool:
    return _POWDER_METALLURGY.search(company_name) is not None


def parse_b2b_gongchang_search_results(html: str) -> tuple[B2bSearchCandidate, ...]:
    """Extract deduplicated downstream candidates from a B2B search page."""
    candidates: dict[str, B2bSearchCandidate] = {}
    for anchor in _ANCHOR.finditer(html):
        href = anchor.group("href")
        if not _is_profile_url(href):
            continue
        company_name = _extract_legal_name(anchor.group("text"))
        if company_name is None:
            continue
        if _is_powder_metallurgy_peer(company_name):
            continue
        candidates.setdefault(
            company_name,
            B2bSearchCandidate(company_name=company_name, profile_url=href),
        )
    return tuple(candidates.values())


__all__ = [
    "B2bSearchCandidate",
    "parse_b2b_gongchang_search_results",
]
