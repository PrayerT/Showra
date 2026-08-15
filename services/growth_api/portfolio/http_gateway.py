"""HTTP adapter for the versioned, organization-bound Catalog portfolio API."""

from __future__ import annotations

import ipaddress
import json
import math
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from django.conf import settings
from django.core import signing

from .contracts import (
    CatalogPortfolioIndexV1,
    CatalogProductEventPageV1,
    CatalogProductEvidenceV1,
    CatalogProductSnapshotV1,
    validate_catalog_portfolio_index,
    validate_catalog_product_event_page,
    validate_catalog_product_evidence,
    validate_catalog_product_snapshot,
)
from .gateway import (
    CatalogPortfolioConsistencyError,
    CatalogPortfolioCursorChanged,
    CatalogPortfolioGatewayError,
    CatalogPortfolioResourceNotFound,
    CatalogPortfolioScopeMismatch,
)

CATALOG_SERVICE_TOKEN_SALT = "showra.catalog.portfolio.service.v1"
CATALOG_SERVICE_AUDIENCE = "showra-catalog"
CATALOG_SERVICE_ISSUER = "showra-growth"
CATALOG_PORTFOLIO_READ_SCOPE = "catalog.portfolio.read"
MAX_CATALOG_SERVICE_TOKEN_TTL_SECONDS = 300
MIN_CATALOG_HTTP_RESPONSE_BYTES = 1_024
MAX_CATALOG_HTTP_RESPONSE_BYTES = 10_000_000
DEFAULT_CATALOG_HTTP_RESPONSE_BYTES = 2_000_000
MAX_CATALOG_HTTP_TIMEOUT_SECONDS = 120.0
_INVALID_JSON = object()


class CatalogPortfolioAuthenticationError(CatalogPortfolioGatewayError):
    pass


class CatalogPortfolioUnavailable(CatalogPortfolioGatewayError):
    pass


class CatalogServiceTokenProvider(Protocol):
    def issue(self, *, catalog_organization_id: str) -> str: ...


class DjangoSigningCatalogServiceTokenProvider:
    """Issue the exact short-lived token accepted by the Catalog boundary."""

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
        if not 1 <= ttl_seconds <= MAX_CATALOG_SERVICE_TOKEN_TTL_SECONDS:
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
                "scopes": [CATALOG_PORTFOLIO_READ_SCOPE],
                "iat": issued_at,
                "exp": issued_at + self._ttl_seconds,
                "jti": str(self._jti_factory()),
            },
            key=self._signing_key,
            salt=CATALOG_SERVICE_TOKEN_SALT,
            compress=True,
        )


class HttpCatalogPortfolioGateway:
    """No-retry HTTP adapter; the owning Temporal Activity controls retries.

    The production factory always creates and owns an ``AsyncClient`` with
    environment proxy discovery disabled.  Client injection exists for tests
    and approved infrastructure adapters only.  An injected client's explicit
    transport, proxy and event-hook configuration remains the caller's
    responsibility; this boundary still validates the properties visible via
    HTTPX: no environment trust, no redirects and a bounded timeout.
    """

    def __init__(
        self,
        *,
        base_url: str,
        token_provider: CatalogServiceTokenProvider,
        timeout_seconds: float = 10.0,
        tls_required: bool = False,
        max_response_bytes: int = DEFAULT_CATALOG_HTTP_RESPONSE_BYTES,
        client: httpx.AsyncClient | None = None,
        plain_http_allowed_hosts: frozenset[str] = frozenset(),
    ) -> None:
        normalized_base_url = _validate_catalog_base_url(
            base_url,
            tls_required=tls_required,
            plain_http_allowed_hosts=plain_http_allowed_hosts,
        )
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > MAX_CATALOG_HTTP_TIMEOUT_SECONDS
        ):
            raise ValueError("Catalog HTTP timeout must be finite and between 0 and 120 seconds")
        if (
            not MIN_CATALOG_HTTP_RESPONSE_BYTES
            <= max_response_bytes
            <= (MAX_CATALOG_HTTP_RESPONSE_BYTES)
        ):
            raise ValueError("Catalog HTTP response limit must be between 1024 and 10000000 bytes")
        self._base_url = normalized_base_url
        self._token_provider = token_provider
        self._max_response_bytes = max_response_bytes
        if client is not None:
            _validate_injected_client(client, timeout_seconds=timeout_seconds)
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> HttpCatalogPortfolioGateway:
        return self

    async def __aexit__(self, *_args) -> None:
        await self.aclose()

    async def _get(
        self,
        path: str,
        *,
        catalog_organization_id: str,
        params: Mapping[str, str | int] | None = None,
    ) -> Mapping[str, Any]:
        token = self._token_provider.issue(
            catalog_organization_id=catalog_organization_id,
        )
        try:
            async with self._client.stream(
                "GET",
                f"{self._base_url}/{path.lstrip('/')}",
                params=params,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    # The internal Catalog API forces HTTPS via SECURE_SSL_REDIRECT and
                    # trusts SECURE_PROXY_SSL_HEADER.  Service-to-service reads over the
                    # private podman network mark the trusted hop as secure so the
                    # redirect does not break the no-follow- redirect gateway.
                    "X-Forwarded-Proto": "https",
                },
            ) as response:
                status_code = response.status_code
                if 300 <= status_code < 400:
                    raise CatalogPortfolioConsistencyError(
                        "Catalog portfolio API redirects are forbidden"
                    )
                response_body = await _read_limited_response(
                    response,
                    max_response_bytes=self._max_response_bytes,
                )
        except httpx.HTTPError as exc:
            raise CatalogPortfolioUnavailable("Catalog portfolio API is unavailable") from exc
        payload = _decode_json(response_body)
        if status_code == 404:
            raise CatalogPortfolioResourceNotFound("Catalog portfolio resource was not found")
        if status_code in {401, 403}:
            raise CatalogPortfolioAuthenticationError(
                "Catalog rejected the organization-bound service identity"
            )
        error_code = _safe_error_code(payload)
        if status_code == 409:
            if error_code == "CATALOG_PORTFOLIO_CURSOR_STALE":
                raise CatalogPortfolioCursorChanged(
                    "Catalog portfolio changed while reading a fixed revision"
                )
            raise CatalogPortfolioConsistencyError(
                f"Catalog rejected the requested cursor ({error_code or 'CONFLICT'})"
            )
        if status_code >= 500:
            raise CatalogPortfolioUnavailable(
                f"Catalog portfolio API failed ({error_code or 'SERVER_ERROR'})"
            )
        if status_code >= 400:
            raise CatalogPortfolioConsistencyError(
                f"Catalog portfolio request was rejected ({error_code or 'INVALID_REQUEST'})"
            )
        if payload is _INVALID_JSON:
            raise CatalogPortfolioConsistencyError("Catalog portfolio API returned invalid JSON")
        if not isinstance(payload, dict):
            raise CatalogPortfolioConsistencyError(
                "Catalog portfolio API returned a non-object document"
            )
        return payload

    async def fetch_portfolio_page(
        self,
        *,
        catalog_organization_id: str,
        cursor: str | None,
        limit: int,
    ) -> CatalogPortfolioIndexV1:
        params: dict[str, str | int] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        page = validate_catalog_portfolio_index(
            await self._get(
                "catalog/product-snapshots",
                catalog_organization_id=catalog_organization_id,
                params=params,
            )
        )
        _assert_scope(page.catalog_organization_id, catalog_organization_id)
        return page

    async def fetch_product_snapshot(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductSnapshotV1:
        normalized_snapshot_id = str(uuid.UUID(snapshot_id))
        snapshot = validate_catalog_product_snapshot(
            await self._get(
                f"catalog/product-snapshots/{normalized_snapshot_id}",
                catalog_organization_id=catalog_organization_id,
            )
        )
        _assert_scope(snapshot.catalog_organization_id, catalog_organization_id)
        if snapshot.snapshot_id != normalized_snapshot_id:
            raise CatalogPortfolioScopeMismatch("Catalog returned a different ProductSnapshot")
        return snapshot

    async def fetch_product_evidence(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductEvidenceV1:
        normalized_snapshot_id = str(uuid.UUID(snapshot_id))
        evidence = validate_catalog_product_evidence(
            await self._get(
                f"catalog/product-snapshots/{normalized_snapshot_id}/evidence",
                catalog_organization_id=catalog_organization_id,
            )
        )
        _assert_scope(evidence.catalog_organization_id, catalog_organization_id)
        if evidence.snapshot_id != normalized_snapshot_id:
            raise CatalogPortfolioScopeMismatch("Catalog returned evidence for another snapshot")
        return evidence

    async def fetch_product_event_page(
        self,
        *,
        catalog_organization_id: str,
        after_cursor: int,
        limit: int,
    ) -> CatalogProductEventPageV1:
        page = validate_catalog_product_event_page(
            await self._get(
                "catalog/product-events",
                catalog_organization_id=catalog_organization_id,
                params={"after": after_cursor, "limit": limit},
            )
        )
        _assert_scope(page.catalog_organization_id, catalog_organization_id)
        if page.after_cursor != after_cursor:
            raise CatalogPortfolioConsistencyError(
                "Catalog event response does not match requested cursor"
            )
        return page


def _assert_scope(actual: str, expected: str) -> None:
    if actual != expected:
        raise CatalogPortfolioScopeMismatch(
            "Catalog portfolio resource belongs to a different organization"
        )


def _validate_catalog_base_url(
    base_url: str,
    *,
    tls_required: bool,
    plain_http_allowed_hosts: frozenset[str] = frozenset(),
) -> str:
    normalized = base_url.rstrip("/")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Catalog API base URL must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Catalog API base URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Catalog API base URL must not contain a query or fragment")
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
        raise ValueError("Catalog API requires HTTPS in this environment")
    allowed_plain_http = _is_explicit_loopback_host(hostname) or (
        hostname.casefold() in plain_http_allowed_hosts
    )
    if parsed.scheme == "http" and not allowed_plain_http:
        raise ValueError("Plain HTTP Catalog API is allowed only on an explicit loopback host")
    return normalized


def _is_explicit_loopback_host(hostname: str) -> bool:
    if hostname.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _validate_injected_client(
    client: httpx.AsyncClient,
    *,
    timeout_seconds: float,
) -> None:
    if client.is_closed:
        raise ValueError("Injected Catalog HTTP client must be open")
    if client.trust_env:
        raise ValueError("Injected Catalog HTTP client must set trust_env=False")
    if client.follow_redirects:
        raise ValueError("Injected Catalog HTTP client must disable redirects")
    timeout = client.timeout
    for phase in ("connect", "read", "write", "pool"):
        value = getattr(timeout, phase)
        if value is None or value <= 0 or value > timeout_seconds:
            raise ValueError(
                "Injected Catalog HTTP client must use positive per-phase timeouts "
                "no greater than timeout_seconds"
            )


async def _read_limited_response(
    response: httpx.Response,
    *,
    max_response_bytes: int,
) -> bytes:
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            raise CatalogPortfolioConsistencyError(
                "Catalog portfolio API returned an invalid Content-Length"
            ) from None
        if declared_length < 0 or declared_length > max_response_bytes:
            raise CatalogPortfolioConsistencyError(
                "Catalog portfolio API response exceeds the configured byte limit"
            )
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > max_response_bytes:
            raise CatalogPortfolioConsistencyError(
                "Catalog portfolio API response exceeds the configured byte limit"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_json(response_body: bytes) -> Any:
    try:
        return json.loads(response_body)
    except (UnicodeDecodeError, ValueError):
        return _INVALID_JSON


def _safe_error_code(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    code = payload.get("code")
    if isinstance(code, str):
        return code[:120]
    detail = payload.get("detail")
    if isinstance(detail, dict):
        nested_code = detail.get("code")
        if isinstance(nested_code, str):
            return nested_code[:120]
    return ""


def catalog_portfolio_gateway_from_settings() -> HttpCatalogPortfolioGateway:
    token_provider = DjangoSigningCatalogServiceTokenProvider(
        signing_key=settings.GROWTH_CATALOG_SERVICE_SIGNING_KEY,
        ttl_seconds=settings.GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS,
    )
    allowed_plain_http_hosts = frozenset(
        host.strip().casefold()
        for host in settings.GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS
        if host and host.strip()
    )
    return HttpCatalogPortfolioGateway(
        base_url=settings.GROWTH_CATALOG_API_BASE_URL,
        token_provider=token_provider,
        timeout_seconds=settings.GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS,
        tls_required=settings.GROWTH_CATALOG_TLS_REQUIRED,
        max_response_bytes=settings.GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES,
        plain_http_allowed_hosts=allowed_plain_http_hosts,
    )
