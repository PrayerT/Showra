from __future__ import annotations

import json
from datetime import UTC, date, datetime

import httpx
import pytest
from pydantic import ValidationError

from providers.contracts import canonical_sha256
from providers.errors import LiveProviderError
from providers.official_disclosure_lookup import (
    OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH,
    OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY,
    OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
    OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH,
    OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH,
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureDiscoveryResultV1,
    OfficialDisclosureDocumentKind,
    OfficialDisclosureLookup,
    OfficialDisclosureLookupReceiptV1,
    OfficialDisclosureLookupRequestV1,
    OfficialDisclosureLookupResultV1,
    OfficialDisclosureTargetDiscoveryRequestV1,
    OfficialDisclosureTargetDiscoveryResultV1,
    exact_source_locator_hash,
)

NOW = datetime(2026, 8, 10, 10, 0, tzinfo=UTC)
RECEIPT_KEY = b"official-disclosure-lookup-test-key"
LEGAL_NAME = "湖南美湖智造股份有限公司"


def _announcement(
    *,
    announcement_id: str,
    title: str,
    published_ms: int,
    path_date: str | None = None,
) -> dict[str, object]:
    published = datetime.fromtimestamp(published_ms / 1000, tz=UTC)
    return {
        "secCode": "603319",
        "secName": "美湖股份",
        "orgId": "9900028874",
        "announcementId": announcement_id,
        "shortTitle": title,
        "announcementTime": published_ms,
        "adjunctUrl": (
            f"finalpage/{path_date or published.strftime('%Y-%m-%d')}/{announcement_id}.PDF"
        ),
        "adjunctType": "PDF",
        "ignoredUpstreamField": "not persisted",
    }


def _json_response(
    announcements: list[dict[str, object]],
    *,
    status_code: int = 200,
    content_type: str = "application/json;charset=UTF-8",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    merged = {"content-type": content_type}
    merged.update(headers or {})
    return httpx.Response(
        status_code,
        headers=merged,
        content=json.dumps(
            {
                "totalRecordNum": len(announcements),
                "announcements": announcements,
            },
            ensure_ascii=False,
        ).encode(),
    )


def _provider(handler, **overrides: object) -> OfficialDisclosureLookup:
    values: dict[str, object] = {
        "receipt_hmac_key": RECEIPT_KEY,
        "receipt_key_id": "official-disclosure-test-key",
        "receipt_key_version": "v1",
        "transport": httpx.MockTransport(handler),
        "now": lambda: NOW,
    }
    values.update(overrides)
    return OfficialDisclosureLookup(**values)


def test_legal_name_lookup_returns_exact_full_reports_with_signed_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        searchkey = request.url.params["searchkey"]
        if "半年度报告" in searchkey:
            return _json_response(
                [
                    _announcement(
                        announcement_id="1224602866",
                        title="<em>2025年</em><em>半年度报告</em>摘要",
                        published_ms=1756396800000,
                        path_date="2025-08-29",
                    ),
                    _announcement(
                        announcement_id="1224602867",
                        title="<em>2025年</em><em>半年度报告</em>",
                        published_ms=1756396800000,
                        path_date="2025-08-29",
                    ),
                ],
                headers={"set-cookie": "JSESSIONID=discarded; Path=/new; HttpOnly"},
            )
        return _json_response(
            [
                _announcement(
                    announcement_id="1225133066",
                    title="<em>2025年</em><em>年度报告</em>摘要",
                    published_ms=1776700800000,
                    path_date="2026-04-21",
                ),
                _announcement(
                    announcement_id="1225133054",
                    title="<em>2025年</em><em>年度报告</em>",
                    published_ms=1776700800000,
                    path_date="2026-04-21",
                ),
            ]
        )

    with _provider(handler) as provider:
        assert provider._client._trust_env is False
        result = provider.lookup(OfficialDisclosureLookupRequestV1(legal_name=LEGAL_NAME))
        assert provider.verify_receipt(result.receipt) is True
        assert tuple(provider._client.cookies) == ()

    assert len(seen_requests) == 2
    assert all(request.method == "GET" for request in seen_requests)
    assert all(request.url.host == "www.cninfo.com.cn" for request in seen_requests)
    assert all(request.url.path == "/new/fulltextSearch/full" for request in seen_requests)
    assert all(request.url.params["isfulltext"] == "false" for request in seen_requests)
    assert all("authorization" not in request.headers for request in seen_requests)
    assert all("cookie" not in request.headers for request in seen_requests)
    assert all(
        "湖南美湖智造股份有限公司" in request.url.params["searchkey"] for request in seen_requests
    )

    assert [target.document_kind for target in result.targets] == [
        OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,
        OfficialDisclosureDocumentKind.ANNUAL_REPORT,
    ]
    assert [target.official_pdf_url for target in result.targets] == [
        "https://static.cninfo.com.cn/finalpage/2025-08-29/1224602867.PDF",
        "https://static.cninfo.com.cn/finalpage/2026-04-21/1225133054.PDF",
    ]
    assert all(target.legal_name == LEGAL_NAME for target in result.targets)
    assert all(target.simulation is False for target in result.targets)
    assert all(target.customer_side_effect_count == 0 for target in result.targets)
    assert all(
        target.lookup_prompt_hash == OFFICIAL_DISCLOSURE_LOOKUP_PROMPT_HASH
        for target in result.targets
    )
    assert all(
        target.lookup_receipt_payload_hash == result.lookup_receipt_payload_hash
        for target in result.targets
    )
    assert all(
        target.source_locator_hash == exact_source_locator_hash(target.official_pdf_url)
        for target in result.targets
    )
    assert result.receipt.reporting_year == 2025
    assert result.receipt.request_count == 2
    assert result.receipt.target_count == 2
    assert result.receipt.cookies_persisted is False
    assert result.receipt.customer_side_effect_count == 0


def test_lookup_accepts_company_prefixed_title_and_rejects_summary() -> None:
    # Real CNInfo `shortTitle` values carry a company-name prefix (for example
    # "贵州茅台2025年半年度报告"), so the lookup lane must accept the canonical
    # kind title as a substring rather than an exact whole-string match, while
    # still excluding summary titles that end in "摘要".
    request = OfficialDisclosureLookupRequestV1(
        legal_name="贵州茅台酒股份有限公司",
        reporting_year=2025,
        document_kinds=(OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,),
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return _json_response(
            [
                _announcement(
                    announcement_id="1224602866",
                    title="<em>贵州茅台</em><em>2025年</em><em>半年度报告</em>摘要",
                    published_ms=1756396800000,
                    path_date="2025-08-29",
                ),
                _announcement(
                    announcement_id="1224602867",
                    title="<em>贵州茅台</em><em>2025年</em><em>半年度报告</em>",
                    published_ms=1756396800000,
                    path_date="2025-08-29",
                ),
            ],
        )

    with _provider(handler) as provider:
        result = provider.lookup(request)

    assert result.receipt.target_count == 1
    assert [target.title for target in result.targets] == ["贵州茅台2025年半年度报告"]
    assert [target.document_kind for target in result.targets] == [
        OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,
    ]


@pytest.mark.parametrize(
    "legal_name",
    (
        "https://example.com/企业有限公司",
        "联系人：张三有限公司",
        "someone@example.com有限公司",
        "不是法人名称",
        "湖南美湖智造股份有限公司\nsecret",
    ),
)
def test_lookup_rejects_non_corporate_personal_or_url_input(legal_name: str) -> None:
    with pytest.raises(ValidationError):
        OfficialDisclosureLookupRequestV1(legal_name=legal_name)


def test_lookup_blocks_redirect_login_and_oversized_response() -> None:
    request = OfficialDisclosureLookupRequestV1(
        legal_name=LEGAL_NAME,
        document_kinds=(OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,),
    )
    cases = (
        (
            lambda _request: httpx.Response(
                302,
                headers={"location": "https://evil.example.com/"},
            ),
            {},
            "OFFICIAL_DISCLOSURE_LOOKUP_REDIRECT_BLOCKED",
        ),
        (
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"<html>captcha login</html>",
            ),
            {},
            "OFFICIAL_DISCLOSURE_LOOKUP_LOGIN_OR_CAPTCHA_BLOCKED",
        ),
        (
            lambda _request: _json_response(
                [],
                headers={"content-length": "1025"},
            ),
            {"max_response_bytes": 1024},
            "OFFICIAL_DISCLOSURE_LOOKUP_RESPONSE_TOO_LARGE",
        ),
    )
    for handler, overrides, expected_code in cases:
        with (
            _provider(handler, **overrides) as provider,
            pytest.raises(LiveProviderError) as raised,
        ):
            provider.lookup(request)
        assert raised.value.code == expected_code


def test_lookup_rejects_noncanonical_pdf_target() -> None:
    item = _announcement(
        announcement_id="1224602867",
        title="2025年半年度报告",
        published_ms=1756396800000,
    )
    item["adjunctUrl"] = "../private/1224602867.PDF"
    with (
        _provider(lambda _request: _json_response([item])) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.lookup(
            OfficialDisclosureLookupRequestV1(
                legal_name=LEGAL_NAME,
                document_kinds=(OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,),
            )
        )
    assert raised.value.code == "OFFICIAL_DISCLOSURE_PDF_PATH_INVALID"


def test_receipt_tampering_and_cross_key_verification_fail() -> None:
    with _provider(
        lambda _request: _json_response(
            [
                _announcement(
                    announcement_id="1224602867",
                    title="2025年半年度报告",
                    published_ms=1756396800000,
                )
            ]
        )
    ) as provider:
        result = provider.lookup(
            OfficialDisclosureLookupRequestV1(
                legal_name=LEGAL_NAME,
                document_kinds=(OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,),
            )
        )
        assert provider.verify_receipt(result.receipt) is True

        payload = result.receipt.model_dump(mode="python")
        payload["lookup_receipt_hmac"] = f"hmac-sha256:{'0' * 64}"
        tampered = OfficialDisclosureLookupReceiptV1.model_validate(payload)
        assert provider.verify_receipt(tampered) is False

    with _provider(
        lambda _request: _json_response([]),
        receipt_hmac_key=b"different-official-disclosure-key",
    ) as other_provider:
        assert other_provider.verify_receipt(result.receipt) is False


def test_result_hash_and_target_locator_hash_cannot_be_tampered() -> None:
    with _provider(
        lambda _request: _json_response(
            [
                _announcement(
                    announcement_id="1224602867",
                    title="2025年半年度报告",
                    published_ms=1756396800000,
                )
            ]
        )
    ) as provider:
        result = provider.lookup(
            OfficialDisclosureLookupRequestV1(
                legal_name=LEGAL_NAME,
                document_kinds=(OfficialDisclosureDocumentKind.HALF_YEAR_REPORT,),
            )
        )

    bad_result = result.model_dump(mode="python")
    bad_result["result_hash"] = f"sha256:{'0' * 64}"
    with pytest.raises(ValidationError, match="result hash"):
        OfficialDisclosureLookupResultV1.model_validate(bad_result)

    bad_target = result.targets[0].model_dump(mode="python")
    bad_target["source_locator_hash"] = f"sha256:{'1' * 64}"
    with pytest.raises(ValidationError, match="source_locator_hash"):
        type(result.targets[0]).model_validate(bad_target)

    result_without_hash = result.model_dump(mode="json")
    result_without_hash.pop("result_hash")
    assert result.result_hash == canonical_sha256(result_without_hash)


def test_agent_keyword_discovery_finds_unverified_official_targets_without_legal_name() -> None:
    seen_requests: list[httpx.Request] = []
    summary = _announcement(
        announcement_id="1225133066",
        title="向不特定对象发行可转换公司债券募集说明书摘要",
        published_ms=1776700800000,
        path_date="2026-04-21",
    )
    meihu = _announcement(
        announcement_id="1225133054",
        title="2025年年度报告",
        published_ms=1776700800000,
        path_date="2026-04-21",
    )
    unrelated = _announcement(
        announcement_id="1225017484",
        title="2025年年度报告",
        published_ms=1773936000000,
        path_date="2026-03-20",
    )
    unrelated.update(
        {
            "secCode": "002536",
            "secName": "飞龙股份",
            "orgId": "9900012345",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _json_response(
            [summary, meihu, unrelated],
            headers={"set-cookie": "JSESSIONID=discarded; Path=/new; HttpOnly"},
        )

    discovery_request = OfficialDisclosureDiscoveryRequestV1(
        query_terms=("公司采购的主要原材料", "内外转子", "机油泵"),
        date_from=date(2024, 1, 1),
        date_to=date(2026, 8, 10),
        max_results=10,
    )
    with _provider(handler) as provider:
        result = provider.discover(discovery_request)
        assert provider.verify_discovery_receipt(result.receipt) is True
        assert tuple(provider._client.cookies) == ()

    assert len(seen_requests) == 1
    request = seen_requests[0]
    assert request.method == "GET"
    assert request.url.host == "www.cninfo.com.cn"
    assert request.url.path == "/new/fulltextSearch/full"
    assert request.url.params["isfulltext"] == "true"
    assert request.url.params["searchkey"] == "公司采购的主要原材料 内外转子 机油泵"
    assert request.url.params["sortName"] == "nothing"
    assert request.url.params["sortType"] == "desc"
    assert request.url.params["pageSize"] == "30"
    assert "authorization" not in request.headers
    assert "cookie" not in request.headers

    assert len(result.targets) == 2
    target = result.targets[0]
    assert target.issuer_name_hint == "美湖股份"
    assert target.security_code == "603319"
    assert target.cninfo_organization_id == "9900028874"
    assert target.identity_status == "UNVERIFIED"
    assert target.semantic_grants == ()
    assert target.official_pdf_url == (
        "https://static.cninfo.com.cn/finalpage/2026-04-21/1225133054.PDF"
    )
    assert target.candidate_ref.startswith("official-disclosure-candidate:")
    assert target.lookup_prompt_hash == OFFICIAL_DISCLOSURE_DISCOVERY_PROMPT_HASH
    assert target.lookup_receipt_ref == result.lookup_receipt_ref
    assert target.lookup_receipt_payload_hash == result.lookup_receipt_payload_hash
    assert target.source_locator_hash == exact_source_locator_hash(target.official_pdf_url)
    assert target.simulation is False
    assert target.customer_side_effect_count == 0
    expected_params = {
        key: request.url.params[key]
        for key in (
            "searchkey",
            "sdate",
            "edate",
            "isfulltext",
            "sortName",
            "sortType",
            "pageNum",
            "pageSize",
            "type",
        )
    }
    assert result.lookup_query_hash == canonical_sha256(
        {
            "request": discovery_request.model_dump(mode="json"),
            "provider_id": result.provider_id,
            "provider_version": result.provider_version,
            "method": "GET",
            "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
            "params": expected_params,
        }
    )
    assert result.receipt.identity_status == "UNVERIFIED"
    assert result.receipt.semantic_grants == ()
    assert result.receipt.request_count == 1
    assert result.receipt.upstream_total_record_count == 3
    assert result.receipt.returned_announcement_count == 3
    assert result.receipt.sort_strategy == OFFICIAL_DISCLOSURE_DISCOVERY_SORT_STRATEGY
    assert result.receipt.sort_name == "nothing"
    assert result.receipt.sort_type == "desc"
    assert result.receipt.target_count == 2
    assert result.receipt.customer_side_effect_count == 0
    assert all("摘要" not in item.title for item in result.targets)


@pytest.mark.parametrize(
    "query_terms",
    (
        ("湖南美湖智造股份有限公司", "内外转子"),
        ("someone@example.com", "内外转子"),
        ("https://example.com", "内外转子"),
        ("内外转子", "内外转子"),
    ),
)
def test_discovery_rejects_company_seeds_personal_data_urls_and_duplicates(
    query_terms: tuple[str, ...],
) -> None:
    with pytest.raises(ValidationError):
        OfficialDisclosureDiscoveryRequestV1(
            query_terms=query_terms,
            date_from=date(2024, 1, 1),
            date_to=date(2026, 8, 10),
        )


def test_discovery_receipt_candidate_and_result_hash_tampering_fail() -> None:
    with _provider(
        lambda _request: _json_response(
            [
                _announcement(
                    announcement_id="1225133054",
                    title="2025年年度报告",
                    published_ms=1776700800000,
                    path_date="2026-04-21",
                )
            ]
        )
    ) as provider:
        result = provider.discover(
            OfficialDisclosureDiscoveryRequestV1(
                query_terms=("公司采购的主要原材料", "内外转子", "机油泵"),
                date_from=date(2024, 1, 1),
                date_to=date(2026, 8, 10),
            )
        )

        receipt_payload = result.receipt.model_dump(mode="python")
        receipt_payload["lookup_receipt_hmac"] = f"hmac-sha256:{'0' * 64}"
        tampered_receipt = type(result.receipt).model_validate(receipt_payload)
        assert provider.verify_discovery_receipt(tampered_receipt) is False

    bad_candidate = result.targets[0].model_dump(mode="python")
    bad_candidate["candidate_ref"] = f"official-disclosure-candidate:{'0' * 64}"
    with pytest.raises(ValidationError, match="candidate_ref"):
        type(result.targets[0]).model_validate(bad_candidate)

    bad_result = result.model_dump(mode="python")
    bad_result["result_hash"] = f"sha256:{'0' * 64}"
    with pytest.raises(ValidationError, match="result hash"):
        OfficialDisclosureDiscoveryResultV1.model_validate(bad_result)


def test_observation_bound_target_discovery_separates_company_term_and_signs_authority() -> None:
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _json_response(
            [
                _announcement(
                    announcement_id="1225133054",
                    title="2025年年度报告",
                    published_ms=1776700800000,
                    path_date="2026-04-21",
                )
            ]
        )

    target_request = OfficialDisclosureTargetDiscoveryRequestV1(
        product_terms=("粉末冶金",),
        target_entity_terms=("江苏恒立液压股份有限公司",),
        related_entity_observation_ref="related-entity-observation:test",
        related_entity_observation_result_hash="sha256:" + "a" * 64,
        date_from=date(2024, 1, 1),
        date_to=date(2026, 8, 10),
    )
    with _provider(handler) as provider:
        result = provider.discover(target_request)
        assert isinstance(result, OfficialDisclosureTargetDiscoveryResultV1)
        assert provider.verify_target_discovery_receipt(result.receipt) is True
        assert provider.verify_discovery_receipt(result.receipt) is False

    assert seen_requests[0].url.params["searchkey"] == ("粉末冶金 江苏恒立液压股份有限公司")
    assert result.lookup_prompt_hash == OFFICIAL_DISCLOSURE_TARGET_DISCOVERY_PROMPT_HASH
    assert result.receipt.product_terms == ("粉末冶金",)
    assert result.receipt.target_entity_terms == ("江苏恒立液压股份有限公司",)
    assert result.receipt.related_entity_observation_ref == ("related-entity-observation:test")
    expected_params = {
        key: seen_requests[0].url.params[key]
        for key in (
            "searchkey",
            "sdate",
            "edate",
            "isfulltext",
            "sortName",
            "sortType",
            "pageNum",
            "pageSize",
            "type",
        )
    }
    assert result.lookup_query_hash == canonical_sha256(
        {
            "request": target_request.model_dump(mode="json"),
            "provider_id": result.provider_id,
            "provider_version": result.provider_version,
            "method": "GET",
            "endpoint": OFFICIAL_DISCLOSURE_LOOKUP_ENDPOINT,
            "params": expected_params,
        }
    )


def test_target_discovery_rejects_company_term_in_generic_product_lane() -> None:
    with pytest.raises(ValidationError, match="company seed"):
        OfficialDisclosureTargetDiscoveryRequestV1(
            product_terms=("江苏恒立液压股份有限公司",),
            target_entity_terms=("恒立液压",),
            related_entity_observation_ref="related-entity-observation:test",
            related_entity_observation_result_hash="sha256:" + "b" * 64,
            date_from=date(2024, 1, 1),
            date_to=date(2026, 8, 10),
        )
