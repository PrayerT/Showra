from __future__ import annotations

from market_research.b2b_directory_discovery import (
    B2B_DIRECTORY_DISCOVERY_SOURCE_ID,
    B2bDirectoryDiscoveryProvider,
)
from providers.contracts import canonical_sha256
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)

_SEARCH_HTML = (
    '<a target="_blank" href="https://qiye.gongchang.com/jinanyy/">济南元懿液压设备有限公司</a>'
    '<a target="_blank" href="https://qiye.gongchang.com/powder/">苏州示例粉末冶金有限公司</a>'
)


def _provider():
    return B2bDirectoryDiscoveryProvider(
        source_ref_hmac_key="a" * 32,
        response_receipt_hmac_key="b" * 32,
        response_receipt_key_id="b2b-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash="sha256:" + "c" * 64,
        fetch_html=lambda url: _SEARCH_HTML,
    )


def _query() -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id="b2b-discovery-query:test",
        query_plan_ref="b2b-query-plan:test",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref="agent-artifact:test",
        query_plan_artifact_hash="2" * 64,
        variant_id="query-variant:test",
        intent_code="B2B_DIRECTORY_DISCOVERY",
        product_snapshot_ref="product-snapshot:test",
        product_snapshot_hash="3" * 64,
        source_ids=(B2B_DIRECTORY_DISCOVERY_SOURCE_ID,),
        product_terms=("齿轮泵",),
        application_terms=("液压",),
        direct_account_role_terms=("液压设备制造商",),
        negative_terms=("贸易中间商",),
        regions=("CN",),
        language="zh-CN",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        page_size=20,
        max_pages=1,
        max_calls=1,
        max_cost_micros=100,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("CORPORATE_IDENTITY",),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )


def _request(provider, query) -> LiveAccountDiscoveryExecutionRequestV2:
    return LiveAccountDiscoveryExecutionRequestV2(
        search_attempt_ref="b2b-search-attempt:test",
        provider_binding_ref="b2b-provider-binding:test",
        request_nonce="sha256:" + "d" * 64,
        provider_capabilities_hash=canonical_sha256(provider.account_discovery_capabilities_v2()),
        query_hash=canonical_sha256(query),
        query=query,
    )


def test_discover_and_verify_receipt_roundtrip():
    provider = _provider()
    query = _query()
    page = provider.discover_accounts_v2(_request(provider, query))

    # 同行粉末冶金被过滤，只剩济南元懿液压。
    assert page.accepted_hit_count == 1
    assert page.observations[0].legal_name_hint == "济南元懿液压设备有限公司"
    assert page.observations[0].source_refs[0].source_uri == "https://qiye.gongchang.com/jinanyy/"
    assert provider.verify_account_discovery_receipt_v2(page) is True


def test_verify_rejects_tampered_receipt():
    provider = _provider()
    page = provider.discover_accounts_v2(_request(provider, _query()))
    tampered = page.model_copy(update={"raw_hit_count": 999})
    assert provider.verify_account_discovery_receipt_v2(tampered) is False
