"""Durable repair loop for immutable Catalog portfolio snapshots.

Model signals provide a low-latency hint after a product transaction commits,
but they are not the source of truth: a broker outage, process crash, or a
``QuerySet.update()`` can bypass that hint.  The periodic dispatcher therefore
re-enqueues every snapshot-eligible product.  ``ensure_catalog_product_snapshot``
is content-idempotent, so this closes the gap without creating duplicate
snapshots or events.
"""

from celery import shared_task

from .catalog_portfolio import SNAPSHOT_ELIGIBLE_STATUSES, ensure_catalog_product_snapshot
from .models import Product


@shared_task(
    bind=True,
    name="domains.products.refresh_catalog_product_snapshot",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=60,
    retry_jitter=True,
    max_retries=5,
)
def refresh_catalog_product_snapshot(self, product_id: str) -> dict[str, object]:
    del self
    try:
        snapshot, created, event = ensure_catalog_product_snapshot(product_id=product_id)
    except Product.DoesNotExist:
        return {
            "product_id": product_id,
            "outcome": "PRODUCT_NOT_FOUND",
            "created": False,
        }
    return {
        "product_id": product_id,
        "outcome": "CREATED" if created else "UNCHANGED",
        "created": created,
        "snapshot_id": str(snapshot.id) if snapshot is not None else None,
        "event_id": str(event.id) if event is not None else None,
    }


@shared_task(name="domains.products.dispatch_catalog_product_snapshot_repairs")
def dispatch_catalog_product_snapshot_repairs() -> int:
    """Fan out idempotent refreshes for all products visible to the contract."""

    product_ids = Product.objects.filter(status__in=SNAPSHOT_ELIGIBLE_STATUSES).values_list(
        "id", flat=True
    )
    dispatched = 0
    for product_id in product_ids.iterator(chunk_size=200):
        refresh_catalog_product_snapshot.delay(str(product_id))
        dispatched += 1
    return dispatched
