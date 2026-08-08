from __future__ import annotations

import json
from pathlib import Path

from portfolio.contracts import canonical_sha256
from portfolio.hypotheses import (
    EpistemicStatementV1,
    ProductMarketGateInputsV1,
    ProductMarketHypothesisProposalV1,
    ProductMarketScoreSignalsV1,
    evaluate_product_market_proposal,
)
from portfolio.readiness import (
    GateOutcome,
    PromotionReadinessStatus,
    ReadinessContext,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from portfolio.simulation import (
    SimulationOverrideBundleV1,
    materialize_effective_product_snapshot,
    validate_frozen_catalog_bundle,
    validate_sintera_scenario_portfolio,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"


def _load(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def _canonical_declared_hash(document: dict) -> str:
    payload = dict(document)
    declared = payload.pop("content_hash")
    assert declared == canonical_sha256(payload)
    return declared


def test_frozen_sintera_fixture_is_exact_traceable_and_candidate_lazy() -> None:
    manifest_payload = _load("portfolio-manifest.v1.json")
    override_payload = _load("simulation-overrides.v1.json")
    catalog_payload = _load("catalog-fixture.v1.json")
    oracle = _load("readiness-oracle.v1.json")
    overrides = SimulationOverrideBundleV1.model_validate(override_payload)
    scenario = validate_sintera_scenario_portfolio(
        manifest_payload,
        overrides.overrides,
    )
    catalog = validate_frozen_catalog_bundle(
        catalog_payload,
        expected_manifest=scenario.manifest,
    )

    assert scenario.manifest.product_count == 50
    assert len(catalog.products) == 50
    assert len(catalog.product_snapshots) == 12
    assert oracle["detail_load_count"] == 12
    model_numbers = [item.index.model_number for item in catalog.products]
    assert sum(value.startswith("PM-BATCH-G-") for value in model_numbers) == 15
    assert sum(value.startswith("PM-BATCH-B-") for value in model_numbers) == 20
    assert sum(value.startswith("PM-BATCH-P-") for value in model_numbers) == 15
    assert len(set(model_numbers)) == 50
    assert _canonical_declared_hash(oracle) == oracle["content_hash"]


def test_all_50_products_recompute_to_the_frozen_readiness_oracle() -> None:
    manifest_payload = _load("portfolio-manifest.v1.json")
    override_bundle = SimulationOverrideBundleV1.model_validate(
        _load("simulation-overrides.v1.json")
    )
    scenario = validate_sintera_scenario_portfolio(
        manifest_payload,
        override_bundle.overrides,
    )
    catalog = validate_frozen_catalog_bundle(
        _load("catalog-fixture.v1.json"),
        expected_manifest=scenario.manifest,
    )
    oracle = _load("readiness-oracle.v1.json")
    details = {item.snapshot_id: item for item in catalog.product_snapshots}
    overrides = scenario.overrides_by_id
    actual = {
        PromotionReadinessStatus.READY: [],
        PromotionReadinessStatus.REVIEW_REQUIRED: [],
        PromotionReadinessStatus.NOT_READY: [],
    }

    for frozen, manifest_item in zip(
        catalog.products,
        scenario.manifest.products,
        strict=True,
    ):
        context = ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            has_simulation_override=manifest_item.simulation_override_ref is not None,
        )
        decision = evaluate_index_readiness(frozen.index, context=context)
        if decision.status is None:
            effective = materialize_effective_product_snapshot(
                details[manifest_item.catalog_snapshot_id],
                manifest_item=manifest_item,
                override=overrides[manifest_item.simulation_override_ref],  # type: ignore[index]
            )
            status = evaluate_full_readiness(effective.snapshot, context=context).status
        else:
            status = decision.status
        assert status is not None
        actual[status].append(frozen.index.model_number)

    assert actual[PromotionReadinessStatus.READY] == oracle["ready_model_numbers"]
    assert (
        actual[PromotionReadinessStatus.REVIEW_REQUIRED] == oracle["review_required_model_numbers"]
    )
    assert actual[PromotionReadinessStatus.NOT_READY] == oracle["not_ready_model_numbers"]
    assert sum(map(len, actual.values())) == 50
    assert len({item for values in actual.values() for item in values}) == 50


def _statement(text: str, *, evidence: bool = True) -> EpistemicStatementV1:
    return EpistemicStatementV1(
        text=text,
        epistemic_type="SUPPORTED_INFERENCE" if evidence else "HYPOTHESIS",
        evidence_refs=("fixture://iron-powder-chain",) if evidence else (),
    )


def test_iron_powder_to_power_tool_oem_remains_an_independent_negative_fixture() -> None:
    negative = _load("iron-powder-to-power-tool-oem.v1.json")
    _canonical_declared_hash(negative)
    catalog = validate_frozen_catalog_bundle(_load("catalog-fixture.v1.json"))
    assert all(item.index.name != negative["product"]["name"] for item in catalog.products)
    proposal = ProductMarketHypothesisProposalV1(
        schema_version="1.0",
        catalog_product_id="b0a7afbe-6112-4895-9f4b-7f65f88abd17",
        growth_product_snapshot_id="d5a0ff46-4c5f-43b1-8918-cb2ef8ea13f4",
        application_scenario=_statement(negative["application_scenario"]),
        downstream_industry=_statement(negative["downstream_industry"]),
        target_account_type=_statement(negative["target_account_type"]),
        geographic_region=_statement(negative["geographic_region"]),
        preferred_channel=_statement(negative["preferred_channel"]),
        value_proposition=_statement("原料性能可能支持零件生产", evidence=False),
        conversion_action=_statement("技术确认", evidence=False),
        supporting_evidence=("fixture://iron-powder-chain",),
        assumptions=("整机厂可能直接采购原料",),
        unknowns=(),
        risks=("跨越粉末冶金零部件供应层级",),
        gate_inputs=ProductMarketGateInputsV1(
            application_fit=GateOutcome.PASS,
            direct_procurement_chain=GateOutcome.PASS,
            region_deliverability=GateOutcome.PASS,
            account_population_identifiable=GateOutcome.PASS,
            channel_feasibility=GateOutcome.PASS,
            value_proposition_verifiable=GateOutcome.PASS,
        ),
        score_signals=ProductMarketScoreSignalsV1(
            product_application_fit=25,
            direct_procurement_chain_confidence=20,
            region_deliverability=15,
            identifiable_accounts=15,
            channel_feasibility=10,
            verifiable_value_proposition=10,
            evidence_completeness=5,
        ),
        confidence=0.9,
        reason_codes=("MODEL_PROPOSED",),
    )

    decision = evaluate_product_market_proposal(
        proposal,
        product_readiness=PromotionReadinessStatus.READY,
        mandate_regions=frozenset({"CN-JS"}),
        mandate_channels=frozenset({"CORPORATE_EMAIL"}),
        direct_account_type_allowlist=frozenset({"粉末冶金零部件厂"}),
    )

    assert decision.status == negative["expected_decision"]["status"]
    gate = next(item for item in decision.gates if item.gate_code == "DIRECT_PROCUREMENT_CHAIN")
    assert gate.outcome == GateOutcome.FAIL
    assert negative["expected_decision"]["reason_code"] in gate.reason_codes
