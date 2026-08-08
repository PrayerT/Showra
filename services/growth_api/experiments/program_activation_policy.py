"""Deterministic RAMPING-to-ACTIVE policy for graduated GrowthPrograms."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, model_validator

from portfolio.contracts import canonical_sha256

from .graduation_policy import QualifiedOutcomeV1, ValidationState

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]


class StrictProgramPolicyDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ProgramActivationDecision(StrEnum):
    ACTIVATE = "ACTIVATE"
    KEEP_RAMPING = "KEEP_RAMPING"
    THROTTLE = "THROTTLE"
    REVIEW = "REVIEW"
    INVALIDATE = "INVALIDATE"


class ProgramActivationPolicyInputV1(StrictProgramPolicyDTO):
    schema_version: Literal["1.0"]
    execution_mode: Literal["DRY_RUN", "SANDBOX", "LIVE"]
    simulation: StrictBool
    completed_campaign_refs: tuple[NonEmptyText, ...]
    distinct_delivered_account_keys: tuple[NonEmptyText, ...]
    qualified_business_outcomes: tuple[QualifiedOutcomeV1, ...]

    complaint_count: NonNegativeInt = 0
    unapproved_claim_delivery_count: NonNegativeInt = 0
    duplicate_delivery_count: NonNegativeInt = 0
    unhandled_unsubscribe_count: NonNegativeInt = 0
    hard_bounce_count: NonNegativeInt = 0

    product_snapshot_validity: ValidationState
    provider_binding_validity: ValidationState
    policy_bundle_validity: ValidationState
    mandate_validity: ValidationState
    cumulative_spend_within_budget: StrictBool
    budget_near_limit: StrictBool = False
    capacity_near_limit: StrictBool = False
    channel_risk_near_limit: StrictBool = False
    input_refs: tuple[NonEmptyText, ...]

    @model_validator(mode="after")
    def validate_lineage(self) -> ProgramActivationPolicyInputV1:
        if self.execution_mode == "LIVE" and self.simulation:
            raise ValueError("LIVE program evidence cannot be simulated")
        if self.execution_mode == "DRY_RUN" and not self.simulation:
            raise ValueError("DRY_RUN program evidence must be simulated")
        if len(set(self.completed_campaign_refs)) != len(self.completed_campaign_refs):
            raise ValueError("completed campaign references must be distinct")
        if len(set(self.distinct_delivered_account_keys)) != len(
            self.distinct_delivered_account_keys
        ):
            raise ValueError("delivered account keys must be distinct")
        outcome_refs = [outcome.outcome_ref for outcome in self.qualified_business_outcomes]
        if len(set(outcome_refs)) != len(outcome_refs):
            raise ValueError("qualified outcome references must be distinct")
        if any(
            outcome.simulation != self.simulation for outcome in self.qualified_business_outcomes
        ):
            raise ValueError("qualified outcome mode must match the program mode")
        delivered = set(self.distinct_delivered_account_keys)
        if not {outcome.account_key for outcome in self.qualified_business_outcomes}.issubset(
            delivered
        ):
            raise ValueError("qualified outcomes must belong to delivered accounts")
        return self


class ProgramActivationPolicyResult(StrictProgramPolicyDTO):
    decision: ProgramActivationDecision
    reason_codes: tuple[NonEmptyText, ...]
    policy_version: NonEmptyText
    input_hash: NonEmptyText
    completed_campaign_count: NonNegativeInt
    delivered_account_count: NonNegativeInt
    qualified_outcome_count: NonNegativeInt
    qualified_outcome_account_count: NonNegativeInt


PROGRAM_ACTIVATION_POLICY_VERSION = "program-activation-policy-v1"
MIN_COMPLETED_CAMPAIGNS = 2
MIN_DELIVERED_ACCOUNTS = 10
MIN_QUALIFIED_OUTCOMES = 2
MIN_QUALIFIED_OUTCOME_ACCOUNTS = 2
MAX_HARD_BOUNCES = 1


def _result(
    inputs: ProgramActivationPolicyInputV1,
    *,
    decision: ProgramActivationDecision,
    reason_codes: tuple[str, ...],
    policy_version: str,
) -> ProgramActivationPolicyResult:
    outcome_accounts = {outcome.account_key for outcome in inputs.qualified_business_outcomes}
    return ProgramActivationPolicyResult(
        decision=decision,
        reason_codes=reason_codes,
        policy_version=policy_version,
        input_hash=canonical_sha256(inputs),
        completed_campaign_count=len(inputs.completed_campaign_refs),
        delivered_account_count=len(inputs.distinct_delivered_account_keys),
        qualified_outcome_count=len(inputs.qualified_business_outcomes),
        qualified_outcome_account_count=len(outcome_accounts),
    )


def evaluate_program_activation_policy(
    inputs: ProgramActivationPolicyInputV1,
    *,
    policy_version: str = PROGRAM_ACTIVATION_POLICY_VERSION,
) -> ProgramActivationPolicyResult:
    invalidation_reasons: list[str] = []
    if inputs.complaint_count:
        invalidation_reasons.append("COMPLAINT_RECORDED")
    if inputs.unapproved_claim_delivery_count:
        invalidation_reasons.append("UNAPPROVED_CLAIM_DELIVERED")
    if inputs.duplicate_delivery_count:
        invalidation_reasons.append("DUPLICATE_DELIVERY_RECORDED")
    if inputs.unhandled_unsubscribe_count:
        invalidation_reasons.append("UNHANDLED_UNSUBSCRIBE")
    if inputs.hard_bounce_count > MAX_HARD_BOUNCES:
        invalidation_reasons.append("HARD_BOUNCE_LIMIT_EXCEEDED")
    versions = {
        "PRODUCT_SNAPSHOT": inputs.product_snapshot_validity,
        "PROVIDER_BINDING": inputs.provider_binding_validity,
        "POLICY_BUNDLE": inputs.policy_bundle_validity,
        "MANDATE": inputs.mandate_validity,
    }
    invalidation_reasons.extend(
        f"{name}_INVALID" for name, state in versions.items() if state == ValidationState.FAIL
    )
    if not inputs.cumulative_spend_within_budget:
        invalidation_reasons.append("PROGRAM_BUDGET_EXCEEDED")
    if invalidation_reasons:
        return _result(
            inputs,
            decision=ProgramActivationDecision.INVALIDATE,
            reason_codes=tuple(dict.fromkeys(invalidation_reasons)),
            policy_version=policy_version,
        )

    unknown_reasons = [
        f"{name}_UNKNOWN" for name, state in versions.items() if state == ValidationState.UNKNOWN
    ]
    if unknown_reasons:
        return _result(
            inputs,
            decision=ProgramActivationDecision.REVIEW,
            reason_codes=tuple(unknown_reasons),
            policy_version=policy_version,
        )

    throttle_reasons: list[str] = []
    if inputs.budget_near_limit:
        throttle_reasons.append("PROGRAM_BUDGET_NEAR_LIMIT")
    if inputs.capacity_near_limit:
        throttle_reasons.append("PRODUCT_CAPACITY_NEAR_LIMIT")
    if inputs.channel_risk_near_limit:
        throttle_reasons.append("CHANNEL_RISK_NEAR_LIMIT")
    if throttle_reasons:
        return _result(
            inputs,
            decision=ProgramActivationDecision.THROTTLE,
            reason_codes=tuple(throttle_reasons),
            policy_version=policy_version,
        )

    outcome_accounts = {outcome.account_key for outcome in inputs.qualified_business_outcomes}
    activation_gaps: list[str] = []
    if len(inputs.completed_campaign_refs) < MIN_COMPLETED_CAMPAIGNS:
        activation_gaps.append("MINIMUM_COMPLETED_CAMPAIGNS_NOT_MET")
    if len(inputs.distinct_delivered_account_keys) < MIN_DELIVERED_ACCOUNTS:
        activation_gaps.append("MINIMUM_DELIVERED_ACCOUNTS_NOT_MET")
    if len(inputs.qualified_business_outcomes) < MIN_QUALIFIED_OUTCOMES:
        activation_gaps.append("MINIMUM_QUALIFIED_OUTCOMES_NOT_MET")
    if len(outcome_accounts) < MIN_QUALIFIED_OUTCOME_ACCOUNTS:
        activation_gaps.append("MINIMUM_OUTCOME_ACCOUNTS_NOT_MET")
    if activation_gaps:
        return _result(
            inputs,
            decision=ProgramActivationDecision.KEEP_RAMPING,
            reason_codes=tuple(activation_gaps),
            policy_version=policy_version,
        )
    return _result(
        inputs,
        decision=ProgramActivationDecision.ACTIVATE,
        reason_codes=("PROGRAM_ACTIVATION_GATES_PASSED",),
        policy_version=policy_version,
    )
