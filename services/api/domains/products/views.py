import hashlib
from pathlib import Path
from uuid import uuid4

from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog, Notification
from domains.ai.models import GenerationJob
from domains.ai.serializers import GenerationJobSerializer
from domains.ai.types import LogicalTask
from domains.assets.models import Asset, AssetType
from domains.assets.storage.local import _save_private
from domains.capture.models import CaptureMedia
from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe
from domains.common.state_machine import InvalidStateTransition

from .enterprise_declarations import (
    EnterpriseDeclarationValidationError,
    validate_allowed_regions,
    validate_product_evidence_ids,
)
from .models import (
    AttributeDefinition,
    AttributeDefinitionStatus,
    AttributeOrigin,
    AttributeScope,
    Category,
    CategoryAttribute,
    ConfirmationStatus,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductLocalizationStatus,
    ProductStatus,
    ProductVariant,
    TableViewColumn,
    VariantAttributeValue,
)
from .serializers import (
    AttributeDefinitionCreateSerializer,
    AttributeDefinitionSerializer,
    AttributeDefinitionUpdateSerializer,
    CategoryAttributeCreateSerializer,
    CategoryAttributeSerializer,
    CategoryAttributeUpdateSerializer,
    CategoryCreateSerializer,
    CategorySerializer,
    CommercialFactUpdateSerializer,
    ProductAssetSerializer,
    ProductAssetVisibilitySerializer,
    ProductCreateSerializer,
    ProductFactUpdateSerializer,
    ProductImageBatchReviewSerializer,
    ProductImageReviewSerializer,
    ProductLocalizationBatchSerializer,
    ProductLocalizationSerializer,
    ProductSchemaStateSerializer,
    ProductSerializer,
    ProductThreeDReviewSerializer,
    ProductVariantCreateSerializer,
    ProductVariantSerializer,
)
from .services import (
    activate_category_attribute,
    activate_category_attributes,
    bump_category_schema,
    effective_category_bindings,
    ensure_product_schema_state,
    normalize_attribute_key,
    queue_product_schema_backfill,
    queue_uncategorized_products_for_classification,
    resolve_or_create_definition,
    update_category_attribute,
)
from .state_machines import PRODUCT_STATE_MACHINE
from .tasks import process_product_classification, process_product_generation

PRODUCT_WRITE_ROLES = {"OWNER", "ADMIN", "EDITOR"}

THREE_D_ANGLE_ALIASES = {
    "front": "front",
    "正面": "front",
    "left": "left",
    "左侧": "left",
    "right": "right",
    "右侧": "right",
    "side": "side",
    "侧面": "side",
    "back": "back",
    "rear": "back",
    "背面": "back",
}


def _three_d_angle_state(product, asset_kind, provider_key):
    assets = list(
        product.assets.filter(
            type=AssetType.ORIGINAL_IMAGE,
            generated=False,
            mime_type__in=["image/png", "image/jpeg"],
        )
        .exclude(qa_status="FAILED")
        .order_by("created_at")
    )
    media_ids = {str(source_id) for asset in assets for source_id in (asset.source_asset_ids or [])}
    media = {
        str(item.id): item
        for item in CaptureMedia.objects.filter(
            organization=product.organization, id__in=media_ids
        ).only("id", "metadata")
    }
    evidence = []
    unlabeled = []
    seen = set()
    for asset in assets:
        source_id = next(
            (str(item) for item in (asset.source_asset_ids or []) if str(item) in media), None
        )
        raw_angle = ""
        if source_id:
            raw_angle = str((media[source_id].metadata or {}).get("capture_angle") or "").strip()
        angle = THREE_D_ANGLE_ALIASES.get(raw_angle.lower(), "")
        if angle:
            seen.add(angle)
        else:
            unlabeled.append(str(asset.id))
        evidence.append(
            {
                "asset_id": str(asset.id),
                "capture_media_id": source_id,
                "capture_angle": raw_angle or None,
                "normalized_angle": angle or None,
                "simulated": False,
            }
        )
    required = (
        ["front", "left", "right", "back"] if asset_kind == "3d-high-quality" else ["front", "side"]
    )
    satisfied = set(seen)
    if "left" in seen or "right" in seen:
        satisfied.add("side")
    if provider_key == "fixture_3d":
        for index, item in enumerate(evidence[: len(required)]):
            if not item["normalized_angle"]:
                item["normalized_angle"] = required[index]
                item["simulated"] = True
                satisfied.add(required[index])
    missing = [angle for angle in required if angle not in satisfied]
    return {
        "required": required,
        "missing": missing,
        "evidence": evidence,
        "unlabeled": unlabeled,
        "asset_count": len(assets),
        "fixture_sequence_simulation": provider_key == "fixture_3d",
    }


def _products(organization):
    return (
        Product.objects.filter(organization=organization)
        .select_related("category")
        .prefetch_related(
            "evidences",
            "attributes__attribute_definition",
            "variants__attribute_values__attribute_definition",
            "assets",
            "localizations",
            "promotion_profiles__outbound_claims",
        )
    )


def _fact(value, *, source="declared", status_value="unconfirmed"):
    return {
        "value": value,
        "source_type": source,
        "evidence_ids": [],
        "confidence": 1 if source == "confirmed" else 0.8,
        "confirmation_status": status_value,
    }


HIGH_RISK_ATTRIBUTE_MARKERS = {
    "price",
    "moq",
    "lead_time",
    "dimension",
    "length",
    "width",
    "height",
    "size",
    "certification",
    "价格",
    "起订",
    "交期",
    "尺寸",
    "长度",
    "宽度",
    "高度",
    "认证",
}
HIGH_RISK_COMMERCIAL_FIELDS = {
    "price",
    "price_min",
    "price_max",
    "moq",
    "lead_time_days",
}


def _publish_blockers(product):
    blockers = []
    name = product.name if isinstance(product.name, dict) else {}
    if not str(name.get("value") or "").strip():
        blockers.append("商品名称不能为空。")
    elif name.get("confirmation_status") != ConfirmationStatus.CONFIRMED:
        blockers.append("商品名称尚未人工确认。")
    model_number = product.model_number if isinstance(product.model_number, dict) else {}
    if (
        str(model_number.get("value") or "").strip()
        and model_number.get("confirmation_status") != ConfirmationStatus.CONFIRMED
    ):
        blockers.append("产品型号尚未人工确认。")
    for attribute in product.attributes.filter(visibility="PUBLIC", value_status="PRESENT"):
        identity = f"{attribute.key} {attribute.display_name}".lower()
        if (
            any(marker in identity for marker in HIGH_RISK_ATTRIBUTE_MARKERS)
            and attribute.confirmation_status != ConfirmationStatus.CONFIRMED
        ):
            blockers.append(f"公开字段“{attribute.display_name}”尚未人工确认。")
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    confirmed_fields = set(terms.get("_confirmed_fields", []))
    for key in HIGH_RISK_COMMERCIAL_FIELDS:
        if terms.get(key) is not None and terms.get(key) != "" and key not in confirmed_fields:
            blockers.append(f"商业字段“{key}”尚未人工确认。")
    if product.certifications and "certifications" not in confirmed_fields:
        blockers.append("认证信息尚未人工确认。")
    has_public_image = (
        product.assets.filter(
            public_visibility="PUBLIC",
            qa_status="PASSED",
            mime_type__istartswith="image/",
        )
        .exclude(type=AssetType.ORIGINAL_IMAGE)
        .exists()
    )
    if not has_public_image:
        blockers.append("至少需要一张已审核并允许公开的产品图片。")
    return blockers


def _transition(product, target, *, actor, action, reason=""):
    try:
        PRODUCT_STATE_MACHINE.require_transition(product.status, target)
    except InvalidStateTransition as error:
        raise ValidationError({"status": str(error)}) from error
    before = product.status
    product.status = target
    fields = ["status", "updated_at"]
    if target == ProductStatus.ACTIVE:
        product.published_at = timezone.now()
        fields.append("published_at")
    product.save(update_fields=fields)
    AuditLog.objects.create(
        organization=product.organization,
        actor=actor,
        action=action,
        entity_type="Product",
        entity_id=product.id,
        before={"status": before},
        after={"status": target, "reason": reason},
    )


class ProductListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PRODUCT_WRITE_ROLES}

    def get(self, request):
        products = _products(request.organization).order_by("-updated_at")
        query = request.query_params.get("q", "").strip()
        status_filter = request.query_params.get("status", "").strip()
        category_filter = request.query_params.get("category_id", "").strip()
        if status_filter:
            products = products.filter(status=status_filter)
        if category_filter:
            products = products.filter(category_id=category_filter)
        if query:
            products = products.filter(name__value__icontains=query) | products.filter(
                model_number__value__icontains=query
            )
        return Response(ProductSerializer(products, many=True).data)

    def post(self, request):
        def create():
            serializer = ProductCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            category = None
            if data.get("category_id"):
                category = get_object_or_404(
                    Category,
                    id=data["category_id"],
                    organization=request.organization,
                )
            product = Product.objects.create(
                organization=request.organization,
                capture_profile=data.get("capture_profile", "FAST"),
                status=ProductStatus.DRAFT,
                name=data.get("name") or _fact(None),
                model_number=data.get("model_number") or _fact(None),
                category=category,
                category_confidence=1 if category else None,
                category_source="USER" if category else "",
                description=data.get("description") or _fact(None),
                commercial_terms=data.get("commercial_terms", {}),
                completeness={"total_score": 0},
            )
            ensure_product_schema_state(product)
            queue_product_schema_backfill(product=product, actor_id=request.user.id)
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="product.created",
                entity_type="Product",
                entity_id=product.id,
                after=json_safe(ProductSerializer(product).data),
            )
            return Response(ProductSerializer(product).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class ProductDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {
        "PATCH": PRODUCT_WRITE_ROLES,
        "DELETE": PRODUCT_WRITE_ROLES,
    }

    def get_object(self, request, pk):
        return get_object_or_404(_products(request.organization), id=pk)

    def get(self, request, pk):
        return Response(ProductSerializer(self.get_object(request, pk)).data)

    @transaction.atomic
    def delete(self, request, pk):
        product = self.get_object(request, pk)
        before = json_safe(ProductSerializer(product).data)
        try:
            product.delete()
        except ProtectedError as error:
            raise ValidationError(
                {"detail": "该商品已有询价、目录快照或推广资料，无法直接删除，建议归档。"}
            ) from error
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product.deleted",
            entity_type="Product",
            entity_id=product.id,
            before=before,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @transaction.atomic
    def patch(self, request, pk):
        product = self.get_object(request, pk)
        before = json_safe(ProductSerializer(product).data)
        allowed = {
            "name",
            "model_number",
            "description",
            "selling_points",
            "commercial_terms",
            "certifications",
            "category_id",
            "completeness",
        }
        category_changed = False
        for key, value in request.data.items():
            if key in allowed:
                if key == "category_id":
                    category = (
                        get_object_or_404(
                            Category,
                            id=value,
                            organization=request.organization,
                        )
                        if value
                        else None
                    )
                    category_changed = product.category_id != (category.id if category else None)
                    product.category = category
                    product.category_confidence = 1 if category else None
                    product.category_source = "USER" if category else ""
                else:
                    if key in {"certifications", "selling_points"}:
                        current_value = getattr(product, key)
                        terms = dict(product.commercial_terms or {})
                        confirmed_fields = set(terms.get("_confirmed_fields", []))
                        if key in confirmed_fields and value != current_value:
                            confirmed_fields.discard(key)
                            terms["_confirmed_fields"] = sorted(confirmed_fields)
                            metadata = dict(terms.get("_fact_metadata", {}) or {})
                            if key in metadata:
                                metadata[key] = {
                                    **metadata[key],
                                    "confirmation_status": "unconfirmed",
                                    "invalidated_at": timezone.now().isoformat(),
                                    "invalidated_by": request.user.id,
                                }
                                terms["_fact_metadata"] = metadata
                            product.commercial_terms = terms
                    if key == "commercial_terms":
                        incoming_terms = value if isinstance(value, dict) else {}
                        if any(str(item).startswith("_") for item in incoming_terms):
                            raise ValidationError(
                                {"commercial_terms": "内部确认元数据只能通过商业事实确认接口修改。"}
                            )
                        current_terms = (
                            product.commercial_terms
                            if isinstance(product.commercial_terms, dict)
                            else {}
                        )
                        preserved_internal = {
                            key: item
                            for key, item in current_terms.items()
                            if str(key).startswith("_")
                            and key not in {"_confirmed_fields", "_fact_metadata"}
                        }
                        confirmed_fields = set(current_terms.get("_confirmed_fields", []))
                        metadata = dict(current_terms.get("_fact_metadata", {}) or {})
                        for confirmed_key in list(confirmed_fields):
                            if confirmed_key not in incoming_terms or incoming_terms[
                                confirmed_key
                            ] != current_terms.get(confirmed_key):
                                confirmed_fields.discard(confirmed_key)
                                if confirmed_key in metadata:
                                    metadata[confirmed_key] = {
                                        **metadata[confirmed_key],
                                        "confirmation_status": "unconfirmed",
                                        "invalidated_at": timezone.now().isoformat(),
                                        "invalidated_by": request.user.id,
                                    }
                        value = {
                            **incoming_terms,
                            **preserved_internal,
                            "_confirmed_fields": sorted(confirmed_fields),
                            "_fact_metadata": metadata,
                        }
                    setattr(product, key, value)
        product.save()
        if category_changed:
            ensure_product_schema_state(product)
            queue_product_schema_backfill(product=product, actor_id=request.user.id)
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product.updated",
            entity_type="Product",
            entity_id=product.id,
            before=before,
            after=json_safe(ProductSerializer(product).data),
        )
        return Response(ProductSerializer(product).data)


class ProductAssetUploadView(OrganizationContextMixin, APIView):
    parser_classes = [MultiPartParser, FormParser]
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id):
        product = get_object_or_404(
            Product,
            id=product_id,
            organization=request.organization,
        )
        uploaded = request.FILES.get("image")
        if uploaded is None:
            raise ValidationError({"image": "请选择要上传的图片。"})
        mime_type = (uploaded.content_type or "image/jpeg").split(";", 1)[0].strip().lower()
        if not mime_type.startswith("image/"):
            raise ValidationError({"image": "只支持上传图片文件。"})
        if uploaded.size > settings.SHOWRA_MAX_UPLOAD_BYTES:
            raise ValidationError({"image": "图片超过允许大小。"})

        asset_id = uuid4()
        suffix = Path(uploaded.name or "").suffix.lower()[:12] or ".jpg"
        storage_key = (
            f"org/{request.organization.id}/products/{product.id}/original/{asset_id}{suffix}"
        )
        stored = _save_private(storage_key, uploaded.file, mime_type)
        asset = Asset.objects.create(
            organization=request.organization,
            product=product,
            type=AssetType.ORIGINAL_IMAGE,
            source_asset_ids=[],
            generated=False,
            quality_level="STANDARD",
            qa_status="NOT_REQUIRED",
            mime_type=mime_type,
            storage_key=stored.storage_key,
            public_visibility="PRIVATE",
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product.asset_uploaded",
            entity_type="Product",
            entity_id=product.id,
            after=json_safe({"asset_id": str(asset.id), "type": asset.type}),
        )
        return Response(ProductAssetSerializer(asset).data, status=status.HTTP_201_CREATED)


class CategoryListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PRODUCT_WRITE_ROLES}

    def get(self, request):
        categories = Category.objects.filter(organization=request.organization).order_by(
            "parent_id", "display_name"
        )
        return Response(CategorySerializer(categories, many=True).data)

    def post(self, request):
        def create():
            serializer = CategoryCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            parent = None
            if data.get("parent_id"):
                parent = get_object_or_404(
                    Category,
                    id=data["parent_id"],
                    organization=request.organization,
                )
            key = data.get("key") or normalize_attribute_key(data["display_name"])
            category = Category.objects.create(
                organization=request.organization,
                parent=parent,
                key=key,
                display_name=data["display_name"],
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="category.created",
                entity_type="Category",
                entity_id=category.id,
                after=json_safe(CategorySerializer(category).data),
            )
            queue_uncategorized_products_for_classification(
                category=category,
                actor_id=request.user.id,
            )
            return Response(CategorySerializer(category).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class CategoryDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": PRODUCT_WRITE_ROLES}

    def get_object(self, request, category_id):
        return get_object_or_404(
            Category,
            id=category_id,
            organization=request.organization,
        )

    def get(self, request, category_id):
        return Response(CategorySerializer(self.get_object(request, category_id)).data)

    def patch(self, request, category_id):
        category = self.get_object(request, category_id)
        before = CategorySerializer(category).data
        if "display_name" in request.data:
            category.display_name = str(request.data["display_name"]).strip()[:160]
        if "status" in request.data:
            category.status = str(request.data["status"])[:16]
        parent_changed = False
        if "parent_id" in request.data:
            parent_id = request.data["parent_id"]
            parent = (
                get_object_or_404(
                    Category,
                    id=parent_id,
                    organization=request.organization,
                )
                if parent_id
                else None
            )
            invalid_parent = parent and (
                parent.id == category.id or category.id in [item.id for item in _ancestors(parent)]
            )
            if invalid_parent:
                raise ValidationError({"parent_id": "分类不能成为自己的后代。"})
            parent_changed = category.parent_id != (parent.id if parent else None)
            category.parent = parent
        category.save()
        if parent_changed:
            bump_category_schema(category=category, actor_id=request.user.id)
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="category.updated",
            entity_type="Category",
            entity_id=category.id,
            before=before,
            after=json_safe(CategorySerializer(category).data),
        )
        return Response(CategorySerializer(category).data)


def _ancestors(category):
    result = []
    current = category.parent
    while current and current.id not in {item.id for item in result}:
        result.append(current)
        current = current.parent
    return result


class AttributeDefinitionListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PRODUCT_WRITE_ROLES}

    def get(self, request):
        definitions = AttributeDefinition.objects.filter(organization=request.organization)
        if scope := request.query_params.get("scope"):
            definitions = definitions.filter(scope=scope)
        if query := request.query_params.get("q", "").strip():
            definitions = definitions.filter(
                Q(key__icontains=query) | Q(display_name__icontains=query)
            )
        return Response(
            AttributeDefinitionSerializer(definitions.order_by("display_name"), many=True).data
        )

    def post(self, request):
        def create():
            serializer = AttributeDefinitionCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            key = data.get("key") or normalize_attribute_key(data["display_name"])
            definition = AttributeDefinition.objects.create(
                organization=request.organization,
                key=key,
                display_name=data["display_name"],
                scope=data["scope"],
                data_type=data["data_type"],
                canonical_unit=data.get("canonical_unit", ""),
                aliases=data.get("aliases", []),
                enum_options=data.get("enum_options", []),
                status=AttributeDefinitionStatus.ACTIVE,
            )
            return Response(
                AttributeDefinitionSerializer(definition).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class AttributeDefinitionDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": PRODUCT_WRITE_ROLES}

    def get_object(self, request, attribute_id):
        return get_object_or_404(
            AttributeDefinition,
            id=attribute_id,
            organization=request.organization,
        )

    def get(self, request, attribute_id):
        return Response(AttributeDefinitionSerializer(self.get_object(request, attribute_id)).data)

    def patch(self, request, attribute_id):
        definition = self.get_object(request, attribute_id)
        serializer = AttributeDefinitionUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = serializer.validated_data
        target = None
        if changes.get("merged_into_id"):
            target = get_object_or_404(
                AttributeDefinition,
                id=changes["merged_into_id"],
                organization=request.organization,
                scope=definition.scope,
                status=AttributeDefinitionStatus.ACTIVE,
            )
            if target.id == definition.id:
                raise ValidationError({"merged_into_id": "属性不能合并到自身。"})
        before = AttributeDefinitionSerializer(definition).data
        with transaction.atomic():
            for field in (
                "display_name",
                "canonical_unit",
                "aliases",
                "enum_options",
                "status",
            ):
                if field in changes:
                    setattr(definition, field, changes[field])
            if target is not None:
                definition.merged_into = target
            definition.save()

            affected_categories = list(
                Category.objects.filter(
                    attribute_bindings__attribute_definition=definition,
                    attribute_bindings__status="ACTIVE",
                ).distinct()
            )
            if definition.status in {"DEPRECATED", "MERGED"}:
                for binding in definition.category_bindings.filter(status="ACTIVE"):
                    binding.status = "DEPRECATED"
                    binding.save(update_fields=["status", "updated_at"])
                    if target is not None:
                        CategoryAttribute.objects.update_or_create(
                            organization=request.organization,
                            category=binding.category,
                            attribute_definition=target,
                            defaults={
                                "required": binding.required,
                                "filterable": binding.filterable,
                                "display_order": binding.display_order,
                                "origin": "USER",
                                "confidence": 1,
                                "status": "ACTIVE",
                            },
                        )
                if target is not None:
                    for value in definition.product_values.select_related("product"):
                        collision = (
                            ProductAttribute.objects.filter(
                                product=value.product,
                            )
                            .filter(Q(attribute_definition=target) | Q(key=target.key))
                            .exclude(id=value.id)
                        )
                        if collision.exists():
                            continue
                        value.attribute_definition = target
                        value.key = target.key
                        value.display_name = target.display_name
                        value.save(
                            update_fields=[
                                "attribute_definition",
                                "key",
                                "display_name",
                                "updated_at",
                            ]
                        )
                    for value in definition.variant_values.select_related("variant"):
                        if (
                            VariantAttributeValue.objects.filter(
                                variant=value.variant,
                                attribute_definition=target,
                            )
                            .exclude(id=value.id)
                            .exists()
                        ):
                            continue
                        value.attribute_definition = target
                        value.save(update_fields=["attribute_definition", "updated_at"])
                for category in affected_categories:
                    bump_category_schema(category=category, actor_id=request.user.id)
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="attribute_definition.updated",
            entity_type="AttributeDefinition",
            entity_id=definition.id,
            before=before,
            after=json_safe(AttributeDefinitionSerializer(definition).data),
        )
        return Response(AttributeDefinitionSerializer(definition).data)


class CategoryAttributeListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PRODUCT_WRITE_ROLES}

    def get_category(self, request, category_id):
        return get_object_or_404(
            Category,
            id=category_id,
            organization=request.organization,
        )

    def get(self, request, category_id):
        category = self.get_category(request, category_id)
        if request.query_params.get("effective", "true").lower() == "true":
            bindings = effective_category_bindings(category)
        else:
            bindings = CategoryAttribute.objects.filter(category=category).select_related(
                "attribute_definition"
            )
        return Response(CategoryAttributeSerializer(bindings, many=True).data)

    def post(self, request, category_id):
        category = self.get_category(request, category_id)
        serializer = CategoryAttributeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data.get("attribute_definition_id"):
            definition = get_object_or_404(
                AttributeDefinition,
                id=data["attribute_definition_id"],
                organization=request.organization,
            )
        else:
            definition_data = data["definition"]
            key = definition_data.get("key") or normalize_attribute_key(
                definition_data["display_name"]
            )
            definition, _ = AttributeDefinition.objects.get_or_create(
                organization=request.organization,
                key=key,
                scope=definition_data["scope"],
                defaults={
                    "display_name": definition_data["display_name"],
                    "data_type": definition_data["data_type"],
                    "canonical_unit": definition_data.get("canonical_unit", ""),
                    "aliases": definition_data.get("aliases", []),
                    "enum_options": definition_data.get("enum_options", []),
                    "status": AttributeDefinitionStatus.ACTIVE,
                },
            )
        binding, job, affected_count = activate_category_attribute(
            category=category,
            attribute_definition=definition,
            actor_id=request.user.id,
            origin=data["origin"],
            required=data["required"],
            filterable=data["filterable"],
            display_order=data.get("display_order"),
        )
        return Response(
            {
                "binding": CategoryAttributeSerializer(binding).data,
                "schema_version": binding.category.schema_version,
                "affected_product_count": affected_count,
                "backfill_job_id": str(job.id) if job else None,
            },
            status=status.HTTP_202_ACCEPTED if job else status.HTTP_200_OK,
        )


class CategoryAttributeDetailView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def patch(self, request, category_id, attribute_id):
        binding = get_object_or_404(
            CategoryAttribute.objects.select_related("category", "attribute_definition"),
            category_id=category_id,
            attribute_definition_id=attribute_id,
            organization=request.organization,
        )
        serializer = CategoryAttributeUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        binding, job, affected_count = update_category_attribute(
            binding=binding,
            changes=serializer.validated_data,
            actor_id=request.user.id,
        )
        return Response(
            {
                "binding": CategoryAttributeSerializer(binding).data,
                "schema_version": binding.category.schema_version,
                "affected_product_count": affected_count,
                "backfill_job_id": str(job.id) if job else None,
            },
            status=status.HTTP_202_ACCEPTED if job else status.HTTP_200_OK,
        )


class ProductTableSchemaView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": PRODUCT_WRITE_ROLES}

    fixed_columns = [
        {"key": "product", "display_name": "产品", "frozen": True},
        {"key": "status", "display_name": "状态", "frozen": False},
        {"key": "completeness", "display_name": "完整度", "frozen": False},
        {"key": "updated_at", "display_name": "最近更新", "frozen": False},
    ]

    def get(self, request):
        category_id = request.query_params.get("category_id")
        if not category_id:
            return Response(
                {
                    "category_id": None,
                    "schema_version": 0,
                    "fixed_columns": self.fixed_columns,
                    "dynamic_columns": [],
                }
            )
        category = get_object_or_404(
            Category,
            id=category_id,
            organization=request.organization,
        )
        return Response(self._schema_payload(request, category))

    def _schema_payload(self, request, category):
        bindings = effective_category_bindings(category)
        preferences = {
            str(item.attribute_definition_id): item
            for item in TableViewColumn.objects.filter(
                organization=request.organization,
                user=request.user,
                category=category,
            )
        }
        columns = []
        for binding in bindings:
            definition = binding.attribute_definition
            preference = preferences.get(str(definition.id))
            columns.append(
                {
                    "attribute_definition_id": str(definition.id),
                    "key": definition.key,
                    "display_name": definition.display_name,
                    "scope": definition.scope,
                    "data_type": definition.data_type,
                    "unit": definition.canonical_unit,
                    "required": binding.required,
                    "filterable": binding.filterable,
                    "visible": preference.visible if preference else True,
                    "position": preference.position if preference else binding.display_order,
                    "width": preference.width if preference else 160,
                    "frozen": preference.frozen if preference else False,
                }
            )
        columns.sort(key=lambda item: (item["position"], item["display_name"]))
        return {
            "category_id": str(category.id),
            "schema_version": category.schema_version,
            "fixed_columns": self.fixed_columns,
            "dynamic_columns": columns,
        }

    def patch(self, request):
        category = get_object_or_404(
            Category,
            id=request.data.get("category_id"),
            organization=request.organization,
        )
        allowed_ids = {
            str(item.attribute_definition_id) for item in effective_category_bindings(category)
        }
        columns = request.data.get("columns", [])
        if not isinstance(columns, list):
            raise ValidationError({"columns": "列配置必须是数组。"})
        definition_ids = [str(item.get("attribute_definition_id")) for item in columns]
        if len(definition_ids) != len(set(definition_ids)):
            raise ValidationError({"columns": "列配置不能包含重复属性。"})
        if sum(bool(item.get("frozen", False)) for item in columns) > 1:
            raise ValidationError({"columns": "同一视图最多固定一个动态属性列。"})
        for index, column in enumerate(columns):
            definition_id = str(column.get("attribute_definition_id"))
            if definition_id not in allowed_ids:
                raise ValidationError({"columns": "列配置包含不属于当前分类的属性。"})
            definition = AttributeDefinition.objects.get(id=definition_id)
            TableViewColumn.objects.update_or_create(
                organization=request.organization,
                user=request.user,
                category=category,
                attribute_definition=definition,
                defaults={
                    "visible": bool(column.get("visible", True)),
                    "position": int(column.get("position", index * 10)),
                    "width": min(480, max(96, int(column.get("width", 160)))),
                    "frozen": bool(column.get("frozen", False)),
                },
            )
        return Response(self._schema_payload(request, category))


class ProductSchemaStateView(OrganizationContextMixin, APIView):
    def get(self, request, product_id):
        product = get_object_or_404(
            Product,
            id=product_id,
            organization=request.organization,
        )
        state = ensure_product_schema_state(product)
        return Response(ProductSchemaStateSerializer(state).data)


class ProductClassifyView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id):
        product = get_object_or_404(
            Product,
            id=product_id,
            organization=request.organization,
        )

        def create():
            job = GenerationJob.objects.create(
                organization=request.organization,
                logical_task=LogicalTask.CATEGORY_CLASSIFICATION.value,
                idempotency_key=request.headers["Idempotency-Key"],
                input_payload={
                    "product_id": str(product.id),
                    "actor_id": request.user.id,
                    "trigger": "manual_reclassification",
                },
            )
            transaction.on_commit(lambda: process_product_classification.delay(str(job.id)))
            return Response(
                GenerationJobSerializer(job).data,
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ProductVariantListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PRODUCT_WRITE_ROLES}

    def get_product(self, request, product_id):
        return get_object_or_404(
            Product.objects.select_related("category"),
            id=product_id,
            organization=request.organization,
        )

    def get(self, request, product_id):
        product = self.get_product(request, product_id)
        variants = product.variants.prefetch_related(
            "attribute_values__attribute_definition"
        ).order_by("sku")
        return Response(ProductVariantSerializer(variants, many=True).data)

    def post(self, request, product_id):
        product = self.get_product(request, product_id)

        def create():
            serializer = ProductVariantCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            if ProductVariant.objects.filter(
                organization=request.organization, sku=data["sku"]
            ).exists():
                raise ValidationError({"sku": "当前工作空间已存在这个 SKU。"})
            attributes = data.pop("attributes", [])
            definitions = []
            option_values = {}
            with transaction.atomic():
                variant = ProductVariant.objects.create(
                    organization=request.organization,
                    product=product,
                    option_values={},
                    **data,
                )
                for item in attributes:
                    definition, _ = resolve_or_create_definition(
                        organization=request.organization,
                        raw_name=item["key"],
                        display_name=item.get("display_name") or item["key"],
                        scope="VARIANT",
                        value=item.get("value"),
                        unit=item.get("unit", ""),
                    )
                    definitions.append(definition)
                    option_values[definition.key] = item.get("value")
                    VariantAttributeValue.objects.create(
                        organization=request.organization,
                        variant=variant,
                        attribute_definition=definition,
                        value=item.get("value"),
                        unit=item.get("unit") or definition.canonical_unit,
                        value_status="PRESENT" if item.get("value") is not None else "MISSING",
                        source_type="declared",
                        confidence=1,
                    )
                variant.option_values = option_values
                variant.save(update_fields=["option_values", "updated_at"])
                if product.category_id and definitions:
                    activate_category_attributes(
                        category=product.category,
                        attribute_definitions={item.id: item for item in definitions}.values(),
                        actor_id=request.user.id,
                        origin="USER",
                    )
                if product.category_id:
                    provided_ids = {item.id for item in definitions}
                    for binding in effective_category_bindings(product.category):
                        definition = binding.attribute_definition
                        if definition.scope != "VARIANT" or definition.id in provided_ids:
                            continue
                        VariantAttributeValue.objects.get_or_create(
                            organization=request.organization,
                            variant=variant,
                            attribute_definition=definition,
                            defaults={
                                "value": None,
                                "unit": definition.canonical_unit,
                                "value_status": "MISSING",
                                "source_type": "inferred",
                                "confidence": 0,
                            },
                        )
            variant = ProductVariant.objects.prefetch_related(
                "attribute_values__attribute_definition"
            ).get(id=variant.id)
            return Response(
                ProductVariantSerializer(variant).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ProductFactView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    @transaction.atomic
    def post(self, request, product_id, field_key):
        product = get_object_or_404(
            Product.objects.select_for_update(),
            id=product_id,
            organization=request.organization,
        )
        serializer = ProductFactUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if field_key in {"name", "model_number", "description"}:
            current = getattr(product, field_key) or _fact(None)
            if "value" in data:
                current["value"] = data["value"]
            current["confirmation_status"] = data["confirmation_status"]
            if data["confirmation_status"] == "confirmed":
                current["source_type"] = "confirmed"
                current["confidence"] = 1
            elif data.get("source_type"):
                current["source_type"] = data["source_type"]
            setattr(product, field_key, current)
            product.save(update_fields=[field_key, "updated_at"])
            result = current
        else:
            attribute = ProductAttribute.objects.filter(
                product=product,
                organization=request.organization,
                key=field_key,
            ).first()
            if attribute is None:
                pending_attributes = list(product.pending_attributes or [])
                pending_index = next(
                    (
                        index
                        for index, item in enumerate(pending_attributes)
                        if isinstance(item, dict) and item.get("key") == field_key
                    ),
                    None,
                )
                if pending_index is None:
                    raise NotFound()
                pending = dict(pending_attributes[pending_index])
                if "value" in data:
                    pending["value"] = data["value"]
                pending["confirmation_status"] = data["confirmation_status"]
                if data["confirmation_status"] != ConfirmationStatus.CONFIRMED:
                    pending_attributes[pending_index] = pending
                    product.pending_attributes = pending_attributes
                    product.save(update_fields=["pending_attributes", "updated_at"])
                    result = pending
                else:
                    definition, _ = resolve_or_create_definition(
                        organization=request.organization,
                        raw_name=field_key,
                        display_name=pending.get("display_name") or field_key,
                        scope=AttributeScope.PRODUCT,
                        value=pending.get("value"),
                        unit=pending.get("unit") or "",
                    )
                    attribute = ProductAttribute.objects.create(
                        organization=request.organization,
                        product=product,
                        attribute_definition=definition,
                        key=definition.key,
                        display_name=definition.display_name,
                        value=pending.get("value"),
                        unit=pending.get("unit") or definition.canonical_unit,
                        source_type="confirmed",
                        evidence_ids=pending.get("evidence_ids") or [],
                        confidence=1,
                        confirmation_status=ConfirmationStatus.CONFIRMED,
                        visibility="PRIVATE",
                    )
                    pending_attributes.pop(pending_index)
                    completeness = dict(product.completeness or {})
                    completeness["pending_attribute_count"] = len(pending_attributes)
                    risk_reasons = [
                        reason
                        for reason in completeness.get("risk_reasons", [])
                        if reason != "图片分析属性待人工确认" or pending_attributes
                    ]
                    completeness["risk_reasons"] = risk_reasons
                    completeness["risk_status"] = "ATTENTION" if risk_reasons else "NORMAL"
                    product.pending_attributes = pending_attributes
                    product.completeness = completeness
                    product.save(update_fields=["pending_attributes", "completeness", "updated_at"])
                    if product.category is not None:
                        activate_category_attributes(
                            category=product.category,
                            attribute_definitions=[definition],
                            actor_id=request.user.id,
                            origin=AttributeOrigin.USER,
                            confidence=1,
                        )
                    result = {
                        "key": attribute.key,
                        "value": attribute.value,
                        "confirmation_status": attribute.confirmation_status,
                        "source_type": attribute.source_type,
                        "confidence": attribute.confidence,
                        "promoted_from_pending": True,
                    }
                AuditLog.objects.create(
                    organization=request.organization,
                    actor=request.user,
                    action="product.fact_confirmed",
                    entity_type="Product",
                    entity_id=product.id,
                    after=json_safe({"field_key": field_key, "fact": result}),
                )
                return Response(result)
            if "value" in data:
                attribute.value = data["value"]
            attribute.confirmation_status = data["confirmation_status"]
            if data["confirmation_status"] == "confirmed":
                attribute.source_type = "confirmed"
                attribute.confidence = 1
            attribute.save()
            result = {
                "key": attribute.key,
                "value": attribute.value,
                "confirmation_status": attribute.confirmation_status,
                "source_type": attribute.source_type,
                "confidence": attribute.confidence,
            }
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product.fact_confirmed",
            entity_type="Product",
            entity_id=product.id,
            after=json_safe({"field_key": field_key, "fact": result}),
        )
        return Response(result)


class ProductCommercialFactView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES
    allowed_fields = {
        "price",
        "price_min",
        "price_max",
        "allowed_regions",
        "moq",
        "lead_time_days",
        "trade_terms",
        "certifications",
        "selling_points",
        "variant_options",
    }

    @transaction.atomic
    def post(self, request, product_id, field_key):
        if field_key not in self.allowed_fields:
            raise NotFound()
        product = get_object_or_404(
            _products(request.organization).select_for_update(of=("self",)),
            id=product_id,
        )
        serializer = CommercialFactUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            evidence_ids = validate_product_evidence_ids(
                organization=request.organization,
                product=product,
                evidence_ids=data["evidence_ids"],
                require_non_empty=data["confirmation_status"] == "confirmed",
            )
            if field_key == "allowed_regions":
                data["value"] = validate_allowed_regions(data["value"])
        except EnterpriseDeclarationValidationError as error:
            raise ValidationError({"evidence_ids": str(error)}) from error
        terms = dict(product.commercial_terms or {})
        before = {
            "value": (
                product.certifications if field_key == "certifications" else terms.get(field_key)
            ),
            "confirmed": field_key in terms.get("_confirmed_fields", []),
            "metadata": (terms.get("_fact_metadata", {}) or {}).get(field_key),
        }
        if field_key == "certifications":
            if not isinstance(data["value"], list):
                raise ValidationError({"value": "认证信息必须是列表。"})
            product.certifications = data["value"]
        elif field_key == "selling_points":
            if not isinstance(data["value"], list):
                raise ValidationError({"value": "销售卖点必须是列表。"})
            product.selling_points = data["value"]
        else:
            terms[field_key] = data["value"]
        confirmed_fields = set(terms.get("_confirmed_fields", []))
        if data["confirmation_status"] == "confirmed":
            confirmed_fields.add(field_key)
        else:
            confirmed_fields.discard(field_key)
        terms["_confirmed_fields"] = sorted(confirmed_fields)
        metadata = dict(terms.get("_fact_metadata", {}) or {})
        metadata[field_key] = {
            "confirmation_status": data["confirmation_status"],
            "source_type": (
                "confirmed" if data["confirmation_status"] == "confirmed" else data["source_type"]
            ),
            "evidence_ids": evidence_ids,
            "actor_id": request.user.id,
            "confirmed_at": (
                timezone.now().isoformat() if data["confirmation_status"] == "confirmed" else None
            ),
        }
        terms["_fact_metadata"] = metadata
        product.commercial_terms = terms
        update_fields = ["commercial_terms", "updated_at"]
        if field_key == "certifications":
            update_fields.append("certifications")
        if field_key == "selling_points":
            update_fields.append("selling_points")
        product.save(update_fields=update_fields)
        after = {
            "value": data["value"],
            "confirmed": field_key in confirmed_fields,
            "metadata": metadata[field_key],
        }
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product.commercial_fact_updated",
            entity_type="Product",
            entity_id=product.id,
            before=json_safe({"field_key": field_key, **before}),
            after=json_safe({"field_key": field_key, **after}),
        )
        return Response(after)


class ProductTransitionView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id, action):
        product = get_object_or_404(_products(request.organization), id=product_id)
        targets = {
            "publish": ProductStatus.ACTIVE,
            "pause": ProductStatus.PAUSED,
            "resume": ProductStatus.ACTIVE,
            "archive": ProductStatus.ARCHIVED,
            "request-input": ProductStatus.NEEDS_INPUT,
        }
        if action not in targets:
            raise NotFound()
        if action in {"publish", "resume"}:
            blockers = _publish_blockers(product)
            if blockers:
                raise ValidationError({"blocking_fields": blockers})
        _transition(
            product,
            targets[action],
            actor=request.user,
            action=f"product.{action}",
            reason=request.data.get("reason", ""),
        )
        if action == "request-input":
            Notification.objects.create(
                organization=request.organization,
                type="CAPTURE_INPUT_REQUIRED",
                title="产品需要补充采集",
                message=request.data.get("reason", "管理员请求补充产品信息。"),
                entity_type="Product",
                entity_id=product.id,
                action_url=f"/session?product={product.id}",
            )
        return Response(ProductSerializer(product).data)


class ProductUpgradeView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id):
        product = get_object_or_404(_products(request.organization), id=product_id)
        product.capture_profile = "QUALITY"
        product.save(update_fields=["capture_profile", "updated_at"])
        return Response(ProductSerializer(product).data)


class ProductGenerateView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id, asset_kind):
        product = get_object_or_404(_products(request.organization), id=product_id)
        provider_key = request.data.get("provider_key", "default")
        if (
            asset_kind in {"3d", "3d-high-quality"}
            and not settings.SHOWRA_ENABLE_3D
            and provider_key != "fixture_3d"
        ):
            raise ValidationError({"feature": "3D 生成功能尚未为当前环境启用。"})
        if (
            asset_kind in {"3d", "3d-high-quality"}
            and provider_key == "default"
            and not settings.TRIPO_API_KEY
            and settings.SHOWRA_ENABLE_3D
        ):
            raise ValidationError({"provider": "Tripo 3D 尚未配置，不能创建付费任务。"})
        logical_tasks = {
            "3d": LogicalTask.THREE_D_PREVIEW.value,
            "3d-high-quality": LogicalTask.THREE_D_HIGH_QUALITY.value,
            "white-background": LogicalTask.WHITE_BACKGROUND_EDIT.value,
            "scene": LogicalTask.SCENE_GENERATION.value,
            "copy": LogicalTask.COPY_GENERATION.value,
        }
        if asset_kind not in logical_tasks:
            raise NotFound()
        required_angles = 4 if asset_kind == "3d-high-quality" else 2
        angle_state = {
            "evidence": [],
            "unlabeled": [],
            "fixture_sequence_simulation": False,
        }
        if asset_kind in {"3d", "3d-high-quality"}:
            if provider_key not in {"default", "fixture_3d"}:
                raise ValidationError({"provider_key": "当前仅支持默认提供方或 fixture_3d。"})
            fixture_scenario = request.data.get("fixture_scenario", "success")
            allowed_scenarios = {
                "success",
                "timeout",
                "failure",
                "corrupt",
                "oversize",
                "wrong_product",
            }
            if provider_key == "fixture_3d" and fixture_scenario not in allowed_scenarios:
                raise ValidationError({"fixture_scenario": "未知的 Fixture3D 场景。"})
            angle_state = _three_d_angle_state(product, asset_kind, provider_key)
            if angle_state["missing"]:
                raise ValidationError(
                    {
                        "media": "3D 输入缺少可验证的不同视角，请按提示补拍。",
                        "required_angles": required_angles,
                        "available_angles": required_angles - len(angle_state["missing"]),
                        "missing_angles": angle_state["missing"],
                        "angle_evidence": angle_state["evidence"],
                        "unlabeled": angle_state["unlabeled"],
                    }
                )
            if request.data.get("cost_confirmed") is not True:
                raise ValidationError(
                    {"cost_confirmed": "必须明确确认本次 3D 生成的预计费用后才能创建任务。"}
                )

        def create():
            job = GenerationJob.objects.create(
                organization=request.organization,
                logical_task=logical_tasks[asset_kind],
                idempotency_key=request.headers["Idempotency-Key"],
                input_payload={
                    "product_id": str(product.id),
                    "actor_id": request.user.id,
                    "provider_key": provider_key,
                    "fixture_scenario": request.data.get("fixture_scenario", "success"),
                    "cost_confirmed": request.data.get("cost_confirmed", False),
                    "angle_evidence": angle_state["evidence"],
                    "unlabeled_angles": angle_state["unlabeled"],
                    "fixture_sequence_simulation": angle_state["fixture_sequence_simulation"],
                    "cost_estimate": (
                        {
                            "currency": "CNY",
                            "min": "0.00" if provider_key == "fixture_3d" else "8.00",
                            "max": "0.00" if provider_key == "fixture_3d" else "35.00",
                        }
                        if asset_kind in {"3d", "3d-high-quality"}
                        else None
                    ),
                },
            )
            transaction.on_commit(lambda: process_product_generation.delay(str(job.id)))
            return Response(GenerationJobSerializer(job).data, status=status.HTTP_202_ACCEPTED)

        return idempotent_create(request, create, organization=request.organization)


class ProductThreeDPreflightView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def get(self, request, product_id, asset_kind):
        if asset_kind not in {"3d", "3d-high-quality"}:
            raise NotFound()
        product = get_object_or_404(_products(request.organization), id=product_id)
        provider_key = request.query_params.get("provider_key", "fixture_3d")
        if provider_key not in {"default", "fixture_3d"}:
            raise ValidationError({"provider_key": "当前仅支持 default 或 fixture_3d。"})
        is_fixture = provider_key == "fixture_3d"
        angle_state = _three_d_angle_state(product, asset_kind, provider_key)
        angle_labels = {
            "front": "正面",
            "side": "侧面",
            "left": "左侧",
            "right": "右侧",
            "back": "背面",
        }
        missing = [angle_labels[item] for item in angle_state["missing"]]
        return Response(
            {
                "asset_kind": asset_kind,
                "required_angles": len(angle_state["required"]),
                "available_angles": len(angle_state["required"]) - len(missing),
                "missing_angles": missing,
                "angle_evidence": angle_state["evidence"],
                "unlabeled": angle_state["unlabeled"],
                "fixture_sequence_simulation": angle_state["fixture_sequence_simulation"],
                "capture_guidance": [
                    f"补拍{angle}：产品完整入镜、光线均匀、不要遮挡。" for angle in missing
                ],
                "capture_action": {
                    "label": "去补拍",
                    "url": f"/session?product={product.id}&purpose=3d",
                },
                "provider": {
                    "key": provider_key,
                    "name": "Fixture3D（本地验收）" if is_fixture else "Tripo 3D",
                    "actual_provider": "fixture_3d" if is_fixture else "tripo",
                    "paid": not is_fixture,
                    "feature_enabled": True if is_fixture else settings.SHOWRA_ENABLE_3D,
                    "configured": True if is_fixture else bool(settings.TRIPO_API_KEY),
                },
                "cost_estimate": {
                    "currency": "CNY",
                    "min": "0.00" if is_fixture else "8.00",
                    "max": "0.00" if is_fixture else "35.00",
                    "is_estimate": True,
                    "disclaimer": "仅为生成前估算，实际费用以提供方账单为准。",
                },
                "estimated_seconds": {
                    "min": 15 if is_fixture else 120,
                    "max": 30 if is_fixture else 600,
                },
                "requires_cost_confirmation": True,
                "can_generate": not missing
                and (is_fixture or (settings.SHOWRA_ENABLE_3D and bool(settings.TRIPO_API_KEY))),
                "paid_provider_boundary": "当前验收闭环仅保证 fixture_3d；付费提供方需另行配置。",
            }
        )


class ProductLocalizationBatchView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request):
        serializer = ProductLocalizationBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        products = list(_products(request.organization).filter(id__in=data["product_ids"]))
        if len(products) != len(data["product_ids"]):
            raise ValidationError({"product_ids": "包含不存在或无权访问的产品。"})

        def create():
            jobs = []
            for product in products:
                for language in data["languages"]:
                    job = GenerationJob.objects.create(
                        organization=request.organization,
                        logical_task=LogicalTask.COPY_GENERATION.value,
                        idempotency_key="localize:"
                        + hashlib.sha256(
                            (
                                f"{request.headers['Idempotency-Key']}:{product.id}:{language}"
                            ).encode()
                        ).hexdigest(),
                        input_payload={
                            "product_id": str(product.id),
                            "actor_id": request.user.id,
                            "target_language": language,
                            "trigger": "localization_batch",
                            "provider_key": data["provider_key"],
                            "fixture_behavior": data["fixture_behaviors"].get(language, "success"),
                            "glossary": data["glossary"],
                        },
                    )
                    jobs.append(job)
            transaction.on_commit(
                lambda: [process_product_generation.delay(str(job.id)) for job in jobs]
            )
            return Response(
                {
                    "jobs": GenerationJobSerializer(jobs, many=True).data,
                    "product_count": len(products),
                    "languages": data["languages"],
                },
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ProductLocalizationListView(OrganizationContextMixin, APIView):
    def get(self, request, product_id):
        product = get_object_or_404(
            Product,
            id=product_id,
            organization=request.organization,
        )
        localizations = product.localizations.select_related(
            "reviewed_by", "published_by"
        ).order_by("language")
        return Response(ProductLocalizationSerializer(localizations, many=True).data)


class ProductLocalizationCoverageView(OrganizationContextMixin, APIView):
    def get(self, request, product_id):
        product = get_object_or_404(
            Product.objects.prefetch_related("localizations"),
            id=product_id,
            organization=request.organization,
        )
        requested = [
            item.strip()
            for item in request.query_params.get("languages", "").split(",")
            if item.strip()
        ]
        languages = list(dict.fromkeys(requested or [request.organization.default_language, "en"]))
        localizations = {item.language: item for item in product.localizations.all()}
        items = []
        published = 0
        for language in languages:
            missing = []
            localization = localizations.get(language)
            if language == request.organization.default_language:
                for field in ("name", "description"):
                    fact = getattr(product, field)
                    if (
                        not isinstance(fact, dict)
                        or fact.get("confirmation_status") != "confirmed"
                        or not str(fact.get("value") or "").strip()
                    ):
                        missing.append(field)
                status_value = "PUBLISHED" if not missing else "NEEDS_REVIEW"
                generation_status = "NONE"
            else:
                if localization is None or localization.status != "PUBLISHED":
                    missing.append("status")
                if localization is None or not localization.name.strip():
                    missing.append("name")
                if localization is None or not localization.description.strip():
                    missing.append("description")
                if localization is None or not localization.selling_points:
                    missing.append("selling_points")
                status_value = localization.status if localization else "MISSING"
                generation_status = localization.generation_status if localization else "NONE"
            if not missing:
                published += 1
            items.append(
                {
                    "language": language,
                    "status": status_value,
                    "generation_status": generation_status,
                    "missing": missing,
                    "fix_url": (f"/products/{product.id}?tab=translations&language={language}"),
                }
            )
        return Response(
            {
                "product_id": str(product.id),
                "required": len(languages),
                "published": published,
                "missing": [item for item in items if item["missing"]],
                "items": items,
            }
        )


class ProductLocalizationDetailView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def get_object(self, request, product_id, language):
        return get_object_or_404(
            ProductLocalization,
            product_id=product_id,
            language=language,
            organization=request.organization,
        )

    def patch(self, request, product_id, language):
        localization = self.get_object(request, product_id, language)
        before = ProductLocalizationSerializer(localization).data
        serializer = ProductLocalizationSerializer(
            localization,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        localization = serializer.save(
            status=ProductLocalizationStatus.DRAFT,
            generation_status="NONE",
            generation_error_code="",
            generation_failed_at=None,
            reviewed_by=None,
            reviewed_at=None,
            published_by=None,
            published_at=None,
        )
        channel_publication = apps.get_model("showra_channels", "ChannelPublication")
        channel_item = apps.get_model("showra_channels", "ChannelPublicationItem")
        publication_ids = list(
            channel_item.objects.filter(
                product_id=product_id,
                language=language,
                publication__organization=request.organization,
            ).values_list("publication_id", flat=True)
        )
        channel_publication.objects.filter(id__in=publication_ids).exclude(
            status__in=["UNPUBLISHED", "DRAFT"]
        ).update(status="OUTDATED")
        channel_item.objects.filter(
            publication_id__in=publication_ids,
            product_id=product_id,
            language=language,
        ).exclude(status="UNPUBLISHED").update(status="OUTDATED")
        after = ProductLocalizationSerializer(localization).data
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="product_localization.updated",
            entity_type="ProductLocalization",
            entity_id=localization.id,
            before=json_safe(before),
            after=json_safe(after),
        )
        return Response(after)


class ProductLocalizationTransitionView(ProductLocalizationDetailView):
    def post(self, request, product_id, language, action):
        localization = self.get_object(request, product_id, language)
        now = timezone.now()
        before = ProductLocalizationSerializer(localization).data
        if action == "approve":
            if localization.status != ProductLocalizationStatus.DRAFT:
                raise ValidationError({"status": "仅草稿翻译可以审核通过。"})
            missing_fields = []
            if not localization.name.strip():
                missing_fields.append("name")
            if not localization.description.strip():
                missing_fields.append("description")
            if not localization.selling_points:
                missing_fields.append("selling_points")
            if missing_fields:
                raise ValidationError(
                    {
                        "coverage": {
                            "required": 3,
                            "published": 3 - len(missing_fields),
                            "missing": missing_fields,
                        }
                    }
                )
            localization.status = ProductLocalizationStatus.APPROVED
            localization.generation_status = "SUCCEEDED"
            localization.reviewed_by = request.user
            localization.reviewed_at = now
            update_fields = [
                "status",
                "generation_status",
                "reviewed_by",
                "reviewed_at",
                "updated_at",
            ]
        elif action == "publish":
            if localization.status != ProductLocalizationStatus.APPROVED:
                raise ValidationError({"status": "翻译必须先审核通过才能发布。"})
            missing_fields = []
            if not localization.name.strip():
                missing_fields.append("name")
            if not localization.description.strip():
                missing_fields.append("description")
            if not localization.selling_points:
                missing_fields.append("selling_points")
            if missing_fields:
                raise ValidationError(
                    {
                        "coverage": {
                            "required": 3,
                            "published": 3 - len(missing_fields),
                            "missing": missing_fields,
                        }
                    }
                )
            localization.status = ProductLocalizationStatus.PUBLISHED
            localization.published_by = request.user
            localization.published_at = now
            update_fields = ["status", "published_by", "published_at", "updated_at"]
        else:
            raise NotFound()
        localization.save(update_fields=update_fields)
        after = ProductLocalizationSerializer(localization).data
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action=f"product_localization.{action}",
            entity_type="ProductLocalization",
            entity_id=localization.id,
            before=json_safe(before),
            after=json_safe(after),
        )
        return Response(after)


class ProductAssetDeleteView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def delete(self, request, product_id, asset_id):
        asset = get_object_or_404(
            Asset,
            id=asset_id,
            product_id=product_id,
            organization=request.organization,
        )
        if not asset.generated:
            raise ValidationError({"asset": "原始证据资产不能删除。"})
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="asset.deleted",
            entity_type="Asset",
            entity_id=asset.id,
            before={"type": asset.type, "storage_key": asset.storage_key},
        )
        asset.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProductAssetVisibilityView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id, asset_id):
        asset = get_object_or_404(
            Asset,
            id=asset_id,
            product_id=product_id,
            organization=request.organization,
        )
        serializer = ProductAssetVisibilitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        target = serializer.validated_data["public_visibility"]
        if target == "PUBLIC" and asset.type == AssetType.ORIGINAL_IMAGE:
            raise ValidationError(
                {"public_visibility": "原始采集图片仅供内部留档和处理，不能公开给客户。"}
            )
        can_be_public = asset.qa_status == "PASSED"
        if target == "PUBLIC" and not can_be_public:
            raise ValidationError({"public_visibility": "只有检查通过的处理素材才能公开。"})
        if (
            target == "PUBLIC"
            and asset.type in {AssetType.THREE_D_PREVIEW, AssetType.THREE_D_HIGH_QUALITY}
            and not (asset.review_metadata or {}).get("all_passed")
        ):
            raise ValidationError({"public_visibility": "3D 五项人工检查全部通过后才能公开。"})
        before = asset.public_visibility
        asset.public_visibility = target
        asset.save(update_fields=["public_visibility", "updated_at"])
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="asset.visibility_changed",
            entity_type="Asset",
            entity_id=asset.id,
            before={"public_visibility": before},
            after={"public_visibility": target, "qa_status": asset.qa_status},
        )
        return Response(ProductSerializer(asset.product).data)


class ProductImageReviewView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id, asset_id):
        serializer = ProductImageReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        asset, _ = _review_generated_image(
            organization=request.organization,
            actor=request.user,
            product_id=product_id,
            asset_id=asset_id,
            review=serializer.validated_data,
        )
        return Response(ProductAssetSerializer(asset).data)


class ProductImageBatchReviewView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request):
        serializer = ProductImageBatchReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        results = []
        succeeded = 0

        for review in serializer.validated_data["reviews"]:
            product_id = review["product_id"]
            asset_id = review["asset_id"]
            try:
                asset, changed = _review_generated_image(
                    organization=request.organization,
                    actor=request.user,
                    product_id=product_id,
                    asset_id=asset_id,
                    review=review,
                    allow_idempotent_replay=True,
                )
            except Http404:
                results.append(
                    {
                        "product_id": str(product_id),
                        "asset_id": str(asset_id),
                        "status": "FAILED",
                        "errors": {"asset": ["没有找到可审核的图片。"]},
                    }
                )
            except ValidationError as error:
                results.append(
                    {
                        "product_id": str(product_id),
                        "asset_id": str(asset_id),
                        "status": "FAILED",
                        "errors": json_safe(error.detail),
                    }
                )
            else:
                succeeded += 1
                results.append(
                    {
                        "product_id": str(product_id),
                        "asset_id": str(asset_id),
                        "status": "SUCCEEDED",
                        "changed": changed,
                        "asset": ProductAssetSerializer(asset).data,
                    }
                )

        requested = len(results)
        return Response(
            {
                "requested_count": requested,
                "succeeded_count": succeeded,
                "failed_count": requested - succeeded,
                "results": results,
            }
        )


def _review_generated_image(
    *,
    organization,
    actor,
    product_id,
    asset_id,
    review,
    allow_idempotent_replay=False,
):
    with transaction.atomic():
        asset = get_object_or_404(
            Asset.objects.select_for_update(),
            id=asset_id,
            product_id=product_id,
            organization=organization,
        )
        excluded_types = {
            AssetType.ORIGINAL_IMAGE,
            AssetType.THREE_D_PREVIEW,
            AssetType.THREE_D_HIGH_QUALITY,
        }
        if (
            not asset.generated
            or not (asset.mime_type or "").lower().startswith("image/")
            or asset.type in excluded_types
        ):
            raise ValidationError({"asset": "仅二维生成图片可以在此审核。"})

        decision = review["decision"]
        approved = decision == "approve"
        target_qa_status = "PASSED" if approved else "FAILED"
        target_visibility = review.get("public_visibility", "PRIVATE")
        if target_visibility == "PUBLIC" and not approved:
            raise ValidationError({"public_visibility": "拒绝的图片不能设置为公开。"})

        if asset.qa_status != "NEEDS_REVIEW":
            if not allow_idempotent_replay or asset.qa_status != target_qa_status:
                raise ValidationError({"qa_status": "仅待审核的生成图片可以确认或拒绝。"})
            if asset.public_visibility == target_visibility:
                return asset, False
            before_visibility = asset.public_visibility
            asset.public_visibility = target_visibility
            asset.save(update_fields=["public_visibility", "updated_at"])
            AuditLog.objects.create(
                organization=organization,
                actor=actor,
                action="asset.visibility_changed",
                entity_type="Asset",
                entity_id=asset.id,
                before={"public_visibility": before_visibility},
                after={
                    "public_visibility": target_visibility,
                    "qa_status": asset.qa_status,
                    "source": "batch_image_review_replay",
                },
            )
            return asset, True

        comment = review.get("comment", "")
        now = timezone.now()
        before = {
            "qa_status": asset.qa_status,
            "public_visibility": asset.public_visibility,
            "review_metadata": asset.review_metadata,
        }
        asset.review_metadata = {
            **(asset.review_metadata or {}),
            "human": {"decision": decision},
            "comment": comment,
            "all_passed": approved,
            "reviewer_id": actor.id,
            "reviewed_at": now.isoformat(),
        }
        asset.reviewed_by = actor
        asset.reviewed_at = now
        asset.qa_status = target_qa_status
        asset.public_visibility = target_visibility
        asset.save(
            update_fields=[
                "review_metadata",
                "reviewed_by",
                "reviewed_at",
                "qa_status",
                "public_visibility",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=organization,
            actor=actor,
            action="asset.image_reviewed",
            entity_type="Asset",
            entity_id=asset.id,
            before=json_safe(before),
            after={
                "decision": decision,
                "comment": comment,
                "qa_status": asset.qa_status,
                "public_visibility": asset.public_visibility,
            },
        )
        if before["public_visibility"] != target_visibility:
            AuditLog.objects.create(
                organization=organization,
                actor=actor,
                action="asset.visibility_changed",
                entity_type="Asset",
                entity_id=asset.id,
                before={"public_visibility": before["public_visibility"]},
                after={
                    "public_visibility": target_visibility,
                    "qa_status": asset.qa_status,
                    "source": "batch_image_review",
                },
            )
        return asset, True


class ProductThreeDReviewView(OrganizationContextMixin, APIView):
    required_roles = PRODUCT_WRITE_ROLES

    def post(self, request, product_id, asset_id):
        asset = get_object_or_404(
            Asset,
            id=asset_id,
            product_id=product_id,
            organization=request.organization,
            type__in=[AssetType.THREE_D_PREVIEW, AssetType.THREE_D_HIGH_QUALITY],
        )
        serializer = ProductThreeDReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review = serializer.validated_data
        checks = ["geometry", "texture", "scale", "orientation", "product_match"]
        automatic = (asset.review_metadata or {}).get("automatic", {})
        if review["product_match"] and automatic.get("product_match") is False:
            raise ValidationError(
                {"product_match": "自动校验发现模型与当前产品不匹配，不能人工覆盖为通过。"}
            )
        all_passed = all(review[key] for key in checks) and all(
            automatic.get(key, True) for key in ["glb_valid", "bounded", "product_match"]
        )
        now = timezone.now()
        asset.review_metadata = {
            "automatic": automatic,
            "human": {key: review[key] for key in checks},
            "comment": review.get("comment", ""),
            "all_passed": all_passed,
            "reviewer_id": request.user.id,
            "reviewed_at": now.isoformat(),
        }
        asset.reviewed_by = request.user
        asset.reviewed_at = now
        asset.qa_status = "PASSED" if all_passed else "FAILED"
        asset.public_visibility = "PRIVATE"
        asset.save(
            update_fields=[
                "review_metadata",
                "reviewed_by",
                "reviewed_at",
                "qa_status",
                "public_visibility",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="asset.3d_reviewed",
            entity_type="Asset",
            entity_id=asset.id,
            after={
                "checks": {key: review[key] for key in checks},
                "all_passed": all_passed,
                "public_visibility": "PRIVATE",
            },
        )
        return Response(ProductAssetSerializer(asset).data)
