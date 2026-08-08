"""Replaceable Catalog portfolio gateway and fail-closed read helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from .contracts import (
    CatalogPortfolioIndexV1,
    CatalogPortfolioProductV1,
    CatalogProductEventPageV1,
    CatalogProductEvidenceV1,
    CatalogProductSnapshotV1,
    HashValue,
    recompute_product_snapshot_content_hash,
    validate_catalog_portfolio_index,
    validate_catalog_product_event_page,
    validate_catalog_product_evidence,
    validate_catalog_product_snapshot,
)


class CatalogPortfolioGatewayError(RuntimeError):
    """Base class for safe, fail-closed Catalog read failures."""


class CatalogPortfolioResourceNotFound(CatalogPortfolioGatewayError):
    pass


class CatalogPortfolioScopeMismatch(CatalogPortfolioGatewayError):
    pass


class CatalogPortfolioCursorChanged(CatalogPortfolioGatewayError):
    pass


class CatalogPortfolioConsistencyError(CatalogPortfolioGatewayError):
    pass


class CatalogProductSnapshotHashMismatch(CatalogPortfolioGatewayError):
    pass


@runtime_checkable
class CatalogPortfolioGateway(Protocol):
    """Read-only HTTP boundary; implementations must never use Catalog internals."""

    async def fetch_portfolio_page(
        self,
        *,
        catalog_organization_id: str,
        cursor: str | None,
        limit: int,
    ) -> CatalogPortfolioIndexV1: ...

    async def fetch_product_snapshot(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductSnapshotV1: ...

    async def fetch_product_evidence(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductEvidenceV1: ...

    async def fetch_product_event_page(
        self,
        *,
        catalog_organization_id: str,
        after_cursor: int,
        limit: int,
    ) -> CatalogProductEventPageV1: ...


GatewayOperation = Literal[
    "fetch_portfolio_page",
    "fetch_product_snapshot",
    "fetch_product_evidence",
    "fetch_product_event_page",
]


@dataclass(frozen=True, slots=True)
class CatalogGatewayCall:
    operation: GatewayOperation
    catalog_organization_id: str
    cursor: str | None = None
    snapshot_id: str | None = None
    limit: int | None = None
    after_cursor: int | None = None


@dataclass(frozen=True, slots=True)
class CatalogPortfolioScan:
    catalog_organization_id: str
    portfolio_cursor: str
    indexed_product_count: int
    products: tuple[CatalogPortfolioProductV1, ...]
    page_count: int


def verify_product_snapshot_content_hash(
    snapshot: CatalogProductSnapshotV1 | Mapping[str, Any],
    *,
    expected_content_hash: HashValue | str | None = None,
) -> CatalogProductSnapshotV1:
    """Validate a full response and compare its declared, computed and expected hashes."""

    parsed = validate_catalog_product_snapshot(snapshot)
    # Mapping is the primary path for a wire response.  It retains the exact JSON
    # lexical values; the DTO intentionally does the same for callers that already
    # validated at the HTTP adapter boundary.
    actual_content_hash = recompute_product_snapshot_content_hash(snapshot)
    if parsed.content_hash != actual_content_hash:
        raise CatalogProductSnapshotHashMismatch(
            "Catalog ProductSnapshot content_hash does not match canonical response"
        )
    if expected_content_hash is not None and expected_content_hash != actual_content_hash:
        raise CatalogProductSnapshotHashMismatch(
            "Catalog ProductSnapshot content_hash does not match the portfolio index"
        )
    return parsed


async def scan_catalog_portfolio(
    gateway: CatalogPortfolioGateway,
    *,
    catalog_organization_id: str,
    page_size: int = 100,
    max_pages: int = 10_000,
) -> CatalogPortfolioScan:
    """Read one complete portfolio revision without mixing pages from revisions."""

    if type(page_size) is not int or page_size < 1:
        raise ValueError("page_size must be a positive integer")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")

    pinned_portfolio_cursor: str | None = None
    pinned_product_count: int | None = None
    products: list[CatalogPortfolioProductV1] = []
    product_ids: set[str] = set()
    snapshot_ids: set[str] = set()
    requested_cursors: set[str] = set()
    next_cursor: str | None = None
    page_count = 0

    while True:
        if page_count >= max_pages:
            raise CatalogPortfolioConsistencyError(
                "Catalog portfolio pagination exceeded max_pages"
            )

        page = validate_catalog_portfolio_index(
            await gateway.fetch_portfolio_page(
                catalog_organization_id=catalog_organization_id,
                cursor=next_cursor,
                limit=page_size,
            )
        )
        page_count += 1

        if page.catalog_organization_id != catalog_organization_id:
            raise CatalogPortfolioScopeMismatch(
                "Catalog portfolio page belongs to a different organization"
            )

        if pinned_portfolio_cursor is None:
            pinned_portfolio_cursor = page.portfolio_cursor
            pinned_product_count = page.indexed_product_count
        elif page.portfolio_cursor != pinned_portfolio_cursor:
            raise CatalogPortfolioCursorChanged(
                "Catalog portfolio_cursor changed during paginated scan"
            )
        elif page.indexed_product_count != pinned_product_count:
            raise CatalogPortfolioConsistencyError(
                "Catalog indexed_product_count changed during paginated scan"
            )

        for product in page.products:
            if product.product_id in product_ids:
                raise CatalogPortfolioConsistencyError(
                    "Catalog portfolio repeated product_id across pages"
                )
            if product.snapshot_id in snapshot_ids:
                raise CatalogPortfolioConsistencyError(
                    "Catalog portfolio repeated snapshot_id across pages"
                )
            product_ids.add(product.product_id)
            snapshot_ids.add(product.snapshot_id)
            products.append(product)

        next_cursor = page.next_cursor
        if next_cursor is None:
            break
        if next_cursor in requested_cursors:
            raise CatalogPortfolioConsistencyError("Catalog portfolio pagination cursor looped")
        requested_cursors.add(next_cursor)

    if pinned_portfolio_cursor is None or pinned_product_count is None:
        raise CatalogPortfolioConsistencyError("Catalog portfolio scan returned no revision")
    if len(products) != pinned_product_count:
        raise CatalogPortfolioConsistencyError(
            "Catalog portfolio page total does not match indexed_product_count"
        )

    return CatalogPortfolioScan(
        catalog_organization_id=catalog_organization_id,
        portfolio_cursor=pinned_portfolio_cursor,
        indexed_product_count=pinned_product_count,
        products=tuple(products),
        page_count=page_count,
    )


async def fetch_verified_product_snapshot(
    gateway: CatalogPortfolioGateway,
    *,
    catalog_organization_id: str,
    snapshot_id: str,
    expected_content_hash: HashValue | str | None = None,
    expected_product_id: str | None = None,
) -> CatalogProductSnapshotV1:
    """Fetch a snapshot, enforce tenant/resource scope, then verify canonical content."""

    snapshot = await gateway.fetch_product_snapshot(
        catalog_organization_id=catalog_organization_id,
        snapshot_id=snapshot_id,
    )
    if snapshot.catalog_organization_id != catalog_organization_id:
        raise CatalogPortfolioScopeMismatch(
            "Catalog ProductSnapshot belongs to a different organization"
        )
    if snapshot.snapshot_id != snapshot_id:
        raise CatalogPortfolioScopeMismatch("Catalog returned a different ProductSnapshot")
    if expected_product_id is not None and snapshot.catalog_product_id != expected_product_id:
        raise CatalogPortfolioScopeMismatch(
            "Catalog ProductSnapshot belongs to a different product"
        )
    return verify_product_snapshot_content_hash(
        snapshot,
        expected_content_hash=expected_content_hash,
    )


class InMemoryCatalogPortfolioGateway:
    """Deterministic test gateway backed only by validated in-memory documents."""

    def __init__(
        self,
        *,
        portfolio_pages: Mapping[
            str | None,
            CatalogPortfolioIndexV1 | Mapping[str, Any],
        ],
        product_snapshots: Mapping[
            str,
            CatalogProductSnapshotV1 | Mapping[str, Any],
        ]
        | None = None,
        product_evidence: Mapping[
            str,
            CatalogProductEvidenceV1 | Mapping[str, Any],
        ]
        | None = None,
        product_event_pages: Mapping[
            int,
            CatalogProductEventPageV1 | Mapping[str, Any],
        ]
        | None = None,
    ) -> None:
        self._portfolio_pages = {
            cursor: validate_catalog_portfolio_index(page)
            for cursor, page in portfolio_pages.items()
        }
        self._product_snapshots = {
            str(snapshot_id): validate_catalog_product_snapshot(snapshot)
            for snapshot_id, snapshot in (product_snapshots or {}).items()
        }
        self._product_evidence = {
            str(snapshot_id): validate_catalog_product_evidence(evidence)
            for snapshot_id, evidence in (product_evidence or {}).items()
        }
        self._product_event_pages = {
            int(after_cursor): validate_catalog_product_event_page(page)
            for after_cursor, page in (product_event_pages or {}).items()
        }
        self.calls: list[CatalogGatewayCall] = []

    async def fetch_portfolio_page(
        self,
        *,
        catalog_organization_id: str,
        cursor: str | None,
        limit: int,
    ) -> CatalogPortfolioIndexV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_portfolio_page",
                catalog_organization_id=catalog_organization_id,
                cursor=cursor,
                limit=limit,
            )
        )
        try:
            return self._portfolio_pages[cursor]
        except KeyError as exc:
            raise CatalogPortfolioResourceNotFound(
                f"No in-memory Catalog portfolio page for cursor {cursor!r}"
            ) from exc

    async def fetch_product_snapshot(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductSnapshotV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_snapshot",
                catalog_organization_id=catalog_organization_id,
                snapshot_id=snapshot_id,
            )
        )
        try:
            return self._product_snapshots[snapshot_id]
        except KeyError as exc:
            raise CatalogPortfolioResourceNotFound(
                f"No in-memory Catalog ProductSnapshot {snapshot_id!r}"
            ) from exc

    async def fetch_product_evidence(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductEvidenceV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_evidence",
                catalog_organization_id=catalog_organization_id,
                snapshot_id=snapshot_id,
            )
        )
        try:
            return self._product_evidence[snapshot_id]
        except KeyError as exc:
            raise CatalogPortfolioResourceNotFound(
                f"No in-memory Catalog evidence bundle {snapshot_id!r}"
            ) from exc

    async def fetch_product_event_page(
        self,
        *,
        catalog_organization_id: str,
        after_cursor: int,
        limit: int,
    ) -> CatalogProductEventPageV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_event_page",
                catalog_organization_id=catalog_organization_id,
                after_cursor=after_cursor,
                limit=limit,
            )
        )
        try:
            page = self._product_event_pages[after_cursor]
        except KeyError as exc:
            raise CatalogPortfolioResourceNotFound(
                f"No in-memory Catalog product event page after {after_cursor}"
            ) from exc
        if page.catalog_organization_id != catalog_organization_id:
            raise CatalogPortfolioScopeMismatch(
                "Catalog product event page belongs to a different organization"
            )
        if page.after_cursor != after_cursor:
            raise CatalogPortfolioConsistencyError(
                "Catalog product event page does not match requested cursor"
            )
        return page


class RecordingCatalogPortfolioGateway:
    """Decorator that records calls made to any replaceable gateway."""

    def __init__(self, delegate: CatalogPortfolioGateway) -> None:
        self.delegate = delegate
        self.calls: list[CatalogGatewayCall] = []

    async def fetch_portfolio_page(
        self,
        *,
        catalog_organization_id: str,
        cursor: str | None,
        limit: int,
    ) -> CatalogPortfolioIndexV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_portfolio_page",
                catalog_organization_id=catalog_organization_id,
                cursor=cursor,
                limit=limit,
            )
        )
        return await self.delegate.fetch_portfolio_page(
            catalog_organization_id=catalog_organization_id,
            cursor=cursor,
            limit=limit,
        )

    async def fetch_product_snapshot(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductSnapshotV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_snapshot",
                catalog_organization_id=catalog_organization_id,
                snapshot_id=snapshot_id,
            )
        )
        return await self.delegate.fetch_product_snapshot(
            catalog_organization_id=catalog_organization_id,
            snapshot_id=snapshot_id,
        )

    async def fetch_product_evidence(
        self,
        *,
        catalog_organization_id: str,
        snapshot_id: str,
    ) -> CatalogProductEvidenceV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_evidence",
                catalog_organization_id=catalog_organization_id,
                snapshot_id=snapshot_id,
            )
        )
        return await self.delegate.fetch_product_evidence(
            catalog_organization_id=catalog_organization_id,
            snapshot_id=snapshot_id,
        )

    async def fetch_product_event_page(
        self,
        *,
        catalog_organization_id: str,
        after_cursor: int,
        limit: int,
    ) -> CatalogProductEventPageV1:
        self.calls.append(
            CatalogGatewayCall(
                operation="fetch_product_event_page",
                catalog_organization_id=catalog_organization_id,
                after_cursor=after_cursor,
                limit=limit,
            )
        )
        return await self.delegate.fetch_product_event_page(
            catalog_organization_id=catalog_organization_id,
            after_cursor=after_cursor,
            limit=limit,
        )
