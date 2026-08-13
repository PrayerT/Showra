from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import ValidationError

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
)
from growth_runtime.pilot_account_discovery import (
    PilotOfficialEvidenceTarget,
    build_pilot_account_discovery_benchmark,
    run_pilot_account_discovery,
    run_pilot_official_disclosure_discovery,
    validate_pilot_official_pdf_url,
)
from providers.dashscope_web_search import DashScopeWebSearchProvider
from providers.errors import LiveProviderError
from providers.official_disclosure_lookup import OfficialDisclosureLookup

NOW = datetime(2026, 8, 10, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
API_KEY = "test-dashscope-key-must-never-be-logged"
HMAC_KEY = b"separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = b"separate-response-receipt-key-32bytes!"
OFFICIAL_PDF = "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF"


def _lineage() -> LiveResearchAgentLineageV2:
    return LiveResearchAgentLineageV2(
        organization_id="organization:pilot-account-discovery",
        team_run_id="team-run:pilot-account-discovery",
        work_item_ref="team-work-item:account-researcher",
        mandate_ref="growth-mandate:pilot-account-discovery",
        mandate_content_hash="1" * 64,
        subject_ref="product-market-hypothesis:pilot-account-discovery",
        subject_content_hash="2" * 64,
        prompt_bundle_version="live-research-prompts-v2",
        model_bundle_version="approved-model-bundle-v1",
        toolset_version="query-plan-proposal-only-v2",
        policy_bundle_version="live-research-policy-v2",
    )


def _plan(
    *,
    product_terms: tuple[str, ...] = ("粉末冶金内外转子",),
    application_terms: tuple[str, ...] = ("变速箱油泵",),
    intent_code: str = "DISCOVER_DIRECT_BUYER_PRIMARY_EVIDENCE",
) -> AccountDiscoveryQueryPlanV2:
    variant = AccountDiscoveryQueryVariantV2(
        variant_id="query-variant:official-filings",
        intent_code=intent_code,
        product_terms=product_terms,
        application_terms=application_terms,
        direct_account_role_terms=("油泵OEM",),
        negative_terms=("粉末冶金供应商", "贸易商"),
        regions=("CN",),
        language="zh-CN",
        source_types=("REGULATORY_DISCLOSURE",),
        max_pages=1,
        max_calls=1,
        max_cost_micros=100_000,
        cursor_strategy="FIRST_PAGE_ONLY",
        evidence_goal_codes=("CURRENT_CATEGORY_PROCUREMENT",),
        stop_condition_codes=("FETCHABLE_OFFICIAL_PDF_FOUND",),
    )
    return AccountDiscoveryQueryPlanV2(
        lineage=_lineage(),
        plan_ref="account-discovery-query-plan:pilot:v2",
        selected_hypothesis_ref="product-market-hypothesis:pilot",
        selected_hypothesis_hash="3" * 64,
        product_snapshot_ref="growth-product-snapshot:pm-gerotor-001",
        product_snapshot_hash="4" * 64,
        allowed_regions=("CN",),
        allowed_account_types=("油泵OEM",),
        variants=(variant,),
        total_max_pages=1,
        total_max_calls=1,
        total_max_cost_micros=100_000,
        deduplication_key_version="account-dedup-v2",
        expected_unknown_codes=("ACTIVE_BUYER_SIGNAL_UNKNOWN",),
    )


def _response() -> httpx.Response:
    payload = {
        "output": {
            "text": "ignored model prose",
            "search_info": {
                "search_results": [
                    {
                        "title": "湖南美湖智造股份有限公司2025年半年度报告",
                        "url": OFFICIAL_PDF,
                        "legal_name": "湖南美湖智造股份有限公司",
                    },
                    {
                        "title": "湖南美湖智造股份有限公司官网",
                        "url": "https://www.hnjyb.com.cn/company/about",
                        "legal_name": "湖南美湖智造股份有限公司",
                    },
                    {
                        "title": "没有完整法人名的行业文章",
                        "url": "https://news.example.com/article/1",
                    },
                ]
            },
        }
    }
    return httpx.Response(
        200,
        headers={"content-type": "application/json"},
        content=json.dumps(payload, ensure_ascii=False).encode(),
    )


def _provider_factory(sink):
    return DashScopeWebSearchProvider(
        api_key=API_KEY,
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="dashscope-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN",),
        transport=httpx.MockTransport(lambda _request: _response()),
        now=lambda: NOW,
        operator_locator_handoff=True,
        operator_locator_sink=sink,
    )


def test_pilot_runs_signed_live_discovery_and_retains_only_official_pdf() -> None:
    batch = run_pilot_account_discovery(
        _plan(),
        query_plan_artifact_ref="agent-artifact:pilot-query-plan",
        query_plan_artifact_hash="5" * 64,
        provider_factory=_provider_factory,
    )

    assert batch.execution_mode.value == "LIVE"
    assert batch.simulation is False
    assert batch.raw_hit_count == 3
    assert batch.accepted_document_hit_count == 2
    assert len(batch.accepted_document_hits) == 2
    assert {item.legal_name_hint for item in batch.accepted_document_hits} == {
        "湖南美湖智造股份有限公司"
    }
    assert batch.unique_legal_name_hint_count == 1
    assert batch.identity_verified_account_count == 0
    assert batch.rejected_hit_count == 1
    assert batch.verified_search_receipt_count == 1
    assert len(batch.execution_prompt_hashes) == 1
    assert batch.execution_prompt_hashes[0].startswith("sha256:")
    assert batch.discarded_non_official_locator_count == 1
    assert batch.retained_non_official_exact_url_count == 0
    assert batch.customer_side_effect_count == 0
    assert len(batch.official_evidence_targets) == 1
    assert batch.official_document_target_count == 1
    target = batch.official_evidence_targets[0]
    assert isinstance(target, PilotOfficialEvidenceTarget)
    assert target.source_uri == OFFICIAL_PDF
    assert target.source_host == "static.cninfo.com.cn"
    assert target.legal_name_hint == "湖南美湖智造股份有限公司"
    assert target.discovery_prompt_hash.startswith("sha256:")
    assert target.discovery_receipt_hash == (batch.result_pages[0].provider_receipt_payload_hash)
    tampered = target.model_dump(mode="python")
    tampered["source_uri"] = "https://static.cninfo.com.cn/finalpage/2025-04-26/1223324308.PDF"
    with pytest.raises(ValidationError, match="source_locator_hash"):
        PilotOfficialEvidenceTarget.model_validate(tampered)
    serialized = batch.model_dump(mode="json")
    assert "/finalpage/2025-08-29/1224602867.PDF" in json.dumps(serialized, ensure_ascii=False)
    assert "/company/about" not in json.dumps(serialized, ensure_ascii=False)

    benchmark = build_pilot_account_discovery_benchmark(batch)
    repeated = build_pilot_account_discovery_benchmark(batch)
    assert benchmark == repeated
    assert benchmark.outcome == "OFFICIAL_DOCUMENT_TARGET_FOUND"
    assert benchmark.provider_call_count == 1
    assert benchmark.raw_hit_count == 3
    assert benchmark.accepted_document_hit_count == 2
    assert benchmark.unique_legal_name_hint_count == 1
    assert benchmark.official_document_target_count == 1
    assert benchmark.identity_verified_account_count == 0
    assert benchmark.benchmark_hash.startswith("sha256:")


@pytest.mark.parametrize(
    "url",
    (
        "http://static.cninfo.com.cn/finalpage/2025/a.PDF",
        "https://evil.example/finalpage/2025/a.PDF",
        "https://static.cninfo.com.cn/private/a.PDF",
        "https://static.cninfo.com.cn/finalpage/2025/a.PDF?download=1",
        "https://static.sse.com.cn/disclosure/listedinfo/announcement/a.html",
    ),
)
def test_official_target_allowlist_fails_closed(url: str) -> None:
    with pytest.raises((LiveProviderError, ValueError, ValidationError)):
        validate_pilot_official_pdf_url(url)


def test_locator_handoff_requires_explicit_operator_mode() -> None:
    with pytest.raises(ValueError, match="enabled together"):
        DashScopeWebSearchProvider(
            api_key=API_KEY,
            source_ref_hmac_key=HMAC_KEY,
            response_receipt_hmac_key=RECEIPT_HMAC_KEY,
            response_receipt_key_id="dashscope-response-receipt-key",
            response_receipt_key_version="v1",
            terms_content_hash=TERMS_HASH,
            operator_locator_sink=lambda _items: None,
        )


def test_agent_terms_run_primary_official_disclosure_backend_with_signed_target() -> None:
    announcement = {
        "secCode": "603319",
        "secName": "美湖股份",
        "orgId": "9900028874",
        "announcementId": "1225133054",
        "shortTitle": "2025年年度报告",
        "announcementTime": 1776700800000,
        "adjunctUrl": "finalpage/2026-04-21/1225133054.PDF",
        "adjunctType": "PDF",
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=json.dumps(
                {"totalRecordNum": 1, "announcements": [announcement]},
                ensure_ascii=False,
            ).encode(),
        )

    plan = _plan(
        product_terms=("公司采购的主要原材料", "内外转子"),
        application_terms=("机油泵",),
        intent_code="OFFICIAL_BUYER_EVIDENCE_DISCOVERY",
    )
    with OfficialDisclosureLookup(
        receipt_hmac_key=b"official-disclosure-pilot-test-key",
        receipt_key_id="official-disclosure-pilot-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    ) as provider:
        batch = run_pilot_official_disclosure_discovery(
            plan,
            query_plan_artifact_ref="agent-artifact:pilot-query-plan",
            query_plan_artifact_hash="5" * 64,
            date_from=date(2024, 1, 1),
            date_to=date(2026, 8, 10),
            provider=provider,
        )

    assert batch.query_terms == ("公司采购的主要原材料", "内外转子", "机油泵")
    assert batch.provider_call_count == 1
    assert batch.verified_receipt_count == 1
    assert batch.upstream_total_record_count == 1
    assert len(batch.targets) == 1
    assert batch.official_document_target_count == 1
    assert batch.unique_issuer_name_hint_count == 1
    assert batch.identity_verified_account_count == 0
    target = batch.targets[0]
    assert target.discovery_provider_kind == "OFFICIAL_DISCLOSURE_SEARCH"
    assert target.issuer_name_hint == "美湖股份"
    assert target.legal_name_hint is None
    assert target.identity_status == "UNVERIFIED"
    assert target.source_uri == ("https://static.cninfo.com.cn/finalpage/2026-04-21/1225133054.PDF")
    assert target.simulation is False
    assert target.customer_side_effect_count == 0
