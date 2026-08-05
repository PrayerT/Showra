import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.pages.models import SharePage, SharePageProduct, SharePageStatus, SharePageType
from domains.products.models import (
    AttributeDefinition,
    AttributeScope,
    AttributeValueStatus,
    Category,
    CategoryAttribute,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductLocalizationGenerationStatus,
    ProductLocalizationStatus,
    ProductSchemaState,
    ProductStatus,
    ProductVariant,
    SourceType,
    VariantAttributeValue,
)

User = get_user_model()

PRODUCTS = [
    {
        "name": "铁基烧结直齿轮",
        "english_name": "Iron-based Sintered Spur Gear",
        "model": "PM-SPUR-CUSTOM",
        "category_key": "sintered-transmission-parts",
        "category_name": "烧结传动件",
        "description": (
            "面向电动工具和小型减速机构的铁基粉末冶金直齿轮产品族，"
            "采用模压成形与烧结工艺，最终材料牌号、齿形精度和热处理要求需按图纸与工况确认。"
        ),
        "english_description": (
            "Drawing-based iron powder metal spur gear family for power tools and compact "
            "gearboxes. Material grade, tooth accuracy and heat treatment require "
            "application review."
        ),
        "selling_points": ["近净成形", "适合批量一致性生产", "支持按图纸进行材料与齿形评审"],
        "attributes": {
            "component_form": "直齿轮",
            "material_family": "铁基粉末冶金材料",
            "manufacturing_process": "粉末压制 + 烧结",
            "reference_application": "电动工具减速箱（需验证）",
            "verification_notice": "材料牌号、密度、齿形精度和热处理待图纸评审",
        },
        "image": "sintered-spur-gear.webp",
        "sources": [
            {
                "url": "https://powdermetallurgy.com/powder-metallurgy-gear/",
                "supports": "粉末冶金齿轮类型、常用材料族、制造流程与应用场景",
            }
        ],
        "prompt": (
            "Photorealistic B2B catalog image of a compact iron powder-metallurgy spur gear "
            "for a power-tool gearbox; neutral studio background; no brand or text."
        ),
    },
    {
        "name": "粉末冶金行星齿轮组",
        "english_name": "Powder Metal Planetary Gear Set",
        "model": "PM-PLANET-CUSTOM",
        "category_key": "sintered-transmission-parts",
        "category_name": "烧结传动件",
        "description": (
            "由内齿圈、太阳轮和行星轮组成的粉末冶金传动件产品族，"
            "适用于紧凑型减速机构；模数、齿数、配对间隙和承载能力必须按整机工况验证。"
        ),
        "english_description": (
            "Drawing-based powder metal ring, sun and planet gear family for compact reducers. "
            "Module, tooth count, backlash and load capacity require system-level validation."
        ),
        "selling_points": ["多零件配套评审", "适合紧凑减速结构", "支持压制与烧结可制造性分析"],
        "attributes": {
            "component_form": "内齿圈 + 太阳轮 + 行星轮",
            "material_family": "铁基粉末冶金材料",
            "manufacturing_process": "粉末压制 + 烧结 + 可选后处理",
            "reference_application": "无绳电钻与电动工具齿轮箱（需验证）",
            "verification_notice": "模数、齿数、侧隙、扭矩与寿命目标待系统评审",
        },
        "image": "planetary-gear-set.webp",
        "sources": [
            {
                "url": "https://powdermetallurgy.com/powder-metallurgy-gear/",
                "supports": "行星齿轮属于常见粉末冶金齿轮产品族",
            }
        ],
        "prompt": (
            "Photorealistic B2B catalog image of a powder-metallurgy planetary gear set for "
            "a cordless drill gearbox; neutral studio background; no brand or text."
        ),
    },
    {
        "name": "粉末冶金内外转子组件",
        "english_name": "Powder Metal Gerotor Set",
        "model": "PM-GEROTOR-CUSTOM",
        "category_key": "sintered-pump-rotors",
        "category_name": "泵类转子",
        "description": (
            "用于机油泵和小型容积泵的内外转子产品族，内转子与外转子需要成对设计和检测；"
            "型线、端面间隙、材料与耐磨处理由客户泵体和介质工况决定。"
        ),
        "english_description": (
            "Matched inner and outer powder metal gerotor family for oil and compact positive "
            "displacement pumps. Profile, end clearance, material and wear treatment are "
            "application-specific."
        ),
        "selling_points": ["内外转子配对开发", "近净成形复杂型线", "支持泵体与介质工况评审"],
        "attributes": {
            "component_form": "内转子 + 外转子",
            "material_family": "铁基粉末冶金材料",
            "manufacturing_process": "粉末压制 + 烧结 + 精整",
            "reference_application": "润滑油泵与小型容积泵（需验证）",
            "verification_notice": "转子型线、端面间隙、介质与寿命目标待泵系统评审",
        },
        "image": "gerotor-set.webp",
        "sources": [
            {
                "url": "https://commons.wikimedia.org/wiki/File:Ko%C5%82a_z%C4%99bate_pompy_gerotorowej.jpg",
                "supports": "真实 gerotor 内外转子的结构参照；该图片未直接用于目录素材",
            },
            {
                "url": "https://powdermetallurgy.com/powder-metallurgy-parts-gallery/",
                "supports": "油泵转子是常见粉末冶金产品类别；该站图片未下载或复用",
            },
        ],
        "prompt": (
            "Photorealistic B2B catalog image of a matched inner-and-outer powder metal gerotor "
            "pair; neutral studio background; no brand or text."
        ),
    },
    {
        "name": "含油烧结青铜轴套",
        "english_name": "Oil-Impregnated Sintered Bronze Bushing",
        "model": "PM-BRONZE-BUSH-CUSTOM",
        "category_key": "sintered-bearings-bushings",
        "category_name": "烧结轴承与衬套",
        "description": (
            "采用多孔烧结青铜并进行含油处理的滑动轴套产品族，适用于电机、家电和一般工业机构；"
            "尺寸、公差、油品、载荷、速度和工作温度必须按实际工况确认。"
        ),
        "english_description": (
            "Porous oil-impregnated sintered bronze sleeve bushing family for motors, appliances "
            "and general machinery. Dimensions, lubricant, load, speed and temperature "
            "require validation."
        ),
        "selling_points": ["多孔含油结构", "适合低维护滑动支承", "支持尺寸与工况选型"],
        "attributes": {
            "component_form": "圆柱形滑动轴套",
            "material_family": "烧结青铜",
            "manufacturing_process": "粉末压制 + 烧结 + 含油",
            "reference_application": "电机、家电与一般工业机构（需验证）",
            "verification_notice": "尺寸、公差、油品、载荷、速度与温度待工况确认",
        },
        "image": "sintered-bronze-bushings.webp",
        "sources": [
            {
                "url": "https://www.powdermetalgear.com/powder-metallurgy/sintered-bushing/sintered-iron-bushings.html",
                "supports": "烧结含油轴套的材料、含油结构与典型工况参数类别",
            },
            {
                "url": "https://commons.wikimedia.org/wiki/File:DSM_Bronze_Sintered_Bush.jpeg",
                "supports": "真实烧结青铜轴套外观参照；该图片未直接用于目录素材",
            },
        ],
        "prompt": (
            "Photorealistic B2B catalog image of three oil-impregnated sintered bronze sleeve "
            "bushings; neutral studio background; no brand or text."
        ),
    },
]


def fact(value, evidence_ids):
    return {
        "value": value,
        "source_type": SourceType.IMPORTED,
        "evidence_ids": [str(item) for item in evidence_ids],
        "confidence": 1,
        "confirmation_status": ConfirmationStatus.CONFIRMED,
    }


class Command(BaseCommand):
    help = "Create or refresh the formal-flow powder metallurgy test organization."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="showra-demo")

    def handle(self, *args, **options):
        owner, _ = User.objects.get_or_create(
            username="owner@sintera-pm.example",
            defaults={"email": "owner@sintera-pm.example", "first_name": "示例管理员"},
        )
        owner.email = "owner@sintera-pm.example"
        owner.first_name = "示例管理员"
        owner.set_password(options["password"])
        owner.save()

        organization, _ = Organization.objects.update_or_create(
            slug="sintera-pm-demo",
            defaults={
                "name": "SINTERA 精密烧结件有限公司",
                "brand_name": "SINTERA PM",
                "default_language": "zh-CN",
                "default_currency": "CNY",
                "description": (
                    "专注粉末冶金齿轮、泵类转子与含油轴套的按图开发和批量制造，"
                    "产品参数与最终适配依据客户图纸及工况确认。"
                ),
                "brand_settings": {
                    "primary_color": "#26352f",
                    "secondary_color": "#b7793f",
                },
                "contact_settings": {
                    "email": "sales@sintera-pm.example",
                    "website": "https://sintera-pm.example",
                },
                "business_defaults": {
                    "supply_mode": "DRAWING_BASED",
                    "quote_requires_review": True,
                },
                "privacy_settings": {
                    "anonymous_analytics": True,
                    "link_forms_after_submit": True,
                },
            },
        )
        OrganizationMember.objects.update_or_create(
            organization=organization,
            user=owner,
            defaults={"role": OrganizationRole.OWNER, "is_active": True},
        )

        categories = self._create_categories(organization)
        product_definitions, variant_definition = self._create_attribute_schema(
            organization, categories
        )
        products = []
        for index, item in enumerate(PRODUCTS):
            product = self._upsert_product(
                organization,
                owner,
                categories[item["category_key"]],
                product_definitions,
                variant_definition,
                item,
            )
            products.append(product)
            self.stdout.write(f"  [{index + 1}/{len(PRODUCTS)}] {item['name']}")
        self._create_draft_catalog(organization, products)

        self.stdout.write(self.style.SUCCESS("Powder metallurgy formal-flow workspace is ready."))
        self.stdout.write(f"Organization: {organization.name}")
        self.stdout.write(f"Owner: {owner.username} / {options['password']}")
        self.stdout.write(
            f"Products: {len(products)} (formal test records; images still require upload workflow)"
        )

    def _create_categories(self, organization):
        root, _ = Category.objects.update_or_create(
            organization=organization,
            key="powder-metallurgy-components",
            defaults={"display_name": "粉末冶金件", "schema_version": 1},
        )
        categories = {}
        for key, display_name in {
            "sintered-transmission-parts": "烧结传动件",
            "sintered-pump-rotors": "泵类转子",
            "sintered-bearings-bushings": "烧结轴承与衬套",
        }.items():
            categories[key], _ = Category.objects.update_or_create(
                organization=organization,
                key=key,
                defaults={
                    "parent": root,
                    "display_name": display_name,
                    "schema_version": 1,
                },
            )
        return categories

    def _create_attribute_schema(self, organization, categories):
        definitions = {}
        for key, display_name in {
            "component_form": "零件形式",
            "material_family": "材料族",
            "manufacturing_process": "制造工艺",
            "reference_application": "参考应用",
            "verification_notice": "待验证边界",
        }.items():
            definitions[key], _ = AttributeDefinition.objects.update_or_create(
                organization=organization,
                key=key,
                scope=AttributeScope.PRODUCT,
                defaults={"display_name": display_name, "data_type": "TEXT"},
            )
        supply_mode, _ = AttributeDefinition.objects.update_or_create(
            organization=organization,
            key="supply_mode",
            scope=AttributeScope.VARIANT,
            defaults={
                "display_name": "供货方式",
                "data_type": "ENUM",
                "enum_options": ["按图定制"],
            },
        )
        for category in categories.values():
            for order, definition in enumerate([*definitions.values(), supply_mode], start=1):
                CategoryAttribute.objects.update_or_create(
                    organization=organization,
                    category=category,
                    attribute_definition=definition,
                    defaults={
                        "display_order": order * 10,
                        "origin": "IMPORT",
                        "confidence": 1,
                        "status": "ACTIVE",
                    },
                )
        return definitions, supply_mode

    def _upsert_product(
        self,
        organization,
        owner,
        category,
        definitions,
        variant_definition,
        item,
    ):
        product = Product.objects.filter(
            organization=organization, model_number__value=item["model"]
        ).first()
        defaults = {
            "capture_profile": "QUALITY",
            "status": ProductStatus.ACTIVE,
            "category": category,
            "category_confidence": 1,
            "category_source": "IMPORT",
            "selling_points": item["selling_points"],
            "commercial_terms": {
                "_confirmed_fields": ["selling_points", "variant_options"],
                "price_policy": "HIDDEN",
                "supply_mode": "DRAWING_BASED",
            },
            "certifications": [],
            "completeness": {
                "critical_fields_score": 75,
                "media_coverage_score": 100,
                "commercial_fields_score": 20,
                "localization_score": 100,
                "total_score": 74,
                "risk_status": "NORMAL",
                "risk_reasons": [],
            },
            "published_at": timezone.now(),
        }
        if product is None:
            product = Product.objects.create(
                organization=organization,
                name={},
                model_number={"value": item["model"]},
                description={},
                **defaults,
            )
        else:
            for field, value in defaults.items():
                setattr(product, field, value)
            product.save()

        evidence_ids = []
        for source in item["sources"]:
            raw_text = json.dumps(
                {
                    "source_url": source["url"],
                    "supports": source["supports"],
                    "notice": "外部行业参考，不证明演示企业自身能力。",
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            evidence = Evidence.objects.filter(
                organization=organization,
                product=product,
                type=EvidenceType.IMPORT,
                raw_text=raw_text,
            ).first()
            if evidence is None:
                evidence = Evidence.objects.create(
                    organization=organization,
                    product=product,
                    type=EvidenceType.IMPORT,
                    raw_text=raw_text,
                    created_by="IMPORT",
                )
            evidence_ids.append(evidence.id)

        product.name = fact(item["name"], evidence_ids)
        product.model_number = fact(item["model"], evidence_ids)
        product.description = fact(item["description"], evidence_ids)
        product.save(update_fields=["name", "model_number", "description", "updated_at"])

        for key, value in item["attributes"].items():
            ProductAttribute.objects.update_or_create(
                organization=organization,
                product=product,
                key=key,
                defaults={
                    "attribute_definition": definitions[key],
                    "display_name": definitions[key].display_name,
                    "value": value,
                    "unit": "",
                    "source_type": SourceType.IMPORTED,
                    "evidence_ids": [str(evidence_id) for evidence_id in evidence_ids],
                    "confidence": 1,
                    "confirmation_status": ConfirmationStatus.CONFIRMED,
                    "visibility": "PUBLIC",
                    "value_status": AttributeValueStatus.PRESENT,
                },
            )

        variant, _ = ProductVariant.objects.update_or_create(
            organization=organization,
            product=product,
            sku=item["model"],
            defaults={
                "option_values": {"supply_mode": "按图定制"},
                "price_policy": "HIDDEN",
                "price": None,
                "currency": "",
                "moq": None,
                "lead_time_days": None,
                "status": "ACTIVE",
            },
        )
        VariantAttributeValue.objects.update_or_create(
            organization=organization,
            variant=variant,
            attribute_definition=variant_definition,
            defaults={
                "value": "按图定制",
                "value_status": AttributeValueStatus.PRESENT,
                "source_type": SourceType.IMPORTED,
                "confidence": 1,
            },
        )
        ProductSchemaState.objects.update_or_create(
            organization=organization,
            product=product,
            defaults={
                "category": category,
                "applied_schema_version": 1,
                "target_schema_version": 1,
                "status": "CURRENT",
                "last_enriched_at": timezone.now(),
            },
        )
        ProductLocalization.objects.update_or_create(
            organization=organization,
            product=product,
            language="en",
            defaults={
                "name": item["english_name"],
                "description": item["english_description"],
                "selling_points": item["selling_points"],
                "status": ProductLocalizationStatus.PUBLISHED,
                "reviewed_by": owner,
                "reviewed_at": timezone.now(),
                "published_by": owner,
                "published_at": timezone.now(),
                "generation_status": ProductLocalizationGenerationStatus.SUCCEEDED,
                "terminology_sources": {"source": "powder_metallurgy_demo_fixture"},
            },
        )
        AuditLog.objects.get_or_create(
            organization=organization,
            action="fixture.powder_metallurgy_product_seeded",
            entity_type="Product",
            entity_id=product.id,
            trace_id=f"seed-pm-{item['model']}",
            defaults={
                "actor": owner,
                "after": {
                    "model": item["model"],
                    "demo_data": False,
                    "source_urls": [source["url"] for source in item["sources"]],
                },
            },
        )
        return product

    def _create_draft_catalog(self, organization, products):
        page, _ = SharePage.objects.update_or_create(
            organization=organization,
            name="SINTERA PM 粉末冶金件目录",
            defaults={
                "type": SharePageType.PUBLIC_CATALOG,
                "status": SharePageStatus.DRAFT,
                "public_slug": None,
                "language": "zh-CN",
                "currency": "CNY",
                "tracking_level": "BASIC",
                "seo_index": False,
                "configuration": {
                    "eyebrow": "粉末冶金零部件",
                    "hero_title": "从图纸与工况开始的烧结件开发",
                    "hero_description": "产品参数与最终适配依据客户图纸及工况确认。",
                    "cta_label": "提交图纸与工况",
                    "downloads_allowed": False,
                    "ai_labels_visible": True,
                },
                "published_at": None,
            },
        )
        for position, product in enumerate(products):
            SharePageProduct.objects.update_or_create(
                organization=organization,
                page=page,
                product=product,
                defaults={"position": position, "is_visible": True},
            )
