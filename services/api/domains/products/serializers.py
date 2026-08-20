from django.db.models import Q
from rest_framework import serializers

from domains.assets.models import Asset, AssetType

from .models import (
    AttributeDefinition,
    Category,
    CategoryAttribute,
    Evidence,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductSchemaState,
    ProductVariant,
    TableViewColumn,
    VariantAttributeValue,
)


class CategorySerializer(serializers.ModelSerializer):
    parent_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = Category
        exclude = ["organization"]


class CategoryCreateSerializer(serializers.Serializer):
    key = serializers.SlugField(max_length=120, required=False)
    display_name = serializers.CharField(max_length=160)
    parent_id = serializers.UUIDField(required=False, allow_null=True)


class AttributeDefinitionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AttributeDefinition
        exclude = ["organization"]
        read_only_fields = ["status"]


class AttributeDefinitionCreateSerializer(serializers.Serializer):
    key = serializers.SlugField(max_length=120, required=False)
    display_name = serializers.CharField(max_length=160)
    scope = serializers.ChoiceField(choices=["PRODUCT", "VARIANT"])
    data_type = serializers.ChoiceField(
        choices=["TEXT", "NUMBER", "BOOLEAN", "ENUM", "MULTI_ENUM", "DATE"],
        default="TEXT",
    )
    canonical_unit = serializers.CharField(max_length=32, required=False, allow_blank=True)
    aliases = serializers.ListField(child=serializers.CharField(max_length=160), required=False)
    enum_options = serializers.ListField(child=serializers.JSONField(), required=False)


class AttributeDefinitionUpdateSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=160, required=False)
    canonical_unit = serializers.CharField(max_length=32, required=False, allow_blank=True)
    aliases = serializers.ListField(child=serializers.CharField(max_length=160), required=False)
    enum_options = serializers.ListField(child=serializers.JSONField(), required=False)
    status = serializers.ChoiceField(choices=["ACTIVE", "DEPRECATED", "MERGED"], required=False)
    merged_into_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs.get("status") == "MERGED" and not attrs.get("merged_into_id"):
            raise serializers.ValidationError("合并属性时必须指定 merged_into_id。")
        return attrs


class CategoryAttributeSerializer(serializers.ModelSerializer):
    attribute_definition = AttributeDefinitionSerializer(read_only=True)

    class Meta:
        model = CategoryAttribute
        exclude = ["organization"]


class CategoryAttributeCreateSerializer(serializers.Serializer):
    attribute_definition_id = serializers.UUIDField(required=False)
    definition = AttributeDefinitionCreateSerializer(required=False)
    required = serializers.BooleanField(default=False)
    filterable = serializers.BooleanField(default=True)
    display_order = serializers.IntegerField(required=False, min_value=0)
    origin = serializers.ChoiceField(choices=["SYSTEM", "MODEL", "USER", "IMPORT"], default="USER")

    def validate(self, attrs):
        if bool(attrs.get("attribute_definition_id")) == bool(attrs.get("definition")):
            raise serializers.ValidationError(
                "必须且只能提供 attribute_definition_id 或 definition。"
            )
        return attrs


class CategoryAttributeUpdateSerializer(serializers.Serializer):
    required = serializers.BooleanField(required=False)
    filterable = serializers.BooleanField(required=False)
    display_order = serializers.IntegerField(required=False, min_value=0)
    status = serializers.ChoiceField(choices=["ACTIVE", "DEPRECATED"], required=False)


class ProductSchemaStateSerializer(serializers.ModelSerializer):
    category_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = ProductSchemaState
        exclude = ["organization", "product"]


class VariantAttributeValueSerializer(serializers.ModelSerializer):
    attribute_definition = AttributeDefinitionSerializer(read_only=True)

    class Meta:
        model = VariantAttributeValue
        exclude = ["organization", "variant"]


class TableViewColumnSerializer(serializers.ModelSerializer):
    attribute_definition_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = TableViewColumn
        exclude = ["organization", "user", "category", "attribute_definition"]


class EvidenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Evidence
        fields = [
            "id",
            "type",
            "source_asset_id",
            "start_ms",
            "end_ms",
            "bounding_box",
            "raw_text",
            "created_by",
            "model_run_id",
            "created_at",
        ]


class ProductAttributeSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductAttribute
        exclude = ["organization", "product"]


class ProductVariantSerializer(serializers.ModelSerializer):
    attribute_values = VariantAttributeValueSerializer(many=True, read_only=True)

    class Meta:
        model = ProductVariant
        exclude = ["organization"]


class VariantAttributeInputSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=120)
    display_name = serializers.CharField(max_length=160, required=False, allow_blank=True)
    value = serializers.JSONField(required=False, allow_null=True)
    unit = serializers.CharField(max_length=32, required=False, allow_blank=True)


class ProductVariantCreateSerializer(serializers.Serializer):
    sku = serializers.CharField(max_length=160)
    moq = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    price_policy = serializers.CharField(max_length=32, default="HIDDEN")
    price = serializers.DecimalField(
        max_digits=16, decimal_places=4, required=False, allow_null=True
    )
    currency = serializers.CharField(max_length=3, required=False, allow_blank=True)
    lead_time_days = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    status = serializers.CharField(max_length=16, default="ACTIVE")
    attributes = VariantAttributeInputSerializer(many=True, required=False)


class ProductAssetSerializer(serializers.ModelSerializer):
    class Meta:
        model = Asset
        exclude = ["organization"]


class ProductLocalizationSerializer(serializers.ModelSerializer):
    reviewed_by_email = serializers.EmailField(
        source="reviewed_by.email", read_only=True, allow_null=True
    )
    published_by_email = serializers.EmailField(
        source="published_by.email", read_only=True, allow_null=True
    )

    class Meta:
        model = ProductLocalization
        exclude = ["organization", "product"]
        read_only_fields = [
            "language",
            "status",
            "reviewed_by",
            "reviewed_at",
            "published_by",
            "published_at",
            "generation_status",
            "generation_error_code",
            "generation_failed_at",
        ]


CUSTOMER_READY_HIGH_RISK_MARKERS = {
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
CUSTOMER_READY_COMMERCIAL_FIELDS = {
    "price": "价格",
    "price_min": "最低价格",
    "price_max": "最高价格",
    "moq": "最小起订量",
    "lead_time_days": "交付天数",
}


def customer_ready_reasons(product):
    reasons = []
    terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
    if terms.get("_demo_data") is True:
        reasons.append("这是演示产品")
    if product.status != "ACTIVE":
        reasons.append("还没有确认可给客户看")
    for field, label in (("name", "产品名称"), ("description", "产品说明")):
        fact = getattr(product, field) if isinstance(getattr(product, field), dict) else {}
        if (
            fact.get("confirmation_status") != "confirmed"
            or not str(fact.get("value") or "").strip()
        ):
            reasons.append(f"{label}尚未确认")
    model_number = product.model_number if isinstance(product.model_number, dict) else {}
    if (
        str(model_number.get("value") or "").strip()
        and model_number.get("confirmation_status") != "confirmed"
    ):
        reasons.append("产品型号尚未确认")
    if not product.category_id:
        reasons.append("还没有选择产品分类")
    confirmed_fields = set(terms.get("_confirmed_fields", []))
    for key, label in CUSTOMER_READY_COMMERCIAL_FIELDS.items():
        if terms.get(key) not in (None, "") and key not in confirmed_fields:
            reasons.append(f"{label}尚未确认")
    if product.certifications and "certifications" not in confirmed_fields:
        reasons.append("认证信息尚未确认")
    for attribute in product.attributes.all():
        identity = f"{attribute.key} {attribute.display_name}".lower()
        if (
            attribute.visibility == "PUBLIC"
            and attribute.value_status == "PRESENT"
            and any(marker in identity for marker in CUSTOMER_READY_HIGH_RISK_MARKERS)
            and attribute.confirmation_status != "confirmed"
        ):
            reasons.append(f"{attribute.display_name}尚未确认")
    has_public_image = any(
        asset.public_visibility == "PUBLIC"
        and asset.type != AssetType.ORIGINAL_IMAGE
        and asset.mime_type.startswith("image/")
        and asset.qa_status == "PASSED"
        for asset in product.assets.all()
    )
    if not has_public_image:
        reasons.append("还没有选好给客户看的图片")
    return list(dict.fromkeys(reasons))


class ProductSerializer(serializers.ModelSerializer):
    category_id = serializers.UUIDField(read_only=True, allow_null=True)
    category = CategorySerializer(read_only=True)
    evidences = EvidenceSerializer(many=True, read_only=True)
    attributes = ProductAttributeSerializer(many=True, read_only=True)
    variants = ProductVariantSerializer(many=True, read_only=True)
    assets = serializers.SerializerMethodField()
    localizations = ProductLocalizationSerializer(many=True, read_only=True)
    schema_state = serializers.SerializerMethodField()
    customer_ready = serializers.SerializerMethodField()
    customer_ready_reasons = serializers.SerializerMethodField()
    promotion_profile = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id",
            "capture_session_id",
            "capture_profile",
            "status",
            "category_id",
            "category",
            "category_confidence",
            "category_source",
            "name",
            "model_number",
            "description",
            "selling_points",
            "pending_attributes",
            "completeness",
            "commercial_terms",
            "certifications",
            "published_at",
            "evidences",
            "attributes",
            "variants",
            "assets",
            "localizations",
            "schema_state",
            "customer_ready",
            "customer_ready_reasons",
            "promotion_profile",
            "created_at",
            "updated_at",
        ]

    def get_assets(self, product):
        visible_assets = [asset for asset in product.assets.all() if asset.qa_status != "FAILED"]
        return ProductAssetSerializer(visible_assets, many=True).data

    def get_schema_state(self, product):
        try:
            state = product.schema_state
        except ProductSchemaState.DoesNotExist:
            return None
        return ProductSchemaStateSerializer(state).data

    def _customer_ready_reasons(self, product):
        cache = getattr(self, "_customer_ready_cache", {})
        if product.id not in cache:
            cache[product.id] = customer_ready_reasons(product)
            self._customer_ready_cache = cache
        return cache[product.id]

    def get_customer_ready(self, product):
        return not self._customer_ready_reasons(product)

    def get_customer_ready_reasons(self, product):
        return self._customer_ready_reasons(product)

    def get_promotion_profile(self, product):
        profiles = sorted(
            product.promotion_profiles.all(),
            key=lambda item: (item.version, item.created_at),
            reverse=True,
        )
        latest = profiles[0] if profiles else None
        published = next((item for item in profiles if item.status == "PUBLISHED"), None)
        return {
            "latest_profile_id": str(latest.id) if latest else None,
            "latest_version": latest.version if latest else None,
            "status": latest.status if latest else "NOT_CREATED",
            "published_profile_id": str(published.id) if published else None,
            "published_catalog_snapshot_id": (
                str(published.published_catalog_snapshot_id)
                if published and published.published_catalog_snapshot_id
                else None
            ),
            "requires_enterprise_action": bool(
                latest
                and latest.status in {"AI_DRAFT", "PENDING_CONFIRMATION", "CONFIRMED", "STALE"}
            ),
        }


PUBLIC_COMMERCIAL_FIELDS = {
    "currency",
    "price",
    "price_min",
    "price_max",
    "moq",
    "lead_time_days",
    "trade_terms",
    "price_policy",
}


def _public_fact(value):
    fact = value if isinstance(value, dict) else {}
    confirmed = fact.get("confirmation_status") == "confirmed"
    return {
        "value": fact.get("value") if confirmed else None,
        "confirmation_status": "confirmed" if confirmed else "unconfirmed",
    }


class PublicProductSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    model_number = serializers.SerializerMethodField()
    description = serializers.SerializerMethodField()
    selling_points = serializers.SerializerMethodField()
    commercial_terms = serializers.SerializerMethodField()
    certifications = serializers.SerializerMethodField()
    attributes = serializers.SerializerMethodField()
    variants = serializers.SerializerMethodField()
    assets = serializers.SerializerMethodField()
    localization_status = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            "id",
            "name",
            "model_number",
            "description",
            "selling_points",
            "commercial_terms",
            "certifications",
            "published_at",
            "updated_at",
            "attributes",
            "variants",
            "assets",
            "localization_status",
        ]

    def _localization(self, product):
        cache = getattr(self, "_localization_cache", {})
        if product.id in cache:
            return cache[product.id]
        page = self.context.get("page")
        requested = self.context.get("language") or (page.language if page else None)
        requested = requested or product.organization.default_language
        default_language = product.organization.default_language
        localizations = {
            item.language: item
            for item in product.localizations.all()
            if item.status == "PUBLISHED"
        }
        target = localizations.get(requested)
        fallback = localizations.get(default_language) if default_language != requested else None

        def localized_value(field, base_confirmed):
            if not base_confirmed:
                return None, "hidden"
            target_value = getattr(target, field, None) if target else None
            if target_value:
                return target_value, requested
            fallback_value = getattr(fallback, field, None) if fallback else None
            if fallback_value:
                return fallback_value, default_language
            return None, "base"

        name_value, name_source = localized_value(
            "name",
            isinstance(product.name, dict)
            and product.name.get("confirmation_status") == "confirmed",
        )
        description_value, description_source = localized_value(
            "description",
            isinstance(product.description, dict)
            and product.description.get("confirmation_status") == "confirmed",
        )
        terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        selling_value, selling_source = localized_value(
            "selling_points",
            "selling_points" in terms.get("_confirmed_fields", []),
        )
        result = {
            "requested_language": requested,
            "default_language": default_language,
            "available_languages": sorted(localizations),
            "values": {
                "name": name_value,
                "description": description_value,
                "selling_points": selling_value,
            },
            "field_sources": {
                "name": name_source,
                "description": description_source,
                "selling_points": selling_source,
            },
        }
        cache[product.id] = result
        self._localization_cache = cache
        return result

    def get_name(self, product):
        payload = _public_fact(product.name)
        localized = self._localization(product)["values"]["name"]
        if localized:
            payload["value"] = localized
        return payload

    def _visible_commercial_fields(self):
        page = self.context.get("page")
        if page is None:
            return set(PUBLIC_COMMERCIAL_FIELDS) | {
                "selling_points",
                "certifications",
                "variant_options",
            }
        configuration = page.configuration if isinstance(page.configuration, dict) else {}
        if "visible_commercial_fields" not in configuration:
            return set(PUBLIC_COMMERCIAL_FIELDS) | {
                "selling_points",
                "certifications",
                "variant_options",
            }
        configured = configuration.get("visible_commercial_fields")
        if not isinstance(configured, list):
            return set()
        return set(configured)

    def get_model_number(self, product):
        return _public_fact(product.model_number)

    def get_description(self, product):
        payload = _public_fact(product.description)
        localized = self._localization(product)["values"]["description"]
        if localized:
            payload["value"] = localized
        return payload

    def get_selling_points(self, product):
        terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        localized = self._localization(product)["values"]["selling_points"]
        return (
            localized or product.selling_points
            if "selling_points" in self._visible_commercial_fields()
            and "selling_points" in terms.get("_confirmed_fields", [])
            else []
        )

    def get_localization_status(self, product):
        localization = self._localization(product)
        sources = [
            source for source in localization["field_sources"].values() if source != "hidden"
        ]
        requested = localization["requested_language"]
        default_language = localization["default_language"]
        if sources and all(source == requested for source in sources):
            status = "LOCALIZED"
        elif requested in sources:
            status = "PARTIAL"
        elif default_language in sources:
            status = "FALLBACK_DEFAULT"
        else:
            status = "FALLBACK_BASE"
        return {
            "requested_language": requested,
            "resolved_status": status,
            "field_sources": localization["field_sources"],
            "available_languages": localization["available_languages"],
        }

    def get_commercial_terms(self, product):
        terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        confirmed = set(terms.get("_confirmed_fields", []))
        return {
            key: terms[key]
            for key in PUBLIC_COMMERCIAL_FIELDS
            if key in confirmed and key in terms and key in self._visible_commercial_fields()
        }

    def get_certifications(self, product):
        terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        return (
            product.certifications
            if "certifications" in self._visible_commercial_fields()
            and "certifications" in terms.get("_confirmed_fields", [])
            else []
        )

    def get_attributes(self, product):
        attributes = product.attributes.filter(
            visibility="PUBLIC",
            confirmation_status="confirmed",
            value_status="PRESENT",
        )
        return [
            {
                "id": str(attribute.id),
                "key": attribute.key,
                "display_name": attribute.display_name,
                "value": attribute.value,
                "unit": attribute.unit,
                "confirmation_status": attribute.confirmation_status,
            }
            for attribute in attributes
        ]

    def get_variants(self, product):
        terms = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        confirmed = set(terms.get("_confirmed_fields", []))
        visible = self._visible_commercial_fields()
        payload = []
        for variant in product.variants.filter(status="ACTIVE"):
            item = {
                "id": str(variant.id),
                "sku": variant.sku,
                "option_values": (
                    variant.option_values
                    if "variant_options" in confirmed and "variant_options" in visible
                    else {}
                ),
            }
            for key in ("moq", "price", "currency", "lead_time_days", "price_policy"):
                if key in confirmed and key in visible:
                    item[key] = getattr(variant, key)
            payload.append(item)
        return payload

    def get_assets(self, product):
        assets = (
            product.assets.filter(public_visibility="PUBLIC")
            .exclude(type=AssetType.ORIGINAL_IMAGE)
            .exclude(qa_status="FAILED")
            .filter(
                Q(mime_type__istartswith="image/", qa_status="PASSED")
                | ~Q(mime_type__istartswith="image/")
            )
        )
        return [
            {
                "id": str(asset.id),
                "type": asset.type,
                "mime_type": asset.mime_type,
                "generated": asset.generated,
                "qa_status": asset.qa_status,
                "public_visibility": asset.public_visibility,
                "width": asset.width,
                "height": asset.height,
            }
            for asset in assets
        ]


class ProductCreateSerializer(serializers.Serializer):
    capture_profile = serializers.ChoiceField(choices=["FAST", "QUALITY"], default="FAST")
    name = serializers.JSONField(required=False)
    model_number = serializers.JSONField(required=False)
    category_id = serializers.UUIDField(required=False, allow_null=True)
    description = serializers.JSONField(required=False)
    commercial_terms = serializers.JSONField(required=False)


class ProductFactUpdateSerializer(serializers.Serializer):
    value = serializers.JSONField(required=False, allow_null=True)
    confirmation_status = serializers.ChoiceField(choices=["unconfirmed", "confirmed", "unknown"])
    source_type = serializers.ChoiceField(
        choices=["observed", "declared", "inferred", "confirmed", "imported"],
        required=False,
    )


class CommercialFactUpdateSerializer(serializers.Serializer):
    value = serializers.JSONField(required=True)
    confirmation_status = serializers.ChoiceField(choices=["confirmed", "unknown"])
    source_type = serializers.ChoiceField(
        choices=["declared", "imported", "confirmed"],
        default="declared",
    )
    evidence_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
    )


class ProductAssetVisibilitySerializer(serializers.Serializer):
    public_visibility = serializers.ChoiceField(choices=["PUBLIC", "PRIVATE"])


class ProductImageReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["approve", "reject"])
    comment = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class ProductImageBatchReviewItemSerializer(ProductImageReviewSerializer):
    product_id = serializers.UUIDField()
    asset_id = serializers.UUIDField()
    public_visibility = serializers.ChoiceField(
        choices=["PUBLIC", "PRIVATE"],
        default="PRIVATE",
    )

    def validate(self, attrs):
        if attrs["decision"] == "reject" and attrs["public_visibility"] == "PUBLIC":
            raise serializers.ValidationError({"public_visibility": "拒绝的图片不能设置为公开。"})
        return attrs


class ProductImageBatchReviewSerializer(serializers.Serializer):
    reviews = ProductImageBatchReviewItemSerializer(many=True, min_length=1, max_length=100)

    def validate_reviews(self, reviews):
        asset_ids = [item["asset_id"] for item in reviews]
        if len(asset_ids) != len(set(asset_ids)):
            raise serializers.ValidationError("同一素材不能在一批审核中重复出现。")
        return reviews


class ProductThreeDReviewSerializer(serializers.Serializer):
    geometry = serializers.BooleanField()
    texture = serializers.BooleanField()
    scale = serializers.BooleanField()
    orientation = serializers.BooleanField()
    product_match = serializers.BooleanField()
    comment = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class ProductLocalizationBatchSerializer(serializers.Serializer):
    product_ids = serializers.ListField(
        child=serializers.UUIDField(),
        min_length=1,
        max_length=100,
    )
    languages = serializers.ListField(
        child=serializers.ChoiceField(choices=["zh-CN", "en"]),
        min_length=1,
        max_length=2,
    )
    provider_key = serializers.ChoiceField(
        choices=["default", "fixture_translation"],
        default="default",
    )
    fixture_behaviors = serializers.DictField(
        child=serializers.ChoiceField(
            choices=["success", "partial_failure", "timeout", "failure", "low_quality"]
        ),
        required=False,
        default=dict,
    )
    glossary = serializers.DictField(
        child=serializers.CharField(),
        required=False,
        default=dict,
    )

    def validate(self, attrs):
        attrs["product_ids"] = list(dict.fromkeys(attrs["product_ids"]))
        attrs["languages"] = list(dict.fromkeys(attrs["languages"]))
        return attrs


class ProductTransitionSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True)
