from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from providers.contracts import canonical_sha256
from providers.doubao_account_discovery import (
    DoubaoAccountDiscoveryProvider,
)
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_PROVIDER_ID
from providers.errors import LiveProviderError
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryProviderV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import LiveBuyerSignalType

NOW = datetime(2026, 8, 14, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
ACCESS_KEY = "AKLTtest"
SECRET_KEY = "test-secret"
HMAC_KEY = b"separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = b"separate-response-receipt-key-32bytes!"


def _volcengine_payload(results: list[dict[str, object]]) -> dict[str, object]:
    return {
        "ResponseMetadata": {"RequestId": "req-1"},
        "Result": {
            "ResultCount": len(results),
            "TimeCost": 100,
            "WebResults": results,
        },
    }


def _response(results: list[dict[str, object]]) -> httpx.Response:
    return httpx.Response(200, json=_volcengine_payload(results))


def _provider(handler) -> DoubaoAccountDiscoveryProvider:
    return DoubaoAccountDiscoveryProvider(
        access_key_id=ACCESS_KEY,
        secret_access_key=SECRET_KEY,
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN", "en"),
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _query(**updates: object) -> LiveAccountDiscoveryQueryV2:
    values: dict[str, object] = {
        "query_id": "account-discovery-query:variant-a",
        "query_plan_ref": "account-query-plan:team-run-1",
        "query_plan_hash": "1" * 64,
        "query_plan_artifact_ref": "agent-artifact:account-plan-1",
        "query_plan_artifact_hash": "2" * 64,
        "variant_id": "query-variant:direct-oem-a",
        "intent_code": "DIRECT_ACCOUNT_DISCOVERY",
        "product_snapshot_ref": "product-snapshot:gear-v1",
        "product_snapshot_hash": "3" * 64,
        "source_ids": ("doubao-authorized-web-search",),
        "product_terms": ("粉末冶金齿轮", "烧结传动件"),
        "application_terms": ("电动工具传动",),
        "direct_account_role_terms": ("电动工具OEM",),
        "negative_terms": ("贸易中间商",),
        "regions": ("CN-JS",),
        "language": "zh-CN",
        "source_types": (
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,
        ),
        "page_size": 10,
        "max_pages": 1,
        "max_calls": 1,
        "max_cost_micros": 50_000,
        "cursor_strategy": LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        "cursor": None,
        "evidence_goal_codes": ("DIRECT_ACCOUNT_ROLE", "CORPORATE_IDENTITY"),
        "stop_condition_codes": ("FIRST_PAGE_COMPLETED",),
    }
    values.update(updates)
    return LiveAccountDiscoveryQueryV2.model_validate(values)


def _request(
    provider: DoubaoAccountDiscoveryProvider,
    query: LiveAccountDiscoveryQueryV2 | None = None,
) -> LiveAccountDiscoveryExecutionRequestV2:
    exact_query = query or _query()
    return LiveAccountDiscoveryExecutionRequestV2(
        search_attempt_ref=f"search-attempt:{exact_query.variant_id}",
        provider_binding_ref="search-provider-binding:doubao-v2",
        request_nonce=canonical_sha256({"variant": exact_query.variant_id}),
        provider_capabilities_hash=canonical_sha256(provider.account_discovery_capabilities_v2()),
        query_hash=canonical_sha256(exact_query),
        query=exact_query,
    )


def _company_result(title: str = "苏州真实工具制造有限公司官方网站") -> dict[str, object]:
    return {
        "Title": title,
        "Url": "https://buyer.example.com/company/profile",
        "SiteName": "企业官网",
        "Summary": "苏州真实工具制造有限公司生产电动工具。",
    }


def test_is_v2_provider_and_registers_v1_capabilities() -> None:
    with _provider(lambda _req: _response([])) as provider:
        assert isinstance(provider, LiveAccountDiscoveryProviderV2)
        caps = provider.account_discovery_capabilities_v2()
        assert caps.descriptor.provider_id == DOUBAO_WEB_SEARCH_PROVIDER_ID
        assert provider.capabilities().descriptor.provider_id == DOUBAO_WEB_SEARCH_PROVIDER_ID


def test_v2_result_is_unverified_with_legal_name_and_receipt_verifies() -> None:
    with _provider(lambda _req: _response([_company_result()])) as provider:
        page = provider.discover_accounts_v2(_request(provider))
        assert provider.verify_account_discovery_receipt_v2(page) is True
        tampered = page.model_copy(update={"query_plan_ref": "account-query-plan:tampered"})
        assert provider.verify_account_discovery_receipt_v2(tampered) is False

    assert page.contract_version == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    assert page.qualification_status == "UNVERIFIED"
    assert page.buyer_signal_type is LiveBuyerSignalType.UNKNOWN
    assert page.accepted_hit_count == 1
    observation = page.observations[0]
    assert observation.legal_name_hint == "苏州真实工具制造有限公司"
    assert observation.buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    source = observation.source_refs[0]
    assert source.source_uri == "https://buyer.example.com/company/profile"
    assert source.source_locator_receipt.startswith("hmac-sha256:")
    assert source.published_at is None and source.expires_at is None


def test_result_without_corporate_name_is_rejected() -> None:
    non_corporate = {
        "Title": "粉末冶金转子采购信息汇总",
        "Url": "https://buyer.example.com/industry/news",
        "SiteName": "行业资讯",
        "Summary": "本文汇总粉末冶金转子行业采购信息。",
    }
    with _provider(lambda _req: _response([non_corporate])) as provider:
        page = provider.discover_accounts_v2(_request(provider))
    assert page.accepted_hit_count == 0
    assert page.rejected_hit_count == 1
    assert page.rejection_reason_counts[0].reason_code == "LEGAL_ENTITY_IDENTITY_HINT_MISSING"


@pytest.mark.parametrize(
    ("title", "expected"),
    (
        (
            "国内主要供应商如浙江东睦科达磁电有限公司",
            "浙江东睦科达磁电有限公司",
        ),
        (
            "CA498柴油机是道依茨一汽(大连)柴油机有限公司",
            "道依茨一汽(大连)柴油机有限公司",
        ),
        # Region-prefixed names must not lose their leading 如/是/为 chars.
        ("如皋市真实工具有限公司", "如皋市真实工具有限公司"),
        ("江苏如通石油机械股份有限公司", "江苏如通石油机械股份有限公司"),
    ),
)
def test_legal_name_hint_strips_sentence_fragment_prefix(title: str, expected: str) -> None:
    assert DoubaoAccountDiscoveryProvider._legal_name_hint(title=title, snippet=None) == expected


def test_pii_is_redacted_from_serialized_page() -> None:
    result = {
        "Title": "苏州真实工具制造有限公司官方网站",
        "Url": "https://buyer.example.com/company/profile?ref=public",
        "SiteName": "企业官网",
        "Summary": (
            "苏州真实工具制造有限公司生产电动工具。"
            "联系人张三，电话13800138000，邮箱buyer@example.com"
        ),
    }
    with _provider(lambda _req: _response([result])) as provider:
        page = provider.discover_accounts_v2(_request(provider))
    serialized = page.model_dump_json()
    for forbidden in ("张三", "13800138000", "buyer@example.com"):
        assert forbidden not in serialized
    source_url = page.observations[0].source_refs[0].source_uri
    assert source_url == "https://buyer.example.com/company/profile?ref=public"


def test_auth_failure_maps_to_live_provider_error() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"ResponseMetadata": {"Error": {"Code": "InvalidAccessKey"}}},
        )

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as exc_info:
        provider.discover_accounts_v2(_request(provider))
    assert exc_info.value.code == "DOUBAO_SEARCH_AUTH_REJECTED"


def test_construct_bypass_is_revalidated_before_network() -> None:
    network_calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        return _response([])

    with _provider(handler) as provider:
        request = _request(provider)
        unsafe_query = request.query.model_copy(update={"product_terms": ("buyer@example.com",)})
        unsafe_request = request.model_copy(
            update={"query": unsafe_query, "query_hash": canonical_sha256(unsafe_query)}
        )
        with pytest.raises(LiveProviderError, match="failed complete boundary validation"):
            provider.discover_accounts_v2(unsafe_request)

    assert network_calls == 0


def test_execution_prompt_hash_is_stable_deterministic_search_string() -> None:
    with _provider(lambda _req: _response([])) as provider:
        h1 = provider.account_discovery_execution_prompt_hash_v2(_query())
        h2 = provider.account_discovery_execution_prompt_hash_v2(_query())
        h3 = provider.account_discovery_execution_prompt_hash_v2(
            _query(product_terms=("其他产品",))
        )
    assert h1 == h2
    assert h1 != h3
    assert h1.startswith("sha256:")
