from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from domains.accounts.models import Notification, Organization, OrganizationMember, OrganizationRole
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun, UsageLedger
from domains.analytics.models import BuyerSession, TrackingEvent
from domains.inquiries.models import BuyerContact, Inquiry, InquiryItem, InquiryNote, Lead
from domains.pages.models import (
    ShareLink,
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import (
    AttributeDefinition,
    AttributeScope,
    AttributeValueStatus,
    Category,
    CategoryAttribute,
    ConfirmationStatus,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductSchemaState,
    ProductStatus,
    ProductVariant,
    SourceType,
    VariantAttributeValue,
)

User = get_user_model()


def fact(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


PRODUCTS = [
    ("LED 太阳能路灯", "SL-120 Pro", "户外照明", "120 W", "IP66", "38", "46", 100, 20),
    ("工业防水泛光灯", "FL-080 IP66", "工业照明", "80 W", "IP66", "18", "23", 200, 16),
    ("UFO 工矿灯", "HB-200", "工业照明", "200 W", "IP65", "29", "35", 100, 18),
    ("户外防眩壁灯", "WL-040", "户外照明", "40 W", "IP65", "12", "17", 300, 22),
    ("智能调光控制器", "AC-012", "控制与配件", "12 V", "IP54", "6", "9", 500, 14),
    ("模块化道路灯", "ML-060", "道路照明", "60–180 W", "IP67", "44", "52", 100, 24),
]


class Command(BaseCommand):
    help = "Create or refresh a complete local Showra demo workspace."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="showra-demo")

    def handle(self, *args, **options):
        password = options["password"]
        admin, _ = User.objects.get_or_create(
            username="admin@jiaguang.cn",
            defaults={"email": "admin@jiaguang.cn", "first_name": "林晨"},
        )
        admin.email = "admin@jiaguang.cn"
        admin.set_password(password)
        admin.save()
        operator, _ = User.objects.get_or_create(
            username="operator@showra.ai",
            defaults={"email": "operator@showra.ai", "first_name": "林澈"},
        )
        operator.email = "operator@showra.ai"
        operator.set_password(password)
        operator.save()

        organization, _ = Organization.objects.update_or_create(
            slug="jiaguang",
            defaults={
                "name": "佳光照明有限公司",
                "brand_name": "JIAGUANG LIGHTING",
                "default_language": "zh-CN",
                "default_currency": "USD",
                "description": (
                    "专注户外与工业照明产品研发制造，为全球工程商和分销商提供可靠照明解决方案。"
                ),
                "brand_settings": {"primary_color": "#173f3a", "accent_color": "#059669"},
                "contact_settings": {"email": "sales@jiaguang.cn", "phone": "+86 760 8888 1200"},
                "business_defaults": {"trade_terms": ["FOB Shenzhen", "EXW"]},
                "privacy_settings": {"anonymous_analytics": True, "link_forms_after_submit": True},
            },
        )
        platform_org, _ = Organization.objects.get_or_create(
            slug="showra-platform",
            defaults={"name": "Showra Platform", "brand_name": "Showra"},
        )
        OrganizationMember.objects.update_or_create(
            organization=organization,
            user=admin,
            defaults={"role": OrganizationRole.OWNER, "is_active": True},
        )
        OrganizationMember.objects.update_or_create(
            organization=platform_org,
            user=operator,
            defaults={"role": OrganizationRole.PLATFORM_OPERATOR, "is_active": True},
        )
        OrganizationMember.objects.update_or_create(
            organization=organization,
            user=operator,
            defaults={"role": OrganizationRole.VIEWER, "is_active": True},
        )

        category_root, _ = Category.objects.update_or_create(
            organization=organization,
            key="lighting-products",
            defaults={"display_name": "照明产品", "schema_version": 1},
        )
        categories = {}
        for category_name in {item[2] for item in PRODUCTS}:
            category, _ = Category.objects.update_or_create(
                organization=organization,
                key={
                    "户外照明": "outdoor-lighting",
                    "工业照明": "industrial-lighting",
                    "控制与配件": "controls-accessories",
                    "道路照明": "road-lighting",
                }[category_name],
                defaults={
                    "parent": category_root,
                    "display_name": category_name,
                    "schema_version": 1,
                },
            )
            categories[category_name] = category

        product_definitions = {}
        for key, display in {
            "rated_power": "额定功率",
            "protection_rating": "防护等级",
            "material": "灯体材质",
            "color_temperature": "色温",
        }.items():
            definition, _ = AttributeDefinition.objects.update_or_create(
                organization=organization,
                key=key,
                scope=AttributeScope.PRODUCT,
                defaults={"display_name": display, "data_type": "TEXT"},
            )
            product_definitions[key] = definition
        variant_definitions = {}
        for key, display in {"color_temperature": "色温", "color": "颜色"}.items():
            definition, _ = AttributeDefinition.objects.update_or_create(
                organization=organization,
                key=key,
                scope=AttributeScope.VARIANT,
                defaults={"display_name": display, "data_type": "ENUM"},
            )
            variant_definitions[key] = definition
        for category in categories.values():
            for order, definition in enumerate(
                [*product_definitions.values(), *variant_definitions.values()], start=1
            ):
                CategoryAttribute.objects.update_or_create(
                    organization=organization,
                    category=category,
                    attribute_definition=definition,
                    defaults={
                        "display_order": order * 10,
                        "origin": "SYSTEM",
                        "confidence": 1,
                        "status": "ACTIVE",
                    },
                )

        product_objects = []
        for index, product_data in enumerate(PRODUCTS):
            name, model, category_name, power, protection, low, high, moq, lead = product_data
            defaults = {
                "capture_profile": "QUALITY" if index < 4 else "FAST",
                "status": ProductStatus.ACTIVE,
                "category": categories[category_name],
                "category_confidence": Decimal("1"),
                "category_source": "IMPORT",
                "name": fact(name),
                "model_number": fact(model),
                "description": fact(f"{name}采用可靠耐候结构，适合工程、分销和长期户外使用。"),
                "selling_points": ["已审核产品事实", "支持工程定制", "出货前质量检查"],
                "commercial_terms": {
                    "_demo_data": True,
                    "currency": "USD",
                    "price_min": low,
                    "price_max": high,
                    "moq": moq,
                    "lead_time_days": lead,
                    "sample_supported": True,
                },
                "certifications": ["CE", "RoHS", "ISO 9001"],
                "completeness": {
                    "critical_fields_score": 100,
                    "media_coverage_score": 92,
                    "commercial_fields_score": 100,
                    "localization_score": 100,
                    "total_score": 98,
                },
                "published_at": timezone.now(),
            }
            product = Product.objects.filter(
                organization=organization, model_number__value=model
            ).first()
            if product is None:
                product = Product.objects.create(organization=organization, **defaults)
            else:
                for field, value in defaults.items():
                    setattr(product, field, value)
                product.save()
            attrs = {
                "rated_power": ("额定功率", power, ""),
                "protection_rating": ("防护等级", protection, ""),
                "material": ("灯体材质", "压铸铝", ""),
                "color_temperature": ("色温", ["3000K", "4000K", "6500K"], ""),
            }
            for key, (display, value, unit) in attrs.items():
                ProductAttribute.objects.update_or_create(
                    organization=organization,
                    product=product,
                    key=key,
                    defaults={
                        "attribute_definition": product_definitions[key],
                        "display_name": display,
                        "value": value,
                        "unit": unit,
                        "source_type": SourceType.CONFIRMED,
                        "confidence": Decimal("1"),
                        "confirmation_status": ConfirmationStatus.CONFIRMED,
                        "visibility": "PUBLIC",
                        "value_status": AttributeValueStatus.PRESENT,
                    },
                )
            variant, _ = ProductVariant.objects.update_or_create(
                organization=organization,
                product=product,
                sku=model.replace(" ", "-").upper(),
                defaults={
                    "option_values": {"color_temperature": "6500K", "color": "深灰"},
                    "moq": moq,
                    "price_policy": "RANGE",
                    "price": Decimal(low),
                    "currency": "USD",
                    "lead_time_days": lead,
                },
            )
            for key, value in {"color_temperature": "6500K", "color": "深灰"}.items():
                VariantAttributeValue.objects.update_or_create(
                    organization=organization,
                    variant=variant,
                    attribute_definition=variant_definitions[key],
                    defaults={
                        "value": value,
                        "value_status": AttributeValueStatus.PRESENT,
                        "source_type": SourceType.IMPORTED,
                        "confidence": 1,
                    },
                )
            ProductSchemaState.objects.update_or_create(
                organization=organization,
                product=product,
                defaults={
                    "category": categories[category_name],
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
                    "name": model,
                    "description": "Verified lighting product for distributors and project buyers.",
                    "selling_points": ["Verified specifications", "Customization available"],
                },
            )
            product_objects.append(product)

        page, _ = SharePage.objects.update_or_create(
            public_slug="jiaguang",
            defaults={
                "organization": organization,
                "name": "2026 户外与工业照明产品目录",
                "type": SharePageType.PUBLIC_CATALOG,
                "status": SharePageStatus.PUBLISHED,
                "language": "en",
                "currency": "USD",
                "tracking_level": "DETAILED",
                "seo_index": True,
                "configuration": {
                    "_demo_data": True,
                    "hero_title": "Reliable light. Built for real projects.",
                    "downloads_allowed": True,
                    "ai_labels_visible": True,
                },
                "published_at": timezone.now(),
            },
        )
        for index, product in enumerate(product_objects):
            SharePageProduct.objects.update_or_create(
                organization=organization,
                page=page,
                product=product,
                defaults={"position": index, "is_visible": True},
            )
        targeted, _ = SharePage.objects.update_or_create(
            organization=organization,
            name="Hanul Engineering 专属方案",
            defaults={
                "type": SharePageType.TARGETED,
                "status": SharePageStatus.PUBLISHED,
                "language": "en",
                "currency": "USD",
                "tracking_level": "DETAILED",
                "configuration": {
                    "_demo_data": True,
                    "customer_greeting": "Prepared for Hanul Engineering",
                },
                "published_at": timezone.now(),
            },
        )
        for index, product in enumerate(product_objects[:3]):
            SharePageProduct.objects.update_or_create(
                organization=organization,
                page=targeted,
                product=product,
                defaults={
                    "position": index,
                    "recipient_override": {"price_discount_percent": 4},
                },
            )
        link, _ = ShareLink.objects.update_or_create(
            token="hanul-2026",
            defaults={
                "organization": organization,
                "page": targeted,
                "label": "Hanul Q3 sourcing",
                "recipient_name": "Hanul Engineering",
                "recipient_email": "daniel.kim@hanul.kr",
                "expires_at": timezone.now() + timedelta(days=90),
                "is_active": True,
            },
        )
        self._create_inquiry(organization, page, link, product_objects[0], admin)
        self._create_jobs(organization, product_objects)
        Notification.objects.get_or_create(
            organization=organization,
            type="PRODUCT_REVIEW_READY",
            entity_id=product_objects[0].id,
            defaults={
                "title": "产品已可以审核",
                "message": f"{product_objects[0].name['value']} 的资产处理已完成。",
                "entity_type": "Product",
                "action_url": f"/products/{product_objects[0].id}",
            },
        )
        self.stdout.write(self.style.SUCCESS("Showra demo data is ready."))
        self.stdout.write(f"Admin: admin@jiaguang.cn / {password}")
        self.stdout.write(f"Operator: operator@showra.ai / {password}")
        self.stdout.write("Public catalog: /p/jiaguang")
        self.stdout.write("Targeted page: /s/hanul-2026")

    def _create_inquiry(self, organization, page, link, product, admin):
        contact, _ = BuyerContact.objects.update_or_create(
            organization=organization,
            email="daniel.kim@hanul.kr",
            defaults={
                "name": "Daniel Kim",
                "company": "Hanul Engineering",
                "country": "KR",
                "phone": "+82 10 5842 0918",
            },
        )
        inquiry, _ = Inquiry.objects.update_or_create(
            organization=organization,
            number="RFQ-240729-018",
            defaults={
                "contact": contact,
                "page": page,
                "share_link": link,
                "status": "SUBMITTED",
                "target_delivery": timezone.localdate() + timedelta(days=45),
                "destination": "Busan Port, Korea",
                "requirements": "需要 300 件和 500 件阶梯报价，产品与包装定制项目 LOGO。",
                "trade_terms": "FOB Shenzhen",
                "intent_score": 92,
                "signal_summary": {
                    "strongest_signals": ["inquiry_submit", "document_download", "compare_add"]
                },
                "assigned_to": admin,
            },
        )
        variant = product.variants.first()
        InquiryItem.objects.update_or_create(
            organization=organization,
            inquiry=inquiry,
            product=product,
            defaults={
                "variant": variant,
                "quantity": 300,
                "variant_selection": {"color_temperature": "6500K", "color": "深灰"},
                "sample_requested": True,
            },
        )
        lead, _ = Lead.objects.update_or_create(
            organization=organization,
            inquiry=inquiry,
            defaults={
                "contact": contact,
                "page": page,
                "share_link": link,
                "status": "NEW",
                "intent_score": 92,
                "signal_summary": inquiry.signal_summary,
                "assigned_to": admin,
            },
        )
        session, _ = BuyerSession.objects.get_or_create(
            organization=organization,
            page=page,
            anonymous_id="demo-hanul-session",
            defaults={"share_link": link, "identity_level": "SELF_IDENTIFIED_LEAD"},
        )
        inquiry.buyer_session_id = session.id
        inquiry.save(update_fields=["buyer_session_id", "updated_at"])
        for index, event_type in enumerate(
            ["page_view", "product_view", "spec_expand", "document_download", "compare_add"]
        ):
            TrackingEvent.objects.get_or_create(
                event_id=f"00000000-0000-4000-8000-{index + 1:012d}",
                defaults={
                    "organization": organization,
                    "session": session,
                    "page": page,
                    "product": product,
                    "event_type": event_type,
                    "occurred_at": timezone.now() - timedelta(minutes=20 - index * 3),
                },
            )
        InquiryNote.objects.get_or_create(
            organization=organization,
            inquiry=inquiry,
            author=admin,
            body="优先确认阴雨天续航和 LOGO 打样费用。",
        )

    def _create_jobs(self, organization, products):
        statuses = [
            GenerationJobStatus.FAILED_FINAL,
            GenerationJobStatus.RUNNING,
            GenerationJobStatus.FAILED_RETRYABLE,
            GenerationJobStatus.SUCCEEDED,
        ]
        for index, product in enumerate(products[:4]):
            job, _ = GenerationJob.objects.update_or_create(
                organization=organization,
                logical_task=["asset_qa", "structured_extraction", "ocr", "white_background"][
                    index
                ],
                idempotency_key=f"demo-job-{index}",
                defaults={
                    "status": statuses[index],
                    "attempt": 3 if index == 0 else 1,
                    "input_payload": {"product_id": str(product.id)},
                    "last_error_code": "SCHEMA_VALIDATION_ERROR" if index == 0 else "",
                },
            )
            ModelRun.objects.get_or_create(
                organization=organization,
                job=job,
                logical_task=job.logical_task,
                defaults={
                    "provider": "mock",
                    "model_id": "showra-mock-v1",
                    "region": "cn-beijing",
                    "prompt_version": "demo/v1",
                    "schema_valid": index != 0,
                    "input_tokens": 1200 + index * 100,
                    "output_tokens": 300 + index * 50,
                    "image_count": 4,
                    "latency_ms": 1500 + index * 240,
                    "estimated_cost": Decimal("0.184") + Decimal(index) / 100,
                    "raw_response": {"demo": True},
                    "parsed_response": {"product_id": str(product.id)},
                },
            )
        UsageLedger.objects.get_or_create(
            organization=organization,
            period=timezone.localdate().replace(day=1),
            logical_task="all",
            defaults={
                "usage": {"products": 48, "input_tokens": 180000},
                "estimated_cost": Decimal("84.26"),
            },
        )
