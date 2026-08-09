from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.utils import timezone

from organizations.models import Organization
from portfolio.models import (
    CatalogLinkStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogPublicationStatus,
    CatalogSyncStatus,
    PortfolioReadModel,
)
from portfolio.services import (
    CurrentProductSnapshotUnavailable,
    require_current_product_snapshot,
)
from teams.models import ExecutionMode

pytestmark = pytest.mark.django_db

HASH_A = "sha256:" + ("a" * 64)
HASH_B = "sha256:" + ("b" * 64)


def _current_graph(slug: str):
    now = timezone.now()
    organization = Organization.objects.create(name=slug, slug=slug)
    link = CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
        contract_version="1.0",
        status=CatalogLinkStatus.ACTIVE,
    )
    sync_state = CatalogPortfolioSyncState.objects.create(
        organization=organization,
        catalog_organization_link=link,
        contract_version="1.0",
        portfolio_cursor=HASH_A,
        indexed_product_count=1,
        observed_high_water_cursor=0,
        last_polled_at=now,
        status=CatalogSyncStatus.IDLE,
        last_synced_at=now,
        last_reconciled_at=now,
        last_error_code="",
    )
    product_id = uuid4()
    snapshot_id = uuid4()
    projection = PortfolioReadModel.objects.create(
        organization=organization,
        catalog_organization_link=link,
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=3,
        sequence=7,
        contract_version="1.0",
        product_name="粉末冶金齿轮",
        publication_status=CatalogPublicationStatus.PUBLISHED,
        claim_summary={"approved_count": 1},
        commercial_summary={"constraints_known": True},
        capacity_status="AVAILABLE",
        certification_summary=[],
        asset_summary={"page_payload_ready": True},
        content_hash=HASH_A,
        catalog_updated_at=now,
        reconcile_required=False,
    )
    frozen = SimpleNamespace(
        organization_id=organization.id,
        execution_mode=ExecutionMode.SANDBOX,
        simulation=False,
        portfolio_snapshot=SimpleNamespace(catalog_organization_link_id=link.id),
        catalog_product_id=product_id,
        catalog_snapshot_id=snapshot_id,
        catalog_snapshot_version=3,
        sequence=7,
        contract_version="1.0",
        publication_status=CatalogPublicationStatus.PUBLISHED,
        catalog_content_hash=HASH_A,
    )
    return frozen, link, sync_state, projection


def test_current_product_snapshot_guard_confirms_exact_healthy_projection() -> None:
    frozen, _link, sync_state, projection = _current_graph("current-product-healthy")

    result = require_current_product_snapshot(frozen)
    with transaction.atomic():
        locked_result = require_current_product_snapshot(frozen, lock=True)

    assert result.enforced is True
    assert result.reason_code == "CATALOG_CURRENT_SNAPSHOT_CONFIRMED"
    assert result.catalog_snapshot_id == str(projection.catalog_snapshot_id)
    assert result.sequence == projection.sequence
    assert result.content_hash == projection.content_hash
    assert result.sync_state_id == str(sync_state.id)
    assert (
        locked_result.as_fence_payload() | {"database_checked_at": result.database_checked_at}
        == result.as_fence_payload()
    )


@pytest.mark.parametrize(
    ("updates", "reason_code"),
    [
        ({"sequence": 8}, "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT"),
        ({"catalog_snapshot_id": uuid4()}, "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT"),
        ({"catalog_snapshot_version": 4}, "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT"),
        ({"content_hash": HASH_B}, "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT"),
        (
            {"publication_status": CatalogPublicationStatus.PAUSED},
            "CATALOG_PRODUCT_SNAPSHOT_NOT_CURRENT",
        ),
        ({"reconcile_required": True}, "CATALOG_PRODUCT_RECONCILIATION_REQUIRED"),
    ],
)
def test_current_product_snapshot_guard_rejects_changed_or_unreconciled_projection(
    updates: dict[str, object],
    reason_code: str,
) -> None:
    frozen, _link, _sync_state, projection = _current_graph(
        f"current-product-projection-{uuid4().hex}"
    )
    PortfolioReadModel.objects.filter(id=projection.id).update(**updates)

    with pytest.raises(CurrentProductSnapshotUnavailable, match=reason_code):
        require_current_product_snapshot(frozen)


@pytest.mark.parametrize(
    "sync_updates",
    [
        {"status": CatalogSyncStatus.FAILED, "last_error_code": "UPSTREAM_FAILED"},
        {"status": CatalogSyncStatus.RECONCILIATION_REQUIRED},
        {"last_synced_at": None},
        {"last_reconciled_at": None},
    ],
)
def test_current_product_snapshot_guard_rejects_unhealthy_sync(
    sync_updates: dict[str, object],
) -> None:
    frozen, _link, sync_state, _projection = _current_graph(f"current-product-sync-{uuid4().hex}")
    CatalogPortfolioSyncState.objects.filter(id=sync_state.id).update(**sync_updates)

    with pytest.raises(CurrentProductSnapshotUnavailable, match="CATALOG_SYNC_NOT_HEALTHY"):
        require_current_product_snapshot(frozen)


def test_current_product_snapshot_guard_rejects_non_published_current_product() -> None:
    frozen, _link, _sync_state, projection = _current_graph("current-product-paused")
    PortfolioReadModel.objects.filter(id=projection.id).update(
        publication_status=CatalogPublicationStatus.PAUSED
    )
    frozen.publication_status = CatalogPublicationStatus.PAUSED

    with pytest.raises(CurrentProductSnapshotUnavailable, match="CATALOG_PRODUCT_NOT_PUBLISHED"):
        require_current_product_snapshot(frozen)


@pytest.mark.django_db(transaction=True)
def test_current_product_snapshot_guard_requires_transaction_for_locked_check() -> None:
    frozen, _link, _sync_state, _projection = _current_graph("current-product-lock")

    with pytest.raises(
        CurrentProductSnapshotUnavailable,
        match="CURRENT_PRODUCT_SNAPSHOT_GUARD_REQUIRES_TRANSACTION",
    ):
        require_current_product_snapshot(frozen, lock=True)


def test_simulated_dry_run_uses_its_frozen_snapshot_without_live_catalog_dependency() -> None:
    frozen = SimpleNamespace(
        organization_id=uuid4(),
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        catalog_product_id=uuid4(),
        catalog_snapshot_id=uuid4(),
        catalog_snapshot_version=3,
        sequence=7,
        catalog_content_hash=HASH_A,
        publication_status=CatalogPublicationStatus.PUBLISHED,
    )

    result = require_current_product_snapshot(frozen, lock=True)

    assert result.enforced is False
    assert result.reason_code == "DRY_RUN_FROZEN_SNAPSHOT"


def test_live_currentness_rejects_non_model_subject() -> None:
    frozen, _link, _sync_state, _projection = _current_graph("live-non-model-rejected")
    frozen.execution_mode = ExecutionMode.LIVE

    with pytest.raises(
        CurrentProductSnapshotUnavailable,
        match="LIVE_CURRENT_SNAPSHOT_REQUIRES_PERSISTED_PRODUCT_SNAPSHOT",
    ):
        require_current_product_snapshot(frozen)


def test_live_currentness_rejects_non_postgresql_even_for_persisted_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from portfolio.models import ProductSnapshot
    from tests.test_portfolio_persistence_models import _create_graph

    graph = _create_graph("live-sqlite-rejected")
    ProductSnapshot.objects.filter(id=graph["product_snapshot"].id).update(
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario=None,
    )
    product = ProductSnapshot.objects.select_related("portfolio_snapshot").get(
        id=graph["product_snapshot"].id
    )

    # 本地测试库是 PostgreSQL，vendor 检查不会自然触发；伪装成非 PostgreSQL
    # 后端以验证 LIVE 行锁守卫的 fail-closed 分支
    # （LIVE_CURRENT_SNAPSHOT_REQUIRES_POSTGRESQL）。
    monkeypatch.setattr(connection, "vendor", "sqlite")

    with pytest.raises(
        CurrentProductSnapshotUnavailable,
        match="LIVE_CURRENT_SNAPSHOT_REQUIRES_POSTGRESQL",
    ):
        require_current_product_snapshot(product)
