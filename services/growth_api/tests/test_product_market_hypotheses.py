import uuid

from portfolio.hypotheses import (
    HypothesisStatus,
    ProductMarketHypothesisProposalV1,
    evaluate_product_market_proposal,
    select_one_hypothesis,
)
from portfolio.readiness import PromotionReadinessStatus


def _statement(text: str, *, classification: str = "HYPOTHESIS") -> dict:
    return {
        "text": text,
        "epistemic_type": classification,
        "evidence_refs": ([] if classification in {"HYPOTHESIS", "UNKNOWN"} else ["source:1"]),
    }


def _proposal(
    *,
    product_name: str = "粉末冶金齿轮",
    application: str = "无刷电钻传动",
    industry: str = "电动工具",
    account_type: str = "OEM整机厂",
    region: str = "CN-JS",
    channel: str = "CORPORATE_EMAIL",
    chain_gate: str = "PASS",
    total_bias: int = 0,
    confidence: float = 0.8,
) -> ProductMarketHypothesisProposalV1:
    del product_name
    payload = {
        "schema_version": "1.0",
        "catalog_product_id": str(uuid.uuid4()),
        "growth_product_snapshot_id": str(uuid.uuid4()),
        "application_scenario": _statement(application),
        "downstream_industry": _statement(industry),
        "target_account_type": _statement(account_type),
        "geographic_region": _statement(region),
        "preferred_channel": _statement(channel),
        "value_proposition": _statement("DFM 与量产降本"),
        "conversion_action": _statement("上传图纸"),
        "supporting_evidence": ["product-snapshot:1"],
        "assumptions": ["目标企业可能外购该类零件"],
        "unknowns": ["具体图纸与公差待客户确认"],
        "risks": ["不能在图纸审核前承诺最终适配"],
        "gate_inputs": {
            "application_fit": "PASS",
            "direct_procurement_chain": chain_gate,
            "region_deliverability": "PASS",
            "account_population_identifiable": "PASS",
            "channel_feasibility": "PASS",
            "value_proposition_verifiable": "PASS",
        },
        "score_signals": {
            "product_application_fit": 20 + total_bias,
            "direct_procurement_chain_confidence": 18,
            "region_deliverability": 12,
            "identifiable_accounts": 12,
            "channel_feasibility": 8,
            "verifiable_value_proposition": 8,
            "evidence_completeness": 4,
        },
        "confidence": confidence,
        "reason_codes": ["DIRECT_COMPONENT_PROCUREMENT_PATH"],
    }
    return ProductMarketHypothesisProposalV1.model_validate(payload)


def _evaluate(proposal: ProductMarketHypothesisProposalV1):
    return evaluate_product_market_proposal(
        proposal,
        product_readiness=PromotionReadinessStatus.READY,
        mandate_regions=frozenset({"CN-JS"}),
        mandate_channels=frozenset({"CORPORATE_EMAIL"}),
        mandate_account_types=frozenset({"OEM整机厂"}),
        direct_account_type_allowlist=frozenset({"OEM整机厂"}),
    )


def test_complete_direct_component_hypothesis_is_eligible() -> None:
    decision = _evaluate(_proposal())

    assert decision.status == HypothesisStatus.ELIGIBLE
    assert decision.score == 82


def test_iron_powder_to_power_tool_oem_negative_fixture_is_rejected() -> None:
    proposal = _proposal(
        product_name="工业铁粉",
        application="电动工具结构件原料",
        industry="电动工具",
        account_type="OEM整机厂",
        chain_gate="PASS",
        total_bias=5,
    )

    decision = evaluate_product_market_proposal(
        proposal,
        product_readiness=PromotionReadinessStatus.READY,
        mandate_regions=frozenset({"CN-JS"}),
        mandate_channels=frozenset({"CORPORATE_EMAIL"}),
        mandate_account_types=frozenset({"OEM整机厂", "粉末冶金零部件厂"}),
        direct_account_type_allowlist=frozenset({"粉末冶金零部件厂"}),
    )

    assert decision.score == 87
    assert decision.status == HypothesisStatus.REJECTED
    assert "TARGET_ACCOUNT_NOT_DIRECT_BUYER" in decision.reason_codes


def test_account_type_scope_ignores_human_label_whitespace_only() -> None:
    proposal = _proposal(account_type="电动工具 OEM")

    decision = evaluate_product_market_proposal(
        proposal,
        product_readiness=PromotionReadinessStatus.READY,
        mandate_regions=frozenset({"CN-JS"}),
        mandate_channels=frozenset({"CORPORATE_EMAIL"}),
        mandate_account_types=frozenset({"电动工具OEM"}),
        direct_account_type_allowlist=frozenset({"电动工具OEM"}),
    )

    assert decision.status == HypothesisStatus.ELIGIBLE
    assert "ACCOUNT_TYPE_OUTSIDE_MANDATE" not in decision.reason_codes


def test_score_cannot_override_product_readiness() -> None:
    decision = evaluate_product_market_proposal(
        _proposal(total_bias=5),
        product_readiness=PromotionReadinessStatus.NOT_READY,
        mandate_regions=frozenset({"CN-JS"}),
        mandate_channels=frozenset({"CORPORATE_EMAIL"}),
        mandate_account_types=frozenset({"OEM整机厂"}),
        direct_account_type_allowlist=frozenset({"OEM整机厂"}),
    )

    assert decision.score == 87
    assert decision.status == HypothesisStatus.REJECTED


def test_unknown_direct_chain_requires_review() -> None:
    decision = _evaluate(_proposal(chain_gate="UNKNOWN"))

    assert decision.status == HypothesisStatus.REVIEW


def test_region_and_channel_must_stay_inside_mandate() -> None:
    decision = _evaluate(_proposal(region="DE-BY", channel="PERSONAL_WECHAT"))

    assert decision.status == HypothesisStatus.REJECTED
    assert {"REGION_OUTSIDE_MANDATE", "CHANNEL_OUTSIDE_MANDATE"}.issubset(decision.reason_codes)


def test_selection_is_score_then_confidence_then_stable_fingerprint() -> None:
    lower = _evaluate(_proposal(total_bias=0, confidence=0.9))
    higher = _evaluate(_proposal(total_bias=2, confidence=0.7))

    selected = select_one_hypothesis((lower, higher))

    assert selected is higher


def test_selection_rejects_empty_eligible_pool() -> None:
    rejected = _evaluate(_proposal(chain_gate="FAIL"))

    try:
        select_one_hypothesis((rejected,))
    except ValueError as error:
        assert str(error) == "no eligible product-market hypothesis is available"
    else:
        raise AssertionError("selection should fail closed without an eligible hypothesis")
