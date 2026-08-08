import copy
from uuid import uuid4

import pytest

from portfolio.contracts import recompute_product_snapshot_content_hash
from portfolio.gateway import (
    CatalogGatewayCall,
    CatalogPortfolioConsistencyError,
    CatalogPortfolioCursorChanged,
    CatalogPortfolioGateway,
    CatalogPortfolioScopeMismatch,
    CatalogProductSnapshotHashMismatch,
    InMemoryCatalogPortfolioGateway,
    RecordingCatalogPortfolioGateway,
    fetch_verified_product_snapshot,
    scan_catalog_portfolio,
    verify_product_snapshot_content_hash,
)

HASH_A = "sha256:" + ("a" * 64)
HASH_B = "sha256:" + ("b" * 64)
ORGANIZATION_ID = "86f65fe9-53a3-4d46-a20d-b6cc04ad45f7"


def _product(number: int, *, content_hash: str = HASH_A) -> dict[str, object]:
    return {
        "product_id": f"00000000-0000-4000-8000-{number:012d}",
        "snapshot_id": f"10000000-0000-4000-8000-{number:012d}",
        "snapshot_version": number,
        "sequence": number,
        "name": f"粉末冶金件 {number}",
        "model_number": f"PM-{number:03d}",
        "category": "烧结传动件",
        "status": "PUBLISHED",
        "claim_summary": {"approved_count": 1, "critical_unknown_count": 0},
        "commercial_summary": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_status": "AVAILABLE",
        "certification_summary": [],
        "asset_summary": {
            "public_qa_passed_image_count": 2,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "content_hash": content_hash,
        "updated_at": "2026-08-06T00:00:00.000000Z",
    }


def _page(
    products: list[dict[str, object]],
    *,
    portfolio_cursor: str = HASH_A,
    indexed_product_count: int | None = None,
    next_cursor: str | None = None,
    organization_id: str = ORGANIZATION_ID,
) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": organization_id,
        "portfolio_cursor": portfolio_cursor,
        "indexed_product_count": (
            len(products) if indexed_product_count is None else indexed_product_count
        ),
        "products": products,
        "next_cursor": next_cursor,
        "generated_at": "2026-08-06T00:00:00.000000Z",
    }


def _snapshot(*, organization_id: str = ORGANIZATION_ID) -> dict[str, object]:
    product_id = str(uuid4())
    snapshot_id = str(uuid4())
    evidence_id = str(uuid4())
    document: dict[str, object] = {
        "contract_version": "1.0",
        "catalog_organization_id": organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": 2,
        "sequence": 4,
        "publication_status": "PUBLISHED",
        "product_name": "粉末冶金轴套",
        "model_number": "PM-B-002",
        "category": "烧结轴承件",
        "facts": [
            {
                "key": "density",
                "value": 6.8,
                "unit": "g/cm³",
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [evidence_id],
            }
        ],
        "approved_claims": [
            {
                "claim_id": "claim-density-v1",
                "key": "density",
                "text": "密度为 6.8 g/cm³。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {"allowed_regions": ["CN"]},
        "capacity_snapshot": {"status": "AVAILABLE"},
        "certification_snapshot": {},
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["SAMPLE_REQUEST"],
        "evidence_refs": [{"evidence_id": evidence_id, "content_hash": HASH_A}],
        "content_hash": HASH_A,
        "created_at": "2026-08-06T00:00:00.000000Z",
    }
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return document


def _evidence(snapshot: dict[str, object]) -> dict[str, object]:
    evidence_ref = snapshot["evidence_refs"][0]  # type: ignore[index]
    return {
        "contract_version": "1.0",
        "catalog_organization_id": snapshot["catalog_organization_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "product_id": snapshot["catalog_product_id"],
        "evidence": [
            {
                "evidence_id": evidence_ref["evidence_id"],
                "evidence_type": "USER_DECLARATION",
                "source_asset_id": None,
                "raw_text": "密度为 6.8 g/cm³。",
                "content_hash": evidence_ref["content_hash"],
            }
        ],
    }


def _event_page(*, after_cursor: int = 0) -> dict[str, object]:
    event_cursor = after_cursor + 1
    return {
        "contract_version": "1.0",
        "catalog_organization_id": ORGANIZATION_ID,
        "after_cursor": after_cursor,
        "last_event_cursor": event_cursor + 1,
        "events": [
            {
                "contract_version": "1.0",
                "event_id": str(uuid4()),
                "event_cursor": event_cursor,
                "event_type": "PRODUCT_UPDATED",
                "organization_id": ORGANIZATION_ID,
                "product_id": str(uuid4()),
                "snapshot_id": str(uuid4()),
                "snapshot_version": 2,
                "sequence": 4,
                "occurred_at": "2026-08-06T00:00:00.000000Z",
                "changed_fields": ["approved_claims"],
                "payload": {},
            }
        ],
        "next_cursor": event_cursor,
        "generated_at": "2026-08-06T00:00:00.000000Z",
    }


@pytest.mark.asyncio
async def test_scan_pins_one_portfolio_revision_and_records_exact_pagination() -> None:
    pages = {
        None: _page(
            [_product(1), _product(2)],
            indexed_product_count=3,
            next_cursor="opaque-page-2",
        ),
        "opaque-page-2": _page([_product(3)], indexed_product_count=3),
    }
    in_memory = InMemoryCatalogPortfolioGateway(portfolio_pages=pages)
    gateway = RecordingCatalogPortfolioGateway(in_memory)

    assert isinstance(in_memory, CatalogPortfolioGateway)
    assert isinstance(gateway, CatalogPortfolioGateway)

    scan = await scan_catalog_portfolio(
        gateway,
        catalog_organization_id=ORGANIZATION_ID,
        page_size=2,
    )

    assert scan.portfolio_cursor == HASH_A
    assert scan.indexed_product_count == 3
    assert scan.page_count == 2
    assert [item.name for item in scan.products] == [
        "粉末冶金件 1",
        "粉末冶金件 2",
        "粉末冶金件 3",
    ]
    assert gateway.calls == [
        CatalogGatewayCall(
            operation="fetch_portfolio_page",
            catalog_organization_id=ORGANIZATION_ID,
            cursor=None,
            limit=2,
        ),
        CatalogGatewayCall(
            operation="fetch_portfolio_page",
            catalog_organization_id=ORGANIZATION_ID,
            cursor="opaque-page-2",
            limit=2,
        ),
    ]


@pytest.mark.asyncio
async def test_scan_fails_closed_when_portfolio_cursor_changes_between_pages() -> None:
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={
            None: _page([_product(1)], indexed_product_count=2, next_cursor="next"),
            "next": _page(
                [_product(2)],
                portfolio_cursor=HASH_B,
                indexed_product_count=2,
            ),
        }
    )

    with pytest.raises(CatalogPortfolioCursorChanged, match="changed"):
        await scan_catalog_portfolio(
            gateway,
            catalog_organization_id=ORGANIZATION_ID,
            page_size=1,
        )

    assert [call.cursor for call in gateway.calls] == [None, "next"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["count_drift", "final_count", "duplicate", "loop"])
async def test_scan_rejects_internally_inconsistent_pagination(failure: str) -> None:
    first = _page([_product(1)], indexed_product_count=2, next_cursor="next")
    second = _page([_product(2)], indexed_product_count=2)
    if failure == "count_drift":
        second["indexed_product_count"] = 3
    elif failure == "final_count":
        second["products"] = []
    elif failure == "duplicate":
        second["products"] = [_product(1)]
    else:
        second["next_cursor"] = "next"

    gateway = InMemoryCatalogPortfolioGateway(portfolio_pages={None: first, "next": second})

    with pytest.raises(CatalogPortfolioConsistencyError):
        await scan_catalog_portfolio(
            gateway,
            catalog_organization_id=ORGANIZATION_ID,
            page_size=1,
        )


@pytest.mark.asyncio
async def test_scan_rejects_cross_organization_page() -> None:
    other_organization = str(uuid4())
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={
            None: _page([_product(1)], organization_id=other_organization),
        }
    )

    with pytest.raises(CatalogPortfolioScopeMismatch, match="different organization"):
        await scan_catalog_portfolio(
            gateway,
            catalog_organization_id=ORGANIZATION_ID,
        )


def test_snapshot_hash_verification_fails_on_any_included_content_change() -> None:
    snapshot = _snapshot()
    assert verify_product_snapshot_content_hash(snapshot).snapshot_id == snapshot["snapshot_id"]

    for mutate in (
        lambda value: value.update({"product_name": "被篡改的名称"}),
        lambda value: value.update({"sequence": 5}),
        lambda value: value.update({"created_at": "2026-08-06T00:00:00Z"}),
        lambda value: value["evidence_refs"][0].update({"content_hash": HASH_B}),
    ):
        tampered = copy.deepcopy(snapshot)
        mutate(tampered)
        with pytest.raises(CatalogProductSnapshotHashMismatch, match="canonical response"):
            verify_product_snapshot_content_hash(tampered)


def test_snapshot_hash_verification_compares_portfolio_index_declaration() -> None:
    snapshot = _snapshot()

    with pytest.raises(CatalogProductSnapshotHashMismatch, match="portfolio index"):
        verify_product_snapshot_content_hash(snapshot, expected_content_hash=HASH_B)


@pytest.mark.asyncio
async def test_fetch_verified_snapshot_enforces_scope_identity_and_hash() -> None:
    snapshot = _snapshot()
    snapshot_id = str(snapshot["snapshot_id"])
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page([])},
        product_snapshots={snapshot_id: snapshot},
    )

    verified = await fetch_verified_product_snapshot(
        gateway,
        catalog_organization_id=ORGANIZATION_ID,
        snapshot_id=snapshot_id,
        expected_product_id=str(snapshot["catalog_product_id"]),
        expected_content_hash=str(snapshot["content_hash"]),
    )

    assert verified.product_name == "粉末冶金轴套"
    assert gateway.calls[-1].operation == "fetch_product_snapshot"


@pytest.mark.asyncio
async def test_fetch_verified_snapshot_rejects_cross_scope_response() -> None:
    other_organization = str(uuid4())
    snapshot = _snapshot(organization_id=other_organization)
    snapshot_id = str(snapshot["snapshot_id"])
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page([])},
        product_snapshots={snapshot_id: snapshot},
    )

    with pytest.raises(CatalogPortfolioScopeMismatch, match="different organization"):
        await fetch_verified_product_snapshot(
            gateway,
            catalog_organization_id=ORGANIZATION_ID,
            snapshot_id=snapshot_id,
        )


@pytest.mark.asyncio
async def test_recording_gateway_covers_snapshot_and_evidence_reads() -> None:
    snapshot = _snapshot()
    snapshot_id = str(snapshot["snapshot_id"])
    in_memory = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page([])},
        product_snapshots={snapshot_id: snapshot},
        product_evidence={snapshot_id: _evidence(snapshot)},
        product_event_pages={0: _event_page()},
    )
    gateway = RecordingCatalogPortfolioGateway(in_memory)

    await gateway.fetch_product_snapshot(
        catalog_organization_id=ORGANIZATION_ID,
        snapshot_id=snapshot_id,
    )
    await gateway.fetch_product_evidence(
        catalog_organization_id=ORGANIZATION_ID,
        snapshot_id=snapshot_id,
    )
    event_page = await gateway.fetch_product_event_page(
        catalog_organization_id=ORGANIZATION_ID,
        after_cursor=0,
        limit=100,
    )

    assert [call.operation for call in gateway.calls] == [
        "fetch_product_snapshot",
        "fetch_product_evidence",
        "fetch_product_event_page",
    ]
    assert event_page.after_cursor == 0
    assert gateway.calls[-1].after_cursor == 0
