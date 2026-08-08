from __future__ import annotations

from experiments.graduation_policy import QualifiedOutcomeV1, ValidationState
from experiments.program_activation_policy import (
    ProgramActivationDecision,
    ProgramActivationPolicyInputV1,
    evaluate_program_activation_policy,
)


def _input(**overrides) -> ProgramActivationPolicyInputV1:
    values = {
        "schema_version": "1.0",
        "execution_mode": "DRY_RUN",
        "simulation": True,
        "completed_campaign_refs": ("campaign:1", "campaign:2"),
        "distinct_delivered_account_keys": tuple(f"account-{index}" for index in range(1, 11)),
        "qualified_business_outcomes": (
            QualifiedOutcomeV1(
                outcome_ref="event:qbo-1",
                account_key="account-1",
                outcome_type="INQUIRY_SUBMITTED",
                simulation=True,
            ),
            QualifiedOutcomeV1(
                outcome_ref="event:qbo-2",
                account_key="account-2",
                outcome_type="SAMPLE_REQUESTED",
                simulation=True,
            ),
        ),
        "product_snapshot_validity": ValidationState.PASS,
        "provider_binding_validity": ValidationState.PASS,
        "policy_bundle_validity": ValidationState.PASS,
        "mandate_validity": ValidationState.PASS,
        "cumulative_spend_within_budget": True,
        "input_refs": ("program:1", "mandate:2", "policy:program-activation-v1"),
    }
    values.update(overrides)
    return ProgramActivationPolicyInputV1.model_validate(values)


def test_activates_after_two_campaigns_ten_accounts_and_two_account_outcomes() -> None:
    result = evaluate_program_activation_policy(_input())

    assert result.decision == ProgramActivationDecision.ACTIVATE
    assert result.reason_codes == ("PROGRAM_ACTIVATION_GATES_PASSED",)


def test_one_campaign_keeps_program_ramping() -> None:
    result = evaluate_program_activation_policy(_input(completed_campaign_refs=("campaign:1",)))

    assert result.decision == ProgramActivationDecision.KEEP_RAMPING
    assert "MINIMUM_COMPLETED_CAMPAIGNS_NOT_MET" in result.reason_codes


def test_two_outcomes_from_one_account_do_not_activate() -> None:
    result = evaluate_program_activation_policy(
        _input(
            qualified_business_outcomes=(
                QualifiedOutcomeV1(
                    outcome_ref="event:qbo-1",
                    account_key="account-1",
                    outcome_type="INQUIRY_SUBMITTED",
                    simulation=True,
                ),
                QualifiedOutcomeV1(
                    outcome_ref="event:qbo-2",
                    account_key="account-1",
                    outcome_type="SAMPLE_REQUESTED",
                    simulation=True,
                ),
            )
        )
    )

    assert result.decision == ProgramActivationDecision.KEEP_RAMPING
    assert "MINIMUM_OUTCOME_ACCOUNTS_NOT_MET" in result.reason_codes


def test_zero_tolerance_risk_invalidates_before_activation() -> None:
    result = evaluate_program_activation_policy(_input(duplicate_delivery_count=1))

    assert result.decision == ProgramActivationDecision.INVALIDATE


def test_unknown_pinned_version_requires_review() -> None:
    result = evaluate_program_activation_policy(
        _input(provider_binding_validity=ValidationState.UNKNOWN)
    )

    assert result.decision == ProgramActivationDecision.REVIEW


def test_near_limit_throttles_even_when_sample_is_complete() -> None:
    result = evaluate_program_activation_policy(_input(capacity_near_limit=True))

    assert result.decision == ProgramActivationDecision.THROTTLE


def test_policy_is_deterministic() -> None:
    inputs = _input()

    assert evaluate_program_activation_policy(inputs) == evaluate_program_activation_policy(inputs)
