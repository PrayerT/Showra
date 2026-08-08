"""Deterministic account-research gates and ranking score for Slice 3.

This module consumes canonical, evidence-backed classifications. It performs no
ORM, network, Provider, or model I/O. AccountMatchScore is retained on the
decision solely for ranking; eligibility is derived only from the six gates.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

ACCOUNT_GATE_RULE_VERSION = "account-gates-v1"
ACCOUNT_MATCH_SCORE_VERSION = "account-match-score-v1"

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
ContentHash = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class StrictAccountDTO(BaseModel):
    """Reject undeclared fields, scalar coercion, and post-validation mutation."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AccountGateOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class AccountGateCode(StrEnum):
    ENTITY_IDENTITY = "ENTITY_IDENTITY"
    DIRECT_PROCUREMENT_CHAIN = "DIRECT_PROCUREMENT_CHAIN"
    APPLICATION_TECHNICAL_FIT = "APPLICATION_TECHNICAL_FIT"
    REGION = "REGION"
    ACCOUNT_TYPE = "ACCOUNT_TYPE"
    EXCLUSION = "EXCLUSION"


class AccountDecisionStatus(StrEnum):
    EXCLUDED = "EXCLUDED"
    REVIEW = "REVIEW"
    ELIGIBLE = "ELIGIBLE"


class ProductFamily(StrEnum):
    INDUSTRIAL_IRON_POWDER = "INDUSTRIAL_IRON_POWDER"
    SINTERED_GEAR = "SINTERED_GEAR"
    SINTERED_PUMP_ROTOR = "SINTERED_PUMP_ROTOR"
    SINTERED_BEARING_BUSHING = "SINTERED_BEARING_BUSHING"
    UNKNOWN = "UNKNOWN"


class CanonicalAccountType(StrEnum):
    POWER_TOOL_OEM = "POWER_TOOL_OEM"
    HYDRAULIC_EQUIPMENT_OEM = "HYDRAULIC_EQUIPMENT_OEM"
    INDUSTRIAL_EQUIPMENT_OEM = "INDUSTRIAL_EQUIPMENT_OEM"
    POWDER_METALLURGY_COMPONENT_MAKER = "POWDER_METALLURGY_COMPONENT_MAKER"
    UNKNOWN = "UNKNOWN"


class EntityIdentityStatus(StrEnum):
    VERIFIED_ACTIVE = "VERIFIED_ACTIVE"
    DISSOLVED = "DISSOLVED"
    UNKNOWN = "UNKNOWN"


class AccountBusinessRole(StrEnum):
    MANUFACTURER = "MANUFACTURER"
    BRAND_FULLY_OUTSOURCED = "BRAND_FULLY_OUTSOURCED"
    DISTRIBUTOR = "DISTRIBUTOR"
    RETAILER = "RETAILER"
    MARKETPLACE = "MARKETPLACE"
    UNKNOWN = "UNKNOWN"


class ProcurementRelationship(StrEnum):
    VERIFIED_EXTERNAL_BUYER = "VERIFIED_EXTERNAL_BUYER"
    DOES_NOT_PROCURE_COMPONENT_FAMILY = "DOES_NOT_PROCURE_COMPONENT_FAMILY"
    UNKNOWN = "UNKNOWN"


class ApplicationTechnicalFit(StrEnum):
    VERIFIED_COMPATIBLE = "VERIFIED_COMPATIBLE"
    INCOMPATIBLE = "INCOMPATIBLE"
    UNKNOWN = "UNKNOWN"


class ExclusionClassification(StrEnum):
    CLEAR = "CLEAR"
    COMPETITOR = "COMPETITOR"
    BLOCKLISTED = "BLOCKLISTED"
    UNKNOWN = "UNKNOWN"


def _canonical_text_items(values: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    if any(not value.strip() or value != value.strip() for value in values):
        raise ValueError(f"{field_name} must contain canonical non-empty strings")
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must contain unique items")
    return tuple(sorted(values))


class AccountResearchEvidenceV1(StrictAccountDTO):
    entity_identity: tuple[NonEmptyText, ...]
    product_family: tuple[NonEmptyText, ...]
    direct_procurement_chain: tuple[NonEmptyText, ...]
    application_technical_fit: tuple[NonEmptyText, ...]
    region: tuple[NonEmptyText, ...]
    account_type: tuple[NonEmptyText, ...]
    exclusion: tuple[NonEmptyText, ...]
    mandate_scope: tuple[NonEmptyText, ...] = Field(min_length=1)

    @field_validator(
        "entity_identity",
        "product_family",
        "direct_procurement_chain",
        "application_technical_fit",
        "region",
        "account_type",
        "exclusion",
        "mandate_scope",
    )
    @classmethod
    def canonical_evidence_refs(
        cls,
        values: tuple[str, ...],
        info,
    ) -> tuple[str, ...]:
        return _canonical_text_items(values, field_name=info.field_name)


class AccountMatchScoreSignalsV1(StrictAccountDTO):
    product_fit: StrictInt = Field(ge=0, le=35)
    demand_signal: StrictInt = Field(ge=0, le=30)
    signal_freshness: StrictInt = Field(ge=0, le=15)
    account_value: StrictInt = Field(ge=0, le=10)
    reachability: StrictInt = Field(ge=0, le=10)

    @property
    def total(self) -> int:
        return sum(
            (
                self.product_fit,
                self.demand_signal,
                self.signal_freshness,
                self.account_value,
                self.reachability,
            )
        )


class AccountResearchInputV1(StrictAccountDTO):
    schema_version: Literal["showra.growth.account-research-input.v1"] = (
        "showra.growth.account-research-input.v1"
    )
    account_ref: NonEmptyText
    product_market_hypothesis_ref: NonEmptyText
    product_family: ProductFamily
    entity_identity_status: EntityIdentityStatus
    account_business_role: AccountBusinessRole
    procurement_relationship: ProcurementRelationship
    application_technical_fit: ApplicationTechnicalFit
    account_region: NonEmptyText | None
    allowed_regions: tuple[NonEmptyText, ...] = Field(min_length=1)
    blocked_regions: tuple[NonEmptyText, ...] = ()
    account_type: CanonicalAccountType
    allowed_account_types: tuple[CanonicalAccountType, ...] = Field(min_length=1)
    exclusion_classification: ExclusionClassification
    evidence: AccountResearchEvidenceV1
    score_signals: AccountMatchScoreSignalsV1

    @field_validator("allowed_regions", "blocked_regions")
    @classmethod
    def canonical_regions(cls, values: tuple[str, ...], info) -> tuple[str, ...]:
        return _canonical_text_items(values, field_name=info.field_name)

    @field_validator("allowed_account_types")
    @classmethod
    def canonical_account_types(
        cls,
        values: tuple[CanonicalAccountType, ...],
    ) -> tuple[CanonicalAccountType, ...]:
        if CanonicalAccountType.UNKNOWN in values:
            raise ValueError("allowed_account_types cannot contain UNKNOWN")
        if len(values) != len(set(values)):
            raise ValueError("allowed_account_types must contain unique items")
        return tuple(sorted(values, key=str))

    @model_validator(mode="after")
    def evidence_and_scope_are_coherent(self) -> AccountResearchInputV1:
        if set(self.allowed_regions) & set(self.blocked_regions):
            raise ValueError("allowed_regions and blocked_regions cannot overlap")

        required: list[tuple[bool, tuple[str, ...], str]] = [
            (
                self.entity_identity_status != EntityIdentityStatus.UNKNOWN,
                self.evidence.entity_identity,
                "entity_identity",
            ),
            (
                self.product_family != ProductFamily.UNKNOWN,
                self.evidence.product_family,
                "product_family",
            ),
            (
                self.account_business_role != AccountBusinessRole.UNKNOWN
                or self.procurement_relationship != ProcurementRelationship.UNKNOWN,
                self.evidence.direct_procurement_chain,
                "direct_procurement_chain",
            ),
            (
                self.application_technical_fit != ApplicationTechnicalFit.UNKNOWN,
                self.evidence.application_technical_fit,
                "application_technical_fit",
            ),
            (self.account_region is not None, self.evidence.region, "region"),
            (
                self.account_type != CanonicalAccountType.UNKNOWN,
                self.evidence.account_type,
                "account_type",
            ),
            (
                self.exclusion_classification != ExclusionClassification.UNKNOWN,
                self.evidence.exclusion,
                "exclusion",
            ),
        ]
        for is_required, evidence_refs, field_name in required:
            if is_required and not evidence_refs:
                raise ValueError(f"{field_name} classification requires evidence")
        return self


class AccountGateDecisionV1(StrictAccountDTO):
    gate_code: AccountGateCode
    outcome: AccountGateOutcome
    reason_codes: tuple[NonEmptyText, ...] = Field(min_length=1)
    evidence_refs: tuple[NonEmptyText, ...]

    @field_validator("reason_codes", "evidence_refs")
    @classmethod
    def canonical_items(cls, values: tuple[str, ...], info) -> tuple[str, ...]:
        return _canonical_text_items(values, field_name=info.field_name)


class AccountMatchScoreV1(StrictAccountDTO):
    score_version: Literal["account-match-score-v1"] = ACCOUNT_MATCH_SCORE_VERSION
    product_fit: StrictInt = Field(ge=0, le=35)
    demand_signal: StrictInt = Field(ge=0, le=30)
    signal_freshness: StrictInt = Field(ge=0, le=15)
    account_value: StrictInt = Field(ge=0, le=10)
    reachability: StrictInt = Field(ge=0, le=10)
    total: StrictInt = Field(ge=0, le=100)

    @model_validator(mode="after")
    def total_matches_dimensions(self) -> AccountMatchScoreV1:
        expected = sum(
            (
                self.product_fit,
                self.demand_signal,
                self.signal_freshness,
                self.account_value,
                self.reachability,
            )
        )
        if self.total != expected:
            raise ValueError("total must equal the five AccountMatchScore dimensions")
        return self


class AccountResearchDecisionV1(StrictAccountDTO):
    schema_version: Literal["showra.growth.account-research-decision.v1"] = (
        "showra.growth.account-research-decision.v1"
    )
    account_ref: NonEmptyText
    product_market_hypothesis_ref: NonEmptyText
    status: AccountDecisionStatus
    gates: tuple[AccountGateDecisionV1, ...] = Field(min_length=6, max_length=6)
    account_match_score: AccountMatchScoreV1
    reason_codes: tuple[NonEmptyText, ...] = Field(min_length=1)
    evidence_refs: tuple[NonEmptyText, ...]
    rule_version: Literal["account-gates-v1"] = ACCOUNT_GATE_RULE_VERSION
    input_hash: ContentHash

    @field_validator("reason_codes", "evidence_refs")
    @classmethod
    def canonical_items(cls, values: tuple[str, ...], info) -> tuple[str, ...]:
        return _canonical_text_items(values, field_name=info.field_name)

    @model_validator(mode="after")
    def gate_set_and_status_are_consistent(self) -> AccountResearchDecisionV1:
        expected_codes = tuple(AccountGateCode)
        actual_codes = tuple(gate.gate_code for gate in self.gates)
        if actual_codes != expected_codes:
            raise ValueError("gates must contain the six canonical gates in order")
        expected_status = _status_from_gates(self.gates)
        if self.status != expected_status:
            raise ValueError("status must be derived solely from gate outcomes")
        return self


_DIRECT_ACCOUNT_TYPES: dict[ProductFamily, frozenset[CanonicalAccountType]] = {
    ProductFamily.INDUSTRIAL_IRON_POWDER: frozenset(
        {CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER}
    ),
    ProductFamily.SINTERED_GEAR: frozenset({CanonicalAccountType.POWER_TOOL_OEM}),
    ProductFamily.SINTERED_PUMP_ROTOR: frozenset({CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM}),
    ProductFamily.SINTERED_BEARING_BUSHING: frozenset(
        {CanonicalAccountType.INDUSTRIAL_EQUIPMENT_OEM}
    ),
}

_NON_BUYER_ROLES: dict[AccountBusinessRole, str] = {
    AccountBusinessRole.DISTRIBUTOR: "ACCOUNT_IS_DISTRIBUTOR",
    AccountBusinessRole.RETAILER: "ACCOUNT_IS_RETAILER",
    AccountBusinessRole.MARKETPLACE: "ACCOUNT_IS_MARKETPLACE",
}


def _unique_ordered(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _gate(
    gate_code: AccountGateCode,
    outcome: AccountGateOutcome,
    reason_code: str,
    evidence_refs: tuple[str, ...],
) -> AccountGateDecisionV1:
    return AccountGateDecisionV1(
        gate_code=gate_code,
        outcome=outcome,
        reason_codes=(reason_code,),
        evidence_refs=evidence_refs,
    )


def _entity_identity_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    outcome, reason = {
        EntityIdentityStatus.VERIFIED_ACTIVE: (
            AccountGateOutcome.PASS,
            "ENTITY_IDENTITY_VERIFIED",
        ),
        EntityIdentityStatus.DISSOLVED: (
            AccountGateOutcome.FAIL,
            "ENTITY_DISSOLVED",
        ),
        EntityIdentityStatus.UNKNOWN: (
            AccountGateOutcome.UNKNOWN,
            "ENTITY_IDENTITY_NOT_VERIFIED",
        ),
    }[value.entity_identity_status]
    return _gate(AccountGateCode.ENTITY_IDENTITY, outcome, reason, value.evidence.entity_identity)


def _direct_procurement_chain_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    refs = _unique_ordered(
        (
            *value.evidence.product_family,
            *value.evidence.direct_procurement_chain,
            *value.evidence.account_type,
        )
    )
    if value.account_business_role in _NON_BUYER_ROLES:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.FAIL,
            _NON_BUYER_ROLES[value.account_business_role],
            refs,
        )
    if value.account_business_role == AccountBusinessRole.BRAND_FULLY_OUTSOURCED:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.UNKNOWN,
            "BRAND_COMPONENT_PROCUREMENT_NOT_PROVEN",
            refs,
        )
    if value.account_business_role == AccountBusinessRole.UNKNOWN:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.UNKNOWN,
            "ACCOUNT_BUSINESS_ROLE_UNKNOWN",
            refs,
        )

    expected_account_types = _DIRECT_ACCOUNT_TYPES.get(value.product_family)
    if expected_account_types is None:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.UNKNOWN,
            "PRODUCT_FAMILY_UNKNOWN",
            refs,
        )
    if value.account_type == CanonicalAccountType.UNKNOWN:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.UNKNOWN,
            "ACCOUNT_TYPE_UNKNOWN",
            refs,
        )
    if value.account_type not in expected_account_types:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.FAIL,
            "TARGET_ACCOUNT_NOT_DIRECT_BUYER",
            refs,
        )
    if value.procurement_relationship == ProcurementRelationship.DOES_NOT_PROCURE_COMPONENT_FAMILY:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.FAIL,
            "ACCOUNT_DOES_NOT_PROCURE_COMPONENT_FAMILY",
            refs,
        )
    if value.procurement_relationship == ProcurementRelationship.UNKNOWN:
        return _gate(
            AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
            AccountGateOutcome.UNKNOWN,
            "DIRECT_PROCUREMENT_NOT_PROVEN",
            refs,
        )
    return _gate(
        AccountGateCode.DIRECT_PROCUREMENT_CHAIN,
        AccountGateOutcome.PASS,
        "DIRECT_PROCUREMENT_CHAIN_VERIFIED",
        refs,
    )


def _application_fit_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    outcome, reason = {
        ApplicationTechnicalFit.VERIFIED_COMPATIBLE: (
            AccountGateOutcome.PASS,
            "APPLICATION_TECHNICAL_FIT_VERIFIED",
        ),
        ApplicationTechnicalFit.INCOMPATIBLE: (
            AccountGateOutcome.FAIL,
            "APPLICATION_TECHNICAL_FIT_FAILED",
        ),
        ApplicationTechnicalFit.UNKNOWN: (
            AccountGateOutcome.UNKNOWN,
            "APPLICATION_TECHNICAL_FIT_UNKNOWN",
        ),
    }[value.application_technical_fit]
    return _gate(
        AccountGateCode.APPLICATION_TECHNICAL_FIT,
        outcome,
        reason,
        value.evidence.application_technical_fit,
    )


def _region_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    refs = _unique_ordered((*value.evidence.region, *value.evidence.mandate_scope))
    if value.account_region is None:
        return _gate(
            AccountGateCode.REGION,
            AccountGateOutcome.UNKNOWN,
            "ACCOUNT_REGION_UNKNOWN",
            refs,
        )
    if value.account_region in value.blocked_regions:
        return _gate(
            AccountGateCode.REGION,
            AccountGateOutcome.FAIL,
            "REGION_BLOCKED_BY_MANDATE",
            refs,
        )
    if value.account_region not in value.allowed_regions:
        return _gate(
            AccountGateCode.REGION,
            AccountGateOutcome.FAIL,
            "REGION_OUTSIDE_MANDATE",
            refs,
        )
    return _gate(
        AccountGateCode.REGION,
        AccountGateOutcome.PASS,
        "REGION_ALLOWED_BY_MANDATE",
        refs,
    )


def _account_type_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    refs = _unique_ordered((*value.evidence.account_type, *value.evidence.mandate_scope))
    if value.account_type == CanonicalAccountType.UNKNOWN:
        return _gate(
            AccountGateCode.ACCOUNT_TYPE,
            AccountGateOutcome.UNKNOWN,
            "ACCOUNT_TYPE_UNKNOWN",
            refs,
        )
    if value.account_type not in value.allowed_account_types:
        return _gate(
            AccountGateCode.ACCOUNT_TYPE,
            AccountGateOutcome.FAIL,
            "ACCOUNT_TYPE_OUTSIDE_MANDATE",
            refs,
        )
    return _gate(
        AccountGateCode.ACCOUNT_TYPE,
        AccountGateOutcome.PASS,
        "ACCOUNT_TYPE_ALLOWED_BY_MANDATE",
        refs,
    )


def _exclusion_gate(value: AccountResearchInputV1) -> AccountGateDecisionV1:
    refs = _unique_ordered((*value.evidence.exclusion, *value.evidence.mandate_scope))
    outcome, reason = {
        ExclusionClassification.CLEAR: (
            AccountGateOutcome.PASS,
            "ACCOUNT_EXCLUSION_CHECK_CLEAR",
        ),
        ExclusionClassification.COMPETITOR: (
            AccountGateOutcome.FAIL,
            "ACCOUNT_IS_COMPETITOR",
        ),
        ExclusionClassification.BLOCKLISTED: (
            AccountGateOutcome.FAIL,
            "ACCOUNT_EXCLUDED_BY_POLICY",
        ),
        ExclusionClassification.UNKNOWN: (
            AccountGateOutcome.UNKNOWN,
            "COMPETITOR_OR_EXCLUSION_STATUS_UNKNOWN",
        ),
    }[value.exclusion_classification]
    return _gate(AccountGateCode.EXCLUSION, outcome, reason, refs)


def _status_from_gates(gates: tuple[AccountGateDecisionV1, ...]) -> AccountDecisionStatus:
    if any(gate.outcome == AccountGateOutcome.FAIL for gate in gates):
        return AccountDecisionStatus.EXCLUDED
    if any(gate.outcome == AccountGateOutcome.UNKNOWN for gate in gates):
        return AccountDecisionStatus.REVIEW
    return AccountDecisionStatus.ELIGIBLE


def _input_hash(value: AccountResearchInputV1) -> str:
    encoded = json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def evaluate_account_research(value: AccountResearchInputV1) -> AccountResearchDecisionV1:
    """Evaluate six hard gates, then attach a non-authoritative ranking score."""

    gates = (
        _entity_identity_gate(value),
        _direct_procurement_chain_gate(value),
        _application_fit_gate(value),
        _region_gate(value),
        _account_type_gate(value),
        _exclusion_gate(value),
    )
    status = _status_from_gates(gates)
    status_reason = {
        AccountDecisionStatus.EXCLUDED: "ACCOUNT_EXCLUDED_BY_HARD_GATE",
        AccountDecisionStatus.REVIEW: "ACCOUNT_REQUIRES_HUMAN_REVIEW",
        AccountDecisionStatus.ELIGIBLE: "ACCOUNT_ELIGIBLE",
    }[status]
    non_pass_reasons = tuple(
        reason
        for gate in gates
        if gate.outcome != AccountGateOutcome.PASS
        for reason in gate.reason_codes
    )
    signals = value.score_signals
    score = AccountMatchScoreV1(
        product_fit=signals.product_fit,
        demand_signal=signals.demand_signal,
        signal_freshness=signals.signal_freshness,
        account_value=signals.account_value,
        reachability=signals.reachability,
        total=signals.total,
    )
    return AccountResearchDecisionV1(
        account_ref=value.account_ref,
        product_market_hypothesis_ref=value.product_market_hypothesis_ref,
        status=status,
        gates=gates,
        account_match_score=score,
        reason_codes=_unique_ordered((status_reason, *non_pass_reasons)),
        evidence_refs=_unique_ordered(tuple(ref for gate in gates for ref in gate.evidence_refs)),
        input_hash=_input_hash(value),
    )
