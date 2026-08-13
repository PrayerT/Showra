"""Configuration-driven, fail-closed public PDF transport adapter.

The adapter performs one bounded GET to an exact admitted host/path/query
shape.  Its signed receipt proves only which bytes this adapter fetched and
which sanitized text projection it produced.  It deliberately grants no
publisher identity, upstream signature, legal-entity, buyer, or procurement
fact.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from time import monotonic
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import ValidationError
from pypdf import PdfReader
from pypdf import __version__ as PYPDF_VERSION
from pypdf.errors import LimitReachedError, PyPdfError

from .contracts import DataAuthorizationBasis, ExecutionMode, canonical_sha256
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .live_source_fetch_contracts import (
    ADAPTER_FETCH_PROVENANCE_ONLY,
    LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2,
    SourceFetchProviderConfigV2,
    SourceFetchRequestV2,
    SourceFetchRoutePolicyV2,
    SourceFetchSnapshotV2,
    SourcePolicyState,
    SourceProjectionStorageV2,
    SourceSpanPageStatusV2,
    SourceTextSpanV2,
    aware_datetime,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    contains_personal_data_in_url,
    redact_personal_data,
)

OFFICIAL_PUBLIC_DOCUMENT_PROVIDER_VERSION = f"adapter-v2.pypdf-{PYPDF_VERSION}-bounded-projection"
PYPDF_BOUNDED_PROJECTION_VERSION = f"pypdf-{PYPDF_VERSION}-bounded-projection-v1"
BASIC_BOUNDED_PROJECTION_VERSION = "basic-bounded-pdf-projection-v1"

_PDF_PAGE = re.compile(rb"/Type\s*/Page\b")
_PDF_STREAM = re.compile(rb"stream\r?\n(?P<data>.*?)\r?\nendstream", re.DOTALL)
_PDF_TEXT_OBJECT = re.compile(rb"BT(?P<body>.*?)ET", re.DOTALL)
_PDF_TEXT_TOKEN = re.compile(rb"(?P<literal>\((?:\\.|[^\\()])*\))|(?P<hex><(?:[0-9A-Fa-f]\s*)+>)")
_LOGIN_OR_CAPTCHA_HTML = re.compile(
    rb"(?:captcha|login|sign[ -]?in|\xe7\x99\xbb\xe5\xbd\x95|\xe9\xaa\x8c\xe8\xaf\x81\xe7\xa0\x81)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _PdfTextProjection:
    page_count: int
    projected_page_count: int
    page_texts: tuple[tuple[int | None, str], ...]
    parser_version: str
    truncated: bool


def _path_matches_prefix(path: str, prefix: str) -> bool:
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(f"{prefix}/")


def validate_official_public_document_url(
    value: object,
    config: SourceFetchProviderConfigV2,
) -> str:
    """Return the canonical URL when it matches the frozen exact allowlist."""

    if not isinstance(value, str) or not value or len(value) > 2048:
        raise safety_error("OFFICIAL_SOURCE_URL_INVALID", "source URL is invalid")
    if not value.startswith("https://") or any(
        ord(character) <= 32 or ord(character) == 0x7F for character in value
    ):
        raise safety_error("OFFICIAL_SOURCE_URL_INVALID", "source URL is not canonical HTTPS")
    if contains_personal_data_in_url(value):
        raise safety_error(
            "OFFICIAL_SOURCE_URL_PERSONAL_DATA_FORBIDDEN",
            "source URL cannot contain personal data",
        )
    if ";" in value or "\\" in value:
        raise safety_error(
            "OFFICIAL_SOURCE_URL_ENCODING_FORBIDDEN",
            "ambiguous URL form is forbidden",
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise safety_error("OFFICIAL_SOURCE_URL_INVALID", "source authority is invalid") from exc
    hostname = parsed.hostname
    route = next((item for item in config.routes if item.host == hostname), None)
    if (
        parsed.scheme != "https"
        or hostname is None
        or route is None
        or parsed.netloc != hostname
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise safety_error("OFFICIAL_SOURCE_URL_NOT_ALLOWLISTED", "source URL is not allowlisted")
    if (
        not parsed.path.startswith("/")
        or "//" in parsed.path
        or "%" in parsed.path
        or any(segment in {".", ".."} for segment in parsed.path.split("/"))
        or not any(
            _path_matches_prefix(parsed.path, prefix) for prefix in route.allowed_path_prefixes
        )
    ):
        raise safety_error("OFFICIAL_SOURCE_PATH_NOT_ALLOWLISTED", "source path is not allowlisted")

    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise safety_error("OFFICIAL_SOURCE_QUERY_INVALID", "source query is invalid") from exc
    raw_pairs = parsed.query.split("&") if parsed.query else []
    if len(raw_pairs) != len(pairs):
        raise safety_error("OFFICIAL_SOURCE_QUERY_INVALID", "source query is ambiguous")
    keys = tuple(key for key, _value in pairs)
    if len(keys) != len(set(keys)):
        raise safety_error("OFFICIAL_SOURCE_QUERY_DUPLICATE", "source query keys must be unique")
    if any(key not in route.allowed_query_keys for key in keys):
        raise safety_error("OFFICIAL_SOURCE_QUERY_NOT_ALLOWLISTED", "source query key is forbidden")
    for raw_pair, (key, query_value) in zip(raw_pairs, pairs, strict=True):
        raw_key = raw_pair.split("=", 1)[0]
        if "%" in raw_key or "+" in raw_key or not query_value or len(query_value) > 512:
            raise safety_error("OFFICIAL_SOURCE_QUERY_INVALID", "source query is not canonical")
        if contains_personal_data_in_identifier(key) or contains_personal_data_in_identifier(
            query_value
        ):
            raise safety_error(
                "OFFICIAL_SOURCE_QUERY_PERSONAL_DATA_FORBIDDEN",
                "source query cannot contain personal data",
            )

    canonical_query = urlencode(
        sorted(pairs),
        doseq=True,
        safe="-._~",
        quote_via=quote,
    )
    canonical = urlunsplit(("https", hostname, parsed.path, canonical_query, ""))
    if canonical != value:
        raise safety_error("OFFICIAL_SOURCE_URL_NOT_CANONICAL", "source URL must be canonical")
    return canonical


class OfficialPublicDocumentProvider:
    """Read-only public PDF transport with immutable security bindings."""

    _SECURITY_BINDING_ATTRIBUTES = frozenset({"_config", "_receipt_hmac_key", "_client", "_now"})

    def __setattr__(self, name: str, value: object) -> None:
        if (
            getattr(self, "_security_binding_sealed", False)
            and name in self._SECURITY_BINDING_ATTRIBUTES
        ):
            raise AttributeError(f"{name} is immutable after provider construction")
        object.__setattr__(self, name, value)

    def __init__(
        self,
        *,
        provider_id: str,
        origin_source_id: str,
        terms_uri: str,
        terms_content_hash: str,
        source_policy_version: str,
        source_policy_hash: str,
        network_policy_version: str,
        network_policy_hash: str,
        policy_state: SourcePolicyState,
        routes: tuple[SourceFetchRoutePolicyV2, ...],
        receipt_hmac_key: bytes | str,
        receipt_key_id: str,
        receipt_key_version: str,
        provider_version: str = OFFICIAL_PUBLIC_DOCUMENT_PROVIDER_VERSION,
        authorization_basis: DataAuthorizationBasis = DataAuthorizationBasis.PUBLIC_CORPORATE,
        redaction_policy_version: str = "direct-contact-redaction-v1",
        max_response_bytes: int = 2_000_000,
        max_pdf_pages: int = 80,
        max_projection_pages: int = 40,
        max_sanitized_text_bytes: int = 200_000,
        timeout_seconds: int = 30,
        retention_days: int = 30,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        object.__setattr__(self, "_security_binding_sealed", False)
        resolved_key = (
            receipt_hmac_key.encode() if isinstance(receipt_hmac_key, str) else receipt_hmac_key
        )
        if not isinstance(resolved_key, bytes) or len(resolved_key) < 32:
            raise ValueError("receipt_hmac_key must contain at least 32 bytes")
        self._config = SourceFetchProviderConfigV2(
            provider_id=provider_id,
            provider_version=provider_version,
            origin_source_id=origin_source_id,
            execution_mode=ExecutionMode.LIVE,
            authorization_basis=authorization_basis,
            terms_uri=terms_uri,
            terms_content_hash=terms_content_hash,
            source_policy_version=source_policy_version,
            source_policy_hash=source_policy_hash,
            network_policy_version=network_policy_version,
            network_policy_hash=network_policy_hash,
            policy_state=policy_state,
            routes=tuple(sorted(routes, key=lambda item: item.host)),
            allowed_media_types=("application/pdf",),
            redaction_policy_version=redaction_policy_version,
            receipt_key_id=receipt_key_id,
            receipt_key_version=receipt_key_version,
            max_response_bytes=max_response_bytes,
            max_pdf_pages=max_pdf_pages,
            max_projection_pages=max_projection_pages,
            max_sanitized_text_bytes=max_sanitized_text_bytes,
            timeout_seconds=timeout_seconds,
            retention_days=retention_days,
        )
        self._receipt_hmac_key = resolved_key
        self._now = now or (lambda: datetime.now(UTC))
        timeout = httpx.Timeout(
            float(timeout_seconds),
            connect=min(float(timeout_seconds), 10.0),
            read=float(timeout_seconds),
            write=min(float(timeout_seconds), 10.0),
            pool=min(float(timeout_seconds), 10.0),
        )
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "application/pdf",
                "Accept-Encoding": "identity",
                "User-Agent": "ShowraGrowth-OfficialDocumentReadOnly/2.0",
            },
        )
        object.__setattr__(self, "_security_binding_sealed", True)

    def capabilities(self) -> SourceFetchProviderConfigV2:
        return self._config

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OfficialPublicDocumentProvider:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def fetch(self, request: SourceFetchRequestV2) -> SourceFetchSnapshotV2:
        request = self._fully_validated_request(request)
        if self._config.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN:
            raise safety_error("SOURCE_POLICY_UNFROZEN", "source policy must be frozen")
        if request.origin_source_id != self._config.origin_source_id:
            raise input_error("SOURCE_ID_MISMATCH", "request does not match provider source")
        source_uri = validate_official_public_document_url(request.source_uri, self._config)
        raw_pdf = self._get_pdf_once(source_uri)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        return self._build_snapshot(
            request=request,
            source_uri=source_uri,
            captured_at=captured_at,
            raw_pdf=raw_pdf,
        )

    def verify_receipt(self, snapshot: SourceFetchSnapshotV2) -> bool:
        try:
            verified = SourceFetchSnapshotV2.model_validate_json(snapshot.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError):
            return False
        if (
            verified.provider_id != self._config.provider_id
            or verified.provider_version != self._config.provider_version
            or verified.provider_config_hash != self._config.config_hash
            or verified.origin_source_id != self._config.origin_source_id
            or verified.source_policy_hash != self._config.source_policy_hash
            or verified.network_policy_hash != self._config.network_policy_hash
            or verified.receipt_key_id != self._config.receipt_key_id
            or verified.receipt_key_version != self._config.receipt_key_version
        ):
            return False
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-source-fetch-v2\0"
                + verified.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

    @classmethod
    def _fully_validated_request(cls, request: object) -> SourceFetchRequestV2:
        try:
            if isinstance(request, SourceFetchRequestV2):
                payload: object = dict(request.__dict__)
            elif isinstance(request, Mapping):
                payload = dict(request)
            else:
                raise TypeError
            validated = SourceFetchRequestV2.model_validate(payload)
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "SOURCE_FETCH_REQUEST_INVALID",
                "request failed boundary validation",
            ) from None
        pii_projection = (
            {key: value for key, value in payload.items() if key != "source_uri"}
            if isinstance(payload, Mapping)
            else payload
        )
        if any(
            contains_personal_data_in_identifier(item)
            for item in cls._string_values(pii_projection)
        ):
            raise input_error(
                "SOURCE_FETCH_REQUEST_PERSONAL_DATA_FORBIDDEN",
                "request cannot contain personal data",
            )
        return validated

    @classmethod
    def _string_values(cls, value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            return (value,)
        if isinstance(value, Mapping):
            return tuple(
                item
                for key, nested in value.items()
                for item in (*cls._string_values(key), *cls._string_values(nested))
            )
        if isinstance(value, (list, tuple, set, frozenset)):
            return tuple(item for nested in value for item in cls._string_values(nested))
        return ()

    def _get_pdf_once(self, source_uri: str) -> bytes:
        self._client.cookies.clear()
        deadline = monotonic() + self._config.timeout_seconds
        try:
            with self._client.stream("GET", source_uri) as response:
                return self._read_pdf_response(response, deadline=deadline)
        except LiveProviderError:
            raise
        except httpx.InvalidURL:
            raise input_error(
                "OFFICIAL_SOURCE_URL_INVALID",
                "source URL failed HTTP boundary validation",
            ) from None
        except httpx.TimeoutException:
            raise LiveProviderError(
                "SOURCE_FETCH_TIMEOUT",
                "source fetch timed out",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        except httpx.TransportError:
            raise LiveProviderError(
                "SOURCE_FETCH_TRANSPORT_ERROR",
                "source fetch transport failed",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from None
        finally:
            self._client.cookies.clear()

    def _read_pdf_response(self, response: httpx.Response, *, deadline: float) -> bytes:
        status = response.status_code
        if 300 <= status < 400 or response.headers.get("location"):
            raise safety_error("SOURCE_FETCH_REDIRECT_BLOCKED", "source redirect is forbidden")
        if status in {401, 403} or response.headers.get("www-authenticate"):
            raise LiveProviderError(
                "SOURCE_FETCH_LOGIN_OR_AUTH_REQUIRED",
                "source requires login or authorization",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
                status_code=status,
            )
        if status == 429:
            raise LiveProviderError(
                "SOURCE_FETCH_RATE_LIMITED",
                "source rate limited the request",
                category=LiveProviderErrorCategory.RATE_LIMIT,
                retryable=True,
                status_code=status,
            )
        if status >= 500:
            raise LiveProviderError(
                "SOURCE_FETCH_UPSTREAM_TRANSIENT",
                "source returned a transient failure",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
                status_code=status,
            )
        if status != 200:
            raise LiveProviderError(
                "SOURCE_FETCH_UPSTREAM_REJECTED",
                "source rejected the request",
                category=LiveProviderErrorCategory.UPSTREAM_PERMANENT,
                retryable=False,
                status_code=status,
            )
        if response.headers.get_list("set-cookie"):
            raise safety_error("SOURCE_FETCH_COOKIE_BLOCKED", "source attempted to set a cookie")
        if any(
            value.lower() != "identity" for value in response.headers.get_list("content-encoding")
        ):
            raise safety_error(
                "SOURCE_FETCH_CONTENT_ENCODING_BLOCKED",
                "encoded response is forbidden",
            )
        content_types = response.headers.get_list("content-type")
        if len(content_types) != 1:
            raise LiveProviderError(
                "SOURCE_FETCH_CONTENT_TYPE_INVALID",
                "response must declare one PDF media type",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        media_type = content_types[0].split(";", 1)[0].strip().lower()
        if media_type != "application/pdf":
            prefix = self._response_prefix(response, limit=4096)
            if media_type == "text/html" and _LOGIN_OR_CAPTCHA_HTML.search(prefix):
                raise safety_error(
                    "SOURCE_FETCH_LOGIN_OR_CAPTCHA_BLOCKED",
                    "source returned a login or captcha page",
                )
            raise LiveProviderError(
                "SOURCE_FETCH_CONTENT_TYPE_INVALID",
                "response is not a PDF",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                announced = int(content_length)
            except ValueError:
                raise LiveProviderError(
                    "SOURCE_FETCH_CONTENT_LENGTH_INVALID",
                    "content length is invalid",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                ) from None
            if announced < 0 or announced > self._config.max_response_bytes:
                raise safety_error("SOURCE_FETCH_RESPONSE_TOO_LARGE", "PDF exceeds byte limit")
        raw_pdf = bytearray()
        total = 0
        for chunk in response.iter_bytes():
            if monotonic() >= deadline:
                raise LiveProviderError(
                    "SOURCE_FETCH_TOTAL_DEADLINE_EXCEEDED",
                    "source fetch exceeded its total wall-clock deadline",
                    category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                    retryable=True,
                )
            total += len(chunk)
            if total > self._config.max_response_bytes:
                raise safety_error("SOURCE_FETCH_RESPONSE_TOO_LARGE", "PDF exceeds byte limit")
            raw_pdf.extend(chunk)
        raw_pdf_bytes = bytes(raw_pdf)
        if not raw_pdf_bytes.startswith(b"%PDF-") or b"%%EOF" not in raw_pdf_bytes[-1024:]:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_MAGIC_INVALID",
                "body is not a bounded PDF",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return raw_pdf_bytes

    def _build_snapshot(
        self,
        *,
        request: SourceFetchRequestV2,
        source_uri: str,
        captured_at: datetime,
        raw_pdf: bytes,
    ) -> SourceFetchSnapshotV2:
        projection = self._extract_pdf_projection(raw_pdf)
        page_count = projection.page_count
        if page_count < 1:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_PAGE_COUNT_INVALID",
                "PDF has no admitted page objects",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        if page_count > self._config.max_pdf_pages:
            raise safety_error("SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED", "PDF exceeds page limit")
        remaining_bytes = self._config.max_sanitized_text_bytes
        chunks: list[str] = []
        spans: list[SourceTextSpanV2] = []
        current_char_offset = 0
        removed_personal_data_count = 0
        projection_truncated = projection.truncated
        for page_number, extracted in projection.page_texts:
            redacted = redact_personal_data(extracted)
            removed_personal_data_count += redacted.removed_count
            clean = self._normalize_text(redacted.value)
            if not clean:
                continue
            if contains_personal_data(clean):
                raise safety_error(
                    "SOURCE_FETCH_TEXT_REDACTION_FAILED",
                    "safe text projection failed",
                )
            if chunks:
                if remaining_bytes <= 1:
                    projection_truncated = True
                    break
                remaining_bytes -= 1
                current_char_offset += 1
            clean_bytes = clean.encode()
            if len(clean_bytes) > remaining_bytes:
                clean = clean_bytes[:remaining_bytes].decode("utf-8", errors="ignore").rstrip()
                projection_truncated = True
            if not clean:
                break
            start_offset = current_char_offset
            end_offset = start_offset + len(clean)
            span_hash = f"sha256:{hashlib.sha256(clean.encode()).hexdigest()}"
            span_ordinal = len(spans) + 1
            spans.append(
                SourceTextSpanV2(
                    span_ref=(f"span:{span_ordinal}:{span_hash.removeprefix('sha256:')[:24]}"),
                    page_status=(
                        SourceSpanPageStatusV2.SINGLE_PAGE_DOCUMENT
                        if page_count == 1 and page_number == 1
                        else (
                            SourceSpanPageStatusV2.EXACT_PAGE
                            if page_number is not None
                            else SourceSpanPageStatusV2.UNKNOWN
                        )
                    ),
                    page_number=page_number,
                    start_char_offset=start_offset,
                    end_char_offset=end_offset,
                    text_hash=span_hash,
                )
            )
            chunks.append(clean)
            consumed_bytes = len(clean.encode())
            remaining_bytes -= consumed_bytes
            current_char_offset = end_offset
            if consumed_bytes < len(clean_bytes) or remaining_bytes <= 0:
                projection_truncated = True
                break
        sanitized = "\n".join(chunks)
        # Each page is redacted independently so the page-bound spans remain
        # exact.  Recheck the joined projection as well: digits split across a
        # page boundary can otherwise form a phone-like token only after the
        # newline is inserted.  Surface that expected safety rejection as a
        # typed provider error instead of leaking a Pydantic validation error
        # after the network call.
        if not sanitized or not spans or contains_personal_data(sanitized):
            raise safety_error("SOURCE_FETCH_TEXT_REDACTION_FAILED", "safe text projection failed")

        text_hash = f"sha256:{hashlib.sha256(sanitized.encode()).hexdigest()}"
        content_hash = f"sha256:{hashlib.sha256(raw_pdf).hexdigest()}"
        reason_set = {
            "ADAPTER_RECEIPT_NOT_UPSTREAM_SIGNATURE",
            "PDF_TEXT_PROJECTION_NOT_RENDER_VERIFIED",
            "PUBLISHER_IDENTITY_UNVERIFIED",
            "SEMANTIC_EXTRACTION_UNVERIFIED",
            "TRANSPORT_PROVENANCE_ONLY",
        }
        if projection_truncated:
            reason_set.add("PDF_TEXT_PROJECTION_TRUNCATED")
        reasons = tuple(sorted(reason_set))
        payload = {
            "contract_version": LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2,
            "provider_id": self._config.provider_id,
            "provider_version": self._config.provider_version,
            "provider_config_hash": self._config.config_hash,
            "request_id": request.request_id,
            "fetch_attempt_ref": request.fetch_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "discovery_source_id": request.discovery_source_id,
            "origin_source_id": self._config.origin_source_id,
            "source_ref": request.source_ref,
            "source_ref_document_hash": request.source_ref_document_hash,
            "source_uri": source_uri,
            "source_host": urlsplit(source_uri).hostname,
            "execution_mode": ExecutionMode.LIVE,
            "scenario_id": None,
            "evidence_level": ADAPTER_FETCH_PROVENANCE_ONLY,
            "media_type": "application/pdf",
            "authorization_basis": self._config.authorization_basis,
            "terms_content_hash": self._config.terms_content_hash,
            "source_policy_hash": self._config.source_policy_hash,
            "network_policy_hash": self._config.network_policy_hash,
            "policy_state": SourcePolicyState.SOURCE_POLICY_FROZEN,
            "captured_at": captured_at,
            "http_method": "GET",
            "http_status_code": 200,
            "redirect_count": 0,
            "response_bytes": len(raw_pdf),
            "page_count": page_count,
            "projected_page_count": projection.projected_page_count,
            "content_hash": content_hash,
            "raw_content_persisted": False,
            "projection_storage": SourceProjectionStorageV2.INLINE_SANITIZED_TEXT,
            "projection_parser_version": projection.parser_version,
            "projection_truncated": projection_truncated,
            "sanitized_text": sanitized,
            "sanitized_blob_ref": None,
            "sanitized_text_hash": text_hash,
            "text_spans": tuple(spans),
            "persisted_personal_data": False,
            "removed_personal_data_count": removed_personal_data_count,
            "redaction_policy_version": self._config.redaction_policy_version,
            "receipt_key_id": self._config.receipt_key_id,
            "receipt_key_version": self._config.receipt_key_version,
            "receipt_scope": "ADAPTER_FETCH_AND_PROVENANCE_ONLY",
            "publisher_identity_verified": False,
            "upstream_signature_verified": False,
            "semantic_extraction_verified": False,
            "semantic_grants": (),
            "reason_codes": reasons,
        }
        receipt_payload_hash = canonical_sha256(payload)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-source-fetch-v2\0" + receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        signed_payload = {
            **payload,
            "provider_receipt_payload_hash": receipt_payload_hash,
            "provider_receipt_hmac": receipt_hmac,
        }
        return SourceFetchSnapshotV2(
            **signed_payload,
            snapshot_hash=canonical_sha256(signed_payload),
        )

    def _extract_pdf_projection(self, raw_pdf: bytes) -> _PdfTextProjection:
        try:
            reader = PdfReader(BytesIO(raw_pdf), strict=True)
            if reader.is_encrypted:
                raise LiveProviderError(
                    "SOURCE_FETCH_PDF_ENCRYPTED",
                    "encrypted PDFs are outside the public projection policy",
                    category=LiveProviderErrorCategory.AUTHENTICATION,
                    retryable=False,
                )
            page_count = len(reader.pages)
            if page_count < 1:
                raise PyPdfError("PDF contains no pages")
            if page_count > self._config.max_pdf_pages:
                raise safety_error(
                    "SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED",
                    "PDF exceeds page limit",
                )
            projected_page_count = min(page_count, self._config.max_projection_pages)
            page_texts = tuple(
                (index + 1, reader.pages[index].extract_text() or "")
                for index in range(projected_page_count)
            )
            if any(text for _page, text in page_texts):
                return _PdfTextProjection(
                    page_count=page_count,
                    projected_page_count=projected_page_count,
                    page_texts=page_texts,
                    parser_version=PYPDF_BOUNDED_PROJECTION_VERSION,
                    truncated=projected_page_count < page_count,
                )
        except LiveProviderError:
            raise
        except LimitReachedError:
            raise safety_error(
                "SOURCE_FETCH_PDF_RESOURCE_LIMIT_EXCEEDED",
                "PDF parser resource limit was exceeded",
            ) from None
        except (PyPdfError, KeyError, TypeError, ValueError, zlib.error):
            pass

        page_count = len(_PDF_PAGE.findall(raw_pdf))
        if page_count > self._config.max_pdf_pages:
            raise safety_error(
                "SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED",
                "PDF exceeds page limit",
            )
        if page_count < 1 or page_count > self._config.max_projection_pages:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_TEXT_UNSUPPORTED",
                "PDF cannot be projected by the bounded parser",
                category=LiveProviderErrorCategory.NOT_FETCHABLE,
                retryable=False,
            )
        text, truncated = self._extract_basic_pdf_text(raw_pdf)
        return _PdfTextProjection(
            page_count=page_count,
            projected_page_count=page_count,
            page_texts=((1 if page_count == 1 else None, text),),
            parser_version=BASIC_BOUNDED_PROJECTION_VERSION,
            truncated=truncated,
        )

    def _extract_basic_pdf_text(self, raw_pdf: bytes) -> tuple[str, bool]:
        projections = [raw_pdf]
        # Content streams are substantially larger than the final text
        # projection (operators, glyph positioning and embedded maps dominate
        # the decoded bytes).  Keep a hard aggregate ceiling while allowing a
        # realistic PDF enough room to yield the bounded 200 kB projection.
        decoded_budget = self._config.max_sanitized_text_bytes * 8
        decoded_total = 0
        projection_truncated = False
        for match in _PDF_STREAM.finditer(raw_pdf):
            payload = match.group("data")
            try:
                decoded = self._bounded_flate_decode(
                    payload,
                    max_bytes=decoded_budget - decoded_total,
                )
            except LiveProviderError as error:
                if error.code != "SOURCE_FETCH_PDF_STREAM_TOO_LARGE":
                    raise
                projection_truncated = True
                break
            if decoded is None:
                continue
            decoded_total += len(decoded)
            projections.append(decoded)
        fragments: list[str] = []
        fragment_bytes = 0
        fragment_limit_reached = False
        for projection in projections:
            for text_object in _PDF_TEXT_OBJECT.finditer(projection):
                for token in _PDF_TEXT_TOKEN.finditer(text_object.group("body")):
                    decoded = self._decode_pdf_token(token)
                    if decoded:
                        encoded_bytes = len(decoded.encode("utf-8"))
                        if (
                            fragment_bytes + encoded_bytes
                            > self._config.max_sanitized_text_bytes * 2
                        ):
                            projection_truncated = True
                            fragment_limit_reached = True
                            break
                        fragment_bytes += encoded_bytes
                        fragments.append(decoded)
                if fragment_limit_reached:
                    break
            if fragment_limit_reached:
                break
        text = "\n".join(fragments)
        if not text:
            if projection_truncated:
                raise safety_error(
                    "SOURCE_FETCH_PDF_STREAM_TOO_LARGE",
                    "bounded projection ended before any safe text was available",
                )
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_TEXT_UNSUPPORTED",
                "PDF has no text supported by the bounded projector",
                category=LiveProviderErrorCategory.NOT_FETCHABLE,
                retryable=False,
            )
        return text, projection_truncated

    @staticmethod
    def _bounded_flate_decode(payload: bytes, *, max_bytes: int) -> bytes | None:
        if max_bytes <= 0:
            raise safety_error(
                "SOURCE_FETCH_PDF_STREAM_TOO_LARGE",
                "aggregate decoded streams exceed the projection limit",
            )
        decompressor = zlib.decompressobj()
        try:
            decoded = decompressor.decompress(payload, max_bytes + 1)
            if len(decoded) > max_bytes or decompressor.unconsumed_tail:
                raise safety_error(
                    "SOURCE_FETCH_PDF_STREAM_TOO_LARGE",
                    "aggregate decoded streams exceed the projection limit",
                )
            tail = decompressor.flush(max_bytes - len(decoded) + 1)
        except zlib.error:
            return None
        decoded += tail
        if len(decoded) > max_bytes:
            raise safety_error(
                "SOURCE_FETCH_PDF_STREAM_TOO_LARGE",
                "aggregate decoded streams exceed the projection limit",
            )
        return decoded if decompressor.eof else None

    @staticmethod
    def _decode_pdf_token(token: re.Match[bytes]) -> str | None:
        literal = token.group("literal")
        if literal is not None:
            raw = re.sub(rb"\\([\\()])", rb"\1", literal[1:-1])
        else:
            raw_hex = re.sub(rb"\s+", b"", token.group("hex")[1:-1])
            if len(raw_hex) % 2:
                raw_hex += b"0"
            try:
                raw = bytes.fromhex(raw_hex.decode("ascii"))
            except (UnicodeDecodeError, ValueError):
                return None
        encodings = (
            ("utf-16", "utf-8", "latin-1")
            if raw.startswith((b"\xfe\xff", b"\xff\xfe"))
            else (
                "utf-8",
                "latin-1",
            )
        )
        for encoding in encodings:
            try:
                value = raw.decode(encoding)
            except UnicodeDecodeError:
                continue
            if value:
                return value
        return None

    @staticmethod
    def _normalize_text(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value)
        lines = []
        for line in normalized.splitlines():
            clean = " ".join(
                "".join(
                    character
                    for character in line
                    if character in "\t " or not unicodedata.category(character).startswith("C")
                ).split()
            )
            if clean:
                lines.append(clean)
        return "\n".join(lines)

    @staticmethod
    def _response_prefix(response: httpx.Response, *, limit: int) -> bytes:
        try:
            return response.content[:limit]
        except httpx.ResponseNotRead:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                remaining = limit - total
                if remaining <= 0:
                    break
                chunks.append(chunk[:remaining])
                total += min(len(chunk), remaining)
            return b"".join(chunks)
