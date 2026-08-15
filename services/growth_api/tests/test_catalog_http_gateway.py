from __future__ import annotations

import uuid

import httpx
import pytest
from django.core import signing

from portfolio.gateway import (
    CatalogPortfolioConsistencyError,
    CatalogPortfolioCursorChanged,
    CatalogPortfolioScopeMismatch,
)
from portfolio.http_gateway import (
    CATALOG_SERVICE_TOKEN_SALT,
    CatalogPortfolioAuthenticationError,
    CatalogPortfolioUnavailable,
    DjangoSigningCatalogServiceTokenProvider,
    HttpCatalogPortfolioGateway,
)

ORG_ID = "86f65fe9-53a3-4d46-a20d-b6cc04ad45f7"
SNAPSHOT_ID = "10000000-0000-4000-8000-000000000001"
PRODUCT_ID = "00000000-0000-4000-8000-000000000001"
HASH_A = "sha256:" + "a" * 64


class StaticTokenProvider:
    def issue(self, *, catalog_organization_id: str) -> str:
        assert catalog_organization_id == ORG_ID
        return "opaque-service-token"


def _snapshot() -> dict:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": ORG_ID,
        "catalog_product_id": PRODUCT_ID,
        "snapshot_id": SNAPSHOT_ID,
        "snapshot_version": 1,
        "sequence": 1,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金齿轮",
        "model_number": "PM-G-001",
        "category": "粉末冶金齿轮",
        "facts": [],
        "approved_claims": [],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {},
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {},
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": [],
        "evidence_refs": [],
        "content_hash": HASH_A,
        "created_at": "2026-08-06T00:00:00.000000Z",
    }


def _index() -> dict:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": ORG_ID,
        "portfolio_cursor": HASH_A,
        "indexed_product_count": 1,
        "products": [
            {
                "product_id": PRODUCT_ID,
                "snapshot_id": SNAPSHOT_ID,
                "snapshot_version": 1,
                "sequence": 1,
                "name": "粉末冶金齿轮",
                "model_number": "PM-G-001",
                "category": "粉末冶金齿轮",
                "status": "PUBLISHED",
                "claim_summary": {"approved_count": 0, "critical_unknown_count": 2},
                "commercial_summary": {
                    "allowed_regions": [],
                    "moq": None,
                    "lead_time_days": None,
                    "constraints_known": False,
                },
                "capacity_status": "UNKNOWN",
                "certification_summary": [],
                "asset_summary": {
                    "public_qa_passed_image_count": 1,
                    "original_image_count": 1,
                    "page_payload_ready": True,
                },
                "content_hash": HASH_A,
                "updated_at": "2026-08-06T00:00:00.000000Z",
            }
        ],
        "next_cursor": None,
        "generated_at": "2026-08-06T00:00:00.000000Z",
    }


@pytest.mark.asyncio
async def test_http_gateway_calls_all_read_contracts_with_service_bearer_only() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["authorization"] == "Bearer opaque-service-token"
        assert "x-organization-id" not in request.headers
        if request.url.path.endswith("/evidence"):
            return httpx.Response(
                200,
                json={
                    "contract_version": "1.0",
                    "catalog_organization_id": ORG_ID,
                    "snapshot_id": SNAPSHOT_ID,
                    "product_id": PRODUCT_ID,
                    "evidence": [],
                },
            )
        if request.url.path.endswith("/product-events"):
            return httpx.Response(
                200,
                json={
                    "contract_version": "1.0",
                    "catalog_organization_id": ORG_ID,
                    "after_cursor": 0,
                    "last_event_cursor": 0,
                    "events": [],
                    "next_cursor": None,
                    "generated_at": "2026-08-06T00:00:00.000000Z",
                },
            )
        if request.url.path.endswith(SNAPSHOT_ID):
            return httpx.Response(200, json=_snapshot())
        return httpx.Response(200, json=_index())

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    gateway = HttpCatalogPortfolioGateway(
        base_url="https://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        client=client,
    )

    await gateway.fetch_portfolio_page(
        catalog_organization_id=ORG_ID,
        cursor=None,
        limit=50,
    )
    await gateway.fetch_product_snapshot(
        catalog_organization_id=ORG_ID,
        snapshot_id=SNAPSHOT_ID,
    )
    await gateway.fetch_product_evidence(
        catalog_organization_id=ORG_ID,
        snapshot_id=SNAPSHOT_ID,
    )
    await gateway.fetch_product_event_page(
        catalog_organization_id=ORG_ID,
        after_cursor=0,
        limit=100,
    )

    assert [request.url.path for request in requests] == [
        "/api/v1/catalog/product-snapshots",
        f"/api/v1/catalog/product-snapshots/{SNAPSHOT_ID}",
        f"/api/v1/catalog/product-snapshots/{SNAPSHOT_ID}/evidence",
        "/api/v1/catalog/product-events",
    ]
    assert dict(requests[0].url.params) == {"limit": "50"}
    assert dict(requests[-1].url.params) == {"after": "0", "limit": "100"}
    await client.aclose()


def test_service_token_has_short_lived_organization_bound_claims() -> None:
    key = "catalog-test-signing-key-at-least-32-bytes-long"
    provider = DjangoSigningCatalogServiceTokenProvider(
        signing_key=key,
        ttl_seconds=120,
        clock=lambda: 1_786_000_000,
        jti_factory=lambda: uuid.UUID("55555555-5555-4555-8555-555555555555"),
    )

    token = provider.issue(catalog_organization_id=ORG_ID)
    claims = signing.loads(token, key=key, salt=CATALOG_SERVICE_TOKEN_SALT)

    assert claims == {
        "version": "1.0",
        "token_type": "catalog_service",
        "iss": "showra-growth",
        "aud": "showra-catalog",
        "sub": "showra-growth",
        "catalog_organization_id": ORG_ID,
        "scopes": ["catalog.portfolio.read"],
        "iat": 1_786_000_000,
        "exp": 1_786_000_120,
        "jti": "55555555-5555-4555-8555-555555555555",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "payload", "exception"),
    [
        (401, {"detail": "unauthorized"}, CatalogPortfolioAuthenticationError),
        (
            409,
            {"code": "CATALOG_PORTFOLIO_CURSOR_STALE"},
            CatalogPortfolioCursorChanged,
        ),
        (503, {"code": "CATALOG_UNAVAILABLE"}, CatalogPortfolioUnavailable),
    ],
)
async def test_http_gateway_maps_safe_failure_categories(
    status: int,
    payload: dict,
    exception: type[Exception],
) -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status, json=payload)),
        trust_env=False,
    )
    gateway = HttpCatalogPortfolioGateway(
        base_url="https://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        client=client,
    )

    with pytest.raises(exception):
        await gateway.fetch_portfolio_page(
            catalog_organization_id=ORG_ID,
            cursor="opaque",
            limit=50,
        )
    await client.aclose()


@pytest.mark.asyncio
async def test_http_gateway_rejects_cross_organization_response() -> None:
    payload = _index()
    payload["catalog_organization_id"] = str(uuid.uuid4())
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload)),
        trust_env=False,
    )
    gateway = HttpCatalogPortfolioGateway(
        base_url="https://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        client=client,
    )

    with pytest.raises(CatalogPortfolioScopeMismatch):
        await gateway.fetch_portfolio_page(
            catalog_organization_id=ORG_ID,
            cursor=None,
            limit=50,
        )
    await client.aclose()


def test_http_gateway_can_require_tls() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        HttpCatalogPortfolioGateway(
            base_url="http://catalog.internal/api/v1",
            token_provider=StaticTokenProvider(),
            tls_required=True,
        )


@pytest.mark.asyncio
async def test_gateway_owned_client_ignores_environment_proxy_and_disables_redirects() -> None:
    gateway = HttpCatalogPortfolioGateway(
        base_url="http://127.0.0.1:8000/api/v1",
        token_provider=StaticTokenProvider(),
        timeout_seconds=7.0,
    )

    assert gateway._client.trust_env is False
    assert gateway._client.follow_redirects is False
    assert gateway._client.timeout == httpx.Timeout(7.0)
    await gateway.aclose()


@pytest.mark.parametrize(
    ("base_url", "message"),
    [
        ("http://catalog.internal/api/v1", "loopback"),
        ("http://192.168.1.10/api/v1", "loopback"),
        ("https://user:password@catalog.internal/api/v1", "credentials"),
        ("https://catalog.internal/api/v1?tenant=other", "query or fragment"),
        ("https://catalog.internal/api/v1#other", "query or fragment"),
    ],
)
def test_http_gateway_rejects_unsafe_catalog_base_url(
    base_url: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        HttpCatalogPortfolioGateway(
            base_url=base_url,
            token_provider=StaticTokenProvider(),
        )


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:8000/api/v1",
        "http://127.0.0.2:8000/api/v1",
        "http://[::1]:8000/api/v1",
        "https://catalog.internal/api/v1",
    ],
)
@pytest.mark.asyncio
async def test_http_gateway_allows_https_or_explicit_local_loopback(base_url: str) -> None:
    gateway = HttpCatalogPortfolioGateway(
        base_url=base_url,
        token_provider=StaticTokenProvider(),
    )

    assert gateway._base_url == base_url
    await gateway.aclose()


@pytest.mark.asyncio
async def test_http_gateway_allows_explicitly_allowlisted_plain_http_host() -> None:
    gateway = HttpCatalogPortfolioGateway(
        base_url="http://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        plain_http_allowed_hosts=frozenset({"catalog.internal"}),
    )

    assert gateway._base_url == "http://catalog.internal/api/v1"
    await gateway.aclose()


@pytest.mark.asyncio
async def test_http_gateway_rejects_redirect_without_following_it() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://unexpected.example/catalog"},
        )

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        trust_env=False,
        follow_redirects=False,
    )
    gateway = HttpCatalogPortfolioGateway(
        base_url="https://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        client=client,
    )

    with pytest.raises(CatalogPortfolioConsistencyError, match="redirects are forbidden"):
        await gateway.fetch_portfolio_page(
            catalog_organization_id=ORG_ID,
            cursor=None,
            limit=50,
        )
    assert len(requests) == 1
    assert requests[0].url.host == "catalog.internal"
    await client.aclose()


@pytest.mark.asyncio
async def test_http_gateway_rejects_oversized_response_before_contract_parsing() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=b"x" * 1_025)),
        trust_env=False,
    )
    gateway = HttpCatalogPortfolioGateway(
        base_url="https://catalog.internal/api/v1",
        token_provider=StaticTokenProvider(),
        max_response_bytes=1_024,
        client=client,
    )

    with pytest.raises(CatalogPortfolioConsistencyError, match="byte limit"):
        await gateway.fetch_portfolio_page(
            catalog_organization_id=ORG_ID,
            cursor=None,
            limit=50,
        )
    await client.aclose()


@pytest.mark.asyncio
async def test_http_gateway_validates_injected_client_security_boundary() -> None:
    inherited_proxy_client = httpx.AsyncClient()
    redirecting_client = httpx.AsyncClient(
        trust_env=False,
        follow_redirects=True,
    )
    unbounded_client = httpx.AsyncClient(
        trust_env=False,
        timeout=None,
    )
    try:
        with pytest.raises(ValueError, match="trust_env=False"):
            HttpCatalogPortfolioGateway(
                base_url="https://catalog.internal/api/v1",
                token_provider=StaticTokenProvider(),
                client=inherited_proxy_client,
            )

        with pytest.raises(ValueError, match="disable redirects"):
            HttpCatalogPortfolioGateway(
                base_url="https://catalog.internal/api/v1",
                token_provider=StaticTokenProvider(),
                client=redirecting_client,
            )

        with pytest.raises(ValueError, match="per-phase timeouts"):
            HttpCatalogPortfolioGateway(
                base_url="https://catalog.internal/api/v1",
                token_provider=StaticTokenProvider(),
                client=unbounded_client,
            )
    finally:
        await inherited_proxy_client.aclose()
        await redirecting_client.aclose()
        await unbounded_client.aclose()
