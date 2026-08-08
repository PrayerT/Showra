"""Deterministic delivery readiness and outbound policy rules.

Agents may propose content and actions, but these pure functions own the final
machine decision.  They intentionally accept only frozen, structured inputs so
the same rules can be replayed in DRY_RUN, SANDBOX, and LIVE.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from portfolio.contracts import canonical_sha256

from .models import DeliveryReadiness, GateOutcome, PolicyDecision

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]


class StrictPolicyDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class RunnableState(StrEnum):
    RUNNABLE = "RUNNABLE"
    PAUSED = "PAUSED"
    TERMINAL = "TERMINAL"


class DeliveryReadinessInputV1(StrictPolicyDTO):
    schema_version: Literal["1.0"]
    entity_trusted: StrictBool
    direct_account_type_verified: StrictBool
    account_gate_status: GateOutcome
    channel_valid: StrictBool
    channel_authorized: StrictBool
    page_ready: StrictBool
    page_accessible: StrictBool
    message_ready: StrictBool
    all_claims_approved: StrictBool
    content_audit_passed: StrictBool
    contains_restricted_commitment: StrictBool
    suppression_active: StrictBool
    frequency_available: StrictBool
    budget_available: StrictBool
    duplicate_delivery: StrictBool
    sender_identity_valid: StrictBool
    unsubscribe_supported: StrictBool
    mandate_active: StrictBool
    team_active: StrictBool
    binding_current: StrictBool
    binding_running: StrictBool
    campaign_state: RunnableState
    parent_state: RunnableState
    stop_latch_active: StrictBool
    provider_mode_matches: StrictBool
    simulation_provider: StrictBool
    live_admission_approved: StrictBool
    input_refs: tuple[NonEmptyText, ...]


class DeliveryReadinessAssessment(StrictPolicyDTO):
    readiness: DeliveryReadiness
    reason_codes: tuple[NonEmptyText, ...]
    rule_bundle_version: NonEmptyText
    input_hash: NonEmptyText


class AutopilotPolicyInputV1(StrictPolicyDTO):
    schema_version: Literal["1.0"]
    hypothesis_status: Literal["TESTING", "VALIDATED"]
    account_gate_status: GateOutcome
    priority_band: Literal["A", "B", "C", "D"]
    delivery_readiness: DeliveryReadiness
    delivery_readiness_reason_codes: tuple[NonEmptyText, ...] = ()
    all_claims_approved: StrictBool
    contains_price_claim: StrictBool
    contains_delivery_commitment: StrictBool
    contains_certification_commitment: StrictBool
    contains_complex_technical_commitment: StrictBool
    corporate_or_authorized_channel: StrictBool
    suppression_active: StrictBool
    frequency_available: StrictBool
    budget_available: StrictBool
    duplicate_delivery: StrictBool
    mandate_active: StrictBool
    team_active: StrictBool
    binding_current: StrictBool
    campaign_state: RunnableState
    parent_state: RunnableState
    stop_latch_active: StrictBool
    provider_mode_matches: StrictBool
    provider_allows_automatic_send: StrictBool
    simulation_provider: StrictBool
    live_admission_approved: StrictBool
    input_refs: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def delivery_readiness_is_consistent(self) -> AutopilotPolicyInputV1:
        reasons = set(self.delivery_readiness_reason_codes)
        if len(reasons) != len(self.delivery_readiness_reason_codes):
            raise ValueError("delivery_readiness_reason_codes must be unique")
        if self.delivery_readiness == DeliveryReadiness.READY:
            if reasons != {"DELIVERY_READY"}:
                raise ValueError(
                    "DELIVERY_READINESS_REASON_MISMATCH: READY requires DELIVERY_READY only"
                )
        elif not reasons or "DELIVERY_READY" in reasons:
            raise ValueError(
                "DELIVERY_READINESS_REASON_MISMATCH: non-READY requires blocking/review reasons"
            )
        if self.frequency_available == ("FREQUENCY_LIMIT_REACHED" in reasons):
            raise ValueError(
                "FREQUENCY_READINESS_MISMATCH: frequency flag and readiness reason disagree"
            )
        if self.budget_available == ("BUDGET_UNAVAILABLE" in reasons):
            raise ValueError("BUDGET_READINESS_MISMATCH: budget flag and readiness reason disagree")
        return self


class AutopilotPolicyDecision(StrictPolicyDTO):
    decision: PolicyDecision
    reason_codes: tuple[NonEmptyText, ...]
    rule_bundle_version: NonEmptyText
    input_hash: NonEmptyText


READINESS_RULE_VERSION = "delivery-readiness-v1"
POLICY_RULE_VERSION = "autopilot-policy-v1"

_TEMPORARY_READINESS_REASONS = frozenset(
    {
        "FREQUENCY_LIMIT_REACHED",
        "BUDGET_UNAVAILABLE",
    }
)
_REVIEW_READINESS_REASONS = frozenset(
    {
        "ACCOUNT_GATE_UNKNOWN",
        "ENTITY_NOT_VERIFIED",
        "DIRECT_ACCOUNT_TYPE_NOT_VERIFIED",
        "RESTRICTED_COMMITMENT_REQUIRES_HANDOFF",
    }
)


def _hash_input(value: BaseModel) -> str:
    return canonical_sha256(value)


def _policy_input_inconsistency_reasons(
    inputs: AutopilotPolicyInputV1,
) -> tuple[str, ...]:
    """Defend against callers bypassing Pydantic validation via model_construct."""

    reasons = set(inputs.delivery_readiness_reason_codes)
    inconsistencies: list[str] = []
    if len(reasons) != len(inputs.delivery_readiness_reason_codes):
        inconsistencies.append("DELIVERY_READINESS_REASON_MISMATCH")
    if inputs.delivery_readiness == DeliveryReadiness.READY:
        if reasons != {"DELIVERY_READY"}:
            inconsistencies.append("DELIVERY_READINESS_REASON_MISMATCH")
    elif not reasons or "DELIVERY_READY" in reasons:
        inconsistencies.append("DELIVERY_READINESS_REASON_MISMATCH")
    if inputs.frequency_available == ("FREQUENCY_LIMIT_REACHED" in reasons):
        inconsistencies.append("FREQUENCY_READINESS_MISMATCH")
    if inputs.budget_available == ("BUDGET_UNAVAILABLE" in reasons):
        inconsistencies.append("BUDGET_READINESS_MISMATCH")
    return tuple(dict.fromkeys(inconsistencies))


def evaluate_delivery_readiness(
    inputs: DeliveryReadinessInputV1,
    *,
    rule_bundle_version: str = READINESS_RULE_VERSION,
    assess_send_permission: bool = True,
) -> DeliveryReadinessAssessment:
    block_reasons: list[str] = []
    review_reasons: list[str] = []

    if inputs.account_gate_status == GateOutcome.FAIL:
        block_reasons.append("ACCOUNT_GATE_FAILED")
    elif inputs.account_gate_status == GateOutcome.UNKNOWN:
        review_reasons.append("ACCOUNT_GATE_UNKNOWN")
    if not inputs.entity_trusted:
        review_reasons.append("ENTITY_NOT_VERIFIED")
    if not inputs.direct_account_type_verified:
        review_reasons.append("DIRECT_ACCOUNT_TYPE_NOT_VERIFIED")
    if not inputs.channel_valid:
        block_reasons.append("CHANNEL_NOT_VALID")
    if not inputs.channel_authorized:
        block_reasons.append("CHANNEL_NOT_AUTHORIZED")
    if not inputs.page_ready or not inputs.page_accessible:
        block_reasons.append("PAGE_NOT_READY")
    if not inputs.message_ready:
        block_reasons.append("MESSAGE_NOT_READY")
    if not inputs.all_claims_approved:
        block_reasons.append("UNAPPROVED_CLAIM")
    if not inputs.content_audit_passed:
        block_reasons.append("CONTENT_AUDIT_FAILED")
    if inputs.contains_restricted_commitment:
        review_reasons.append("RESTRICTED_COMMITMENT_REQUIRES_HANDOFF")
    if inputs.suppression_active:
        block_reasons.append("SUPPRESSION_ACTIVE")
    if inputs.duplicate_delivery:
        block_reasons.append("DUPLICATE_DELIVERY")
    if not inputs.sender_identity_valid:
        block_reasons.append("SENDER_IDENTITY_INVALID")
    if not inputs.unsubscribe_supported:
        block_reasons.append("UNSUBSCRIBE_NOT_SUPPORTED")
    if not inputs.mandate_active:
        block_reasons.append("MANDATE_NOT_ACTIVE")
    if not inputs.team_active:
        block_reasons.append("TEAM_NOT_ACTIVE")
    if not inputs.binding_current or not inputs.binding_running:
        block_reasons.append("RUNTIME_BINDING_NOT_CURRENT")
    if inputs.campaign_state != RunnableState.RUNNABLE:
        block_reasons.append("CAMPAIGN_NOT_RUNNABLE")
    if inputs.parent_state != RunnableState.RUNNABLE:
        block_reasons.append("PARENT_NOT_RUNNABLE")
    if inputs.stop_latch_active:
        block_reasons.append("AUTOMATION_STOP_LATCH_ACTIVE")
    if not inputs.provider_mode_matches:
        block_reasons.append("PROVIDER_MODE_MISMATCH")
    if (
        assess_send_permission
        and not inputs.simulation_provider
        and not inputs.live_admission_approved
    ):
        block_reasons.append("LIVE_ADMISSION_REQUIRED")
    if not inputs.frequency_available:
        block_reasons.append("FREQUENCY_LIMIT_REACHED")
    if not inputs.budget_available:
        block_reasons.append("BUDGET_UNAVAILABLE")

    if block_reasons:
        readiness = DeliveryReadiness.NOT_READY
        reason_codes = tuple(dict.fromkeys(block_reasons + review_reasons))
    elif review_reasons:
        readiness = DeliveryReadiness.REVIEW_REQUIRED
        reason_codes = tuple(dict.fromkeys(review_reasons))
    else:
        readiness = DeliveryReadiness.READY
        reason_codes = ("DELIVERY_READY",)
    return DeliveryReadinessAssessment(
        readiness=readiness,
        reason_codes=reason_codes,
        rule_bundle_version=rule_bundle_version,
        input_hash=_hash_input(inputs),
    )


def evaluate_autopilot_policy(
    inputs: AutopilotPolicyInputV1,
    *,
    rule_bundle_version: str = POLICY_RULE_VERSION,
    assess_send_permission: bool = True,
) -> AutopilotPolicyDecision:
    block_reasons: list[str] = []
    review_reasons: list[str] = []
    defer_reasons: list[str] = []

    block_reasons.extend(_policy_input_inconsistency_reasons(inputs))

    if inputs.account_gate_status == GateOutcome.FAIL:
        block_reasons.append("ACCOUNT_GATE_FAILED")
    elif inputs.account_gate_status == GateOutcome.UNKNOWN:
        review_reasons.append("ACCOUNT_GATE_UNKNOWN")
    if inputs.delivery_readiness == DeliveryReadiness.NOT_READY:
        readiness_reasons = set(inputs.delivery_readiness_reason_codes)
        unclassified_reasons = readiness_reasons - (
            _TEMPORARY_READINESS_REASONS | _REVIEW_READINESS_REASONS
        )
        # An absent or unknown readiness explanation must fail closed.  A
        # NOT_READY result caused only by a temporary quota is deliberately a
        # DEFER, while review-only explanations stay reviewable.
        if not readiness_reasons or unclassified_reasons:
            block_reasons.append("DELIVERY_NOT_READY")
        elif readiness_reasons & _REVIEW_READINESS_REASONS:
            review_reasons.append("DELIVERY_REVIEW_REQUIRED")
    elif inputs.delivery_readiness == DeliveryReadiness.REVIEW_REQUIRED:
        review_reasons.append("DELIVERY_REVIEW_REQUIRED")
    if inputs.priority_band not in {"A", "B"}:
        defer_reasons.append("PRIORITY_BAND_DEFERRED")
    if not inputs.all_claims_approved:
        block_reasons.append("UNAPPROVED_CLAIM")
    if inputs.contains_price_claim:
        review_reasons.append("PRICE_REQUIRES_HANDOFF")
    if inputs.contains_delivery_commitment:
        review_reasons.append("DELIVERY_COMMITMENT_REQUIRES_HANDOFF")
    if inputs.contains_certification_commitment:
        review_reasons.append("CERTIFICATION_REQUIRES_HANDOFF")
    if inputs.contains_complex_technical_commitment:
        review_reasons.append("TECHNICAL_COMMITMENT_REQUIRES_HANDOFF")
    if not inputs.corporate_or_authorized_channel:
        block_reasons.append("CHANNEL_NOT_CORPORATE_OR_AUTHORIZED")
    if inputs.suppression_active:
        block_reasons.append("SUPPRESSION_ACTIVE")
    if inputs.duplicate_delivery:
        block_reasons.append("DUPLICATE_DELIVERY")
    if inputs.stop_latch_active:
        block_reasons.append("AUTOMATION_STOP_LATCH_ACTIVE")
    if not inputs.mandate_active:
        block_reasons.append("MANDATE_NOT_ACTIVE")
    if not inputs.team_active:
        block_reasons.append("TEAM_NOT_ACTIVE")
    if not inputs.binding_current:
        block_reasons.append("RUNTIME_BINDING_NOT_CURRENT")
    if inputs.campaign_state == RunnableState.TERMINAL:
        block_reasons.append("CAMPAIGN_TERMINAL")
    elif inputs.campaign_state == RunnableState.PAUSED:
        defer_reasons.append("CAMPAIGN_PAUSED")
    if inputs.parent_state == RunnableState.TERMINAL:
        block_reasons.append("PARENT_TERMINAL")
    elif inputs.parent_state == RunnableState.PAUSED:
        defer_reasons.append("PARENT_PAUSED")
    if not inputs.provider_mode_matches:
        block_reasons.append("PROVIDER_MODE_MISMATCH")
    if assess_send_permission and not inputs.provider_allows_automatic_send:
        block_reasons.append("PROVIDER_AUTOMATION_NOT_ALLOWED")
    if (
        assess_send_permission
        and not inputs.simulation_provider
        and not inputs.live_admission_approved
    ):
        block_reasons.append("LIVE_ADMISSION_REQUIRED")
    if not inputs.frequency_available:
        defer_reasons.append("FREQUENCY_LIMIT_REACHED")
    if not inputs.budget_available:
        defer_reasons.append("BUDGET_UNAVAILABLE")

    if block_reasons:
        decision = PolicyDecision.BLOCK
        reasons = block_reasons + review_reasons + defer_reasons
    elif review_reasons:
        decision = PolicyDecision.REVIEW
        reasons = review_reasons + defer_reasons
    elif defer_reasons:
        decision = PolicyDecision.DEFER
        reasons = defer_reasons
    else:
        decision = PolicyDecision.ALLOW
        reasons = ["AUTOPILOT_POLICY_ALLOW"]
    return AutopilotPolicyDecision(
        decision=decision,
        reason_codes=tuple(dict.fromkeys(reasons)),
        rule_bundle_version=rule_bundle_version,
        input_hash=_hash_input(inputs),
    )
