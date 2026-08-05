import hashlib
import re
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import F

from domains.ai.models import GenerationJob

from .models import (
    AttributeDataType,
    AttributeDefinition,
    AttributeDefinitionStatus,
    AttributeOrigin,
    AttributeScope,
    Category,
    CategoryAttribute,
    CategoryAttributeStatus,
    Product,
    ProductSchemaState,
    SchemaAdaptationStatus,
)


def normalize_attribute_key(raw_key: str) -> str:
    normalized = re.sub(r"[^a-z0-9_-]+", "-", raw_key.strip().lower()).strip("-_")
    if normalized:
        return normalized[:120]
    digest = hashlib.sha1(raw_key.strip().encode()).hexdigest()[:16]
    return f"attribute-{digest}"


def infer_attribute_data_type(value: Any) -> str:
    if isinstance(value, bool):
        return AttributeDataType.BOOLEAN
    if isinstance(value, (int, float, Decimal)):
        return AttributeDataType.NUMBER
    if isinstance(value, list):
        return AttributeDataType.MULTI_ENUM
    return AttributeDataType.TEXT


def category_lineage(category: Category) -> list[Category]:
    lineage = []
    current: Category | None = category
    visited = set()
    while current is not None and current.id not in visited:
        visited.add(current.id)
        lineage.append(current)
        current = current.parent
    return list(reversed(lineage))


def descendant_category_ids(category: Category) -> list:
    discovered = [category.id]
    frontier = [category.id]
    while frontier:
        children = list(
            Category.objects.filter(
                organization=category.organization,
                parent_id__in=frontier,
            ).values_list("id", flat=True)
        )
        frontier = [item for item in children if item not in discovered]
        discovered.extend(frontier)
    return discovered


def effective_category_bindings(category: Category) -> list[CategoryAttribute]:
    effective: dict[str, CategoryAttribute] = {}
    for node in category_lineage(category):
        bindings = (
            CategoryAttribute.objects.filter(category=node)
            .select_related("attribute_definition")
            .order_by("display_order", "created_at")
        )
        for binding in bindings:
            definition_id = str(binding.attribute_definition_id)
            if binding.status == CategoryAttributeStatus.ACTIVE:
                effective[definition_id] = binding
            elif binding.status == CategoryAttributeStatus.DEPRECATED:
                effective.pop(definition_id, None)
    return sorted(
        effective.values(),
        key=lambda item: (item.display_order, item.attribute_definition.display_name),
    )


def find_matching_definition(
    *,
    organization,
    raw_name: str,
    scope: str,
) -> AttributeDefinition | None:
    normalized = normalize_attribute_key(raw_name)
    definitions = AttributeDefinition.objects.filter(
        organization=organization,
        scope=scope,
        status=AttributeDefinitionStatus.ACTIVE,
    )
    exact = definitions.filter(key=normalized).first()
    if exact is not None:
        return exact
    folded = raw_name.strip().casefold()
    for definition in definitions.only("id", "key", "display_name", "aliases"):
        names = [definition.display_name, *definition.aliases]
        if any(str(name).strip().casefold() == folded for name in names):
            return definition
    return None


def resolve_or_create_definition(
    *,
    organization,
    raw_name: str,
    display_name: str = "",
    scope: str = AttributeScope.PRODUCT,
    value: Any = None,
    unit: str = "",
) -> tuple[AttributeDefinition, bool]:
    existing = find_matching_definition(
        organization=organization,
        raw_name=raw_name,
        scope=scope,
    )
    if existing is not None:
        return existing, False
    label = (display_name or raw_name).strip()[:160]
    definition, created = AttributeDefinition.objects.get_or_create(
        organization=organization,
        key=normalize_attribute_key(raw_name),
        scope=scope,
        defaults={
            "display_name": label,
            "data_type": infer_attribute_data_type(value),
            "canonical_unit": unit.strip()[:32],
            "aliases": [raw_name] if raw_name != label else [],
            "status": AttributeDefinitionStatus.ACTIVE,
        },
    )
    return definition, created


def ensure_product_schema_state(product: Product) -> ProductSchemaState:
    version = product.category.schema_version if product.category_id else 0
    state, _ = ProductSchemaState.objects.get_or_create(
        organization=product.organization,
        product=product,
        defaults={
            "category": product.category,
            "applied_schema_version": 0,
            "target_schema_version": version,
            "status": (
                SchemaAdaptationStatus.QUEUED
                if product.category_id and version > 0
                else SchemaAdaptationStatus.CURRENT
            ),
        },
    )
    changed = False
    if state.category_id != product.category_id:
        state.category = product.category
        state.applied_schema_version = 0
        changed = True
    if state.target_schema_version != version:
        state.target_schema_version = version
        changed = True
    target_status = (
        SchemaAdaptationStatus.QUEUED
        if state.applied_schema_version < version
        else SchemaAdaptationStatus.CURRENT
    )
    if state.status != target_status:
        state.status = target_status
        changed = True
    if changed:
        state.save(
            update_fields=[
                "category",
                "applied_schema_version",
                "target_schema_version",
                "status",
                "updated_at",
            ]
        )
    return state


def _queue_schema_backfill(*, category: Category, version: int, actor_id=None) -> GenerationJob:
    job, _ = GenerationJob.objects.get_or_create(
        organization=category.organization,
        logical_task="category_schema_backfill",
        idempotency_key=f"category:{category.id}:schema:{version}",
        defaults={
            "input_payload": {
                "category_id": str(category.id),
                "schema_version": version,
                "actor_id": actor_id,
            }
        },
    )
    if job.status == "QUEUED":
        from .tasks import process_category_schema_backfill

        transaction.on_commit(lambda: process_category_schema_backfill.delay(str(job.id)))
    return job


def _bump_category_schema(*, category: Category, actor_id=None) -> tuple[GenerationJob, int]:
    affected_category_ids = descendant_category_ids(category)
    Category.objects.filter(id__in=affected_category_ids).update(
        schema_version=F("schema_version") + 1
    )
    category_versions = dict(
        Category.objects.filter(id__in=affected_category_ids).values_list("id", "schema_version")
    )
    affected_products = Product.objects.filter(
        organization=category.organization,
        category_id__in=affected_category_ids,
    )
    affected_count = affected_products.count()
    for product in affected_products.select_related("category").iterator():
        state, _ = ProductSchemaState.objects.get_or_create(
            organization=product.organization,
            product=product,
            defaults={"category": product.category},
        )
        state.category = product.category
        state.target_schema_version = category_versions[product.category_id]
        state.status = SchemaAdaptationStatus.QUEUED
        state.last_error_code = ""
        state.save(
            update_fields=[
                "category",
                "target_schema_version",
                "status",
                "last_error_code",
                "updated_at",
            ]
        )
    category.refresh_from_db(fields=["schema_version"])
    job = _queue_schema_backfill(
        category=category,
        version=category.schema_version,
        actor_id=actor_id,
    )
    return job, affected_count


@transaction.atomic
def bump_category_schema(*, category: Category, actor_id=None) -> tuple[GenerationJob, int]:
    locked = Category.objects.select_for_update().get(id=category.id)
    return _bump_category_schema(category=locked, actor_id=actor_id)


@transaction.atomic
def activate_category_attribute(
    *,
    category: Category,
    attribute_definition: AttributeDefinition,
    actor_id=None,
    origin: str = AttributeOrigin.USER,
    confidence: Decimal | float = 1,
    required: bool = False,
    filterable: bool = True,
    display_order: int | None = None,
) -> tuple[CategoryAttribute, GenerationJob | None, int]:
    if category.organization_id != attribute_definition.organization_id:
        raise ValueError("Category and attribute definition must belong to the same organization")
    locked_category = Category.objects.select_for_update().get(id=category.id)
    existing = CategoryAttribute.objects.filter(
        category=locked_category,
        attribute_definition=attribute_definition,
    ).first()
    was_active = existing is not None and existing.status == CategoryAttributeStatus.ACTIVE
    if display_order is None:
        last_order = (
            CategoryAttribute.objects.filter(category=locked_category)
            .order_by("-display_order")
            .values_list("display_order", flat=True)
            .first()
        )
        display_order = (last_order or 0) + 10
    binding, _ = CategoryAttribute.objects.update_or_create(
        category=locked_category,
        attribute_definition=attribute_definition,
        defaults={
            "organization": locked_category.organization,
            "required": required,
            "filterable": filterable,
            "display_order": display_order,
            "origin": origin,
            "confidence": confidence,
            "status": CategoryAttributeStatus.ACTIVE,
        },
    )
    if was_active:
        return binding, None, 0

    job, affected_count = _bump_category_schema(
        category=locked_category,
        actor_id=actor_id,
    )
    return binding, job, affected_count


@transaction.atomic
def activate_category_attributes(
    *,
    category: Category,
    attribute_definitions: Iterable[AttributeDefinition],
    actor_id=None,
    origin: str = AttributeOrigin.MODEL,
    confidence: Decimal | float = 1,
) -> tuple[list[CategoryAttribute], GenerationJob | None, int]:
    locked_category = Category.objects.select_for_update().get(id=category.id)
    bindings = []
    activated = False
    last_order = (
        CategoryAttribute.objects.filter(category=locked_category)
        .order_by("-display_order")
        .values_list("display_order", flat=True)
        .first()
        or 0
    )
    for definition in attribute_definitions:
        if definition.organization_id != locked_category.organization_id:
            raise ValueError(
                "Category and attribute definition must belong to the same organization"
            )
        existing = CategoryAttribute.objects.filter(
            category=locked_category,
            attribute_definition=definition,
        ).first()
        if existing is not None and existing.status == CategoryAttributeStatus.ACTIVE:
            bindings.append(existing)
            continue
        last_order += 10
        binding, _ = CategoryAttribute.objects.update_or_create(
            organization=locked_category.organization,
            category=locked_category,
            attribute_definition=definition,
            defaults={
                "required": False,
                "filterable": True,
                "display_order": existing.display_order if existing else last_order,
                "origin": origin,
                "confidence": confidence,
                "status": CategoryAttributeStatus.ACTIVE,
            },
        )
        bindings.append(binding)
        activated = True
    if not activated:
        return bindings, None, 0
    job, affected_count = _bump_category_schema(
        category=locked_category,
        actor_id=actor_id,
    )
    return bindings, job, affected_count


@transaction.atomic
def update_category_attribute(
    *, binding: CategoryAttribute, changes: dict[str, Any], actor_id=None
) -> tuple[CategoryAttribute, GenerationJob | None, int]:
    locked = (
        CategoryAttribute.objects.select_for_update().select_related("category").get(id=binding.id)
    )
    before = {
        "required": locked.required,
        "filterable": locked.filterable,
        "display_order": locked.display_order,
        "status": locked.status,
    }
    for field in before:
        if field in changes:
            setattr(locked, field, changes[field])
    after = {field: getattr(locked, field) for field in before}
    if before == after:
        return locked, None, 0
    locked.save(update_fields=[*changes.keys(), "updated_at"])
    schema_changed = (
        before["status"] == CategoryAttributeStatus.ACTIVE
        or after["status"] == CategoryAttributeStatus.ACTIVE
    )
    if not schema_changed:
        return locked, None, 0
    job, affected_count = _bump_category_schema(
        category=locked.category,
        actor_id=actor_id,
    )
    return locked, job, affected_count


def queue_product_schema_backfill(*, product: Product, actor_id=None) -> GenerationJob | None:
    state = ensure_product_schema_state(product)
    if product.category_id is None or state.target_schema_version == 0:
        return None
    job, _ = GenerationJob.objects.get_or_create(
        organization=product.organization,
        logical_task="attribute_backfill",
        idempotency_key=f"product:{product.id}:schema:{state.target_schema_version}",
        defaults={
            "input_payload": {
                "product_id": str(product.id),
                "category_id": str(product.category_id),
                "schema_version": state.target_schema_version,
                "actor_id": actor_id,
                "trigger": "category_assignment",
            }
        },
    )
    if job.status == "QUEUED":
        from .tasks import process_attribute_backfill

        transaction.on_commit(lambda: process_attribute_backfill.delay(str(job.id)))
    return job


def queue_uncategorized_products_for_classification(*, category: Category, actor_id=None) -> int:
    from .tasks import process_product_classification

    queued = 0
    for product in Product.objects.filter(
        organization=category.organization,
        category=None,
    ).iterator():
        job, created = GenerationJob.objects.get_or_create(
            organization=category.organization,
            logical_task="category_classification",
            idempotency_key=f"product:{product.id}:category-trigger:{category.id}",
            defaults={
                "input_payload": {
                    "product_id": str(product.id),
                    "actor_id": actor_id,
                    "trigger_category_id": str(category.id),
                }
            },
        )
        if created or job.status == "QUEUED":
            transaction.on_commit(
                lambda job_id=str(job.id): process_product_classification.delay(job_id)
            )
            queued += 1
    return queued


def active_definition_ids(bindings: Iterable[CategoryAttribute]) -> set[str]:
    return {str(binding.attribute_definition_id) for binding in bindings}
