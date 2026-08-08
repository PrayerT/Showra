from __future__ import annotations

from pydantic import ValidationError

from experiments.graduation_policy import (
    GraduationDecisionKind,
    GraduationPolicyInputV1,
    QualifiedOutcomeV1,
    ValidationState,
    evaluate_graduation_policy,
)


def _input(**overrides) -> GraduationPolicyInputV1:
    values = {
        "schema_version": "1.0",
        "execution_mode": "DRY_RUN",
        "simulation": True,
        "evaluation_window_closed": True,
        "followup_window_closed": True,
        "distinct_delivered_account_keys": tuple(f"account-{index}" for index in range(5)),
        "qualified_business_outcomes": (
            QualifiedOutcomeV1(
                outcome_ref="event:qbo-1",
                account_key="account-1",
                outcome_type="INQUIRY_SUBMITTED",
                simulation=True,
            ),
        ),
        "deep_engagement_account_keys": (),
        "product_market_validity": ValidationState.PASS,
        "technical_gate_validity": ValidationState.PASS,
        "capacity_validity": ValidationState.PASS,
        "moq_validity": ValidationState.PASS,
        "certification_validity": ValidationState.PASS,
        "region_validity": ValidationState.PASS,
        "channel_validity": ValidationState.PASS,
        "provider_policy_versions_valid": ValidationState.PASS,
        "unit_economics_valid": ValidationState.PASS,
        "cumulative_spend_within_mandate": True,
        "program_capacity_available": True,
        "iteration_budget_available": True,
        "allow_auto_promote": True,
        "input_refs": ("experiment:1", "mandate:2", "policy:graduation-v1"),
    }
    values.update(overrides)
    return GraduationPolicyInputV1.model_validate(values)


def test_promotes_only_with_sample_outcome_and_all_hard_gates() -> None:
    result = evaluate_graduation_policy(_input())

    assert result.decision == GraduationDecisionKind.PROMOTE
    assert result.delivered_account_count == 5
    assert result.qualified_outcome_count == 1
    assert result.reason_codes == ("GRADUATION_GATES_PASSED",)


def test_confirmed_safety_violation_wins_over_positive_outcome() -> None:
    result = evaluate_graduation_policy(_input(complaint_count=1))

    assert result.decision == GraduationDecisionKind.STOP
    assert "COMPLAINT_RECORDED" in result.reason_codes


def test_unknown_hard_gate_requires_review() -> None:
    result = evaluate_graduation_policy(_input(certification_validity=ValidationState.UNKNOWN))

    assert result.decision == GraduationDecisionKind.REVIEW
    assert result.reason_codes == ("CERTIFICATION_UNKNOWN",)


def test_insufficient_sample_is_inconclusive_even_with_outcome() -> None:
    result = evaluate_graduation_policy(_input(distinct_delivered_account_keys=("account-1",)))

    assert result.decision == GraduationDecisionKind.INCONCLUSIVE
    assert result.reason_codes == ("MINIMUM_DELIVERED_SAMPLE_NOT_MET",)


def test_insufficient_sample_precedes_non_safety_business_unknowns() -> None:
    result = evaluate_graduation_policy(
        _input(
            distinct_delivered_account_keys=("account-1",),
            critical_unknowns=("unit margin requires validation",),
            unit_economics_valid=ValidationState.UNKNOWN,
        )
    )

    assert result.decision == GraduationDecisionKind.INCONCLUSIVE


def test_deep_engagement_without_outcome_iterates_but_never_promotes() -> None:
    result = evaluate_graduation_policy(
        _input(
            qualified_business_outcomes=(),
            deep_engagement_account_keys=("account-1", "account-2"),
        )
    )

    assert result.decision == GraduationDecisionKind.ITERATE


def test_no_outcome_after_followup_window_stops() -> None:
    result = evaluate_graduation_policy(
        _input(qualified_business_outcomes=(), iteration_budget_available=False)
    )

    assert result.decision == GraduationDecisionKind.STOP


def test_scope_expansion_or_missing_authorization_cannot_auto_promote() -> None:
    expanded = evaluate_graduation_policy(_input(requests_scope_expansion=True))
    unauthorized = evaluate_graduation_policy(_input(allow_auto_promote=False))

    assert expanded.decision == GraduationDecisionKind.REVIEW
    assert unauthorized.decision == GraduationDecisionKind.REVIEW


def test_human_authorization_only_replaces_auto_promote_bit() -> None:
    authorized = evaluate_graduation_policy(
        _input(allow_auto_promote=False, human_promotion_authorization=True)
    )
    unsafe = evaluate_graduation_policy(
        _input(
            allow_auto_promote=False,
            human_promotion_authorization=True,
            duplicate_delivery_count=1,
        )
    )

    assert authorized.decision == GraduationDecisionKind.PROMOTE
    assert authorized.human_authorization_used is True
    assert unsafe.decision == GraduationDecisionKind.STOP


def test_page_engagement_alone_never_promotes() -> None:
    result = evaluate_graduation_policy(
        _input(
            qualified_business_outcomes=(),
            deep_engagement_account_keys=("account-1", "account-2", "account-3"),
        )
    )

    assert result.decision == GraduationDecisionKind.ITERATE


def test_simulated_outcome_cannot_enter_live_input() -> None:
    try:
        _input(execution_mode="LIVE", simulation=True)
    except ValidationError as exc:
        assert "LIVE graduation inputs cannot be simulated" in str(exc)
    else:
        raise AssertionError("LIVE input accepted simulated evidence")


def test_policy_is_deterministic() -> None:
    inputs = _input()
    first = evaluate_graduation_policy(inputs)
    second = evaluate_graduation_policy(inputs)

    assert first == second
    assert first.input_hash == second.input_hash
