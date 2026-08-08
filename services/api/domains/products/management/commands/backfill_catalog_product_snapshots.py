from django.core.management.base import BaseCommand

from domains.products.catalog_portfolio import (
    SNAPSHOT_ELIGIBLE_STATUSES,
    ensure_catalog_product_snapshot,
)
from domains.products.models import Product


class Command(BaseCommand):
    help = "Create missing immutable Catalog snapshots and event outbox entries."

    def add_arguments(self, parser):
        parser.add_argument("--organization-id")

    def handle(self, *args, **options):
        products = Product.objects.filter(status__in=SNAPSHOT_ELIGIBLE_STATUSES).order_by(
            "organization_id", "id"
        )
        if options.get("organization_id"):
            products = products.filter(organization_id=options["organization_id"])
        created = 0
        unchanged = 0
        for product_id in products.values_list("id", flat=True).iterator():
            _, was_created, _ = ensure_catalog_product_snapshot(product_id=product_id)
            if was_created:
                created += 1
            else:
                unchanged += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"Catalog snapshot backfill complete: created={created}, unchanged={unchanged}."
            )
        )
