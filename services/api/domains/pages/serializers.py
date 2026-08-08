from django.utils import timezone
from rest_framework import serializers

from domains.integrations.services import public_inventory_for_product
from domains.products.models import Product, ProductStatus
from domains.products.serializers import (
    PUBLIC_COMMERCIAL_FIELDS,
    ProductSerializer,
    PublicProductSerializer,
)

from .access import response_hours_for_page
from .growth_pages import GROWTH_PAGE_CONFIGURATION_KEY
from .models import ShareLink, SharePage, SharePageProduct

PUBLIC_PAGE_CONFIGURATION_FIELDS = {
    "eyebrow",
    "hero_title",
    "hero_description",
    "cta_label",
    "response_promise",
    "response_hours",
    "visible_commercial_fields",
    "trust_items",
    "downloads_allowed",
    "ai_labels_visible",
}
PAGE_LOCALIZATION_FIELDS = {
    "name",
    "eyebrow",
    "hero_title",
    "hero_description",
    "cta_label",
    "response_promise",
}
PAGE_LOCALIZATION_REQUIRED_FIELDS = tuple(sorted(PAGE_LOCALIZATION_FIELDS))
PUBLIC_BRAND_FIELDS = {"logo_url", "primary_color", "secondary_color"}
PUBLIC_CONTACT_FIELDS = {"sales_email", "email", "phone", "whatsapp", "website"}
PUBLIC_RECIPIENT_OVERRIDE_FIELDS = {
    "display_name",
    "currency",
    "price",
    "price_min",
    "price_max",
    "moq",
    "lead_time_days",
}
PAGE_VISIBLE_COMMERCIAL_FIELDS = PUBLIC_COMMERCIAL_FIELDS | {
    "inventory",
    "selling_points",
    "certifications",
    "variant_options",
}


def visible_commercial_fields_for_page(page):
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    if "visible_commercial_fields" not in configuration:
        return set(PAGE_VISIBLE_COMMERCIAL_FIELDS)
    configured = configuration.get("visible_commercial_fields")
    if not isinstance(configured, list):
        return set()
    return set(configured) & PAGE_VISIBLE_COMMERCIAL_FIELDS


class SharePageProductSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    product_id = serializers.UUIDField(write_only=True)

    class Meta:
        model = SharePageProduct
        fields = [
            "id",
            "product",
            "product_id",
            "position",
            "is_visible",
            "recipient_override",
        ]

    def validate_recipient_override(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("客户专属覆盖必须是对象。")
        unsupported = sorted(set(value) - PUBLIC_RECIPIENT_OVERRIDE_FIELDS)
        if unsupported:
            raise serializers.ValidationError(f"不支持覆盖字段：{', '.join(unsupported)}。")
        return value


class ShareLinkSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)
    access_url = serializers.SerializerMethodField()
    owner_id = serializers.IntegerField(required=False, allow_null=True)
    owner_email = serializers.EmailField(source="owner.email", read_only=True, allow_null=True)

    class Meta:
        model = ShareLink
        exclude = ["organization", "password_hash", "owner"]
        read_only_fields = ["token", "page"]

    def get_access_url(self, link):
        return f"/s/{link.token}"

    def create(self, validated_data):
        owner_id = validated_data.pop("owner_id", None)
        password = validated_data.pop("password", "")
        link = super().create(validated_data)
        if owner_id is not None:
            link.owner_id = owner_id
        if password:
            link.set_password(password)
        if password or owner_id is not None:
            link.save(update_fields=["password_hash", "owner", "updated_at"])
        return link

    def update(self, instance, validated_data):
        owner_id_supplied = "owner_id" in validated_data
        owner_id = validated_data.pop("owner_id", None)
        password_supplied = "password" in validated_data
        password = validated_data.pop("password", "")
        link = super().update(instance, validated_data)
        update_fields = []
        if owner_id_supplied:
            link.owner_id = owner_id
            update_fields.append("owner")
        if password_supplied:
            link.set_password(password)
            update_fields.append("password_hash")
        if update_fields:
            link.save(update_fields=[*update_fields, "updated_at"])
        return link

    def validate_owner_id(self, value):
        if value is None:
            return value
        request = self.context.get("request")
        if (
            request is None
            or not request.organization.organizationmember_set.filter(
                user_id=value,
                is_active=True,
            ).exists()
        ):
            raise serializers.ValidationError("负责人必须是当前企业的有效成员。")
        return value


class SharePageSerializer(serializers.ModelSerializer):
    page_products = SharePageProductSerializer(many=True, required=False)
    share_links = ShareLinkSerializer(many=True, read_only=True)
    product_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = SharePage
        exclude = ["organization"]
        read_only_fields = ["published_at"]

    def validate_public_slug(self, value):
        return value or None

    def validate_configuration(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("页面配置必须是对象。")
        configuration = dict(value)
        if GROWTH_PAGE_CONFIGURATION_KEY in configuration:
            raise serializers.ValidationError(
                {GROWTH_PAGE_CONFIGURATION_KEY: "该字段仅供 Growth 服务使用。"}
            )
        if "response_hours" in configuration:
            response_hours = configuration["response_hours"]
            if isinstance(response_hours, bool):
                raise serializers.ValidationError({"response_hours": "必须是 1 到 720 的整数。"})
            try:
                response_hours = int(response_hours)
            except (TypeError, ValueError) as error:
                raise serializers.ValidationError(
                    {"response_hours": "必须是 1 到 720 的整数。"}
                ) from error
            if not 1 <= response_hours <= 720:
                raise serializers.ValidationError({"response_hours": "必须是 1 到 720 的整数。"})
            configuration["response_hours"] = response_hours
        if "visible_commercial_fields" in configuration:
            visible_fields = configuration["visible_commercial_fields"]
            if not isinstance(visible_fields, list):
                raise serializers.ValidationError(
                    {"visible_commercial_fields": "必须是字段名称列表。"}
                )
            invalid = sorted(set(visible_fields) - PAGE_VISIBLE_COMMERCIAL_FIELDS)
            if invalid:
                raise serializers.ValidationError(
                    {"visible_commercial_fields": (f"包含不支持的字段：{', '.join(invalid)}。")}
                )
            configuration["visible_commercial_fields"] = list(dict.fromkeys(visible_fields))
        if "localizations" in configuration:
            localizations = configuration["localizations"]
            if not isinstance(localizations, dict):
                raise serializers.ValidationError({"localizations": "页面多语言文案必须是对象。"})
            normalized = {}
            for language, localized in localizations.items():
                language = str(language).strip()
                if not language or len(language) > 16 or not isinstance(localized, dict):
                    raise serializers.ValidationError(
                        {"localizations": "语言代码或页面多语言文案格式无效。"}
                    )
                unsupported = sorted(set(localized) - PAGE_LOCALIZATION_FIELDS)
                if unsupported:
                    raise serializers.ValidationError(
                        {
                            "localizations": (
                                f"{language} 包含不支持的页面字段：{', '.join(unsupported)}。"
                            )
                        }
                    )
                normalized[language] = {
                    field: str(localized.get(field, "")).strip()
                    for field in PAGE_LOCALIZATION_FIELDS
                }
            configuration["localizations"] = normalized
        return configuration

    def create(self, validated_data):
        products_data = validated_data.pop("page_products", [])
        page = SharePage.objects.create(**validated_data)
        self._replace_products(page, products_data)
        return page

    def update(self, instance, validated_data):
        products_data = validated_data.pop("page_products", None)
        page = super().update(instance, validated_data)
        if products_data is not None:
            page.page_products.all().delete()
            self._replace_products(page, products_data)
        return page

    def _replace_products(self, page, products_data):
        organization = self.context["request"].organization
        for index, item in enumerate(products_data):
            product = Product.objects.filter(
                id=item["product_id"],
                organization=organization,
            ).first()
            if product is None:
                raise serializers.ValidationError({"product_id": "产品不存在。"})
            if product.status != ProductStatus.ACTIVE:
                raise serializers.ValidationError(
                    {"product_id": "只有已发布的产品才能加入销售页面。"}
                )
            if (product.commercial_terms or {}).get("_demo_data") is True:
                raise serializers.ValidationError({"product_id": "演示产品不能加入正式销售页面。"})
            SharePageProduct.objects.create(
                organization=organization,
                page=page,
                product=product,
                position=item.get("position", index),
                is_visible=item.get("is_visible", True),
                recipient_override=item.get("recipient_override", {}),
            )

    def to_representation(self, instance):
        payload = super().to_representation(instance)
        configuration = payload.get("configuration")
        if isinstance(configuration, dict):
            payload["configuration"] = {
                key: value
                for key, value in configuration.items()
                if key != GROWTH_PAGE_CONFIGURATION_KEY
            }
        return payload


class PublicSharePageSerializer(serializers.ModelSerializer):
    organization = serializers.SerializerMethodField()
    products = serializers.SerializerMethodField()
    access = serializers.SerializerMethodField()
    response_hours = serializers.SerializerMethodField()
    seo = serializers.SerializerMethodField()

    class Meta:
        model = SharePage
        fields = [
            "id",
            "name",
            "type",
            "status",
            "public_slug",
            "language",
            "currency",
            "tracking_level",
            "seo_index",
            "configuration",
            "expires_at",
            "organization",
            "products",
            "access",
            "response_hours",
            "seo",
        ]

    def get_organization(self, page):
        organization = page.organization
        brand = organization.brand_settings if isinstance(organization.brand_settings, dict) else {}
        contact = (
            organization.contact_settings if isinstance(organization.contact_settings, dict) else {}
        )
        return {
            "id": str(organization.id),
            "name": organization.name,
            "brand_name": organization.brand_name,
            "description": organization.description,
            "brand_settings": {key: brand[key] for key in PUBLIC_BRAND_FIELDS if key in brand},
            "contact_settings": {
                key: contact[key] for key in PUBLIC_CONTACT_FIELDS if key in contact
            },
        }

    def get_products(self, page):
        entries = page.page_products.filter(
            is_visible=True, product__status=ProductStatus.ACTIVE
        ).select_related("product")
        visible_fields = visible_commercial_fields_for_page(page)
        products = []
        for entry in entries:
            if (entry.product.commercial_terms or {}).get("_demo_data") is True:
                continue
            product = {
                **PublicProductSerializer(
                    entry.product,
                    context={
                        "page": page,
                        "language": self.context.get("language") or page.language,
                    },
                ).data,
                "recipient_override": {
                    key: entry.recipient_override[key]
                    for key in PUBLIC_RECIPIENT_OVERRIDE_FIELDS
                    if key in entry.recipient_override
                    and (key == "display_name" or key in visible_fields)
                },
            }
            if "inventory" in visible_fields:
                product["inventory"] = public_inventory_for_product(
                    product=entry.product,
                    page_type=page.type,
                )
            products.append(product)
        return products

    def get_seo(self, page):
        requested = self.context.get("language") or page.language
        languages = {page.organization.default_language}
        for entry in page.page_products.all():
            languages.update(
                item.language
                for item in entry.product.localizations.all()
                if item.status == "PUBLISHED"
            )
        available = sorted(language for language in languages if language)
        return {
            "requested_language": requested,
            "canonical_language": page.language,
            "available_languages": available,
            "alternate_refs": [
                {
                    "language": language,
                    "public_slug": page.public_slug,
                    "query": {"lang": language},
                }
                for language in available
            ],
        }

    def get_access(self, page):
        return {
            "generated_at": timezone.now(),
            "downloads_allowed": page.configuration.get("downloads_allowed", True),
            "ai_labels_visible": page.configuration.get("ai_labels_visible", True),
        }

    def get_response_hours(self, page):
        return response_hours_for_page(page)

    def to_representation(self, instance):
        payload = super().to_representation(instance)
        configuration = payload.get("configuration", {})
        requested = self.context.get("language") or instance.language
        localizations = (
            configuration.get("localizations", {})
            if isinstance(configuration.get("localizations"), dict)
            else {}
        )
        localized = localizations.get(requested, {})
        public_configuration = {
            key: configuration[key]
            for key in PUBLIC_PAGE_CONFIGURATION_FIELDS
            if key in configuration
        }
        if isinstance(localized, dict):
            localized_name = str(localized.get("name", "")).strip()
            if localized_name:
                payload["name"] = localized_name
            for field in PAGE_LOCALIZATION_FIELDS - {"name"}:
                value = str(localized.get(field, "")).strip()
                if value:
                    public_configuration[field] = value
        payload["configuration"] = public_configuration
        payload["page_localization"] = {
            "requested_language": requested,
            "source_language": requested if localized else instance.language,
            "status": "LOCALIZED" if localized else "FALLBACK_DEFAULT",
        }
        return payload
