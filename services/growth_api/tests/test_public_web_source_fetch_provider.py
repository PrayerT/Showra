from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from providers.contracts import DataAuthorizationBasis
from providers.errors import LiveProviderError
from providers.live_source_fetch_contracts import (
    SourceFetchProviderConfigV2,
    SourceFetchRequestV2,
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.public_web_source_fetch import PublicWebSourceFetchProvider

NOW = datetime(2026, 8, 19, 9, 0, tzinfo=UTC)
HASH_A = "sha256:" + "a" * 64
HASH_B = "sha256:" + "b" * 64
KEY = b"public-web-receipt-key-at-least-32-bytes"


def _config() -> SourceFetchProviderConfigV2:
    return SourceFetchProviderConfigV2(
        provider_id="public-company-web-fetch",
        provider_version="adapter-v2.bounded-html-projection-v1",
        origin_source_id="public-company-web",
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        terms_uri="https://policy.example.com/public-company-research",
        terms_content_hash=HASH_A,
        source_policy_version="public-company-source-policy-v1",
        source_policy_hash=HASH_A,
        network_policy_version="public-company-network-policy-v1",
        network_policy_hash=HASH_B,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=(
            SourceFetchRoutePolicyV2(
                host="company.example.com",
                allowed_path_prefixes=("/about/",),
                allowed_query_keys=(),
            ),
        ),
        allowed_media_types=("text/html",),
        redaction_policy_version="direct-contact-redaction-v1",
        receipt_key_id="public-web-receipt-key",
        receipt_key_version="v1",
        max_response_bytes=50_000,
        max_pdf_pages=1,
        max_projection_pages=1,
        max_sanitized_text_bytes=10_000,
        timeout_seconds=10,
        retention_days=30,
    )


def _request(*, source_uri: str = "https://company.example.com/about/company"):
    return SourceFetchRequestV2(
        request_id="public-web-request-1",
        fetch_attempt_ref="source-fetch-attempt-1",
        provider_binding_ref="public-web-binding-1",
        discovery_source_id="public-company-web",
        origin_source_id="public-company-web",
        source_ref="public-company-source-ref-1",
        source_ref_document_hash=HASH_A,
        source_uri=source_uri,
    )


def _provider(handler) -> PublicWebSourceFetchProvider:
    return PublicWebSourceFetchProvider(
        config=_config(),
        receipt_hmac_key=KEY,
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def test_public_html_fetch_produces_redacted_canonical_receipt() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=(
                "<html><body><h1>苏州示例工具制造有限公司</h1>"
                "<p>生产电动工具。联系人张三，电话13800138000，邮箱buyer@example.com</p>"
                "<script>secret()</script></body></html>"
            ).encode(),
        )

    with _provider(handler) as provider:
        snapshot = provider.fetch(_request())
        assert provider.verify_receipt(snapshot) is True

    assert snapshot.media_type == "text/html"
    assert snapshot.source_uri == "https://company.example.com/about/company"
    assert "苏州示例工具制造有限公司" in snapshot.sanitized_text
    assert "13800138000" not in snapshot.sanitized_text
    assert "buyer@example.com" not in snapshot.sanitized_text
    assert "secret" not in snapshot.sanitized_text
    assert snapshot.removed_personal_data_count >= 2
    assert snapshot.persisted_personal_data is False
    assert snapshot.redirect_count == 0


def test_public_html_fetch_rejects_unadmitted_path_before_network() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, headers={"content-type": "text/html"}, text="unused")

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as exc_info:
        provider.fetch(_request(source_uri="https://company.example.com/private/account"))

    assert exc_info.value.code == "OFFICIAL_SOURCE_PATH_NOT_ALLOWLISTED"
    assert calls == 0


@pytest.mark.parametrize(
    "response",
    (
        httpx.Response(302, headers={"location": "https://other.example.com/"}),
        httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="请登录并完成验证码",
        ),
    ),
)
def test_public_html_fetch_rejects_redirect_login_and_captcha(response: httpx.Response) -> None:
    with _provider(lambda _request: response) as provider, pytest.raises(LiveProviderError):
        provider.fetch(_request())
