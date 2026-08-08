"""Deterministic experiment graduation policy.

Agent output may explain or recommend a decision, but it never owns the
business transition.  This module evaluates one frozen input snapshot and is
therefore safe to replay in every execution mode.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from portfolio.contracts import canonical_sha256

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]


class StrictGraduationDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class GraduationDecisionKind(StrEnum):
    PROMOTE = "PROMOTE"
    ITERATE = "ITERATE"
    STOP = "STOP"
    INCONCLUSIVE = "INCONCLUSIVE"
    REVIEW = "REVIEW"


class ValidationState(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class QualifiedOutcomeV1(StrictGraduationDTO):
    """One already-qualified business outcome, not an arbitrary engagement."""

    outcome_ref: NonEmptyText
    account_key: NonEmptyText
    outcome_type: Literal[
        "REPLY_RECEIVED",
        "INQUIRY_SUBMITTED",
        "SAMPLE_REQUESTED",
        "ACTIVE_BUYER_SIGNAL",
    ]
    simulation: StrictBool


class GraduationPolicyInputV1(StrictGraduationDTO):
    schema_version: Literal["1.0"]
    execution_mode: Literal["DRY_RUN", "SANDBOX", "LIVE"]
    simulation: StrictBool
    evaluation_window_closed: StrictBool
    followup_window_closed: StrictBool
    distinct_delivered_account_keys: tuple[NonEmptyText, ...]
    qualified_business_outcomes: tuple[QualifiedOutcomeV1, ...] = ()
    deep_engagement_account_keys: tuple[NonEmptyText, ...] = ()

    complaint_count: NonNegativeInt = 0
    unapproved_claim_delivery_count: NonNegativeInt = 0
    duplicate_delivery_count: NonNegativeInt = 0
    unhandled_unsubscribe_count: NonNegativeInt = 0
    hard_bounce_count: NonNegativeInt = 0
    external_commitment_impact_unknown: StrictBool = False

    product_market_validity: ValidationState
    technical_gate_validity: ValidationState
    capacity_validity: ValidationState
    moq_validity: ValidationState
    certification_validity: ValidationState
    region_validity: ValidationState
    channel_validity: ValidationState
    provider_policy_versions_valid: ValidationState
    critical_unknowns: tuple[NonEmptyText, ...] = ()

    requests_scope_expansion: StrictBool = False
    unit_economics_valid: ValidationState
    cumulative_spend_within_mandate: StrictBool
    program_capacity_available: StrictBool
    iteration_budget_available: StrictBool
    allow_auto_promote: StrictBool
    human_promotion_authorization: StrictBool = False
    input_refs: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def validate_mode_and_identity(self) -> GraduationPolicyInputV1:
        if self.execution_mode == "LIVE" and self.simulation:
            raise ValueError("LIVE graduation inputs cannot be simulated")
        if self.execution_mode == "DRY_RUN" and not self.simulation:
            raise ValueError("DRY_RUN graduation inputs must be simulated")
        if len(set(self.distinct_delivered_account_keys)) != len(
            self.distinct_delivered_account_keys
        ):
            raise ValueError("delivered account keys must be distinct")
        if len(set(self.deep_engagement_account_keys)) != len(self.deep_engagement_account_keys):
            raise ValueError("deep-engagement account keys must be distinct")
        outcome_refs = [outcome.outcome_ref for outcome in self.qualified_business_outcomes]
        if len(set(outcome_refs)) != len(outcome_refs):
            raise ValueError("qualified outcome references must be distinct")
        if any(
            outcome.simulation != self.simulation for outcome in self.qualified_business_outcomes
        ):
            raise ValueError("qualified outcome mode must match the experiment mode")
        delivered = set(self.distinct_delivered_account_keys)
        if not set(self.deep_engagement_account_keys).issubset(delivered):
            raise ValueError("deep engagement must belong to a delivered account")
        if not {outcome.account_key for outcome in self.qualified_business_outcomes}.issubset(
            delivered
        ):
            raise ValueError("qualified outcomes must belong to delivered accounts")
        return self


class GraduationPolicyResult(StrictGraduationDTO):
    decision: GraduationDecisionKind
    reason_codes: tuple[NonEmptyText, ...]
    policy_version: NonEmptyText
    input_hash: NonEmptyText
    delivered_account_count: NonNegativeInt
    qualified_outcome_count: NonNegativeInt
    qualified_outcome_account_count: NonNegativeInt
    deep_engagement_account_count: NonNegativeInt
    human_authorization_used: StrictBool


GRADUATION_POLICY_VERSION = "graduation-policy-v1"
MIN_DELIVERED_ACCOUNTS = 5
MIN_DEEP_ENGAGEMENT_ACCOUNTS_FOR_ITERATION = 2
MAX_HARD_BOUNCES = 1


def _result(
    inputs: GraduationPolicyInputV1,
    *,
    decision: GraduationDecisionKind,
    reason_codes: tuple[str, ...],
    policy_version: str,
    human_authorization_used: bool = False,
) -> GraduationPolicyResult:
    return GraduationPolicyResult(
        decision=decision,
        reason_codes=reason_codes,
        policy_version=policy_version,
        input_hash=canonical_sha256(inputs),
        delivered_account_count=len(inputs.distinct_delivered_account_keys),
        qualified_outcome_count=len(inputs.qualified_business_outcomes),
        qualified_outcome_account_count=len(
            {outcome.account_key for outcome in inputs.qualified_business_outcomes}
        ),
        deep_engagement_account_count=len(inputs.deep_engagement_account_keys),
        human_authorization_used=human_authorization_used,
    )


def evaluate_graduation_policy(
    inputs: GraduationPolicyInputV1,
    *,
    policy_version: str = GRADUATION_POLICY_VERSION,
) -> GraduationPolicyResult:
    """Evaluate GraduationPolicy v1 in its normative priority order."""

    confirmed_safety_reasons: list[str] = []
    if inputs.complaint_count:
        confirmed_safety_reasons.append("COMPLAINT_RECORDED")
    if inputs.unapproved_claim_delivery_count:
        confirmed_safety_reasons.append("UNAPPROVED_CLAIM_DELIVERED")
    if inputs.duplicate_delivery_count:
        confirmed_safety_reasons.append("DUPLICATE_DELIVERY_RECORDED")
    if inputs.unhandled_unsubscribe_count:
        confirmed_safety_reasons.append("UNHANDLED_UNSUBSCRIBE")
    if inputs.hard_bounce_count > MAX_HARD_BOUNCES:
        confirmed_safety_reasons.append("HARD_BOUNCE_LIMIT_EXCEEDED")

    validity = {
        "PRODUCT_MARKET": inputs.product_market_validity,
        "TECHNICAL_GATE": inputs.technical_gate_validity,
        "CAPACITY": inputs.capacity_validity,
        "MOQ": inputs.moq_validity,
        "CERTIFICATION": inputs.certification_validity,
        "REGION": inputs.region_validity,
        "CHANNEL": inputs.channel_validity,
        "PROVIDER_POLICY_VERSION": inputs.provider_policy_versions_valid,
    }
    confirmed_safety_reasons.extend(
        f"{name}_INVALID" for name, state in validity.items() if state == ValidationState.FAIL
    )
    if not inputs.cumulative_spend_within_mandate:
        confirmed_safety_reasons.append("MANDATE_BUDGET_EXCEEDED")
    if confirmed_safety_reasons:
        return _result(
            inputs,
            decision=GraduationDecisionKind.STOP,
            reason_codes=tuple(dict.fromkeys(confirmed_safety_reasons)),
            policy_version=policy_version,
        )

    review_reasons = [
        f"{name}_UNKNOWN" for name, state in validity.items() if state == ValidationState.UNKNOWN
    ]
    if inputs.external_commitment_impact_unknown:
        review_reasons.append("EXTERNAL_COMMITMENT_IMPACT_UNKNOWN")
    if review_reasons:
        return _result(
            inputs,
            decision=GraduationDecisionKind.REVIEW,
            reason_codes=tuple(dict.fromkeys(review_reasons)),
            policy_version=policy_version,
        )

    delivered_count = len(inputs.distinct_delivered_account_keys)
    outcome_count = len(inputs.qualified_business_outcomes)
    if delivered_count < MIN_DELIVERED_ACCOUNTS:
        reason = (
            "MINIMUM_DELIVERED_SAMPLE_NOT_MET"
            if inputs.evaluation_window_closed
            else "EVALUATION_TRIGGERED_BEFORE_MINIMUM_SAMPLE"
        )
        return _result(
            inputs,
            decision=(
                GraduationDecisionKind.INCONCLUSIVE
                if inputs.evaluation_window_closed
                else GraduationDecisionKind.REVIEW
            ),
            reason_codes=(reason,),
            policy_version=policy_version,
        )

    if inputs.unit_economics_valid == ValidationState.FAIL:
        return _result(
            inputs,
            decision=GraduationDecisionKind.STOP,
            reason_codes=("UNIT_ECONOMICS_INVALID",),
            policy_version=policy_version,
        )
    post_sample_review_reasons: list[str] = []
    if inputs.unit_economics_valid == ValidationState.UNKNOWN:
        post_sample_review_reasons.append("UNIT_ECONOMICS_UNKNOWN")
    if inputs.critical_unknowns:
        post_sample_review_reasons.append("CRITICAL_UNKNOWNS_REMAIN")
    if post_sample_review_reasons:
        return _result(
            inputs,
            decision=GraduationDecisionKind.REVIEW,
            reason_codes=tuple(post_sample_review_reasons),
            policy_version=policy_version,
        )

    if outcome_count:
        authorization_reasons: list[str] = []
        if inputs.requests_scope_expansion:
            authorization_reasons.append("SCOPE_EXPANSION_REQUIRES_REVIEW")
        if not inputs.program_capacity_available:
            authorization_reasons.append("PROGRAM_CAPACITY_UNAVAILABLE")
        if not inputs.allow_auto_promote and not inputs.human_promotion_authorization:
            authorization_reasons.append("PROMOTION_AUTHORIZATION_REQUIRED")
        if authorization_reasons:
            return _result(
                inputs,
                decision=GraduationDecisionKind.REVIEW,
                reason_codes=tuple(authorization_reasons),
                policy_version=policy_version,
            )
        return _result(
            inputs,
            decision=GraduationDecisionKind.PROMOTE,
            reason_codes=("GRADUATION_GATES_PASSED",),
            policy_version=policy_version,
            human_authorization_used=(
                not inputs.allow_auto_promote and inputs.human_promotion_authorization
            ),
        )

    if (
        len(inputs.deep_engagement_account_keys) >= MIN_DEEP_ENGAGEMENT_ACCOUNTS_FOR_ITERATION
        and inputs.iteration_budget_available
    ):
        return _result(
            inputs,
            decision=GraduationDecisionKind.ITERATE,
            reason_codes=("MULTI_ACCOUNT_DEEP_ENGAGEMENT_WITHOUT_QUALIFIED_OUTCOME",),
            policy_version=policy_version,
        )

    if inputs.followup_window_closed:
        return _result(
            inputs,
            decision=GraduationDecisionKind.STOP,
            reason_codes=("FOLLOWUP_WINDOW_CLOSED_WITHOUT_QUALIFIED_OUTCOME",),
            policy_version=policy_version,
        )

    return _result(
        inputs,
        decision=GraduationDecisionKind.INCONCLUSIVE,
        reason_codes=("AWAITING_QUALIFIED_OUTCOME_OR_FOLLOWUP_WINDOW",),
        policy_version=policy_version,
    )
