"""Fail-closed Showra page adapter backed by the Catalog S2S API."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from django.conf import settings
from django.core import signing
from pydantic import ValidationError

from .contracts import (
    ControlledPrivatePageCreateRequestV1,
    ControlledPrivatePageVersionResultV1,
    ExecutionMode,
    Identifier,
    NonEmptyText,
    PageCapabilities,
    PageCreateRequest,
    PageEvent,
    PageStatus,
    PageValidationResult,
    PageVersionResult,
    PageWebhookEnvelope,
    ProductCatalogCreateRequest,
    ProductCatalogVersionResult,
    ProviderDescriptor,
    ProviderKind,
    PublishedPage,
    canonical_sha256,
)
from .errors import LiveProviderError, LiveProviderErrorCategory, input_error, safety_error

CATALOG_GROWTH_PAGE_PROVIDER_ID = "showra-catalog-pages-v1"
CATALOG_GROWTH_PAGE_PROVIDER_VERSION = "catalog-growth-page-contract-v1"
CATALOG_GROWTH_PAGE_TEMPLATE = "sintera-pm-dfm-v1"
CATALOG_GROWTH_PAGE_WRITE_SCOPE = "catalog.growth-pages.write"
CATALOG_SERVICE_TOKEN_SALT = "showra.catalog.portfolio.service.v1"
CATALOG_SERVICE_AUDIENCE = "showra-catalog"
CATALOG_SERVICE_ISSUER = "showra-growth"
MAX_TOKEN_TTL_SECONDS = 300
MAX_TIMEOUT_SECONDS = 120.0
MIN_RESPONSE_BYTES = 1_024
MAX_RESPONSE_BYTES = 2_000_000
MAX_SERVICE_TOKEN_BYTES = 8_192

_CONTROLLED_PREVIEW_REF = re.compile(r"^/s/[A-Za-z0-9_-]{20,200}$")
_SAFE_UPSTREAM_ERROR_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_INVALID_JSON = object()


class CatalogGrowthPageTokenProvider(Protocol):
    def issue(self, *, catalog_organization_id: str) -> str: ...


class _CatalogPageVersionResponse(PageVersionResult):
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode


class _CatalogControlledPrivatePageVersionResponse(ControlledPrivatePageVersionResultV1):
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode


class _CatalogProductCatalogResponse(ProductCatalogVersionResult):
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode


class _CatalogPublishedPageResponse(PublishedPage):
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode


class _CatalogPageValidationResponse(PageValidationResult):
    catalog_organization_id: Identifier
    execution_mode: ExecutionMode
    controlled_preview_ref: NonEmptyText
    simulation: bool


class DjangoSigningCatalogGrowthPageTokenProvider:
    """Issue the short-lived, write-scoped identity accepted by Catalog."""

    def __init__(
        self,
        *,
        signing_key: str,
        ttl_seconds: int = 120,
        clock: Callable[[], float] = time.time,
        jti_factory: Callable[[], uuid.UUID] = uuid.uuid4,
    ) -> None:
        self._signing_key = signing_key.strip()
        if len(self._signing_key) < 32:
            raise ValueError("Catalog service signing key must contain at least 32 characters")
        if not 1 <= ttl_seconds <= MAX_TOKEN_TTL_SECONDS:
            raise ValueError("Catalog service token ttl must be between 1 and 300 seconds")
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._jti_factory = jti_factory

    def issue(self, *, catalog_organization_id: str) -> str:
        organization_id = str(uuid.UUID(catalog_organization_id))
        issued_at = int(self._clock())
        return signing.dumps(
            {
                "version": "1.0",
                "token_type": "catalog_service",
                "iss": CATALOG_SERVICE_ISSUER,
                "aud": CATALOG_SERVICE_AUDIENCE,
                "sub": CATALOG_SERVICE_ISSUER,
                "catalog_organization_id": organization_id,
                "scopes": [CATALOG_GROWTH_PAGE_WRITE_SCOPE],
                "iat": issued_at,
                "exp": issued_at + self._ttl_seconds,
                "jti": str(self._jti_factory()),
            },
            key=self._signing_key,
            salt=CATALOG_SERVICE_TOKEN_SALT,
            compress=True,
        )


class CatalogShowraPageProvider:
    """Synchronous Provider adapter; Temporal remains the sole retry owner."""

    def __init__(
        self,
        *,
        execution_mode: ExecutionMode,
        catalog_organization_id: str,
        base_url: str,
        token_provider: CatalogGrowthPageTokenProvider,
        timeout_seconds: float = 10.0,
        tls_required: bool = False,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        plain_http_allowed_hosts: frozenset[str] = frozenset(),
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if execution_mode not in {ExecutionMode.SANDBOX, ExecutionMode.LIVE}:
            raise ValueError("Catalog Showra pages support only SANDBOX or LIVE")
        self._execution_mode = execution_mode
        self._catalog_organization_id = str(uuid.UUID(catalog_organization_id))
        self._base_url = _validate_base_url(
            base_url,
            tls_required=tls_required,
            plain_http_allowed_hosts=plain_http_allowed_hosts,
        )
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > MAX_TIMEOUT_SECONDS
        ):
            raise ValueError("Catalog HTTP timeout must be finite and between 0 and 120 seconds")
        if not MIN_RESPONSE_BYTES <= max_response_bytes <= MAX_RESPONSE_BYTES:
            raise ValueError("Catalog response limit must be between 1024 and 2000000 bytes")
        self._token_provider = token_provider
        self._max_response_bytes = max_response_bytes
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> CatalogShowraPageProvider:
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def capabilities(self) -> PageCapabilities:
        return PageCapabilities(
            descriptor=ProviderDescriptor(
                provider_id=CATALOG_GROWTH_PAGE_PROVIDER_ID,
                provider_version=CATALOG_GROWTH_PAGE_PROVIDER_VERSION,
                provider_kind=ProviderKind.SHOWRA_PAGE,
                supported_modes=(self._execution_mode,),
                simulation=self._execution_mode is not ExecutionMode.LIVE,
                network_access=True,
                customer_side_effects=False,
            ),
            supports_create=True,
            supports_validate=True,
            supports_disable=True,
            supports_webhook=True,
            supports_public_publish=False,
            supports_controlled_preview=True,
            templates=(CATALOG_GROWTH_PAGE_TEMPLATE,),
        )

    def create(self, request: PageCreateRequest) -> PageVersionResult:
        request = self._revalidate_create_request(request)
        self._assert_request_scope(request)
        payload = request.model_dump(
            mode="json",
            exclude={"organization_id", "idempotency_key"},
        )
        if request.cta_intent is None:
            payload.pop("cta_intent", None)
        payload["contract_version"] = "1.0"
        payload["growth_organization_id"] = request.organization_id
        result = self._post(
            "catalog/growth-pages",
            payload=payload,
            idempotency_key=request.idempotency_key,
            expected_status_code=201,
        )
        page = self._decode(
            _CatalogPageVersionResponse,
            result,
            code="PAGE_CREATE_RESPONSE_INVALID",
        )
        self._assert_page_result(page, expected_page_id=None)
        if (
            page.journey_id != request.journey_id
            or page.template_version != request.template_version
            or page.status is not PageStatus.GENERATED
        ):
            raise _protocol_error("PAGE_CREATE_LINEAGE_MISMATCH")
        return page

    def create_product_catalog(
        self,
        request: ProductCatalogCreateRequest,
    ) -> ProductCatalogVersionResult:
        """Create one Catalog-native multi-product 产品图册 (zero send)."""

        if request.execution_mode is not self._execution_mode:
            raise input_error(
                "PAGE_EXECUTION_MODE_MISMATCH", "page request mode is not admitted"
            )
        if self._execution_mode is not ExecutionMode.LIVE:
            raise input_error(
                "PRODUCT_CATALOG_LIVE_ONLY", "product catalog is LIVE-only"
            )
        payload = {
            "contract_version": "3.0",
            "execution_mode": "LIVE",
            "growth_organization_id": request.organization_id,
            "journey_id": request.journey_id,
            "campaign_id": request.campaign_id,
            "recipient_name": request.recipient_name,
            "recipient_label": request.recipient_label,
            "product_snapshot_ids": list(request.product_snapshot_ids),
            "title_hint": request.title_hint,
            "language": request.language,
        }
        if request.expires_at is not None:
            payload["expires_at"] = request.expires_at.isoformat()
        result = self._post(
            "catalog/growth-product-catalogs",
            payload=payload,
            idempotency_key=request.idempotency_key,
            expected_status_code=201,
        )
        page = self._decode(
            _CatalogProductCatalogResponse,
            result,
            code="PRODUCT_CATALOG_CREATE_RESPONSE_INVALID",
        )
        self._assert_page_result(page, expected_page_id=None)
        if (
            page.journey_id != request.journey_id
            or page.template_version != "sintera-pm-product-catalog-v1"
            or page.status is not PageStatus.READY
        ):
            raise _protocol_error("PRODUCT_CATALOG_LINEAGE_MISMATCH")
        return page

    def create_controlled_private_page(
        self,
        request: ControlledPrivatePageCreateRequestV1,
    ) -> ControlledPrivatePageVersionResultV1:
        """Create a v2 page-case preview without a Campaign/Journey identity."""

        request = self._revalidate_controlled_private_create_request(request)
        self._assert_request_scope(request)
        payload = request.model_dump(
            mode="json",
            exclude={"organization_id", "idempotency_key"},
        )
        payload["growth_organization_id"] = request.organization_id
        result = self._post(
            "catalog/growth-pages",
            payload=payload,
            idempotency_key=request.idempotency_key,
            expected_status_code=201,
        )
        page = self._decode(
            _CatalogControlledPrivatePageVersionResponse,
            result,
            code="CONTROLLED_PRIVATE_PAGE_CREATE_RESPONSE_INVALID",
        )
        self._assert_page_result(page, expected_page_id=None)
        if (
            page.subject_type != request.subject_type
            or page.subject_id != request.subject_id
            or page.subject_version != request.subject_version
            or page.subject_content_hash != request.subject_content_hash
            or page.authority_hash != request.authority_hash
            or page.study_research_scope_hash != request.study_research_scope_hash
            or page.qualification_supplement_hash != request.qualification_supplement_hash
            or page.content_plan_artifact_ref != request.content_plan_artifact_ref
            or page.content_plan_artifact_hash != request.content_plan_artifact_hash
            or page.content_plan_application_ref != request.content_plan_application_ref
            or page.content_plan_application_hash != request.content_plan_application_hash
            or page.admission_class != request.admission_class
            or page.unknown_gate_codes != request.unknown_gate_codes
            or page.review_intent != request.review_intent
            or page.application_fit_gate_outcome != request.application_fit_gate_outcome
            or page.template_version != request.template_version
            or page.status is not PageStatus.GENERATED
        ):
            raise _protocol_error("CONTROLLED_PRIVATE_PAGE_CREATE_LINEAGE_MISMATCH")
        return page

    def publish(self, page_version_id: str) -> PublishedPage:
        normalized_id = _page_id(page_version_id)
        result = self._post(
            f"catalog/growth-pages/{normalized_id}/publish",
            payload=self._operation_scope_payload(),
            expected_status_code=200,
        )
        page = self._decode(
            _CatalogPublishedPageResponse,
            result,
            code="PAGE_PUBLISH_RESPONSE_INVALID",
        )
        self._assert_page_result(page, expected_page_id=normalized_id)
        if page.status is not PageStatus.VALIDATING:
            raise _protocol_error("PAGE_PUBLISH_STATUS_INVALID")
        return page

    def validate(self, page_version_id: str) -> PageValidationResult:
        normalized_id = _page_id(page_version_id)
        result = self._post(
            f"catalog/growth-pages/{normalized_id}/validate",
            payload=self._operation_scope_payload(),
            expected_status_code=200,
        )
        page = self._decode(
            _CatalogPageValidationResponse,
            result,
            code="PAGE_VALIDATE_RESPONSE_INVALID",
        )
        self._assert_page_result(page, expected_page_id=normalized_id)
        if page.status not in {
            PageStatus.READY,
            PageStatus.BLOCKED,
            PageStatus.DISABLED,
            PageStatus.EXPIRED,
            PageStatus.FAILED,
        }:
            raise _protocol_error("PAGE_VALIDATION_STATUS_INVALID")
        if page.reachable is not (page.status is PageStatus.READY):
            raise _protocol_error("PAGE_VALIDATION_STATE_INVALID")
        return page

    def disable(self, page_version_id: str, reason: str) -> None:
        normalized_id = _page_id(page_version_id)
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 500:
            raise input_error("PAGE_DISABLE_REASON_INVALID", "disable reason is invalid")
        self._post(
            f"catalog/growth-pages/{normalized_id}/disable",
            payload={**self._operation_scope_payload(), "reason": normalized_reason},
            expected_status_code=204,
        )

    def handle_webhook(self, payload: PageWebhookEnvelope) -> PageEvent:
        payload = self._revalidate_webhook(payload)
        if payload.provider_id != CATALOG_GROWTH_PAGE_PROVIDER_ID:
            raise input_error(
                "PAGE_WEBHOOK_PROVIDER_MISMATCH",
                "page webhook provider does not match this adapter",
            )
        if canonical_sha256(payload.payload) != payload.payload_hash:
            raise safety_error("PAGE_WEBHOOK_HASH_MISMATCH", "page webhook payload hash is invalid")
        page_version_id = _page_id(payload.page_version_id)
        values = {
            "event_id": payload.event_id,
            "provider_id": payload.provider_id,
            "page_version_id": page_version_id,
            "event_type": payload.event_type,
            "occurred_at": payload.occurred_at,
            "payload": payload.payload,
            "simulation": self._execution_mode is not ExecutionMode.LIVE,
        }
        return PageEvent(**values, content_hash=canonical_sha256(values))

    @staticmethod
    def _revalidate_create_request(request: PageCreateRequest) -> PageCreateRequest:
        try:
            return PageCreateRequest.model_validate_json(request.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError) as exc:
            raise input_error(
                "PAGE_CREATE_REQUEST_INVALID",
                "page create request violates the frozen Provider contract",
            ) from exc

    @staticmethod
    def _revalidate_controlled_private_create_request(
        request: ControlledPrivatePageCreateRequestV1,
    ) -> ControlledPrivatePageCreateRequestV1:
        try:
            return ControlledPrivatePageCreateRequestV1.model_validate_json(
                request.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError, ValidationError) as exc:
            raise input_error(
                "CONTROLLED_PRIVATE_PAGE_CREATE_REQUEST_INVALID",
                "private page-case request violates the frozen Provider contract",
            ) from exc

    @staticmethod
    def _revalidate_webhook(payload: PageWebhookEnvelope) -> PageWebhookEnvelope:
        try:
            return PageWebhookEnvelope.model_validate_json(payload.model_dump_json())
        except (AttributeError, TypeError, ValueError, ValidationError) as exc:
            raise input_error(
                "PAGE_WEBHOOK_INVALID",
                "page webhook violates the frozen Provider contract",
            ) from exc

    def _assert_request_scope(
        self,
        request: PageCreateRequest | ControlledPrivatePageCreateRequestV1,
    ) -> None:
        if request.execution_mode is not self._execution_mode:
            raise input_error("PAGE_EXECUTION_MODE_MISMATCH", "page request mode is not admitted")
        if request.template_version != CATALOG_GROWTH_PAGE_TEMPLATE:
            raise input_error("PAGE_TEMPLATE_UNSUPPORTED", "page template is not supported")

    def _assert_page_result(
        self,
        page: (
            _CatalogPageVersionResponse
            | _CatalogControlledPrivatePageVersionResponse
            | _CatalogPublishedPageResponse
            | _CatalogPageValidationResponse
        ),
        *,
        expected_page_id: str | None,
    ) -> None:
        try:
            normalized_page_id = str(uuid.UUID(page.page_version_id))
        except (TypeError, ValueError) as exc:
            raise _protocol_error("PAGE_VERSION_ID_INVALID") from exc
        if normalized_page_id != page.page_version_id:
            raise _protocol_error("PAGE_VERSION_ID_INVALID")
        if page.provider_id != CATALOG_GROWTH_PAGE_PROVIDER_ID:
            raise _protocol_error("PAGE_PROVIDER_ID_MISMATCH")
        if page.catalog_organization_id != self._catalog_organization_id:
            raise _protocol_error("PAGE_CATALOG_ORGANIZATION_MISMATCH")
        if page.execution_mode is not self._execution_mode:
            raise _protocol_error("PAGE_EXECUTION_MODE_MISMATCH")
        if expected_page_id is not None and page.page_version_id != expected_page_id:
            raise _protocol_error("PAGE_VERSION_ID_MISMATCH")
        simulation = self._execution_mode is not ExecutionMode.LIVE
        if page.simulation is not simulation:
            raise _protocol_error("PAGE_SIMULATION_FLAG_MISMATCH")
        if _CONTROLLED_PREVIEW_REF.fullmatch(page.controlled_preview_ref) is None:
            raise _protocol_error("PAGE_PREVIEW_REF_INVALID")

    def _operation_scope_payload(self) -> dict[str, str]:
        return {
            "catalog_organization_id": self._catalog_organization_id,
            "execution_mode": self._execution_mode.value,
        }

    def _post(
        self,
        path: str,
        *,
        payload: Mapping[str, Any] | None,
        idempotency_key: str | None = None,
        expected_status_code: int,
    ) -> Mapping[str, Any]:
        try:
            token = self._token_provider.issue(
                catalog_organization_id=self._catalog_organization_id,
            )
        except Exception as exc:
            raise LiveProviderError(
                "CATALOG_PAGE_TOKEN_UNAVAILABLE",
                "Catalog page service identity is unavailable",
                category=LiveProviderErrorCategory.AUTHENTICATION,
                retryable=False,
            ) from exc
        token = _validate_service_token(token)
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Authorization": f"Bearer {token}",
            # Internal Catalog API forces HTTPS via SECURE_SSL_REDIRECT and trusts
            # SECURE_PROXY_SSL_HEADER; mark the trusted podman-network hop secure.
            "X-Forwarded-Proto": "https",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        self._client.cookies.clear()
        try:
            with self._client.stream(
                "POST",
                f"{self._base_url}/{path.lstrip('/')}",
                headers=headers,
                json=payload,
            ) as response:
                if 300 <= response.status_code < 400:
                    raise _protocol_error("CATALOG_PAGE_REDIRECT_FORBIDDEN")
                if response.headers.get_list("set-cookie"):
                    raise _protocol_error("CATALOG_PAGE_COOKIE_FORBIDDEN")
                body = _read_limited(response, max_response_bytes=self._max_response_bytes)
                status_code = response.status_code
        except LiveProviderError:
            raise
        except httpx.HTTPError as exc:
            raise LiveProviderError(
                "CATALOG_PAGE_UNAVAILABLE",
                "Catalog page service is unavailable",
                category=LiveProviderErrorCategory.UPSTREAM_TRANSIENT,
                retryable=True,
            ) from exc
        finally:
            self._client.cookies.clear()
        if status_code >= 400:
            raise _http_error(status_code, _decode_json(body))
        if status_code != expected_status_code:
            raise _protocol_error("CATALOG_PAGE_STATUS_INVALID")
        if expected_status_code == 204:
            if body:
                raise _protocol_error("CATALOG_PAGE_RESPONSE_INVALID")
            return {}
        _assert_json_content_type(response)
        decoded = _decode_json(body)
        if decoded is _INVALID_JSON or not isinstance(decoded, dict):
            raise _protocol_error("CATALOG_PAGE_RESPONSE_INVALID")
        return decoded

    @staticmethod
    def _decode(model, payload: Mapping[str, Any], *, code: str):
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            )
            return model.model_validate_json(encoded)
        except (TypeError, ValueError, ValidationError) as exc:
            raise _protocol_error(code) from exc


def catalog_showra_page_provider_from_settings(
    *,
    catalog_organization_id: str,
    execution_mode: ExecutionMode,
) -> CatalogShowraPageProvider:
    token_provider = DjangoSigningCatalogGrowthPageTokenProvider(
        signing_key=settings.GROWTH_CATALOG_SERVICE_SIGNING_KEY,
        ttl_seconds=settings.GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS,
    )
    allowed_plain_http_hosts = frozenset(
        host.strip().casefold()
        for host in settings.GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS
        if host and host.strip()
    )
    return CatalogShowraPageProvider(
        execution_mode=execution_mode,
        catalog_organization_id=catalog_organization_id,
        base_url=settings.GROWTH_CATALOG_API_BASE_URL,
        token_provider=token_provider,
        timeout_seconds=settings.GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS,
        tls_required=settings.GROWTH_CATALOG_TLS_REQUIRED,
        max_response_bytes=settings.GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES,
        plain_http_allowed_hosts=allowed_plain_http_hosts,
    )


def _page_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except (TypeError, ValueError) as exc:
        raise input_error("PAGE_VERSION_ID_INVALID", "page version ID is invalid") from exc


def _validate_service_token(token: object) -> str:
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= MAX_SERVICE_TOKEN_BYTES
        or not token.isascii()
        or any(not 0x21 <= ord(character) <= 0x7E for character in token)
    ):
        raise safety_error(
            "CATALOG_PAGE_TOKEN_INVALID",
            "Catalog page service identity is invalid",
        )
    return token


def _validate_base_url(
    base_url: str,
    *,
    tls_required: bool,
    plain_http_allowed_hosts: frozenset[str] = frozenset(),
) -> str:
    normalized = base_url.rstrip("/")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Catalog API base URL must be absolute HTTP(S)")
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Catalog API base URL contains forbidden components")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Catalog API base URL contains an invalid port") from exc
    if port is not None and not 1 <= port <= 65_535:
        raise ValueError("Catalog API base URL contains an invalid port")
    hostname = parsed.hostname
    if hostname is None:
        raise ValueError("Catalog API base URL must include a hostname")
    if tls_required and parsed.scheme != "https":
        raise ValueError("Catalog API requires HTTPS")
    allowed_plain_http = _loopback(hostname) or hostname.casefold() in plain_http_allowed_hosts
    if parsed.scheme == "http" and not allowed_plain_http:
        raise ValueError("Plain HTTP Catalog API is allowed only on an explicit loopback host")
    return normalized


def _loopback(hostname: str) -> bool:
    if hostname.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _read_limited(response: httpx.Response, *, max_response_bytes: int) -> bytes:
    encoding = response.headers.get("content-encoding", "identity").casefold()
    if encoding not in {"", "identity"}:
        raise _protocol_error("CATALOG_PAGE_CONTENT_ENCODING_FORBIDDEN")
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise _protocol_error("CATALOG_PAGE_CONTENT_LENGTH_INVALID") from exc
        if declared < 0 or declared > max_response_bytes:
            raise _protocol_error("CATALOG_PAGE_RESPONSE_TOO_LARGE")
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_response_bytes:
            raise _protocol_error("CATALOG_PAGE_RESPONSE_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)


def _assert_json_content_type(response: httpx.Response) -> None:
    values = response.headers.get_list("content-type")
    if len(values) != 1:
        raise _protocol_error("CATALOG_PAGE_CONTENT_TYPE_INVALID")
    media_type = values[0].split(";", 1)[0].strip().casefold()
    if media_type != "application/json":
        raise _protocol_error("CATALOG_PAGE_CONTENT_TYPE_INVALID")


def _decode_json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return _INVALID_JSON


def _safe_error_code(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    value = payload.get("code")
    if isinstance(value, str) and _SAFE_UPSTREAM_ERROR_CODE.fullmatch(value) is not None:
        return value
    detail = payload.get("detail")
    if isinstance(detail, dict):
        value = detail.get("code")
        if isinstance(value, str) and _SAFE_UPSTREAM_ERROR_CODE.fullmatch(value) is not None:
            return value
    return ""


def _http_error(status_code: int, payload: object) -> LiveProviderError:
    upstream_code = _safe_error_code(payload)
    suffix = f" ({upstream_code})" if upstream_code else ""
    if status_code in {401, 403}:
        category = LiveProviderErrorCategory.AUTHENTICATION
        retryable = False
    elif status_code == 429:
        category = LiveProviderErrorCategory.RATE_LIMIT
        retryable = True
    elif status_code >= 500:
        category = LiveProviderErrorCategory.UPSTREAM_TRANSIENT
        retryable = True
    elif status_code in {400, 404, 422}:
        category = LiveProviderErrorCategory.INPUT
        retryable = False
    else:
        category = LiveProviderErrorCategory.UPSTREAM_PERMANENT
        retryable = False
    return LiveProviderError(
        "CATALOG_PAGE_REQUEST_REJECTED",
        f"Catalog page request was rejected{suffix}",
        category=category,
        retryable=retryable,
        status_code=status_code,
    )


def _protocol_error(code: str) -> LiveProviderError:
    return LiveProviderError(
        code,
        "Catalog page service violated the frozen Provider contract",
        category=LiveProviderErrorCategory.UPSTREAM_PROTOCOL,
        retryable=False,
    )
