"""Deterministic channel, page, content-audit, and policy preparation.

This module deliberately stops before ``ChannelProvider.prepare`` or ``send``.
Provider discovery and private page rendering happen without database locks;
the immutable results are committed only after all business/runtime fences are
locked and checked again.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus
from providers.contracts import (
    DataAuthorizationBasis,
    DeliveryCapability,
    EndpointStatus,
    PageCreateRequest,
    PageModule,
    TargetAccount,
    canonical_sha256,
)
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.contracts import (
    PageStatus as ProviderPageStatus,
)
from providers.registry import ProviderRegistry, ProviderRegistryError
from team_runtime.models import (
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .models import (
    AutomationStopLatch,
    BudgetReservation,
    ChannelEndpoint,
    ChannelEndpointStatus,
    ContactKind,
    DeliveryAttempt,
    DeliveryReadiness,
    FollowupSchedule,
    FollowupStatus,
    FrequencyReservation,
    GateOutcome,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    MessageStatus,
    MessageVersion,
    PageStatus,
    PersonalizedPageVersion,
    PolicyDecision,
    PolicyDecisionRecord,
    PolicyRecordStatus,
    ProspectJourney,
    ReservationStatus,
    SuppressionEntry,
    SuppressionPermanence,
    SuppressionStatus,
)
from .policies import (
    AutopilotPolicyInputV1,
    DeliveryReadinessInputV1,
    RunnableState,
    evaluate_autopilot_policy,
    evaluate_delivery_readiness,
)
from .state_machines import assert_journey_transition

CLAIM_AUDIT_VERSION = "claim-audit-v2"
CLAIM_AUDIT_PASS_REASON_CODES = (
    "ALL_REFERENCED_CLAIMS_APPROVED",
    "CONTENT_AUDIT_PASSED",
)
PREPARATION_SCHEMA_VERSION = "showra.growth.journey-preparation.v1"
POLICY_VALIDITY = timedelta(hours=1)
PAGE_VALIDITY = timedelta(days=30)

_PUBLIC_OR_AUTHORIZED_BASES = frozenset(
    {
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        DataAuthorizationBasis.SIMULATION_FIXTURE,
    }
)

_AUDIT_EXCERPT_CONTEXT = 32
_AUDIT_EXCERPT_LIMIT = 120

_PRICE_PATTERNS = (
    re.compile(
        r"(?:单价|报价|售价|价格|每件|每公斤|每千克)"
        r"\s*(?:为|是|约为|[:：])?\s*"
        r"(?:(?:人民币|美元|欧元|rmb|cny|usd|eur)\s*)?"
        r"[¥￥$€]?\s*\d+(?:[.,]\d+)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:unit\s+price|quoted?\s+price|price|cost\s+per\s+(?:unit|piece|kg))"
        r"\s*(?:is|at|of|[:：])?\s*"
        r"(?:(?:rmb|cny|usd|eur)\s*)?[¥￥$€]?\s*\d+(?:[.,]\d+)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[¥￥$€]\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*(?:元|美元|美金|欧元))"
        r"(?:\s*/\s*(?:件|个|公斤|千克|kg|unit|piece))?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:价格承诺|固定价格|最低价|保证价格|price\s+guarantee|guaranteed\s+price)",
        re.IGNORECASE,
    ),
)

_DELIVERY_PATTERNS = (
    re.compile(
        r"(?:交期|交货|发货|到货|供货周期)\s*(?:为|是|约为|[:：])?\s*"
        r"\d+(?:[.,]\d+)?\s*(?:个)?(?:工作)?(?:天|日|周|月|小时)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\d+(?:[.,]\d+)?\s*(?:个)?(?:工作)?(?:天|日|周|月|小时)"
        r"\s*(?:内)?\s*(?:交货|交付|发货|到货|供货)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:lead\s*time|delivery|deliver(?:y|ed)?|ship(?:ment|ping)?)"
        r"\s*(?:is|in|within|of|[:：])?\s*"
        r"\d+(?:[.,]\d+)?\s*(?:business\s+)?(?:hours?|days?|weeks?|months?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:within|in)\s+\d+(?:[.,]\d+)?\s*(?:business\s+)?"
        r"(?:hours?|days?|weeks?|months?)\s*(?:delivery|delivered|shipping|shipment)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:交期承诺|保证交期|按期交付保证|delivery\s+guarantee|guaranteed\s+delivery)",
        re.IGNORECASE,
    ),
)

_CERTIFICATION_PATTERNS = (
    re.compile(r"\biso\s*[-/]?\s*\d{4,5}(?::\d{4})?\b", re.IGNORECASE),
    re.compile(r"\biatf\s*16949\b", re.IGNORECASE),
    re.compile(
        r"\b(?:ce|ul|fda)\b\s*(?:认证|标志|certified|certification|approved|compliant)?"
        r"|\b(?:rohs|reach)\b(?:\s*(?:compliant|compliance|认证|符合))?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:通过|取得|获得|具备|符合|满足)\s*[^。；;\n]{0,24}(?:认证|certification|certified)"
        r"|(?:认证承诺|保证认证|已通过所有认证|certification\s+guarantee|fully\s+certified)",
        re.IGNORECASE,
    ),
)

_TECHNICAL_COMMITMENT_PATTERNS = (
    re.compile(
        r"(?:可|可以)?\s*(?:直接|无缝|一比一)\s*(?:替代|替换)"
        r"|(?:完全|百分之百|100\s*%)\s*(?:兼容|适配)"
        r"|无需(?:任何)?(?:测试|验证|评估)(?:即可)?(?:使用|替代|适配)?"
        r"|(?:最终适配|保证适配|材料最终适用)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:direct|drop[- ]?in|exact|one[- ]?for[- ]?one)\s+replacement\b"
        r"|\bfully\s+compatible\b"
        r"|\binterchangeable\s+with\b"
        r"|\bguaranteed\s+fit\b"
        r"|\bfinal\s+technical\s+fit\b"
        r"|\bno\s+(?:testing|validation)\s+required\b",
        re.IGNORECASE,
    ),
)

_NUMBER = r"[+\-−±]?\s*\d+(?:[.,]\d+)?(?:\s*(?:[-~～至到])\s*[+\-−±]?\s*\d+(?:[.,]\d+)?)?"
_PERFORMANCE_UNIT = (
    r"g\s*/\s*cm(?:3|³)|kg\s*/\s*m(?:3|³)|mg\s*/\s*m(?:3|³)|"
    r"mm|cm|μm|µm|um|nm|mpa|gpa|kpa|pa|hrc|hrb|hb|hv|"
    r"n\s*[·.]?\s*m|kn|rpm|hz|khz|mhz|kw|w|v|a|mah|"
    r"%|℃|°\s*c|°\s*f|db|ip\s*\d{2}|cycles?"
)
_PERFORMANCE_LABEL = (
    r"密度|硬度|公差|强度|抗拉|屈服|扭矩|转速|效率|寿命|耐磨|粗糙度|"
    r"同轴度|圆度|平面度|孔隙率|含油率|载荷|功率|电压|电流|温度|噪音|"
    r"模数|齿数|直径|尺寸|长度|宽度|厚度|重量|含量|比例|流量|压力|"
    r"density|hardness|tolerance|strength|tensile|yield|torque|speed|rpm|"
    r"efficiency|service\s+life|wear|roughness|porosity|load|power|voltage|"
    r"current|temperature|noise|module|tooth\s+count|diameter|dimension|length|"
    r"width|thickness|weight|content|ratio|flow|pressure"
)
_NUMERIC_PERFORMANCE_PATTERNS = (
    re.compile(
        rf"(?P<value>{_NUMBER})\s*(?P<unit>{_PERFORMANCE_UNIT})(?![\w])",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?P<label>{_PERFORMANCE_LABEL})\s*"
        rf"(?:为|是|可达|达到|约为|[:：]|is|of|at)?\s*"
        rf"(?P<value>{_NUMBER})(?:\s*(?P<unit>{_PERFORMANCE_UNIT}))?",
        re.IGNORECASE,
    ),
)
_GENERIC_NUMERIC_PATTERN = re.compile(_NUMBER)
_RESTRICTED_PATTERNS = (
    *_PRICE_PATTERNS,
    *_DELIVERY_PATTERNS,
    *_CERTIFICATION_PATTERNS,
    *_TECHNICAL_COMMITMENT_PATTERNS,
)


class JourneyPreparationError(ValueError):
    """Fail-closed preparation error carrying a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class JourneyPreparationResult:
    journey_id: UUID
    journey_status: str
    delivery_readiness: str
    policy_decision: str
    policy_decision_id: UUID
    channel_endpoint_id: UUID | None
    page_version_id: UUID | None
    message_version_id: UUID | None
    handoff_id: UUID | None
    input_fingerprint: str
    created: bool


@dataclass(frozen=True, slots=True)
class JourneyFollowupPreparationResult:
    journey_id: UUID
    schedule_id: UUID
    delivery_readiness: str
    policy_decision: str
    policy_decision_id: UUID
    channel_endpoint_id: UUID
    page_version_id: UUID
    message_version_id: UUID
    input_fingerprint: str
    created: bool


@dataclass(frozen=True, slots=True)
class _ContentAuditFinding:
    reason_code: str
    source: str
    excerpt: str
    matched_text: str

    def as_evidence(self) -> dict[str, str]:
        return {
            "reason_code": self.reason_code,
            "source": self.source,
            "excerpt": self.excerpt,
            "matched_text": self.matched_text,
        }


@dataclass(frozen=True, slots=True)
class _ContentAudit:
    all_claims_approved: bool
    content_audit_passed: bool
    contains_price_claim: bool
    contains_delivery_commitment: bool
    contains_certification_commitment: bool
    contains_complex_technical_commitment: bool
    reason_codes: tuple[str, ...]
    offending_evidence: tuple[_ContentAuditFinding, ...]

    @property
    def contains_restricted_commitment(self) -> bool:
        return any(
            (
                self.contains_price_claim,
                self.contains_delivery_commitment,
                self.contains_certification_commitment,
                self.contains_complex_technical_commitment,
            )
        )


@dataclass(frozen=True, slots=True)
class _ProviderPreparation:
    endpoint: Any
    endpoint_validation: Any
    channel_capabilities: Any
    page_created: Any
    page_published: Any
    page_validation: Any
    page_capabilities: Any


@dataclass(frozen=True, slots=True)
class _ProviderAdmission:
    channel: Any
    page: Any
    channel_capabilities: Any
    page_capabilities: Any


@dataclass(frozen=True, slots=True)
class _LockedScope:
    team: CompanyGrowthTeam
    binding: TeamRuntimeBinding
    mandate: GrowthMandate
    hypothesis: ProductMarketHypothesis
    campaign: AutopilotCampaign
    journey: ProspectJourney
    parent: MarketExperiment | GrowthProgram


def _fail(reason_code: str, message: str) -> None:
    raise JourneyPreparationError(reason_code, message)


def _canonical_items(values: Sequence[str], *, field: str) -> tuple[str, ...]:
    normalized = tuple(values)
    if not normalized or any(
        not isinstance(value, str) or not value.strip() or value != value.strip()
        for value in normalized
    ):
        _fail("PREPARATION_INPUT_INVALID", f"{field} must contain canonical non-empty strings")
    if len(normalized) != len(set(normalized)):
        _fail("PREPARATION_INPUT_INVALID", f"{field} must not contain duplicates")
    return tuple(sorted(normalized))


def _canonical_modules(values: Sequence[PageModule]) -> tuple[PageModule, ...]:
    modules = tuple(values)
    if not modules:
        _fail("PREPARATION_INPUT_INVALID", "page_modules must not be empty")
    if not all(isinstance(item, PageModule) for item in modules):
        _fail("PREPARATION_INPUT_INVALID", "page_modules must contain PageModule values")
    if len({item.module_key for item in modules}) != len(modules):
        _fail("PREPARATION_INPUT_INVALID", "page module keys must be unique")
    return modules


def _approved_claims_by_id(product_snapshot) -> dict[str, str]:
    claims = product_snapshot.approved_claims
    if not isinstance(claims, list):
        return {}
    result: dict[str, str] = {}
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        claim_id = claim.get("claim_id")
        claim_text = claim.get("text")
        evidence_ids = claim.get("evidence_ids")
        if (
            isinstance(claim_id, str)
            and claim_id
            and isinstance(claim_text, str)
            and claim_text.strip()
            and claim.get("approval_scope") == "OUTBOUND"
            and isinstance(evidence_ids, list)
            and bool(evidence_ids)
        ):
            result[claim_id] = claim_text
    return result


def _audit_sources(
    *,
    page_modules: tuple[PageModule, ...],
    message_subject: str,
    message_body: str,
) -> tuple[tuple[str, str], ...]:
    sources: list[tuple[str, str]] = [
        ("message_subject", message_subject),
        ("message_body", message_body),
    ]
    for module in page_modules:
        sources.extend(
            (
                (f"page_module:{module.module_key}:heading", module.heading),
                (f"page_module:{module.module_key}:body", module.body),
            )
        )
    return tuple(sources)


def _audit_excerpt(text: str, *, start: int, end: int) -> str:
    lower = max(0, start - _AUDIT_EXCERPT_CONTEXT)
    upper = min(len(text), end + _AUDIT_EXCERPT_CONTEXT)
    excerpt = " ".join(text[lower:upper].split())
    if len(excerpt) <= _AUDIT_EXCERPT_LIMIT:
        return excerpt
    return excerpt[: _AUDIT_EXCERPT_LIMIT - 1].rstrip() + "…"


def _pattern_findings(
    *,
    sources: tuple[tuple[str, str], ...],
    patterns: Sequence[re.Pattern[str]],
    reason_code: str,
) -> tuple[_ContentAuditFinding, ...]:
    findings: list[_ContentAuditFinding] = []
    seen: set[tuple[str, str, str]] = set()
    for source, text in sources:
        for pattern in patterns:
            for match in pattern.finditer(text):
                matched = " ".join(match.group(0).split())
                key = (reason_code, source, unicodedata.normalize("NFKC", matched).casefold())
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    _ContentAuditFinding(
                        reason_code=reason_code,
                        source=source,
                        excerpt=_audit_excerpt(text, start=match.start(), end=match.end()),
                        matched_text=matched,
                    )
                )
    return tuple(findings)


def _numeric_concept(*, label: str | None, unit: str | None) -> str:
    folded_label = unicodedata.normalize("NFKC", label or "").casefold()
    folded_label = re.sub(r"\s+", " ", folded_label).strip()
    label_groups = (
        ("DENSITY", ("密度", "density")),
        ("HARDNESS", ("硬度", "hardness")),
        ("STRENGTH", ("强度", "抗拉", "屈服", "strength", "tensile", "yield")),
        ("TORQUE", ("扭矩", "torque")),
        ("SPEED", ("转速", "speed", "rpm")),
        ("EFFICIENCY", ("效率", "efficiency")),
        ("LIFE", ("寿命", "service life")),
        ("WEAR", ("耐磨", "wear")),
        (
            "DIMENSIONAL",
            (
                "公差",
                "粗糙度",
                "同轴度",
                "圆度",
                "平面度",
                "模数",
                "齿数",
                "直径",
                "尺寸",
                "长度",
                "宽度",
                "厚度",
                "tolerance",
                "roughness",
                "module",
                "tooth count",
                "diameter",
                "dimension",
                "length",
                "width",
                "thickness",
            ),
        ),
        ("POROSITY", ("孔隙率", "含油率", "porosity")),
        ("LOAD", ("载荷", "load")),
        ("POWER", ("功率", "power")),
        ("WEIGHT", ("重量", "weight")),
        ("CONTENT_OR_RATIO", ("含量", "比例", "content", "ratio")),
        ("FLOW", ("流量", "flow")),
        ("PRESSURE", ("压力", "pressure")),
        ("ELECTRICAL", ("电压", "电流", "voltage", "current")),
        ("TEMPERATURE", ("温度", "temperature")),
        ("NOISE", ("噪音", "noise")),
    )
    for concept, labels in label_groups:
        if any(item in folded_label for item in labels):
            return concept

    folded_unit = unicodedata.normalize("NFKC", unit or "").casefold()
    folded_unit = re.sub(r"[\s·.]", "", folded_unit)
    if folded_unit in {"g/cm3", "kg/m3", "mg/m3"}:
        return "DENSITY"
    if folded_unit in {"hrc", "hrb", "hb", "hv"}:
        return "HARDNESS"
    if folded_unit in {"mpa", "gpa", "kpa", "pa"}:
        return "STRENGTH"
    if folded_unit in {"nm", "kn"}:
        return "LOAD_OR_TORQUE"
    if folded_unit in {"rpm", "hz", "khz", "mhz"}:
        return "SPEED_OR_FREQUENCY"
    if folded_unit in {"mm", "cm", "μm", "µm", "um", "nm"}:
        return "DIMENSIONAL"
    if folded_unit in {"℃", "°c", "°f"}:
        return "TEMPERATURE"
    if folded_unit == "db":
        return "NOISE"
    if folded_unit in {"cycle", "cycles"}:
        return "LIFE"
    return f"UNIT:{folded_unit}" if folded_unit else "UNSCOPED"


def _normalize_numeric_atom(
    value: str,
    unit: str | None,
    *,
    label: str | None,
) -> tuple[str, str, str]:
    normalized_value = _normalize_numeric_value(value)
    normalized_unit = unicodedata.normalize("NFKC", unit or "").casefold()
    normalized_unit = re.sub(r"[\s·.]", "", normalized_unit)
    return (
        _numeric_concept(label=label, unit=unit),
        normalized_value,
        normalized_unit,
    )


def _normalize_numeric_value(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"\s+", "", normalized).replace("−", "-")


def _numeric_atoms(text: str) -> tuple[tuple[tuple[str, str, str], re.Match[str]], ...]:
    matches: list[tuple[tuple[str, str, str], re.Match[str]]] = []
    seen: set[tuple[int, int, tuple[str, str, str]]] = set()
    for pattern in _NUMERIC_PERFORMANCE_PATTERNS:
        for match in pattern.finditer(text):
            atom = _normalize_numeric_atom(
                match.group("value"),
                match.groupdict().get("unit"),
                label=match.groupdict().get("label"),
            )
            key = (match.start(), match.end(), atom)
            if key in seen:
                continue
            seen.add(key)
            matches.append((atom, match))
    return tuple(matches)


def _matching_spans(
    text: str,
    patterns: Sequence[re.Pattern[str]],
) -> tuple[tuple[int, int], ...]:
    return tuple(
        (match.start(), match.end()) for pattern in patterns for match in pattern.finditer(text)
    )


def _span_overlaps(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start < span_end and end > span_start for span_start, span_end in spans)


def _unapproved_numeric_findings(
    *,
    sources: tuple[tuple[str, str], ...],
    referenced_claim_texts: Sequence[str],
) -> tuple[_ContentAuditFinding, ...]:
    approved_atoms = {
        atom for claim_text in referenced_claim_texts for atom, _match in _numeric_atoms(claim_text)
    }
    approved_numbers = {
        _normalize_numeric_value(match.group(0))
        for claim_text in referenced_claim_texts
        for match in _GENERIC_NUMERIC_PATTERN.finditer(claim_text)
    }
    findings: list[_ContentAuditFinding] = []
    seen: set[tuple[str, str]] = set()
    for source, text in sources:
        performance_matches = _numeric_atoms(text)
        performance_spans = tuple(
            (match.start(), match.end()) for _atom, match in performance_matches
        )
        restricted_spans = _matching_spans(text, _RESTRICTED_PATTERNS)
        for atom, match in performance_matches:
            finding_key = f"PERFORMANCE:{atom!r}"
            if atom in approved_atoms or (source, finding_key) in seen:
                continue
            seen.add((source, finding_key))
            findings.append(
                _ContentAuditFinding(
                    reason_code="UNAPPROVED_NUMERIC_PRODUCT_CLAIM",
                    source=source,
                    excerpt=_audit_excerpt(text, start=match.start(), end=match.end()),
                    matched_text=" ".join(match.group(0).split()),
                )
            )
        for match in _GENERIC_NUMERIC_PATTERN.finditer(text):
            if _span_overlaps(match.start(), match.end(), performance_spans) or _span_overlaps(
                match.start(), match.end(), restricted_spans
            ):
                continue
            normalized = _normalize_numeric_value(match.group(0))
            finding_key = f"GENERIC:{normalized}"
            if normalized in approved_numbers or (source, finding_key) in seen:
                continue
            seen.add((source, finding_key))
            findings.append(
                _ContentAuditFinding(
                    reason_code="UNAPPROVED_NUMERIC_PRODUCT_CLAIM",
                    source=source,
                    excerpt=_audit_excerpt(text, start=match.start(), end=match.end()),
                    matched_text=" ".join(match.group(0).split()),
                )
            )
    return tuple(findings)


def _audit_content(
    *,
    product_snapshot,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    message_subject: str,
    message_body: str,
) -> _ContentAudit:
    approved = _approved_claims_by_id(product_snapshot)
    unapproved_refs = tuple(ref for ref in approved_claim_refs if ref not in approved)
    all_claims_approved = not unapproved_refs
    sources = _audit_sources(
        page_modules=page_modules,
        message_subject=message_subject,
        message_body=message_body,
    )
    findings: list[_ContentAuditFinding] = [
        _ContentAuditFinding(
            reason_code="UNAPPROVED_CLAIM",
            source="approved_claim_refs",
            excerpt=ref,
            matched_text=ref,
        )
        for ref in unapproved_refs
    ]
    price_findings = _pattern_findings(
        sources=sources,
        patterns=_PRICE_PATTERNS,
        reason_code="PRICE_CLAIM_REQUIRES_HANDOFF",
    )
    delivery_findings = _pattern_findings(
        sources=sources,
        patterns=_DELIVERY_PATTERNS,
        reason_code="DELIVERY_COMMITMENT_REQUIRES_HANDOFF",
    )
    certification_findings = _pattern_findings(
        sources=sources,
        patterns=_CERTIFICATION_PATTERNS,
        reason_code="CERTIFICATION_CLAIM_REQUIRES_HANDOFF",
    )
    technical_findings = _pattern_findings(
        sources=sources,
        patterns=_TECHNICAL_COMMITMENT_PATTERNS,
        reason_code="TECHNICAL_COMPATIBILITY_CLAIM_REQUIRES_HANDOFF",
    )
    numeric_findings = _unapproved_numeric_findings(
        sources=sources,
        referenced_claim_texts=tuple(
            approved[ref] for ref in approved_claim_refs if ref in approved
        ),
    )
    findings.extend(price_findings)
    findings.extend(delivery_findings)
    findings.extend(certification_findings)
    findings.extend(technical_findings)
    findings.extend(numeric_findings)
    price = bool(price_findings)
    delivery = bool(delivery_findings)
    certification = bool(certification_findings)
    technical = bool(technical_findings)
    content_audit_passed = all_claims_approved and not numeric_findings
    reasons: list[str] = []
    if all_claims_approved:
        reasons.append("ALL_REFERENCED_CLAIMS_APPROVED")
    else:
        reasons.append("UNAPPROVED_CLAIM")
    reasons.extend(item.reason_code for item in findings)
    reasons = list(dict.fromkeys(reasons))
    if any((price, delivery, certification, technical)):
        reasons.append("RESTRICTED_COMMITMENT_REQUIRES_HANDOFF")
    if not content_audit_passed:
        reasons.append("CONTENT_AUDIT_FAILED")
    elif any((price, delivery, certification, technical)):
        reasons.append("CONTENT_AUDIT_REQUIRES_HANDOFF")
    else:
        reasons.append("CONTENT_AUDIT_PASSED")
    return _ContentAudit(
        all_claims_approved=all_claims_approved,
        content_audit_passed=content_audit_passed,
        contains_price_claim=price,
        contains_delivery_commitment=delivery,
        contains_certification_commitment=certification,
        contains_complex_technical_commitment=technical,
        reason_codes=tuple(reasons),
        offending_evidence=tuple(findings),
    )


def _content_policy_reason_codes(
    policy_reason_codes: Sequence[str],
    content_audit: _ContentAudit,
) -> tuple[str, ...]:
    audit_reasons = [item.reason_code for item in content_audit.offending_evidence]
    if not content_audit.content_audit_passed:
        audit_reasons.append("CONTENT_AUDIT_FAILED")
    return tuple(dict.fromkeys((*policy_reason_codes, *audit_reasons)))


def _content_audit_evidence(content_audit: _ContentAudit) -> list[dict[str, str]]:
    return [item.as_evidence() for item in content_audit.offending_evidence]


def _input_fingerprint(
    *,
    journey_id: UUID,
    channel_provider_id: str,
    page_provider_id: str,
    provider_scenario_id: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    message_type: str,
    message_content_ref: str,
    message_subject: str,
    message_body: str,
    sender_identity_ref: str,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    prepared_at: datetime | None = None,
) -> str:
    payload = {
        "schema_version": PREPARATION_SCHEMA_VERSION,
        "journey_id": str(journey_id),
        "channel_provider_id": channel_provider_id,
        "page_provider_id": page_provider_id,
        "provider_scenario_id": provider_scenario_id,
        "template_version": template_version,
        "approved_claim_refs": approved_claim_refs,
        "page_modules": [item.model_dump(mode="json") for item in page_modules],
        "message_type": message_type,
        "message_content_ref": message_content_ref,
        "message_subject": message_subject,
        "message_body": message_body,
        "sender_identity_ref": sender_identity_ref,
        "logical_operation_id": str(logical_operation_id),
        "action_version": action_version,
        "idempotency_key": idempotency_key,
    }
    # Keep the exact v1 fingerprint for callers that do not yet carry an
    # explicit business instant.  Program Campaigns opt in and thereby bind
    # preparation replay to the same deterministic Scenario instant.
    if prepared_at is not None:
        payload["prepared_at"] = prepared_at.isoformat()
    return canonical_sha256(payload)


def _operation_ref(logical_operation_id: UUID, action_version: int) -> str:
    return f"preparation-operation:{logical_operation_id}:v{action_version}"


def _fingerprint_ref(value: str) -> str:
    return f"preparation-fingerprint:{value}"


def _ref_uuid(refs: Sequence[str], prefix: str) -> UUID | None:
    matches = [item.removeprefix(prefix) for item in refs if item.startswith(prefix)]
    if not matches:
        return None
    if len(matches) != 1:
        _fail("PREPARATION_IDEMPOTENCY_INCOMPLETE", f"multiple {prefix} refs were persisted")
    try:
        return UUID(matches[0])
    except ValueError:
        _fail("PREPARATION_IDEMPOTENCY_INCOMPLETE", f"invalid persisted {prefix} ref")


def _existing_result(
    *,
    journey: ProspectJourney,
    operation_ref: str,
    input_fingerprint: str,
    provider_scenario_ref: str,
) -> JourneyPreparationResult | None:
    records = list(
        PolicyDecisionRecord.objects.filter(journey=journey).order_by("created_at", "id")
    )
    matched = [record for record in records if operation_ref in record.input_refs]
    if not matched:
        return None
    if len(matched) != 1:
        _fail("PREPARATION_IDEMPOTENCY_INCOMPLETE", "operation has multiple policy records")
    record = matched[0]
    if _fingerprint_ref(input_fingerprint) not in record.input_refs:
        _fail(
            "PREPARATION_IDEMPOTENCY_CONFLICT",
            "logical operation was already used with different preparation inputs",
        )
    refs = tuple(record.input_refs)
    endpoint_id = _ref_uuid(refs, "channel-endpoint:")
    page_id = _ref_uuid(refs, "page-version:")
    message_id = _ref_uuid(refs, "message-version:")
    handoff_id = _ref_uuid(refs, "handoff:")
    if handoff_id is None and record.decision == PolicyDecision.REVIEW:
        handoff_id = (
            Handoff.objects.filter(
                journey=journey,
                handoff_type=HandoffType.POLICY_REVIEW,
                status__in=[HandoffStatus.OPEN, HandoffStatus.ACCEPTED],
            )
            .order_by("opened_at", "id")
            .values_list("id", flat=True)
            .first()
        )
    for model, value, label in (
        (ChannelEndpoint, endpoint_id, "channel endpoint"),
        (PersonalizedPageVersion, page_id, "page version"),
        (MessageVersion, message_id, "message version"),
        (Handoff, handoff_id, "handoff"),
    ):
        if value is not None and not model.objects.filter(id=value, journey=journey).exists():
            _fail("PREPARATION_IDEMPOTENCY_INCOMPLETE", f"persisted {label} is missing")
    if (
        endpoint_id is not None
        and not ChannelEndpoint.objects.filter(
            id=endpoint_id,
            journey=journey,
            provider_scenario_ref=provider_scenario_ref,
        ).exists()
    ):
        _fail(
            "PREPARATION_IDEMPOTENCY_INCOMPLETE",
            "persisted endpoint provider scenario does not match the operation",
        )
    journey.refresh_from_db()
    return JourneyPreparationResult(
        journey_id=journey.id,
        journey_status=journey.status,
        delivery_readiness=journey.delivery_readiness,
        policy_decision=record.decision,
        policy_decision_id=record.id,
        channel_endpoint_id=endpoint_id,
        page_version_id=page_id,
        message_version_id=message_id,
        handoff_id=handoff_id,
        input_fingerprint=input_fingerprint,
        created=False,
    )


def _get_unlocked_journey(*, organization_id: UUID, journey_id: UUID) -> ProspectJourney:
    try:
        return ProspectJourney.objects.select_related(
            "campaign__team",
            "campaign__mandate",
            "campaign__hypothesis",
            "campaign__product_snapshot",
            "campaign__runtime_binding",
            "campaign__experiment",
            "campaign__growth_program",
            "scenario",
        ).get(id=journey_id, organization_id=organization_id)
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")


def _get_locked_scope(*, organization_id: UUID, journey_id: UUID) -> _LockedScope:
    base = _get_unlocked_journey(organization_id=organization_id, journey_id=journey_id)
    try:
        team = CompanyGrowthTeam.objects.get(
            id=base.campaign.team_id,
            organization_id=organization_id,
        )
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=base.runtime_binding_id,
            organization_id=organization_id,
            team_id=team.id,
        )
        mandate = GrowthMandate.objects.get(
            id=base.mandate_id,
            organization_id=organization_id,
            company_growth_team_id=team.id,
        )
        hypothesis = ProductMarketHypothesis.objects.select_for_update(of=("self",)).get(
            id=base.hypothesis_id,
            organization_id=organization_id,
            team_id=team.id,
        )
        campaign = AutopilotCampaign.objects.select_for_update().get(
            id=base.campaign_id,
            organization_id=organization_id,
            team_id=team.id,
        )
        if campaign.experiment_id:
            parent: MarketExperiment | GrowthProgram = MarketExperiment.objects.select_for_update(
                of=("self",)
            ).get(id=campaign.experiment_id, organization_id=organization_id)
        else:
            parent = GrowthProgram.objects.select_for_update(of=("self",)).get(
                id=campaign.growth_program_id,
                organization_id=organization_id,
            )
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
            campaign_id=campaign.id,
        )
    except (
        CompanyGrowthTeam.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        GrowthMandate.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        MarketExperiment.DoesNotExist,
        GrowthProgram.DoesNotExist,
        ProspectJourney.DoesNotExist,
    ):
        _fail("PREPARATION_SCOPE_NOT_FOUND", "Journey lineage is incomplete")
    return _LockedScope(team, binding, mandate, hypothesis, campaign, journey, parent)


def _parent_runnable_state(parent: MarketExperiment | GrowthProgram) -> RunnableState:
    if isinstance(parent, MarketExperiment):
        if parent.status == MarketExperimentStatus.RUNNING:
            return RunnableState.RUNNABLE
        if parent.status == MarketExperimentStatus.PAUSED:
            return RunnableState.PAUSED
        return RunnableState.TERMINAL
    if parent.status in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }:
        return RunnableState.RUNNABLE
    if parent.status in {GrowthProgramStatus.PAUSED, GrowthProgramStatus.REVIEW}:
        return RunnableState.PAUSED
    return RunnableState.TERMINAL


def _campaign_runnable_state(campaign: AutopilotCampaign) -> RunnableState:
    if campaign.status == AutopilotCampaignStatus.RUNNING:
        return RunnableState.RUNNABLE
    if campaign.status == AutopilotCampaignStatus.PAUSED:
        return RunnableState.PAUSED
    return RunnableState.TERMINAL


def _assert_scope_fences(scope: _LockedScope, *, require_eligible: bool) -> None:
    now = timezone.now()
    team = scope.team
    binding = scope.binding
    mandate = scope.mandate
    hypothesis = scope.hypothesis
    campaign = scope.campaign
    journey = scope.journey
    parent = scope.parent
    live = journey.execution_mode == ExecutionMode.LIVE
    if journey.execution_mode == ExecutionMode.SANDBOX:
        _fail("PREPARATION_MODE_UNSUPPORTED", "only DRY_RUN and LIVE Journeys are accepted")
    if live:
        if journey.simulation or journey.scenario_id is not None:
            _fail(
                "PREPARATION_LIVE_SCOPE_INVALID",
                "LIVE preparation must not carry simulation context",
            )
    elif journey.scenario_id is None or binding.scenario_id != journey.scenario_id:
        _fail("PREPARATION_SCENARIO_MISMATCH", "Journey and runtime scenario differ")
    if require_eligible and journey.status != JourneyStatus.ELIGIBLE:
        _fail("JOURNEY_NOT_ELIGIBLE", "preparation requires an ELIGIBLE Journey")
    if journey.account_gate_status != GateOutcome.PASS:
        _fail("ACCOUNT_GATE_NOT_PASS", "account gates must all pass before preparation")
    gate_map = dict(journey.gate_results.values_list("gate_code", "outcome"))
    required_gates = {
        "ENTITY_IDENTITY",
        "DIRECT_PROCUREMENT_CHAIN",
        "APPLICATION_TECHNICAL_FIT",
        "REGION",
        "ACCOUNT_TYPE",
        "EXCLUSION",
    }
    if set(gate_map) != required_gates or any(
        gate_map[gate] != GateOutcome.PASS for gate in required_gates
    ):
        _fail("ACCOUNT_GATE_NOT_PASS", "all six persisted account gates must be PASS")
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("TEAM_RUNTIME_INACTIVE", "team does not own the Journey runtime binding")
    if (
        binding.execution_mode != journey.execution_mode
        or binding.simulation != journey.simulation
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != journey.activation_epoch
        or binding.generation != journey.binding_generation
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "runtime binding fence is stale")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.execution_mode != journey.execution_mode
        or mandate.version != journey.mandate_version
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "pinned Mandate is not effective and ACTIVE")
    if (
        "CORPORATE_EMAIL" not in mandate.allowed_channels
        or not isinstance(mandate.allowed_claim_policy, dict)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail(
            "MANDATE_DELIVERY_POLICY_MISMATCH",
            "Mandate must allow corporate email and approved-claims-only content",
        )
    if (
        campaign.organization_id != journey.organization_id
        or campaign.execution_mode != journey.execution_mode
        or campaign.scenario_id != journey.scenario_id
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != journey.product_snapshot_id
        or hypothesis.product_snapshot_id != journey.product_snapshot_id
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate.version
        or hypothesis.status
        not in {
            ProductMarketHypothesisStatus.TESTING,
            ProductMarketHypothesisStatus.VALIDATED,
        }
    ):
        _fail("PREPARATION_LINEAGE_MISMATCH", "Journey product/market lineage is stale")
    if _campaign_runnable_state(campaign) != RunnableState.RUNNABLE:
        _fail("CAMPAIGN_NOT_RUNNABLE", "campaign is not RUNNING")
    if _parent_runnable_state(parent) != RunnableState.RUNNABLE:
        _fail("CAMPAIGN_PARENT_NOT_RUNNABLE", "campaign parent is not runnable")


def _provider_binding_version(capabilities: Any) -> str:
    descriptor = capabilities.descriptor
    return f"{descriptor.provider_id}@{descriptor.provider_version}"


def _target_account(journey: ProspectJourney, *, provider_scenario_id: str) -> TargetAccount:
    profile = journey.account_profile
    try:
        legal_name = profile["legal_name"]
        geographic_region = profile["geographic_region"]
        evidence_refs = tuple(
            sorted(journey.evidence_objects.values_list("evidence_ref", flat=True))
        )
    except (KeyError, TypeError):
        _fail("ACCOUNT_PROFILE_INVALID", "Journey account profile is incomplete")
    if not evidence_refs:
        _fail("ACCOUNT_EVIDENCE_MISSING", "Journey has no persisted account evidence")
    return TargetAccount(
        execution_mode=ProviderExecutionMode(journey.execution_mode),
        scenario_id=provider_scenario_id if journey.simulation else None,
        account_key=journey.normalized_account_key,
        legal_name=legal_name,
        geographic_region=geographic_region,
        account_type=journey.account_type,
        evidence_refs=evidence_refs[:8],
    )


def _admit_providers(
    *,
    journey: ProspectJourney,
    registry: ProviderRegistry,
    channel_provider_id: str,
    page_provider_id: str,
    template_version: str,
) -> _ProviderAdmission:
    if registry.execution_mode is not ProviderExecutionMode(journey.execution_mode):
        _fail("PROVIDER_MODE_MISMATCH", "registry execution mode must match the Journey")
    try:
        channel = registry.channel(
            channel_provider_id,
            required_delivery_capability=(
                DeliveryCapability.SIMULATION_LEDGER
                if journey.simulation
                else DeliveryCapability.SANDBOX_ALLOWLIST
            ),
        )
        page = registry.page(page_provider_id)
    except ProviderRegistryError as exc:
        _fail(exc.code, str(exc))
    channel_capabilities = channel.capabilities()
    page_capabilities = page.capabilities()
    if journey.simulation:
        if (
            not channel_capabilities.descriptor.simulation
            or not page_capabilities.descriptor.simulation
            or channel_capabilities.descriptor.customer_side_effects
            or page_capabilities.descriptor.customer_side_effects
            or channel_capabilities.descriptor.network_access
            or page_capabilities.descriptor.network_access
        ):
            _fail(
                "DRY_RUN_PROVIDER_CAPABILITY_MISMATCH",
                "providers are not side-effect-free simulations",
            )
    elif channel_capabilities.descriptor.simulation or page_capabilities.descriptor.simulation:
        _fail(
            "LIVE_PROVIDER_CAPABILITY_MISMATCH",
            "LIVE preparation requires real non-simulation providers",
        )
    if template_version not in page_capabilities.templates:
        _fail("PAGE_TEMPLATE_UNSUPPORTED", "template is not declared by the page provider")
    return _ProviderAdmission(
        channel=channel,
        page=page,
        channel_capabilities=channel_capabilities,
        page_capabilities=page_capabilities,
    )


def _call_providers(
    *,
    journey: ProspectJourney,
    admission: _ProviderAdmission,
    provider_scenario_id: str,
    template_version: str,
    approved_claim_refs: tuple[str, ...],
    page_modules: tuple[PageModule, ...],
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
) -> _ProviderPreparation:
    channel = admission.channel
    page = admission.page
    channel_capabilities = admission.channel_capabilities
    page_capabilities = admission.page_capabilities
    account = _target_account(journey, provider_scenario_id=provider_scenario_id)
    try:
        endpoints = channel.discover(account)
        if not endpoints:
            _fail("MISSING_CORPORATE_CHANNEL", "provider found no corporate channel")
        endpoint = endpoints[0]
        if endpoint.account_key != journey.normalized_account_key:
            _fail("CHANNEL_ACCOUNT_MISMATCH", "provider endpoint belongs to another account")
        validation = channel.validate(endpoint)
        page_request = PageCreateRequest(
            execution_mode=ProviderExecutionMode(journey.execution_mode),
            scenario_id=provider_scenario_id if journey.simulation else None,
            organization_id=str(journey.organization_id),
            journey_id=str(journey.id),
            campaign_id=str(journey.campaign_id),
            product_snapshot_id=str(journey.product_snapshot_id),
            template_version=template_version,
            approved_claim_refs=approved_claim_refs,
            modules=page_modules,
            logical_operation_id=str(logical_operation_id),
            action_version=action_version,
            idempotency_key=f"{idempotency_key}.page",
            recipient_name=account.legal_name,
            recipient_label=account.account_type,
            language="zh-CN",
        )
        created = page.create(page_request)
        published = page.publish(created.page_version_id)
        page_validation = page.validate(created.page_version_id)
    except JourneyPreparationError:
        raise
    except Exception as exc:
        code = getattr(exc, "code", "PROVIDER_PREPARATION_FAILED")
        _fail(code, str(exc))
    if endpoint.status not in {EndpointStatus.DISCOVERED, EndpointStatus.VALID}:
        _fail("CHANNEL_ENDPOINT_NOT_DISCOVERED", "provider returned an unusable endpoint")
    if (
        endpoint.provider_id != channel_capabilities.descriptor.provider_id
        or validation.provider_id != channel_capabilities.descriptor.provider_id
        or validation.endpoint_id != endpoint.endpoint_id
    ):
        _fail("CHANNEL_PROVIDER_RESULT_MISMATCH", "channel result lineage is inconsistent")
    if validation.status is not EndpointStatus.VALID:
        _fail("CHANNEL_NOT_VALID", "provider channel validation did not pass")
    if journey.simulation:
        allowed_bases = _PUBLIC_OR_AUTHORIZED_BASES
    else:
        allowed_bases = _PUBLIC_OR_AUTHORIZED_BASES - {DataAuthorizationBasis.SIMULATION_FIXTURE}
    if endpoint.authorization_basis not in allowed_bases:
        _fail("CHANNEL_NOT_AUTHORIZED", "endpoint has no public or authorized basis")
    if (
        created.provider_id != page_capabilities.descriptor.provider_id
        or published.provider_id != page_capabilities.descriptor.provider_id
        or page_validation.provider_id != page_capabilities.descriptor.provider_id
        or created.page_version_id != published.page_version_id
        or created.page_version_id != page_validation.page_version_id
        or created.journey_id != str(journey.id)
        or created.simulation != journey.simulation
        or published.simulation != journey.simulation
        or created.status is not ProviderPageStatus.GENERATED
        or published.status is not ProviderPageStatus.VALIDATING
        or page_validation.status is not ProviderPageStatus.READY
        or not page_validation.reachable
        or created.public_access
        or published.public_access
        or page_validation.public_access
    ):
        _fail("PAGE_NOT_READY", "private Showra preview did not validate as READY")
    return _ProviderPreparation(
        endpoint=endpoint,
        endpoint_validation=validation,
        channel_capabilities=channel_capabilities,
        page_created=created,
        page_published=published,
        page_validation=page_validation,
        page_capabilities=page_capabilities,
    )


def _suppression_active(journey: ProspectJourney, *, now) -> bool:
    return (
        SuppressionEntry.objects.filter(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            normalized_account_key=journey.normalized_account_key,
            status=SuppressionStatus.ACTIVE,
        )
        .filter(
            Q(permanence=SuppressionPermanence.PERMANENT)
            | Q(permanence=SuppressionPermanence.UNTIL, suppressed_until__gt=now)
        )
        .exists()
    )


def _frequency_available(scope: _LockedScope, *, provider_daily_limit: int, now) -> bool:
    limits = [
        scope.mandate.daily_delivery_limit,
        provider_daily_limit,
    ]
    if isinstance(scope.parent, MarketExperiment):
        limits.append(scope.parent.daily_delivery_limit)
    limit = min(limits)
    used = FrequencyReservation.objects.filter(
        organization_id=scope.journey.organization_id,
        execution_mode=scope.journey.execution_mode,
        simulation=scope.journey.simulation,
        scenario_id=scope.journey.scenario_id,
        bucket_date=now.date(),
        status__in=[ReservationStatus.RESERVED, ReservationStatus.COMMITTED],
    ).count()
    return limit > 0 and used < limit


def _budget_available(scope: _LockedScope, *, fee_micros: int) -> bool:
    required = (Decimal(fee_micros) / Decimal(1_000_000)).quantize(Decimal("0.01"))
    mandate_used = BudgetReservation.objects.filter(
        mandate=scope.mandate,
        status__in=[ReservationStatus.RESERVED, ReservationStatus.COMMITTED],
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    campaign_used = BudgetReservation.objects.filter(
        campaign=scope.campaign,
        status__in=[ReservationStatus.RESERVED, ReservationStatus.COMMITTED],
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    return (
        mandate_used + required <= scope.mandate.total_budget
        and campaign_used + required <= scope.campaign.budget_cap
    )


def _next_version(model, journey: ProspectJourney) -> int:
    current = model.objects.filter(journey=journey).aggregate(value=Max("version"))["value"]
    return (current or 0) + 1


def _audit_transition(
    journey: ProspectJourney,
    *,
    target: JourneyStatus,
    reason_code: str,
    request_id: str,
) -> None:
    source = JourneyStatus(journey.status)
    assert_journey_transition(source, target, reason_code=reason_code)
    before_version = journey.version
    journey.status = target
    journey.version += 1
    journey.save(update_fields=["status", "version", "updated_at"])
    AuditEvent.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-journey-preparation-service",
        action="prospect_journey.transitioned",
        entity_type="ProspectJourney",
        entity_id=journey.id,
        before={"status": source, "version": before_version},
        after={"status": target, "version": journey.version, "reason_code": reason_code},
        request_id=request_id,
    )


def _policy_valid_until(*, now, mandate: GrowthMandate, endpoint_valid_until, page_expires_at):
    candidates = [now + POLICY_VALIDITY, page_expires_at]
    if mandate.expires_at is not None:
        candidates.append(mandate.expires_at)
    if endpoint_valid_until is not None:
        candidates.append(endpoint_valid_until)
    return min(candidates)


def _build_policy_inputs(
    *,
    scope: _LockedScope,
    content_audit: _ContentAudit,
    channel_valid: bool,
    channel_authorized: bool,
    page_ready: bool,
    page_accessible: bool,
    message_ready: bool,
    suppression_active: bool,
    frequency_available: bool,
    budget_available: bool,
    duplicate_delivery: bool,
    sender_identity_valid: bool,
    unsubscribe_supported: bool,
    provider_mode_matches: bool,
    provider_allows_automatic_send: bool,
    input_refs: tuple[str, ...],
):
    campaign_state = _campaign_runnable_state(scope.campaign)
    parent_state = _parent_runnable_state(scope.parent)
    binding_running = (
        scope.binding.desired_state == RuntimeDesiredState.RUNNING
        and scope.binding.observed_state == RuntimeObservedState.RUNNING
    )
    binding_current = (
        scope.team.active_runtime_binding_id == scope.binding.id
        and scope.binding.activation_epoch == scope.journey.activation_epoch
        and scope.binding.generation == scope.journey.binding_generation
    )
    mandate_active = scope.mandate.status == MandateStatus.ACTIVE
    team_active = scope.team.status == TeamStatus.ACTIVE
    stop_latch_active = AutomationStopLatch.objects.filter(journey=scope.journey).exists()
    readiness_input = DeliveryReadinessInputV1(
        schema_version="1.0",
        entity_trusted=scope.journey.account_gate_status == GateOutcome.PASS,
        direct_account_type_verified=scope.journey.account_gate_status == GateOutcome.PASS,
        account_gate_status=scope.journey.account_gate_status,
        channel_valid=channel_valid,
        channel_authorized=channel_authorized,
        page_ready=page_ready,
        page_accessible=page_accessible,
        message_ready=message_ready,
        all_claims_approved=content_audit.all_claims_approved,
        content_audit_passed=content_audit.content_audit_passed,
        contains_restricted_commitment=content_audit.contains_restricted_commitment,
        suppression_active=suppression_active,
        frequency_available=frequency_available,
        budget_available=budget_available,
        duplicate_delivery=duplicate_delivery,
        sender_identity_valid=sender_identity_valid,
        unsubscribe_supported=unsubscribe_supported,
        mandate_active=mandate_active,
        team_active=team_active,
        binding_current=binding_current,
        binding_running=binding_running,
        campaign_state=campaign_state,
        parent_state=parent_state,
        stop_latch_active=stop_latch_active,
        provider_mode_matches=provider_mode_matches,
        simulation_provider=scope.journey.simulation,
        live_admission_approved=False,
        input_refs=input_refs,
    )
    readiness = evaluate_delivery_readiness(readiness_input, assess_send_permission=False)
    policy_input = AutopilotPolicyInputV1(
        schema_version="1.0",
        hypothesis_status=scope.hypothesis.status,
        account_gate_status=scope.journey.account_gate_status,
        priority_band=scope.journey.priority_band,
        delivery_readiness=readiness.readiness,
        delivery_readiness_reason_codes=readiness.reason_codes,
        all_claims_approved=content_audit.all_claims_approved,
        contains_price_claim=content_audit.contains_price_claim,
        contains_delivery_commitment=content_audit.contains_delivery_commitment,
        contains_certification_commitment=content_audit.contains_certification_commitment,
        contains_complex_technical_commitment=(content_audit.contains_complex_technical_commitment),
        corporate_or_authorized_channel=channel_authorized,
        suppression_active=suppression_active,
        frequency_available=frequency_available,
        budget_available=budget_available,
        duplicate_delivery=duplicate_delivery,
        mandate_active=mandate_active,
        team_active=team_active,
        binding_current=binding_current,
        campaign_state=campaign_state,
        parent_state=parent_state,
        stop_latch_active=stop_latch_active,
        provider_mode_matches=provider_mode_matches,
        provider_allows_automatic_send=provider_allows_automatic_send,
        simulation_provider=scope.journey.simulation,
        live_admission_approved=False,
        input_refs=input_refs,
    )
    return readiness, evaluate_autopilot_policy(policy_input, assess_send_permission=False)


def _persist_preparation(
    *,
    organization_id: UUID,
    journey_id: UUID,
    provider_admission: _ProviderAdmission,
    provider_preparation: _ProviderPreparation | None,
    content_audit: _ContentAudit,
    approved_claim_refs: tuple[str, ...],
    template_version: str,
    message_type: str,
    message_content_ref: str,
    message_subject: str,
    message_body: str,
    sender_identity_ref: str,
    provider_scenario_id: str,
    operation_ref: str,
    input_fingerprint: str,
    request_id: str,
    prepared_at: datetime | None = None,
) -> JourneyPreparationResult:
    now = prepared_at or timezone.now()
    with transaction.atomic():
        scope = _get_locked_scope(organization_id=organization_id, journey_id=journey_id)
        existing = _existing_result(
            journey=scope.journey,
            operation_ref=operation_ref,
            input_fingerprint=input_fingerprint,
            provider_scenario_ref=provider_scenario_id,
        )
        if existing is not None:
            return existing
        _assert_scope_fences(scope, require_eligible=True)

        endpoint_row = None
        page_row = None
        message_row = None
        channel_valid = False
        channel_authorized = False
        page_ready = False
        page_accessible = False
        message_ready = content_audit.content_audit_passed
        provider_mode_matches = True
        provider_allows_automatic_send = (
            provider_admission.channel_capabilities.delivery_capability
            is DeliveryCapability.SIMULATION_LEDGER
        )
        unsubscribe_supported = provider_admission.channel_capabilities.supports_unsubscribe
        endpoint_valid_until = None
        page_expires_at = now + PAGE_VALIDITY

        if provider_preparation is not None:
            prepared = provider_preparation
            channel_binding = _provider_binding_version(prepared.channel_capabilities)
            page_binding = _provider_binding_version(prepared.page_capabilities)
            endpoint_row, _ = ChannelEndpoint.objects.get_or_create(
                journey=scope.journey,
                provider_binding_version=channel_binding,
                normalized_endpoint=prepared.endpoint.normalized_endpoint,
                defaults={
                    "organization_id": scope.journey.organization_id,
                    "execution_mode": scope.journey.execution_mode,
                    "correlation_id": scope.journey.correlation_id,
                    "simulation": scope.journey.simulation,
                    "scenario_id": scope.journey.scenario_id,
                    "provider_scenario_ref": provider_scenario_id,
                    "provider_endpoint_ref": prepared.endpoint.endpoint_id,
                    "endpoint_type": prepared.endpoint.endpoint_type.value,
                    "source_ref": prepared.endpoint.source_ref,
                    "authorization_basis": prepared.endpoint.authorization_basis.value,
                    "validation_version": prepared.channel_capabilities.descriptor.provider_version,
                    "status": ChannelEndpointStatus.VALID,
                    "reason_codes": list(prepared.endpoint_validation.reason_codes),
                    "validated_at": prepared.endpoint_validation.validated_at,
                    "valid_until": prepared.endpoint_validation.valid_until,
                    "content_hash": prepared.endpoint.content_hash,
                },
            )
            if (
                endpoint_row.provider_endpoint_ref != prepared.endpoint.endpoint_id
                or endpoint_row.provider_scenario_ref != provider_scenario_id
                or endpoint_row.content_hash != prepared.endpoint.content_hash
                or endpoint_row.status != ChannelEndpointStatus.VALID
            ):
                _fail("CHANNEL_ENDPOINT_VERSION_CONFLICT", "persisted endpoint differs")
            endpoint_valid_until = endpoint_row.valid_until
            channel_valid = endpoint_row.status == ChannelEndpointStatus.VALID
            channel_authorized = (
                prepared.endpoint.authorization_basis in _PUBLIC_OR_AUTHORIZED_BASES
                and prepared.channel_capabilities.official_or_authorized_interface
                and not prepared.channel_capabilities.requires_human_login
                and not prepared.channel_capabilities.requires_captcha
            )
            provider_allows_automatic_send = (
                prepared.channel_capabilities.delivery_capability
                is DeliveryCapability.SIMULATION_LEDGER
            )
            unsubscribe_supported = prepared.channel_capabilities.supports_unsubscribe
            page_expires_at = prepared.page_created.created_at + PAGE_VALIDITY
            page_row = PersonalizedPageVersion.objects.create(
                organization_id=scope.journey.organization_id,
                execution_mode=scope.journey.execution_mode,
                correlation_id=scope.journey.correlation_id,
                simulation=scope.journey.simulation,
                scenario_id=scope.journey.scenario_id,
                journey=scope.journey,
                campaign=scope.campaign,
                product_snapshot_id=scope.journey.product_snapshot_id,
                version=_next_version(PersonalizedPageVersion, scope.journey),
                provider_binding_version=page_binding,
                provider_page_version_ref=prepared.page_created.page_version_id,
                template_version=template_version,
                approved_claim_refs=list(approved_claim_refs),
                content_ref=prepared.page_published.controlled_preview_ref,
                content_hash=prepared.page_created.content_hash,
                public_access=False,
                token_digest=hashlib.sha256(
                    prepared.page_published.controlled_preview_ref.encode()
                ).hexdigest(),
                status=PageStatus.READY,
                ready_at=prepared.page_validation.validated_at,
                expires_at=page_expires_at,
            )
            message_payload = {
                "schema_version": PREPARATION_SCHEMA_VERSION,
                "journey_id": str(scope.journey.id),
                "page_version_id": str(page_row.id),
                "message_type": message_type,
                "content_ref": message_content_ref,
                "subject": message_subject,
                "body": message_body,
                "approved_claim_refs": approved_claim_refs,
                "sender_identity_ref": sender_identity_ref,
            }
            message_row = MessageVersion.objects.create(
                organization_id=scope.journey.organization_id,
                execution_mode=scope.journey.execution_mode,
                correlation_id=scope.journey.correlation_id,
                simulation=scope.journey.simulation,
                scenario_id=scope.journey.scenario_id,
                journey=scope.journey,
                page_version=page_row,
                version=_next_version(MessageVersion, scope.journey),
                message_type=message_type,
                content_ref=message_content_ref,
                content_hash=canonical_sha256(message_payload),
                approved_claim_refs=list(approved_claim_refs),
                claim_audit_version=CLAIM_AUDIT_VERSION,
                audit_reason_codes=list(content_audit.reason_codes),
                status=(
                    MessageStatus.READY
                    if content_audit.content_audit_passed
                    else MessageStatus.BLOCKED
                ),
                audited_at=now,
            )
            page_ready = page_row.status == PageStatus.READY
            page_accessible = not page_row.public_access and page_ready
            message_ready = message_row.status == MessageStatus.READY

        suppression_active = _suppression_active(scope.journey, now=now)
        duplicate_delivery = DeliveryAttempt.objects.filter(journey=scope.journey).exists()
        if message_type == "INITIAL_OUTREACH":
            duplicate_delivery = (
                duplicate_delivery
                or FrequencyReservation.objects.filter(
                    organization_id=scope.journey.organization_id,
                    execution_mode=scope.journey.execution_mode,
                    simulation=scope.journey.simulation,
                    scenario_id=scope.journey.scenario_id,
                    normalized_account_key=scope.journey.normalized_account_key,
                    contact_kind=ContactKind.INITIAL,
                ).exists()
            )
        frequency_available = _frequency_available(
            scope,
            provider_daily_limit=provider_admission.channel_capabilities.daily_limit,
            now=now,
        )
        budget_available = _budget_available(
            scope,
            fee_micros=provider_admission.channel_capabilities.fee_micros_per_send,
        )
        refs = [
            operation_ref,
            _fingerprint_ref(input_fingerprint),
            f"mandate:{scope.mandate.id}:v{scope.mandate.version}",
            f"hypothesis:{scope.hypothesis.id}:v{scope.hypothesis.version}",
            f"product-snapshot:{scope.journey.product_snapshot_id}",
            f"claim-audit:{CLAIM_AUDIT_VERSION}",
            f"provider-scenario:{provider_scenario_id}",
            f"runtime-binding:{scope.binding.id}:epoch{scope.binding.activation_epoch}:generation{scope.binding.generation}",
        ]
        if endpoint_row is not None:
            refs.append(f"channel-endpoint:{endpoint_row.id}")
        if page_row is not None:
            refs.append(f"page-version:{page_row.id}")
        if message_row is not None:
            refs.append(f"message-version:{message_row.id}")
        input_refs = tuple(refs)
        readiness, policy = _build_policy_inputs(
            scope=scope,
            content_audit=content_audit,
            channel_valid=channel_valid,
            channel_authorized=channel_authorized,
            page_ready=page_ready,
            page_accessible=page_accessible,
            message_ready=message_ready,
            suppression_active=suppression_active,
            frequency_available=frequency_available,
            budget_available=budget_available,
            duplicate_delivery=duplicate_delivery,
            sender_identity_valid=bool(sender_identity_ref.strip()),
            unsubscribe_supported=unsubscribe_supported,
            provider_mode_matches=provider_mode_matches,
            provider_allows_automatic_send=provider_allows_automatic_send,
            input_refs=input_refs,
        )
        policy_reason_codes = _content_policy_reason_codes(
            policy.reason_codes,
            content_audit,
        )
        valid_until = _policy_valid_until(
            now=now,
            mandate=scope.mandate,
            endpoint_valid_until=endpoint_valid_until,
            page_expires_at=page_expires_at,
        )
        policy_row = PolicyDecisionRecord.objects.create(
            organization_id=scope.journey.organization_id,
            execution_mode=scope.journey.execution_mode,
            correlation_id=scope.journey.correlation_id,
            simulation=scope.journey.simulation,
            scenario_id=scope.journey.scenario_id,
            journey=scope.journey,
            decision=policy.decision,
            input_refs=list(input_refs),
            input_hash=policy.input_hash,
            rule_bundle_version=policy.rule_bundle_version,
            reason_codes=list(policy_reason_codes),
            status=PolicyRecordStatus.ACTIVE,
            valid_until=valid_until,
        )

        handoff = None
        if policy.decision == PolicyDecision.ALLOW:
            if readiness.readiness != DeliveryReadiness.READY:
                _fail("POLICY_INVARIANT_BROKEN", "ALLOW requires READY delivery readiness")
            _audit_transition(
                scope.journey,
                target=JourneyStatus.CHANNEL_READY,
                reason_code="PRIMARY_CHANNEL_VALIDATED",
                request_id=request_id,
            )
            _audit_transition(
                scope.journey,
                target=JourneyStatus.PAGE_READY,
                reason_code="PRIVATE_PAGE_AND_MESSAGE_READY",
                request_id=request_id,
            )
            _audit_transition(
                scope.journey,
                target=JourneyStatus.DELIVERY_READY,
                reason_code="DELIVERY_POLICY_ALLOWED",
                request_id=request_id,
            )
        elif policy.decision == PolicyDecision.REVIEW:
            _audit_transition(
                scope.journey,
                target=JourneyStatus.REVIEW,
                reason_code="DELIVERY_POLICY_REVIEW",
                request_id=request_id,
            )
            handoff = Handoff.objects.create(
                organization_id=scope.journey.organization_id,
                execution_mode=scope.journey.execution_mode,
                correlation_id=scope.journey.correlation_id,
                simulation=scope.journey.simulation,
                scenario_id=scope.journey.scenario_id,
                subject_type="PROSPECT_JOURNEY",
                subject_id=scope.journey.id,
                journey=scope.journey,
                handoff_type=HandoffType.POLICY_REVIEW,
                reason_codes=list(policy_reason_codes),
                priority=90,
                status=HandoffStatus.OPEN,
                opened_at=now,
            )

        scope.journey.delivery_readiness = readiness.readiness
        scope.journey.latest_policy_decision = policy_row
        update_fields = [
            "delivery_readiness",
            "latest_policy_decision",
            "version",
            "updated_at",
        ]
        if page_row is not None:
            scope.journey.personalized_page_version = page_row
            update_fields.append("personalized_page_version")
        if handoff is not None:
            scope.journey.handoff = handoff
            update_fields.append("handoff")
        scope.journey.version += 1
        scope.journey.save(update_fields=update_fields)
        AuditEvent.objects.create(
            organization_id=scope.journey.organization_id,
            execution_mode=scope.journey.execution_mode,
            actor_type=ActorType.SYSTEM,
            actor_id="growth-journey-preparation-service",
            action="prospect_journey.delivery_prepared",
            entity_type="ProspectJourney",
            entity_id=scope.journey.id,
            before={"operation_ref": operation_ref},
            after={
                "delivery_readiness": readiness.readiness,
                "policy_decision": policy.decision,
                "reason_codes": list(policy_reason_codes),
                "content_audit_version": CLAIM_AUDIT_VERSION,
                "content_audit_offending_evidence": _content_audit_evidence(content_audit),
                "input_fingerprint": input_fingerprint,
            },
            request_id=request_id,
        )
        return JourneyPreparationResult(
            journey_id=scope.journey.id,
            journey_status=scope.journey.status,
            delivery_readiness=scope.journey.delivery_readiness,
            policy_decision=policy_row.decision,
            policy_decision_id=policy_row.id,
            channel_endpoint_id=endpoint_row.id if endpoint_row else None,
            page_version_id=page_row.id if page_row else None,
            message_version_id=message_row.id if message_row else None,
            handoff_id=handoff.id if handoff else None,
            input_fingerprint=input_fingerprint,
            created=True,
        )


def prepare_journey_for_delivery(
    *,
    organization_id: UUID,
    journey_id: UUID,
    provider_registry: ProviderRegistry,
    channel_provider_id: str,
    page_provider_id: str,
    provider_scenario_id: str,
    template_version: str,
    approved_claim_refs: Sequence[str],
    page_modules: Sequence[PageModule],
    message_type: str,
    message_content_ref: str,
    message_subject: str,
    message_body: str,
    sender_identity_ref: str,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    request_id: str = "",
    prepared_at: datetime | None = None,
) -> JourneyPreparationResult:
    """Prepare one eligible Journey through deterministic policy.

    DRY_RUN Journeys prepare simulated private pages through simulation
    providers; LIVE Journeys prepare real controlled-preview pages and real
    corporate channels through a shadow-only LIVE registry.  In both modes the
    preparation never sends.  A successful result only advances the Journey
    to ``DELIVERY_READY``; a later send-intent service must still execute the
    PREPARED→SUBMITTED linearization transaction and atomically re-verify the
    LIVE admission and automation gates that preparation leaves unasserted.
    """

    claims = _canonical_items(approved_claim_refs, field="approved_claim_refs")
    modules = _canonical_modules(page_modules)
    for field, value in (
        ("channel_provider_id", channel_provider_id),
        ("page_provider_id", page_provider_id),
        ("template_version", template_version),
        ("message_type", message_type),
        ("message_content_ref", message_content_ref),
        ("message_subject", message_subject),
        ("message_body", message_body),
        ("sender_identity_ref", sender_identity_ref),
        ("idempotency_key", idempotency_key),
    ):
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            _fail("PREPARATION_INPUT_INVALID", f"{field} must be a canonical non-empty string")
    if (
        not isinstance(action_version, int)
        or isinstance(action_version, bool)
        or action_version < 1
    ):
        _fail("PREPARATION_INPUT_INVALID", "action_version must be a positive integer")
    if not isinstance(logical_operation_id, UUID):
        _fail("PREPARATION_INPUT_INVALID", "logical_operation_id must be a UUID")
    if prepared_at is not None and (prepared_at.tzinfo is None or prepared_at.utcoffset() is None):
        _fail("PREPARATION_INPUT_INVALID", "prepared_at must be timezone-aware")

    journey = _get_unlocked_journey(organization_id=organization_id, journey_id=journey_id)
    if (
        not isinstance(provider_scenario_id, str)
        or provider_scenario_id != provider_scenario_id.strip()
    ):
        _fail("PREPARATION_INPUT_INVALID", "provider_scenario_id must be a canonical string")
    if journey.simulation and not provider_scenario_id:
        _fail(
            "PREPARATION_INPUT_INVALID",
            "simulated preparation requires a non-empty provider scenario id",
        )
    if not journey.simulation and provider_scenario_id:
        _fail(
            "PREPARATION_INPUT_INVALID",
            "LIVE preparation must not carry a provider scenario id",
        )

    fingerprint = _input_fingerprint(
        journey_id=journey_id,
        channel_provider_id=channel_provider_id,
        page_provider_id=page_provider_id,
        provider_scenario_id=provider_scenario_id,
        template_version=template_version,
        approved_claim_refs=claims,
        page_modules=modules,
        message_type=message_type,
        message_content_ref=message_content_ref,
        message_subject=message_subject,
        message_body=message_body,
        sender_identity_ref=sender_identity_ref,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
        prepared_at=prepared_at,
    )
    op_ref = _operation_ref(logical_operation_id, action_version)
    existing = _existing_result(
        journey=journey,
        operation_ref=op_ref,
        input_fingerprint=fingerprint,
        provider_scenario_ref=provider_scenario_id,
    )
    if existing is not None:
        return existing
    _assert_scope_fences(
        _LockedScope(
            journey.campaign.team,
            journey.runtime_binding,
            journey.mandate,
            journey.hypothesis,
            journey.campaign,
            journey,
            journey.campaign.experiment or journey.campaign.growth_program,
        ),
        require_eligible=True,
    )
    audit = _audit_content(
        product_snapshot=journey.product_snapshot,
        approved_claim_refs=claims,
        page_modules=modules,
        message_subject=message_subject,
        message_body=message_body,
    )

    admission = _admit_providers(
        journey=journey,
        registry=provider_registry,
        channel_provider_id=channel_provider_id,
        page_provider_id=page_provider_id,
        template_version=template_version,
    )
    provider_preparation = None
    if audit.content_audit_passed:
        provider_preparation = _call_providers(
            journey=journey,
            admission=admission,
            provider_scenario_id=provider_scenario_id,
            template_version=template_version,
            approved_claim_refs=claims,
            page_modules=modules,
            logical_operation_id=logical_operation_id,
            action_version=action_version,
            idempotency_key=idempotency_key,
        )

    return _persist_preparation(
        organization_id=organization_id,
        journey_id=journey_id,
        provider_admission=admission,
        provider_preparation=provider_preparation,
        content_audit=audit,
        approved_claim_refs=claims,
        template_version=template_version,
        message_type=message_type,
        message_content_ref=message_content_ref,
        message_subject=message_subject,
        message_body=message_body,
        sender_identity_ref=sender_identity_ref,
        provider_scenario_id=provider_scenario_id,
        operation_ref=op_ref,
        input_fingerprint=fingerprint,
        request_id=request_id,
        prepared_at=prepared_at,
    )


def _followup_delivery_refs(
    schedule: FollowupSchedule,
    *,
    action_version: int,
) -> tuple[UUID, str]:
    return (
        uuid5(NAMESPACE_URL, f"showra-growth-followup:{schedule.id}"),
        f"followup:{schedule.journey_id}:v{action_version}",
    )


def _followup_input_fingerprint(
    *,
    journey_id: UUID,
    schedule_id: UUID,
    channel_endpoint_id: UUID,
    channel_provider_id: str,
    approved_claim_refs: tuple[str, ...],
    message_type: str,
    message_content_ref: str,
    message_subject: str,
    message_body: str,
    sender_identity_ref: str,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
) -> str:
    return canonical_sha256(
        {
            "schema_version": f"{PREPARATION_SCHEMA_VERSION}.followup",
            "journey_id": str(journey_id),
            "schedule_id": str(schedule_id),
            "channel_endpoint_id": str(channel_endpoint_id),
            "channel_provider_id": channel_provider_id,
            "approved_claim_refs": approved_claim_refs,
            "message_type": message_type,
            "message_content_ref": message_content_ref,
            "message_subject": message_subject,
            "message_body": message_body,
            "sender_identity_ref": sender_identity_ref,
            "logical_operation_id": str(logical_operation_id),
            "action_version": action_version,
            "idempotency_key": idempotency_key,
        }
    )


def _existing_followup_preparation(
    *,
    journey: ProspectJourney,
    schedule_id: UUID,
    operation_ref: str,
    fingerprint: str,
) -> JourneyFollowupPreparationResult | None:
    matches = [
        record
        for record in PolicyDecisionRecord.objects.filter(journey=journey).order_by(
            "created_at", "id"
        )
        if operation_ref in record.input_refs
    ]
    if not matches:
        return None
    if len(matches) != 1:
        _fail(
            "FOLLOWUP_PREPARATION_IDEMPOTENCY_INCOMPLETE",
            "follow-up operation has multiple policy records",
        )
    record = matches[0]
    if _fingerprint_ref(fingerprint) not in record.input_refs:
        _fail(
            "FOLLOWUP_PREPARATION_IDEMPOTENCY_CONFLICT",
            "follow-up operation was reused with different inputs",
        )
    refs = tuple(record.input_refs)
    endpoint_id = _ref_uuid(refs, "channel-endpoint:")
    page_id = _ref_uuid(refs, "page-version:")
    message_id = _ref_uuid(refs, "message-version:")
    if endpoint_id is None or page_id is None or message_id is None:
        _fail(
            "FOLLOWUP_PREPARATION_IDEMPOTENCY_INCOMPLETE",
            "follow-up preparation references are incomplete",
        )
    if not ChannelEndpoint.objects.filter(id=endpoint_id, journey=journey).exists():
        _fail("FOLLOWUP_PREPARATION_IDEMPOTENCY_INCOMPLETE", "channel endpoint is missing")
    if not PersonalizedPageVersion.objects.filter(id=page_id, journey=journey).exists():
        _fail("FOLLOWUP_PREPARATION_IDEMPOTENCY_INCOMPLETE", "page version is missing")
    if not MessageVersion.objects.filter(id=message_id, journey=journey).exists():
        _fail("FOLLOWUP_PREPARATION_IDEMPOTENCY_INCOMPLETE", "message version is missing")
    return JourneyFollowupPreparationResult(
        journey_id=journey.id,
        schedule_id=schedule_id,
        delivery_readiness=journey.delivery_readiness,
        policy_decision=record.decision,
        policy_decision_id=record.id,
        channel_endpoint_id=endpoint_id,
        page_version_id=page_id,
        message_version_id=message_id,
        input_fingerprint=fingerprint,
        created=False,
    )


def _admit_followup_channel_provider(
    *,
    registry: ProviderRegistry,
    channel_provider_id: str,
):
    """Admit the follow-up channel provider for the registry's execution mode.

    DRY_RUN keeps the zero-side-effect simulation-ledger contract.  LIVE
    requires a shadow-allowed real provider whose descriptor truthfully
    declares network access and customer side effects; the campaign
    authorization fence re-verifies the client grant at the linearization
    point, so capability alone is never a send permit.
    """
    if registry.execution_mode is not ProviderExecutionMode.DRY_RUN:
        if registry.execution_mode is not ProviderExecutionMode.LIVE:
            _fail("PROVIDER_MODE_MISMATCH", "follow-up requires a DRY_RUN or LIVE registry")
        try:
            channel = registry.channel(
                channel_provider_id,
                required_delivery_capability=DeliveryCapability.SANDBOX_ALLOWLIST,
            )
        except ProviderRegistryError as exc:
            _fail(exc.code, str(exc))
        capabilities = channel.capabilities()
        descriptor = capabilities.descriptor
        if (
            descriptor.simulation
            or not descriptor.network_access
            or not descriptor.customer_side_effects
            or capabilities.delivery_capability is not DeliveryCapability.SANDBOX_ALLOWLIST
        ):
            _fail(
                "LIVE_PROVIDER_CAPABILITY_INVALID",
                "LIVE follow-up requires a real-egress, side-effect-capable provider",
            )
        return capabilities
    try:
        channel = registry.channel(
            channel_provider_id,
            required_delivery_capability=DeliveryCapability.SIMULATION_LEDGER,
        )
    except ProviderRegistryError as exc:
        _fail(exc.code, str(exc))
    capabilities = channel.capabilities()
    descriptor = capabilities.descriptor
    if (
        not descriptor.simulation
        or descriptor.network_access
        or descriptor.customer_side_effects
        or capabilities.delivery_capability is not DeliveryCapability.SIMULATION_LEDGER
    ):
        _fail(
            "DRY_RUN_PROVIDER_CAPABILITY_MISMATCH",
            "follow-up provider must be a zero-side-effect simulation ledger",
        )
    return capabilities


@transaction.atomic
def prepare_followup_for_delivery(
    *,
    organization_id: UUID,
    journey_id: UUID,
    schedule_id: UUID,
    channel_endpoint_id: UUID,
    provider_registry: ProviderRegistry,
    channel_provider_id: str,
    approved_claim_refs: Sequence[str],
    message_type: str,
    message_content_ref: str,
    message_subject: str,
    message_body: str,
    sender_identity_ref: str,
    logical_operation_id: UUID,
    action_version: int,
    idempotency_key: str,
    prepared_at: datetime | None = None,
    request_id: str = "",
) -> JourneyFollowupPreparationResult:
    """Create a fresh audited Message and Policy for one claimed follow-up.

    The open ``FollowupSchedule`` is the authorization object.  This service
    never sends and never changes the Journey back to ``DELIVERY_READY``; the
    delivery service independently rechecks the same schedule fence before its
    PREPARED→SUBMITTED linearization point.
    """

    now = prepared_at or timezone.now()
    if now.tzinfo is None or now.utcoffset() is None:
        _fail("PREPARATION_INPUT_INVALID", "prepared_at must be timezone-aware")
    claims = _canonical_items(approved_claim_refs, field="approved_claim_refs")
    for field, value in (
        ("channel_provider_id", channel_provider_id),
        ("message_type", message_type),
        ("message_content_ref", message_content_ref),
        ("message_subject", message_subject),
        ("message_body", message_body),
        ("sender_identity_ref", sender_identity_ref),
        ("idempotency_key", idempotency_key),
    ):
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            _fail("PREPARATION_INPUT_INVALID", f"{field} must be a canonical non-empty string")
    if (
        not isinstance(action_version, int)
        or isinstance(action_version, bool)
        or action_version < 1
        or not isinstance(logical_operation_id, UUID)
    ):
        _fail("PREPARATION_INPUT_INVALID", "follow-up delivery reference is invalid")

    capabilities = _admit_followup_channel_provider(
        registry=provider_registry,
        channel_provider_id=channel_provider_id,
    )
    fingerprint = _followup_input_fingerprint(
        journey_id=journey_id,
        schedule_id=schedule_id,
        channel_endpoint_id=channel_endpoint_id,
        channel_provider_id=channel_provider_id,
        approved_claim_refs=claims,
        message_type=message_type,
        message_content_ref=message_content_ref,
        message_subject=message_subject,
        message_body=message_body,
        sender_identity_ref=sender_identity_ref,
        logical_operation_id=logical_operation_id,
        action_version=action_version,
        idempotency_key=idempotency_key,
    )
    operation_ref = f"followup-preparation-operation:{logical_operation_id}:v{action_version}"

    scope = _get_locked_scope(organization_id=organization_id, journey_id=journey_id)
    existing = _existing_followup_preparation(
        journey=scope.journey,
        schedule_id=schedule_id,
        operation_ref=operation_ref,
        fingerprint=fingerprint,
    )
    if existing is not None:
        return existing
    _assert_scope_fences(scope, require_eligible=False)
    if scope.journey.status != JourneyStatus.SENT:
        _fail("FOLLOWUP_JOURNEY_STATE_INVALID", "follow-up preparation requires a SENT Journey")
    try:
        schedule = FollowupSchedule.objects.select_for_update().get(
            id=schedule_id,
            journey=scope.journey,
            organization_id=organization_id,
        )
        endpoint = ChannelEndpoint.objects.select_for_update().get(
            id=channel_endpoint_id,
            journey=scope.journey,
            organization_id=organization_id,
        )
        page = PersonalizedPageVersion.objects.select_for_update().get(
            id=scope.journey.personalized_page_version_id,
            journey=scope.journey,
            organization_id=organization_id,
        )
    except (
        FollowupSchedule.DoesNotExist,
        ChannelEndpoint.DoesNotExist,
        PersonalizedPageVersion.DoesNotExist,
    ):
        _fail("FOLLOWUP_PREPARATION_SCOPE_NOT_FOUND", "follow-up scope is incomplete")

    expected_operation_id, expected_key = _followup_delivery_refs(
        schedule,
        action_version=action_version,
    )
    if (
        schedule.status != FollowupStatus.DUE
        or schedule.stop_reason != "FOLLOWUP_DELIVERY_PENDING"
        or schedule.completed_followups + 1 != action_version
        or logical_operation_id != expected_operation_id
        or idempotency_key != expected_key
    ):
        _fail(
            "FOLLOWUP_DELIVERY_FENCE_MISMATCH",
            "follow-up schedule does not authorize this delivery operation",
        )
    if AutomationStopLatch.objects.filter(journey=scope.journey).exists():
        _fail("AUTOMATION_STOP_LATCH_ACTIVE", "Journey automation is stopped")
    if _suppression_active(scope.journey, now=now):
        _fail("SUPPRESSION_ACTIVE", "account is actively suppressed")

    provider_binding = _provider_binding_version(capabilities)
    channel_authorized = (
        endpoint.authorization_basis in _PUBLIC_OR_AUTHORIZED_BASES
        and capabilities.official_or_authorized_interface
        and not capabilities.requires_human_login
        and not capabilities.requires_captcha
    )
    channel_valid = (
        endpoint.status == ChannelEndpointStatus.VALID
        and endpoint.provider_binding_version == provider_binding
        and (endpoint.valid_until is None or endpoint.valid_until > now)
    )
    page_ready = page.status == PageStatus.READY and page.expires_at > now
    page_accessible = page_ready and not page.public_access
    if set(claims) != {str(value) for value in page.approved_claim_refs}:
        _fail("CLAIM_SET_MISMATCH", "follow-up must use the pinned page Claim set")

    audit = _audit_content(
        product_snapshot=scope.journey.product_snapshot,
        approved_claim_refs=claims,
        page_modules=(),
        message_subject=message_subject,
        message_body=message_body,
    )
    message_payload = {
        "schema_version": f"{PREPARATION_SCHEMA_VERSION}.followup",
        "journey_id": str(scope.journey.id),
        "schedule_id": str(schedule.id),
        "page_version_id": str(page.id),
        "message_type": message_type,
        "content_ref": message_content_ref,
        "subject": message_subject,
        "body": message_body,
        "approved_claim_refs": claims,
        "sender_identity_ref": sender_identity_ref,
        "logical_operation_id": str(logical_operation_id),
        "action_version": action_version,
    }
    message = MessageVersion.objects.create(
        organization_id=scope.journey.organization_id,
        execution_mode=scope.journey.execution_mode,
        correlation_id=scope.journey.correlation_id,
        simulation=scope.journey.simulation,
        scenario_id=scope.journey.scenario_id,
        journey=scope.journey,
        page_version=page,
        version=_next_version(MessageVersion, scope.journey),
        message_type=message_type,
        content_ref=message_content_ref,
        content_hash=canonical_sha256(message_payload),
        approved_claim_refs=list(claims),
        claim_audit_version=CLAIM_AUDIT_VERSION,
        audit_reason_codes=list(audit.reason_codes),
        status=(MessageStatus.READY if audit.content_audit_passed else MessageStatus.BLOCKED),
        audited_at=now,
    )
    refs = (
        operation_ref,
        _fingerprint_ref(fingerprint),
        f"followup-schedule:{schedule.id}",
        f"channel-endpoint:{endpoint.id}",
        f"page-version:{page.id}",
        f"message-version:{message.id}",
        f"mandate:{scope.mandate.id}:v{scope.mandate.version}",
        f"hypothesis:{scope.hypothesis.id}:v{scope.hypothesis.version}",
        f"claim-audit:{CLAIM_AUDIT_VERSION}",
        f"runtime-binding:{scope.binding.id}:epoch{scope.binding.activation_epoch}:generation{scope.binding.generation}",
    )
    readiness, policy = _build_policy_inputs(
        scope=scope,
        content_audit=audit,
        channel_valid=channel_valid,
        channel_authorized=channel_authorized,
        page_ready=page_ready,
        page_accessible=page_accessible,
        message_ready=message.status == MessageStatus.READY,
        suppression_active=False,
        frequency_available=_frequency_available(
            scope,
            provider_daily_limit=capabilities.daily_limit,
            now=now,
        ),
        budget_available=_budget_available(
            scope,
            fee_micros=capabilities.fee_micros_per_send,
        ),
        duplicate_delivery=False,
        sender_identity_valid=bool(sender_identity_ref.strip()),
        unsubscribe_supported=capabilities.supports_unsubscribe,
        provider_mode_matches=True,
        provider_allows_automatic_send=True,
        input_refs=refs,
    )
    policy_reason_codes = _content_policy_reason_codes(policy.reason_codes, audit)
    valid_until = _policy_valid_until(
        now=now,
        mandate=scope.mandate,
        endpoint_valid_until=endpoint.valid_until,
        page_expires_at=page.expires_at,
    )
    if valid_until <= now:
        _fail("FOLLOWUP_POLICY_ALREADY_EXPIRED", "follow-up policy has no valid send window")
    prior_policy = scope.journey.latest_policy_decision
    if prior_policy is not None and prior_policy.status == PolicyRecordStatus.ACTIVE:
        prior_policy.status = PolicyRecordStatus.INVALIDATED
        prior_policy.invalidated_at = now
        prior_policy.save(update_fields=["status", "invalidated_at", "updated_at"])
    policy_record = PolicyDecisionRecord.objects.create(
        organization_id=scope.journey.organization_id,
        execution_mode=scope.journey.execution_mode,
        correlation_id=scope.journey.correlation_id,
        simulation=scope.journey.simulation,
        scenario_id=scope.journey.scenario_id,
        journey=scope.journey,
        decision=policy.decision,
        input_refs=list(refs),
        input_hash=policy.input_hash,
        rule_bundle_version=policy.rule_bundle_version,
        reason_codes=list(policy_reason_codes),
        status=PolicyRecordStatus.ACTIVE,
        valid_until=valid_until,
    )
    scope.journey.delivery_readiness = readiness.readiness
    scope.journey.latest_policy_decision = policy_record
    scope.journey.version += 1
    scope.journey.save(
        update_fields=["delivery_readiness", "latest_policy_decision", "version", "updated_at"]
    )
    AuditEvent.objects.create(
        organization_id=scope.journey.organization_id,
        execution_mode=scope.journey.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-followup-preparation-service",
        action="prospect_journey.followup_prepared",
        entity_type="ProspectJourney",
        entity_id=scope.journey.id,
        before={"followup_schedule_id": str(schedule.id)},
        after={
            "delivery_readiness": readiness.readiness,
            "policy_decision": policy.decision,
            "reason_codes": list(policy_reason_codes),
            "content_audit_version": CLAIM_AUDIT_VERSION,
            "content_audit_offending_evidence": _content_audit_evidence(audit),
            "input_fingerprint": fingerprint,
        },
        request_id=request_id,
    )
    return JourneyFollowupPreparationResult(
        journey_id=scope.journey.id,
        schedule_id=schedule.id,
        delivery_readiness=readiness.readiness,
        policy_decision=policy.decision,
        policy_decision_id=policy_record.id,
        channel_endpoint_id=endpoint.id,
        page_version_id=page.id,
        message_version_id=message.id,
        input_fingerprint=fingerprint,
        created=True,
    )
