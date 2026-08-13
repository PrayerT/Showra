from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from pydantic import ValidationError

from providers.errors import LiveProviderError
from providers.jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
)
from providers.jiangsu_registry_identifier_discovery import (
    JiangsuRegistryIdentifierDiscoveryProviderV1,
    JiangsuRegistryIdentifierDiscoveryRequestV1,
)

NOW = datetime(2026, 8, 11, 9, 0, tzinfo=UTC)
RECEIPT_KEY = b"jiangsu-identifier-discovery-receipt-key-v1"
LEGAL_NAME = "江苏恒立液压股份有限公司"
USCC = "91320400773797680R"


def _request() -> JiangsuRegistryIdentifierDiscoveryRequestV1:
    return JiangsuRegistryIdentifierDiscoveryRequestV1(
        identifier_lookup_attempt_ref="jiangsu-identifier-attempt:test",
        provider_binding_ref="jiangsu-provider-binding:test",
        related_entity_observation_ref="related-entity-observation:test",
        related_entity_observation_hash="sha256:" + "1" * 64,
        target_profile_attempt_ref="cninfo-target-profile-attempt:test",
        target_profile_result_hash="sha256:" + "2" * 64,
        target_candidate_observation_ref="target-candidate-observation:test",
        target_candidate_observation_hash="sha256:" + "3" * 64,
        legal_name=LEGAL_NAME,
        request_nonce="sha256:" + "4" * 64,
    )


def _table(
    *,
    legal_name: str = LEGAL_NAME,
    registration_identifier: str = USCC,
    status: str = "在业",
    registered_on: str = "",
    extra_row: str = "",
    header: bool = False,
) -> bytes:
    heading = ""
    if header:
        heading = (
            "<thead><tr><th>企业名称</th><th>统一社会信用代码</th>"
            "<th>工商注册登记日期</th><th>企业状态</th></tr></thead>"
        )
    return (
        f"<table>{heading}<tbody>"
        f"<tr><td>{legal_name}</td><td>{registration_identifier}</td>"
        f"<td>{registered_on}</td><td>{status}</td></tr>"
        f"{extra_row}</tbody></table>"
    ).encode()


def _provider(transport: httpx.MockTransport) -> JiangsuRegistryIdentifierDiscoveryProviderV1:
    return JiangsuRegistryIdentifierDiscoveryProviderV1(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="jiangsu-identifier-receipt-key",
        receipt_key_version="v1",
        transport=transport,
        now=lambda: NOW,
    )


def test_name_only_lookup_is_two_gets_and_returns_only_a_signed_identifier_projection() -> None:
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
                    "set-cookie": "JSESSIONID=process-only; Path=/; HttpOnly",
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
        )
        assert "QYZCH" not in str(request.url)
        assert request.headers["X-Requested-With"] == "XMLHttpRequest"
        assert request.headers["Referer"] == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL
        assert request.headers["Cookie"] == "JSESSIONID=process-only"
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=_table(registered_on="2005-06-02", header=True),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        result = provider.fetch(_request())
        assert provider.verify_receipt(result) is True

    assert len(calls) == 2
    assert result.legal_name == LEGAL_NAME
    assert result.registration_identifier == USCC
    assert result.operating_status == "ACTIVE"
    assert result.registered_on.isoformat() == "2005-06-02"
    assert result.evidence_level == "OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"
    assert result.semantic_grants == ()
    assert result.official_domain is None
    assert result.raw_html_persisted is False
    assert result.cookies_persisted is False
    serialized = result.model_dump_json()
    for forbidden in (
        "process-only",
        "JSESSIONID",
        "<table",
        "webQueryCondition",
        "QYZCH",
        "request_nonce",
    ):
        assert forbidden not in serialized


@pytest.mark.parametrize(
    ("body", "expected_code"),
    [
        (
            _table(legal_name="江苏另一企业股份有限公司"),
            "JIANGSU_REGISTRY_IDENTIFIER_NAME_MISMATCH",
        ),
        (
            _table(
                extra_row=(f"<tr><td>{LEGAL_NAME}</td><td>{USCC}</td><td></td><td>在业</td></tr>")
            ),
            "JIANGSU_REGISTRY_IDENTIFIER_CARDINALITY_INVALID",
        ),
        (
            _table(registration_identifier="913204007737976800"),
            "JIANGSU_REGISTRY_IDENTIFIER_USCC_INVALID",
        ),
        (
            "<html><body>需要验证码</body></html>".encode(),
            "JIANGSU_REGISTRY_IDENTIFIER_ACCESS_CHALLENGE_BLOCKED",
        ),
    ],
)
def test_drift_ambiguity_invalid_uscc_and_challenge_fail_closed(
    body: bytes,
    expected_code: str,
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

    with (
        _provider(httpx.MockTransport(handler)) as provider,
        pytest.raises(LiveProviderError) as captured,
    ):
        provider.fetch(_request())

    assert captured.value.code == expected_code
    assert body.decode(errors="ignore") not in str(captured.value)


def test_cookie_is_cleared_after_failure_and_before_the_next_operation() -> None:
    index_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal index_count
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            index_count += 1
            assert "Cookie" not in request.headers
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html",
                    "set-cookie": f"JSESSIONID=session-{index_count}; Path=/",
                },
                content=b"<html>public</html>",
            )
        assert request.headers["Cookie"] == f"JSESSIONID=session-{index_count}"
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=("<html>需要验证码</html>".encode() if index_count == 1 else _table()),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        with pytest.raises(LiveProviderError):
            provider.fetch(_request())
        result = provider.fetch(_request())

    assert index_count == 2
    assert result.registration_identifier == USCC


def test_request_requires_all_observation_profile_and_candidate_authority_refs() -> None:
    values = _request().model_dump(mode="json")
    authority_fields = (
        "related_entity_observation_ref",
        "related_entity_observation_hash",
        "target_profile_attempt_ref",
        "target_profile_result_hash",
        "target_candidate_observation_ref",
        "target_candidate_observation_hash",
    )
    for field_name in authority_fields:
        incomplete = dict(values)
        incomplete.pop(field_name)
        with pytest.raises(ValidationError):
            JiangsuRegistryIdentifierDiscoveryRequestV1.model_validate(incomplete)


def test_receipt_verification_rejects_tampered_projection() -> None:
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
            content=_table(),
        )

    with _provider(httpx.MockTransport(handler)) as provider:
        result = provider.fetch(_request())
        tampered = result.model_copy(update={"registry_status_label": "存续"})
        assert provider.verify_receipt(tampered) is False
