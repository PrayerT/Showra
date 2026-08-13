from __future__ import annotations

import pytest
from pydantic import ValidationError

from growth_runtime.live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    ContentResearchInputV1,
    LandingCTACapabilityCodeV1,
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_research_agent_contracts import LiveResearchAgentLineageV2


def _lineage() -> LiveResearchAgentLineageV2:
    return LiveResearchAgentLineageV2(
        organization_id="organization:content-tests",
        team_run_id="team-run:content-tests",
        work_item_ref="team-work-item:content-tests",
        mandate_ref="growth-mandate:content-tests",
        mandate_content_hash="a" * 64,
        subject_ref="journey:content-tests",
        subject_content_hash="b" * 64,
        prompt_bundle_version="live-page-content-prompt-v1",
        model_bundle_version="live-page-content-model-v1",
        toolset_version="no-tools-v1",
        policy_bundle_version="live-page-content-policy-v1",
    )


def _research_payload() -> dict[str, object]:
    return {
        "lineage": _lineage(),
        "journey_ref": "journey:content-tests",
        "journey_version": 3,
        "journey_content_hash": "c" * 64,
        "qualification_snapshot_ref": "qualification-snapshot:content-tests",
        "qualification_snapshot_hash": "d" * 64,
        "recipient_legal_name": "Verified Industrial Buyer Ltd",
        "recipient_account_type": "industrial pump manufacturer",
        "recipient_region": "CN-ZJ",
        "verified_account_facts": ("Registration status is active",),
        "supported_account_inferences": ("May source precision pump components",),
        "account_evidence_refs": (
            "account-evidence:identity",
            "account-evidence:direct-role",
        ),
        "catalog_product_ref": "catalog-product:precision-rotor",
        "product_snapshot_ref": "product-snapshot:precision-rotor-v7",
        "product_snapshot_hash": "e" * 64,
        "promotion_assessment_ref": "promotion-assessment:precision-rotor-v3",
        "promotion_assessment_hash": "f" * 64,
        "product_name": "precision powder-metal rotor",
        "product_category": "industrial pump component",
        "verified_product_facts": ("Powder-metal rotor family is listed",),
        "supported_product_inferences": ("HYPOTHESIS: suitable for compact oil pumps",),
        "technical_constraint_facts": ("Final geometry requires drawing review",),
        "commercial_constraint_codes": ("MOQ_REQUIRES_CONFIRMATION",),
        "capacity_status": ProductCapacityStatusV1.VERIFIED_CONSTRAINED,
        "certification_facts": ("Quality certification scope is recorded",),
        "verified_application_facts": ("Buyer manufactures industrial oil pumps",),
        "supported_application_inferences": (
            "Product may fit compact lubrication pump assemblies",
        ),
        "approved_claims": (
            ApprovedLandingClaimProjectionV1(
                ordinal=1,
                claim_ref="claim:precision-rotor-process",
                claim_content_hash="1" * 64,
                text="Supports powder-metal rotor manufacturing review",
                evidence_refs=("product-evidence:process",),
            ),
            ApprovedLandingClaimProjectionV1(
                ordinal=2,
                claim_ref="claim:precision-rotor-dfm",
                claim_content_hash="2" * 64,
                text="Drawing-based DFM review is available",
                evidence_refs=("product-evidence:dfm",),
            ),
        ),
        "unknown_codes": ("FINAL_TOLERANCE_UNKNOWN",),
        "risk_codes": ("CAPACITY_CONFIRMATION_REQUIRED",),
        "allowed_page_emphases": (
            PageEmphasisV1.APPLICATION_FIT,
            PageEmphasisV1.DFM_REVIEW,
        ),
        "allowed_cta_intents": (
            LandingCTAIntentV1.TECHNICAL_REQUIREMENTS,
            LandingCTAIntentV1.DRAWING_REVIEW,
        ),
        "allowed_cta_capability_codes": (
            LandingCTACapabilityCodeV1.TECHNICAL_REQUIREMENTS_INTAKE,
            LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED,
        ),
        "allowed_unknown_disclosures": (
            UnknownDisclosureV1.EXPLICIT_BEFORE_CTA,
            UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    }


def _decision_payload() -> dict[str, object]:
    return {
        "selected_claim_ordinals": (1, 2),
        "page_emphasis": PageEmphasisV1.DFM_REVIEW,
        "cta_intent": LandingCTAIntentV1.DRAWING_REVIEW,
        "unknown_disclosure": UnknownDisclosureV1.EXPLICIT_BOTH,
    }


def test_model_decision_surface_contains_only_ordinals_and_enums() -> None:
    decision = LandingSemanticDecisionV1.model_validate(_decision_payload())

    assert decision.model_dump(mode="json") == {
        "selected_claim_ordinals": [1, 2],
        "page_emphasis": "DFM_REVIEW",
        "cta_intent": "DRAWING_REVIEW",
        "unknown_disclosure": "EXPLICIT_BOTH",
    }
    schema = LandingSemanticDecisionV1.model_json_schema()
    assert set(schema["properties"]) == {
        "selected_claim_ordinals",
        "page_emphasis",
        "cta_intent",
        "unknown_disclosure",
    }
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize("extra_field", ["body", "claim_ref", "content_hash", "url"])
def test_model_decision_rejects_free_text_and_mechanical_fields(extra_field: str) -> None:
    payload = {**_decision_payload(), extra_field: "must-not-pass"}

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        LandingSemanticDecisionV1.model_validate(payload)


@pytest.mark.parametrize("ordinals", [(2, 1), (1, 1), (0,), (5,)])
def test_model_decision_rejects_noncanonical_or_out_of_range_ordinals(
    ordinals: tuple[int, ...],
) -> None:
    with pytest.raises(ValidationError):
        LandingSemanticDecisionV1.model_validate(
            {**_decision_payload(), "selected_claim_ordinals": ordinals}
        )


def test_content_research_input_freezes_bounded_catalog_research() -> None:
    research_input = ContentResearchInputV1.model_validate(_research_payload())

    assert research_input.capacity_status is ProductCapacityStatusV1.VERIFIED_CONSTRAINED
    assert research_input.verified_product_facts == ("Powder-metal rotor family is listed",)
    assert research_input.supported_product_inferences == (
        "HYPOTHESIS: suitable for compact oil pumps",
    )
    assert research_input.commercial_constraint_codes == ("MOQ_REQUIRES_CONFIRMATION",)
    assert len(canonical_live_page_content_hash(research_input)) == 64


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("verified_product_facts", "UNKNOWN: annual capacity"),
        ("verified_product_facts", "HYPOTHESIS: stainless grade is available"),
        ("technical_constraint_facts", "SUPPORTED_INFERENCE: tolerance is feasible"),
        ("certification_facts", "未知：certificate scope"),
    ],
)
def test_unknown_or_hypothesis_knowledge_cannot_enter_verified_fact_fields(
    field_name: str,
    value: str,
) -> None:
    with pytest.raises(ValidationError, match="cannot contain UNKNOWN or HYPOTHESIS"):
        ContentResearchInputV1.model_validate({**_research_payload(), field_name: (value,)})


def test_supported_product_inference_and_unknown_code_remain_separate() -> None:
    payload = {
        **_research_payload(),
        "supported_product_inferences": ("HYPOTHESIS: alternative alloy may fit",),
        "unknown_codes": ("ALLOY_COMPATIBILITY_UNKNOWN",),
    }

    research_input = ContentResearchInputV1.model_validate(payload)

    assert research_input.supported_product_inferences == ("HYPOTHESIS: alternative alloy may fit",)
    assert research_input.unknown_codes == ("ALLOY_COMPATIBILITY_UNKNOWN",)
    assert "alternative alloy" not in " ".join(research_input.verified_product_facts)


def test_cta_intents_require_exact_catalog_capability_mapping() -> None:
    payload = {
        **_research_payload(),
        "allowed_cta_capability_codes": (LandingCTACapabilityCodeV1.SAMPLE_REQUEST_SUPPORTED,),
    }

    with pytest.raises(ValidationError, match="must correspond exactly"):
        ContentResearchInputV1.model_validate(payload)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("verified_product_facts", "Details at https://catalog.invalid/item"),
        ("certification_facts", "Ask quality@example.invalid for certificate"),
    ],
)
def test_catalog_research_text_rejects_urls_and_contact_data(
    field_name: str,
    value: str,
) -> None:
    with pytest.raises(ValidationError, match="cannot contain"):
        ContentResearchInputV1.model_validate({**_research_payload(), field_name: (value,)})


def test_content_hash_is_stable_and_binds_product_research() -> None:
    first = ContentResearchInputV1.model_validate(_research_payload())
    second = ContentResearchInputV1.model_validate(_research_payload())
    changed = ContentResearchInputV1.model_validate(
        {
            **_research_payload(),
            "capacity_status": ProductCapacityStatusV1.UNKNOWN,
        }
    )

    assert canonical_live_page_content_hash(first) == canonical_live_page_content_hash(second)
    assert canonical_live_page_content_hash(first) != canonical_live_page_content_hash(changed)
