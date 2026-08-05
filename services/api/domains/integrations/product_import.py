import csv
import io
import json
import uuid
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from domains.products.models import (
    AttributeOrigin,
    AttributeScope,
    AttributeValueStatus,
    Category,
    Product,
    ProductAttribute,
    ProductStatus,
    ProductVariant,
    SourceType,
    VariantAttributeValue,
)
from domains.products.services import (
    activate_category_attributes,
    ensure_product_schema_state,
    normalize_attribute_key,
    resolve_or_create_definition,
)

from .models import ExternalSkuMapping, MappingSyncStatus

PRODUCT_IMPORT_POLICIES = {"CREATE_ONLY", "FILL_MISSING", "OVERWRITE_IMPORTED"}
PRODUCT_IMPORT_COLUMNS = {
    "product_id",
    "external_product_id",
    "external_sku_id",
    "sku",
    "product_name",
    "model_number",
    "description",
    "category_key",
    "category",
    "product_attributes_json",
    "variant_attributes_json",
    "moq",
    "price",
    "currency",
    "lead_time_days",
}


class ProductImportRowError(ValueError):
    def __init__(self, field, message):
        self.field = field
        super().__init__(message)


def _structured_error(row_number, field, message, original_row):
    return {
        "row": row_number,
        "field": field or "__row__",
        "message": str(message),
        "original_row": {
            str(key): "" if value is None else str(value)
            for key, value in (original_row or {}).items()
        },
    }


def _text(value):
    value = str(value or "").strip()
    if len(value) > 1 and value[0] == "'" and value[1] in "=+-@":
        return value[1:]
    return value


def _optional_uuid(value, field):
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        raise ProductImportRowError(field, f"{field} 必须是有效 UUID") from None


def _optional_decimal(value, field):
    if value in (None, ""):
        return None
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ProductImportRowError(field, f"{field} 必须是数字") from None
    if result < 0:
        raise ProductImportRowError(field, f"{field} 不能为负数")
    return result


def _optional_int(value, field):
    if value in (None, ""):
        return None
    try:
        result = int(str(value).strip())
    except ValueError:
        raise ProductImportRowError(field, f"{field} 必须是整数") from None
    if result < 0:
        raise ProductImportRowError(field, f"{field} 不能为负数")
    return result


def _attributes(value, field):
    if not _text(value):
        return {}
    if len(str(value)) > 100_000:
        raise ProductImportRowError(field, f"{field} 单元格不能超过 100 KB")
    try:
        payload = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise ProductImportRowError(field, f"{field} 必须是 JSON 对象") from None
    if not isinstance(payload, dict):
        raise ProductImportRowError(field, f"{field} 必须是 JSON 对象")
    normalized = {}
    for raw_key, raw_value in payload.items():
        if not str(raw_key).strip():
            raise ProductImportRowError(field, f"{field} 包含空属性名")
        item = (
            raw_value
            if isinstance(raw_value, dict) and "value" in raw_value
            else {"value": raw_value}
        )
        normalized[str(raw_key).strip()] = {
            "value": item.get("value"),
            "unit": _text(item.get("unit"))[:32],
            "display_name": _text(item.get("display_name"))[:160] or str(raw_key).strip()[:160],
        }
    return normalized


def parse_product_csv(uploaded_file, *, organization, connection, conflict_policy):
    if conflict_policy not in PRODUCT_IMPORT_POLICIES:
        raise ValidationError({"conflict_policy": "不支持的商品冲突策略。"})
    if uploaded_file.size > 10 * 1024 * 1024:
        raise ValidationError({"file": "商品 CSV 不能超过 10 MB。"})
    try:
        text = uploaded_file.read().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValidationError({"file": "商品 CSV 必须使用 UTF-8 编码。"}) from error
    reader = csv.DictReader(io.StringIO(text))
    columns = set(reader.fieldnames or [])
    if "sku" not in columns and "external_sku_id" not in columns:
        raise ValidationError({"file": "必须包含 sku 或 external_sku_id 列。"})
    unknown_columns = columns - PRODUCT_IMPORT_COLUMNS
    rows = list(reader)
    if not rows:
        raise ValidationError({"file": "CSV 中没有商品数据。"})
    if len(rows) > 10_000:
        raise ValidationError({"file": "单次最多导入 10,000 行商品数据。"})

    mappings_by_external = {
        item.external_sku_id: item
        for item in ExternalSkuMapping.objects.filter(
            organization=organization, connection=connection
        ).select_related("variant__product")
    }
    variants_by_sku = {
        item.sku: item
        for item in ProductVariant.objects.filter(organization=organization).select_related(
            "product"
        )
    }
    mappings_by_variant = {item.variant_id: item for item in mappings_by_external.values()}
    products_by_external_product = defaultdict(set)
    for item in mappings_by_external.values():
        if item.external_product_id:
            products_by_external_product[item.external_product_id].add(item.variant.product)
    errors = []
    records = []
    seen_skus = set()
    seen_external_skus = set()
    original_rows = {
        row_number: row for row_number, row in enumerate(rows, start=2)
    }

    for row_number, row in enumerate(rows, start=2):
        try:
            product_id = _optional_uuid(_text(row.get("product_id")), "product_id")
            external_product_id = _text(row.get("external_product_id"))[:255]
            external_sku_id = _text(row.get("external_sku_id"))[:255]
            sku = _text(row.get("sku"))[:160]
            product_name = _text(row.get("product_name"))[:255]
            model_number = _text(row.get("model_number"))[:255]
            mapping = mappings_by_external.get(external_sku_id) if external_sku_id else None
            existing_variant = mapping.variant if mapping else variants_by_sku.get(sku)
            if not sku and existing_variant:
                sku = existing_variant.sku
            if not sku:
                raise ProductImportRowError("sku", "新商品行必须填写 sku")
            external_sku_id = external_sku_id or sku
            if sku in seen_skus:
                raise ProductImportRowError("sku", f"文件内 SKU {sku} 重复")
            if external_sku_id in seen_external_skus:
                raise ProductImportRowError(
                    "external_sku_id",
                    f"文件内 external_sku_id {external_sku_id} 重复",
                )
            seen_skus.add(sku)
            seen_external_skus.add(external_sku_id)

            existing_product = None
            if product_id:
                existing_product = Product.objects.filter(
                    organization=organization, id=product_id
                ).first()
                if existing_product is None:
                    raise ProductImportRowError("product_id", "product_id 在当前企业中不存在")
            external_products = products_by_external_product.get(external_product_id, set())
            if len(external_products) > 1:
                raise ProductImportRowError(
                    "external_product_id",
                    "external_product_id 已指向多个 SPU，请先修复映射",
                )
            if external_products:
                external_product = next(iter(external_products))
                if existing_product and existing_product.id != external_product.id:
                    raise ProductImportRowError(
                        "product_id",
                        "product_id 与 external_product_id 指向不同商品",
                    )
                existing_product = external_product
            if existing_variant:
                if existing_variant.sku != sku:
                    raise ProductImportRowError(
                        "external_sku_id",
                        f"external_sku_id 已映射到 {existing_variant.sku}，与本行 sku 冲突"
                    )
                if existing_product and existing_variant.product_id != existing_product.id:
                    raise ProductImportRowError(
                        "product_id",
                        "product_id 与 SKU 映射指向不同商品",
                    )
                existing_product = existing_variant.product
                variant_mapping = mappings_by_variant.get(existing_variant.id)
                if variant_mapping and variant_mapping.external_sku_id != external_sku_id:
                    raise ProductImportRowError(
                        "sku",
                        f"SKU {sku} 已映射到 {variant_mapping.external_sku_id}",
                    )
            if existing_product is None and model_number:
                model_matches = list(
                    Product.objects.filter(
                        organization=organization,
                        model_number__value=model_number,
                    )[:2]
                )
                if len(model_matches) > 1:
                    raise ProductImportRowError(
                        "model_number",
                        "model_number 匹配到多个 SPU，请提供 product_id",
                    )
                if model_matches:
                    existing_product = model_matches[0]
            if conflict_policy == "CREATE_ONLY" and (
                existing_product or existing_variant or mapping
            ):
                raise ProductImportRowError(
                    "__row__",
                    "CREATE_ONLY 模式不允许更新已有商品、SKU 或映射",
                )

            if not (product_id or external_product_id or model_number):
                raise ProductImportRowError(
                    "external_product_id",
                    "必须填写 external_product_id、product_id 或 model_number 作为商品分组依据"
                )
            group_key = (
                f"product:{product_id}"
                if product_id
                else f"external:{external_product_id}"
                if external_product_id
                else f"model:{model_number.casefold()}"
            )
            currency = _text(row.get("currency")).upper()
            if currency and len(currency) != 3:
                raise ProductImportRowError("currency", "currency 必须是 3 位币种代码")
            records.append(
                {
                    "row": row_number,
                    "original_row": original_rows[row_number],
                    "group_key": group_key,
                    "product_id": product_id,
                    "external_product_id": external_product_id,
                    "external_sku_id": external_sku_id,
                    "sku": sku,
                    "product_name": product_name,
                    "model_number": model_number,
                    "description": _text(row.get("description")),
                    "category_key": _text(row.get("category_key"))[:120],
                    "category": _text(row.get("category"))[:160],
                    "product_attributes": _attributes(
                        row.get("product_attributes_json"), "product_attributes_json"
                    ),
                    "variant_attributes": _attributes(
                        row.get("variant_attributes_json"), "variant_attributes_json"
                    ),
                    "moq": _optional_int(row.get("moq"), "moq"),
                    "price": _optional_decimal(row.get("price"), "price"),
                    "currency": currency,
                    "lead_time_days": _optional_int(row.get("lead_time_days"), "lead_time_days"),
                    "existing_product": existing_product,
                    "existing_variant": existing_variant,
                    "existing_mapping": mapping,
                }
            )
        except ProductImportRowError as error:
            errors.append(
                _structured_error(
                    row_number,
                    error.field,
                    error,
                    original_rows[row_number],
                )
            )
        except ValueError as error:
            errors.append(
                _structured_error(
                    row_number,
                    "__row__",
                    error,
                    original_rows[row_number],
                )
            )

    groups = defaultdict(list)
    for record in records:
        groups[record["group_key"]].append(record)
    for group_records in groups.values():
        existing_products = {
            item["existing_product"].id
            for item in group_records
            if item["existing_product"] is not None
        }
        if len(existing_products) > 1:
            first = group_records[0]
            errors.append(
                _structured_error(
                    first["row"],
                    "product_id",
                    "同一商品分组指向多个已有 SPU",
                    first["original_row"],
                )
            )
        for field in [
            "product_name",
            "model_number",
            "description",
            "category_key",
            "category",
            "product_attributes",
        ]:
            values = [item[field] for item in group_records if item[field] not in ("", {})]
            if values and any(value != values[0] for value in values[1:]):
                first = group_records[0]
                errors.append(
                    _structured_error(
                        first["row"],
                        field,
                        f"同一商品的 {field} 在不同行中不一致",
                        first["original_row"],
                    )
                )
                continue
            if values:
                for item in group_records:
                    if item[field] in ("", {}):
                        item[field] = values[0]
        canonical_product = next(
            (
                item["existing_product"]
                for item in group_records
                if item["existing_product"] is not None
            ),
            None,
        )
        for item in group_records:
            item["existing_product"] = canonical_product

    if errors:
        raise ValidationError({"rows": errors})
    preview = {
        "total_rows": len(records),
        "product_groups": len(groups),
        "new_products": sum(1 for items in groups.values() if items[0]["existing_product"] is None),
        "updated_products": sum(
            1 for items in groups.values() if items[0]["existing_product"] is not None
        ),
        "new_variants": sum(1 for item in records if item["existing_variant"] is None),
        "updated_variants": sum(1 for item in records if item["existing_variant"] is not None),
        "mappings_to_create": sum(1 for item in records if item["existing_mapping"] is None),
        "ignored_columns": sorted(column for column in unknown_columns if column),
        "conflict_policy": conflict_policy,
    }
    return records, preview


def _fact(value):
    return {
        "value": value,
        "source_type": SourceType.IMPORTED,
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "unconfirmed",
    }


def _merge_fact(current, value, conflict_policy):
    if value in (None, ""):
        return current or _fact(None)
    current = current if isinstance(current, dict) else {}
    if current.get("value") in (None, ""):
        return _fact(value)
    if (
        conflict_policy == "OVERWRITE_IMPORTED"
        and current.get("source_type") == SourceType.IMPORTED
    ):
        return _fact(value)
    return current


def _can_replace_imported(current_value, previous_imported_value, conflict_policy):
    if current_value in (None, ""):
        return True
    if conflict_policy != "OVERWRITE_IMPORTED" or previous_imported_value is None:
        return False
    try:
        return Decimal(str(current_value)) == Decimal(str(previous_imported_value))
    except InvalidOperation:
        return str(current_value) == str(previous_imported_value)


def _upsert_product_attribute(
    *, organization, product, raw_key, item, conflict_policy, definitions
):
    definition, _ = resolve_or_create_definition(
        organization=organization,
        raw_name=raw_key,
        display_name=item["display_name"],
        scope=AttributeScope.PRODUCT,
        value=item["value"],
        unit=item["unit"],
    )
    definitions.add(definition)
    existing = ProductAttribute.objects.filter(
        product=product, attribute_definition=definition
    ).first()
    if existing is None:
        ProductAttribute.objects.create(
            organization=organization,
            product=product,
            attribute_definition=definition,
            key=definition.key,
            display_name=definition.display_name,
            value=item["value"],
            unit=item["unit"],
            source_type=SourceType.IMPORTED,
            evidence_ids=[],
            confidence=1,
            confirmation_status="unconfirmed",
            value_status=(
                AttributeValueStatus.PRESENT
                if item["value"] is not None
                else AttributeValueStatus.MISSING
            ),
        )
        return
    if existing.value is None or (
        conflict_policy == "OVERWRITE_IMPORTED" and existing.source_type == SourceType.IMPORTED
    ):
        existing.value = item["value"]
        existing.unit = item["unit"]
        existing.source_type = SourceType.IMPORTED
        existing.value_status = (
            AttributeValueStatus.PRESENT
            if item["value"] is not None
            else AttributeValueStatus.MISSING
        )
        existing.save(update_fields=["value", "unit", "source_type", "value_status", "updated_at"])


def _upsert_variant_attribute(
    *, organization, variant, raw_key, item, conflict_policy, definitions
):
    definition, _ = resolve_or_create_definition(
        organization=organization,
        raw_name=raw_key,
        display_name=item["display_name"],
        scope=AttributeScope.VARIANT,
        value=item["value"],
        unit=item["unit"],
    )
    definitions.add(definition)
    existing = VariantAttributeValue.objects.filter(
        variant=variant, attribute_definition=definition
    ).first()
    if existing is None:
        VariantAttributeValue.objects.create(
            organization=organization,
            variant=variant,
            attribute_definition=definition,
            value=item["value"],
            unit=item["unit"],
            value_status=(
                AttributeValueStatus.PRESENT
                if item["value"] is not None
                else AttributeValueStatus.MISSING
            ),
            source_type=SourceType.IMPORTED,
            evidence_ids=[],
            confidence=1,
        )
        return
    if existing.value is None or (
        conflict_policy == "OVERWRITE_IMPORTED" and existing.source_type == SourceType.IMPORTED
    ):
        existing.value = item["value"]
        existing.unit = item["unit"]
        existing.source_type = SourceType.IMPORTED
        existing.value_status = (
            AttributeValueStatus.PRESENT
            if item["value"] is not None
            else AttributeValueStatus.MISSING
        )
        existing.save(update_fields=["value", "unit", "source_type", "value_status", "updated_at"])


@transaction.atomic
def import_product_records(*, organization, connection, records, conflict_policy, actor_id=None):
    groups = defaultdict(list)
    for record in records:
        groups[record["group_key"]].append(record)
    result = {
        "processed_rows": len(records),
        "products_created": 0,
        "products_updated": 0,
        "variants_created": 0,
        "variants_updated": 0,
        "mappings_created": 0,
        "product_ids": [],
    }
    definitions_by_category = defaultdict(set)
    now = timezone.now()

    for group_records in groups.values():
        first = group_records[0]
        category = None
        if first["category_key"] or first["category"]:
            category_key = normalize_attribute_key(first["category_key"] or first["category"])
            category, _ = Category.objects.get_or_create(
                organization=organization,
                key=category_key,
                defaults={"display_name": first["category"] or first["category_key"]},
            )
        product = first["existing_product"]
        if product is None:
            product = Product.objects.create(
                organization=organization,
                capture_profile="FAST",
                status=ProductStatus.NEEDS_REVIEW,
                category=category,
                category_confidence=1 if category else None,
                category_source="IMPORT" if category else "",
                name=_fact(first["product_name"] or None),
                model_number=_fact(first["model_number"] or None),
                description=_fact(first["description"] or None),
                completeness={"total_score": 0},
                commercial_terms={},
            )
            result["products_created"] += 1
        else:
            product = Product.objects.select_for_update().get(id=product.id)
            product.name = _merge_fact(product.name, first["product_name"], conflict_policy)
            product.model_number = _merge_fact(
                product.model_number, first["model_number"], conflict_policy
            )
            product.description = _merge_fact(
                product.description, first["description"], conflict_policy
            )
            if category and (
                product.category_id is None
                or (conflict_policy == "OVERWRITE_IMPORTED" and product.category_source == "IMPORT")
            ):
                product.category = category
                product.category_confidence = 1
                product.category_source = "IMPORT"
            product.save(
                update_fields=[
                    "name",
                    "model_number",
                    "description",
                    "category",
                    "category_confidence",
                    "category_source",
                    "updated_at",
                ]
            )
            result["products_updated"] += 1
        ensure_product_schema_state(product)
        result["product_ids"].append(str(product.id))

        product_definitions = definitions_by_category[product.category_id]
        for raw_key, item in first["product_attributes"].items():
            _upsert_product_attribute(
                organization=organization,
                product=product,
                raw_key=raw_key,
                item=item,
                conflict_policy=conflict_policy,
                definitions=product_definitions,
            )

        for record in group_records:
            variant = record["existing_variant"]
            mapping = record["existing_mapping"]
            previous_values = mapping.sync_metadata.get("variant_fields", {}) if mapping else {}
            field_values = {
                "moq": record["moq"],
                "price": record["price"],
                "currency": record["currency"],
                "lead_time_days": record["lead_time_days"],
            }
            if variant is None:
                variant = ProductVariant.objects.create(
                    organization=organization,
                    product=product,
                    sku=record["sku"],
                    option_values={
                        key: item["value"] for key, item in record["variant_attributes"].items()
                    },
                    moq=record["moq"],
                    price=record["price"],
                    currency=record["currency"],
                    lead_time_days=record["lead_time_days"],
                    status="ACTIVE",
                )
                result["variants_created"] += 1
            else:
                variant = ProductVariant.objects.select_for_update().get(id=variant.id)
                if variant.product_id != product.id:
                    raise ValidationError(
                        {"rows": [{"row": record["row"], "message": "SKU 属于其他 SPU"}]}
                    )
                changed_fields = []
                for field, value in field_values.items():
                    if value in (None, ""):
                        continue
                    if _can_replace_imported(
                        getattr(variant, field), previous_values.get(field), conflict_policy
                    ):
                        setattr(variant, field, value)
                        changed_fields.append(field)
                if changed_fields:
                    variant.save(update_fields=[*changed_fields, "updated_at"])
                result["variants_updated"] += 1

            variant_definitions = definitions_by_category[product.category_id]
            for raw_key, item in record["variant_attributes"].items():
                _upsert_variant_attribute(
                    organization=organization,
                    variant=variant,
                    raw_key=raw_key,
                    item=item,
                    conflict_policy=conflict_policy,
                    definitions=variant_definitions,
                )
            option_values = {
                value.attribute_definition.key: value.value
                for value in variant.attribute_values.select_related("attribute_definition").all()
            }
            if option_values != variant.option_values:
                variant.option_values = option_values
                variant.save(update_fields=["option_values", "updated_at"])

            mapping, created = ExternalSkuMapping.objects.update_or_create(
                organization=organization,
                connection=connection,
                variant=variant,
                defaults={
                    "external_sku_id": record["external_sku_id"],
                    "external_product_id": record["external_product_id"]
                    or (mapping.external_product_id if mapping else ""),
                    "sync_status": MappingSyncStatus.SYNCED,
                    "last_imported_at": now,
                    "last_error_code": "",
                    "sync_metadata": {
                        "variant_fields": {
                            **previous_values,
                            **{
                                key: str(value) if isinstance(value, Decimal) else value
                                for key, value in field_values.items()
                                if value not in (None, "")
                            },
                        }
                    },
                },
            )
            if created:
                result["mappings_created"] += 1

    for category_id, definitions in definitions_by_category.items():
        if category_id and definitions:
            category = Category.objects.get(id=category_id)
            activate_category_attributes(
                category=category,
                attribute_definitions=sorted(definitions, key=lambda item: item.key),
                actor_id=actor_id,
                origin=AttributeOrigin.IMPORT,
            )
    for product_id in set(result["product_ids"]):
        ensure_product_schema_state(Product.objects.select_related("category").get(id=product_id))
    connection.last_sync_at = now
    connection.last_error_code = ""
    connection.save(update_fields=["last_sync_at", "last_error_code", "updated_at"])
    result["product_ids"] = sorted(set(result["product_ids"]))
    result["synced_at"] = now
    return result
