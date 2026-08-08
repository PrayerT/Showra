from __future__ import annotations

import copy
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync

from organizations.models import Organization, OrganizationType
from portfolio.contracts import recompute_product_snapshot_content_hash
from portfolio.gateway import (
    CatalogPortfolioConsistencyError,
    CatalogPortfolioCursorChanged,
    CatalogProductSnapshotHashMismatch,
    InMemoryCatalogPortfolioGateway,
)
from portfolio.models import (
    CatalogEventReceipt,
    CatalogEventReceiptStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
)
from portfolio.services import (
    CatalogEventConflict,
    CatalogOrganizationLinkUnavailable,
    CatalogProjectionConflict,
    _begin_event_poll,
    _complete_event_poll,
    _load_catalog_scope,
    consume_catalog_product_event,
    poll_catalog_product_events,
    reconcile_catalog_portfolio,
)

pytestmark = pytest.mark.django_db

HASH_A = "sha256:" + ("a" * 64)
HASH_B = "sha256:" + ("b" * 64)


def _ids(number: int, version: int) -> tuple[str, str]:
    return (
        f"00000000-0000-4000-8000-{number:012d}",
        f"10000000-0000-4000-8000-{(number * 1000 + version):012d}",
    )


def _snapshot(
    *,
    catalog_organization_id: str,
    number: int,
    version: int = 1,
    sequence: int = 1,
    status: str = "PUBLISHED",
    created_at: str = "2026-08-06T00:00:00.000000Z",
) -> dict[str, object]:
    product_id, snapshot_id = _ids(number, version)
    document: dict[str, object] = {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "catalog_product_id": product_id,
        "snapshot_id": snapshot_id,
        "snapshot_version": version,
        "sequence": sequence,
        "publication_status": status,
        "product_name": f"粉末冶金件 {number}",
        "model_number": f"PM-{number:03d}",
        "category": "烧结传动件",
        "facts": [],
        "approved_claims": [],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_snapshot": {"status": "AVAILABLE"},
        "certification_snapshot": {"certifications": []},
        "asset_summary": {
            "public_qa_passed_image_count": 2,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": ["SAMPLE_REQUEST"],
        "evidence_refs": [],
        "content_hash": HASH_A,
        "created_at": created_at,
    }
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return document


def _index_product(snapshot: dict[str, object]) -> dict[str, object]:
    commercial = snapshot["commercial_constraints"]
    capacity = snapshot["capacity_snapshot"]
    certifications = snapshot["certification_snapshot"]
    return {
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": snapshot["snapshot_version"],
        "sequence": snapshot["sequence"],
        "name": snapshot["product_name"],
        "model_number": snapshot["model_number"],
        "category": snapshot["category"],
        "status": snapshot["publication_status"],
        "claim_summary": {"approved_count": 0, "critical_unknown_count": 0},
        "commercial_summary": commercial,
        "capacity_status": capacity["status"],  # type: ignore[index]
        "certification_summary": certifications["certifications"],  # type: ignore[index]
        "asset_summary": snapshot["asset_summary"],
        "content_hash": snapshot["content_hash"],
        "updated_at": snapshot["created_at"],
    }


def _page(
    *,
    catalog_organization_id: str,
    products: list[dict[str, object]],
    portfolio_cursor: str = HASH_A,
    indexed_product_count: int | None = None,
    next_cursor: str | None = None,
) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "portfolio_cursor": portfolio_cursor,
        "indexed_product_count": (
            len(products) if indexed_product_count is None else indexed_product_count
        ),
        "products": products,
        "next_cursor": next_cursor,
        "generated_at": "2026-08-06T01:00:00.000000Z",
    }


def _event(
    snapshot: dict[str, object],
    *,
    event_cursor: int,
    event_id: str | None = None,
    event_type: str = "PRODUCT_UPDATED",
) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "event_id": event_id or str(uuid4()),
        "event_cursor": event_cursor,
        "event_type": event_type,
        "organization_id": snapshot["catalog_organization_id"],
        "product_id": snapshot["catalog_product_id"],
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_version": snapshot["snapshot_version"],
        "sequence": snapshot["sequence"],
        "occurred_at": "2026-08-06T01:00:00.000000Z",
        "changed_fields": ["publication_status"],
        "payload": {
            "snapshot_id": snapshot["snapshot_id"],
            "content_hash": snapshot["content_hash"],
            "publication_status": snapshot["publication_status"],
        },
    }


def _event_page(
    *,
    catalog_organization_id: str,
    after_cursor: int,
    last_event_cursor: int,
    events: list[dict[str, object]],
    next_cursor: int | None,
) -> dict[str, object]:
    return {
        "contract_version": "1.0",
        "catalog_organization_id": catalog_organization_id,
        "after_cursor": after_cursor,
        "last_event_cursor": last_event_cursor,
        "events": events,
        "next_cursor": next_cursor,
        "generated_at": "2026-08-06T04:00:00.000000Z",
    }


@pytest.fixture
def catalog_link() -> CatalogOrganizationLink:
    organization = Organization.objects.create(
        name=f"同步测试 {uuid4()}",
        slug=f"portfolio-sync-{uuid4()}",
        type=OrganizationType.SUPPLIER,
    )
    return CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
    )


def _reconcile(
    link: CatalogOrganizationLink,
    gateway: InMemoryCatalogPortfolioGateway,
    **kwargs,
):
    return async_to_sync(reconcile_catalog_portfolio)(
        catalog_organization_link=link,
        gateway=gateway,
        **kwargs,
    )


def _consume(
    link: CatalogOrganizationLink,
    event: dict[str, object],
    gateway: InMemoryCatalogPortfolioGateway,
    **kwargs,
):
    return async_to_sync(consume_catalog_product_event)(
        catalog_organization_link=link,
        event=event,
        gateway=gateway,
        **kwargs,
    )


def _poll(
    link: CatalogOrganizationLink,
    gateway: InMemoryCatalogPortfolioGateway,
    **kwargs,
):
    return async_to_sync(poll_catalog_product_events)(
        catalog_organization_link=link,
        gateway=gateway,
        **kwargs,
    )


def test_event_polling_requires_initial_light_reconcile(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={},
        product_event_pages={
            0: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=0,
                last_event_cursor=0,
                events=[],
                next_cursor=None,
            )
        },
    )

    with pytest.raises(CatalogOrganizationLinkUnavailable, match="reconciled"):
        _poll(catalog_link, gateway)


def test_event_polling_drains_pages_and_resumes_from_durable_cursor(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    second = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
    )
    third = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=3,
        sequence=3,
    )
    event_one = _event(second, event_cursor=1)
    event_two = _event(third, event_cursor=2)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={},
        product_snapshots={
            str(second["snapshot_id"]): second,
            str(third["snapshot_id"]): third,
        },
        product_event_pages={
            0: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=0,
                last_event_cursor=2,
                events=[event_one],
                next_cursor=1,
            ),
            1: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=1,
                last_event_cursor=2,
                events=[event_two],
                next_cursor=None,
            ),
            2: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=2,
                last_event_cursor=2,
                events=[],
                next_cursor=None,
            ),
        },
    )

    first_poll = _poll(catalog_link, gateway, page_size=1)
    second_poll = _poll(catalog_link, gateway, page_size=1)

    assert first_poll.started_after_cursor == 0
    assert first_poll.completed_cursor == 2
    assert first_poll.observed_high_water_cursor == 2
    assert first_poll.page_count == 2
    assert first_poll.event_count == 2
    assert first_poll.applied_count == 2
    assert second_poll.started_after_cursor == 2
    assert second_poll.completed_cursor == 2
    assert second_poll.event_count == 0
    assert PortfolioReadModel.objects.get(organization=catalog_link.organization).sequence == 3
    assert CatalogEventReceipt.objects.filter(organization=catalog_link.organization).count() == 2
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == state.observed_high_water_cursor == 2
    assert state.last_polled_at is not None
    assert state.poll_generation == 2


def test_empty_event_poll_grants_database_currentness_lease(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )

    result = _poll(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={},
            product_event_pages={
                0: _event_page(
                    catalog_organization_id=catalog_org_id,
                    after_cursor=0,
                    last_event_cursor=0,
                    events=[],
                    next_cursor=None,
                )
            },
        ),
    )

    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert result.completed_cursor == result.observed_high_water_cursor == 0
    assert state.observed_high_water_cursor == state.last_event_cursor == 0
    assert state.last_polled_at is not None
    assert state.poll_generation == 1


def test_incomplete_or_failed_event_poll_leaves_lease_fail_closed(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    incomplete = InMemoryCatalogPortfolioGateway(
        portfolio_pages={},
        product_event_pages={
            0: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=0,
                last_event_cursor=1,
                events=[],
                next_cursor=None,
            )
        },
    )

    with pytest.raises(CatalogPortfolioConsistencyError, match="high-water"):
        _poll(catalog_link, incomplete)

    failed_state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert failed_state.last_polled_at is None
    assert failed_state.observed_high_water_cursor == 0

    recovered = _poll(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={},
            product_event_pages={
                0: _event_page(
                    catalog_organization_id=catalog_org_id,
                    after_cursor=0,
                    last_event_cursor=0,
                    events=[],
                    next_cursor=None,
                )
            },
        ),
    )
    recovered_state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert recovered.completed_cursor == 0
    assert recovered_state.last_polled_at is not None


def test_superseded_poll_generation_cannot_revive_newer_failed_lease(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    scope = _load_catalog_scope(catalog_link.id)
    cursor_a, generation_a = _begin_event_poll(scope)
    cursor_b, generation_b = _begin_event_poll(scope)

    with pytest.raises(CatalogPortfolioConsistencyError, match="superseded"):
        _complete_event_poll(
            scope,
            poll_generation=generation_a,
            completed_cursor=cursor_a,
            observed_high_water_cursor=cursor_a,
        )

    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert generation_b == generation_a + 1
    assert cursor_b == cursor_a
    assert state.last_polled_at is None


def test_initial_reconcile_commits_complete_light_index_without_loading_details(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    first = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    second = _snapshot(catalog_organization_id=catalog_org_id, number=2)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={
            None: _page(
                catalog_organization_id=catalog_org_id,
                products=[_index_product(first)],
                indexed_product_count=2,
                next_cursor="page-2",
            ),
            "page-2": _page(
                catalog_organization_id=catalog_org_id,
                products=[_index_product(second)],
                indexed_product_count=2,
            ),
        }
    )

    result = _reconcile(catalog_link, gateway, page_size=1)

    assert result.created_count == 2
    assert result.indexed_product_count == 2
    assert result.status == CatalogSyncStatus.IDLE
    assert PortfolioReadModel.objects.filter(organization=catalog_link.organization).count() == 2
    assert {call.operation for call in gateway.calls} == {"fetch_portfolio_page"}
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.portfolio_cursor == HASH_A
    assert state.indexed_product_count == 2
    assert state.last_reconciled_at is not None


def test_failed_paginated_reconcile_keeps_last_usable_projection(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    first = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(first)],
                )
            }
        ),
    )
    before = PortfolioReadModel.objects.get(organization=catalog_link.organization)

    second = _snapshot(catalog_organization_id=catalog_org_id, number=2)
    broken_gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={
            None: _page(
                catalog_organization_id=catalog_org_id,
                products=[_index_product(first)],
                indexed_product_count=2,
                next_cursor="next",
            ),
            "next": _page(
                catalog_organization_id=catalog_org_id,
                products=[_index_product(second)],
                portfolio_cursor=HASH_B,
                indexed_product_count=2,
            ),
        }
    )

    with pytest.raises(CatalogPortfolioCursorChanged):
        _reconcile(catalog_link, broken_gateway, page_size=1)

    after = PortfolioReadModel.objects.get(pk=before.pk)
    assert after.catalog_snapshot_id == before.catalog_snapshot_id
    assert after.sequence == before.sequence
    assert PortfolioReadModel.objects.filter(organization=catalog_link.organization).count() == 1
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.portfolio_cursor == HASH_A
    assert state.status == CatalogSyncStatus.FAILED
    assert state.last_error_code == "CatalogPortfolioCursorChanged"


def test_reconcile_rejects_sequence_regression_without_partial_update(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    current = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
    )
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(current)],
                )
            }
        ),
    )
    stale = _snapshot(catalog_organization_id=catalog_org_id, number=1)

    with pytest.raises(CatalogProjectionConflict, match="older"):
        _reconcile(
            catalog_link,
            InMemoryCatalogPortfolioGateway(
                portfolio_pages={
                    None: _page(
                        catalog_organization_id=catalog_org_id,
                        products=[_index_product(stale)],
                        portfolio_cursor=HASH_B,
                    )
                }
            ),
        )

    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 2
    assert str(row.catalog_snapshot_id) == current["snapshot_id"]


def test_reconcile_never_deletes_missing_published_product(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    first = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    second = _snapshot(catalog_organization_id=catalog_org_id, number=2)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(first), _index_product(second)],
                )
            }
        ),
    )

    result = _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(first)],
                    portfolio_cursor=HASH_B,
                )
            }
        ),
    )

    assert result.marked_reconcile_required_count == 1
    assert result.status == CatalogSyncStatus.RECONCILIATION_REQUIRED
    missing = PortfolioReadModel.objects.get(
        organization=catalog_link.organization,
        catalog_product_id=second["catalog_product_id"],
    )
    assert missing.reconcile_required is True
    assert missing.publication_status == "PUBLISHED"


def test_event_refreshes_one_verified_product_and_replay_is_idempotent(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    updated = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
        created_at="2026-08-06T02:00:00.000000Z",
    )
    event = _event(updated, event_cursor=1)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page(catalog_organization_id=catalog_org_id, products=[])},
        product_snapshots={str(updated["snapshot_id"]): updated},
    )

    applied = _consume(catalog_link, event, gateway)
    replay = _consume(catalog_link, event, gateway)

    assert applied.outcome == "APPLIED"
    assert replay.outcome == "DUPLICATE"
    assert replay.duplicate is True
    assert [call.operation for call in gateway.calls] == ["fetch_product_snapshot"]
    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 2
    assert row.content_hash == updated["content_hash"]
    receipt = CatalogEventReceipt.objects.get(event_id=event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.APPLIED
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == 1


def test_same_event_id_with_different_payload_is_conflict_and_does_not_overwrite(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    updated = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
    )
    event = _event(updated, event_cursor=1)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page(catalog_organization_id=catalog_org_id, products=[])},
        product_snapshots={str(updated["snapshot_id"]): updated},
    )
    _consume(catalog_link, event, gateway)
    conflicting = copy.deepcopy(event)
    conflicting["payload"]["unexpected_marker"] = "different"  # type: ignore[index]

    with pytest.raises(CatalogEventConflict, match="EVENT_ID_PAYLOAD_CONFLICT"):
        _consume(catalog_link, conflicting, gateway)

    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 2
    assert row.reconcile_required is True
    receipt = CatalogEventReceipt.objects.get(event_id=event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.CONFLICT
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.status == CatalogSyncStatus.RECONCILIATION_REQUIRED


def test_event_gap_runs_light_reconcile_then_applies_archived_snapshot(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    archived = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=3,
        sequence=3,
        status="ARCHIVED",
        created_at="2026-08-06T03:00:00.000000Z",
    )
    event = _event(
        archived,
        event_cursor=3,
        event_type="PRODUCT_ARCHIVED",
    )
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={
            None: _page(
                catalog_organization_id=catalog_org_id,
                products=[],
                portfolio_cursor=HASH_B,
            )
        },
        product_snapshots={str(archived["snapshot_id"]): archived},
    )

    result = _consume(catalog_link, event, gateway)

    assert result.outcome == "APPLIED"
    assert result.reconciliation_performed is True
    assert [call.operation for call in gateway.calls] == [
        "fetch_product_snapshot",
        "fetch_portfolio_page",
    ]
    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.publication_status == "ARCHIVED"
    assert row.sequence == 3
    assert row.reconcile_required is False
    receipt = CatalogEventReceipt.objects.get(event_id=event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.APPLIED
    assert receipt.reason_codes == ["RESOLVED_AFTER_FULL_RECONCILE"]
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == 3
    assert state.status == CatalogSyncStatus.IDLE


def test_event_gap_can_be_persisted_without_guessing_or_reconcile(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    future = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=3,
        sequence=3,
    )
    event = _event(future, event_cursor=3)
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page(catalog_organization_id=catalog_org_id, products=[])},
        product_snapshots={str(future["snapshot_id"]): future},
    )

    result = _consume(
        catalog_link,
        event,
        gateway,
        reconcile_on_gap=False,
    )

    assert result.outcome == "GAP"
    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 1
    assert row.reconcile_required is True
    receipt = CatalogEventReceipt.objects.get(event_id=event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.GAP
    assert set(receipt.reason_codes) == {"EVENT_CURSOR_GAP", "PRODUCT_SEQUENCE_GAP"}
    assert [call.operation for call in gateway.calls] == ["fetch_product_snapshot"]


def test_gap_replay_after_newer_reconcile_advances_cursor_and_poll_converges(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    gap_snapshot = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=3,
        sequence=3,
    )
    gap_event = _event(gap_snapshot, event_cursor=3)
    gap_gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={},
        product_snapshots={str(gap_snapshot["snapshot_id"]): gap_snapshot},
    )
    assert (
        _consume(
            catalog_link,
            gap_event,
            gap_gateway,
            reconcile_on_gap=False,
        ).outcome
        == "GAP"
    )

    reconciled_snapshot = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=4,
        sequence=4,
    )
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(reconciled_snapshot)],
                    portfolio_cursor=HASH_B,
                )
            }
        ),
    )

    replay_gateway = InMemoryCatalogPortfolioGateway(portfolio_pages={})
    recovered = _consume(catalog_link, gap_event, replay_gateway)

    assert recovered.outcome == "STALE"
    assert set(recovered.reason_codes) == {
        "STALE_PRODUCT_SEQUENCE",
        "RESOLVED_AFTER_FULL_RECONCILE",
    }
    assert replay_gateway.calls == []
    receipt = CatalogEventReceipt.objects.get(event_id=gap_event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.STALE
    assert receipt.applied_at is not None
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == 3

    next_snapshot = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=5,
        sequence=5,
    )
    next_event = _event(next_snapshot, event_cursor=4)
    poll_gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={},
        product_snapshots={str(next_snapshot["snapshot_id"]): next_snapshot},
        product_event_pages={
            3: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=3,
                last_event_cursor=4,
                events=[next_event],
                next_cursor=None,
            ),
            4: _event_page(
                catalog_organization_id=catalog_org_id,
                after_cursor=4,
                last_event_cursor=4,
                events=[],
                next_cursor=None,
            ),
        },
    )

    first_poll = _poll(catalog_link, poll_gateway)
    second_poll = _poll(catalog_link, poll_gateway)

    assert first_poll.started_after_cursor == 3
    assert first_poll.completed_cursor == 4
    assert first_poll.applied_count == 1
    assert second_poll.started_after_cursor == 4
    assert second_poll.completed_cursor == 4
    assert second_poll.event_count == 0

    conflicting = copy.deepcopy(gap_event)
    conflicting["payload"]["unexpected_marker"] = "different"  # type: ignore[index]
    with pytest.raises(CatalogEventConflict, match="EVENT_ID_PAYLOAD_CONFLICT"):
        _consume(catalog_link, conflicting, poll_gateway)


def test_failed_event_is_resolved_when_later_reconcile_supersedes_it(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    failed_snapshot = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=3,
        sequence=3,
    )
    failed_event = _event(failed_snapshot, event_cursor=3)
    tampered = copy.deepcopy(failed_snapshot)
    tampered["product_name"] = "被篡改的产品名"
    with pytest.raises(CatalogProductSnapshotHashMismatch):
        _consume(
            catalog_link,
            failed_event,
            InMemoryCatalogPortfolioGateway(
                portfolio_pages={},
                product_snapshots={str(failed_snapshot["snapshot_id"]): tampered},
            ),
        )
    assert (
        CatalogEventReceipt.objects.get(event_id=failed_event["event_id"]).status
        == CatalogEventReceiptStatus.FAILED
    )

    reconciled_snapshot = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=4,
        sequence=4,
    )
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(reconciled_snapshot)],
                    portfolio_cursor=HASH_B,
                )
            }
        ),
    )

    replay_gateway = InMemoryCatalogPortfolioGateway(portfolio_pages={})
    recovered = _consume(catalog_link, failed_event, replay_gateway)

    assert recovered.outcome == "STALE"
    assert "RESOLVED_AFTER_FULL_RECONCILE" in recovered.reason_codes
    assert replay_gateway.calls == []
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == 3


def test_invalid_event_snapshot_records_failure_without_overwriting_projection(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    updated = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
    )
    event = _event(updated, event_cursor=1)
    tampered = copy.deepcopy(updated)
    tampered["product_name"] = "被篡改的产品名"
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page(catalog_organization_id=catalog_org_id, products=[])},
        product_snapshots={str(updated["snapshot_id"]): tampered},
    )

    with pytest.raises(CatalogProductSnapshotHashMismatch):
        _consume(catalog_link, event, gateway)

    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 1
    assert row.product_name == initial["product_name"]
    assert row.reconcile_required is True
    receipt = CatalogEventReceipt.objects.get(event_id=event["event_id"])
    assert receipt.status == CatalogEventReceiptStatus.FAILED
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.status == CatalogSyncStatus.FAILED


def test_older_product_sequence_is_recorded_stale_without_regression(catalog_link):
    catalog_org_id = str(catalog_link.catalog_organization_id)
    initial = _snapshot(catalog_organization_id=catalog_org_id, number=1)
    _reconcile(
        catalog_link,
        InMemoryCatalogPortfolioGateway(
            portfolio_pages={
                None: _page(
                    catalog_organization_id=catalog_org_id,
                    products=[_index_product(initial)],
                )
            }
        ),
    )
    current = _snapshot(
        catalog_organization_id=catalog_org_id,
        number=1,
        version=2,
        sequence=2,
    )
    gateway = InMemoryCatalogPortfolioGateway(
        portfolio_pages={None: _page(catalog_organization_id=catalog_org_id, products=[])},
        product_snapshots={
            str(current["snapshot_id"]): current,
            str(initial["snapshot_id"]): initial,
        },
    )
    _consume(catalog_link, _event(current, event_cursor=1), gateway)

    stale = _consume(catalog_link, _event(initial, event_cursor=2), gateway)

    assert stale.outcome == "STALE"
    row = PortfolioReadModel.objects.get(organization=catalog_link.organization)
    assert row.sequence == 2
    state = CatalogPortfolioSyncState.objects.get(organization=catalog_link.organization)
    assert state.last_event_cursor == 2
