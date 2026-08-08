"""Deterministic product-promotion readiness gates.

The engine is deliberately independent from Django persistence and AI output.  It
classifies the lightweight index first, then evaluates a validated immutable product
snapshot only when the index cannot fail the product conclusively.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite
from typing import Any

from .contracts import (
    CapacityStatus,
    CatalogPortfolioProductV1,
    CatalogProductSnapshotV1,
    CatalogPublicationStatus,
    EpistemicType,
)

_RFC3339_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d"
    r"(?:\.\d{1,6})?(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))$"
)


class GateOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class PromotionReadinessStatus(StrEnum):
    READY = "READY"
    NOT_READY = "NOT_READY"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class ReadinessStage(StrEnum):
    INDEX = "INDEX"
    FULL_SNAPSHOT = "FULL_SNAPSHOT"


class ReadinessRuleBundle(StrEnum):
    STRICT_V2 = "STRICT_V2"
    SINTERA_SIMULATION_V1 = "SINTERA_SIMULATION_V1"


@dataclass(frozen=True, slots=True)
class GateResult:
    gate_code: str
    outcome: GateOutcome
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReadinessDecision:
    stage: ReadinessStage
    status: PromotionReadinessStatus | None
    requires_full_snapshot: bool
    gates: tuple[GateResult, ...]

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return tuple(code for gate in self.gates for code in gate.reason_codes)


@dataclass(frozen=True, slots=True)
class ReadinessContext:
    excluded_product_ids: frozenset[str] = frozenset()
    allowed_regions: frozenset[str] = frozenset()
    has_simulation_override: bool = False
    rule_bundle: ReadinessRuleBundle | None = None
    evaluated_at: datetime | None = None

    @property
    def effective_rule_bundle(self) -> ReadinessRuleBundle:
        if self.rule_bundle is not None:
            return self.rule_bundle
        if self.has_simulation_override:
            # Compatibility for already-frozen v1 callers. New simulations should
            # name their rule bundle explicitly instead of relying on this branch.
            return ReadinessRuleBundle.SINTERA_SIMULATION_V1
        return ReadinessRuleBundle.STRICT_V2


SAFE_CTA_CAPABILITIES = frozenset(
    {
        "DRAWING_UPLOAD",
        "INQUIRY_SUBMISSION",
        "SAMPLE_REQUEST",
        "SPEC_SELECTION",
        "TECHNICAL_CONFIRMATION",
    }
)
MAX_CAPACITY_VALIDITY = timedelta(days=90)


def _gate(
    code: str,
    outcome: GateOutcome,
    *reason_codes: str,
) -> GateResult:
    return GateResult(code, outcome, tuple(reason_codes))


def _final_status(gates: tuple[GateResult, ...]) -> PromotionReadinessStatus:
    if any(gate.outcome == GateOutcome.FAIL for gate in gates):
        return PromotionReadinessStatus.NOT_READY
    if any(gate.outcome == GateOutcome.UNKNOWN for gate in gates):
        return PromotionReadinessStatus.REVIEW_REQUIRED
    return PromotionReadinessStatus.READY


def evaluate_index_readiness(
    product: CatalogPortfolioProductV1,
    *,
    context: ReadinessContext,
) -> ReadinessDecision:
    """Fail only on the versioned index-hard-fail allowlist.

    A declared DRY_RUN/SANDBOX override may make an otherwise claim-less product a
    detail candidate, but it cannot bypass publication, exclusion, unavailable
    capacity, or missing page media.
    """

    gates: list[GateResult] = []
    if product.status != CatalogPublicationStatus.PUBLISHED:
        reason = (
            "PRODUCT_ARCHIVED"
            if product.status == CatalogPublicationStatus.ARCHIVED
            else "PRODUCT_NOT_PUBLISHED"
        )
        gates.append(_gate("PUBLICATION", GateOutcome.FAIL, reason))
    else:
        gates.append(_gate("PUBLICATION", GateOutcome.PASS))

    if product.product_id in context.excluded_product_ids:
        gates.append(_gate("MANDATE_SCOPE", GateOutcome.FAIL, "MANDATE_PRODUCT_EXCLUDED"))
    else:
        gates.append(_gate("MANDATE_SCOPE", GateOutcome.PASS))

    if product.claim_summary.approved_count < 1:
        if context.has_simulation_override:
            gates.append(
                _gate(
                    "APPROVED_CLAIMS",
                    GateOutcome.UNKNOWN,
                    "SIMULATION_OVERRIDE_REQUIRES_FULL_VALIDATION",
                )
            )
        else:
            gates.append(_gate("APPROVED_CLAIMS", GateOutcome.FAIL, "NO_APPROVED_CLAIMS"))
    else:
        gates.append(_gate("APPROVED_CLAIMS", GateOutcome.PASS))

    if product.capacity_status == CapacityStatus.UNAVAILABLE:
        gates.append(_gate("CAPACITY", GateOutcome.FAIL, "CAPACITY_UNAVAILABLE"))
    elif product.capacity_status in {CapacityStatus.UNKNOWN, CapacityStatus.CONSTRAINED}:
        gates.append(_gate("CAPACITY", GateOutcome.UNKNOWN, "CAPACITY_REQUIRES_FULL_VALIDATION"))
    else:
        gates.append(_gate("CAPACITY", GateOutcome.PASS))

    if (
        not product.asset_summary.page_payload_ready
        or product.asset_summary.public_qa_passed_image_count < 1
    ):
        gates.append(_gate("PAGE_MEDIA", GateOutcome.FAIL, "NO_PAGE_READY_MEDIA"))
    else:
        gates.append(_gate("PAGE_MEDIA", GateOutcome.PASS))

    gate_tuple = tuple(gates)
    if any(gate.outcome == GateOutcome.FAIL for gate in gate_tuple):
        return ReadinessDecision(
            stage=ReadinessStage.INDEX,
            status=PromotionReadinessStatus.NOT_READY,
            requires_full_snapshot=False,
            gates=gate_tuple,
        )
    return ReadinessDecision(
        stage=ReadinessStage.INDEX,
        status=None,
        requires_full_snapshot=True,
        gates=gate_tuple,
    )


def _fact_completeness_gate(
    code: str,
    facts,
    *,
    empty_reason: str,
    unknown_reason: str,
    allow_empty_simulation_override: bool = False,
) -> GateResult:
    if not facts:
        if allow_empty_simulation_override:
            return _gate(code, GateOutcome.PASS)
        return _gate(code, GateOutcome.UNKNOWN, empty_reason)
    if any(
        fact.epistemic_type in {EpistemicType.HYPOTHESIS, EpistemicType.UNKNOWN} for fact in facts
    ):
        return _gate(code, GateOutcome.UNKNOWN, unknown_reason)
    return _gate(code, GateOutcome.PASS)


def _non_negative_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0
    return isinstance(value, float) and isfinite(value) and value >= 0


def _positive_number(value: Any) -> bool:
    return _non_negative_number(value) and value > 0


def _non_empty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _parse_rfc3339(value: Any) -> datetime | None:
    if not _non_empty_text(value) or _RFC3339_TIMESTAMP_RE.fullmatch(value) is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _commercial_constraints_gate(
    commercial: dict[str, Any],
    *,
    allowed_regions: frozenset[str],
) -> GateResult:
    if commercial.get("constraints_known") is not True:
        return _gate(
            "COMMERCIAL_CONSTRAINTS",
            GateOutcome.UNKNOWN,
            "COMMERCIAL_CONSTRAINTS_UNKNOWN",
        )

    reasons: list[str] = []
    declared_regions = commercial.get("allowed_regions")
    regions_are_known = (
        isinstance(declared_regions, list)
        and bool(declared_regions)
        and all(_non_empty_text(region) for region in declared_regions)
    )
    if not regions_are_known:
        reasons.append("DELIVERY_REGION_UNKNOWN")
    if not _non_negative_number(commercial.get("moq")):
        reasons.append("MOQ_UNKNOWN")
    if not _non_negative_number(commercial.get("lead_time_days")):
        reasons.append("LEAD_TIME_UNKNOWN")

    if regions_are_known and allowed_regions and not (set(declared_regions) & set(allowed_regions)):
        return _gate(
            "COMMERCIAL_CONSTRAINTS",
            GateOutcome.FAIL,
            "MANDATE_REGION_NOT_DELIVERABLE",
            *reasons,
        )
    if reasons:
        return _gate("COMMERCIAL_CONSTRAINTS", GateOutcome.UNKNOWN, *reasons)
    return _gate("COMMERCIAL_CONSTRAINTS", GateOutcome.PASS)


def _certification_scope_gate(
    certification: dict[str, Any],
    *,
    evidence_ids: set[str],
) -> GateResult:
    if certification.get("scope_known") is not True:
        return _gate(
            "CERTIFICATION_SCOPE",
            GateOutcome.UNKNOWN,
            "CERTIFICATION_SCOPE_UNKNOWN",
        )

    claim_policy = certification.get("claim_policy")
    outbound_allowed = certification.get(
        "external_claim_allowed",
        certification.get("outbound_claim_allowed"),
    )
    if claim_policy == "NO_CLAIM" or outbound_allowed is False:
        return _gate("CERTIFICATION_SCOPE", GateOutcome.PASS)
    if outbound_allowed is not True:
        return _gate(
            "CERTIFICATION_SCOPE",
            GateOutcome.UNKNOWN,
            "CERTIFICATION_OUTBOUND_POLICY_UNKNOWN",
        )

    outbound_scopes = certification.get("outbound_scopes")
    legacy_scopes = certification.get("scopes")
    scope_is_explicit = (
        isinstance(outbound_scopes, list)
        and bool(outbound_scopes)
        and all(_non_empty_text(scope) for scope in outbound_scopes)
    ) or (isinstance(legacy_scopes, dict) and bool(legacy_scopes))
    if not scope_is_explicit:
        return _gate(
            "CERTIFICATION_SCOPE",
            GateOutcome.UNKNOWN,
            "CERTIFICATION_OUTBOUND_SCOPE_UNKNOWN",
        )
    certification_evidence_ids = certification.get("evidence_ids")
    if (
        not isinstance(certification_evidence_ids, list)
        or not certification_evidence_ids
        or any(not _non_empty_text(item) for item in certification_evidence_ids)
    ):
        return _gate(
            "CERTIFICATION_SCOPE",
            GateOutcome.UNKNOWN,
            "CERTIFICATION_EVIDENCE_UNKNOWN",
        )
    if not set(certification_evidence_ids).issubset(evidence_ids):
        return _gate(
            "CERTIFICATION_SCOPE",
            GateOutcome.FAIL,
            "CERTIFICATION_EVIDENCE_UNRESOLVED",
        )
    return _gate("CERTIFICATION_SCOPE", GateOutcome.PASS)


def _capacity_gate(
    capacity: dict[str, Any],
    *,
    evidence_ids: set[str],
    snapshot_created_at: str,
    evaluated_at: datetime | None,
    allow_simulation_override: bool,
) -> GateResult:
    status = capacity.get("status")
    if status == CapacityStatus.UNAVAILABLE:
        return _gate("CAPACITY", GateOutcome.FAIL, "CAPACITY_UNAVAILABLE")
    if status in {CapacityStatus.UNKNOWN, CapacityStatus.CONSTRAINED}:
        return _gate("CAPACITY", GateOutcome.UNKNOWN, "CAPACITY_REQUIRES_REVIEW")

    # Fixed DRY_RUN fixtures carry a signed scenario scope rather than real factory
    # capacity.  Preserve that simulation-only contract without treating it as LIVE
    # capacity evidence.
    if allow_simulation_override and capacity.get("scope") == "SMALL_BATCH_DRY_RUN":
        return _gate("CAPACITY", GateOutcome.PASS)

    reasons: list[str] = []
    if not _positive_number(capacity.get("quantity")):
        reasons.append("CAPACITY_QUANTITY_UNKNOWN")
    if not _non_empty_text(capacity.get("unit")):
        reasons.append("CAPACITY_UNIT_UNKNOWN")
    if not (
        _non_empty_text(capacity.get("period")) or _positive_number(capacity.get("horizon_days"))
    ):
        reasons.append("CAPACITY_PERIOD_UNKNOWN")
    source_ref = capacity.get("source_ref")
    if not _non_empty_text(source_ref):
        reasons.append("CAPACITY_SOURCE_UNKNOWN")
    elif (
        not source_ref.startswith("evidence:")
        or source_ref.removeprefix("evidence:") not in evidence_ids
    ):
        reasons.append("CAPACITY_SOURCE_UNVERIFIED")

    as_of = _parse_rfc3339(capacity.get("as_of"))
    valid_until = _parse_rfc3339(capacity.get("valid_until"))
    snapshot_time = _parse_rfc3339(snapshot_created_at)
    evaluation_time = evaluated_at or snapshot_time
    if as_of is None or valid_until is None:
        reasons.append("CAPACITY_FRESHNESS_UNKNOWN")
    elif (
        snapshot_time is None
        or evaluation_time is None
        or evaluation_time.tzinfo is None
        or evaluation_time.utcoffset() is None
        or evaluation_time < snapshot_time
        or as_of > snapshot_time
        or valid_until <= evaluation_time
        or valid_until <= as_of
        or evaluation_time - as_of > MAX_CAPACITY_VALIDITY
        or valid_until - as_of > MAX_CAPACITY_VALIDITY
    ):
        reasons.append("CAPACITY_FRESHNESS_INVALID")

    if reasons:
        return _gate("CAPACITY", GateOutcome.UNKNOWN, *reasons)
    return _gate("CAPACITY", GateOutcome.PASS)


def _cta_gate(capabilities: tuple[str, ...]) -> GateResult:
    if not capabilities:
        return _gate("CTA", GateOutcome.UNKNOWN, "CTA_CAPABILITY_UNKNOWN")
    if set(capabilities) - SAFE_CTA_CAPABILITIES:
        return _gate(
            "CTA",
            GateOutcome.FAIL,
            "CTA_CAPABILITY_NOT_ALLOWED",
        )
    return _gate("CTA", GateOutcome.PASS)


def evaluate_full_readiness(
    snapshot: CatalogProductSnapshotV1,
    *,
    context: ReadinessContext,
) -> ReadinessDecision:
    replays_simulation_v1 = (
        context.effective_rule_bundle == ReadinessRuleBundle.SINTERA_SIMULATION_V1
        and context.has_simulation_override
    )
    gates: list[GateResult] = []
    if snapshot.publication_status != CatalogPublicationStatus.PUBLISHED:
        gates.append(_gate("PUBLICATION", GateOutcome.FAIL, "PRODUCT_NOT_PUBLISHED"))
    else:
        gates.append(_gate("PUBLICATION", GateOutcome.PASS))

    if snapshot.catalog_product_id in context.excluded_product_ids:
        gates.append(_gate("MANDATE_SCOPE", GateOutcome.FAIL, "MANDATE_PRODUCT_EXCLUDED"))
    else:
        gates.append(_gate("MANDATE_SCOPE", GateOutcome.PASS))

    evidence_ids = {item.evidence_id for item in snapshot.evidence_refs}
    if not snapshot.approved_claims:
        gates.append(_gate("APPROVED_CLAIMS", GateOutcome.FAIL, "NO_APPROVED_CLAIMS"))
    elif any(
        not set(claim.evidence_ids).issubset(evidence_ids) for claim in snapshot.approved_claims
    ):
        gates.append(_gate("APPROVED_CLAIMS", GateOutcome.FAIL, "CLAIM_EVIDENCE_UNRESOLVED"))
    else:
        gates.append(_gate("APPROVED_CLAIMS", GateOutcome.PASS))

    traceable_facts = [
        *snapshot.facts,
        *snapshot.applications,
        *snapshot.technical_constraints,
    ]
    if any(
        fact.evidence_ids and not set(fact.evidence_ids).issubset(evidence_ids)
        for fact in traceable_facts
    ):
        gates.append(_gate("EVIDENCE_TRACEABILITY", GateOutcome.FAIL, "EVIDENCE_REF_UNRESOLVED"))
    else:
        gates.append(_gate("EVIDENCE_TRACEABILITY", GateOutcome.PASS))

    # The frozen SINTERA simulation-v1 oracle predates the separate APPLICATIONS
    # gate, so explicit simulation overrides replay its original gate set exactly.
    # Every non-simulation evaluation uses the strict rule bundle by default.
    if not replays_simulation_v1:
        gates.append(
            _fact_completeness_gate(
                "APPLICATIONS",
                snapshot.applications,
                empty_reason="APPLICATIONS_UNSPECIFIED",
                unknown_reason="APPLICATION_UNKNOWN",
            )
        )

    gates.append(
        _fact_completeness_gate(
            "TECHNICAL_CONSTRAINTS",
            snapshot.technical_constraints,
            empty_reason="TECHNICAL_CONSTRAINTS_UNSPECIFIED",
            unknown_reason="CRITICAL_TECHNICAL_CONSTRAINT_UNKNOWN",
            allow_empty_simulation_override=replays_simulation_v1,
        )
    )

    gates.append(
        _commercial_constraints_gate(
            snapshot.commercial_constraints,
            allowed_regions=context.allowed_regions,
        )
    )
    gates.append(
        _certification_scope_gate(
            snapshot.certification_snapshot,
            evidence_ids=evidence_ids,
        )
    )
    gates.append(
        _capacity_gate(
            snapshot.capacity_snapshot,
            evidence_ids=evidence_ids,
            snapshot_created_at=snapshot.created_at,
            evaluated_at=context.evaluated_at,
            allow_simulation_override=replays_simulation_v1,
        )
    )

    if (
        not snapshot.asset_summary.page_payload_ready
        or snapshot.asset_summary.public_qa_passed_image_count < 1
    ):
        gates.append(_gate("PAGE_MEDIA", GateOutcome.FAIL, "NO_PAGE_READY_MEDIA"))
    else:
        gates.append(_gate("PAGE_MEDIA", GateOutcome.PASS))

    gates.append(_cta_gate(snapshot.cta_capabilities))

    gate_tuple = tuple(gates)
    return ReadinessDecision(
        stage=ReadinessStage.FULL_SNAPSHOT,
        status=_final_status(gate_tuple),
        requires_full_snapshot=False,
        gates=gate_tuple,
    )
