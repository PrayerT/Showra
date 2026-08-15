"""Doubao 候选 → 出页 编排的确定性校验测试（preflight fail-closed + 流水线调用）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.test import override_settings

from market_research.doubao_candidate_to_page import (
    DOUBAO_SEARCH_SOURCE_ID,
    DoubaoCandidateToPageError,
    preflight_doubao_candidate_to_page,
    run_doubao_candidate_to_page,
)
from providers.contracts import PageModule
from tests.test_direct_research_preview_services import _RecordingPageProvider
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db(transaction=True)


def _screened_doubao_graph(slug: str):
    organization, run, candidate, evidence, entity, now = _search_graph(slug)
    candidate.source_id = DOUBAO_SEARCH_SOURCE_ID
    candidate.save(update_fields=["source_id", "updated_at"])
    return organization, run, candidate, evidence, entity, now


def test_preflight_rejects_non_doubao_candidate() -> None:
    organization, run, candidate, _e, _n, _now = _search_graph("doubao-pf-non-doubao")
    with pytest.raises(DoubaoCandidateToPageError, match="not a Doubao"):
        preflight_doubao_candidate_to_page(
            organization_id=organization.id,
            candidate_id=candidate.id,
            study_id=run.study_id,
        )


def test_preflight_accepts_screened_doubao_candidate() -> None:
    organization, run, candidate, _evidence, _e, _now = _screened_doubao_graph("doubao-pf-ok")
    selected_evidence = candidate.source_evidence_snapshots.order_by("-captured_at", "-id").first()
    preflight = preflight_doubao_candidate_to_page(
        organization_id=organization.id,
        candidate_id=candidate.id,
        study_id=run.study_id,
    )
    assert preflight.state == "READY"
    assert preflight.product_snapshot_id == run.study.product_snapshot_id
    assert preflight.candidate_name == candidate.legal_name_hint
    assert preflight.source_evidence_snapshot_id == selected_evidence.id
    assert preflight.customer_side_effect_count == 0


@override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://showroom.example.com")
def test_run_invokes_preview_pipeline_with_frozen_spu() -> None:
    organization, run, candidate, _evidence, _e, _now = _screened_doubao_graph("doubao-run")
    selected_evidence = candidate.source_evidence_snapshots.order_by("-captured_at", "-id").first()
    product = run.study.product_snapshot
    claim = product.approved_claims[0]

    def generate(payload):
        return SimpleNamespace(
            modules=(
                PageModule(
                    module_key="research-preview",
                    heading="内部研究预览",
                    body="基于已批准 Claim 的产品事实预览。",
                    evidence_refs=tuple(claim["evidence_ids"]),
                ),
            ),
            model_provider="dashscope",
            model_name="qwen-plus",
            model_request_count=1,
        )

    provider = _RecordingPageProvider()
    result = run_doubao_candidate_to_page(
        organization_id=organization.id,
        candidate_id=candidate.id,
        study_id=run.study_id,
        content_generator=generate,
        page_provider=provider,
    )
    assert provider.calls == ["CREATE", "PUBLISH", "VALIDATE"]
    assert provider.request.product_snapshot_id == str(product.catalog_snapshot_id)
    assert result.source_evidence_snapshot_id == selected_evidence.id
    assert result.customer_side_effect_count == 0
