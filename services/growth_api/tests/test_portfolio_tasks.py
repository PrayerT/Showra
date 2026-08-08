from __future__ import annotations

from unittest.mock import Mock
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from organizations.models import Organization, OrganizationType
from portfolio.models import (
    CatalogLinkStatus,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
)
from portfolio.tasks import (
    _poll,
    dispatch_catalog_event_polls,
    dispatch_catalog_reconciliations,
)

pytestmark = pytest.mark.django_db


def _link(*, status: str = CatalogLinkStatus.ACTIVE) -> CatalogOrganizationLink:
    organization = Organization.objects.create(
        name=f"Catalog task {uuid4()}",
        slug=f"catalog-task-{uuid4()}",
        type=OrganizationType.SUPPLIER,
    )
    return CatalogOrganizationLink.objects.create(
        organization=organization,
        catalog_organization_id=uuid4(),
        status=status,
    )


def test_reconcile_dispatches_only_active_catalog_links(monkeypatch) -> None:
    active = _link()
    _link(status=CatalogLinkStatus.DISABLED)
    delay = Mock()
    monkeypatch.setattr("portfolio.tasks.reconcile_catalog_link.delay", delay)

    count = dispatch_catalog_reconciliations()

    assert count == 1
    delay.assert_called_once_with(str(active.id))


def test_event_poll_requires_an_initialized_sync_state(monkeypatch) -> None:
    ready = _link()
    _link()
    CatalogPortfolioSyncState.objects.create(
        organization=ready.organization,
        catalog_organization_link=ready,
    )
    delay = Mock()
    monkeypatch.setattr("portfolio.tasks.poll_catalog_link_events.delay", delay)

    count = dispatch_catalog_event_polls()

    assert count == 1
    delay.assert_called_once_with(str(ready.id))


def test_gateway_factory_failure_invalidates_existing_poll_lease(monkeypatch) -> None:
    ready = _link()
    now = timezone.now()
    state = CatalogPortfolioSyncState.objects.create(
        organization=ready.organization,
        catalog_organization_link=ready,
        last_polled_at=now,
        poll_generation=4,
        last_synced_at=now,
        last_reconciled_at=now,
    )

    def fail_factory():
        raise RuntimeError("gateway configuration unavailable")

    monkeypatch.setattr("portfolio.tasks.catalog_portfolio_gateway_from_settings", fail_factory)

    with pytest.raises(RuntimeError, match="gateway configuration unavailable"):
        async_to_sync(_poll)(ready)

    state.refresh_from_db()
    assert state.last_polled_at is None
    assert state.poll_generation == 5
