from __future__ import annotations

import pytest

from growth_runtime.direct_research_preview_content import (
    DirectResearchPreviewContentInputV1,
    direct_research_preview_content_agent_v1,
    direct_research_preview_input_from_payload_v1,
    direct_research_preview_regression_model_v1,
    generate_direct_research_preview_content,
    generate_direct_research_preview_content_v1,
    hydrate_direct_research_preview_content_v1,
)
from growth_runtime.live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    LandingCTAIntentV1,
    LandingSemanticDecisionV1,
    PageEmphasisV1,
    UnknownDisclosureV1,
)


def _input() -> DirectResearchPreviewContentInputV1:
    return DirectResearchPreviewContentInputV1(
        organization_ref="c9a45e22-2ab0-4e34-9e14-687a225c5132",
        candidate_ref="1488edee-4786-4745-9f08-bf0f62360df3",
        candidate_display_name="扬州海昌新材股份有限公司",
        source_snapshot_ref="7b77f19a-b032-4129-a525-c2557ab4af52",
        source_snapshot_hash="5" * 64,
        product_snapshot_ref="37afc99b-3f70-4f54-887e-371631f16dfb",
        product_snapshot_hash="e" * 64,
        catalog_snapshot_ref="837fb373-4c52-48e6-afac-f1ad3bc9150d",
        product_name="粉末冶金内外转子组件",
        product_category="sintered-pump-rotors",
        supported_product_inferences=("候选应用：润滑油泵及小型容积泵",),
        technical_constraint_facts=("具体适配须依据泵体、介质、图纸和寿命目标确认",),
        approved_claims=(
            ApprovedLandingClaimProjectionV1(
                ordinal=1,
                claim_ref="293e418e-0599-4b31-a7e9-4eb1bbcb5b4a",
                claim_content_hash="a" * 64,
                text=(
                    "该内外转子组件可作为润滑油泵及小型容积泵的候选方案；"
                    "具体适配需根据客户泵体、介质、图纸和寿命目标验证。"
                ),
                evidence_refs=("fd19a8fa-125f-436b-b75e-9e4aa2fa298b",),
            ),
        ),
    )


@pytest.mark.asyncio
async def test_real_agent_surface_is_one_request_no_tools_and_hydrated_copy() -> None:
    with direct_research_preview_content_agent_v1.override(
        model=direct_research_preview_regression_model_v1
    ):
        generated = await generate_direct_research_preview_content_v1(_input())

    assert generated.model_request_count == 1
    assert generated.tool_call_count == 0
    assert generated.provider_send_count == 0
    assert generated.plan.selected_claim_refs == ("293e418e-0599-4b31-a7e9-4eb1bbcb5b4a",)
    module = generated.plan.modules[0]
    assert "扬州海昌新材股份有限公司" in module.heading
    assert "UNKNOWN" in module.body
    assert "不构成买家认定、联系或发送授权" in module.body


@pytest.mark.asyncio
async def test_hydration_rejects_fit_claim_or_sample_cta() -> None:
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
            hydrate_direct_research_preview_content_v1(_input(), decision)


def test_input_rejects_contact_data_in_candidate_name() -> None:
    values = _input().model_dump(mode="json")
    values["candidate_display_name"] = "海昌新材 contact@example.com"
    with pytest.raises(ValueError):
        DirectResearchPreviewContentInputV1.model_validate(values)


def test_sync_wrapper_uses_real_identity_and_catalog_uuid_refs(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-plus")
    payload = {
        "organization_ref": "c9a45e22-2ab0-4e34-9e14-687a225c5132",
        "candidate_id": "1488edee-4786-4745-9f08-bf0f62360df3",
        "candidate_name": "扬州海昌新材股份有限公司",
        "source_evidence_snapshot_id": "7b77f19a-b032-4129-a525-c2557ab4af52",
        "source_snapshot_hash": f"sha256:{'5' * 64}",
        # This source prose must never be forwarded into the Agent prompt.
        "source_excerpt": "https://example.test contact@example.test",
        "product_snapshot_id": "37afc99b-3f70-4f54-887e-371631f16dfb",
        "product_snapshot_hash": f"sha256:{'e' * 64}",
        "catalog_snapshot_id": "837fb373-4c52-48e6-afac-f1ad3bc9150d",
        "product_name": "粉末冶金内外转子组件",
        "product_category": "sintered-pump-rotors",
        "technical_constraints": [{"text": "具体适配须依据泵体、介质、图纸和寿命目标确认"}],
        "approved_claims": [
            {
                "claim_id": "293e418e-0599-4b31-a7e9-4eb1bbcb5b4a",
                "text": (
                    "该内外转子组件可作为润滑油泵及小型容积泵的候选方案；"
                    "具体适配需根据客户泵体、介质、图纸和寿命目标验证。"
                ),
                "evidence_ids": ["fd19a8fa-125f-436b-b75e-9e4aa2fa298b"],
            }
        ],
    }
    adapted = direct_research_preview_input_from_payload_v1(payload)
    assert adapted.source_snapshot_hash == "5" * 64
    assert adapted.product_snapshot_hash == "e" * 64

    with direct_research_preview_content_agent_v1.override(
        model=direct_research_preview_regression_model_v1
    ):
        generated = generate_direct_research_preview_content(payload)

    assert generated.model_provider == "dashscope"
    assert generated.model_name == "qwen-plus"
    assert generated.model_request_count == 1
    assert generated.plan.selected_claim_refs == ("293e418e-0599-4b31-a7e9-4eb1bbcb5b4a",)
    assert generated.modules[0].evidence_refs == ("fd19a8fa-125f-436b-b75e-9e4aa2fa298b",)
