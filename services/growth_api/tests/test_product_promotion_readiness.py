import uuid
from datetime import UTC, datetime

from portfolio.contracts import (
    CatalogPortfolioProductV1,
    CatalogProductSnapshotV1,
)
from portfolio.readiness import (
    PromotionReadinessStatus,
    ReadinessContext,
    ReadinessRuleBundle,
    _non_empty_text,
    _non_negative_number,
    _parse_rfc3339,
    evaluate_full_readiness,
    evaluate_index_readiness,
)

HASH = "sha256:" + ("a" * 64)


def test_non_empty_text_rejects_ascii_and_common_unicode_whitespace() -> None:
    for value in (" ", "\t", "\n", "\r", "\f", "\v", "\u00a0", "\u3000"):
        assert _non_empty_text(value) is False
    assert _non_empty_text(" CN-JS ") is True


def test_non_negative_number_handles_arbitrary_json_integer_without_float_coercion() -> None:
    assert _non_negative_number(10**1000) is True
    assert _non_negative_number(-(10**1000)) is False
    assert _non_negative_number(True) is False


def test_rfc3339_parser_requires_colon_offset_and_uppercase_z() -> None:
    assert _parse_rfc3339("2026-08-07T10:00:00Z") is not None
    assert _parse_rfc3339("2026-08-07T10:00:00.1Z") is not None
    assert _parse_rfc3339("2026-08-07T10:00:00.123456Z") is not None
    assert _parse_rfc3339("2026-08-07T10:00:00.Z") is None
    assert _parse_rfc3339("2026-08-07T10:00:00.1234567Z") is None
    assert _parse_rfc3339("2026-08-07T18:00:00+08:00") is not None
    assert _parse_rfc3339("2026-08-07T10:00:00+14:00") is not None
    assert _parse_rfc3339("2026-08-07T18:00:00+0800") is None
    assert _parse_rfc3339("2026-08-07T18:00:00+08") is None
    assert _parse_rfc3339("2026-08-07T10:00:00z") is None
    assert _parse_rfc3339("2026-08-07T24:00:00Z") is None
    assert _parse_rfc3339("2026-08-07T23:59:60Z") is None
    assert _parse_rfc3339("2026-08-07T10:00:00+24:00") is None
    assert _parse_rfc3339("2026-08-07T10:00:00+23:59") is None
    assert _parse_rfc3339("2026-08-07T10:00:00+14:01") is None


def _index_product(**overrides) -> CatalogPortfolioProductV1:
    payload = {
        "product_id": str(uuid.uuid4()),
        "snapshot_id": str(uuid.uuid4()),
        "snapshot_version": 1,
        "sequence": 1,
        "name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "烧结传动件",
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
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "content_hash": HASH,
        "updated_at": "2026-08-06T00:00:00.000000Z",
    }
    payload.update(overrides)
    return CatalogPortfolioProductV1.model_validate(payload)


def _snapshot(**overrides) -> CatalogProductSnapshotV1:
    evidence_id = str(uuid.uuid4())
    product_id = str(uuid.uuid4())
    payload = {
        "contract_version": "1.0",
        "catalog_organization_id": str(uuid.uuid4()),
        "catalog_product_id": product_id,
        "snapshot_id": str(uuid.uuid4()),
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "烧结传动件",
        "facts": [],
        "approved_claims": [
            {
                "claim_id": "claim-drawing-customization-v1",
                "key": "drawing_customization",
                "text": "支持按图评估定制。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [
            {
                "key": "application_scenario",
                "value": "无刷电钻传动",
                "unit": None,
                "epistemic_type": "SUPPORTED_INFERENCE",
                "evidence_ids": [evidence_id],
            }
        ],
        "technical_constraints": [
            {
                "key": "final_fit_confirmation",
                "value": "REQUIRED",
                "unit": None,
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [evidence_id],
            }
        ],
        "commercial_constraints": {
            "constraints_known": True,
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
        },
        "capacity_snapshot": {
            "status": "AVAILABLE",
            "quantity": 5000,
            "unit": "pieces",
            "period": "MONTH",
            "source_ref": f"evidence:{evidence_id}",
            "as_of": "2026-08-01T00:00:00.000000Z",
            "valid_until": "2026-09-01T00:00:00.000000Z",
        },
        "certification_snapshot": {
            "scope_known": True,
            "external_claim_allowed": False,
        },
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH}],
        "content_hash": HASH,
        "created_at": "2026-08-06T00:00:00.000000Z",
    }
    payload.update(overrides)
    return CatalogProductSnapshotV1.model_validate(payload)


def test_index_hard_failure_does_not_request_full_snapshot() -> None:
    product = _index_product(claim_summary={"approved_count": 0, "critical_unknown_count": 3})

    decision = evaluate_index_readiness(product, context=ReadinessContext())

    assert decision.status == PromotionReadinessStatus.NOT_READY
    assert decision.requires_full_snapshot is False
    assert "NO_APPROVED_CLAIMS" in decision.reason_codes


def test_simulation_override_only_defers_claim_check_to_full_snapshot() -> None:
    product = _index_product(claim_summary={"approved_count": 0, "critical_unknown_count": 3})

    decision = evaluate_index_readiness(
        product,
        context=ReadinessContext(has_simulation_override=True),
    )

    assert decision.status is None
    assert decision.requires_full_snapshot is True
    assert "SIMULATION_OVERRIDE_REQUIRES_FULL_VALIDATION" in decision.reason_codes


def test_simulation_override_cannot_bypass_missing_page_media() -> None:
    product = _index_product(
        claim_summary={"approved_count": 0, "critical_unknown_count": 3},
        asset_summary={
            "public_qa_passed_image_count": 0,
            "original_image_count": 1,
            "page_payload_ready": False,
        },
    )

    decision = evaluate_index_readiness(
        product,
        context=ReadinessContext(has_simulation_override=True),
    )

    assert decision.status == PromotionReadinessStatus.NOT_READY
    assert "NO_PAGE_READY_MEDIA" in decision.reason_codes


def test_complete_snapshot_is_ready() -> None:
    decision = evaluate_full_readiness(
        _snapshot(),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.READY


def test_unknown_capacity_requires_review_and_score_cannot_override() -> None:
    decision = evaluate_full_readiness(
        _snapshot(capacity_snapshot={"status": "UNKNOWN"}),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CAPACITY_REQUIRES_REVIEW" in decision.reason_codes


def test_mandate_region_mismatch_is_not_ready() -> None:
    decision = evaluate_full_readiness(
        _snapshot(),
        context=ReadinessContext(allowed_regions=frozenset({"DE-BY"})),
    )

    assert decision.status == PromotionReadinessStatus.NOT_READY
    assert "MANDATE_REGION_NOT_DELIVERABLE" in decision.reason_codes


def test_unknown_critical_technical_constraint_requires_review() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            technical_constraints=[
                {
                    "key": "drawing_tolerance",
                    "value": None,
                    "unit": None,
                    "epistemic_type": "UNKNOWN",
                    "evidence_ids": [],
                }
            ]
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CRITICAL_TECHNICAL_CONSTRAINT_UNKNOWN" in decision.reason_codes


def test_empty_applications_require_review() -> None:
    decision = evaluate_full_readiness(
        _snapshot(applications=[]),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "APPLICATIONS_UNSPECIFIED" in decision.reason_codes


def test_empty_technical_constraints_require_review_by_default() -> None:
    decision = evaluate_full_readiness(
        _snapshot(technical_constraints=[]),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "TECHNICAL_CONSTRAINTS_UNSPECIFIED" in decision.reason_codes


def test_hypothetical_application_cannot_be_promoted_to_product_fact() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            applications=[
                {
                    "key": "application_scenario",
                    "value": "电动工具传动",
                    "unit": None,
                    "epistemic_type": "HYPOTHESIS",
                    "evidence_ids": [],
                }
            ]
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "APPLICATION_UNKNOWN" in decision.reason_codes


def test_hypothetical_technical_boundary_requires_review() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            technical_constraints=[
                {
                    "key": "final_fit_confirmation",
                    "value": "MAY_BE_REQUIRED",
                    "unit": None,
                    "epistemic_type": "HYPOTHESIS",
                    "evidence_ids": [],
                }
            ]
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CRITICAL_TECHNICAL_CONSTRAINT_UNKNOWN" in decision.reason_codes


def test_available_capacity_without_verifiable_metadata_requires_review() -> None:
    decision = evaluate_full_readiness(
        _snapshot(capacity_snapshot={"status": "AVAILABLE"}),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert {
        "CAPACITY_QUANTITY_UNKNOWN",
        "CAPACITY_UNIT_UNKNOWN",
        "CAPACITY_PERIOD_UNKNOWN",
        "CAPACITY_SOURCE_UNKNOWN",
        "CAPACITY_FRESHNESS_UNKNOWN",
    }.issubset(decision.reason_codes)


def test_stale_available_capacity_requires_review() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            capacity_snapshot={
                "status": "AVAILABLE",
                "quantity": 5000,
                "unit": "pieces",
                "period": "MONTH",
                "source_ref": "factory-capacity-ledger:v1",
                "as_of": "2025-01-01T00:00:00.000000Z",
                "valid_until": "2027-01-01T00:00:00.000000Z",
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CAPACITY_FRESHNESS_INVALID" in decision.reason_codes


def test_capacity_source_must_bind_to_snapshot_evidence() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            capacity_snapshot={
                "status": "AVAILABLE",
                "quantity": 5000,
                "unit": "pieces",
                "period": "MONTH",
                "source_ref": f"evidence:{uuid.uuid4()}",
                "as_of": "2026-08-01T00:00:00.000000Z",
                "valid_until": "2026-09-01T00:00:00.000000Z",
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CAPACITY_SOURCE_UNVERIFIED" in decision.reason_codes


def test_capacity_must_still_be_current_at_live_preflight_time() -> None:
    decision = evaluate_full_readiness(
        _snapshot(),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
            evaluated_at=datetime(2026, 9, 2, tzinfo=UTC),
        ),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CAPACITY_FRESHNESS_INVALID" in decision.reason_codes


def test_commercial_constraints_require_moq_lead_time_and_region() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            commercial_constraints={
                "constraints_known": True,
                "allowed_regions": [],
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert {
        "DELIVERY_REGION_UNKNOWN",
        "MOQ_UNKNOWN",
        "LEAD_TIME_UNKNOWN",
    }.issubset(decision.reason_codes)


def test_certification_outbound_claim_requires_explicit_scope() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            certification_snapshot={
                "scope_known": True,
                "external_claim_allowed": True,
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CERTIFICATION_OUTBOUND_SCOPE_UNKNOWN" in decision.reason_codes


def test_certification_outbound_scope_requires_bound_evidence() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            certification_snapshot={
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": ["PRODUCT_MODEL_PM_G_001"],
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "CERTIFICATION_EVIDENCE_UNKNOWN" in decision.reason_codes


def test_certification_outbound_scope_with_bound_evidence_is_ready() -> None:
    snapshot = _snapshot()
    evidence_id = snapshot.evidence_refs[0].evidence_id
    snapshot = snapshot.model_copy(
        update={
            "certification_snapshot": {
                "scope_known": True,
                "external_claim_allowed": True,
                "outbound_scopes": ["PRODUCT_MODEL_PM_G_001"],
                "evidence_ids": [evidence_id],
            }
        }
    )

    decision = evaluate_full_readiness(
        snapshot,
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.READY


def test_explicit_certification_no_claim_is_ready() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            certification_snapshot={
                "scope_known": True,
                "claim_policy": "NO_CLAIM",
            }
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.READY


def test_unsafe_cta_is_not_ready() -> None:
    decision = evaluate_full_readiness(
        _snapshot(cta_capabilities=["AUTO_PRICE_COMMITMENT"]),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.NOT_READY
    assert "CTA_CAPABILITY_NOT_ALLOWED" in decision.reason_codes


def test_unresolved_claim_evidence_is_not_ready() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            approved_claims=[
                {
                    "claim_id": "claim-with-missing-evidence-v1",
                    "key": "drawing_customization",
                    "text": "支持按图评估定制。",
                    "evidence_ids": [str(uuid.uuid4())],
                    "approval_scope": "OUTBOUND",
                }
            ]
        ),
        context=ReadinessContext(allowed_regions=frozenset({"CN-JS"})),
    )

    assert decision.status == PromotionReadinessStatus.NOT_READY
    assert "CLAIM_EVIDENCE_UNRESOLVED" in decision.reason_codes


def test_frozen_simulation_v1_scope_preserves_historical_oracle() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            technical_constraints=[],
            capacity_snapshot={
                "status": "AVAILABLE",
                "scope": "SMALL_BATCH_DRY_RUN",
            },
        ),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            has_simulation_override=True,
            rule_bundle=ReadinessRuleBundle.SINTERA_SIMULATION_V1,
        ),
    )

    assert decision.status == PromotionReadinessStatus.READY


def test_strict_v2_can_be_forced_for_a_simulation_context() -> None:
    decision = evaluate_full_readiness(
        _snapshot(
            technical_constraints=[],
            capacity_snapshot={
                "status": "AVAILABLE",
                "scope": "SMALL_BATCH_DRY_RUN",
            },
        ),
        context=ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            has_simulation_override=True,
            rule_bundle=ReadinessRuleBundle.STRICT_V2,
        ),
    )

    assert decision.status == PromotionReadinessStatus.REVIEW_REQUIRED
    assert "TECHNICAL_CONSTRAINTS_UNSPECIFIED" in decision.reason_codes
    assert "CAPACITY_QUANTITY_UNKNOWN" in decision.reason_codes
