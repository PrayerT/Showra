from __future__ import annotations

import pytest
from pydantic_ai.usage import UsageLimits

from growth_runtime.controlled_private_page_content_agents import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    controlled_private_page_content_regression_model_v1,
    controlled_private_page_content_specialist_agent_v1,
)
from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageContentInputV1,
    hydrate_controlled_private_page_proposal_v1,
)
from growth_runtime.controlled_private_page_model_manifest import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
    controlled_private_page_model_manifest_hash_v1,
    controlled_private_page_model_manifest_ref_v1,
    current_controlled_private_page_model_manifest_v1,
)
from growth_runtime.live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
    UnknownDisclosureV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_research_agent_contracts import LiveResearchAgentLineageV2

pytestmark = pytest.mark.asyncio


def _content_input() -> ControlledPrivatePageContentInputV1:
    manifest = current_controlled_private_page_model_manifest_v1()
    manifest_hash = controlled_private_page_model_manifest_hash_v1(manifest)
    lineage = LiveResearchAgentLineageV2(
        organization_id="organization:case-agent-tests",
        team_run_id="team-run:case-agent-tests",
        work_item_ref="team-work-item:case-agent-tests",
        mandate_ref="growth-mandate:case-agent-tests:v8",
        mandate_content_hash="a" * 64,
        subject_ref="controlled-private-page-case:case-agent-tests",
        subject_content_hash="b" * 64,
        prompt_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
        model_bundle_version=controlled_private_page_model_manifest_ref_v1(manifest_hash),
        toolset_version=CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
        policy_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    )
    return ControlledPrivatePageContentInputV1(
        lineage=lineage,
        page_case_ref="controlled-private-page-case:case-agent-tests",
        page_case_content_hash="b" * 64,
        qualification_projection_ref="canonical-research-review:case-agent-tests",
        qualification_projection_hash="c" * 64,
        product_snapshot_ref="product-snapshot:case-agent-tests",
        product_snapshot_hash="d" * 64,
        product_name="precision powder-metal rotor",
        product_category="industrial pump component",
        account_region="CN-JS",
        account_type="POWER_TOOL_OEM",
        verified_product_facts=("material: powder metal",),
        supported_product_inferences=("process review may apply",),
        technical_constraint_facts=("drawing review: required",),
        capacity_status=ProductCapacityStatusV1.UNKNOWN,
        approved_claims=(
            ApprovedLandingClaimProjectionV1(
                ordinal=1,
                claim_ref="claim:process",
                claim_content_hash="1" * 64,
                text="Supports a bounded manufacturing-process review",
                evidence_refs=("catalog-evidence:process",),
            ),
            ApprovedLandingClaimProjectionV1(
                ordinal=2,
                claim_ref="claim:review",
                claim_content_hash="2" * 64,
                text="Drawing-based engineering review is available",
                evidence_refs=("catalog-evidence:review",),
            ),
        ),
        account_evidence_refs=("official-registry-evidence:identity",),
    )


async def test_case_content_specialist_is_one_request_no_tools_and_enum_only() -> None:
    content_input = _content_input()

    with controlled_private_page_content_specialist_agent_v1.override(
        model=controlled_private_page_content_regression_model_v1
    ):
        result = await controlled_private_page_content_specialist_agent_v1.run(
            content_input.model_dump_json(),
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
    assert controlled_private_page_content_specialist_agent_v1._user_toolsets == []
    assert controlled_private_page_content_specialist_agent_v1._dynamic_toolsets == []
    assert (
        f"agent__{CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1}__model_request"
    ) == CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1


async def test_case_plan_is_hydrated_from_refs_and_carries_no_free_copy_or_buyer_label() -> None:
    content_input = _content_input()
    decision = LandingSemanticDecisionV1(
        selected_claim_ordinals=(1, 2),
        page_emphasis=PageEmphasisV1.DFM_REVIEW,
        cta_intent=LandingCTAIntentV1.DRAWING_REVIEW,
        unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
    )

    proposal = hydrate_controlled_private_page_proposal_v1(content_input, decision)

    assert proposal.content_input_hash == canonical_live_page_content_hash(content_input)
    assert proposal.selected_claim_refs == ("claim:process", "claim:review")
    assert proposal.disclosure_code == "DRAWING_REVIEW_REQUIRED"
    assert proposal.delivery_authorization == "NONE"
    assert proposal.buyer_label_authorization == "NONE"
    assert proposal.interaction_authorization == "NONE"
    assert proposal.public_access is False
    durable = proposal.model_dump(mode="json")
    assert "product_name" not in durable
    assert "account_type" not in durable
    assert "claim_text" not in durable
    assert "recipient_name" not in durable
    assert "body" not in durable


async def test_case_plan_rejects_sample_cta_and_fit_claiming_emphasis() -> None:
    content_input = _content_input()
    for decision in (
        LandingSemanticDecisionV1(
            selected_claim_ordinals=(1,),
            page_emphasis=PageEmphasisV1.APPLICATION_FIT,
            cta_intent=LandingCTAIntentV1.DRAWING_REVIEW,
            unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
        LandingSemanticDecisionV1(
            selected_claim_ordinals=(1,),
            page_emphasis=PageEmphasisV1.DFM_REVIEW,
            cta_intent=LandingCTAIntentV1.SAMPLE_REQUEST,
            unknown_disclosure=UnknownDisclosureV1.EXPLICIT_BOTH,
        ),
    ):
        with pytest.raises(ValueError):
            hydrate_controlled_private_page_proposal_v1(content_input, decision)


async def test_evidence_review_plan_preserves_exact_three_unknown_gates() -> None:
    values = _content_input().model_dump(mode="json")
    values.update(
        {
            "qualification_projection_ref": "canonical-evidence-review:case-agent-tests",
            "account_type": "UNKNOWN",
            "admission_class": "EVIDENCE_REVIEW",
            "unknown_codes": [
                "ACCOUNT_TYPE",
                "APPLICATION_TECHNICAL_FIT",
                "EXCLUSION",
            ],
            "fixed_disclosure_ref": ("controlled-private-page-disclosure:evidence-review:zh-CN:v1"),
        }
    )
    content_input = ControlledPrivatePageContentInputV1.model_validate(values)

    with controlled_private_page_content_specialist_agent_v1.override(
        model=controlled_private_page_content_regression_model_v1
    ):
        result = await controlled_private_page_content_specialist_agent_v1.run(
            content_input.model_dump_json(),
            usage_limits=UsageLimits(request_limit=1, tool_calls_limit=0),
        )
    proposal = hydrate_controlled_private_page_proposal_v1(
        content_input,
        result.output,
    )

    assert result.usage.requests == 1
    assert result.usage.tool_calls == 0
    assert proposal.admission_class == "EVIDENCE_REVIEW"
    assert proposal.unknown_codes == (
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    )
    assert proposal.fixed_disclosure_ref.endswith("evidence-review:zh-CN:v1")
    assert proposal.interaction_authorization == "NONE"
    assert proposal.delivery_authorization == "NONE"
