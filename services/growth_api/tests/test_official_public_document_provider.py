from __future__ import annotations

import hashlib
import zlib
from datetime import UTC, datetime
from io import BytesIO

import httpx
import pytest
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from providers.contracts import ExecutionMode, canonical_sha256
from providers.errors import LiveProviderError, LiveProviderErrorCategory
from providers.live_source_fetch_contracts import (
    ADAPTER_FETCH_PROVENANCE_ONLY,
    LiveSourceFetchProviderV2,
    SourceFetchRequestV2,
    SourceFetchRoutePolicyV2,
    SourceFetchSnapshotV2,
    SourcePolicyState,
    SourceSpanPageStatusV2,
)
from providers.official_public_document import (
    PYPDF_BOUNDED_PROJECTION_VERSION,
    OfficialPublicDocumentProvider,
    validate_official_public_document_url,
)

NOW = datetime(2026, 8, 10, 9, 0, tzinfo=UTC)
TERMS_HASH = f"sha256:{'a' * 64}"
SOURCE_POLICY_HASH = f"sha256:{'b' * 64}"
NETWORK_POLICY_HASH = f"sha256:{'c' * 64}"
SOURCE_REF_DOCUMENT_HASH = f"sha256:{'d' * 64}"
RECEIPT_KEY = b"official-document-test-receipt-key"
SOURCE_URI = "https://docs.example.com/public/reports/annual.pdf?id=annual%20report&lang=zh"


def _pdf(text: str = "Public corporate annual report", *, pages: int = 1) -> bytes:
    page_objects = b"\n".join(
        f"{index + 1} 0 obj<</Type /Page>>endobj".encode() for index in range(pages)
    )
    return (
        b"%PDF-1.4\n"
        + page_objects
        + b"\n99 0 obj<</Length 64>>stream\nBT ("
        + text.encode()
        + b") Tj ET\nendstream\ntrailer<</Root 1 0 R>>\n%%EOF"
    )


def _valid_text_pdf(*page_texts: str) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _response(
    body: bytes,
    *,
    status_code: int = 200,
    content_type: str = "application/pdf",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    merged = {"content-type": content_type}
    merged.update(headers or {})
    return httpx.Response(status_code, headers=merged, content=body)


def _provider(handler, **overrides: object) -> OfficialPublicDocumentProvider:
    values: dict[str, object] = {
        "provider_id": "official-public-document-v2",
        "origin_source_id": "official-public-documents",
        "terms_uri": "https://docs.example.com/terms/",
        "terms_content_hash": TERMS_HASH,
        "source_policy_version": "official-pdf-policy-v2",
        "source_policy_hash": SOURCE_POLICY_HASH,
        "network_policy_version": "live-egress-v1",
        "network_policy_hash": NETWORK_POLICY_HASH,
        "policy_state": SourcePolicyState.SOURCE_POLICY_FROZEN,
        "routes": (
            SourceFetchRoutePolicyV2(
                host="docs.example.com",
                allowed_path_prefixes=("/public/reports/",),
                allowed_query_keys=("id", "lang"),
            ),
            SourceFetchRoutePolicyV2(
                host="filings.example.org",
                allowed_path_prefixes=("/filings",),
                allowed_query_keys=("id",),
            ),
        ),
        "receipt_hmac_key": RECEIPT_KEY,
        "receipt_key_id": "official-doc-key",
        "receipt_key_version": "v1",
        "transport": httpx.MockTransport(handler),
        "now": lambda: NOW,
    }
    values.update(overrides)
    return OfficialPublicDocumentProvider(**values)


def _request(*, source_uri: str = SOURCE_URI) -> SourceFetchRequestV2:
    return SourceFetchRequestV2(
        request_id="source-fetch-v2-request",
        fetch_attempt_ref="source-fetch-v2-attempt",
        provider_binding_ref="source-fetch-v2-binding",
        execution_mode=ExecutionMode.LIVE,
        scenario_id=None,
        discovery_source_id="approved-discovery-provider",
        origin_source_id="official-public-documents",
        source_ref="opaque-source-ref",
        source_ref_document_hash=SOURCE_REF_DOCUMENT_HASH,
        source_uri=source_uri,
        purpose="buyer-evidence-research",
    )


def test_exact_allowlist_fetch_emits_content_projection_and_non_grant_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    requests: list[httpx.Request] = []
    raw_pdf = _pdf()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(raw_pdf)

    with _provider(handler) as provider:
        assert isinstance(provider, LiveSourceFetchProviderV2)
        assert provider._client._trust_env is False
        snapshot = provider.fetch(_request())
        assert provider.verify_receipt(snapshot) is True

    assert len(requests) == 1
    assert str(requests[0].url) == SOURCE_URI
    assert requests[0].headers["accept"] == "application/pdf"
    assert requests[0].headers["accept-encoding"] == "identity"
    assert "authorization" not in requests[0].headers
    assert "cookie" not in requests[0].headers
    assert snapshot.evidence_level == ADAPTER_FETCH_PROVENANCE_ONLY
    assert snapshot.content_hash == f"sha256:{hashlib.sha256(raw_pdf).hexdigest()}"
    assert snapshot.sanitized_text == "Public corporate annual report"
    assert snapshot.text_spans[0].page_status is SourceSpanPageStatusV2.SINGLE_PAGE_DOCUMENT
    assert snapshot.text_spans[0].page_number == 1
    assert snapshot.receipt_scope == "ADAPTER_FETCH_AND_PROVENANCE_ONLY"
    assert snapshot.publisher_identity_verified is False
    assert snapshot.upstream_signature_verified is False
    assert snapshot.semantic_extraction_verified is False
    assert snapshot.semantic_grants == ()
    assert snapshot.raw_content_persisted is False
    assert snapshot.projection_truncated is False
    assert snapshot.persisted_personal_data is False
    assert not hasattr(snapshot, "fields")
    assert not hasattr(snapshot, "buyer_organization")


def test_joined_page_projection_rechecks_cross_page_contact_like_data() -> None:
    raw_pdf = _valid_text_pdf("Corporate appendix code 13", "800000000")

    with (
        _provider(lambda _request: _response(raw_pdf)) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())

    assert raised.value.code == "SOURCE_FETCH_TEXT_REDACTION_FAILED"
    assert raised.value.category is LiveProviderErrorCategory.SAFETY
    assert raised.value.retryable is False


@pytest.mark.parametrize(
    "source_uri",
    (
        SOURCE_URI.replace("https://", "http://"),
        SOURCE_URI.replace("docs.example.com", "evil.example.com"),
        SOURCE_URI.replace("docs.example.com", "sub.docs.example.com"),
        SOURCE_URI.replace("https://", "https://user:pass@"),
        SOURCE_URI.replace("docs.example.com", "docs.example.com:444"),
        f"{SOURCE_URI}#fragment",
        SOURCE_URI.replace("/public/reports/", "/private/"),
        SOURCE_URI.replace("/public/reports/", "/public/reports/../private/"),
        SOURCE_URI.replace("annual.pdf", "annual\x7f.pdf"),
    ),
)
def test_url_allowlist_rejects_host_scheme_credentials_fragment_and_path(
    source_uri: str,
) -> None:
    with (
        _provider(lambda _request: _response(_pdf())) as provider,
        pytest.raises(LiveProviderError),
    ):
        validate_official_public_document_url(source_uri, provider.capabilities())


@pytest.mark.parametrize("host", ("localhost", "127.0.0.1", "[::1]"))
def test_provider_config_rejects_localhost_and_ip_literals(host: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        _provider(
            lambda _request: _response(_pdf()),
            routes=(
                SourceFetchRoutePolicyV2(
                    host=host,
                    allowed_path_prefixes=("/public/",),
                    allowed_query_keys=(),
                ),
            ),
        )


def test_query_allowlist_accepts_canonical_values_and_rejects_pollution() -> None:
    with _provider(lambda _request: _response(_pdf())) as provider:
        config = provider.capabilities()
        assert validate_official_public_document_url(SOURCE_URI, config) == SOURCE_URI
        assert (
            validate_official_public_document_url(
                "https://filings.example.org/filings/report.pdf?id=abc",
                config,
            )
            == "https://filings.example.org/filings/report.pdf?id=abc"
        )
        for forbidden in (
            "https://docs.example.com/public/reports/a.pdf?download=true",
            "https://docs.example.com/public/reports/a.pdf?id=one&id=two",
            "https://docs.example.com/public/reports/a.pdf?%69d=one",
            "https://docs.example.com/public/reports/a.pdf?lang=zh&id=one",
            "https://docs.example.com/public/reports/a.pdf?id=",
            "https://docs.example.com/filings/a.pdf?id=one",
            "https://filings.example.org/public/reports/a.pdf?id=one",
            "https://filings.example.org/filings/a.pdf?lang=zh",
        ):
            with pytest.raises(LiveProviderError):
                validate_official_public_document_url(forbidden, config)


def test_redirect_is_blocked_without_following_location() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(b"", status_code=302, headers={"location": SOURCE_URI})

    with _provider(handler) as provider, pytest.raises(LiveProviderError) as raised:
        provider.fetch(_request())

    assert raised.value.code == "SOURCE_FETCH_REDIRECT_BLOCKED"
    assert raised.value.category is LiveProviderErrorCategory.SAFETY
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("body", "content_type", "expected_code"),
    (
        (_pdf(), "text/plain", "SOURCE_FETCH_CONTENT_TYPE_INVALID"),
        (b"not a pdf", "application/pdf", "SOURCE_FETCH_PDF_MAGIC_INVALID"),
        (
            b"<html>captcha login</html>",
            "text/html",
            "SOURCE_FETCH_LOGIN_OR_CAPTCHA_BLOCKED",
        ),
    ),
)
def test_mime_pdf_magic_and_login_pages_fail_closed(
    body: bytes,
    content_type: str,
    expected_code: str,
) -> None:
    with (
        _provider(lambda _request: _response(body, content_type=content_type)) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == expected_code


def test_response_byte_and_page_limits_are_enforced() -> None:
    with (
        _provider(
            lambda _request: _response(_pdf(), headers={"content-length": "1025"}),
            max_response_bytes=1024,
        ) as provider,
        pytest.raises(LiveProviderError, match="byte limit") as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == "SOURCE_FETCH_RESPONSE_TOO_LARGE"

    with (
        _provider(
            lambda _request: _response(_pdf(pages=2)),
            max_pdf_pages=1,
            max_projection_pages=1,
        ) as provider,
        pytest.raises(LiveProviderError, match="page limit") as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == "SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED"


def test_aggregate_decoded_stream_limit_emits_explicit_bounded_projection() -> None:
    streams = b"\n".join(
        b"stream\n" + zlib.compress(b"BT (" + b"A" * 1000 + b") Tj ET") + b"\nendstream"
        for _index in range(20)
    )
    compressed_pdf = b"%PDF-1.4\n1 0 obj<</Type /Page>>endobj\n" + streams + b"\n%%EOF"
    with _provider(
        lambda _request: _response(compressed_pdf),
        max_sanitized_text_bytes=1024,
    ) as provider:
        snapshot = provider.fetch(_request())

    assert snapshot.projection_truncated is True
    assert "PDF_TEXT_PROJECTION_TRUNCATED" in snapshot.reason_codes
    assert snapshot.semantic_extraction_verified is False
    assert provider.verify_receipt(snapshot) is True


def test_pypdf_projection_keeps_exact_page_spans_and_marks_partial_document() -> None:
    raw_pdf = _valid_text_pdf("Buyer identity", "Procures inner outer rotors")
    with _provider(
        lambda _request: _response(raw_pdf),
        max_pdf_pages=2,
        max_projection_pages=1,
    ) as provider:
        snapshot = provider.fetch(_request())

    assert snapshot.page_count == 2
    assert snapshot.projected_page_count == 1
    assert snapshot.projection_parser_version == PYPDF_BOUNDED_PROJECTION_VERSION
    assert snapshot.projection_truncated is True
    assert snapshot.sanitized_text == "Buyer identity"
    assert len(snapshot.text_spans) == 1
    assert snapshot.text_spans[0].page_status is SourceSpanPageStatusV2.EXACT_PAGE
    assert snapshot.text_spans[0].page_number == 1
    assert provider.verify_receipt(snapshot) is True


def test_oversized_first_stream_without_safe_projection_fails_closed() -> None:
    stream = zlib.compress(b"BT (" + b"A" * 20_000 + b") Tj ET")
    compressed_pdf = (
        b"%PDF-1.4\n1 0 obj<</Type /Page>>endobj\nstream\n" + stream + b"\nendstream\n%%EOF"
    )
    with (
        _provider(
            lambda _request: _response(compressed_pdf),
            max_sanitized_text_bytes=1024,
        ) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == "SOURCE_FETCH_PDF_STREAM_TOO_LARGE"


def test_cookie_response_is_rejected() -> None:
    with (
        _provider(
            lambda _request: _response(_pdf(), headers={"set-cookie": "session=forbidden"})
        ) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == "SOURCE_FETCH_COOKIE_BLOCKED"


def test_receipt_tampering_and_cross_binding_verification_fail() -> None:
    with _provider(lambda _request: _response(_pdf())) as provider:
        snapshot = provider.fetch(_request())
        hmac_tampered_payload = snapshot.model_dump(mode="python")
        hmac_tampered_payload["provider_receipt_hmac"] = f"hmac-sha256:{'0' * 64}"
        hmac_tampered_payload["snapshot_hash"] = canonical_sha256(
            {key: value for key, value in hmac_tampered_payload.items() if key != "snapshot_hash"}
        )
        hmac_tampered = SourceFetchSnapshotV2.model_validate(hmac_tampered_payload)
        assert provider.verify_receipt(hmac_tampered) is False

        payload_tampered = snapshot.model_dump(mode="python")
        payload_tampered["request_id"] = "different-source-fetch-request"
        payload_tampered["provider_receipt_payload_hash"] = canonical_sha256(
            {
                key: value
                for key, value in payload_tampered.items()
                if key
                not in {
                    "provider_receipt_payload_hash",
                    "provider_receipt_hmac",
                    "snapshot_hash",
                }
            }
        )
        payload_tampered["snapshot_hash"] = canonical_sha256(
            {key: value for key, value in payload_tampered.items() if key != "snapshot_hash"}
        )
        resigned_without_key = SourceFetchSnapshotV2.model_validate(payload_tampered)
        assert provider.verify_receipt(resigned_without_key) is False

    with _provider(
        lambda _request: _response(_pdf()),
        receipt_key_version="v2",
    ) as other_binding:
        assert other_binding.verify_receipt(snapshot) is False


def test_v2_snapshot_rejects_blob_mode_and_extra_semantic_reason_codes() -> None:
    with _provider(lambda _request: _response(_pdf())) as provider:
        snapshot = provider.fetch(_request())

    blob_payload = snapshot.model_dump(mode="python")
    blob_payload["projection_storage"] = "SANITIZED_BLOB_REF"
    with pytest.raises(ValidationError):
        SourceFetchSnapshotV2.model_validate(blob_payload)

    extra_reason_payload = snapshot.model_dump(mode="python")
    extra_reason_payload["reason_codes"] = (
        *extra_reason_payload["reason_codes"],
        "BUYER_VERIFIED",
    )
    with pytest.raises(ValidationError, match="unsupported reason"):
        SourceFetchSnapshotV2.model_validate(extra_reason_payload)


def test_unfrozen_policy_blocks_before_network() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(_pdf())

    with (
        _provider(handler, policy_state=SourcePolicyState.SOURCE_POLICY_UNFROZEN) as provider,
        pytest.raises(LiveProviderError) as raised,
    ):
        provider.fetch(_request())
    assert raised.value.code == "SOURCE_POLICY_UNFROZEN"
    assert requests == []
