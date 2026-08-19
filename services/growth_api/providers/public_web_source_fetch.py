"""Configuration-driven canonical SourceFetch adapter for public HTML pages.

The adapter performs one bounded, DNS-pinned HTTPS GET against a frozen route
allowlist.  It stores only a redacted text projection and a signed provenance
receipt; it grants no legal-entity, buyer, channel, or sending fact.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from .contracts import ExecutionMode, canonical_sha256
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error
from .live_source_fetch_contracts import (
    ADAPTER_FETCH_PROVENANCE_ONLY,
    LIVE_SOURCE_FETCH_CONTRACT_VERSION_V2,
    SourceFetchProviderConfigV2,
    SourceFetchRequestV2,
    SourceFetchSnapshotV2,
    SourcePolicyState,
    SourceProjectionStorageV2,
    SourceSpanPageStatusV2,
    SourceTextSpanV2,
    aware_datetime,
)
from .network_egress import build_pinned_httpx_transport
from .official_public_document import validate_official_public_document_url
from .pii_safety import contains_personal_data, redact_personal_data

PUBLIC_WEB_SOURCE_FETCH_PROVIDER_VERSION = "adapter-v2.bounded-html-projection-v1"
PUBLIC_WEB_HTML_PROJECTION_VERSION = "stdlib-html-text-projection-v1"
PUBLIC_WEB_FETCH_TERMS_URI = "https://www.yisuitec.com/growth/public-corporate-research"
PUBLIC_WEB_FETCH_TERMS_DOCUMENT = {
    "schema_version": "showra.growth.public-company-read.v1",
    "purpose": "public-corporate-research",
    "requires_login": False,
    "requires_captcha": False,
    "customer_side_effects": False,
    "persisted_personal_data": False,
}
PUBLIC_WEB_FETCH_TERMS_HASH = canonical_sha256(PUBLIC_WEB_FETCH_TERMS_DOCUMENT)

_LOGIN_OR_CAPTCHA = re.compile(
    r"(?:captcha|验证码|请先?登录|登录后(?:继续|查看)|"
    r"sign[ -]?in to continue|log[ -]?in to continue)",
    re.IGNORECASE,
)
_WHITESPACE = re.compile(r"\s+")


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, _attrs) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript", "svg"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            clean = _WHITESPACE.sub(" ", data).strip()
            if clean:
                self.chunks.append(clean)


class PublicWebSourceFetchProvider:
    """One read-only HTML fetcher whose complete security config is immutable."""

    def __init__(
        self,
        *,
        config: SourceFetchProviderConfigV2,
        receipt_hmac_key: bytes | str,
        transport: httpx.BaseTransport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if config.allowed_media_types != ("text/html",):
            raise ValueError("public web SourceFetch requires text/html only")
        resolved_key = (
            receipt_hmac_key.encode() if isinstance(receipt_hmac_key, str) else receipt_hmac_key
        )
        if not isinstance(resolved_key, bytes) or len(resolved_key) < 32:
            raise ValueError("receipt_hmac_key must contain at least 32 bytes")
        self._config = SourceFetchProviderConfigV2.model_validate(config.model_dump(mode="python"))
        self._receipt_hmac_key = resolved_key
        self._now = now or (lambda: datetime.now(UTC))
        timeout = httpx.Timeout(
            float(config.timeout_seconds),
            connect=min(float(config.timeout_seconds), 10.0),
            read=float(config.timeout_seconds),
            write=min(float(config.timeout_seconds), 10.0),
            pool=min(float(config.timeout_seconds), 10.0),
        )
        self._client = httpx.Client(
            transport=transport or build_pinned_httpx_transport(),
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "text/html",
                "Accept-Encoding": "identity",
                "User-Agent": "ShowraGrowth-PublicCorporateReadOnly/1.0",
            },
        )

    def capabilities(self) -> SourceFetchProviderConfigV2:
        return self._config

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PublicWebSourceFetchProvider:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def fetch(self, request: SourceFetchRequestV2) -> SourceFetchSnapshotV2:
        request = self._validated_request(request)
        if self._config.policy_state is not SourcePolicyState.SOURCE_POLICY_FROZEN:
            raise safety_error("SOURCE_POLICY_UNFROZEN", "source policy must be frozen")
        if request.origin_source_id != self._config.origin_source_id:
            raise input_error("SOURCE_ID_MISMATCH", "request does not match provider source")
        source_uri = validate_official_public_document_url(request.source_uri, self._config)
        raw_html = self._get_html_once(source_uri)
        captured_at = aware_datetime(self._now()).astimezone(UTC)
        return self._build_snapshot(
            request=request,
            source_uri=source_uri,
            captured_at=captured_at,
            raw_html=raw_html,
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
            or verified.media_type != "text/html"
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

    @staticmethod
    def _validated_request(request: object) -> SourceFetchRequestV2:
        try:
            payload = (
                dict(request.__dict__) if isinstance(request, SourceFetchRequestV2) else request
            )
            if not isinstance(payload, Mapping):
                raise TypeError
            return SourceFetchRequestV2.model_validate(dict(payload))
        except (AttributeError, TypeError, ValueError, ValidationError):
            raise input_error(
                "SOURCE_FETCH_REQUEST_INVALID",
                "request failed boundary validation",
            ) from None

    def _get_html_once(self, source_uri: str) -> bytes:
        self._client.cookies.clear()
        deadline = monotonic() + self._config.timeout_seconds
        try:
            with self._client.stream("GET", source_uri) as response:
                if 300 <= response.status_code < 400 or response.headers.get("location"):
                    raise safety_error(
                        "SOURCE_FETCH_REDIRECT_BLOCKED",
                        "source redirect is forbidden",
                    )
                if response.status_code in {401, 403} or response.headers.get("www-authenticate"):
                    raise LiveProviderError(
                        "SOURCE_FETCH_LOGIN_OR_AUTH_REQUIRED",
                        "source requires login or authorization",
                        category=LiveProviderErrorCategory.AUTHENTICATION,
                        retryable=False,
                        status_code=response.status_code,
                    )
                if response.status_code == 429:
                    raise LiveProviderError(
                        "SOURCE_FETCH_RATE_LIMITED",
                        "source rate limited the request",
                        category=LiveProviderErrorCategory.RATE_LIMIT,
                        retryable=True,
                        status_code=response.status_code,
                    )
                if response.status_code >= 500:
                    raise LiveProviderError(
                        "SOURCE_FETCH_UPSTREAM_TRANSIENT",
                        "source returned a transient failure",
                        category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                        retryable=True,
                        status_code=response.status_code,
                    )
                if response.status_code != 200:
                    raise LiveProviderError(
                        "SOURCE_FETCH_UPSTREAM_REJECTED",
                        "source rejected the request",
                        category=LiveProviderErrorCategory.UPSTREAM_PERMANENT,
                        retryable=False,
                        status_code=response.status_code,
                    )
                if any(
                    value.lower() != "identity"
                    for value in response.headers.get_list("content-encoding")
                ):
                    raise safety_error(
                        "SOURCE_FETCH_CONTENT_ENCODING_BLOCKED",
                        "encoded response is forbidden",
                    )
                content_types = response.headers.get_list("content-type")
                if len(content_types) != 1 or (
                    content_types[0].split(";", 1)[0].strip().lower() != "text/html"
                ):
                    raise LiveProviderError(
                        "SOURCE_FETCH_CONTENT_TYPE_INVALID",
                        "response is not HTML",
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
                    if announced < 1 or announced > self._config.max_response_bytes:
                        raise safety_error(
                            "SOURCE_FETCH_RESPONSE_TOO_LARGE",
                            "HTML exceeds byte limit",
                        )
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if monotonic() >= deadline:
                        raise LiveProviderError(
                            "SOURCE_FETCH_TOTAL_DEADLINE_EXCEEDED",
                            "source fetch exceeded its total deadline",
                            category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                            retryable=True,
                        )
                    raw.extend(chunk)
                    if len(raw) > self._config.max_response_bytes:
                        raise safety_error(
                            "SOURCE_FETCH_RESPONSE_TOO_LARGE",
                            "HTML exceeds byte limit",
                        )
                if not raw:
                    raise LiveProviderError(
                        "SOURCE_FETCH_EMPTY_RESPONSE",
                        "source returned an empty page",
                        category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                        retryable=False,
                    )
                return bytes(raw)
        except LiveProviderError:
            raise
        except httpx.InvalidURL:
            raise input_error("SOURCE_FETCH_URL_INVALID", "source URL is invalid") from None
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

    def _build_snapshot(
        self,
        *,
        request: SourceFetchRequestV2,
        source_uri: str,
        captured_at: datetime,
        raw_html: bytes,
    ) -> SourceFetchSnapshotV2:
        text = raw_html.decode("utf-8", errors="replace")
        parser = _VisibleTextParser()
        try:
            parser.feed(text)
            parser.close()
        except (AssertionError, ValueError):
            raise LiveProviderError(
                "SOURCE_FETCH_HTML_INVALID",
                "HTML projection failed",
                category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
                retryable=False,
            ) from None
        visible = "\n".join(parser.chunks)
        if _LOGIN_OR_CAPTCHA.search(visible[:20_000]):
            raise safety_error(
                "SOURCE_FETCH_LOGIN_OR_CAPTCHA_BLOCKED",
                "source returned a login or captcha page",
            )
        redaction = redact_personal_data(visible)
        clean = redaction.value.strip()
        projection_truncated = False
        clean_bytes = clean.encode()
        if len(clean_bytes) > self._config.max_sanitized_text_bytes:
            clean = (
                clean_bytes[: self._config.max_sanitized_text_bytes]
                .decode("utf-8", errors="ignore")
                .rstrip()
            )
            projection_truncated = True
        if not clean or contains_personal_data(clean):
            raise safety_error("SOURCE_FETCH_TEXT_REDACTION_FAILED", "safe text projection failed")

        text_hash = "sha256:" + hashlib.sha256(clean.encode()).hexdigest()
        content_hash = "sha256:" + hashlib.sha256(raw_html).hexdigest()
        reasons = {
            "ADAPTER_RECEIPT_NOT_UPSTREAM_SIGNATURE",
            "HTML_TEXT_PROJECTION_NOT_RENDER_VERIFIED",
            "PUBLISHER_IDENTITY_UNVERIFIED",
            "SEMANTIC_EXTRACTION_UNVERIFIED",
            "TRANSPORT_PROVENANCE_ONLY",
        }
        if projection_truncated:
            reasons.add("HTML_TEXT_PROJECTION_TRUNCATED")
        span = SourceTextSpanV2(
            span_ref=f"span:1:{text_hash.removeprefix('sha256:')[:24]}",
            page_status=SourceSpanPageStatusV2.SINGLE_PAGE_DOCUMENT,
            page_number=1,
            start_char_offset=0,
            end_char_offset=len(clean),
            text_hash=text_hash,
        )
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
            "media_type": "text/html",
            "authorization_basis": self._config.authorization_basis,
            "terms_content_hash": self._config.terms_content_hash,
            "source_policy_hash": self._config.source_policy_hash,
            "network_policy_hash": self._config.network_policy_hash,
            "policy_state": SourcePolicyState.SOURCE_POLICY_FROZEN,
            "captured_at": captured_at,
            "http_method": "GET",
            "http_status_code": 200,
            "redirect_count": 0,
            "response_bytes": len(raw_html),
            "page_count": 1,
            "projected_page_count": 1,
            "content_hash": content_hash,
            "raw_content_persisted": False,
            "projection_storage": SourceProjectionStorageV2.INLINE_SANITIZED_TEXT,
            "projection_parser_version": PUBLIC_WEB_HTML_PROJECTION_VERSION,
            "projection_truncated": projection_truncated,
            "sanitized_text": clean,
            "sanitized_blob_ref": None,
            "sanitized_text_hash": text_hash,
            "text_spans": (span,),
            "persisted_personal_data": False,
            "removed_personal_data_count": redaction.removed_count,
            "redaction_policy_version": self._config.redaction_policy_version,
            "receipt_key_id": self._config.receipt_key_id,
            "receipt_key_version": self._config.receipt_key_version,
            "receipt_scope": "ADAPTER_FETCH_AND_PROVENANCE_ONLY",
            "publisher_identity_verified": False,
            "upstream_signature_verified": False,
            "semantic_extraction_verified": False,
            "semantic_grants": (),
            "reason_codes": tuple(sorted(reasons)),
        }
        receipt_hash = canonical_sha256(payload)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self._receipt_hmac_key,
                b"showra-source-fetch-v2\0" + receipt_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        signed = {
            **payload,
            "provider_receipt_payload_hash": receipt_hash,
            "provider_receipt_hmac": receipt_hmac,
        }
        return SourceFetchSnapshotV2(
            **signed,
            snapshot_hash=canonical_sha256(signed),
        )


__all__ = [
    "PUBLIC_WEB_HTML_PROJECTION_VERSION",
    "PUBLIC_WEB_FETCH_TERMS_HASH",
    "PUBLIC_WEB_FETCH_TERMS_URI",
    "PUBLIC_WEB_SOURCE_FETCH_PROVIDER_VERSION",
    "PublicWebSourceFetchProvider",
]
