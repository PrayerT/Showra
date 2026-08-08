"""Fail-closed origin fetcher for one public SPIC PDF route.

This adapter has no discovery behavior and no generic web-fetch capability.
It admits one exact host/path/query shape, performs one bounded GET without
redirects, cookies, ambient proxies, or internal retries, and emits only a
redacted structured snapshot.  The default parser intentionally supports a
small, auditable PDF text subset; unsupported encodings fail closed instead of
being guessed or sent to OCR/model services.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
import zlib
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import ValidationError

from .contracts import DataAuthorizationBasis, ExecutionMode, canonical_sha256
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .live_source_fetch_contracts import (
    LIVE_SOURCE_FETCH_CONTRACT_VERSION,
    ORIGIN_FETCH_RECEIPT,
    ManufacturingProcessStatus,
    SourceDocumentFieldsV1,
    SourceExpiryStatus,
    SourceFetchProviderConfigV1,
    SourceFetchRequestV1,
    SourceFetchSnapshotV1,
    SourcePolicyState,
    SourcePublicationTimeStatus,
    aware_datetime,
)
from .pii_safety import (
    contains_personal_data,
    contains_personal_data_in_identifier,
    redact_personal_data,
)

SPIC_PUBLIC_PDF_PROVIDER_ID = "spic-public-pdf-v1"
SPIC_PUBLIC_PDF_PROVIDER_VERSION = "adapter-v1.basic-pdf-text"
SPIC_PUBLIC_PDF_SOURCE_ID = "spic-ebid-public-pdf"
SPIC_PUBLIC_PDF_HOST = "ebid.espic.com.cn"
SPIC_PUBLIC_PDF_PATH = (
    "/bidprocurement/datacenter-cebpubserver/cebpubserver/"
    "dataCeboubServerCommonController/openFileById"
)

_DOCUMENT_ID = re.compile(r"^[a-f0-9]{32}$")
_PDF_PAGE = re.compile(rb"/Type\s*/Page\b")
_PDF_STREAM = re.compile(rb"stream\r?\n(?P<data>.*?)\r?\nendstream", re.DOTALL)
_PDF_TEXT_OBJECT = re.compile(rb"BT(?P<body>.*?)ET", re.DOTALL)
_PDF_TEXT_TOKEN = re.compile(rb"(?P<literal>\((?:\\.|[^\\()])*\))|(?P<hex><(?:[0-9A-Fa-f]\s*)+>)")
_PDF_SHOW_OPERATION = re.compile(
    rb"(?P<single>(?:\((?:\\.|[^\\()])*\)|<(?:[0-9A-Fa-f]\s*)+>))"
    rb"\s*(?:Tj|'|\")|\[(?P<array>.*?)\]\s*TJ",
    re.DOTALL,
)
_POWDER_METALLURGY = re.compile(
    r"(?:粉末冶金|粉末(?:压制|成形|烧结)|烧结(?:齿轮|零件|制品|轴套)|"
    r"powder\s+metallurgy|powder[- ]pressed|sintered\s+(?:gear|part|bushing))",
    re.IGNORECASE,
)
_NEGATED_POWDER_METALLURGY = re.compile(
    r"(?:非|不是|不采用|不属于)\s*粉末冶金|not\s+(?:made\s+by\s+)?powder\s+metallurgy",
    re.IGNORECASE,
)
_LOGIN_OR_CAPTCHA_HTML = re.compile(
    rb"(?:captcha|login|sign[ -]?in|\xe7\x99\xbb\xe5\xbd\x95|\xe9\xaa\x8c\xe8\xaf\x81\xe7\xa0\x81)",
    re.IGNORECASE,
)
_DATE_VALUE = (
    r"(?P<year>20\d{2})\s*(?:年|[-/.])\s*(?P<month>1[0-2]|0?[1-9])\s*"
    r"(?:月|[-/.])\s*(?P<day>3[01]|[12]\d|0?[1-9])(?!\d)\s*(?:日)?"
    r"(?:\s*[T ]?\s*(?P<hour>2[0-3]|[01]?\d)\s*(?:时|:)\s*"
    r"(?P<minute>[0-5]\d|\d)\s*(?:分|:(?P<second>[0-5]\d|\d))?\s*(?:秒)?)?"
)
_SOURCE_TIMEZONE = timezone(timedelta(hours=8))
_MAX_SNAPSHOT_TEXT_CHARS = 100_000


def validate_spic_public_pdf_url(value: object) -> tuple[str, str]:
    """Return ``(canonical_url, document_id)`` for the sole admitted route."""

    if not isinstance(value, str) or not value or len(value) > 2048:
        raise safety_error("SPIC_SOURCE_URL_INVALID", "source URL is invalid")
    if not value.startswith("https://") or any(ord(character) <= 32 for character in value):
        raise safety_error("SPIC_SOURCE_URL_INVALID", "source URL is not canonical HTTPS")
    if "%" in value or "+" in value or ";" in value:
        raise safety_error(
            "SPIC_SOURCE_URL_ENCODING_FORBIDDEN",
            "encoded or alternate query forms are forbidden",
        )
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise safety_error("SPIC_SOURCE_URL_INVALID", "source URL authority is invalid") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != SPIC_PUBLIC_PDF_HOST
        or parsed.netloc != SPIC_PUBLIC_PDF_HOST
        or port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.path != SPIC_PUBLIC_PDF_PATH
    ):
        raise safety_error("SPIC_SOURCE_URL_NOT_ALLOWLISTED", "source URL is not allowlisted")

    try:
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise safety_error("SPIC_SOURCE_QUERY_INVALID", "source query is invalid") from exc
    keys = tuple(key for key, _value in pairs)
    if len(keys) != len(set(keys)):
        raise safety_error("SPIC_SOURCE_QUERY_DUPLICATE", "source query keys must be unique")
    values = dict(pairs)
    expected_keys = {"id", "fileType"}
    if "page" in values:
        expected_keys.add("page")
    if set(values) != expected_keys:
        raise safety_error("SPIC_SOURCE_QUERY_INVALID", "source query contains forbidden keys")
    document_id = values["id"]
    if _DOCUMENT_ID.fullmatch(document_id) is None:
        raise safety_error("SPIC_SOURCE_DOCUMENT_ID_INVALID", "source document ID is invalid")
    if values["fileType"] not in {"2", "3"}:
        raise safety_error("SPIC_SOURCE_FILE_TYPE_INVALID", "source fileType is not allowlisted")
    if "page" in values and values["page"] != "1":
        raise safety_error("SPIC_SOURCE_PAGE_INVALID", "only page=1 is allowlisted")

    canonical_query: list[tuple[str, str]] = [
        ("id", document_id),
        ("fileType", values["fileType"]),
    ]
    if "page" in values:
        canonical_query.append(("page", "1"))
    canonical = urlunsplit(
        ("https", SPIC_PUBLIC_PDF_HOST, SPIC_PUBLIC_PDF_PATH, urlencode(canonical_query), "")
    )
    return canonical, document_id


class SpicPublicPdfProvider:
    """One-route, read-only SPIC origin-document adapter.

    Receipt HMACs prove only that this configured internal adapter produced the
    frozen receipt.  They are not an upstream SPIC signature and do not prove
    the publisher's native authenticity or protect against a compromised
    adapter that holds the symmetric receipt key.
    """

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
        terms_uri: str,
        terms_content_hash: str,
        source_policy_version: str,
        source_policy_hash: str,
        network_policy_version: str,
        network_policy_hash: str,
        policy_state: SourcePolicyState,
        receipt_hmac_key: bytes | str,
        receipt_key_id: str,
        receipt_key_version: str,
        authorization_basis: Literal[DataAuthorizationBasis.PUBLIC_CORPORATE] = (
            DataAuthorizationBasis.PUBLIC_CORPORATE
        ),
        redaction_policy_version: str = "direct-contact-redaction-v1",
        max_response_bytes: int = 2_000_000,
        max_pdf_pages: int = 40,
        max_extracted_text_bytes: int = 200_000,
        timeout_seconds: int = 30,
        retention_days: int = 30,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        object.__setattr__(self, "_security_binding_sealed", False)
        resolved_receipt_hmac_key = (
            receipt_hmac_key.encode("utf-8")
            if isinstance(receipt_hmac_key, str)
            else receipt_hmac_key
        )
        if not isinstance(resolved_receipt_hmac_key, bytes) or len(resolved_receipt_hmac_key) < 32:
            raise ValueError("receipt_hmac_key must contain at least 32 bytes")
        self._config = SourceFetchProviderConfigV1(
            provider_id=SPIC_PUBLIC_PDF_PROVIDER_ID,
            provider_version=SPIC_PUBLIC_PDF_PROVIDER_VERSION,
            origin_source_id=SPIC_PUBLIC_PDF_SOURCE_ID,
            execution_mode=ExecutionMode.LIVE,
            authorization_basis=authorization_basis,
            terms_uri=terms_uri,
            terms_content_hash=terms_content_hash,
            source_policy_version=source_policy_version,
            source_policy_hash=source_policy_hash,
            network_policy_version=network_policy_version,
            network_policy_hash=network_policy_hash,
            policy_state=policy_state,
            allowed_host=SPIC_PUBLIC_PDF_HOST,
            allowed_path=SPIC_PUBLIC_PDF_PATH,
            allowed_file_types=("2", "3"),
            requires_login=False,
            requires_captcha=False,
            accepts_cookies=False,
            follows_redirects=False,
            internal_retries=0,
            customer_side_effects=False,
            persisted_personal_data=False,
            persists_raw_pdf=False,
            redaction_policy_version=redaction_policy_version,
            receipt_key_id=receipt_key_id,
            receipt_key_version=receipt_key_version,
            max_response_bytes=max_response_bytes,
            max_pdf_pages=max_pdf_pages,
            max_extracted_text_bytes=max_extracted_text_bytes,
            timeout_seconds=timeout_seconds,
            retention_days=retention_days,
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._receipt_hmac_key = resolved_receipt_hmac_key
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
                "User-Agent": "ShowraGrowth-LiveShadowReadOnly/1.0",
            },
        )
        object.__setattr__(self, "_security_binding_sealed", True)

    def capabilities(self) -> SourceFetchProviderConfigV1:
        return self._config

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> SpicPublicPdfProvider:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def fetch(self, request: SourceFetchRequestV1) -> SourceFetchSnapshotV1:
        request = self._fully_validated_request(request)
        if self._config.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN:
            raise safety_error(
                "SOURCE_POLICY_UNFROZEN",
                "origin fetch is blocked until the source policy is frozen",
            )
        if request.origin_source_id != self._config.origin_source_id:
            raise input_error("SOURCE_ID_MISMATCH", "source request does not match provider source")
        source_uri, document_id = validate_spic_public_pdf_url(request.source_uri)
        if source_uri != request.source_uri:
            raise input_error(
                "SOURCE_URI_NOT_CANONICAL",
                "source request URI must already use the canonical allowlisted form",
            )
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        raw_pdf = self._get_pdf_once(source_uri)
        return self._build_snapshot(
            request=request,
            source_uri=source_uri,
            document_id=document_id,
            captured_at=captured_at,
            raw_pdf=raw_pdf,
        )

    def verify_receipt(self, snapshot: SourceFetchSnapshotV1) -> bool:
        """Verify internal adapter provenance against this immutable binding."""

        try:
            verified = SourceFetchSnapshotV1.model_validate_json(snapshot.model_dump_json())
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
                verified.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, verified.provider_receipt_hmac)

    @classmethod
    def _fully_validated_request(cls, request: object) -> SourceFetchRequestV1:
        try:
            if isinstance(request, SourceFetchRequestV1):
                payload: object = dict(request.__dict__)
            elif isinstance(request, Mapping):
                payload = dict(request)
            else:
                raise TypeError("request must be a SourceFetchRequestV1 or mapping")
            validated = SourceFetchRequestV1.model_validate(payload)
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "SOURCE_FETCH_REQUEST_INVALID",
                "source fetch request failed complete boundary validation",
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
                "source fetch request cannot contain personal data",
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
        try:
            with self._client.stream("GET", source_uri) as response:
                return self._read_pdf_response(response)
        except LiveProviderError:
            raise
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

    def _read_pdf_response(self, response: httpx.Response) -> bytes:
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
        encodings = response.headers.get_list("content-encoding")
        if encodings and any(value.lower() != "identity" for value in encodings):
            raise safety_error(
                "SOURCE_FETCH_CONTENT_ENCODING_BLOCKED",
                "encoded HTTP responses are forbidden",
            )
        content_types = response.headers.get_list("content-type")
        if len(content_types) != 1:
            raise LiveProviderError(
                "SOURCE_FETCH_CONTENT_TYPE_INVALID",
                "source response must declare one PDF content type",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        media_type = content_types[0].split(";", 1)[0].strip().lower()
        if media_type != "application/pdf":
            body_prefix = self._response_prefix(response, limit=4096)
            if media_type == "text/html" and _LOGIN_OR_CAPTCHA_HTML.search(body_prefix):
                raise safety_error(
                    "SOURCE_FETCH_LOGIN_OR_CAPTCHA_BLOCKED",
                    "source returned a login or captcha page",
                )
            raise LiveProviderError(
                "SOURCE_FETCH_CONTENT_TYPE_INVALID",
                "source response is not a PDF",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )

        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                announced_length = int(content_length)
            except ValueError:
                raise LiveProviderError(
                    "SOURCE_FETCH_CONTENT_LENGTH_INVALID",
                    "source content length is invalid",
                    category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                    retryable=False,
                ) from None
            if announced_length < 0 or announced_length > self._config.max_response_bytes:
                raise safety_error(
                    "SOURCE_FETCH_RESPONSE_TOO_LARGE",
                    "source PDF exceeds the response-size policy",
                )

        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > self._config.max_response_bytes:
                raise safety_error(
                    "SOURCE_FETCH_RESPONSE_TOO_LARGE",
                    "source PDF exceeds the response-size policy",
                )
            chunks.append(chunk)
        raw_pdf = b"".join(chunks)
        if not raw_pdf.startswith(b"%PDF-") or b"%%EOF" not in raw_pdf[-1024:]:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_MAGIC_INVALID",
                "source body is not a bounded PDF document",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return raw_pdf

    def _build_snapshot(
        self,
        *,
        request: SourceFetchRequestV1,
        source_uri: str,
        document_id: str,
        captured_at: datetime,
        raw_pdf: bytes,
    ) -> SourceFetchSnapshotV1:
        page_count = len(_PDF_PAGE.findall(raw_pdf))
        if page_count < 1:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_PAGE_COUNT_INVALID",
                "source PDF has no admitted page objects",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        if page_count > self._config.max_pdf_pages:
            raise safety_error(
                "SOURCE_FETCH_PDF_PAGE_LIMIT_EXCEEDED",
                "source PDF exceeds the page-count policy",
            )
        extracted = self._extract_pdf_text(raw_pdf)
        _redacted_text, removed_personal_data_count = self._redact_extracted_text(extracted)
        # The bounded parser is intentionally not a truth extractor.  It does
        # not yet prove page-tree visibility, PDF signature validity, or that a
        # text token belongs to the rendered notice.  Persist only this static,
        # non-source-derived statement until a verified parser is admitted.
        sanitized = (
            "SPIC origin PDF fetched; semantic extraction withheld pending "
            "verified page-tree and signature validation."
        )
        reason_codes = {
            "EXPIRY_NOT_EXPLICIT_IN_BODY",
            "POWDER_METALLURGY_PROCESS_UNKNOWN",
            "PUBLISHED_AT_NOT_EXPLICIT_IN_BODY",
            "SEMANTIC_EXTRACTION_UNVERIFIED",
        }
        fields = SourceDocumentFieldsV1(
            notice_title=None,
            buyer_organization=None,
            procurement_subject=None,
            published_at=None,
            publication_time_status=SourcePublicationTimeStatus.UNKNOWN,
            expires_at=None,
            expiry_status=SourceExpiryStatus.UNKNOWN,
            manufacturing_process_status=ManufacturingProcessStatus.UNKNOWN,
        )
        raw_receipt = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-origin-pdf-v1\0"
                + request.provider_binding_ref.encode("utf-8")
                + b"\0"
                + raw_pdf,
                hashlib.sha256,
            ).hexdigest()
        )
        text_hash = f"sha256:{hashlib.sha256(sanitized.encode()).hexdigest()}"
        payload = {
            "contract_version": LIVE_SOURCE_FETCH_CONTRACT_VERSION,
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
            "document_id": document_id,
            "source_uri": source_uri,
            "execution_mode": ExecutionMode.LIVE,
            "scenario_id": None,
            "evidence_level": ORIGIN_FETCH_RECEIPT,
            "media_type": "application/pdf",
            "authorization_basis": self._config.authorization_basis,
            "terms_content_hash": self._config.terms_content_hash,
            "source_policy_hash": self._config.source_policy_hash,
            "network_policy_hash": self._config.network_policy_hash,
            "policy_state": SourcePolicyState.SOURCE_POLICY_FROZEN,
            "captured_at": captured_at,
            "page_count": page_count,
            "raw_content_receipt": raw_receipt,
            "raw_pdf_persisted": False,
            "sanitized_text": sanitized,
            "sanitized_text_hash": text_hash,
            "persisted_personal_data": False,
            "removed_personal_data_count": removed_personal_data_count,
            "redaction_policy_version": self._config.redaction_policy_version,
            "receipt_key_id": self._config.receipt_key_id,
            "receipt_key_version": self._config.receipt_key_version,
            "semantic_extraction_verified": False,
            "fields": fields,
            "reason_codes": tuple(sorted(reason_codes)),
        }
        provider_receipt_payload_hash = canonical_sha256(payload)
        provider_receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        signed_payload = {
            **payload,
            "provider_receipt_payload_hash": provider_receipt_payload_hash,
            "provider_receipt_hmac": provider_receipt_hmac,
        }
        return SourceFetchSnapshotV1(
            **signed_payload,
            snapshot_hash=canonical_sha256(signed_payload),
        )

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
                if total >= limit:
                    break
            return b"".join(chunks)

    def _extract_pdf_text(self, raw_pdf: bytes) -> str:
        streams: list[bytes] = []
        extracted_bytes = 0
        for match in _PDF_STREAM.finditer(raw_pdf):
            stream = match.group("data")
            dictionary_prefix = raw_pdf[max(0, match.start() - 1024) : match.start()]
            if b"/FlateDecode" in dictionary_prefix:
                stream = self._bounded_flate_decode(stream)
            extracted_bytes += len(stream)
            if extracted_bytes > self._config.max_extracted_text_bytes:
                raise safety_error(
                    "SOURCE_FETCH_PDF_TEXT_LIMIT_EXCEEDED",
                    "source PDF text streams exceed the extraction policy",
                )
            streams.append(stream)

        text_parts: list[str] = []
        for stream in streams:
            for text_object in _PDF_TEXT_OBJECT.finditer(stream):
                for operation in _PDF_SHOW_OPERATION.finditer(text_object.group("body")):
                    operand = operation.group("single") or operation.group("array") or b""
                    for token in _PDF_TEXT_TOKEN.finditer(operand):
                        text = self._decode_pdf_text_token(token)
                        if text:
                            text_parts.append(text)
        extracted = "\n".join(text_parts)
        if not extracted.strip():
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_TEXT_UNEXTRACTABLE",
                "source PDF text is unavailable in the admitted parser subset",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            )
        return extracted

    @classmethod
    def _decode_pdf_text_token(cls, token: re.Match[bytes]) -> str | None:
        raw_token = token.group(0)
        if token.group("hex") is not None:
            packed = re.sub(rb"\s+", b"", raw_token[1:-1])
            if len(packed) % 2:
                return None
            try:
                decoded_bytes = bytes.fromhex(packed.decode("ascii"))
            except ValueError:
                return None
        else:
            decoded_bytes = cls._decode_pdf_literal(raw_token[1:-1])
        return cls._decode_pdf_text_bytes(decoded_bytes)

    def _bounded_flate_decode(self, payload: bytes) -> bytes:
        decoder = zlib.decompressobj()
        limit = self._config.max_extracted_text_bytes
        try:
            output = decoder.decompress(payload, limit + 1)
            if len(output) > limit or decoder.unconsumed_tail:
                raise safety_error(
                    "SOURCE_FETCH_PDF_TEXT_LIMIT_EXCEEDED",
                    "compressed PDF text exceeds the extraction policy",
                )
            output += decoder.flush(limit + 1 - len(output))
        except zlib.error:
            raise LiveProviderError(
                "SOURCE_FETCH_PDF_STREAM_INVALID",
                "source PDF contains an invalid compressed stream",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from None
        if len(output) > limit:
            raise safety_error(
                "SOURCE_FETCH_PDF_TEXT_LIMIT_EXCEEDED",
                "compressed PDF text exceeds the extraction policy",
            )
        return output

    @staticmethod
    def _decode_pdf_literal(value: bytes) -> bytes:
        output = bytearray()
        index = 0
        escapes = {
            ord("n"): b"\n",
            ord("r"): b"\r",
            ord("t"): b"\t",
            ord("b"): b"\b",
            ord("f"): b"\f",
            ord("("): b"(",
            ord(")"): b")",
            ord("\\"): b"\\",
        }
        while index < len(value):
            byte = value[index]
            if byte != ord("\\"):
                output.append(byte)
                index += 1
                continue
            index += 1
            if index >= len(value):
                break
            escaped = value[index]
            if escaped in escapes:
                output.extend(escapes[escaped])
                index += 1
                continue
            if ord("0") <= escaped <= ord("7"):
                end = index + 1
                while end < min(index + 3, len(value)) and ord("0") <= value[end] <= ord("7"):
                    end += 1
                output.append(int(value[index:end], 8))
                index = end
                continue
            if escaped in (ord("\r"), ord("\n")):
                if (
                    escaped == ord("\r")
                    and index + 1 < len(value)
                    and value[index + 1] == ord("\n")
                ):
                    index += 1
                index += 1
                continue
            output.append(escaped)
            index += 1
        return bytes(output)

    @staticmethod
    def _decode_pdf_text_bytes(value: bytes) -> str | None:
        candidates: tuple[str, ...]
        if value.startswith(b"\xfe\xff"):
            candidates = ("utf-16-be",)
            value = value[2:]
        elif value.startswith(b"\xff\xfe"):
            candidates = ("utf-16-le",)
            value = value[2:]
        else:
            candidates = ("utf-8", "gb18030")
        for encoding in candidates:
            try:
                return value.decode(encoding)
            except UnicodeDecodeError:
                continue
        return None

    @staticmethod
    def _normalize_snapshot_text(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).replace("\r\n", "\n").replace("\r", "\n")
        lines = []
        for raw_line in value.splitlines():
            line = " ".join(raw_line.split()).strip()
            if line:
                lines.append(line)
        return "\n".join(lines)

    @staticmethod
    def _redact_extracted_text(value: str) -> tuple[str, int]:
        """Redact line-by-line so labels remain structurally extractable.

        The shared PII normalizer deliberately strips control characters,
        including newlines.  Preserving only the pre-existing line boundaries
        here does not preserve personal data and prevents adjacent labelled
        fields from becoming an ambiguous single line.
        """

        lines: list[str] = []
        removed_count = 0
        for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            redaction = redact_personal_data(line)
            lines.append(redaction.value)
            removed_count += redaction.removed_count
        return "\n".join(lines), removed_count

    @classmethod
    def _extract_labeled_datetime(
        cls,
        text: str,
        *,
        labels: tuple[str, ...],
    ) -> tuple[datetime | None, bool]:
        label_pattern = "|".join(
            re.escape(label) for label in sorted(labels, key=len, reverse=True)
        )
        pattern = re.compile(rf"(?:^|\n)(?:{label_pattern})\s*[:：]\s*{_DATE_VALUE}")
        parsed: list[datetime] = []
        invalid = False
        for match in pattern.finditer(text):
            try:
                parsed.append(
                    datetime(
                        int(match.group("year")),
                        int(match.group("month")),
                        int(match.group("day")),
                        int(match.group("hour") or 0),
                        int(match.group("minute") or 0),
                        int(match.group("second") or 0),
                        tzinfo=_SOURCE_TIMEZONE,
                    )
                )
            except ValueError:
                invalid = True
        unique = tuple(dict.fromkeys(parsed))
        if invalid or len(unique) > 1:
            return None, True
        return (unique[0], False) if unique else (None, False)

    @staticmethod
    def _field(
        text: str,
        labels: tuple[str, ...],
        *,
        fallback_first_line: bool = False,
    ) -> str | None:
        label_pattern = "|".join(
            re.escape(label) for label in sorted(labels, key=len, reverse=True)
        )
        match = re.search(rf"(?:^|\n)(?:{label_pattern})\s*[:：]\s*([^\n]{{1,500}})", text)
        value = match.group(1).strip() if match else None
        if value is None and fallback_first_line:
            value = text.split("\n", 1)[0].strip()[:500]
        if not value or "[已移除个人数据]" in value or contains_personal_data(value):
            return None
        return value[:500]

    @staticmethod
    def _process_status(text: str) -> ManufacturingProcessStatus:
        without_negations = _NEGATED_POWDER_METALLURGY.sub(" ", text)
        if _POWDER_METALLURGY.search(without_negations):
            return ManufacturingProcessStatus.EXPLICIT_POWDER_METALLURGY
        return ManufacturingProcessStatus.UNKNOWN


assert isinstance(SpicPublicPdfProvider, type)
assert ORIGIN_FETCH_RECEIPT == "ORIGIN_FETCH_RECEIPT"
