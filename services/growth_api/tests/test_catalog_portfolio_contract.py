import copy
import json
import uuid
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "packages" / "contracts" / "schemas"
HASH = "sha256:" + ("a" * 64)


def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / name).read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _snapshot() -> dict:
    organization_id = str(uuid.uuid4())
    product_id = str(uuid.uuid4())
    snapshot_id = str(uuid.uuid4())
    evidence_id = str(uuid.uuid4())
    return {
        "contract_version": "1.0",
        "catalog_organization_id": organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "烧结传动件",
        "facts": [
            {
                "key": "material",
                "value": "Fe-Cu-C",
                "unit": None,
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [evidence_id],
            }
        ],
        "approved_claims": [
            {
                "claim_id": "claim-material-v1",
                "key": "material",
                "text": "材料体系为 Fe-Cu-C。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_snapshot": {"status": "AVAILABLE"},
        "certification_snapshot": {"external_claim_allowed": False},
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH}],
        "content_hash": HASH,
        "created_at": "2026-08-06T00:00:00Z",
    }


def test_catalog_portfolio_contract_examples_validate() -> None:
    snapshot = _snapshot()
    product_summary = {
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": 1,
        "sequence": 1,
        "name": snapshot["product_name"],
        "model_number": snapshot["model_number"],
        "category": snapshot["category"],
        "status": "PUBLISHED",
        "claim_summary": {"approved_count": 1, "critical_unknown_count": 0},
        "commercial_summary": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_status": "AVAILABLE",
        "certification_summary": [],
        "asset_summary": snapshot["asset_summary"],
        "content_hash": HASH,
        "updated_at": "2026-08-06T00:00:00Z",
    }
    portfolio = {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "portfolio_cursor": HASH,
        "indexed_product_count": 1,
        "products": [product_summary],
        "next_cursor": None,
        "generated_at": "2026-08-06T00:00:00Z",
    }
    evidence = {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "product_id": snapshot["catalog_product_id"],
        "evidence": [
            {
                "evidence_id": snapshot["evidence_refs"][0]["evidence_id"],
                "evidence_type": "USER_DECLARATION",
                "source_asset_id": None,
                "raw_text": "材料体系为 Fe-Cu-C。",
                "content_hash": HASH,
            }
        ],
    }
    event = {
        "contract_version": "1.0",
        "event_id": str(uuid.uuid4()),
        "event_cursor": 1,
        "event_type": "PRODUCT_PUBLISHED",
        "organization_id": snapshot["catalog_organization_id"],
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": 1,
        "sequence": 1,
        "occurred_at": "2026-08-06T00:00:00Z",
        "changed_fields": ["publication_status"],
        "payload": {"content_hash": HASH},
    }

    _validator("catalog-portfolio-index.v1.schema.json").validate(portfolio)
    _validator("catalog-product-snapshot.v1.schema.json").validate(snapshot)
    _validator("catalog-product-evidence.v1.schema.json").validate(evidence)
    _validator("catalog-product-event.v1.schema.json").validate(event)


@pytest.mark.parametrize("epistemic_type", ["VERIFIED_FACT", "SUPPORTED_INFERENCE"])
def test_traceable_fact_requires_evidence(epistemic_type: str) -> None:
    snapshot = _snapshot()
    snapshot["facts"][0]["epistemic_type"] = epistemic_type
    snapshot["facts"][0]["evidence_ids"] = []

    with pytest.raises(ValidationError):
        _validator("catalog-product-snapshot.v1.schema.json").validate(snapshot)


def test_unknown_fact_may_be_preserved_without_fake_evidence() -> None:
    snapshot = _snapshot()
    snapshot["facts"][0]["epistemic_type"] = "UNKNOWN"
    snapshot["facts"][0]["evidence_ids"] = []

    _validator("catalog-product-snapshot.v1.schema.json").validate(snapshot)


def test_outbound_claim_always_requires_evidence() -> None:
    snapshot = copy.deepcopy(_snapshot())
    snapshot["approved_claims"][0]["evidence_ids"] = []

    with pytest.raises(ValidationError):
        _validator("catalog-product-snapshot.v1.schema.json").validate(snapshot)


def _simulation_override(snapshot: dict, *, scenario_id: str) -> dict:
    return {
        "contract_version": "1.0",
        "override_id": str(uuid.uuid4()),
        "scenario_id": scenario_id,
        "version": 1,
        "catalog_product_id": snapshot["catalog_product_id"],
        "base_catalog_snapshot_id": snapshot["snapshot_id"],
        "base_catalog_snapshot_version": snapshot["snapshot_version"],
        "base_content_hash": snapshot["content_hash"],
        "approved_claims": snapshot["approved_claims"],
        "applications": None,
        "technical_constraints": None,
        "commercial_constraints": snapshot["commercial_constraints"],
        "capacity_snapshot": snapshot["capacity_snapshot"],
        "certification_snapshot": snapshot["certification_snapshot"],
        "cta_capabilities": snapshot["cta_capabilities"],
        "evidence": [
            {
                "evidence_id": snapshot["evidence_refs"][0]["evidence_id"],
                "evidence_type": "SIMULATED_USER_DECLARATION",
                "source_ref": "scenario://sintera-pm-slice2-v1/supplier-declaration",
                "statement": "仅用于 DRY_RUN 的供应能力声明。",
                "content_hash": HASH,
            }
        ],
        "reason_codes": ["FIXED_SLICE2_BRANCH_COVERAGE"],
        "source_refs": ["scenario://sintera-pm-slice2-v1/assumptions"],
        "content_hash": HASH,
    }


def test_simulation_manifest_and_override_contracts_validate() -> None:
    snapshot = _snapshot()
    scenario_id = str(uuid.uuid4())
    override = _simulation_override(snapshot, scenario_id=scenario_id)
    manifest = {
        "contract_version": "1.0",
        "scenario_id": scenario_id,
        "scenario_version": 1,
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "catalog_portfolio_cursor": HASH,
        "seed": 20260806,
        "product_count": 1,
        "products": [
            {
                "ordinal": 1,
                "catalog_product_id": snapshot["catalog_product_id"],
                "catalog_snapshot_id": snapshot["snapshot_id"],
                "catalog_snapshot_version": snapshot["snapshot_version"],
                "index_content_hash": snapshot["content_hash"],
                "simulation_override_ref": override["override_id"],
            }
        ],
        "override_bundle_hash": HASH,
        "generated_at": "2026-08-06T00:00:00Z",
        "content_hash": HASH,
    }

    _validator("simulation-portfolio-manifest.v1.schema.json").validate(manifest)
    _validator("simulation-product-override.v1.schema.json").validate(override)


def test_simulation_override_cannot_change_product_identity() -> None:
    snapshot = _snapshot()
    override = _simulation_override(snapshot, scenario_id=str(uuid.uuid4()))
    override["product_name"] = "工业铁粉"

    with pytest.raises(ValidationError):
        _validator("simulation-product-override.v1.schema.json").validate(override)
