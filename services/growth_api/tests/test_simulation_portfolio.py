from __future__ import annotations

import copy
import uuid

import pytest
from pydantic import ValidationError

from portfolio.contracts import (
    canonical_sha256,
    recompute_product_snapshot_content_hash,
)
from portfolio.gateway import CatalogProductSnapshotHashMismatch
from portfolio.simulation import (
    SimulationOverrideBundleV1,
    SimulationPortfolioManifestV1,
    SimulationProductOverrideV1,
    materialize_effective_product_snapshot,
    override_bundle_hash,
    validate_sintera_scenario_portfolio,
)

ORG_ID = "f8d6181f-cc13-469f-a75c-ad5406bb2d0a"
SCENARIO_ID = "d932182d-a5ac-52a8-a159-ec71ef12312c"
FIXED_TIME = "2026-08-06T08:00:00.000000Z"


def _uuid(label: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"showra:test:{label}"))


def _with_hash(payload: dict) -> dict:
    document = copy.deepcopy(payload)
    document["content_hash"] = canonical_sha256(payload)
    return document


def _catalog_snapshot(index: int = 1) -> dict:
    product_id = _uuid(f"product-{index}")
    snapshot_id = _uuid(f"snapshot-{index}")
    payload = {
        "contract_version": "1.0",
        "catalog_organization_id": ORG_ID,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": f"粉末冶金齿轮 {index:02d}",
        "model_number": f"PM-BATCH-G-{index:02d}",
        "category": "粉末冶金齿轮",
        "facts": [],
        "approved_claims": [],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {
            "allowed_regions": [],
            "moq": None,
            "lead_time_days": None,
            "constraints_known": False,
        },
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {},
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": [],
        "evidence_refs": [],
        "created_at": FIXED_TIME,
        "content_hash": "sha256:" + "0" * 64,
    }
    payload["content_hash"] = recompute_product_snapshot_content_hash(payload)
    return payload


def _override(base: dict) -> dict:
    evidence_id = _uuid("override-evidence")
    evidence = _with_hash(
        {
            "evidence_id": evidence_id,
            "evidence_type": "SIMULATED_USER_DECLARATION",
            "source_ref": "scenario://sintera-v1/commercial-boundary",
            "statement": "本场景假定该零件可面向江苏电动工具 OEM 小批量打样。",
        }
    )
    payload = {
        "contract_version": "1.0",
        "override_id": _uuid("override-1"),
        "scenario_id": SCENARIO_ID,
        "version": 1,
        "catalog_product_id": base["catalog_product_id"],
        "base_catalog_snapshot_id": base["snapshot_id"],
        "base_catalog_snapshot_version": base["snapshot_version"],
        "base_content_hash": base["content_hash"],
        "approved_claims": [
            {
                "claim_id": "scenario-claim-dfm",
                "key": "dfm_sample_support",
                "text": "可提供粉末冶金齿轮 DFM 与小批量打样支持。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [
            {
                "key": "application",
                "value": "无刷电钻传动",
                "unit": None,
                "epistemic_type": "SUPPORTED_INFERENCE",
                "evidence_ids": [evidence_id],
            }
        ],
        "technical_constraints": [],
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 100,
            "lead_time_days": 21,
            "constraints_known": True,
        },
        "capacity_snapshot": {"status": "AVAILABLE"},
        "certification_snapshot": {"outbound_claim_allowed": False},
        "cta_capabilities": ["DRAWING_UPLOAD", "SAMPLE_REQUEST"],
        "evidence": [evidence],
        "reason_codes": ["SIMULATION_COMMERCIAL_BOUNDARY"],
        "source_refs": ["scenario://sintera-v1"],
    }
    return _with_hash(payload)


def _manifest(overrides: list[dict] | None = None) -> tuple[dict, list[dict]]:
    overrides = overrides or []
    overrides_by_product = {item["catalog_product_id"]: item for item in overrides}
    products = []
    for index in range(1, 51):
        snapshot = _catalog_snapshot(index)
        override = overrides_by_product.get(snapshot["catalog_product_id"])
        products.append(
            {
                "ordinal": index,
                "catalog_product_id": snapshot["catalog_product_id"],
                "catalog_snapshot_id": snapshot["snapshot_id"],
                "catalog_snapshot_version": snapshot["snapshot_version"],
                "index_content_hash": snapshot["content_hash"],
                "simulation_override_ref": (
                    override["override_id"] if override is not None else None
                ),
            }
        )
    parsed_overrides = tuple(
        sorted(
            (SimulationProductOverrideV1.model_validate(item) for item in overrides),
            key=lambda item: item.override_id,
        )
    )
    bundle_hash = (
        override_bundle_hash(
            SimulationOverrideBundleV1(
                contract_version="1.0",
                scenario_id=SCENARIO_ID,
                overrides=parsed_overrides,
            )
        )
        if parsed_overrides
        else None
    )
    payload = {
        "contract_version": "1.0",
        "scenario_id": SCENARIO_ID,
        "scenario_version": 1,
        "catalog_organization_id": ORG_ID,
        "catalog_portfolio_cursor": "sha256:" + "a" * 64,
        "seed": 20260806,
        "product_count": 50,
        "products": products,
        "override_bundle_hash": bundle_hash,
        "generated_at": FIXED_TIME,
    }
    return _with_hash(payload), overrides


def test_exact_50_manifest_is_valid_and_complete() -> None:
    manifest, overrides = _manifest()

    validated = validate_sintera_scenario_portfolio(
        manifest,
        overrides,
        expected_catalog_organization_id=ORG_ID,
        expected_portfolio_cursor="sha256:" + "a" * 64,
    )

    assert validated.manifest.product_count == 50
    assert len({item.catalog_product_id for item in validated.manifest.products}) == 50
    assert validated.overrides_by_id == {}


@pytest.mark.parametrize("mutation", ["count", "hash", "duplicate"])
def test_manifest_fails_closed_before_business_outputs(mutation: str) -> None:
    manifest, overrides = _manifest()
    if mutation == "count":
        manifest["products"].pop()
        manifest["product_count"] = 49
        manifest["content_hash"] = canonical_sha256(
            {key: value for key, value in manifest.items() if key != "content_hash"}
        )
    elif mutation == "hash":
        manifest["products"][0]["index_content_hash"] = "sha256:" + "b" * 64
    else:
        manifest["products"][1]["catalog_product_id"] = manifest["products"][0][
            "catalog_product_id"
        ]
        manifest["content_hash"] = canonical_sha256(
            {key: value for key, value in manifest.items() if key != "content_hash"}
        )

    with pytest.raises((ValueError, ValidationError)):
        validate_sintera_scenario_portfolio(manifest, overrides)


def test_override_contract_cannot_replace_catalog_identity() -> None:
    base = _catalog_snapshot()
    override = _override(base)
    override["product_name"] = "工业铁粉"

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SimulationProductOverrideV1.model_validate(override)


def test_override_enriches_only_allowed_fields_and_keeps_catalog_source() -> None:
    base = _catalog_snapshot()
    override = _override(base)
    manifest, overrides = _manifest([override])
    scenario = validate_sintera_scenario_portfolio(manifest, overrides)
    manifest_item = scenario.manifest.products[0]

    result = materialize_effective_product_snapshot(
        base,
        manifest_item=manifest_item,
        override=scenario.overrides_by_id[override["override_id"]],
    )

    assert result.snapshot.catalog_product_id == base["catalog_product_id"]
    assert result.snapshot.product_name == base["product_name"]
    assert result.snapshot.model_number == base["model_number"]
    assert result.catalog_content_hash == base["content_hash"]
    assert result.catalog_source_document["content_hash"] == base["content_hash"]
    assert result.snapshot.content_hash != base["content_hash"]
    assert result.snapshot.approved_claims[0].key == "dfm_sample_support"
    assert result.snapshot.capacity_snapshot["status"] == "AVAILABLE"


def test_catalog_snapshot_hash_mismatch_stops_before_override() -> None:
    base = _catalog_snapshot()
    override = _override(base)
    manifest, overrides = _manifest([override])
    scenario = validate_sintera_scenario_portfolio(manifest, overrides)
    tampered = copy.deepcopy(base)
    tampered["product_name"] = "被静默修改的名称"

    with pytest.raises(CatalogProductSnapshotHashMismatch):
        materialize_effective_product_snapshot(
            tampered,
            manifest_item=scenario.manifest.products[0],
            override=scenario.overrides_by_id[override["override_id"]],
        )


def test_override_bundle_must_exactly_match_manifest_references() -> None:
    base = _catalog_snapshot()
    override = _override(base)
    manifest, overrides = _manifest([override])
    manifest["products"][0]["simulation_override_ref"] = None
    manifest["content_hash"] = canonical_sha256(
        {key: value for key, value in manifest.items() if key != "content_hash"}
    )

    with pytest.raises(ValueError, match="references"):
        validate_sintera_scenario_portfolio(manifest, overrides)


def test_manifest_parser_preserves_declared_rfc3339_lexical_value() -> None:
    manifest, _ = _manifest()
    parsed = SimulationPortfolioManifestV1.model_validate(manifest)

    assert parsed.generated_at == FIXED_TIME
