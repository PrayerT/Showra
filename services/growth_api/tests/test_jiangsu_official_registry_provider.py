from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from providers.errors import LiveProviderError
from providers.jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
    JiangsuOfficialRegistryProviderV1,
    JiangsuOfficialRegistryRequestV1,
)

NOW = datetime(2026, 8, 11, 7, 30, tzinfo=UTC)
RECEIPT_KEY = b"jiangsu-public-registry-receipt-key-v1"
LEGAL_NAME = "江苏恒立液压股份有限公司"
USCC = "91320400773797680R"


def _request() -> JiangsuOfficialRegistryRequestV1:
    return JiangsuOfficialRegistryRequestV1(
        registry_attempt_ref="jiangsu-registry-attempt:test",
        provider_binding_ref="registry-provider-binding:test",
        legal_name=LEGAL_NAME,
        registration_identifier=USCC,
        request_nonce="sha256:" + "1" * 64,
    )


def _table(
    *,
    legal_name: str = LEGAL_NAME,
    registration_identifier: str = USCC,
    status: str = "在业",
    registered_on: str = "",
    extra_row: str = "",
) -> bytes:
    return (
        "<table><thead><tr>"
        "<th>企业名称</th><th>统一社会信用代码</th>"
        "<th>工商注册登记日期</th><th>企业状态</th>"
        "</tr></thead><tbody>"
        f"<tr><td>{legal_name}</td><td>{registration_identifier}</td>"
        f"<td>{registered_on}</td><td>{status}</td></tr>"
        f"{extra_row}</tbody></table>"
    ).encode()


def _headerless_table() -> bytes:
    return (
        "<table><tbody>"
        f"<tr><td>{LEGAL_NAME}</td><td>{USCC}</td><td></td><td>在业</td></tr>"
        "</tbody></table>"
    ).encode()


def _provider(handler: httpx.MockTransport) -> JiangsuOfficialRegistryProviderV1:
    return JiangsuOfficialRegistryProviderV1(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="jiangsu-registry-receipt-key",
        receipt_key_version="v1",
        transport=handler,
        now=lambda: NOW,
    )


def test_exact_two_get_session_projects_only_partial_registry_identity() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.method == "GET"
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            assert "Cookie" not in request.headers
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html;charset=UTF-8",
                    "set-cookie": "JSESSIONID=anonymous-session; Path=/; HttpOnly",
                },
                content=b"<html><body>public registry search</body></html>",
            )
        assert str(request.url.copy_with(query=None)) == JIANGSU_OFFICIAL_REGISTRY_QUERY_URL
        assert tuple(request.url.params.multi_items()) == (
            ("pageSize", "50"),
            ("currPage", "1"),
            ("webQueryCondition[0].fieldTitle", "企业名称"),
            ("webQueryCondition[0].fieldDBName", "QYMC"),
            ("webQueryCondition[0].fieldQueryValue", LEGAL_NAME),
            ("webQueryCondition[1].fieldTitle", "统一社会信用代码"),
            ("webQueryCondition[1].fieldDBName", "QYZCH"),
            ("webQueryCondition[1].fieldQueryValue", USCC),
        )
        assert request.headers["X-Requested-With"] == "XMLHttpRequest"
        assert request.headers["Referer"] == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL
        assert request.headers["Cookie"] == "JSESSIONID=anonymous-session"
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=_table(),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        result = provider.fetch(_request())
        assert provider.verify_receipt(result) is True

    assert len(calls) == 2
    assert result.legal_name == LEGAL_NAME
    assert result.registration_identifier == USCC
    assert result.jurisdiction == "CN-JS"
    assert result.operating_status == "ACTIVE"
    assert result.registry_status_label == "在业"
    assert result.registered_on is None
    assert result.official_domain is None
    assert result.semantic_grants == ()
    assert result.verified_fact_codes == (
        "LEGAL_NAME",
        "REGISTRATION_IDENTIFIER",
        "OPERATING_STATUS",
        "JURISDICTION",
    )
    serialized = result.model_dump_json()
    for forbidden in (
        "JSESSIONID",
        "anonymous-session",
        "<table",
        "webQueryCondition",
        "official_domain_hint",
        "buyer_signal",
    ):
        assert forbidden not in serialized


def test_live_headerless_fragment_keeps_the_same_exact_schema_boundary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html;charset=UTF-8",
                    "set-cookie": "JSESSIONID=anonymous-session; Path=/; HttpOnly",
                },
                content=b"<html><body>public registry search</body></html>",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=_headerless_table(),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        result = provider.fetch(_request())

    assert result.legal_name == LEGAL_NAME
    assert result.registration_identifier == USCC
    assert result.operating_status == "ACTIVE"


@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        (_table(status="未知状态"), None),
        (_table(legal_name="江苏另一企业股份有限公司"), "JIANGSU_REGISTRY_IDENTITY_MISMATCH"),
        (
            _table(
                extra_row=(
                    "<tr><td>江苏另一企业股份有限公司</td>"
                    "<td>91320400773797680R</td><td></td><td>在业</td></tr>"
                )
            ),
            "JIANGSU_REGISTRY_CARDINALITY_INVALID",
        ),
        (
            "<html><body>验证码 required</body></html>".encode(),
            "JIANGSU_REGISTRY_ACCESS_CHALLENGE_BLOCKED",
        ),
    ],
)
def test_unknown_status_and_drift_are_fail_closed_or_explicit(
    body: bytes,
    expected_code: str | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"<html>public</html>",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=body,
        )

    provider = _provider(httpx.MockTransport(handler))
    if expected_code is None:
        with provider:
            result = provider.fetch(_request())
        assert result.operating_status == "UNKNOWN"
        return
    with provider, pytest.raises(LiveProviderError) as captured:
        provider.fetch(_request())
    assert captured.value.code == expected_code
    assert body.decode(errors="ignore") not in str(captured.value)


def test_session_cookie_is_cleared_between_operations_and_receipt_is_stable() -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            assert "Cookie" not in request.headers
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html",
                    "set-cookie": f"JSESSIONID=session-{request_count}; Path=/",
                },
                content=b"<html>public</html>",
            )
        assert request.headers.get("Cookie", "").startswith("JSESSIONID=session-")
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=_table(registered_on="2005-06-02"),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        first = provider.fetch(_request())
        second = provider.fetch(_request())

    assert request_count == 4
    assert first.registered_on.isoformat() == "2005-06-02"
    assert first.result_hash == second.result_hash
