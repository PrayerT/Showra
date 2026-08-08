from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx

from providers.contracts import ExecutionMode, canonical_sha256
from providers.dashscope_web_search import DashScopeWebSearchProvider
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
    LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryProviderV1,
)
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
)

NOW = datetime(2026, 8, 8, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
API_KEY = "test-dashscope-key-must-never-be-logged"
HMAC_KEY = b"separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = b"separate-response-receipt-key-32bytes!"


def _query() -> LiveBuyerEvidenceSearchQueryV1:
    return LiveBuyerEvidenceSearchQueryV1(
        query_id="query-1",
        source_ids=("dashscope-authorized-web-search",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-1",
        product_terms=("粉末冶金齿轮",),
        application_terms=("电动工具传动",),
        target_account_type_hypothesis="电动工具 OEM",
        published_after=NOW - timedelta(days=30),
        published_before=NOW + timedelta(days=1),
        page_size=10,
    )


def _payload(results: list[object]) -> dict[str, object]:
    return {
        "output": {
            "text": "ignored model prose",
            "search_info": {"search_results": results},
        }
    }


def _response(results: list[object]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json"},
        content=json.dumps(_payload(results), ensure_ascii=False).encode(),
    )


def _provider(handler) -> DashScopeWebSearchProvider:
    return DashScopeWebSearchProvider(
        api_key=API_KEY,
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="dashscope-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _request(provider: DashScopeWebSearchProvider) -> LiveAccountDiscoveryExecutionRequestV1:
    query = _query()
    return LiveAccountDiscoveryExecutionRequestV1(
        search_attempt_ref="search-attempt:account-discovery-1",
        provider_binding_ref="search-provider-binding-1",
        request_nonce=canonical_sha256({"attempt": "account-discovery-1"}),
        provider_capabilities_hash=canonical_sha256(provider.capabilities()),
        query_hash=canonical_sha256(query),
        query=query,
    )


def test_undated_corporate_page_becomes_unknown_candidate_with_signed_receipt() -> None:
    result = {
        "title": "江苏真实精密零部件有限公司官方网站",
        "url": "https://www.real-precision.example.com/company/profile",
        "snippet": (
            "江苏真实精密零部件有限公司生产传动件。"
            "采购联系人张三，电话13800138000，邮箱buyer@example.com"
        ),
        "published_time": None,
    }
    with _provider(lambda _request: _response([result])) as provider:
        assert isinstance(provider, LiveAccountDiscoveryProviderV1)
        page = provider.discover_accounts(_request(provider))
        verified = provider.verify_account_discovery_receipt(page)

    assert verified is True
    assert page.contract_version == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
    assert page.accepted_hit_count == 1
    observation = page.observations[0]
    assert observation.legal_name_hint == "江苏真实精密零部件有限公司"
    assert observation.notice_title == LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE
    assert observation.buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    assert observation.published_at is None
    assert observation.source_refs[0].published_at is None
    assert observation.source_refs[0].captured_at == NOW
    assert observation.source_refs[0].evidence_level.value == "SEARCH_METADATA_HINT"
    assert observation.source_refs[0].source_uri == "https://www.real-precision.example.com/"
    serialized = page.model_dump_json()
    for forbidden in ("张三", "13800138000", "buyer@example.com", "/company/profile"):
        assert forbidden not in serialized


def test_account_discovery_never_relabels_procurement_words_as_buyer_signal() -> None:
    result = {
        "title": "江苏真实精密零部件有限公司采购与询价中心",
        "url": "https://www.real-precision.example.com/",
        "snippet": "江苏真实精密零部件有限公司采购粉末冶金齿轮并发布RFQ",
    }
    with _provider(lambda _request: _response([result])) as provider:
        page = provider.discover_accounts(_request(provider))

    assert page.accepted_hit_count == 1
    assert page.observations[0].buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN


def test_dated_or_malformed_pages_stay_out_of_evergreen_candidate_route() -> None:
    results = [
        {
            "title": "江苏甲方工具有限公司公司介绍",
            "url": "https://alpha.example.com/",
            "published_time": "2026-08-07T08:00:00+08:00",
        },
        {
            "title": "江苏乙方工具有限公司公司介绍",
            "url": "https://beta.example.com/",
            "published_time": "unknown",
        },
        {
            "title": "江苏丙方工具有限公司公司介绍",
            "url": "https://gamma.example.com/",
            "deadline": "2026-09-01T08:00:00+08:00",
        },
        {
            "title": "粉末冶金行业资讯",
            "url": "https://news.example.com/",
        },
    ]
    with _provider(lambda _request: _response(results)) as provider:
        page = provider.discover_accounts(_request(provider))

    assert page.accepted_hit_count == 0
    assert {item.reason_code: item.count for item in page.rejection_reason_counts} == {
        "EVERGREEN_PAGE_EXPIRY_PRESENT": 1,
        "LEGAL_ENTITY_IDENTITY_HINT_MISSING": 1,
        "PUBLISHED_AT_INVALID": 1,
        "PUBLISHED_AT_PRESENT_USE_BUYER_EVIDENCE_SEARCH": 1,
    }


def test_old_v1_buyer_evidence_search_still_rejects_same_undated_page() -> None:
    result = {
        "title": "江苏真实精密零部件有限公司官方网站",
        "url": "https://www.real-precision.example.com/",
        "snippet": "江苏真实精密零部件有限公司生产传动件",
    }
    with _provider(lambda _request: _response([result])) as provider:
        discovery_page = provider.discover_accounts(_request(provider))
        query = _query()
        from providers.live_search_contracts import LiveSearchExecutionRequestV1

        search_request = LiveSearchExecutionRequestV1(
            search_attempt_ref="search-attempt:buyer-evidence-1",
            provider_binding_ref="search-provider-binding-1",
            request_nonce=canonical_sha256({"attempt": "buyer-evidence-1"}),
            provider_capabilities_hash=canonical_sha256(provider.capabilities()),
            query_hash=canonical_sha256(query),
            query=query,
        )
        buyer_evidence_page = provider.search(search_request)
        discovery_rejected_by_v1_verifier = provider.verify_search_receipt(discovery_page)  # type: ignore[arg-type]
        v1_rejected_by_discovery_verifier = provider.verify_account_discovery_receipt(  # type: ignore[arg-type]
            buyer_evidence_page
        )

    assert discovery_page.accepted_hit_count == 1
    assert buyer_evidence_page.accepted_hit_count == 0
    assert discovery_rejected_by_v1_verifier is False
    assert v1_rejected_by_discovery_verifier is False
    assert buyer_evidence_page.rejection_reason_counts[0].reason_code == (
        "PUBLISHED_AT_MISSING_OR_INVALID"
    )


def test_account_discovery_request_remains_live_only() -> None:
    with _provider(lambda _request: _response([])) as provider:
        request = _request(provider)

    assert request.query.execution_mode is ExecutionMode.LIVE
    assert request.query.scenario_id is None
