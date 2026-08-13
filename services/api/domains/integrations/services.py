import csv
import io
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from domains.products.models import ProductVariant

from .models import (
    ExternalSkuMapping,
    InventoryDisplayMode,
    InventoryDisplayPolicy,
    InventorySnapshot,
    InventoryStatus,
    MappingSyncStatus,
)

REQUIRED_INVENTORY_COLUMNS = {
    "on_hand_quantity",
    "available_quantity",
    "source_updated_at",
}


def auto_map_exact_skus(*, connection, records):
    """Map provider SKUs only when they exactly match an unmapped Showra SKU."""

    payload_by_external_sku = {
        str(item.get("external_sku_id", "")).strip(): item
        for item in records
        if isinstance(item, dict) and str(item.get("external_sku_id", "")).strip()
    }
    if not payload_by_external_sku:
        return 0

    existing = ExternalSkuMapping.objects.filter(
        organization=connection.organization,
        connection=connection,
    )
    mapped_external_skus = set(existing.values_list("external_sku_id", flat=True))
    mapped_variant_ids = set(existing.values_list("variant_id", flat=True))
    variants = ProductVariant.objects.filter(
        organization=connection.organization,
        sku__in=payload_by_external_sku,
    ).order_by("sku")

    created = 0
    for variant in variants:
        if variant.sku in mapped_external_skus or variant.id in mapped_variant_ids:
            continue
        payload = payload_by_external_sku[variant.sku]
        ExternalSkuMapping.objects.create(
            organization=connection.organization,
            connection=connection,
            variant=variant,
            external_sku_id=variant.sku,
            external_product_id=str(payload.get("inventree_part_id", "")),
            sync_status=MappingSyncStatus.PENDING,
        )
        mapped_external_skus.add(variant.sku)
        mapped_variant_ids.add(variant.id)
        created += 1
    return created


def _decimal(value, field, row_number):
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} 必须是数字") from None
    if parsed < 0:
        raise ValueError(f"{field} 不能为负数")
    return parsed


def _datetime(value, row_number):
    parsed = parse_datetime(str(value).strip())
    if parsed is None:
        raise ValueError("source_updated_at 必须是带时区的 ISO 8601 时间")
    if timezone.is_naive(parsed):
        raise ValueError("source_updated_at 必须包含时区")
    return parsed


def _status(value, available):
    normalized = str(value or "").strip().upper()
    if normalized:
        allowed = {choice for choice, _ in InventoryStatus.choices}
        if normalized not in allowed:
            raise ValueError(f"inventory_status 必须是 {', '.join(sorted(allowed))} 之一")
        return normalized
    return InventoryStatus.OUT_OF_STOCK if available == 0 else InventoryStatus.IN_STOCK


def parse_inventory_csv(uploaded_file, *, organization, connection):
    if uploaded_file.size > 5 * 1024 * 1024:
        raise ValidationError({"file": "库存 CSV 不能超过 5 MB。"})
    try:
        text = uploaded_file.read().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValidationError({"file": "库存 CSV 必须使用 UTF-8 编码。"}) from error
    reader = csv.DictReader(io.StringIO(text))
    columns = set(reader.fieldnames or [])
    missing = REQUIRED_INVENTORY_COLUMNS - columns
    if missing:
        raise ValidationError({"file": f"缺少列：{', '.join(sorted(missing))}"})
    if "external_sku_id" not in columns and "sku" not in columns:
        raise ValidationError({"file": "必须包含 external_sku_id 或 sku 列。"})

    errors = []
    records = []
    seen = set()
    file_external_variants = {}
    file_variant_externals = {}
    rows = list(reader)
    if not rows:
        raise ValidationError({"file": "CSV 中没有库存数据。"})
    if len(rows) > 10000:
        raise ValidationError({"file": "单次最多导入 10,000 行库存数据。"})

    mapping_by_external = {
        item.external_sku_id: item
        for item in ExternalSkuMapping.objects.filter(
            organization=organization, connection=connection
        ).select_related("variant")
    }
    variants_by_sku = {
        item.sku: item for item in ProductVariant.objects.filter(organization=organization)
    }

    for row_number, row in enumerate(rows, start=2):
        try:
            external_sku_id = str(row.get("external_sku_id") or "").strip()
            sku = str(row.get("sku") or "").strip()
            mapping = mapping_by_external.get(external_sku_id) if external_sku_id else None
            variant = mapping.variant if mapping else variants_by_sku.get(sku)
            if variant is None:
                raise ValueError("找不到对应 SKU，请先创建 Showra SKU 或检查 external_sku_id 映射")
            if sku and variant.sku != sku:
                raise ValueError(f"external_sku_id 已映射到 {variant.sku}，与本行 sku={sku} 冲突")
            external_sku_id = external_sku_id or variant.sku
            existing_variant_mapping = next(
                (item for item in mapping_by_external.values() if item.variant_id == variant.id),
                None,
            )
            if (
                existing_variant_mapping
                and existing_variant_mapping.external_sku_id != external_sku_id
            ):
                raise ValueError(
                    f"SKU {variant.sku} 已映射到 {existing_variant_mapping.external_sku_id}"
                )
            if (
                external_sku_id in file_external_variants
                and file_external_variants[external_sku_id] != variant.id
            ):
                raise ValueError("同一 external_sku_id 不能对应多个 Showra SKU")
            if (
                variant.id in file_variant_externals
                and file_variant_externals[variant.id] != external_sku_id
            ):
                raise ValueError("同一 Showra SKU 不能对应多个 external_sku_id")
            file_external_variants[external_sku_id] = variant.id
            file_variant_externals[variant.id] = external_sku_id

            on_hand = _decimal(row.get("on_hand_quantity"), "on_hand_quantity", row_number)
            available = _decimal(row.get("available_quantity"), "available_quantity", row_number)
            reserved = _decimal(
                row.get("reserved_quantity") or 0,
                "reserved_quantity",
                row_number,
            )
            if available > on_hand:
                raise ValueError("available_quantity 不能大于 on_hand_quantity")
            if reserved > on_hand:
                raise ValueError("reserved_quantity 不能大于 on_hand_quantity")
            warehouse_id = str(row.get("warehouse_id") or "").strip()
            location_id = str(row.get("location_id") or "").strip()
            identity = (external_sku_id, warehouse_id, location_id)
            if identity in seen:
                raise ValueError("同一外部 SKU、仓库和库位在文件中重复")
            seen.add(identity)
            records.append(
                {
                    "variant": variant,
                    "external_sku_id": external_sku_id,
                    "external_product_id": str(row.get("external_product_id") or "").strip(),
                    "warehouse_id": warehouse_id,
                    "warehouse_name": str(row.get("warehouse_name") or "").strip(),
                    "location_id": location_id,
                    "location_name": str(row.get("location_name") or "").strip(),
                    "on_hand_quantity": on_hand,
                    "available_quantity": available,
                    "reserved_quantity": reserved,
                    "inventory_status": _status(row.get("inventory_status"), available),
                    "source_updated_at": _datetime(row.get("source_updated_at"), row_number),
                    "raw_payload": {key: value for key, value in row.items() if key},
                }
            )
        except ValueError as error:
            errors.append({"row": row_number, "message": str(error)})
    if errors:
        raise ValidationError({"rows": errors})
    return records


@transaction.atomic
def import_inventory_records(*, organization, connection, records):
    imported = 0
    skipped_older = 0
    mappings_created = 0
    now = timezone.now()
    for record in records:
        mapping, created = ExternalSkuMapping.objects.get_or_create(
            organization=organization,
            connection=connection,
            variant=record["variant"],
            defaults={
                "external_sku_id": record["external_sku_id"],
                "external_product_id": record["external_product_id"],
                "sync_status": MappingSyncStatus.SYNCED,
                "last_imported_at": now,
            },
        )
        if created:
            mappings_created += 1
        else:
            mapping.sync_status = MappingSyncStatus.SYNCED
            mapping.last_imported_at = now
            if record["external_product_id"]:
                mapping.external_product_id = record["external_product_id"]
            mapping.save(
                update_fields=[
                    "sync_status",
                    "last_imported_at",
                    "external_product_id",
                    "updated_at",
                ]
            )
        lookup = {
            "organization": organization,
            "connection": connection,
            "external_sku_id": record["external_sku_id"],
            "warehouse_id": record["warehouse_id"],
            "location_id": record["location_id"],
        }
        existing = InventorySnapshot.objects.filter(**lookup).first()
        if existing and existing.source_updated_at >= record["source_updated_at"]:
            skipped_older += 1
            continue
        defaults = {
            key: value for key, value in record.items() if key not in {"external_product_id"}
        }
        defaults.update({"sku_mapping": mapping, "synced_at": now})
        InventorySnapshot.objects.update_or_create(defaults=defaults, **lookup)
        imported += 1
    connection.last_sync_at = now
    connection.last_error_code = ""
    connection.save(update_fields=["last_sync_at", "last_error_code", "updated_at"])
    return {
        "imported": imported,
        "skipped_older": skipped_older,
        "mappings_created": mappings_created,
        "synced_at": now,
    }


def public_inventory_for_product(*, product, page_type):
    policy = InventoryDisplayPolicy.objects.filter(organization=product.organization).first()
    if policy is None or policy.mode == InventoryDisplayMode.HIDDEN:
        return None
    if policy.targeted_only and page_type == "PUBLIC_CATALOG":
        return None

    snapshots = InventorySnapshot.objects.filter(
        organization=product.organization,
        variant__product=product,
        connection__status__in=["ACTIVE", "ERROR", "PAUSED"],
    )
    latest_connection = (
        snapshots.values("connection_id")
        .annotate(latest=Max("source_updated_at"))
        .order_by("-latest")
        .first()
    )
    if latest_connection is None:
        return None
    snapshots = list(
        snapshots.filter(connection_id=latest_connection["connection_id"])
        .select_related("connection", "variant")
        .order_by("variant__sku")
    )
    cutoff = timezone.now() - timedelta(minutes=policy.stale_after_minutes)
    fresh = [item for item in snapshots if item.source_updated_at >= cutoff]
    connection_status = visible_connection_status = snapshots[0].connection.status
    stale = not fresh or connection_status != "ACTIVE"
    if stale and policy.hide_when_stale:
        return None
    visible = fresh or snapshots
    if not visible:
        return None

    available = sum((item.available_quantity for item in visible), Decimal("0"))
    if available == 0:
        aggregate_status = InventoryStatus.OUT_OF_STOCK
    elif any(item.inventory_status == InventoryStatus.LOW_STOCK for item in visible):
        aggregate_status = InventoryStatus.LOW_STOCK
    else:
        aggregate_status = InventoryStatus.IN_STOCK
    variants = []
    for variant_id in dict.fromkeys(item.variant_id for item in visible):
        variant_items = [item for item in visible if item.variant_id == variant_id]
        variant_available = sum((item.available_quantity for item in variant_items), Decimal("0"))
        variant_payload = {
            "variant_id": str(variant_id),
            "sku": variant_items[0].variant.sku,
            "status": (
                InventoryStatus.IN_STOCK if variant_available > 0 else InventoryStatus.OUT_OF_STOCK
            ),
        }
        if policy.mode == InventoryDisplayMode.EXACT_AVAILABLE:
            variant_payload["available_quantity"] = str(variant_available)
        variants.append(variant_payload)
    payload = {
        "mode": policy.mode,
        "status": aggregate_status,
        "source": visible[0].connection.name,
        "source_updated_at": max(item.source_updated_at for item in visible),
        "synced_at": max(item.synced_at for item in visible),
        "stale": stale,
        "connection_status": visible_connection_status,
        "is_snapshot": True,
        "allow_inquiry_when_unavailable": policy.allow_inquiry_when_unavailable,
        "variants": variants,
    }
    if policy.mode == InventoryDisplayMode.EXACT_AVAILABLE:
        payload["available_quantity"] = str(available)
    return payload
