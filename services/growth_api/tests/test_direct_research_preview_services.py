from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.test import override_settings
from django.utils import timezone

from journeys.direct_research_preview_services import create_direct_research_preview
from providers.contracts import (
    PageModule,
    PageStatus,
    PageValidationResult,
    PageVersionResult,
    PublishedPage,
)
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db


class _RecordingPageProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.request = None
        self.page_id = str(uuid4())
        self.preview_ref = f"/s/{'R' * 24}"
        self.content_hash = f"sha256:{'8' * 64}"

    def create(self, request):
        self.calls.append("CREATE")
        self.request = request
        return PageVersionResult(
            page_version_id=self.page_id,
            provider_id="showra-catalog-pages-v1",
            journey_id=request.journey_id,
            status=PageStatus.GENERATED,
            template_version=request.template_version,
            content_hash=self.content_hash,
            controlled_preview_ref=self.preview_ref,
            simulation=False,
            created_at=timezone.now(),
        )

    def publish(self, page_version_id: str):
        assert page_version_id == self.page_id
        self.calls.append("PUBLISH")
        return PublishedPage(
            page_version_id=self.page_id,
            provider_id="showra-catalog-pages-v1",
            status=PageStatus.VALIDATING,
            controlled_preview_ref=self.preview_ref,
            published_at=timezone.now(),
            simulation=False,
            content_hash=self.content_hash,
        )

    def validate(self, page_version_id: str):
        assert page_version_id == self.page_id
        self.calls.append("VALIDATE")
        return PageValidationResult(
            page_version_id=self.page_id,
            provider_id="showra-catalog-pages-v1",
            status=PageStatus.READY,
            reachable=True,
            reason_codes=("PAGE_READY",),
            validated_at=timezone.now(),
            content_hash=self.content_hash,
        )


@override_settings(GROWTH_SHOWROOM_PUBLIC_ORIGIN="https://showroom.example.com")
def test_direct_research_preview_uses_catalog_snapshot_and_has_no_send_path() -> None:
    organization, run, candidate, _evidence, _entity, _now = _search_graph(
        "direct-research-preview"
    )
    product = run.study.product_snapshot
    selected_evidence = candidate.source_evidence_snapshots.order_by("-captured_at", "-id").first()
    claim = product.approved_claims[0]
    captured_payload = {}

    def generate(payload):
        captured_payload.update(payload)
        return SimpleNamespace(
            modules=(
                PageModule(
                    module_key="research-preview",
                    heading="内部研究预览",
                    body=(
                        "基于公开企业资料形成候选适配假设；产品事实只采用已批准 Claim，"
                        "具体适配仍需图纸评审。"
                    ),
                    evidence_refs=tuple(claim["evidence_ids"]),
                ),
            ),
            model_provider="dashscope",
            model_name="qwen-plus",
            model_request_count=1,
        )

    provider = _RecordingPageProvider()
    result = create_direct_research_preview(
        organization_id=organization.id,
        study_id=run.study_id,
        candidate_id=candidate.id,
        product_snapshot_id=product.id,
        content_generator=generate,
        page_provider=provider,
    )

    assert provider.calls == ["CREATE", "PUBLISH", "VALIDATE"]
    assert provider.request.product_snapshot_id == str(product.catalog_snapshot_id)
    assert provider.request.journey_id == f"research-preview:{candidate.id}"
    assert provider.request.campaign_id == f"research-preview:{run.study_id}"
    assert result.source_evidence_snapshot_id == selected_evidence.id
    assert result.preview_url == f"https://showroom.example.com{provider.preview_ref}"
    assert result.model_provider == "dashscope"
    assert result.model_name == "qwen-plus"
    assert result.model_request_count == 1
    assert result.page_provider_call_count == 3
    assert result.message_count == 0
    assert result.delivery_attempt_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert captured_payload["candidate_name"] == candidate.legal_name_hint
    assert captured_payload["product_name"] == product.product_name
    assert captured_payload["source_evidence_snapshot_id"] == str(selected_evidence.id)
