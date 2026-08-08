from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.utils import timezone

from portfolio import services as portfolio_services
from portfolio.contracts import CatalogProductEventV1, canonical_sha256
from portfolio.models import (
    CatalogEventReceipt,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogSyncStatus,
    PortfolioReadModel,
    ProductSnapshot,
)
from portfolio.services import (
    CurrentProductSnapshotUnavailable,
    _apply_verified_event,
    _load_catalog_scope,
    require_current_product_snapshot,
)
from team_runtime.models import TeamRuntimeBinding
from teams.models import CompanyGrowthTeam
from tests.test_market_research_ledger import _binding, _organization, _study
from tests.test_portfolio_persistence_models import _create_graph

pytestmark = pytest.mark.django_db(transaction=True)

LIVE_ROLE = "showra_growth_live"
FUNCTION_SIGNATURE = "public.growth_current_product_snapshot_guard(uuid,uuid,uuid)"


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("current ProductSnapshot lock/permission guards are PostgreSQL-only")


def _live_product_subject(slug: str):
    organization = _organization(slug)
    _binding(organization)
    now = timezone.now()
    study, _scheduled_for = _study(organization, now=now)
    product = ProductSnapshot.objects.select_related("portfolio_snapshot").get(
        id=study.product_snapshot_id
    )
    link = product.portfolio_snapshot.catalog_organization_link
    sync_state = CatalogPortfolioSyncState.objects.create(
        organization=organization,
        catalog_organization_link=link,
        contract_version=product.contract_version,
        portfolio_cursor=product.catalog_content_hash,
        indexed_product_count=1,
        observed_high_water_cursor=0,
        poll_generation=1,
        last_polled_at=now,
        status=CatalogSyncStatus.IDLE,
        last_synced_at=now,
        last_reconciled_at=now,
        last_error_code="",
    )
    projection = PortfolioReadModel.objects.get(
        organization=organization,
        catalog_product_id=product.catalog_product_id,
    )
    return organization, product, sync_state, projection


def _set_live_role(cursor) -> None:
    cursor.execute(f'SET LOCAL ROLE "{LIVE_ROLE}"')


def _reason_code(payload) -> str:
    if isinstance(payload, str):
        payload = json.loads(payload)
    return str(payload["reason_code"])


def test_postgres_guard_is_security_definer_and_only_live_worker_can_execute() -> None:
    _require_postgresql()
    organization, product, _sync_state, _projection = _live_product_subject(
        "current-snapshot-postgres-permissions"
    )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT prosecdef, proconfig, "
            "pg_get_functiondef(%s::regprocedure::oid) "
            "FROM pg_proc WHERE oid = %s::regprocedure",
            [FUNCTION_SIGNATURE, FUNCTION_SIGNATURE],
        )
        security_definer, config, definition = cursor.fetchone()
        assert security_definer is True
        assert "search_path=pg_catalog, public" in config
        assert "lock_timeout=2s" in config
        assert "statement_timeout=5s" in config
        assert "product.execution_mode = 'LIVE'" in definition
        assert "product.organization_id = expected_organization_id" in definition
        assert "showra.organization_id" in definition
        cursor.execute(
            "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
            [LIVE_ROLE, FUNCTION_SIGNATURE],
        )
        assert cursor.fetchone() == (True,)
        for denied_role in ("showra_growth_dry_run", "showra_growth_sandbox"):
            cursor.execute(
                "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
                [denied_role, FUNCTION_SIGNATURE],
            )
            assert cursor.fetchone() == (False,)
        cursor.execute(
            "SELECT EXISTS ("
            "  SELECT 1 FROM pg_proc AS p, "
            "       aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) AS acl "
            " WHERE p.oid = %s::regprocedure "
            "   AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'"
            ")",
            [FUNCTION_SIGNATURE],
        )
        assert cursor.fetchone() == (False,)

    with (
        pytest.raises(DatabaseError),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_live_role(cursor)
        cursor.execute("SELECT id FROM portfolio_catalogportfoliosyncstate LIMIT 1")

    # The worker gets only the scoped guard result, not direct control-table access.
    with transaction.atomic():
        with connection.cursor() as cursor:
            _set_live_role(cursor)
        result = require_current_product_snapshot(product, lock=True)

    assert result.enforced is True
    assert result.catalog_product_id == str(product.catalog_product_id)
    assert result.sync_state_id
    assert result.guard_function_version == "growth-current-product-snapshot-guard.v2"
    assert result.catalog_link_row_id == str(
        product.portfolio_snapshot.catalog_organization_link_id
    )
    assert result.projection_row_id
    assert result.poll_generation == 1
    assert result.last_event_cursor == result.observed_high_water_cursor == 0
    assert result.last_polled_at
    assert result.database_checked_at
    assert result.capacity_valid_until
    assert organization.id == product.organization_id

    dry_graph = _create_graph("current-snapshot-postgres-dry-scope")
    with transaction.atomic(), connection.cursor() as cursor:
        _set_live_role(cursor)
        cursor.execute("SELECT set_config('showra.organization_id', '', true)")
        cursor.execute(
            "SELECT public.growth_current_product_snapshot_guard(%s, %s, %s)",
            [
                str(product.id),
                str(organization.id),
                str(product.portfolio_snapshot.catalog_organization_link_id),
            ],
        )
        assert _reason_code(cursor.fetchone()[0]) == "CATALOG_TENANT_CONTEXT_MISSING"
        foreign_organization_id = uuid4()
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(organization.id)],
        )
        cursor.execute(
            "SELECT public.growth_current_product_snapshot_guard(%s, %s, %s)",
            [
                str(product.id),
                str(foreign_organization_id),
                str(product.portfolio_snapshot.catalog_organization_link_id),
            ],
        )
        assert _reason_code(cursor.fetchone()[0]) == "CATALOG_TENANT_CONTEXT_MISMATCH"
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(dry_graph["organization"].id)],
        )
        cursor.execute(
            "SELECT public.growth_current_product_snapshot_guard(%s, %s, %s)",
            [
                str(dry_graph["product_snapshot"].id),
                str(dry_graph["organization"].id),
                str(dry_graph["catalog_link"].id),
            ],
        )
        assert _reason_code(cursor.fetchone()[0]) == "CATALOG_PRODUCT_SNAPSHOT_SCOPE_MISMATCH"


def test_postgres_guard_locks_current_projection_through_delivery_transaction() -> None:
    _require_postgresql()
    _organization_row, product, _sync_state, projection = _live_product_subject(
        "current-snapshot-postgres-race"
    )
    update_started = threading.Event()

    def publish_new_sequence() -> int:
        close_old_connections()
        update_started.set()
        try:
            with transaction.atomic():
                return PortfolioReadModel.objects.filter(id=projection.id).update(
                    sequence=projection.sequence + 1
                )
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            result = require_current_product_snapshot(product, lock=True)
            assert result.reason_code == "CATALOG_CURRENT_SNAPSHOT_CONFIRMED"
            future = executor.submit(publish_new_sequence)
            assert update_started.wait(timeout=5)
            with pytest.raises(FutureTimeoutError):
                future.result(timeout=0.25)
        assert future.result(timeout=10) == 1

    with pytest.raises(
        CurrentProductSnapshotUnavailable,
        match="CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT",
    ):
        require_current_product_snapshot(product)


@pytest.mark.parametrize(
    ("updates", "reason_code"),
    [
        ({"last_polled_at": None}, "CATALOG_EVENT_POLL_LEASE_MISSING"),
        (
            {"last_polled_at": timezone.now() - timedelta(minutes=6)},
            "CATALOG_EVENT_POLL_LEASE_EXPIRED",
        ),
        (
            {"last_polled_at": timezone.now() + timedelta(minutes=1)},
            "CATALOG_EVENT_POLL_LEASE_EXPIRED",
        ),
        (
            {"observed_high_water_cursor": 1},
            "CATALOG_EVENT_HIGH_WATER_NOT_CURRENT",
        ),
    ],
)
def test_postgres_guard_requires_fresh_fully_drained_event_poll(
    updates: dict[str, object],
    reason_code: str,
) -> None:
    _require_postgresql()
    _organization_row, product, sync_state, _projection = _live_product_subject(
        f"current-snapshot-lease-{uuid4().hex}"
    )
    CatalogPortfolioSyncState.objects.filter(id=sync_state.id).update(**updates)

    with pytest.raises(CurrentProductSnapshotUnavailable, match=reason_code):
        require_current_product_snapshot(product)


@pytest.mark.parametrize(
    ("capacity_snapshot", "reason_code"),
    [
        ({"status": "UNKNOWN"}, "LIVE_CAPACITY_NOT_AVAILABLE"),
        (
            {"status": "AVAILABLE", "valid_until": "not-a-timestamp"},
            "LIVE_CAPACITY_VALID_UNTIL_INVALID",
        ),
        (
            {
                "status": "AVAILABLE",
                "valid_until": (timezone.now() - timedelta(seconds=1)).isoformat(),
            },
            "LIVE_CAPACITY_VALIDITY_EXPIRED",
        ),
    ],
)
def test_postgres_guard_revalidates_live_capacity_with_database_clock(
    capacity_snapshot: dict[str, object],
    reason_code: str,
) -> None:
    _require_postgresql()
    _organization_row, product, _sync_state, _projection = _live_product_subject(
        f"current-snapshot-capacity-{uuid4().hex}"
    )
    ProductSnapshot.objects.filter(id=product.id).update(capacity_snapshot=capacity_snapshot)
    product.refresh_from_db()

    with pytest.raises(CurrentProductSnapshotUnavailable, match=reason_code):
        require_current_product_snapshot(product)


def test_catalog_event_and_team_wake_path_serializes_after_delivery_lock_prefix(
    monkeypatch,
) -> None:
    _require_postgresql()
    organization, product, sync_state, projection = _live_product_subject(
        "current-snapshot-full-event-race"
    )
    runtime = TeamRuntimeBinding.objects.get(
        organization=organization,
        execution_mode="LIVE",
    )
    CompanyGrowthTeam.objects.filter(organization=organization).update(
        active_runtime_binding=runtime
    )
    new_snapshot_id = uuid4()
    new_hash = f"sha256:{'b' * 64}"
    event = CatalogProductEventV1.model_validate(
        {
            "contract_version": "1.0",
            "event_id": str(uuid4()),
            "event_cursor": 1,
            "event_type": "PRODUCT_UPDATED",
            "organization_id": str(
                product.portfolio_snapshot.catalog_organization_link.catalog_organization_id
            ),
            "product_id": str(product.catalog_product_id),
            "snapshot_id": str(new_snapshot_id),
            "snapshot_version": product.catalog_snapshot_version + 1,
            "sequence": product.sequence + 1,
            "occurred_at": timezone.now().isoformat(),
            "changed_fields": ["capacity_snapshot"],
            "payload": {
                "snapshot_id": str(new_snapshot_id),
                "content_hash": new_hash,
                "publication_status": "PUBLISHED",
            },
        }
    )
    projection_values = {
        "catalog_snapshot_id": new_snapshot_id,
        "catalog_snapshot_version": projection.catalog_snapshot_version + 1,
        "sequence": projection.sequence + 1,
        "contract_version": projection.contract_version,
        "product_name": projection.product_name,
        "model_number": projection.model_number,
        "category": projection.category,
        "publication_status": projection.publication_status,
        "claim_summary": projection.claim_summary,
        "commercial_summary": projection.commercial_summary,
        "capacity_status": projection.capacity_status,
        "certification_summary": projection.certification_summary,
        "asset_summary": projection.asset_summary,
        "content_hash": new_hash,
        "catalog_updated_at": timezone.now(),
        "reconcile_required": False,
    }
    scope = _load_catalog_scope(product.portfolio_snapshot.catalog_organization_link_id)
    original_wake = portfolio_services._record_catalog_team_wake
    wake_path_entered = threading.Event()

    def observed_wake(**kwargs):
        wake_path_entered.set()
        return original_wake(**kwargs)

    monkeypatch.setattr("portfolio.services._record_catalog_team_wake", observed_wake)
    delivery_prefix_locked = threading.Event()
    release_delivery = threading.Event()

    def hold_delivery_lock_prefix() -> str:
        close_old_connections()
        try:
            with transaction.atomic():
                frozen = ProductSnapshot.objects.select_related("portfolio_snapshot").get(
                    id=product.id
                )
                result = require_current_product_snapshot(frozen, lock=True)
                TeamRuntimeBinding.objects.select_for_update().get(id=runtime.id)
                delivery_prefix_locked.set()
                assert release_delivery.wait(timeout=5)
                return result.reason_code
        finally:
            connections["default"].close()

    def apply_complete_catalog_event():
        close_old_connections()
        try:
            return _apply_verified_event(
                scope,
                event,
                canonical_sha256(event),
                projection_values,
                allow_gap_after_reconcile=False,
            )
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        delivery_future = executor.submit(hold_delivery_lock_prefix)
        assert delivery_prefix_locked.wait(timeout=5)
        event_future = executor.submit(apply_complete_catalog_event)
        with pytest.raises(FutureTimeoutError):
            event_future.result(timeout=0.25)
        release_delivery.set()
        assert delivery_future.result(timeout=10) == "CATALOG_CURRENT_SNAPSHOT_CONFIRMED"
        event_result = event_future.result(timeout=10)

    assert event_result.outcome == "APPLIED"
    assert wake_path_entered.is_set()
    assert CatalogEventReceipt.objects.filter(event_id=event.event_id).count() == 1
    projection.refresh_from_db()
    sync_state.refresh_from_db()
    assert projection.catalog_snapshot_id == new_snapshot_id
    assert projection.sequence == product.sequence + 1
    assert sync_state.last_event_cursor == 1
    assert sync_state.observed_high_water_cursor == 0


def test_postgres_guard_maps_lock_timeout_to_stable_reason_code() -> None:
    _require_postgresql()
    _organization_row, product, _sync_state, _projection = _live_product_subject(
        "current-snapshot-lock-timeout"
    )
    link_id = product.portfolio_snapshot.catalog_organization_link_id
    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def hold_catalog_link_lock() -> None:
        close_old_connections()
        try:
            with transaction.atomic():
                CatalogOrganizationLink.objects.select_for_update().get(id=link_id)
                lock_acquired.set()
                assert release_lock.wait(timeout=5)
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(hold_catalog_link_lock)
        assert lock_acquired.wait(timeout=5)
        try:
            with pytest.raises(
                CurrentProductSnapshotUnavailable,
                match="CATALOG_CURRENT_SNAPSHOT_GUARD_LOCK_TIMEOUT",
            ):
                require_current_product_snapshot(product)
        finally:
            release_lock.set()
        future.result(timeout=10)
