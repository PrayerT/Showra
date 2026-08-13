from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from providers.cninfo_issuer_profile import (
    CNINFO_ISSUER_PROFILE_ENDPOINT,
    CNINFO_ISSUER_PROFILE_REFERER_TEMPLATE,
    CninfoIssuerProfileProviderV1,
    CninfoIssuerProfileRequestV1,
)
from providers.errors import LiveProviderError

NOW = datetime(2026, 8, 11, 9, 0, tzinfo=UTC)
RECEIPT_KEY = b"cninfo-issuer-profile-receipt-key-v1"


def _request() -> CninfoIssuerProfileRequestV1:
    return CninfoIssuerProfileRequestV1(
        profile_attempt_ref="cninfo-profile-attempt:test",
        parent_search_attempt_ref="search-attempt:test",
        provider_binding_ref="provider-binding:test",
        target_ref="cninfo-discovery-target:test",
        target_hash="sha256:" + "1" * 64,
        canonical_candidate_ref="cninfo-candidate:test",
        security_code="601100",
        cninfo_organization_id="9900021530",
        issuer_name_hint="恒立液压",
        geographic_regions=("CN-JS",),
        request_nonce="sha256:" + "2" * 64,
    )


def _payload(*, contact_name: str = "示例联系人", total: int = 1) -> bytes:
    return json.dumps(
        {
            "code": 200,
            "data": {
                "total": total,
                "count": total,
                "records": [
                    {
                        "basicInformation": {
                            "ORGNAME": "江苏恒立液压股份有限公司",
                            "ASECNAME": "恒立液压",
                            "ASECCODE": "601100",
                            "MARKET": "上交所",
                            "F004V": "江苏省常州市武进区某公开注册地址",
                            "F011V": "www.henglihydraulic.com",
                            "F032V": "通用设备制造业",
                            # The real endpoint includes contact/person fields.
                            # They may be observed in memory but must never enter a
                            # projection, receipt, hash input, exception, or ledger.
                            "F006V": contact_name,
                            "F018V": "0519-88888888",
                            "F020V": "private-contact@example.invalid",
                        }
                    }
                ],
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _provider(handler: httpx.MockTransport) -> CninfoIssuerProfileProviderV1:
    return CninfoIssuerProfileProviderV1(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="cninfo-profile-receipt-key",
        receipt_key_version="v1",
        transport=handler,
        now=lambda: NOW,
    )


def test_exact_json_request_projects_only_allowlisted_profile_and_drops_cookies() -> None:
    contacts = iter(("联系人甲", "联系人乙"))
    seen = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        seen += 1
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == CNINFO_ISSUER_PROFILE_ENDPOINT
        assert tuple(request.url.params.multi_items()) == (("scode", "601100"),)
        assert request.headers["Accept"] == "application/json, text/plain, */*"
        assert request.headers["Referer"] == CNINFO_ISSUER_PROFILE_REFERER_TEMPLATE.format(
            security_code="601100",
            organization_id="9900021530",
        )
        assert "Cookie" not in request.headers
        return httpx.Response(
            200,
            headers={
                "content-type": "application/json;charset=UTF-8",
                "set-cookie": "JSESSIONID=must-not-survive; Path=/; HttpOnly",
            },
            content=_payload(contact_name=next(contacts)),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        first = provider.fetch(_request())
        second = provider.fetch(_request())

    assert seen == 2
    assert provider.verify_receipt(first) is True
    assert first.result_hash == second.result_hash
    assert first.allowlisted_profile_hash == second.allowlisted_profile_hash
    assert first.legal_name == "江苏恒立液压股份有限公司"
    assert first.security_short_name == "恒立液压"
    assert first.security_code == "601100"
    assert first.market == "上交所"
    assert first.geographic_region == "CN-JS"
    assert first.official_domain_hint == "www.henglihydraulic.com"
    assert first.business_classification == "通用设备制造业"
    assert first.semantic_grants == ()
    serialized = first.model_dump_json()
    for forbidden in (
        "F004V",
        "F006V",
        "F018V",
        "F020V",
        "联系人甲",
        "0519-88888888",
        "private-contact@example.invalid",
        "response_payload_hash",
    ):
        assert forbidden not in serialized


def test_exact_json_request_accepts_current_singleton_basic_information_array() -> None:
    payload = json.loads(_payload())
    basic = payload["data"]["records"][0]["basicInformation"]
    payload["data"]["records"][0]["basicInformation"] = [basic]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(payload, ensure_ascii=False).encode(),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        result = provider.fetch(_request())

    assert result.legal_name == "江苏恒立液压股份有限公司"
    assert result.security_short_name == "恒立液压"
    assert result.geographic_region == "CN-JS"


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        (
            lambda value: value["data"].update(total=2, count=2),
            "CNINFO_ISSUER_PROFILE_TOTAL_CARDINALITY_INVALID",
        ),
        (
            lambda value: value["data"]["records"][0]["basicInformation"].update(
                ASECNAME="另一证券简称"
            ),
            "CNINFO_ISSUER_PROFILE_NAME_MISMATCH",
        ),
        (
            lambda value: value["data"]["records"][0]["basicInformation"].update(
                F004V="浙江省杭州市某公开注册地址"
            ),
            "CNINFO_ISSUER_PROFILE_REGION_MISMATCH",
        ),
    ],
)
def test_profile_cardinality_identity_and_region_mismatch_fail_closed(
    mutation: object,
    expected_code: str,
) -> None:
    payload = json.loads(_payload())
    mutation(payload)  # type: ignore[operator]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(payload, ensure_ascii=False).encode(),
        )

    with (
        _provider(httpx.MockTransport(handler)) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == expected_code


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        (
            lambda value: value["data"].pop("total"),
            "CNINFO_ISSUER_PROFILE_TOTAL_MISSING",
        ),
        (
            lambda value: value["data"].update(total="1"),
            "CNINFO_ISSUER_PROFILE_TOTAL_TYPE_INVALID",
        ),
        (
            lambda value: value["data"].update(count="1"),
            "CNINFO_ISSUER_PROFILE_COUNT_TYPE_INVALID",
        ),
        (
            lambda value: value["data"].update(count=2),
            "CNINFO_ISSUER_PROFILE_COUNT_CARDINALITY_INVALID",
        ),
        (
            lambda value: value["data"].update(records={}),
            "CNINFO_ISSUER_PROFILE_RECORDS_TYPE_INVALID",
        ),
        (
            lambda value: value["data"].update(records=[]),
            "CNINFO_ISSUER_PROFILE_CARDINALITY_INVALID",
        ),
        (
            lambda value: value["data"].update(records=[{}]),
            "CNINFO_ISSUER_PROFILE_BASIC_INFORMATION_INVALID",
        ),
    ],
)
def test_profile_cardinality_failure_records_only_safe_shape_code(
    mutation: object,
    expected_code: str,
) -> None:
    payload = json.loads(_payload())
    mutation(payload)  # type: ignore[operator]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(payload, ensure_ascii=False).encode(),
        )

    with (
        _provider(httpx.MockTransport(handler)) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())

    assert raised.value.code == expected_code
    assert "示例联系人" not in str(raised.value)
    assert "private-contact" not in str(raised.value)


def test_login_or_captcha_and_non_json_are_blocked_without_body_disclosure() -> None:
    cases = (
        (
            {"content-type": "application/json"},
            b'{"code":200,"captcha":"required"}',
            "CNINFO_ISSUER_PROFILE_LOGIN_OR_CAPTCHA_BLOCKED",
        ),
        (
            {"content-type": "text/html"},
            b"<html>unexpected</html>",
            "CNINFO_ISSUER_PROFILE_CONTENT_TYPE_REJECTED",
        ),
    )
    for headers, content, expected_code in cases:
        provider = _provider(
            httpx.MockTransport(
                lambda _request, h=headers, c=content: httpx.Response(
                    200,
                    headers=h,
                    content=c,
                )
            )
        )
        with provider, pytest.raises(LiveProviderError) as raised:
            provider.fetch(_request())
        assert raised.value.code == expected_code
        assert content.decode(errors="ignore") not in str(raised.value)
