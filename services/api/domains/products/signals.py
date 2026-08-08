import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from domains.assets.models import Asset

from .catalog_tasks import refresh_catalog_product_snapshot
from .models import (
    Evidence,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductSchemaState,
    ProductVariant,
    VariantAttributeValue,
)

logger = logging.getLogger(__name__)


def _enqueue(product_id) -> None:
    try:
        refresh_catalog_product_snapshot.delay(str(product_id))
    except Exception:
        # The periodic repair dispatcher is the durable fallback when the
        # low-latency post-commit hint cannot reach the broker.
        logger.exception("Failed to enqueue Catalog snapshot refresh for %s", product_id)


def _schedule(product_id) -> None:
    if product_id is None:
        return
    transaction.on_commit(lambda: _enqueue(product_id))


@receiver(post_save, sender=Product, dispatch_uid="catalog_snapshot_product_saved")
def product_saved(sender, instance, **kwargs):
    _schedule(instance.id)


@receiver(post_save, sender=Evidence, dispatch_uid="catalog_snapshot_evidence_saved")
@receiver(post_delete, sender=Evidence, dispatch_uid="catalog_snapshot_evidence_deleted")
@receiver(post_save, sender=ProductAttribute, dispatch_uid="catalog_snapshot_attribute_saved")
@receiver(post_delete, sender=ProductAttribute, dispatch_uid="catalog_snapshot_attribute_deleted")
@receiver(post_save, sender=ProductVariant, dispatch_uid="catalog_snapshot_variant_saved")
@receiver(post_delete, sender=ProductVariant, dispatch_uid="catalog_snapshot_variant_deleted")
@receiver(post_save, sender=ProductLocalization, dispatch_uid="catalog_snapshot_localization_saved")
@receiver(
    post_delete,
    sender=ProductLocalization,
    dispatch_uid="catalog_snapshot_localization_deleted",
)
@receiver(post_save, sender=ProductSchemaState, dispatch_uid="catalog_snapshot_schema_state_saved")
@receiver(
    post_delete,
    sender=ProductSchemaState,
    dispatch_uid="catalog_snapshot_schema_state_deleted",
)
@receiver(post_save, sender=Asset, dispatch_uid="catalog_snapshot_asset_saved")
@receiver(post_delete, sender=Asset, dispatch_uid="catalog_snapshot_asset_deleted")
def product_child_changed(sender, instance, **kwargs):
    _schedule(instance.product_id)


@receiver(
    post_save,
    sender=VariantAttributeValue,
    dispatch_uid="catalog_snapshot_variant_attribute_saved",
)
@receiver(
    post_delete,
    sender=VariantAttributeValue,
    dispatch_uid="catalog_snapshot_variant_attribute_deleted",
)
def variant_attribute_changed(sender, instance, **kwargs):
    product_id = (
        ProductVariant.objects.filter(id=instance.variant_id)
        .values_list("product_id", flat=True)
        .first()
    )
    _schedule(product_id)
