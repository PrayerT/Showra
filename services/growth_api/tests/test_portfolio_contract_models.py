import copy
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from portfolio.contracts import (
    CatalogProductEventPageV1,
    CatalogProductEventV1,
    CatalogProductEvidenceV1,
    CatalogProductSnapshotV1,
    canonical_json_bytes,
    recompute_product_snapshot_content_hash,
    validate_catalog_portfolio_index,
    validate_catalog_product_event,
    validate_catalog_product_event_page,
    validate_catalog_product_evidence,
    validate_catalog_product_snapshot,
)

HASH_A = "sha256:" + ("a" * 64)


def _snapshot(*, created_at: str = "2026-08-06T00:00:00.000000Z") -> dict[str, object]:
    organization_id = str(uuid4())
    product_id = str(uuid4())
    snapshot_id = str(uuid4())
    evidence_id = str(uuid4())
    document: dict[str, object] = {
        "contract_version": "1.0",
        "catalog_organization_id": organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 3,
        "sequence": 7,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "烧结传动件",
        "facts": [
            {
                "key": "material",
                "value": {"grade": "Fe-Cu-C", "density": 6.8},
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
            "nested": {"minimum_order": 1000},
        },
        "capacity_snapshot": {"status": "AVAILABLE", "monthly_units": 50000},
        "certification_snapshot": {"external_claim_allowed": False},
        "asset_summary": {
            "public_qa_passed_image_count": 2,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD", "SAMPLE_REQUEST"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH_A}],
        "content_hash": HASH_A,
        "created_at": created_at,
    }
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return document


def _portfolio(snapshot: dict[str, object]) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "portfolio_cursor": HASH_A,
        "indexed_product_count": 1,
        "products": [
            {
                "product_id": snapshot["catalog_product_id"],
                "snapshot_id": snapshot["snapshot_id"],
                "snapshot_version": snapshot["snapshot_version"],
                "sequence": snapshot["sequence"],
                "name": snapshot["product_name"],
                "model_number": snapshot["model_number"],
                "category": snapshot["category"],
                "status": snapshot["publication_status"],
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
                "content_hash": snapshot["content_hash"],
                "updated_at": "2026-08-06T00:00:00Z",
            }
        ],
        "next_cursor": None,
        "generated_at": "2026-08-06T00:00:00Z",
    }


def _evidence(snapshot: dict[str, object]) -> dict[str, object]:
    evidence_ref = snapshot["evidence_refs"][0]  # type: ignore[index]
    return {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "product_id": snapshot["catalog_product_id"],
        "evidence": [
            {
                "evidence_id": evidence_ref["evidence_id"],
                "evidence_type": "USER_DECLARATION",
                "source_asset_id": None,
                "raw_text": "材料体系为 Fe-Cu-C。",
                "content_hash": evidence_ref["content_hash"],
            }
        ],
    }


def _event(snapshot: dict[str, object]) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "event_id": str(uuid4()),
        "event_cursor": 8,
        "event_type": "PRODUCT_UPDATED",
        "organization_id": snapshot["catalog_organization_id"],
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": snapshot["snapshot_version"],
        "sequence": snapshot["sequence"],
        "occurred_at": "2026-08-06T00:00:00Z",
        "changed_fields": ["approved_claims"],
        "payload": {"reason": "人工批准 Claim"},
    }


def _event_page(snapshot: dict[str, object]) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "after_cursor": 7,
        "last_event_cursor": 9,
        "events": [_event(snapshot)],
        "next_cursor": 8,
        "generated_at": "2026-08-06T00:00:00.000000Z",
    }


def test_four_catalog_v1_contracts_are_consumed_as_strict_models() -> None:
    snapshot_payload = _snapshot()

    portfolio = validate_catalog_portfolio_index(_portfolio(snapshot_payload))
    snapshot = validate_catalog_product_snapshot(snapshot_payload)
    evidence = validate_catalog_product_evidence(_evidence(snapshot_payload))
    event = validate_catalog_product_event(_event(snapshot_payload))
    event_page = validate_catalog_product_event_page(_event_page(snapshot_payload))

    assert portfolio.contract_version == "1.0"
    assert isinstance(snapshot, CatalogProductSnapshotV1)
    assert isinstance(evidence, CatalogProductEvidenceV1)
    assert isinstance(event, CatalogProductEventV1)
    assert isinstance(event_page, CatalogProductEventPageV1)
    assert snapshot.created_at == "2026-08-06T00:00:00.000000Z"
    assert snapshot.catalog_product_id == snapshot_payload["catalog_product_id"]


@pytest.mark.parametrize("mutation", ["organization", "order", "next", "range"])
def test_event_page_rejects_scope_order_cursor_and_range_errors(mutation: str) -> None:
    snapshot = _snapshot()
    page = _event_page(snapshot)
    if mutation == "organization":
        page["events"][0]["organization_id"] = str(uuid4())  # type: ignore[index]
    elif mutation == "order":
        second = copy.deepcopy(page["events"][0])  # type: ignore[index]
        second["event_id"] = str(uuid4())
        second["event_cursor"] = 7
        page["events"].append(second)  # type: ignore[union-attr]
    elif mutation == "next":
        page["next_cursor"] = 7
    else:
        page["events"][0]["event_cursor"] = 10  # type: ignore[index]

    with pytest.raises(ValidationError):
        validate_catalog_product_event_page(page)


@pytest.mark.parametrize(
    ("mutate", "error_fragment"),
    [
        (lambda value: value.update({"unexpected": True}), "extra_forbidden"),
        (
            lambda value: value["asset_summary"].update({"unexpected": True}),
            "extra_forbidden",
        ),
        (lambda value: value.update({"snapshot_version": "3"}), "int_type"),
        (lambda value: value.update({"sequence": True}), "int_type"),
        (
            lambda value: value["facts"][0].update({"evidence_ids": []}),
            "require evidence",
        ),
        (
            lambda value: value.update({"cta_capabilities": ["DRAWING_UPLOAD", "DRAWING_UPLOAD"]}),
            "unique items",
        ),
    ],
)
def test_snapshot_contract_rejects_coercion_extras_and_broken_invariants(
    mutate,
    error_fragment: str,
) -> None:
    payload = _snapshot()
    mutate(payload)

    with pytest.raises(ValidationError, match=error_fragment):
        validate_catalog_product_snapshot(payload)


def test_arbitrary_schema_objects_allow_declared_extension_data() -> None:
    payload = _snapshot()
    payload["commercial_constraints"] = {"future": {"nested": [1, True, None]}}
    payload["capacity_snapshot"] = {"status": "CONSTRAINED", "reason_codes": ["CAPACITY"]}
    payload["certification_snapshot"] = {"scopes": {"ISO9001": ["CN", "DE"]}}
    payload["content_hash"] = recompute_product_snapshot_content_hash(payload)

    snapshot = validate_catalog_product_snapshot(payload)

    assert snapshot.capacity_snapshot["reason_codes"] == ["CAPACITY"]


def test_traceable_fact_and_outbound_claim_require_evidence() -> None:
    for epistemic_type in ("VERIFIED_FACT", "SUPPORTED_INFERENCE"):
        payload = _snapshot()
        payload["facts"][0]["epistemic_type"] = epistemic_type  # type: ignore[index]
        payload["facts"][0]["evidence_ids"] = []  # type: ignore[index]
        with pytest.raises(ValidationError, match="require evidence"):
            validate_catalog_product_snapshot(payload)

    payload = _snapshot()
    payload["approved_claims"][0]["evidence_ids"] = []  # type: ignore[index]
    with pytest.raises(ValidationError):
        validate_catalog_product_snapshot(payload)


def test_contracts_reject_duplicate_resource_identifiers() -> None:
    snapshot = _snapshot()
    portfolio = _portfolio(snapshot)
    duplicate_product = copy.deepcopy(portfolio["products"][0])  # type: ignore[index]
    duplicate_product["snapshot_id"] = str(uuid4())
    portfolio["products"].append(duplicate_product)  # type: ignore[union-attr]
    portfolio["indexed_product_count"] = 2
    with pytest.raises(ValidationError, match="unique product_id"):
        validate_catalog_portfolio_index(portfolio)

    snapshot_with_duplicate_ref = _snapshot()
    snapshot_with_duplicate_ref["evidence_refs"].append(  # type: ignore[union-attr]
        copy.deepcopy(snapshot_with_duplicate_ref["evidence_refs"][0])  # type: ignore[index]
    )
    with pytest.raises(ValidationError, match="unique evidence_id"):
        validate_catalog_product_snapshot(snapshot_with_duplicate_ref)

    evidence = _evidence(snapshot)
    evidence["evidence"].append(copy.deepcopy(evidence["evidence"][0]))  # type: ignore[union-attr,index]
    with pytest.raises(ValidationError, match="unique evidence_id"):
        validate_catalog_product_evidence(evidence)


def test_canonical_json_is_compact_unicode_sorted_and_preserves_array_order() -> None:
    first = {"末": ["二", "一"], "a": {"z": 1, "中": "齿轮"}}
    reordered_keys = {"a": {"中": "齿轮", "z": 1}, "末": ["二", "一"]}
    reordered_array = {"a": {"中": "齿轮", "z": 1}, "末": ["一", "二"]}

    encoded = canonical_json_bytes(first)

    assert encoded == canonical_json_bytes(reordered_keys)
    assert encoded != canonical_json_bytes(reordered_array)
    assert encoded.decode() == '{"a":{"z":1,"中":"齿轮"},"末":["二","一"]}'
    assert b" " not in encoded

    with pytest.raises(ValueError, match="Out of range float values"):
        canonical_json_bytes({"invalid": float("nan")})


def test_snapshot_hash_excludes_only_top_level_content_hash() -> None:
    snapshot = _snapshot()
    original_hash = recompute_product_snapshot_content_hash(snapshot)

    declared_hash_only = copy.deepcopy(snapshot)
    declared_hash_only["content_hash"] = HASH_A
    nested_hash_changed = copy.deepcopy(snapshot)
    nested_hash_changed["evidence_refs"][0]["content_hash"] = "sha256:" + ("b" * 64)  # type: ignore[index]

    assert recompute_product_snapshot_content_hash(declared_hash_only) == original_hash
    assert recompute_product_snapshot_content_hash(nested_hash_changed) != original_hash


def test_snapshot_hash_preserves_datetime_lexical_form_without_normalising() -> None:
    with_microseconds = _snapshot(created_at="2026-08-06T00:00:00.000000Z")
    with_z = copy.deepcopy(with_microseconds)
    with_z["created_at"] = "2026-08-06T00:00:00Z"
    with_offset = copy.deepcopy(with_microseconds)
    with_offset["created_at"] = "2026-08-06T00:00:00+00:00"

    assert validate_catalog_product_snapshot(with_microseconds).created_at.endswith(".000000Z")
    assert recompute_product_snapshot_content_hash(with_microseconds) != (
        recompute_product_snapshot_content_hash(with_z)
    )
    assert recompute_product_snapshot_content_hash(with_z) != (
        recompute_product_snapshot_content_hash(with_offset)
    )


def test_json_input_preserves_hash_relevant_datetime_text() -> None:
    payload = _snapshot(created_at="2026-08-06T00:00:00.000000Z")
    parsed = validate_catalog_product_snapshot(json.dumps(payload, ensure_ascii=False))

    assert parsed.created_at == "2026-08-06T00:00:00.000000Z"
    assert recompute_product_snapshot_content_hash(parsed) == payload["content_hash"]
