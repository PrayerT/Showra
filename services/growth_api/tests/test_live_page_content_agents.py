from __future__ import annotations

import pytest
from pydantic import ValidationError
from pydantic_ai.usage import UsageLimits

from growth_runtime.live_page_content_agents import (
    LIVE_PAGE_CONTENT_AGENT_ACTIVITY_CONFIG_V1,
    LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    LIVE_PAGE_CONTENT_SPECIALIST_MODEL_ACTIVITY_V1,
    live_page_content_specialist_agent_v1,
    materialize_landing_semantic_proposal_v1,
)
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

pytestmark = pytest.mark.asyncio


def _research_input() -> ContentResearchInputV1:
    lineage = LiveResearchAgentLineageV2(
        organization_id="organization:content-agent-tests",
        team_run_id="team-run:content-agent-tests",
        work_item_ref="team-work-item:content-agent-tests",
        mandate_ref="growth-mandate:content-agent-tests",
        mandate_content_hash="a" * 64,
        subject_ref="journey:content-agent-tests",
        subject_content_hash="b" * 64,
        prompt_bundle_version="live-page-content-prompt-v1",
        model_bundle_version="live-page-content-model-v1",
        toolset_version="no-tools-v1",
        policy_bundle_version="live-page-content-policy-v1",
    )
    return ContentResearchInputV1(
        lineage=lineage,
        journey_ref="journey:content-agent-tests",
        journey_version=2,
        journey_content_hash="c" * 64,
        qualification_snapshot_ref="qualification-snapshot:content-agent-tests",
        qualification_snapshot_hash="d" * 64,
        recipient_legal_name="Verified Pump Manufacturer Ltd",
        recipient_account_type="industrial pump manufacturer",
        recipient_region="CN-ZJ",
        verified_account_facts=("Registration status is active",),
        supported_account_inferences=("May purchase precision rotors",),
        account_evidence_refs=("account-evidence:identity",),
        catalog_product_ref="catalog-product:precision-rotor",
        product_snapshot_ref="product-snapshot:precision-rotor-v8",
        product_snapshot_hash="e" * 64,
        promotion_assessment_ref="promotion-assessment:precision-rotor-v4",
        promotion_assessment_hash="f" * 64,
        product_name="precision powder-metal rotor",
        product_category="industrial pump component",
        verified_product_facts=("Powder-metal rotor family is listed",),
        supported_product_inferences=("May fit compact oil pump assemblies",),
        technical_constraint_facts=("Final geometry requires drawing review",),
        commercial_constraint_codes=("MOQ_REQUIRES_CONFIRMATION",),
        capacity_status=ProductCapacityStatusV1.VERIFIED_CONSTRAINED,
        certification_facts=("Quality certification scope is recorded",),
        verified_application_facts=("Buyer manufactures industrial oil pumps",),
        supported_application_inferences=("Compact pump application may fit",),
        approved_claims=(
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
        unknown_codes=("FINAL_TOLERANCE_UNKNOWN",),
        risk_codes=("CAPACITY_CONFIRMATION_REQUIRED",),
        allowed_page_emphases=(PageEmphasisV1.DFM_REVIEW,),
        allowed_cta_intents=(LandingCTAIntentV1.DRAWING_REVIEW,),
        allowed_cta_capability_codes=(LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED,),
        allowed_unknown_disclosures=(UnknownDisclosureV1.EXPLICIT_BOTH,),
    )


def _decision(**updates: object) -> LandingSemanticDecisionV1:
    payload: dict[str, object] = {
        "selected_claim_ordinals": (1, 2),
        "page_emphasis": PageEmphasisV1.DFM_REVIEW,
        "cta_intent": LandingCTAIntentV1.DRAWING_REVIEW,
        "unknown_disclosure": UnknownDisclosureV1.EXPLICIT_BOTH,
    }
    payload.update(updates)
    return LandingSemanticDecisionV1.model_validate(payload)


async def test_content_specialist_makes_one_bounded_request_without_tools() -> None:
    research_input = _research_input()

    result = await live_page_content_specialist_agent_v1.run(
        research_input.model_dump_json(),
        usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
    )

    assert result.usage.requests == 1
    assert result.usage.tool_calls == 0
    assert result.output.model_dump(mode="json") == {
        "selected_claim_ordinals": [1, 2],
        "page_emphasis": "DFM_REVIEW",
        "cta_intent": "DRAWING_REVIEW",
        "unknown_disclosure": "EXPLICIT_BOTH",
    }


async def test_content_specialist_agent_has_no_tools_or_retry_budget() -> None:
    retry_policy = LIVE_PAGE_CONTENT_AGENT_ACTIVITY_CONFIG_V1["retry_policy"]

    assert retry_policy.maximum_attempts == 1
    assert (
        LIVE_PAGE_CONTENT_AGENT_ACTIVITY_CONFIG_V1["start_to_close_timeout"].total_seconds() == 60
    )
    assert live_page_content_specialist_agent_v1._user_toolsets == []
    assert live_page_content_specialist_agent_v1._dynamic_toolsets == []
    assert live_page_content_specialist_agent_v1._max_tool_retries == 0
    assert live_page_content_specialist_agent_v1._max_output_retries == 0
    assert (
        f"agent__{LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1}__model_request"
        == LIVE_PAGE_CONTENT_SPECIALIST_MODEL_ACTIVITY_V1
    )


async def test_materializer_hydrates_only_frozen_mechanics_and_semantics() -> None:
    research_input = _research_input()

    proposal = materialize_landing_semantic_proposal_v1(research_input, _decision())

    assert proposal.content_research_input_hash == canonical_live_page_content_hash(research_input)
    assert proposal.selected_claim_refs == (
        "claim:precision-rotor-process",
        "claim:precision-rotor-dfm",
    )
    assert proposal.selected_claim_content_hashes == ("1" * 64, "2" * 64)
    assert proposal.selected_claim_evidence_refs == (
        "product-evidence:process",
        "product-evidence:dfm",
    )
    assert (
        proposal.selected_cta_capability_code is LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED
    )
    assert proposal.capacity_status is ProductCapacityStatusV1.VERIFIED_CONSTRAINED
    assert proposal.commercial_constraint_codes == ("MOQ_REQUIRES_CONFIRMATION",)
    assert proposal.unknown_codes == ("FINAL_TOLERANCE_UNKNOWN",)
    assert proposal.risk_codes == ("CAPACITY_CONFIRMATION_REQUIRED",)
    assert proposal.requires_application_service is True
    assert proposal.domain_write_count == 0
    assert proposal.page_publish_count == 0
    assert proposal.provider_call_count == 0
    assert proposal.provider_send_count == 0
    assert proposal.customer_side_effect_count == 0
    assert proposal.external_side_effect_count == 0

    durable_payload = proposal.model_dump(mode="json")
    assert "product_name" not in durable_payload
    assert "recipient_legal_name" not in durable_payload
    assert "claim_text" not in durable_payload
    assert "verified_product_facts" not in durable_payload


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        ({"selected_claim_ordinals": (1, 3)}, "outside the frozen Claim projection"),
        (
            {"page_emphasis": PageEmphasisV1.APPLICATION_FIT},
            "page emphasis is outside",
        ),
        (
            {"cta_intent": LandingCTAIntentV1.SAMPLE_REQUEST},
            "CTA intent is outside",
        ),
        (
            {"unknown_disclosure": UnknownDisclosureV1.EXPLICIT_BEFORE_CTA},
            "unknown disclosure is outside",
        ),
    ],
)
async def test_materializer_rejects_choices_outside_frozen_input(
    updates: dict[str, object],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        materialize_landing_semantic_proposal_v1(
            _research_input(),
            _decision(**updates),
        )


async def test_materializer_rechecks_catalog_cta_capability() -> None:
    research_input = _research_input().model_copy(
        update={
            "allowed_cta_capability_codes": (LandingCTACapabilityCodeV1.SAMPLE_REQUEST_SUPPORTED,)
        }
    )

    with pytest.raises(ValueError, match="CTA capability is outside"):
        materialize_landing_semantic_proposal_v1(research_input, _decision())


async def test_durable_proposal_rejects_cta_capability_drift() -> None:
    proposal = materialize_landing_semantic_proposal_v1(_research_input(), _decision())
    payload = proposal.model_dump(mode="json")
    payload["selected_cta_capability_code"] = (
        LandingCTACapabilityCodeV1.SAMPLE_REQUEST_SUPPORTED.value
    )

    with pytest.raises(ValidationError, match="capability must match"):
        type(proposal).model_validate(payload)


async def test_materialization_is_deterministic_and_decision_bound() -> None:
    research_input = _research_input()
    first = materialize_landing_semantic_proposal_v1(research_input, _decision())
    second = materialize_landing_semantic_proposal_v1(research_input, _decision())
    changed = materialize_landing_semantic_proposal_v1(
        research_input,
        _decision(selected_claim_ordinals=(1,)),
    )

    assert first == second
    assert first.proposal_ref == second.proposal_ref
    assert first.proposal_ref != changed.proposal_ref
