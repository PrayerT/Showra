from __future__ import annotations

import pytest
from pydantic import ValidationError

from journeys.account_decisions import (
    AccountBusinessRole,
    AccountDecisionStatus,
    AccountGateCode,
    AccountGateOutcome,
    AccountMatchScoreSignalsV1,
    AccountResearchEvidenceV1,
    AccountResearchInputV1,
    ApplicationTechnicalFit,
    CanonicalAccountType,
    EntityIdentityStatus,
    ExclusionClassification,
    ProcurementRelationship,
    ProductFamily,
    evaluate_account_research,
)


def _evidence(**overrides) -> AccountResearchEvidenceV1:
    values = {
        "entity_identity": ("registry:account-active:v1",),
        "product_family": ("catalog:product-family:v1",),
        "direct_procurement_chain": ("source:direct-procurement:v1",),
        "application_technical_fit": ("source:application-fit:v1",),
        "region": ("registry:account-region:v1",),
        "account_type": ("source:account-type:v1",),
        "exclusion": ("policy:exclusion-check:v1",),
        "mandate_scope": ("growth-mandate:allowed-scope:v1",),
    }
    values.update(overrides)
    return AccountResearchEvidenceV1(**values)


def _input(**overrides) -> AccountResearchInputV1:
    values = {
        "account_ref": "account:target-001",
        "product_market_hypothesis_ref": "hypothesis:pm-001:v1",
        "product_family": ProductFamily.SINTERED_PUMP_ROTOR,
        "entity_identity_status": EntityIdentityStatus.VERIFIED_ACTIVE,
        "account_business_role": AccountBusinessRole.MANUFACTURER,
        "procurement_relationship": ProcurementRelationship.VERIFIED_EXTERNAL_BUYER,
        "application_technical_fit": ApplicationTechnicalFit.VERIFIED_COMPATIBLE,
        "account_region": "CN-JS",
        "allowed_regions": ("CN-JS",),
        "blocked_regions": (),
        "account_type": CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM,
        "allowed_account_types": (CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM,),
        "exclusion_classification": ExclusionClassification.CLEAR,
        "evidence": _evidence(),
        "score_signals": AccountMatchScoreSignalsV1(
            product_fit=30,
            demand_signal=20,
            signal_freshness=10,
            account_value=8,
            reachability=8,
        ),
    }
    values.update(overrides)
    return AccountResearchInputV1(**values)


def _gate(decision, code: AccountGateCode):
    return next(gate for gate in decision.gates if gate.gate_code == code)


def test_pump_rotor_to_hydraulic_oem_passes_all_six_independent_gates() -> None:
    decision = evaluate_account_research(_input())

    assert decision.status == AccountDecisionStatus.ELIGIBLE
    assert tuple(gate.gate_code for gate in decision.gates) == tuple(AccountGateCode)
    assert all(gate.outcome == AccountGateOutcome.PASS for gate in decision.gates)
    assert decision.account_match_score.total == 76
    assert decision.rule_version == "account-gates-v1"
    assert decision.account_match_score.score_version == "account-match-score-v1"


@pytest.mark.parametrize(
    ("product_family", "account_type"),
    [
        (ProductFamily.INDUSTRIAL_IRON_POWDER, CanonicalAccountType.POWER_TOOL_OEM),
        (ProductFamily.SINTERED_PUMP_ROTOR, CanonicalAccountType.POWER_TOOL_OEM),
    ],
)
def test_wrong_supply_chain_is_excluded(
    product_family: ProductFamily,
    account_type: CanonicalAccountType,
) -> None:
    decision = evaluate_account_research(
        _input(
            product_family=product_family,
            account_type=account_type,
            allowed_account_types=(account_type,),
        )
    )

    chain = _gate(decision, AccountGateCode.DIRECT_PROCUREMENT_CHAIN)
    assert decision.status == AccountDecisionStatus.EXCLUDED
    assert chain.outcome == AccountGateOutcome.FAIL
    assert "TARGET_ACCOUNT_NOT_DIRECT_BUYER" in chain.reason_codes


@pytest.mark.parametrize(
    ("role", "reason_code"),
    [
        (AccountBusinessRole.DISTRIBUTOR, "ACCOUNT_IS_DISTRIBUTOR"),
        (AccountBusinessRole.RETAILER, "ACCOUNT_IS_RETAILER"),
        (AccountBusinessRole.MARKETPLACE, "ACCOUNT_IS_MARKETPLACE"),
    ],
)
def test_gear_intermediaries_are_not_direct_buyers(
    role: AccountBusinessRole,
    reason_code: str,
) -> None:
    decision = evaluate_account_research(
        _input(
            product_family=ProductFamily.SINTERED_GEAR,
            account_type=CanonicalAccountType.POWER_TOOL_OEM,
            allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
            account_business_role=role,
        )
    )

    chain = _gate(decision, AccountGateCode.DIRECT_PROCUREMENT_CHAIN)
    assert decision.status == AccountDecisionStatus.EXCLUDED
    assert chain.outcome == AccountGateOutcome.FAIL
    assert reason_code in chain.reason_codes


def test_fully_outsourced_brand_requires_review_when_component_buying_is_unknown() -> None:
    decision = evaluate_account_research(
        _input(
            product_family=ProductFamily.SINTERED_GEAR,
            account_type=CanonicalAccountType.POWER_TOOL_OEM,
            allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
            account_business_role=AccountBusinessRole.BRAND_FULLY_OUTSOURCED,
            procurement_relationship=ProcurementRelationship.UNKNOWN,
        )
    )

    chain = _gate(decision, AccountGateCode.DIRECT_PROCUREMENT_CHAIN)
    assert decision.status == AccountDecisionStatus.REVIEW
    assert chain.outcome == AccountGateOutcome.UNKNOWN
    assert "BRAND_COMPONENT_PROCUREMENT_NOT_PROVEN" in chain.reason_codes


@pytest.mark.parametrize(
    ("classification", "expected_status", "expected_outcome"),
    [
        (
            ExclusionClassification.COMPETITOR,
            AccountDecisionStatus.EXCLUDED,
            AccountGateOutcome.FAIL,
        ),
        (
            ExclusionClassification.UNKNOWN,
            AccountDecisionStatus.REVIEW,
            AccountGateOutcome.UNKNOWN,
        ),
    ],
)
def test_competitor_status_fails_or_requires_review(
    classification: ExclusionClassification,
    expected_status: AccountDecisionStatus,
    expected_outcome: AccountGateOutcome,
) -> None:
    evidence = (
        _evidence(exclusion=())
        if classification == ExclusionClassification.UNKNOWN
        else _evidence()
    )
    decision = evaluate_account_research(
        _input(exclusion_classification=classification, evidence=evidence)
    )

    exclusion = _gate(decision, AccountGateCode.EXCLUSION)
    assert decision.status == expected_status
    assert exclusion.outcome == expected_outcome


def test_dissolved_entity_is_excluded() -> None:
    decision = evaluate_account_research(
        _input(entity_identity_status=EntityIdentityStatus.DISSOLVED)
    )

    identity = _gate(decision, AccountGateCode.ENTITY_IDENTITY)
    assert decision.status == AccountDecisionStatus.EXCLUDED
    assert identity.outcome == AccountGateOutcome.FAIL
    assert "ENTITY_DISSOLVED" in identity.reason_codes


def test_region_outside_mandate_is_excluded() -> None:
    decision = evaluate_account_research(_input(account_region="CN-ZJ"))

    region = _gate(decision, AccountGateCode.REGION)
    assert decision.status == AccountDecisionStatus.EXCLUDED
    assert region.outcome == AccountGateOutcome.FAIL
    assert "REGION_OUTSIDE_MANDATE" in region.reason_codes


def test_maximum_account_match_score_cannot_override_a_failed_gate() -> None:
    maximum_score = AccountMatchScoreSignalsV1(
        product_fit=35,
        demand_signal=30,
        signal_freshness=15,
        account_value=10,
        reachability=10,
    )
    decision = evaluate_account_research(
        _input(
            product_family=ProductFamily.INDUSTRIAL_IRON_POWDER,
            account_type=CanonicalAccountType.POWER_TOOL_OEM,
            allowed_account_types=(CanonicalAccountType.POWER_TOOL_OEM,),
            score_signals=maximum_score,
        )
    )

    assert decision.account_match_score.total == 100
    assert decision.status == AccountDecisionStatus.EXCLUDED
    assert "ACCOUNT_EXCLUDED_BY_HARD_GATE" in decision.reason_codes


def test_input_hash_and_evidence_are_canonical_and_reproducible() -> None:
    first = evaluate_account_research(
        _input(
            evidence=_evidence(
                direct_procurement_chain=("source:z", "source:a"),
            )
        )
    )
    second = evaluate_account_research(
        _input(
            evidence=_evidence(
                direct_procurement_chain=("source:a", "source:z"),
            )
        )
    )

    assert first == second
    assert first.input_hash.startswith("sha256:")
    assert len(first.input_hash) == 71
    assert first.evidence_refs == tuple(sorted(first.evidence_refs))


def test_input_dto_rejects_extra_fields_and_scalar_coercion() -> None:
    payload = _input().model_dump(mode="json")
    payload["unexpected"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        AccountResearchInputV1.model_validate(payload)

    score_payload = _input().score_signals.model_dump(mode="json")
    score_payload["product_fit"] = "35"
    with pytest.raises(ValidationError):
        AccountMatchScoreSignalsV1.model_validate(score_payload)
