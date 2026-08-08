from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from providers.contracts import DataAuthorizationBasis, ExecutionMode
from providers.errors import LiveProviderError, LiveProviderErrorCategory
from providers.live_source_fetch_contracts import (
    ORIGIN_FETCH_RECEIPT,
    LiveSourceFetchProviderV1,
    ManufacturingProcessStatus,
    SourceExpiryStatus,
    SourceFetchRequestV1,
    SourcePolicyState,
    SourcePublicationTimeStatus,
)
from providers.spic_public_pdf import (
    SPIC_PUBLIC_PDF_HOST,
    SPIC_PUBLIC_PDF_PATH,
    SPIC_PUBLIC_PDF_PROVIDER_ID,
    SPIC_PUBLIC_PDF_SOURCE_ID,
    SpicPublicPdfProvider,
    validate_spic_public_pdf_url,
)

NOW = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
SOURCE_POLICY_HASH = f"sha256:{'b' * 64}"
NETWORK_POLICY_HASH = f"sha256:{'c' * 64}"
SOURCE_REF_DOCUMENT_HASH = f"sha256:{'d' * 64}"
RECEIPT_HMAC_KEY = b"offline-spic-receipt-key-32-bytes!"
RECEIPT_KEY_ID = "spic-receipt-key"
RECEIPT_KEY_VERSION = "v1"
DISCOVERY_SOURCE_ID = "dashscope-web-search"
DOCUMENT_ID = "0123456789abcdef0123456789abcdef"
SOURCE_URI = (
    f"https://{SPIC_PUBLIC_PDF_HOST}{SPIC_PUBLIC_PDF_PATH}?id={DOCUMENT_ID}&fileType=2&page=1"
)
FIXTURE = Path(__file__).with_name("fixtures") / "spic_public_pdf_minimal.pdf"


def _request(*, source_uri: str = SOURCE_URI) -> SourceFetchRequestV1:
    return SourceFetchRequestV1(
        request_id="source-fetch-1",
        fetch_attempt_ref="source-fetch-attempt-1",
        provider_binding_ref="source-fetch-provider-binding-1",
        execution_mode=ExecutionMode.LIVE,
        scenario_id=None,
        discovery_source_id=DISCOVERY_SOURCE_ID,
        origin_source_id=SPIC_PUBLIC_PDF_SOURCE_ID,
        source_ref="search-source-ref-1",
        source_ref_document_hash=SOURCE_REF_DOCUMENT_HASH,
        source_uri=source_uri,
        purpose="buyer-evidence-research",
    )


def _provider(
    handler,
    *,
    policy_state: SourcePolicyState = SourcePolicyState.SOURCE_POLICY_FROZEN,
    **overrides: object,
) -> SpicPublicPdfProvider:
    values: dict[str, object] = {
        "terms_uri": "https://ebid.espic.com.cn/",
        "terms_content_hash": TERMS_HASH,
        "source_policy_version": "spic-public-pdf-policy-v1",
        "source_policy_hash": SOURCE_POLICY_HASH,
        "network_policy_version": "live-shadow-egress-v1",
        "network_policy_hash": NETWORK_POLICY_HASH,
        "policy_state": policy_state,
        "receipt_hmac_key": RECEIPT_HMAC_KEY,
        "receipt_key_id": RECEIPT_KEY_ID,
        "receipt_key_version": RECEIPT_KEY_VERSION,
        "transport": httpx.MockTransport(handler),
        "now": lambda: NOW,
    }
    values.update(overrides)
    return SpicPublicPdfProvider(**values)


def _pdf_response(
    body: bytes,
    *,
    status_code: int = 200,
    content_type: str = "application/pdf",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    merged_headers = {"content-type": content_type}
    merged_headers.update(headers or {})
    return httpx.Response(status_code, headers=merged_headers, content=body)


def _synthetic_pdf(text: str, *, pages: int = 1, metadata: str = "") -> bytes:
    encoded = (b"\xfe\xff" + text.encode("utf-16-be")).hex().upper()
    page_objects = "\n".join(
        f"{ordinal + 2} 0 obj\n<< /Type /Page /Parent 2 0 R >>\nendobj" for ordinal in range(pages)
    )
    return (
        "%PDF-1.4\n"
        f"1 0 obj\n<< /Type /Catalog {metadata} >>\nendobj\n"
        "2 0 obj\n<< /Type /Pages >>\nendobj\n"
        f"{page_objects}\n"
        f"{pages + 3} 0 obj\n<< /Length {len(encoded) + 16} >>\nstream\n"
        f"BT\n<{encoded}> Tj\nET\nendstream\nendobj\n"
        "trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    ).encode("ascii")


def _synthetic_pdf_with_hidden_stream(*, visible_text: str, hidden_text: str) -> bytes:
    visible = (b"\xfe\xff" + visible_text.encode("utf-16-be")).hex().upper()
    hidden = (b"\xfe\xff" + hidden_text.encode("utf-16-be")).hex().upper()
    return (
        "%PDF-1.4\n"
        "1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        "2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        "3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n"
        f"4 0 obj\n<< /Length {len(visible) + 16} >>\nstream\n"
        f"BT\n<{visible}> Tj\nET\nendstream\nendobj\n"
        f"99 0 obj\n<< /Length {len(hidden) + 16} >>\nstream\n"
        f"BT\n<{hidden}> Tj\nET\nendstream\nendobj\n"
        "trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    ).encode("ascii")


def _assert_receipt_only_semantics(snapshot) -> None:
    assert snapshot.semantic_extraction_verified is False
    assert snapshot.fields.notice_title is None
    assert snapshot.fields.buyer_organization is None
    assert snapshot.fields.procurement_subject is None
    assert snapshot.fields.published_at is None
    assert snapshot.fields.publication_time_status is SourcePublicationTimeStatus.UNKNOWN
    assert snapshot.fields.expires_at is None
    assert snapshot.fields.expiry_status is SourceExpiryStatus.UNKNOWN
    assert snapshot.fields.manufacturing_process_status is ManufacturingProcessStatus.UNKNOWN
    assert "SEMANTIC_EXTRACTION_UNVERIFIED" in snapshot.reason_codes


def test_unfrozen_policy_blocks_before_network_and_exposes_exact_policy_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7890")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _pdf_response(FIXTURE.read_bytes())

    with _provider(
        handler,
        policy_state=SourcePolicyState.SOURCE_POLICY_UNFROZEN,
    ) as provider:
        capabilities = provider.capabilities()
        assert provider._client._trust_env is False
        with pytest.raises(LiveProviderError) as raised:
            provider.fetch(_request())

    assert requests == []
    assert raised.value.code == "SOURCE_POLICY_UNFROZEN"
    assert raised.value.category is LiveProviderErrorCategory.SAFETY
    assert raised.value.retryable is False
    assert capabilities.authorization_basis is DataAuthorizationBasis.PUBLIC_CORPORATE
    assert capabilities.terms_content_hash == TERMS_HASH
    assert capabilities.source_policy_hash == SOURCE_POLICY_HASH
    assert capabilities.network_policy_hash == NETWORK_POLICY_HASH
    assert capabilities.policy_state is SourcePolicyState.SOURCE_POLICY_UNFROZEN
    assert capabilities.requires_login is False
    assert capabilities.requires_captcha is False
    assert capabilities.accepts_cookies is False
    assert capabilities.follows_redirects is False
    assert capabilities.internal_retries == 0
    assert capabilities.customer_side_effects is False


def test_source_fetch_contract_rejects_pii_in_policy_and_identifiers() -> None:
    with pytest.raises(ValidationError, match="personal data"):
        _provider(
            lambda _request: _pdf_response(FIXTURE.read_bytes()),
            terms_uri="https://ebid.espic.com.cn/?account=buyer%40example.cn",
        )

    with pytest.raises(ValidationError, match="personal data"):
        SourceFetchRequestV1.model_validate(
            {
                **_request().model_dump(),
                "request_id": "opaque-aaaaaaaaaaaaaaaaaaaa13800138000bbbbbbbbbbbb",
            }
        )

    signed_source_ref = f"dss1:{'a' * 24}:{'A' * 43}"
    assert (
        SourceFetchRequestV1.model_validate(
            {**_request().model_dump(), "source_ref": signed_source_ref}
        ).source_ref
        == signed_source_ref
    )


@pytest.mark.parametrize("file_type", ("2", "3"))
@pytest.mark.parametrize("page_suffix", ("", "&page=1"))
def test_url_allowlist_accepts_only_bounded_official_shape(
    file_type: str,
    page_suffix: str,
) -> None:
    value = (
        f"https://{SPIC_PUBLIC_PDF_HOST}{SPIC_PUBLIC_PDF_PATH}"
        f"?fileType={file_type}&id={DOCUMENT_ID}{page_suffix}"
    )
    canonical, document_id = validate_spic_public_pdf_url(value)

    assert document_id == DOCUMENT_ID
    assert canonical == (
        f"https://{SPIC_PUBLIC_PDF_HOST}{SPIC_PUBLIC_PDF_PATH}"
        f"?id={DOCUMENT_ID}&fileType={file_type}{page_suffix}"
    )


@pytest.mark.parametrize(
    "source_uri",
    (
        SOURCE_URI.replace("https://", "http://"),
        SOURCE_URI.replace(SPIC_PUBLIC_PDF_HOST, "example.com"),
        SOURCE_URI.replace("https://", "https://user:pass@"),
        f"{SOURCE_URI}#fragment",
        f"{SOURCE_URI}&download=true",
        f"{SOURCE_URI}&id={DOCUMENT_ID}",
        SOURCE_URI.replace("fileType=2", "fileType=2&fileType=3"),
        SOURCE_URI.replace("fileType", "file%54ype"),
        SOURCE_URI.replace(DOCUMENT_ID, "%30" + DOCUMENT_ID[1:]),
        SOURCE_URI.replace(DOCUMENT_ID, DOCUMENT_ID.upper()),
        SOURCE_URI.replace(DOCUMENT_ID, "a" * 31),
        SOURCE_URI.replace("fileType=2", "fileType=1"),
        SOURCE_URI.replace("page=1", "page=2"),
        SOURCE_URI.replace(SPIC_PUBLIC_PDF_HOST, f"{SPIC_PUBLIC_PDF_HOST}:443"),
        SOURCE_URI.replace(SPIC_PUBLIC_PDF_PATH, f"{SPIC_PUBLIC_PDF_PATH}/extra"),
        SOURCE_URI.replace("page=1", "page=1;download=true"),
    ),
)
def test_url_allowlist_rejects_ambiguity_and_bypass_forms(source_uri: str) -> None:
    with pytest.raises(LiveProviderError):
        validate_spic_public_pdf_url(source_uri)


def test_fixture_fetch_is_one_request_receipt_only_origin_evidence() -> None:
    raw_pdf = FIXTURE.read_bytes()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _pdf_response(raw_pdf)

    with _provider(handler) as provider:
        assert isinstance(provider, LiveSourceFetchProviderV1)
        snapshot = provider.fetch(_request())
        assert provider.verify_receipt(snapshot) is True

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert str(request.url) == SOURCE_URI
    assert request.headers["accept"] == "application/pdf"
    assert request.headers["accept-encoding"] == "identity"
    assert "cookie" not in request.headers
    assert "authorization" not in request.headers

    assert snapshot.provider_id == SPIC_PUBLIC_PDF_PROVIDER_ID
    assert snapshot.evidence_level == ORIGIN_FETCH_RECEIPT
    assert snapshot.fetch_attempt_ref == "source-fetch-attempt-1"
    assert snapshot.provider_binding_ref == "source-fetch-provider-binding-1"
    assert snapshot.discovery_source_id == DISCOVERY_SOURCE_ID
    assert snapshot.origin_source_id == SPIC_PUBLIC_PDF_SOURCE_ID
    assert snapshot.receipt_key_id == RECEIPT_KEY_ID
    assert snapshot.receipt_key_version == RECEIPT_KEY_VERSION
    expected_receipt = (
        "hmac-sha256:"
        + hmac.new(
            RECEIPT_HMAC_KEY,
            b"showra-origin-pdf-v1\0" + snapshot.provider_binding_ref.encode() + b"\0" + raw_pdf,
            hashlib.sha256,
        ).hexdigest()
    )
    raw_sha = f"sha256:{hashlib.sha256(raw_pdf).hexdigest()}"
    assert snapshot.raw_content_receipt == expected_receipt
    assert snapshot.raw_content_receipt != raw_sha
    assert not hasattr(snapshot, "raw_content_hash")
    assert "raw_content_hash" not in type(snapshot).model_fields
    assert snapshot.raw_pdf_persisted is False
    assert snapshot.persisted_personal_data is False
    assert snapshot.removed_personal_data_count >= 3
    assert snapshot.source_ref_document_hash == SOURCE_REF_DOCUMENT_HASH
    _assert_receipt_only_semantics(snapshot)
    serialized = snapshot.model_dump_json()
    assert raw_sha not in serialized
    assert "张三" not in serialized
    assert "13800138000" not in serialized
    assert "buyer@example.com" not in serialized
    assert "粉末冶金齿轮采购公告" not in serialized
    assert "%PDF" not in serialized
    assert RECEIPT_HMAC_KEY.decode() not in serialized
    assert RECEIPT_HMAC_KEY.hex() not in serialized


def test_pdf_metadata_and_signature_time_are_never_used_as_publication_time() -> None:
    pdf = _synthetic_pdf(
        "公告标题：普通轴套采购公告\n采购内容：45号钢机加工普通轴套\n签署时间：2026年8月1日",
        metadata="/CreationDate (D:20260801093000+08'00')",
    )
    with _provider(lambda _request: _pdf_response(pdf)) as provider:
        snapshot = provider.fetch(_request())

    _assert_receipt_only_semantics(snapshot)
    assert snapshot.reason_codes == (
        "EXPIRY_NOT_EXPLICIT_IN_BODY",
        "POWDER_METALLURGY_PROCESS_UNKNOWN",
        "PUBLISHED_AT_NOT_EXPLICIT_IN_BODY",
        "SEMANTIC_EXTRACTION_UNVERIFIED",
    )


def test_expired_notice_remains_receipt_only_and_does_not_upgrade_expiry() -> None:
    pdf = _synthetic_pdf(
        "公告标题：粉末冶金轴套采购公告\n"
        "发布时间：2026年6月1日 09:00\n"
        "报价截止时间：2026年7月1日 17:00\n"
        "采购内容：烧结轴套",
    )
    with _provider(lambda _request: _pdf_response(pdf)) as provider:
        snapshot = provider.fetch(_request())

    _assert_receipt_only_semantics(snapshot)
    assert "SOURCE_NOTICE_EXPIRED" not in snapshot.reason_codes


def test_plain_machined_bushing_is_not_upgraded_to_powder_metallurgy() -> None:
    pdf = _synthetic_pdf(
        "公告标题：普通轴套采购\n"
        "发布时间：2026年8月1日 09:00\n"
        "截止时间：2026年8月20日 17:00\n"
        "采购内容：45号钢车削机加工轴套",
    )
    with _provider(lambda _request: _pdf_response(pdf)) as provider:
        snapshot = provider.fetch(_request())

    _assert_receipt_only_semantics(snapshot)
    assert "POWDER_METALLURGY_PROCESS_UNKNOWN" in snapshot.reason_codes


def test_bare_responsible_and_supervising_names_never_enter_snapshot_or_semantic_hash() -> None:
    sensitive_text = (
        "项目负责人：李四\n监督人：王五\n公告标题：粉末冶金齿轮采购\n发布时间：2026年8月1日 09:00"
    )
    ordinary_pdf = _synthetic_pdf("普通机加工轴套采购")
    sensitive_pdf = _synthetic_pdf(sensitive_text)

    with _provider(lambda _request: _pdf_response(ordinary_pdf)) as provider:
        ordinary = provider.fetch(_request())
    with _provider(lambda _request: _pdf_response(sensitive_pdf)) as provider:
        sensitive = provider.fetch(_request())

    _assert_receipt_only_semantics(sensitive)
    assert sensitive.sanitized_text == ordinary.sanitized_text
    assert sensitive.sanitized_text_hash == ordinary.sanitized_text_hash
    assert sensitive.fields == ordinary.fields
    assert sensitive.reason_codes == ordinary.reason_codes
    assert sensitive.raw_content_receipt != ordinary.raw_content_receipt

    serialized = sensitive.model_dump_json()
    raw_sha = f"sha256:{hashlib.sha256(sensitive_pdf).hexdigest()}"
    for forbidden in (
        "李四",
        "王五",
        "项目负责人",
        "监督人",
        "粉末冶金齿轮采购",
        "2026年8月1日",
        raw_sha,
    ):
        assert forbidden not in serialized


def test_unreferenced_hidden_stream_cannot_upgrade_or_enter_semantic_projection() -> None:
    visible_text = "采购内容：45号钢车削机加工轴套"
    hidden_text = (
        "公告标题：粉末冶金齿轮采购\n"
        "发布时间：2026年8月1日 09:00\n"
        "投标截止时间：2026年8月20日 17:00\n"
        "项目负责人：李四\n"
        "监督人：王五"
    )
    hidden_pdf = _synthetic_pdf_with_hidden_stream(
        visible_text=visible_text,
        hidden_text=hidden_text,
    )
    visible_only_pdf = _synthetic_pdf(visible_text)

    with _provider(lambda _request: _pdf_response(hidden_pdf)) as provider:
        hidden = provider.fetch(_request())
    with _provider(lambda _request: _pdf_response(visible_only_pdf)) as provider:
        visible_only = provider.fetch(_request())

    _assert_receipt_only_semantics(hidden)
    assert hidden.sanitized_text == visible_only.sanitized_text
    assert hidden.sanitized_text_hash == visible_only.sanitized_text_hash
    assert hidden.fields == visible_only.fields
    assert hidden.reason_codes == visible_only.reason_codes
    assert hidden.raw_content_receipt != visible_only.raw_content_receipt

    serialized = hidden.model_dump_json()
    raw_sha = f"sha256:{hashlib.sha256(hidden_pdf).hexdigest()}"
    for forbidden in (
        "粉末冶金齿轮采购",
        "2026年8月1日",
        "2026年8月20日",
        "李四",
        "王五",
        raw_sha,
    ):
        assert forbidden not in serialized


def test_source_ref_document_hash_roundtrips_and_receipt_key_is_not_serializable() -> None:
    raw_pdf = FIXTURE.read_bytes()
    request = _request()
    with _provider(lambda _request: _pdf_response(raw_pdf)) as provider:
        capabilities_json = provider.capabilities().model_dump_json()
        snapshot = provider.fetch(request)
        assert provider.verify_receipt(snapshot) is True
        assert (
            provider.verify_receipt(
                snapshot.model_copy(update={"provider_receipt_hmac": f"hmac-sha256:{'0' * 64}"})
            )
            is False
        )

    assert snapshot.source_ref_document_hash == request.source_ref_document_hash
    assert snapshot.source_ref_document_hash == SOURCE_REF_DOCUMENT_HASH
    assert snapshot.model_dump(mode="json")["source_ref_document_hash"] == (
        SOURCE_REF_DOCUMENT_HASH
    )

    snapshot_json = snapshot.model_dump_json()
    for serialized in (capabilities_json, snapshot_json):
        assert "receipt_hmac_key" not in serialized
        assert RECEIPT_HMAC_KEY.decode() not in serialized
        assert RECEIPT_HMAC_KEY.hex() not in serialized


@pytest.mark.parametrize(
    ("status_code", "expected_code", "category", "retryable"),
    (
        (
            403,
            "SOURCE_FETCH_LOGIN_OR_AUTH_REQUIRED",
            LiveProviderErrorCategory.AUTHENTICATION,
            False,
        ),
        (429, "SOURCE_FETCH_RATE_LIMITED", LiveProviderErrorCategory.RATE_LIMIT, True),
    ),
)
def test_upstream_403_and_429_are_classified_without_internal_retry(
    status_code: int,
    expected_code: str,
    category: LiveProviderErrorCategory,
    retryable: bool,
) -> None:
    request_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _pdf_response(b"denied", status_code=status_code)

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as raised:
        provider.fetch(_request())

    assert request_count == 1
    assert raised.value.code == expected_code
    assert raised.value.category is category
    assert raised.value.retryable is retryable


@pytest.mark.parametrize(
    ("response", "expected_code"),
    (
        (
            httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"<html>captcha login</html>",
            ),
            "SOURCE_FETCH_LOGIN_OR_CAPTCHA_BLOCKED",
        ),
        (
            httpx.Response(
                302,
                headers={"location": "https://ebid.espic.com.cn/login"},
            ),
            "SOURCE_FETCH_REDIRECT_BLOCKED",
        ),
        (
            httpx.Response(
                200,
                headers={"content-type": "application/pdf", "set-cookie": "sid=secret"},
                content=FIXTURE.read_bytes(),
            ),
            "SOURCE_FETCH_COOKIE_BLOCKED",
        ),
        (
            httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=b"not-a-pdf",
            ),
            "SOURCE_FETCH_PDF_MAGIC_INVALID",
        ),
    ),
)
def test_html_redirect_cookie_and_bad_pdf_fail_closed(
    response: httpx.Response,
    expected_code: str,
) -> None:
    with (
        _provider(lambda _request: response) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())

    assert raised.value.code == expected_code


def test_response_byte_limit_is_enforced_before_parsing() -> None:
    response = httpx.Response(
        200,
        headers={
            "content-type": "application/pdf",
            "content-length": "1025",
        },
        content=b"%PDF-1.4\n%%EOF\n",
    )
    with (
        _provider(
            lambda _request: response,
            max_response_bytes=1024,
        ) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())

    assert raised.value.code == "SOURCE_FETCH_RESPONSE_TOO_LARGE"


def test_pdf_page_limit_is_enforced() -> None:
    pdf = _synthetic_pdf("公告标题：粉末冶金齿轮采购", pages=2)
    with (
        _provider(
            lambda _request: _pdf_response(pdf),
            max_pdf_pages=1,
        ) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())

    assert raised.value.code == "SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED"


def test_constructed_request_cannot_bypass_boundary_validation_or_reach_transport() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _pdf_response(FIXTURE.read_bytes())

    bypass = SourceFetchRequestV1.model_construct(
        request_id="source-fetch-1",
        fetch_attempt_ref="source-fetch-attempt-1",
        provider_binding_ref="source-fetch-provider-binding-1",
        execution_mode=ExecutionMode.DRY_RUN,
        scenario_id="fixture",
        discovery_source_id=DISCOVERY_SOURCE_ID,
        origin_source_id=SPIC_PUBLIC_PDF_SOURCE_ID,
        source_ref="search-source-ref-1",
        source_ref_document_hash=SOURCE_REF_DOCUMENT_HASH,
        source_uri="https://user:pass@ebid.espic.com.cn/private",
        purpose="buyer-evidence-research",
    )
    with _provider(handler) as provider, pytest.raises(LiveProviderError) as raised:
        provider.fetch(bypass)

    assert requests == []
    assert raised.value.code == "SOURCE_FETCH_REQUEST_INVALID"
