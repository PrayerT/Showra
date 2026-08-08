from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from providers.contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderKind,
    canonical_sha256,
)
from providers.dashscope_web_search import (
    DASHSCOPE_WEB_SEARCH_PROVIDER_ID,
    DASHSCOPE_WEB_SEARCH_SOURCE_ID,
    DASHSCOPE_WEB_SEARCH_URL,
    DashScopeWebSearchProvider,
)
from providers.errors import LiveProviderError, LiveProviderErrorCategory
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveSearchExecutionRequestV1,
    LiveSearchProviderV1,
    LiveSourceAccessMethod,
)

NOW = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
API_KEY = "test-dashscope-key-must-never-be-logged"
HMAC_KEY = b"separate-source-reference-key-32b!"
RECEIPT_HMAC_KEY = b"separate-response-receipt-key-32bytes!"
VALID_CN_USCC = "91310000677833266F"


def _query(*, page_size: int = 10, query_id: str = "query-1") -> LiveBuyerEvidenceSearchQueryV1:
    return LiveBuyerEvidenceSearchQueryV1(
        query_id=query_id,
        source_ids=(DASHSCOPE_WEB_SEARCH_SOURCE_ID,),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-1",
        product_terms=("粉末冶金齿轮",),
        application_terms=("电动工具传动",),
        target_account_type_hypothesis="电动工具 OEM",
        published_after=NOW - timedelta(days=30),
        published_before=NOW + timedelta(days=1),
        page_size=page_size,
    )


def _result(ordinal: int = 1, **updates: object) -> dict[str, object]:
    result: dict[str, object] = {
        "title": f"江苏示例工具制造有限公司齿轮询价公告 {ordinal}",
        "url": f"https://procurement.example.com/notices/{ordinal}",
        "snippet": "采购粉末冶金齿轮，要求提供技术参数",
        "published_time": f"2026-08-0{ordinal + 1}T08:00:00+08:00",
        "company_name": "江苏示例工具制造有限公司",
    }
    result.update(updates)
    return result


def _payload(results: list[object], *, synthesis: str = "ignored") -> dict[str, object]:
    return {
        "output": {
            "text": synthesis,
            "choices": [{"message": {"content": synthesis}}],
            "search_info": {"search_results": results},
        },
        "usage": {"models": [{"search_count": 1}]},
    }


def _response(results: list[object]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json; charset=utf-8"},
        content=json.dumps(_payload(results), ensure_ascii=False).encode(),
    )


def _provider(
    handler,
    **overrides: object,
) -> DashScopeWebSearchProvider:
    values: dict[str, object] = {
        "api_key": API_KEY,
        "source_ref_hmac_key": HMAC_KEY,
        "response_receipt_hmac_key": RECEIPT_HMAC_KEY,
        "response_receipt_key_id": "dashscope-response-receipt-key",
        "response_receipt_key_version": "v1",
        "terms_content_hash": TERMS_HASH,
        "regions": ("CN",),
        "transport": httpx.MockTransport(handler),
        "now": lambda: NOW,
    }
    values.update(overrides)
    return DashScopeWebSearchProvider(**values)


def _execution_request(
    provider: DashScopeWebSearchProvider,
    query: LiveBuyerEvidenceSearchQueryV1 | None = None,
) -> LiveSearchExecutionRequestV1:
    resolved_query = query or _query()
    attempt_ref = f"search-attempt:{resolved_query.query_id}"
    return LiveSearchExecutionRequestV1(
        search_attempt_ref=attempt_ref,
        provider_binding_ref="search-provider-binding-1",
        request_nonce=canonical_sha256({"search_attempt_ref": attempt_ref}),
        provider_capabilities_hash=canonical_sha256(provider.capabilities()),
        query_hash=canonical_sha256(resolved_query),
        query=resolved_query,
    )


def _unvalidated_execution_request(
    provider: DashScopeWebSearchProvider,
    query: object,
) -> LiveSearchExecutionRequestV1:
    """Exercise the provider boundary after Pydantic escape hatches were used."""

    return LiveSearchExecutionRequestV1.model_construct(
        search_attempt_ref="search-attempt:unvalidated",
        provider_binding_ref="search-provider-binding-1",
        request_nonce=canonical_sha256({"search_attempt_ref": "unvalidated"}),
        provider_capabilities_hash=canonical_sha256(provider.capabilities()),
        query_hash=canonical_sha256(query),
        query=query,
    )


def test_provider_is_live_read_only_authorized_and_ignores_model_synthesis(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(
                _payload(
                    [
                        _result(
                            snippet=(
                                "联系人 张三，手机 13800138000，邮箱 buyer@example.com，"
                                "采购粉末冶金齿轮"
                            ),
                            contact_name="张三",
                            phone="13800138000",
                            email="buyer@example.com",
                        )
                    ],
                    synthesis=(
                        "模型声称另一家公司采购，联系人 synth@example.com，电话 13900139000"
                    ),
                ),
                ensure_ascii=False,
            ).encode(),
        )

    caplog.set_level("DEBUG")
    with _provider(handler) as provider:
        capabilities = provider.capabilities()
        assert isinstance(provider, LiveSearchProviderV1)
        assert provider._client._trust_env is False
        page = provider.search(_execution_request(provider))

    assert len(seen) == 1
    assert str(seen[0].url) == DASHSCOPE_WEB_SEARCH_URL
    assert seen[0].headers["authorization"] == f"Bearer {API_KEY}"
    assert seen[0].headers["accept-encoding"] == "identity"
    body = json.loads(seen[0].content)
    assert body["parameters"]["enable_search"] is True
    assert body["parameters"]["search_options"] == {
        "forced_search": True,
        "enable_source": True,
        "search_strategy": "turbo",
    }
    assert capabilities.descriptor.provider_id == DASHSCOPE_WEB_SEARCH_PROVIDER_ID
    assert capabilities.descriptor.provider_kind is ProviderKind.SEARCH
    assert capabilities.descriptor.supported_modes == (ExecutionMode.LIVE,)
    assert capabilities.descriptor.customer_side_effects is False
    assert capabilities.customer_write_operations is False
    assert capabilities.supports_fetch is False
    assert capabilities.source_policies[0].access_method is (
        LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API
    )

    assert len(page.observations) == 1
    observation = page.observations[0]
    serialized = page.model_dump_json()
    assert observation.buyer_signal_type_hint is LiveBuyerSignalType.PUBLIC_RFQ
    assert observation.legal_name_hint == "江苏示例工具制造有限公司"
    assert observation.source_refs[0].authorization_basis is (
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL
    )
    assert observation.source_refs[0].search_metadata_hash.startswith("sha256:")
    assert "张三" not in serialized
    assert "13800138000" not in serialized
    assert "buyer@example.com" not in serialized
    assert "synth@example.com" not in serialized
    assert "13900139000" not in serialized
    assert API_KEY not in caplog.text


def test_missing_unreliable_or_out_of_window_publication_time_is_never_invented() -> None:
    results = [
        _result(1, published_time=None),
        _result(2, published_time="unknown"),
        _result(3, published_time="2025-01-01T00:00:00Z"),
        _result(4, published_time="2026-08-06T10:00:00Z"),
    ]
    with _provider(lambda _request: _response(results)) as provider:
        page = provider.search(_execution_request(provider))

    assert page.observations == ()
    assert page.raw_hit_count == 4
    assert page.accepted_hit_count == 0
    assert page.rejected_hit_count == 4
    assert {item.reason_code: item.count for item in page.rejection_reason_counts} == {
        "PUBLISHED_AT_AFTER_CAPTURE": 1,
        "PUBLISHED_AT_MISSING_OR_INVALID": 2,
        "PUBLISHED_AT_OUTSIDE_QUERY_WINDOW": 1,
    }


def test_naive_or_conflicting_publication_and_deadline_times_fail_closed() -> None:
    results = [
        _result(1, published_time="2026-08-02 08:00:00"),
        _result(2, deadline="2026-08-20 08:00:00"),
        _result(
            3,
            deadline="2026-08-20T08:00:00+08:00",
            closing_time="2026-08-21T08:00:00+08:00",
        ),
        _result(4, published_at="2026-08-01T08:00:00+08:00"),
        _result(5, expires_at="2026-08-01T08:00:00+08:00"),
        _result(
            6,
            published_time="2026-08-05T08:00:00+08:00",
            published_at="2026-08-05T00:00:00Z",
            expires_at="2026-08-20T00:00:00Z",
        ),
    ]
    with _provider(lambda _request: _response(results)) as provider:
        page = provider.search(_execution_request(provider))

    assert page.accepted_hit_count == 1
    assert {item.reason_code: item.count for item in page.rejection_reason_counts} == {
        "EXPIRES_AT_CONFLICT": 1,
        "EXPIRES_AT_MISSING_OR_INVALID": 1,
        "EXPIRES_AT_NOT_AFTER_PUBLISHED": 1,
        "PUBLISHED_AT_CONFLICT": 1,
        "PUBLISHED_AT_MISSING_OR_INVALID": 1,
    }


def test_unsafe_source_urls_are_dropped_without_fetching_them() -> None:
    results = [
        _result(1, url="https://127.0.0.1/admin"),
        _result(2, url="https://169.254.169.254/latest/meta-data"),
        _result(3, url="https://buyer.internal/notices/3"),
        _result(4, url="http://procurement.example.com/notices/4"),
        _result(5, url="https://user:pass@procurement.example.com/notices/5"),
        _result(6, url="https://procurement.example.com/notices/6#contact"),
        _result(7, url="https://procurement.example.com/notices/7?email=a@example.com"),
        _result(
            8,
            url="https://procurement.example.com/notices/8",
            published_time="2026-08-05T08:00:00+08:00",
        ),
    ]
    with _provider(lambda _request: _response(results)) as provider:
        page = provider.search(_execution_request(provider))

    assert [item.notice_identifier for item in page.observations] == [
        page.observations[0].notice_identifier
    ]
    assert page.observations[0].source_refs[0].source_uri == ("https://procurement.example.com/")
    assert "/notices/8" not in page.model_dump_json()
    assert page.raw_hit_count == 8
    assert page.accepted_hit_count == 1
    assert page.rejected_hit_count == 7
    assert page.rejection_reason_counts[0].reason_code == "SOURCE_URL_UNSAFE_OR_INVALID"
    assert page.rejection_reason_counts[0].count == 7


@pytest.mark.parametrize(
    "encoded_contact",
    (
        "buyer%40example.com",
        "buyer%2540example.com",
        "buyer%252540example.com",
        "%252B1%2520%2528202%2529%2520555-0123",
        "%25E5%25BE%25AE%25E4%25BF%25A1%25E5%258F%25B7%2520wx_buyer1",
    ),
)
def test_single_and_multiply_encoded_personal_data_in_urls_is_rejected(
    encoded_contact: str,
) -> None:
    raw_url = f"https://procurement.example.com/notices/{encoded_contact}"
    with _provider(lambda _request: _response([_result(1, url=raw_url)])) as provider:
        page = provider.search(_execution_request(provider))

    assert page.observations == ()
    assert page.rejection_reason_counts[0].reason_code == "SOURCE_URL_UNSAFE_OR_INVALID"


def test_provider_is_explicitly_single_page_and_records_truncation() -> None:
    with _provider(lambda _request: _response([_result(1), _result(2)])) as provider:
        page = provider.search(_execution_request(provider, _query(page_size=1)))

    assert len(page.observations) == 1
    assert page.next_cursor is None
    assert page.raw_hit_count == 2
    assert page.accepted_hit_count == 1
    assert page.rejected_hit_count == 1
    assert page.rejection_reason_counts[0].reason_code == "PAGE_SIZE_TRUNCATED"
    assert page.rejection_reason_counts[0].count == 1


@pytest.mark.parametrize(
    "cursor",
    ("not-a-cursor", "provider-cursor-1"),
)
def test_any_cursor_fails_before_network_because_dashscope_has_no_stable_cursor(
    cursor: str,
) -> None:
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response([_result(1)])

    with _provider(handler) as provider:
        query = _query().model_copy(update={"cursor": cursor})
        with pytest.raises(LiveProviderError) as caught:
            provider.search(_execution_request(provider, query))

    assert caught.value.code == "DASHSCOPE_CURSOR_UNSUPPORTED"
    assert requests == 0


def test_direct_contact_data_in_query_fails_before_network() -> None:
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response([])

    unsafe = _query().model_copy(
        update={"target_account_type_hypothesis": "OEM 联系电话 010-12345678"}
    )
    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.search(_unvalidated_execution_request(provider, unsafe))

    assert caught.value.code == "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN"
    assert requests == 0


def test_opaque_hash_digits_are_not_scanned_as_human_contact_text() -> None:
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response([])

    with _provider(handler) as provider:
        request = _execution_request(provider).model_copy(
            update={"request_nonce": f"sha256:{'13800138000'.ljust(64, 'a')}"}
        )
        page = provider.search(request)

    assert page.accepted_hit_count == 0
    assert requests == 1


@pytest.mark.parametrize(
    ("field", "personal_data"),
    (
        ("query_id", "buyer%2540example.com"),
        ("product_snapshot_ref", "asset-13800138000"),
        ("target_account_type_hypothesis", "OEM 固定电话 010-12345678"),
        ("target_account_type_hypothesis", "OEM +1 (202) 555-0123"),
        ("target_account_type_hypothesis", "OEM 身份证 11010519491231002X"),
        ("target_account_type_hypothesis", "OEM 微信号 wx_buyer1"),
        ("target_account_type_hypothesis", "OEM QQ 12345678"),
        ("target_account_type_hypothesis", "OEM 联系人 张三"),
    ),
)
def test_all_query_text_and_identifier_fields_share_the_same_personal_data_gate(
    field: str,
    personal_data: str,
) -> None:
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response([])

    query = _query().model_copy(update={field: personal_data})
    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.search(_unvalidated_execution_request(provider, query))

    assert caught.value.code == "LIVE_SEARCH_QUERY_PERSONAL_DATA_FORBIDDEN"
    assert requests == 0


@pytest.mark.parametrize(
    "query",
    (
        _query().model_copy(update={"page_size": "10"}),
        _query().model_copy(update={"source_ids": ()}),
        _query().model_copy(update={"published_after": NOW + timedelta(days=2)}),
        LiveBuyerEvidenceSearchQueryV1.model_construct(query_id="constructed-without-fields"),
    ),
)
def test_construct_and_copy_validation_bypasses_fail_before_network(query: object) -> None:
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return _response([])

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.search(_unvalidated_execution_request(provider, query))

    assert caught.value.code == "LIVE_SEARCH_EXECUTION_REQUEST_INVALID"
    assert requests == 0


@pytest.mark.parametrize(
    "api_key",
    (
        "contains internal-space",
        "contains\ttab",
        "contains\nnewline",
        "contains\u00a0nonbreaking-space",
        "contains\u200bformat-control",
        "contains\x00nul",
    ),
)
def test_api_key_rejects_all_whitespace_and_control_characters(api_key: str) -> None:
    with pytest.raises(ValueError, match="whitespace-free"):
        _provider(lambda _request: _response([]), api_key=api_key)


def test_provider_response_hash_excludes_synthesis_and_personal_contact_fields() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        result = _result(1, email=f"person-{calls}@example.com", contact_name=f"Person {calls}")
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(
                _payload([result], synthesis=f"different-model-prose-{calls}"),
                ensure_ascii=False,
            ).encode(),
        )

    with _provider(handler) as provider:
        first = provider.search(_execution_request(provider))
        second = provider.search(_execution_request(provider, _query(query_id="query-2")))

    assert first.provider_response_hash == second.provider_response_hash
    assert first.provider_response_hash.startswith("sha256:")


@pytest.mark.parametrize(
    ("raw_personal_data", "decoded_secret"),
    (
        ("buyer@example.com", "buyer@example.com"),
        ("buyer%2540example.com", "buyer@example.com"),
        ("buyer @ example . com", "buyer @ example . com"),
        ("buyer [at] example [dot] com", "buyer [at] example [dot] com"),
        ("buyer<span>@</span>example.com", "buyer@example.com"),
        ("buyer@\u200bexample.com", "buyer@example.com"),
        ("13800138000", "13800138000"),
        ("0086 13800138000", "0086 13800138000"),
        ("010-12345678", "010-12345678"),
        ("+44 20 7946 0958", "+44 20 7946 0958"),
        ("0044 20 7946 0958", "0044 20 7946 0958"),
        ("(202) 555-0123", "(202) 555-0123"),
        ("11010519491231002X", "11010519491231002X"),
        ("微信号 wx_buyer1", "wx_buyer1"),
        ("QQ 12345678", "12345678"),
        ("联系人 张三", "张三"),
        ("项目负责人：李四；监督人：王五", "李四"),
        ("法定代表人：赵六", "赵六"),
        ("contact person: Alice Smith", "Alice Smith"),
    ),
)
def test_adversarial_personal_data_corpus_never_enters_dto_or_hash_projection(
    raw_personal_data: str,
    decoded_secret: str,
) -> None:
    result = _result(
        1,
        snippet=f"采购粉末冶金齿轮；{raw_personal_data}",
        arbitrary_upstream_field=raw_personal_data,
    )
    with _provider(lambda _request: _response([result])) as provider:
        projection = provider._redacted_projection(result, query=_query(), ordinal=0)
        page = provider.search(_execution_request(provider))

    serialized_projection = json.dumps(projection, ensure_ascii=False, default=str)
    serialized_page = page.model_dump_json()
    for forbidden in (raw_personal_data, decoded_secret):
        assert forbidden not in serialized_projection
        assert forbidden not in serialized_page


def test_hash_projection_is_invariant_to_the_value_of_removed_personal_data() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        contact = "联系人 张三；buyer@example.com" if calls == 1 else "联系人 李四；other@test.cn"
        return _response([_result(1, snippet=f"采购粉末冶金齿轮；{contact}")])

    with _provider(handler) as provider:
        first = provider.search(_execution_request(provider))
        second = provider.search(_execution_request(provider, _query(query_id="query-2")))

    assert first.provider_response_hash == second.provider_response_hash
    assert first.observations[0].source_refs[0].search_metadata_hash == (
        second.observations[0].source_refs[0].search_metadata_hash
    )


def test_only_checksum_valid_cn_uscc_is_exposed_and_company_id_is_never_a_source() -> None:
    results = [
        _result(1, unified_social_credit_code=VALID_CN_USCC),
        _result(2, registration_identifier=f"{VALID_CN_USCC[:-1]}X"),
        _result(3, company_id=VALID_CN_USCC),
        _result(4, registration_identifier="11010519491231002X"),
    ]
    with _provider(lambda _request: _response(results)) as provider:
        page = provider.search(_execution_request(provider))

    assert [item.registration_identifier_hint for item in page.observations] == [
        VALID_CN_USCC,
        None,
        None,
        None,
    ]
    assert "11010519491231002X" not in page.model_dump_json()


def test_non_cn_jurisdiction_never_guesses_a_registration_identifier() -> None:
    query = _query().model_copy(update={"geographic_regions": ("US-CA",)})
    with _provider(
        lambda _request: _response([_result(1, registration_identifier=VALID_CN_USCC)]),
        regions=("US",),
    ) as provider:
        page = provider.search(_execution_request(provider, query))

    assert page.observations[0].registration_identifier_hint is None


def test_fetch_verifies_hmac_then_fails_closed_as_not_fetchable() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _response([_result(1)])

    with _provider(handler) as provider:
        source = provider.search(_execution_request(provider)).observations[0].source_refs[0]
        with pytest.raises(LiveProviderError) as not_fetchable:
            provider.fetch(source)

        forged_ref = f"{source.source_ref[:-1]}{'A' if source.source_ref[-1] != 'A' else 'B'}"
        with pytest.raises(LiveProviderError) as forged:
            provider.fetch(source.model_copy(update={"source_ref": forged_ref}))
        with pytest.raises(LiveProviderError) as changed_url:
            provider.fetch(
                source.model_copy(update={"source_uri": "https://procurement.example.com/other"})
            )

    assert not_fetchable.value.code == "LIVE_SOURCE_NOT_FETCHABLE"
    assert not_fetchable.value.category is LiveProviderErrorCategory.NOT_FETCHABLE
    assert not_fetchable.value.retryable is False
    assert forged.value.code == "LIVE_SOURCE_REF_INVALID"
    assert changed_url.value.code == "LIVE_SOURCE_REF_INVALID"
    assert calls == 1


@pytest.mark.parametrize(
    ("status", "expected_code", "retryable", "category"),
    (
        (302, "DASHSCOPE_REDIRECT_FORBIDDEN", False, LiveProviderErrorCategory.SAFETY),
        (
            401,
            "DASHSCOPE_AUTHENTICATION_FAILED",
            False,
            LiveProviderErrorCategory.AUTHENTICATION,
        ),
        (
            403,
            "DASHSCOPE_AUTHENTICATION_FAILED",
            False,
            LiveProviderErrorCategory.AUTHENTICATION,
        ),
        (429, "DASHSCOPE_RATE_LIMITED", True, LiveProviderErrorCategory.RATE_LIMIT),
        (
            400,
            "DASHSCOPE_UPSTREAM_REJECTED",
            False,
            LiveProviderErrorCategory.UPSTREAM_PERMANENT,
        ),
        (
            500,
            "DASHSCOPE_UPSTREAM_TRANSIENT",
            True,
            LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
        ),
    ),
)
def test_http_failures_are_classified_without_retrying(
    status: int,
    expected_code: str,
    retryable: bool,
    category: LiveProviderErrorCategory,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, headers={"location": "https://redirect.example.com/"})

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.search(_execution_request(provider))

    assert caught.value.code == expected_code
    assert caught.value.retryable is retryable
    assert caught.value.category is category
    assert calls == 1


def test_timeout_is_retryable_but_adapter_makes_exactly_one_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("upstream stalled", request=request)

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as caught:
        provider.search(_execution_request(provider))

    assert caught.value.code == "DASHSCOPE_TIMEOUT"
    assert caught.value.retryable is True
    assert calls == 1


@pytest.mark.parametrize(
    ("response", "expected_code"),
    (
        (httpx.Response(200, text="not-json"), "DASHSCOPE_RESPONSE_CONTENT_TYPE_INVALID"),
        (
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b"not-json",
            ),
            "DASHSCOPE_RESPONSE_JSON_INVALID",
        ),
        (
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"output": {"text": "model prose only"}}).encode(),
            ),
            "DASHSCOPE_RESPONSE_SCHEMA_INVALID",
        ),
    ),
)
def test_response_content_type_json_and_schema_are_fail_closed(
    response: httpx.Response,
    expected_code: str,
) -> None:
    with (
        _provider(lambda _request: response) as provider,
        pytest.raises(LiveProviderError) as caught,
    ):
        provider.search(_execution_request(provider))

    assert caught.value.code == expected_code


@pytest.mark.parametrize(
    ("headers", "expected_code"),
    (
        (
            {"content-type": "application/json", "set-cookie": "sid=secret"},
            "DASHSCOPE_RESPONSE_COOKIE_BLOCKED",
        ),
        (
            {"content-type": "application/json", "content-encoding": "gzip"},
            "DASHSCOPE_RESPONSE_CONTENT_ENCODING_BLOCKED",
        ),
        (
            {"content-type": "application/json", "content-encoding": "identity, br"},
            "DASHSCOPE_RESPONSE_CONTENT_ENCODING_BLOCKED",
        ),
    ),
)
def test_cookie_state_and_encoded_responses_are_rejected_and_cleared(
    headers: dict[str, str],
    expected_code: str,
) -> None:
    seen_cookie_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookie_headers.append(request.headers.get("cookie"))
        return httpx.Response(
            200,
            headers=headers,
            stream=httpx.ByteStream(json.dumps(_payload([])).encode()),
        )

    with _provider(handler) as provider:
        provider._client.cookies.set("preexisting", "must-not-be-sent")
        with pytest.raises(LiveProviderError) as caught:
            provider.search(_execution_request(provider))
        assert len(provider._client.cookies) == 0

    assert caught.value.code == expected_code
    assert seen_cookie_headers == [None]


def test_request_and_response_byte_limits_fail_before_unbounded_processing() -> None:
    request_calls = 0

    def request_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_calls
        request_calls += 1
        return _response([])

    oversized_query = _query().model_copy(update={"product_terms": ("齿" * 1_500,)})
    with (
        _provider(request_handler, max_request_bytes=1_024) as provider,
        pytest.raises(LiveProviderError) as request_error,
    ):
        provider.search(_execution_request(provider, oversized_query))
    assert request_error.value.code == "DASHSCOPE_REQUEST_TOO_LARGE"
    assert request_calls == 0

    huge_response = httpx.Response(
        200,
        headers={"content-type": "application/json"},
        content=json.dumps(_payload([], synthesis="x" * 2_000)).encode(),
    )
    with (
        _provider(
            lambda _request: huge_response,
            max_response_bytes=1_024,
        ) as provider,
        pytest.raises(LiveProviderError) as response_error,
    ):
        provider.search(_execution_request(provider))
    assert response_error.value.code == "DASHSCOPE_RESPONSE_TOO_LARGE"


def test_local_rate_limit_does_not_sleep_or_issue_an_extra_request() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _response([])

    with _provider(
        handler,
        max_requests_per_minute=1,
        monotonic=lambda: 10.0,
    ) as provider:
        provider.search(_execution_request(provider))
        with pytest.raises(LiveProviderError) as caught:
            provider.search(_execution_request(provider, _query(query_id="query-2")))

    assert caught.value.code == "DASHSCOPE_LOCAL_RATE_LIMIT"
    assert caught.value.retryable is True
    assert calls == 1
