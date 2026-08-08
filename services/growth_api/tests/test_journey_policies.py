from __future__ import annotations

from pydantic import ValidationError

from journeys.models import DeliveryReadiness, GateOutcome, PolicyDecision
from journeys.policies import (
    AutopilotPolicyInputV1,
    DeliveryReadinessInputV1,
    RunnableState,
    evaluate_autopilot_policy,
    evaluate_delivery_readiness,
)


def _readiness_input(**overrides: object) -> DeliveryReadinessInputV1:
    values: dict[str, object] = {
        "schema_version": "1.0",
        "entity_trusted": True,
        "direct_account_type_verified": True,
        "account_gate_status": GateOutcome.PASS,
        "channel_valid": True,
        "channel_authorized": True,
        "page_ready": True,
        "page_accessible": True,
        "message_ready": True,
        "all_claims_approved": True,
        "content_audit_passed": True,
        "contains_restricted_commitment": False,
        "suppression_active": False,
        "frequency_available": True,
        "budget_available": True,
        "duplicate_delivery": False,
        "sender_identity_valid": True,
        "unsubscribe_supported": True,
        "mandate_active": True,
        "team_active": True,
        "binding_current": True,
        "binding_running": True,
        "campaign_state": RunnableState.RUNNABLE,
        "parent_state": RunnableState.RUNNABLE,
        "stop_latch_active": False,
        "provider_mode_matches": True,
        "simulation_provider": True,
        "live_admission_approved": False,
        "input_refs": ("journey:alpha",),
    }
    values.update(overrides)
    return DeliveryReadinessInputV1.model_validate(values)


def _policy_input(**overrides: object) -> AutopilotPolicyInputV1:
    values: dict[str, object] = {
        "schema_version": "1.0",
        "hypothesis_status": "TESTING",
        "account_gate_status": GateOutcome.PASS,
        "priority_band": "A",
        "delivery_readiness": DeliveryReadiness.READY,
        "delivery_readiness_reason_codes": ("DELIVERY_READY",),
        "all_claims_approved": True,
        "contains_price_claim": False,
        "contains_delivery_commitment": False,
        "contains_certification_commitment": False,
        "contains_complex_technical_commitment": False,
        "corporate_or_authorized_channel": True,
        "suppression_active": False,
        "frequency_available": True,
        "budget_available": True,
        "duplicate_delivery": False,
        "mandate_active": True,
        "team_active": True,
        "binding_current": True,
        "campaign_state": RunnableState.RUNNABLE,
        "parent_state": RunnableState.RUNNABLE,
        "stop_latch_active": False,
        "provider_mode_matches": True,
        "provider_allows_automatic_send": True,
        "simulation_provider": True,
        "live_admission_approved": False,
        "input_refs": ("journey:alpha",),
    }
    values.update(overrides)
    return AutopilotPolicyInputV1.model_validate(values)


def test_delivery_readiness_is_ready_only_when_every_hard_gate_passes() -> None:
    result = evaluate_delivery_readiness(_readiness_input())
    assert result.readiness == DeliveryReadiness.READY
    assert result.reason_codes == ("DELIVERY_READY",)
    assert result.input_hash.startswith("sha256:")


def test_delivery_readiness_unknown_is_review_and_fail_is_not_ready() -> None:
    review = evaluate_delivery_readiness(_readiness_input(account_gate_status=GateOutcome.UNKNOWN))
    blocked = evaluate_delivery_readiness(
        _readiness_input(
            account_gate_status=GateOutcome.FAIL,
            suppression_active=True,
        )
    )
    assert review.readiness == DeliveryReadiness.REVIEW_REQUIRED
    assert review.reason_codes == ("ACCOUNT_GATE_UNKNOWN",)
    assert blocked.readiness == DeliveryReadiness.NOT_READY
    assert "ACCOUNT_GATE_FAILED" in blocked.reason_codes
    assert "SUPPRESSION_ACTIVE" in blocked.reason_codes


def test_policy_high_score_cannot_override_claim_or_suppression() -> None:
    result = evaluate_autopilot_policy(
        _policy_input(
            priority_band="A",
            all_claims_approved=False,
            suppression_active=True,
        )
    )
    assert result.decision == PolicyDecision.BLOCK
    assert result.reason_codes[:2] == ("UNAPPROVED_CLAIM", "SUPPRESSION_ACTIVE")


def test_policy_restricted_commercial_or_technical_claim_requires_review() -> None:
    result = evaluate_autopilot_policy(
        _policy_input(
            contains_price_claim=True,
            contains_certification_commitment=True,
        )
    )
    assert result.decision == PolicyDecision.REVIEW
    assert result.reason_codes == (
        "PRICE_REQUIRES_HANDOFF",
        "CERTIFICATION_REQUIRES_HANDOFF",
    )


def test_policy_limits_defer_and_live_without_admission_blocks() -> None:
    deferred = evaluate_autopilot_policy(
        _policy_input(
            delivery_readiness=DeliveryReadiness.NOT_READY,
            delivery_readiness_reason_codes=("BUDGET_UNAVAILABLE",),
            budget_available=False,
        )
    )
    blocked = evaluate_autopilot_policy(
        _policy_input(simulation_provider=False, live_admission_approved=False)
    )
    assert deferred.decision == PolicyDecision.DEFER
    assert deferred.reason_codes == ("BUDGET_UNAVAILABLE",)
    assert blocked.decision == PolicyDecision.BLOCK
    assert blocked.reason_codes == ("LIVE_ADMISSION_REQUIRED",)


def test_policy_temporary_not_ready_stays_deferred_while_unknown_reason_fails_closed() -> None:
    deferred = evaluate_autopilot_policy(
        _policy_input(
            delivery_readiness=DeliveryReadiness.NOT_READY,
            delivery_readiness_reason_codes=("BUDGET_UNAVAILABLE",),
            budget_available=False,
        )
    )
    blocked = evaluate_autopilot_policy(
        _policy_input(
            delivery_readiness=DeliveryReadiness.NOT_READY,
            delivery_readiness_reason_codes=("UNRECOGNIZED_READINESS_REASON",),
        )
    )
    assert deferred.decision == PolicyDecision.DEFER
    assert deferred.reason_codes == ("BUDGET_UNAVAILABLE",)
    assert blocked.decision == PolicyDecision.BLOCK
    assert blocked.reason_codes == ("DELIVERY_NOT_READY",)


def test_policy_schema_rejects_readiness_quota_contradictions() -> None:
    cases = (
        {
            "delivery_readiness": DeliveryReadiness.NOT_READY,
            "delivery_readiness_reason_codes": ("FREQUENCY_LIMIT_REACHED",),
            "frequency_available": True,
        },
        {
            "delivery_readiness": DeliveryReadiness.NOT_READY,
            "delivery_readiness_reason_codes": ("BUDGET_UNAVAILABLE",),
            "budget_available": True,
        },
        {
            "delivery_readiness": DeliveryReadiness.READY,
            "delivery_readiness_reason_codes": ("DELIVERY_READY",),
            "frequency_available": False,
        },
        {
            "delivery_readiness": DeliveryReadiness.READY,
            "delivery_readiness_reason_codes": ("DELIVERY_READY",),
            "budget_available": False,
        },
    )

    for overrides in cases:
        try:
            _policy_input(**overrides)
        except ValidationError:
            pass
        else:  # pragma: no cover - explicit failure keeps the loop compact
            raise AssertionError("contradictory policy input must be rejected")


def test_policy_evaluator_blocks_contradiction_even_if_validation_was_bypassed() -> None:
    valid = _policy_input()
    forged = AutopilotPolicyInputV1.model_construct(
        **{
            **valid.model_dump(),
            "delivery_readiness": DeliveryReadiness.NOT_READY,
            "delivery_readiness_reason_codes": ("BUDGET_UNAVAILABLE",),
            "budget_available": True,
        }
    )

    result = evaluate_autopilot_policy(forged)

    assert result.decision == PolicyDecision.BLOCK
    assert result.reason_codes == ("BUDGET_READINESS_MISMATCH",)


def test_policy_schema_is_strict() -> None:
    payload = _policy_input().model_dump()
    payload["unexpected"] = True
    try:
        AutopilotPolicyInputV1.model_validate(payload)
    except ValidationError:
        pass
    else:  # pragma: no cover - explicit failure keeps the test dependency-free
        raise AssertionError("unknown policy input fields must be rejected")
