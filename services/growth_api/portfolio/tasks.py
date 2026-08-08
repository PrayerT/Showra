from __future__ import annotations

import asyncio
from dataclasses import asdict
from uuid import UUID

from asgiref.sync import sync_to_async
from celery import shared_task

from .http_gateway import catalog_portfolio_gateway_from_settings
from .models import CatalogLinkStatus, CatalogOrganizationLink
from .services import (
    invalidate_catalog_event_poll_lease,
    poll_catalog_product_events,
    reconcile_catalog_portfolio,
)


def _task_payload(result) -> dict:
    payload = asdict(result)
    return {key: str(value) if isinstance(value, UUID) else value for key, value in payload.items()}


async def _reconcile(link: CatalogOrganizationLink) -> dict:
    gateway = catalog_portfolio_gateway_from_settings()
    try:
        result = await reconcile_catalog_portfolio(
            catalog_organization_link=link,
            gateway=gateway,
        )
        return _task_payload(result)
    finally:
        await gateway.aclose()


async def _poll(link: CatalogOrganizationLink) -> dict:
    await sync_to_async(
        invalidate_catalog_event_poll_lease,
        thread_sensitive=True,
    )(catalog_organization_link=link)
    gateway = catalog_portfolio_gateway_from_settings()
    try:
        result = await poll_catalog_product_events(
            catalog_organization_link=link,
            gateway=gateway,
        )
        return _task_payload(result)
    finally:
        await gateway.aclose()


@shared_task(name="growth.portfolio.reconcile_catalog_link")
def reconcile_catalog_link(link_id: str) -> dict:
    link = CatalogOrganizationLink.objects.get(
        pk=UUID(link_id),
        status=CatalogLinkStatus.ACTIVE,
    )
    return asyncio.run(_reconcile(link))


@shared_task(name="growth.portfolio.poll_catalog_link_events")
def poll_catalog_link_events(link_id: str) -> dict:
    link = CatalogOrganizationLink.objects.get(
        pk=UUID(link_id),
        status=CatalogLinkStatus.ACTIVE,
    )
    return asyncio.run(_poll(link))


@shared_task(name="growth.portfolio.dispatch_catalog_reconciliations")
def dispatch_catalog_reconciliations() -> int:
    link_ids = CatalogOrganizationLink.objects.filter(
        status=CatalogLinkStatus.ACTIVE,
    ).values_list("id", flat=True)
    count = 0
    for link_id in link_ids.iterator(chunk_size=100):
        reconcile_catalog_link.delay(str(link_id))
        count += 1
    return count


@shared_task(name="growth.portfolio.dispatch_catalog_event_polls")
def dispatch_catalog_event_polls() -> int:
    link_ids = CatalogOrganizationLink.objects.filter(
        status=CatalogLinkStatus.ACTIVE,
        sync_state__isnull=False,
    ).values_list("id", flat=True)
    count = 0
    for link_id in link_ids.iterator(chunk_size=100):
        poll_catalog_link_events.delay(str(link_id))
        count += 1
    return count
