from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from providers.contracts import ExecutionMode, canonical_sha256
from providers.dashscope_web_search import (
    DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
    DashScopeWebSearchProvider,
)
from providers.errors import LiveProviderError
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryProviderV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
)
from providers.registry import ProviderRegistry, ProviderRegistryError, RegistryPurpose

NOW = datetime(2026, 8, 10, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
API_KEY = "test-dashscope-key-must-never-be-logged"
HMAC_KEY = b"separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = b"separate-response-receipt-key-32bytes!"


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
        "source_ids": ("dashscope-authorized-web-search",),
        "product_terms": ("粉末冶金齿轮", "烧结传动件"),
        "application_terms": ("电动工具传动",),
        "direct_account_role_terms": ("电动工具OEM",),
        "negative_terms": ("贸易中间商", "行业资讯"),
        "regions": ("CN-JS", "CN-ZJ"),
        "language": "zh-CN",
        "source_types": (
            LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            LiveAccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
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
    provider: DashScopeWebSearchProvider,
    query: LiveAccountDiscoveryQueryV2 | None = None,
) -> LiveAccountDiscoveryExecutionRequestV2:
    exact_query = query or _query()
    return LiveAccountDiscoveryExecutionRequestV2(
        search_attempt_ref=f"search-attempt:{exact_query.variant_id}",
        provider_binding_ref="search-provider-binding:dashscope-v2",
        request_nonce=canonical_sha256({"variant": exact_query.variant_id}),
        provider_capabilities_hash=canonical_sha256(provider.account_discovery_capabilities_v2()),
        query_hash=canonical_sha256(exact_query),
        query=exact_query,
    )


def _frozen_query_from_prompt(prompt: str) -> dict[str, object]:
    marker = "FROZEN_QUERY_JSON="
    assert prompt.count(marker) == 1
    return json.loads(prompt.split(marker, 1)[1])


def test_v2_prompt_explains_but_does_not_expand_exact_frozen_query() -> None:
    captured_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content))
        return _response([])

    with _provider(handler) as provider:
        query = _query()
        request = _request(provider, query)
        page = provider.discover_accounts_v2(request)

    assert request.query_hash == canonical_sha256(query)
    assert page.query_hash == request.query_hash
    body = captured_bodies[0]
    prompt = body["input"]["messages"][0]["content"]  # type: ignore[index]
    assert isinstance(prompt, str)
    prompt_document = _frozen_query_from_prompt(prompt)
    assert prompt_document == query.model_dump(mode="json")
    for field_name in (
        "query_plan_ref",
        "query_plan_hash",
        "query_plan_artifact_ref",
        "query_plan_artifact_hash",
        "variant_id",
        "intent_code",
        "product_snapshot_ref",
        "product_snapshot_hash",
        "source_ids",
        "product_terms",
        "application_terms",
        "direct_account_role_terms",
        "negative_terms",
        "regions",
        "language",
        "source_types",
        "page_size",
        "max_pages",
        "max_calls",
        "max_cost_micros",
        "cursor_strategy",
        "cursor",
        "evidence_goal_codes",
        "stop_condition_codes",
    ):
        assert prompt_document[field_name] == query.model_dump(mode="json")[field_name]
    canonical_query = json.dumps(
        query.model_dump(mode="json"),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert prompt.endswith(canonical_query)
    assert query.negative_terms == ("贸易中间商", "行业资讯")
    assert [item.value for item in query.source_types] == [
        "OFFICIAL_WEBSITE",
        "REGULATORY_DISCLOSURE",
    ]
    for forbidden_extension in (
        "自行构造多个检索词",
        "生产厂家",
        "制造商",
        "至少 5 个",
    ):
        assert forbidden_extension not in prompt


def test_multiple_agent_variants_remain_separate_exact_provider_calls() -> None:
    prompts: list[dict[str, object]] = []
    request_hashes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompts.append(_frozen_query_from_prompt(body["input"]["messages"][0]["content"]))
        request_hashes.append(canonical_sha256(body))
        return _response([])

    query_a = _query()
    query_b = _query(
        query_id="account-discovery-query:variant-b",
        variant_id="query-variant:procurement-b",
        intent_code="PUBLIC_PROCUREMENT_DISCOVERY",
        application_terms=("工业机器人减速传动",),
        direct_account_role_terms=("机器人本体OEM",),
        negative_terms=("经销商",),
        regions=("CN-GD",),
        source_types=(LiveAccountDiscoverySourceTypeV2.PUBLIC_PROCUREMENT,),
        language="en",
        evidence_goal_codes=("PUBLIC_PROCUREMENT_ORIGIN",),
        stop_condition_codes=("PUBLIC_PROCUREMENT_PAGE_COMPLETED",),
    )
    with _provider(handler) as provider:
        provider.discover_accounts_v2(_request(provider, query_a))
        provider.discover_accounts_v2(_request(provider, query_b))

    assert prompts == [query_a.model_dump(mode="json"), query_b.model_dump(mode="json")]
    assert prompts[0]["negative_terms"] == ["贸易中间商", "行业资讯"]
    assert prompts[1]["negative_terms"] == ["经销商"]
    assert prompts[0]["source_types"] != prompts[1]["source_types"]
    assert len(set(request_hashes)) == 2


@pytest.mark.parametrize(
    ("field_name", "unsafe_value", "message"),
    (
        ("product_terms", ("buyer@example.com",), "personal contact"),
        ("application_terms", ("https://buyer.example.com/",), "URL"),
        ("direct_account_role_terms", ("Authorization: Bearer secret",), "credentials"),
        ("negative_terms", ("江苏已知买家有限公司",), "account seed"),
    ),
)
def test_v2_contract_rejects_pii_url_credentials_and_corporate_seeds(
    field_name: str,
    unsafe_value: object,
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        _query(**{field_name: unsafe_value})


@pytest.mark.parametrize("extra_field", ("account_seed", "company_url", "contact_email"))
def test_v2_schema_has_no_seed_url_or_contact_input_slot(extra_field: str) -> None:
    values = _query().model_dump(mode="python")
    values[extra_field] = "forbidden"

    with pytest.raises(ValidationError, match="extra_forbidden"):
        LiveAccountDiscoveryQueryV2.model_validate(values)


def test_construct_bypass_is_revalidated_before_network() -> None:
    network_calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        return _response([])

    with _provider(handler) as provider:
        request = _request(provider)
        unsafe_query = request.query.model_copy(update={"product_terms": ("buyer@example.com",)})
        unsafe_request = request.model_copy(
            update={
                "query": unsafe_query,
                "query_hash": canonical_sha256(unsafe_query),
            }
        )
        with pytest.raises(
            LiveProviderError,
            match="failed complete boundary validation",
        ):
            provider.discover_accounts_v2(unsafe_request)

    assert network_calls == 0


def test_v2_result_is_unverified_unknown_public_origin_and_receipt_tamper_fails() -> None:
    upstream_result = {
        "title": "苏州真实工具制造有限公司官方网站",
        "url": "https://buyer.example.com/company/profile?ref=public",
        "snippet": (
            "苏州真实工具制造有限公司生产电动工具。"
            "联系人张三，电话13800138000，邮箱buyer@example.com"
        ),
    }
    with _provider(lambda _request: _response([upstream_result])) as provider:
        page = provider.discover_accounts_v2(_request(provider))
        assert provider.verify_account_discovery_receipt_v2(page) is True
        tampered = page.model_copy(update={"query_plan_ref": "account-query-plan:tampered"})
        assert provider.verify_account_discovery_receipt_v2(tampered) is False

    assert page.contract_version == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    assert page.qualification_status == "UNVERIFIED"
    assert page.buyer_signal_type is LiveBuyerSignalType.UNKNOWN
    assert page.observations[0].buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    source = page.observations[0].source_refs[0]
    assert source.source_uri == "https://buyer.example.com/"
    assert source.source_locator_receipt.startswith("hmac-sha256:")
    serialized = page.model_dump_json()
    for forbidden in ("张三", "13800138000", "buyer@example.com", "/company/profile"):
        assert forbidden not in serialized


def test_provider_response_hash_is_stable_redacted_upstream_projection_in_signed_receipt() -> None:
    original = {
        "title": "苏州真实工具制造有限公司官方网站",
        "url": "https://buyer.example.com/company/profile",
        "snippet": "苏州真实工具制造有限公司生产电动工具",
    }
    changed = {
        **original,
        "url": "https://buyer.example.com/about-us",
    }
    with _provider(lambda _request: _response([original])) as provider_a:
        page_a = provider_a.discover_accounts_v2(_request(provider_a))
    with _provider(lambda _request: _response([original])) as provider_b:
        page_b = provider_b.discover_accounts_v2(_request(provider_b))
    with _provider(lambda _request: _response([changed])) as provider_c:
        page_c = provider_c.discover_accounts_v2(_request(provider_c))

    assert page_a.provider_response_hash == page_b.provider_response_hash
    assert page_a.provider_response_hash != page_c.provider_response_hash
    assert page_a.provider_receipt_payload_hash == page_b.provider_receipt_payload_hash
    tampered = page_a.model_copy(
        update={"provider_response_hash": canonical_sha256({"tampered": True})}
    )
    with _provider(lambda _request: _response([])) as verifier:
        assert verifier.verify_account_discovery_receipt_v2(tampered) is False


def test_registry_pins_v2_capability_and_exact_receipt_without_changing_v1_slot() -> None:
    with _provider(lambda _request: _response([])) as provider:
        registry = ProviderRegistry(
            execution_mode=ExecutionMode.LIVE,
            purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
            network_policy_hash=canonical_sha256({"policy": "read-only"}),
        )
        registry.register_live_search(provider)
        snapshot = registry.seal()
        pinned = registry.live_account_discovery_v2(DASHSCOPE_WEB_SEARCH_PROVIDER_ID)
        request = _request(provider)
        page = pinned.discover_accounts_v2(request)

        assert isinstance(provider, LiveAccountDiscoveryProviderV2)
        assert snapshot.registrations[0].capabilities_hash == canonical_sha256(
            provider.capabilities()
        )
        assert canonical_sha256(pinned.account_discovery_capabilities_v2()) == (
            request.provider_capabilities_hash
        )
        assert pinned.verify_account_discovery_receipt_v2(page) is True

        provider._account_discovery_capabilities_v2 = (  # noqa: SLF001
            provider.account_discovery_capabilities_v2().model_copy(
                update={"max_cost_micros_per_execution": 99_999_999}
            )
        )
        assert registry.live_search(DASHSCOPE_WEB_SEARCH_PROVIDER_ID).capabilities() == (
            provider.capabilities()
        )
        with pytest.raises(
            ProviderRegistryError,
            match="capabilities changed after registry admission",
        ):
            registry.live_account_discovery_v2(DASHSCOPE_WEB_SEARCH_PROVIDER_ID)


def test_v1_account_discovery_contract_and_route_keep_their_original_semantics() -> None:
    old_query = LiveBuyerEvidenceSearchQueryV1(
        query_id="query-v1-regression",
        source_ids=("dashscope-authorized-web-search",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-v1",
        product_terms=("粉末冶金齿轮",),
        application_terms=("电动工具传动",),
        target_account_type_hypothesis="电动工具 OEM",
        published_after=NOW - timedelta(days=30),
        published_before=NOW + timedelta(days=1),
        page_size=10,
    )
    with _provider(lambda _request: _response([])) as provider:
        old_request = LiveAccountDiscoveryExecutionRequestV1(
            search_attempt_ref="search-attempt:v1-regression",
            provider_binding_ref="search-provider-binding:v1-regression",
            request_nonce=canonical_sha256({"attempt": "v1-regression"}),
            provider_capabilities_hash=canonical_sha256(provider.capabilities()),
            query_hash=canonical_sha256(old_query),
            query=old_query,
        )
        old_page = provider.discover_accounts(old_request)

    assert old_request.contract_version == "live-account-discovery-execution-v1"
    assert old_page.contract_version == "live-account-discovery-contract-v1"
    assert old_page.query_hash == canonical_sha256(old_query)
