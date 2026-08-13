"""Pure, fail-closed extraction of canonical company and demand facts.

The functions in this module never perform I/O and never accept caller-owned
business facts.  They derive a bounded projection from a receipt-verified
snapshot plus the immutable candidate and SearchRun documents.  A missing or
ambiguous label is a blocker, not an invitation for an Agent to fill a gap.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from growth_runtime.journey_contracts import canonical_payload_hash
from market_research.models import BuyerSignalType
from providers.pii_safety import is_valid_cn_unified_social_credit_code

from .live_research_identity_signal_contracts import (
    CANONICAL_BUYER_SIGNAL_EXTRACTION_RULE_V1,
    CANONICAL_BUYER_SIGNAL_FRESHNESS_POLICY_V1,
    CANONICAL_IDENTITY_EXTRACTION_RULE_V1,
    CanonicalBuyerSignalFactsV1,
    CanonicalFactSpanV1,
    CanonicalRegistryIdentityFactsV1,
)

_CHINA_TZ = ZoneInfo("Asia/Shanghai")
_USCC_PATTERN = r"[0-9A-HJ-NPQRTUWXY]{18}"
_DOMAIN_PATTERN = (
    r"(?:https://)?"
    r"(?P<value>(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(?:/)?"
)
_DATE_VALUE_PATTERN = (
    r"(?P<year>20[0-9]{2})\s*(?:[-/.年])\s*"
    r"(?P<month>1[0-2]|0?[1-9])\s*(?:[-/.月])\s*"
    r"(?P<day>3[01]|[12][0-9]|0?[1-9])\s*日?"
)

_REGION_TOKENS: dict[str, tuple[str, ...]] = {
    "CN-AH": ("安徽省", "安徽"),
    "CN-BJ": ("北京市", "北京"),
    "CN-CQ": ("重庆市", "重庆"),
    "CN-FJ": ("福建省", "福建"),
    "CN-GD": ("广东省", "广东"),
    "CN-GS": ("甘肃省", "甘肃"),
    "CN-GX": ("广西壮族自治区", "广西"),
    "CN-GZ": ("贵州省", "贵州"),
    "CN-HA": ("河南省", "河南"),
    "CN-HB": ("湖北省", "湖北"),
    "CN-HE": ("河北省", "河北"),
    "CN-HI": ("海南省", "海南"),
    "CN-HK": ("香港特别行政区", "香港"),
    "CN-HL": ("黑龙江省", "黑龙江"),
    "CN-HN": ("湖南省", "湖南"),
    "CN-JL": ("吉林省", "吉林"),
    "CN-JS": ("江苏省", "江苏"),
    "CN-JX": ("江西省", "江西"),
    "CN-LN": ("辽宁省", "辽宁"),
    "CN-MO": ("澳门特别行政区", "澳门"),
    "CN-NM": ("内蒙古自治区", "内蒙古"),
    "CN-NX": ("宁夏回族自治区", "宁夏"),
    "CN-QH": ("青海省", "青海"),
    "CN-SC": ("四川省", "四川"),
    "CN-SD": ("山东省", "山东"),
    "CN-SH": ("上海市", "上海"),
    "CN-SN": ("陕西省", "陕西"),
    "CN-SX": ("山西省", "山西"),
    "CN-TJ": ("天津市", "天津"),
    "CN-TW": ("台湾省", "台湾"),
    "CN-XJ": ("新疆维吾尔自治区", "新疆"),
    "CN-XZ": ("西藏自治区", "西藏"),
    "CN-YN": ("云南省", "云南"),
    "CN-ZJ": ("浙江省", "浙江"),
}

_ACTIVE_STATUS_TERMS = ("存续", "在业", "开业", "正常", "ACTIVE")
_INACTIVE_STATUS_TERMS = ("注销", "吊销", "撤销", "迁出", "停业", "INACTIVE")

_SIGNAL_PATTERNS: dict[str, re.Pattern[str]] = {
    BuyerSignalType.PUBLIC_RFQ: re.compile(r"询价公告|询比公告|公开询价|\bRFQ\b", re.I),
    BuyerSignalType.PUBLIC_TENDER: re.compile(r"招标公告|投标邀请|公开招标"),
    BuyerSignalType.SUPPLIER_RECRUITMENT: re.compile(
        r"供应商招募|供应商征集|供应商入库|供应商招选"
    ),
    BuyerSignalType.PROCUREMENT_NOTICE: re.compile(r"采购公告|采购需求|采购项目"),
}
_SIGNAL_TTL_DAYS = {
    BuyerSignalType.PUBLIC_RFQ: 30,
    BuyerSignalType.PUBLIC_TENDER: 60,
    BuyerSignalType.SUPPLIER_RECRUITMENT: 90,
    BuyerSignalType.PROCUREMENT_NOTICE: 45,
}
_INACTIVE_SIGNAL_PATTERN = re.compile(
    r"终止公告|中止公告|暂停公告|流标公告|废标公告|采购终止|项目终止|已终止|已截止|已结束"
)


class IdentitySignalExtractionBlocked(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class CanonicalSnapshotTextV1:
    snapshot_ref: str
    snapshot_hash: str
    content_hash: str
    sanitized_text: str
    captured_at: datetime


@dataclass(frozen=True, slots=True)
class CanonicalCandidateProjectionV1:
    legal_name_hint: str
    jurisdiction_hint: str
    registration_identifier_hint: str
    official_domain_hint: str
    notice_identifier: str
    buyer_signal_type_hint: str
    published_at_hint: datetime | None


@dataclass(frozen=True, slots=True)
class CanonicalResearchScopeV1:
    product_terms: tuple[str, ...]
    application_terms: tuple[str, ...]
    published_after: datetime | None
    published_before: datetime | None


def _text_hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _span(field_code: str, match: re.Match[str], *, group: str = "value") -> CanonicalFactSpanV1:
    start, end = match.span(group)
    return CanonicalFactSpanV1(
        field_code=field_code,
        start_offset=start,
        end_offset=end,
        text_hash=_text_hash(match.string[start:end]),
    )


def _single_match(pattern: re.Pattern[str], text: str, *, code: str) -> re.Match[str]:
    matches = tuple(pattern.finditer(text))
    if not matches:
        raise IdentitySignalExtractionBlocked(f"{code}_MISSING")
    values = {match.group("value") for match in matches}
    if len(values) != 1:
        raise IdentitySignalExtractionBlocked(f"{code}_AMBIGUOUS")
    return matches[0]


def _normalized_domain(value: str) -> str:
    candidate = unicodedata.normalize("NFKC", value).strip().lower().rstrip("./")
    if "://" in candidate:
        candidate = candidate.split("://", 1)[1].split("/", 1)[0]
    try:
        candidate = candidate.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise IdentitySignalExtractionBlocked("OFFICIAL_DOMAIN_INVALID") from error
    if not candidate or "." not in candidate or len(candidate) > 253:
        raise IdentitySignalExtractionBlocked("OFFICIAL_DOMAIN_INVALID")
    return candidate


def _identity_facts_hash(facts: dict[str, object]) -> str:
    return canonical_payload_hash(
        {
            "schema_version": "showra.growth.canonical-registry-identity-facts.v1",
            **facts,
        }
    )


def extract_registry_identity_facts_v1(
    *,
    snapshot: CanonicalSnapshotTextV1,
    candidate: CanonicalCandidateProjectionV1,
) -> CanonicalRegistryIdentityFactsV1:
    """Extract one complete identity only from explicit registry labels."""

    text = snapshot.sanitized_text
    if not text or len(text) > 200_000 or _text_hash(text) == "sha256:" + "0" * 64:
        raise IdentitySignalExtractionBlocked("REGISTRY_TEXT_INVALID")
    legal_name = unicodedata.normalize("NFKC", candidate.legal_name_hint).strip()
    if not legal_name:
        raise IdentitySignalExtractionBlocked("LEGAL_NAME_HINT_MISSING")
    legal_pattern = re.compile(
        rf"(?:企业名称|公司名称|中文名称|法定名称)\s*[:：]\s*"
        rf"(?P<value>{re.escape(legal_name)})(?=$|[\s,，;；])"
    )
    legal_match = _single_match(legal_pattern, text, code="LEGAL_NAME_REGISTRY_LABEL")

    registration_hint = (
        unicodedata.normalize("NFKC", candidate.registration_identifier_hint).strip().upper()
    )
    registration_pattern = re.compile(
        rf"(?:统一社会信用代码(?:/注册号)?|注册号)\s*[:：]\s*"
        rf"(?P<value>{_USCC_PATTERN})(?=$|[\s,，;；])"
    )
    registration_match = _single_match(
        registration_pattern,
        text,
        code="REGISTRATION_IDENTIFIER_REGISTRY_LABEL",
    )
    registration_identifier = registration_match.group("value").upper()
    if not is_valid_cn_unified_social_credit_code(registration_identifier):
        raise IdentitySignalExtractionBlocked("REGISTRATION_IDENTIFIER_INVALID")
    if registration_hint and registration_hint != registration_identifier:
        raise IdentitySignalExtractionBlocked("REGISTRATION_IDENTIFIER_HINT_CONFLICT")

    address_pattern = re.compile(
        r"(?:注册地址|企业住所|公司住所|住所|注册地)\s*[:：]\s*"
        r"(?P<value>[^\n\r；;]{2,180})"
    )
    address_match = _single_match(address_pattern, text, code="REGISTERED_ADDRESS_LABEL")
    address = address_match.group("value")
    matched_regions = {
        region
        for region, tokens in _REGION_TOKENS.items()
        if any(token in address for token in tokens)
    }
    if len(matched_regions) != 1:
        raise IdentitySignalExtractionBlocked("REGISTERED_REGION_AMBIGUOUS")
    jurisdiction = matched_regions.pop()
    if candidate.jurisdiction_hint.strip().upper() != jurisdiction:
        raise IdentitySignalExtractionBlocked("REGISTERED_REGION_HINT_CONFLICT")

    status_pattern = re.compile(
        r"(?:登记状态|经营状态|企业状态|存续状态)\s*[:：]\s*"
        rf"(?P<value>{'|'.join((*_ACTIVE_STATUS_TERMS, *_INACTIVE_STATUS_TERMS))})"
        r"(?=$|[\s,，;；(（])",
        re.I,
    )
    status_match = _single_match(status_pattern, text, code="OPERATING_STATUS_REGISTRY_LABEL")
    status_value = status_match.group("value").upper()
    if status_value in {value.upper() for value in _ACTIVE_STATUS_TERMS}:
        operating_status = "ACTIVE"
    elif status_value in {value.upper() for value in _INACTIVE_STATUS_TERMS}:
        operating_status = "INACTIVE"
    else:  # pragma: no cover - regex and mapping are intentionally closed together
        raise IdentitySignalExtractionBlocked("OPERATING_STATUS_UNSUPPORTED")

    domain_pattern = re.compile(
        rf"(?:^|[\n\r])\s*(?:官方网站|公司官网|官网|公司网址|网址|网站)"
        rf"\s*[:：]\s*{_DOMAIN_PATTERN}",
        re.I,
    )
    domain_match = _single_match(domain_pattern, text, code="OFFICIAL_DOMAIN_REGISTRY_LABEL")
    official_domain = _normalized_domain(domain_match.group("value"))
    domain_hint = (
        _normalized_domain(candidate.official_domain_hint)
        if candidate.official_domain_hint
        else None
    )
    if domain_hint is not None and domain_hint != official_domain:
        raise IdentitySignalExtractionBlocked("OFFICIAL_DOMAIN_HINT_CONFLICT")

    region_token = next(token for token in _REGION_TOKENS[jurisdiction] if token in address)
    region_start = address_match.start("value") + address.index(region_token)
    spans = (
        _span("LEGAL_NAME", legal_match),
        _span("REGISTRATION_IDENTIFIER", registration_match),
        CanonicalFactSpanV1(
            field_code="REGISTERED_REGION",
            start_offset=region_start,
            end_offset=region_start + len(region_token),
            text_hash=_text_hash(region_token),
        ),
        _span("OPERATING_STATUS", status_match),
        _span("OFFICIAL_DOMAIN", domain_match),
    )
    facts_document = {
        "rule_version": CANONICAL_IDENTITY_EXTRACTION_RULE_V1,
        "evidence_snapshot_ref": snapshot.snapshot_ref,
        "evidence_snapshot_hash": snapshot.snapshot_hash,
        "evidence_content_hash": snapshot.content_hash,
        "legal_name": legal_name,
        "jurisdiction": jurisdiction,
        "registration_identifier": registration_identifier,
        "official_domain": official_domain,
        "operating_status": operating_status,
        "spans": [span.model_dump(mode="json") for span in spans],
    }
    return CanonicalRegistryIdentityFactsV1(
        **facts_document,
        facts_hash=_identity_facts_hash(facts_document),
    )


def _date_match(
    pattern: re.Pattern[str],
    text: str,
    *,
    code: str,
) -> tuple[datetime, re.Match[str]]:
    match = _single_match(pattern, text, code=code)
    try:
        day = datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            tzinfo=_CHINA_TZ,
        )
    except ValueError as error:
        raise IdentitySignalExtractionBlocked(f"{code}_INVALID") from error
    return day.astimezone(UTC), match


def _term_span(
    text: str,
    terms: tuple[str, ...],
    *,
    field_code: str,
) -> tuple[str, CanonicalFactSpanV1]:
    matches: list[tuple[str, int]] = []
    for raw_term in terms:
        term = unicodedata.normalize("NFKC", raw_term).strip()
        if not term:
            continue
        # Evidence spans are offsets into the exact committed text.  Do not
        # search a normalized shadow string whose code-point count may differ.
        start = text.find(term)
        if start >= 0:
            matches.append((term, start))
    unique_terms = tuple(dict.fromkeys(item[0] for item in matches))
    if not unique_terms:
        raise IdentitySignalExtractionBlocked(f"{field_code}_MISSING")
    # Matching the most specific frozen term avoids a generic term silently
    # replacing a more precise product/application phrase.
    selected = sorted(unique_terms, key=lambda value: (-len(value), value))[0]
    start = next(offset for value, offset in matches if value == selected)
    return selected, CanonicalFactSpanV1(
        field_code=field_code,
        start_offset=start,
        end_offset=start + len(selected),
        text_hash=_text_hash(text[start : start + len(selected)]),
    )


def _buyer_signal_facts_hash(facts: dict[str, object]) -> str:
    return canonical_payload_hash(
        {
            "schema_version": "showra.growth.canonical-buyer-signal-facts.v1",
            **facts,
        }
    )


def extract_buyer_signal_facts_v1(
    *,
    snapshot: CanonicalSnapshotTextV1,
    candidate: CanonicalCandidateProjectionV1,
    identity: CanonicalRegistryIdentityFactsV1,
    scope: CanonicalResearchScopeV1,
    evaluated_at: datetime,
) -> CanonicalBuyerSignalFactsV1:
    """Extract one current, product-scoped public procurement signal."""

    if evaluated_at.tzinfo is None:
        raise IdentitySignalExtractionBlocked("EVALUATED_AT_MUST_BE_AWARE")
    evaluated_at = evaluated_at.astimezone(UTC)
    text = snapshot.sanitized_text
    buyer_pattern = re.compile(
        rf"(?:采购人|招标人|采购单位|需求单位|项目单位|征集人)\s*[:：]\s*"
        rf"(?P<value>{re.escape(identity.legal_name)})(?=$|[\s,，;；])"
    )
    buyer_match = _single_match(buyer_pattern, text, code="BUYER_LEGAL_ENTITY_LABEL")

    specific_matches = {
        code: pattern.search(text)
        for code, pattern in _SIGNAL_PATTERNS.items()
        if code != BuyerSignalType.PROCUREMENT_NOTICE and pattern.search(text) is not None
    }
    if len(specific_matches) > 1:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_TYPE_AMBIGUOUS")
    if specific_matches:
        signal_type, signal_match = next(iter(specific_matches.items()))
    else:
        signal_type = BuyerSignalType.PROCUREMENT_NOTICE
        signal_match = _SIGNAL_PATTERNS[signal_type].search(text)
    if signal_match is None:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_TYPE_LABEL_MISSING")
    candidate_signal_type = candidate.buyer_signal_type_hint
    if candidate_signal_type not in ("", BuyerSignalType.UNKNOWN, signal_type):
        if candidate_signal_type in _SIGNAL_PATTERNS:
            raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_TYPE_HINT_CONFLICT")
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_TYPE_NOT_PUBLIC_PURCHASE")
    if _INACTIVE_SIGNAL_PATTERN.search(text) is not None:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_INACTIVE")

    identifier = unicodedata.normalize("NFKC", candidate.notice_identifier).strip()
    if not identifier:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_IDENTIFIER_MISSING")
    identifier_pattern = re.compile(
        rf"(?:公告编号|项目编号|采购编号|招标编号|询价编号)\s*[:：]\s*"
        rf"(?P<value>{re.escape(identifier)})(?=$|[\s,，;；])"
    )
    identifier_match = _single_match(
        identifier_pattern,
        text,
        code="BUYER_SIGNAL_IDENTIFIER_LABEL",
    )

    publication_pattern = re.compile(
        rf"(?:发布日期|发布时间|公告日期|发布日)\s*[:：]\s*"
        rf"(?P<value>{_DATE_VALUE_PATTERN})(?=$|[\s,，;；])"
    )
    published_at, published_match = _date_match(
        publication_pattern,
        text,
        code="BUYER_SIGNAL_PUBLICATION_DATE",
    )
    if candidate.published_at_hint is not None:
        hint_date = candidate.published_at_hint.astimezone(_CHINA_TZ).date()
        if hint_date != published_at.astimezone(_CHINA_TZ).date():
            raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_PUBLICATION_HINT_CONFLICT")
    if scope.published_after is not None and published_at < scope.published_after.astimezone(UTC):
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_OUTSIDE_FROZEN_SEARCH_WINDOW")
    if scope.published_before is not None and published_at > scope.published_before.astimezone(UTC):
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_OUTSIDE_FROZEN_SEARCH_WINDOW")
    if published_at > evaluated_at:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_PUBLICATION_IN_FUTURE")

    product_term, product_span = _term_span(
        text,
        scope.product_terms,
        field_code="PRODUCT_TERM",
    )
    application_term, application_span = _term_span(
        text,
        scope.application_terms,
        field_code="APPLICATION_TERM",
    )

    deadline_pattern = re.compile(
        rf"(?:截止时间|响应截止时间|投标截止时间|报价截止时间|报名截止时间)"
        rf"\s*[:：]\s*(?P<value>{_DATE_VALUE_PATTERN})(?=$|[\s,，;；])"
    )
    deadline_matches = tuple(deadline_pattern.finditer(text))
    deadline_span: CanonicalFactSpanV1 | None = None
    explicit_deadline: datetime | None = None
    if deadline_matches:
        deadline_values = {match.group("value") for match in deadline_matches}
        if len(deadline_values) != 1:
            raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_DEADLINE_AMBIGUOUS")
        deadline_match = deadline_matches[0]
        try:
            deadline_local = datetime.combine(
                datetime(
                    int(deadline_match.group("year")),
                    int(deadline_match.group("month")),
                    int(deadline_match.group("day")),
                ).date(),
                time(23, 59, 59),
                tzinfo=_CHINA_TZ,
            )
        except ValueError as error:
            raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_DEADLINE_INVALID") from error
        explicit_deadline = deadline_local.astimezone(UTC)
        deadline_span = _span("SIGNAL_DEADLINE", deadline_match)

    policy_expiry = published_at + timedelta(days=_SIGNAL_TTL_DAYS[signal_type])
    expires_at = min(value for value in (policy_expiry, explicit_deadline) if value is not None)
    if expires_at <= evaluated_at:
        raise IdentitySignalExtractionBlocked("BUYER_SIGNAL_NOT_CURRENT")

    signal_start, signal_end = signal_match.span()
    spans = [
        _span("BUYER_LEGAL_ENTITY", buyer_match),
        CanonicalFactSpanV1(
            field_code="SIGNAL_TYPE",
            start_offset=signal_start,
            end_offset=signal_end,
            text_hash=_text_hash(text[signal_start:signal_end]),
        ),
        _span("SIGNAL_IDENTIFIER", identifier_match),
        _span("SIGNAL_PUBLISHED_AT", published_match),
        product_span,
        application_span,
    ]
    if deadline_span is not None:
        spans.append(deadline_span)
    facts_document = {
        "rule_version": CANONICAL_BUYER_SIGNAL_EXTRACTION_RULE_V1,
        "freshness_policy_version": CANONICAL_BUYER_SIGNAL_FRESHNESS_POLICY_V1,
        "evidence_snapshot_ref": snapshot.snapshot_ref,
        "evidence_snapshot_hash": snapshot.snapshot_hash,
        "evidence_content_hash": snapshot.content_hash,
        "signal_type": signal_type,
        "signal_identifier": identifier,
        "published_at": published_at.isoformat().replace("+00:00", "Z"),
        "expires_at": expires_at.isoformat().replace("+00:00", "Z"),
        "matched_product_term": product_term,
        "matched_application_term": application_term,
        "spans": [span.model_dump(mode="json") for span in spans],
    }
    return CanonicalBuyerSignalFactsV1(
        **facts_document,
        facts_hash=_buyer_signal_facts_hash(facts_document),
    )


__all__ = [
    "CanonicalCandidateProjectionV1",
    "CanonicalResearchScopeV1",
    "CanonicalSnapshotTextV1",
    "IdentitySignalExtractionBlocked",
    "extract_buyer_signal_facts_v1",
    "extract_registry_identity_facts_v1",
]
