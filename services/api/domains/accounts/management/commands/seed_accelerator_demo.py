"""English accelerator demo catalog.

LumenFilm is a fictional supplier. Verified specs point at evidence rows. Fields
that a buyer often asks for and that the warehouse has not measured are stored
as missing or unconfirmed, including one withheld model inference.
"""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone
from PIL import Image, ImageDraw

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset, AssetType
from domains.assets.storage.local import _save_private, resolve_private_path
from domains.integrations.models import (
    ConnectionDirection,
    ConnectionStatus,
    ExternalSkuMapping,
    ExternalSystemConnection,
    ExternalSystemKind,
    InventoryDisplayMode,
    InventoryDisplayPolicy,
    InventorySnapshot,
    MappingSyncStatus,
)
from domains.pages.models import SharePage, SharePageProduct, SharePageStatus, SharePageType
from domains.products.models import (
    AttributeDefinition,
    AttributeScope,
    AttributeValueStatus,
    Category,
    CategoryAttribute,
    CategoryAttributeStatus,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductLocalization,
    ProductLocalizationStatus,
    ProductStatus,
    ProductVariant,
    SourceType,
)

User = get_user_model()

ORG_SLUG = "lumenfilm"


def _fact(value: str, evidence_id: str) -> dict:
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [evidence_id],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


def _commercial_meta(evidence_id: str) -> dict:
    return {
        "confirmation_status": "confirmed",
        "source_type": "declared",
        "evidence_ids": [evidence_id],
        "confidence": 1,
    }


PRODUCTS = [
    {
        "model": "LF-ARC-70",
        "name": "Architectural Solar-Control Window Film",
        "category_key": "architectural-window-film",
        "category_name": "Architectural window film",
        "description": (
            "60-inch solar-control film for curtain-wall and facade glass. "
            "Optical values below come from a warehouse instrument photo."
        ),
        "sku": "LF-ARC-70-60",
        "roll_width_in": "60",
        "moq": 100,
        "lead_time_days": 18,
        "color": (14, 79, 99),
        "inventory": {"on_hand": "480", "available": "420", "reserved": "60", "status": "IN_STOCK"},
        "verified": [
            {
                "key": "visible_light_transmission",
                "name": "Visible light transmission",
                "value": "70",
                "unit": "%",
                "aliases": ["VLT", "visible light transmittance"],
                "confidence": "0.9800",
                "reading": "Spectrophotometer photo: VLT 70% at 550 nm.",
            },
            {
                "key": "uv_rejection",
                "name": "UV rejection",
                "value": "99",
                "unit": "%",
                "aliases": ["UV block", "UVR"],
                "confidence": "0.9700",
                "reading": "Spectrophotometer photo: UV rejection 99% from 300-380 nm.",
            },
            {
                "key": "nominal_thickness",
                "name": "Nominal thickness",
                "value": "2.0",
                "unit": "mil",
                "aliases": ["thickness", "film thickness"],
                "confidence": "0.9900",
                "reading": "Micrometer photo: nominal thickness 2.0 mil.",
            },
        ],
        "missing": [
            {
                "key": "solar_heat_gain_coefficient",
                "name": "Solar heat gain coefficient",
                "unit": "",
                "aliases": ["SHGC"],
            }
        ],
        "withheld": [
            {
                "key": "fire_rating",
                "name": "Fire rating",
                "value": "B1",
                "unit": "",
                "aliases": ["flame rating", "fire classification"],
                "confidence": "0.4100",
            }
        ],
        "selling_points": [
            "Facade and curtain-wall film supplied on 60-inch rolls",
            "Optical values are instrument readings, not brochure estimates",
        ],
    },
    {
        "model": "LF-AUTO-IR15",
        "name": "Automotive Ceramic IR Window Film",
        "category_key": "automotive-window-film",
        "category_name": "Automotive window film",
        "description": (
            "Ceramic infrared film for automotive glass distributors. "
            "Windshield compliance is not on file and must not be assumed."
        ),
        "sku": "LF-AUTO-IR15-ROLL",
        "roll_width_in": "20",
        "moq": 50,
        "lead_time_days": 12,
        "color": (32, 48, 72),
        "inventory": {"on_hand": "30", "available": "18", "reserved": "12", "status": "LOW_STOCK"},
        "verified": [
            {
                "key": "visible_light_transmission",
                "name": "Visible light transmission",
                "value": "15",
                "unit": "%",
                "aliases": ["VLT"],
                "confidence": "0.9800",
                "reading": "Spectrophotometer photo: VLT 15% at 550 nm.",
            },
            {
                "key": "infrared_rejection",
                "name": "Infrared rejection",
                "value": "95",
                "unit": "%",
                "aliases": ["IR rejection", "IRR"],
                "confidence": "0.9600",
                "reading": "Spectrophotometer photo: IR rejection 95%.",
            },
            {
                "key": "nominal_thickness",
                "name": "Nominal thickness",
                "value": "1.5",
                "unit": "mil",
                "aliases": ["thickness"],
                "confidence": "0.9900",
                "reading": "Micrometer photo: nominal thickness 1.5 mil.",
            },
        ],
        "missing": [
            {
                "key": "windshield_compliance",
                "name": "Windshield compliance",
                "unit": "",
                "aliases": ["ECE R43", "windshield legal"],
            }
        ],
        "withheld": [
            {
                "key": "warranty_years",
                "name": "Warranty years",
                "value": "10",
                "unit": "years",
                "aliases": ["warranty"],
                "confidence": "0.5500",
            }
        ],
        "selling_points": [
            "Ceramic IR film for side and rear glass programs",
            "Roll goods for regional automotive film distributors",
        ],
    },
    {
        "model": "LF-SAFE-8MIL",
        "name": "Industrial Safety and Security Window Film",
        "category_key": "safety-window-film",
        "category_name": "Safety and security window film",
        "description": (
            "8 mil safety film for industrial glazing. Blast and impact "
            "classifications are not verified in this catalog."
        ),
        "sku": "LF-SAFE-8MIL-ROLL",
        "roll_width_in": "60",
        "moq": 30,
        "lead_time_days": 21,
        "color": (46, 58, 52),
        "inventory": {"on_hand": "140", "available": "96", "reserved": "44", "status": "IN_STOCK"},
        "verified": [
            {
                "key": "nominal_thickness",
                "name": "Nominal thickness",
                "value": "8",
                "unit": "mil",
                "aliases": ["thickness"],
                "confidence": "0.9900",
                "reading": "Micrometer photo: nominal thickness 8 mil.",
            },
            {
                "key": "break_strength",
                "name": "Break strength",
                "value": "180",
                "unit": "lb/in",
                "aliases": ["tensile break strength"],
                "confidence": "0.9300",
                "reading": "Tensile-test photo: break strength 180 lb/in.",
            },
            {
                "key": "adhesive_type",
                "name": "Adhesive type",
                "value": "Acrylic pressure-sensitive",
                "unit": "",
                "aliases": ["adhesive", "PSA"],
                "confidence": "0.9500",
                "reading": "Warehouse label photo: acrylic pressure-sensitive adhesive.",
            },
        ],
        "missing": [
            {
                "key": "gsa_blast_rating",
                "name": "GSA blast rating",
                "unit": "",
                "aliases": ["blast mitigation", "GSA"],
            },
            {
                "key": "en_12600_classification",
                "name": "EN 12600 classification",
                "unit": "",
                "aliases": ["EN 12600", "impact classification"],
            },
        ],
        "withheld": [],
        "selling_points": [
            "Safety film for industrial and public-building glass",
            "Break strength quoted only from the tensile-test photo on file",
        ],
    },
]


class Command(BaseCommand):
    help = "Seed the fictional English LumenFilm accelerator demo catalog."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="showra-demo")

    def handle(self, *args, **options):
        # Product saves enqueue a catalog snapshot. Run that inline so this
        # command finishes without a local Redis broker.
        from config.celery import app as celery_app

        celery_app.conf.task_always_eager = True
        celery_app.conf.task_eager_propagates = True
        celery_app.conf.task_store_eager_result = False
        organization = _organization()
        user = _user(options["password"])
        OrganizationMember.objects.update_or_create(
            organization=organization,
            user=user,
            defaults={"role": OrganizationRole.OWNER, "is_active": True},
        )
        categories = _categories(organization)
        connection = _connection(organization)
        InventoryDisplayPolicy.objects.update_or_create(
            organization=organization,
            defaults={
                "mode": InventoryDisplayMode.EXACT_AVAILABLE,
                "targeted_only": False,
                "stale_after_minutes": 10080,
                "hide_when_stale": True,
                "allow_inquiry_when_unavailable": True,
            },
        )
        products = []
        for spec in PRODUCTS:
            products.append(_upsert_product(organization, categories, connection, spec))
        page = _showroom(organization, products)
        self.stdout.write(
            self.style.SUCCESS(
                "LumenFilm English demo ready "
                f"slug={organization.slug} showroom=/p/{page.public_slug}?lang=en "
                f"login={user.username}"
            )
        )


def _organization() -> Organization:
    organization, _ = Organization.objects.update_or_create(
        slug=ORG_SLUG,
        defaults={
            "name": "LumenFilm Industrial Supply",
            "brand_name": "LUMENFILM",
            "default_language": "en",
            "default_currency": "USD",
            "description": (
                "Fictional Foshan manufacturer of architectural, automotive, and "
                "industrial window film for cross-border distributors. This local "
                "catalog is an accelerator demo, not a live customer."
            ),
            "brand_settings": {"primary_color": "#0f3d4c", "accent_color": "#d7efe8"},
            "contact_settings": {"email": "sales@lumenfilm.example"},
            "business_defaults": {"trade_terms": ["FOB Shenzhen"]},
            "privacy_settings": {"anonymous_analytics": True},
            "notification_preferences": {"warehouse_capture_requested": False},
        },
    )
    return organization


def _user(password: str):
    user, _ = User.objects.get_or_create(
        username="founder@lumenfilm.example",
        defaults={"email": "founder@lumenfilm.example", "first_name": "Demo Owner"},
    )
    user.email = "founder@lumenfilm.example"
    user.first_name = "Demo Owner"
    user.set_password(password)
    user.save()
    return user


def _categories(organization: Organization) -> dict[str, Category]:
    root, _ = Category.objects.update_or_create(
        organization=organization,
        key="window-film",
        defaults={"display_name": "Window film", "schema_version": 1},
    )
    categories = {}
    for spec in PRODUCTS:
        category, _ = Category.objects.update_or_create(
            organization=organization,
            key=spec["category_key"],
            defaults={
                "parent": root,
                "display_name": spec["category_name"],
                "schema_version": 1,
            },
        )
        categories[spec["category_key"]] = category
    return categories


def _connection(organization: Organization) -> ExternalSystemConnection:
    connection, _ = ExternalSystemConnection.objects.update_or_create(
        organization=organization,
        name="Foshan WMS",
        defaults={
            "provider_key": "wms-snapshot",
            "kind": ExternalSystemKind.WMS,
            "direction": ConnectionDirection.IMPORT_ONLY,
            "status": ConnectionStatus.ACTIVE,
            "capabilities": ["inventory.read"],
            "config": {"authority": "external", "write_back": False},
        },
    )
    return connection


def _upsert_product(organization, categories, connection, spec: dict) -> Product:
    category = categories[spec["category_key"]]
    product = Product.objects.filter(
        organization=organization,
        model_number__value=spec["model"],
    ).first()
    if product is None:
        product = Product.objects.create(
            organization=organization,
            capture_profile="QUALITY",
            status=ProductStatus.ACTIVE,
            category=category,
            category_confidence=Decimal("1"),
            category_source="USER",
            name={"value": spec["name"], "confirmation_status": "unconfirmed"},
            model_number={"value": spec["model"], "confirmation_status": "unconfirmed"},
            description={"value": spec["description"], "confirmation_status": "unconfirmed"},
            published_at=timezone.now(),
        )
    product.category = category
    product.status = ProductStatus.ACTIVE
    product.capture_profile = "QUALITY"
    product.published_at = product.published_at or timezone.now()
    original, _public = _assets(organization, product, spec)
    label = _evidence(
        organization,
        product,
        EvidenceType.IMAGE_OCR,
        f"Warehouse label photo: {spec['name']} model {spec['model']}.",
        original,
        created_by="USER",
    )
    declaration = _evidence(
        organization,
        product,
        EvidenceType.USER_DECLARATION,
        (
            f"Sales desk confirmed MOQ {spec['moq']} square meters, "
            f"lead time {spec['lead_time_days']} days, currency USD, FOB Shenzhen. "
            "No unit price was confirmed."
        ),
        None,
        created_by="USER",
    )
    product.name = _fact(spec["name"], str(label.id))
    product.model_number = _fact(spec["model"], str(label.id))
    product.description = _fact(spec["description"], str(label.id))
    product.selling_points = spec["selling_points"]
    meta = {
        key: _commercial_meta(str(declaration.id))
        for key in ("currency", "moq", "lead_time_days", "trade_terms", "selling_points")
    }
    product.commercial_terms = {
        "currency": "USD",
        "moq": spec["moq"],
        "lead_time_days": spec["lead_time_days"],
        "trade_terms": "FOB Shenzhen",
        "_confirmed_fields": [
            "currency",
            "moq",
            "lead_time_days",
            "trade_terms",
            "selling_points",
        ],
        "_fact_metadata": meta,
    }
    product.certifications = []
    product.save()
    ProductLocalization.objects.update_or_create(
        organization=organization,
        product=product,
        language="en",
        defaults={
            "name": spec["name"],
            "description": spec["description"],
            "selling_points": spec["selling_points"],
            "status": ProductLocalizationStatus.PUBLISHED,
            "published_at": timezone.now(),
        },
    )
    _attributes(organization, product, category, spec, original)
    _variant_and_snapshot(organization, product, connection, spec)
    return product


def _attributes(organization, product, category, spec, original):
    order = 0
    for item in spec["verified"]:
        order += 10
        evidence = _evidence(
            organization,
            product,
            EvidenceType.IMAGE_OBSERVATION,
            item["reading"],
            original,
            created_by="USER",
        )
        definition = _definition(organization, item)
        _binding(organization, category, definition, required=True, order=order)
        ProductAttribute.objects.update_or_create(
            organization=organization,
            product=product,
            key=item["key"],
            defaults={
                "attribute_definition": definition,
                "display_name": item["name"],
                "value": item["value"],
                "unit": item["unit"],
                "source_type": SourceType.OBSERVED,
                "evidence_ids": [str(evidence.id)],
                "confidence": Decimal(item["confidence"]),
                "confirmation_status": ConfirmationStatus.CONFIRMED,
                "visibility": "PUBLIC",
                "value_status": AttributeValueStatus.PRESENT,
            },
        )
    for item in spec["missing"]:
        order += 10
        definition = _definition(organization, item)
        _binding(organization, category, definition, required=True, order=order)
        ProductAttribute.objects.update_or_create(
            organization=organization,
            product=product,
            key=item["key"],
            defaults={
                "attribute_definition": definition,
                "display_name": item["name"],
                "value": None,
                "unit": item["unit"],
                "source_type": SourceType.DECLARED,
                "evidence_ids": [],
                "confidence": Decimal("0"),
                "confirmation_status": ConfirmationStatus.UNKNOWN,
                "visibility": "PUBLIC",
                "value_status": AttributeValueStatus.MISSING,
            },
        )
    for item in spec["withheld"]:
        order += 10
        definition = _definition(organization, item)
        _binding(organization, category, definition, required=False, order=order)
        ProductAttribute.objects.update_or_create(
            organization=organization,
            product=product,
            key=item["key"],
            defaults={
                "attribute_definition": definition,
                "display_name": item["name"],
                "value": item["value"],
                "unit": item["unit"],
                "source_type": SourceType.INFERRED,
                "evidence_ids": [],
                "confidence": Decimal(item["confidence"]),
                "confirmation_status": ConfirmationStatus.UNCONFIRMED,
                "visibility": "PUBLIC",
                "value_status": AttributeValueStatus.PRESENT,
            },
        )


def _definition(organization, item) -> AttributeDefinition:
    definition, _ = AttributeDefinition.objects.update_or_create(
        organization=organization,
        key=item["key"],
        scope=AttributeScope.PRODUCT,
        defaults={
            "display_name": item["name"],
            "data_type": "TEXT",
            "canonical_unit": item.get("unit") or "",
            "aliases": item.get("aliases") or [],
        },
    )
    return definition


def _binding(organization, category, definition, *, required: bool, order: int) -> None:
    CategoryAttribute.objects.update_or_create(
        organization=organization,
        category=category,
        attribute_definition=definition,
        defaults={
            "required": required,
            "filterable": True,
            "display_order": order,
            "origin": "USER",
            "confidence": Decimal("1"),
            "status": CategoryAttributeStatus.ACTIVE,
        },
    )


def _variant_and_snapshot(organization, product, connection, spec):
    variant, _ = ProductVariant.objects.update_or_create(
        organization=organization,
        sku=spec["sku"],
        defaults={
            "product": product,
            "option_values": {"roll_width_in": spec["roll_width_in"]},
            "moq": spec["moq"],
            "price_policy": "HIDDEN",
            "price": None,
            "currency": "",
            "lead_time_days": spec["lead_time_days"],
            "status": "ACTIVE",
        },
    )
    mapping, _ = ExternalSkuMapping.objects.update_or_create(
        organization=organization,
        connection=connection,
        variant=variant,
        defaults={
            "external_sku_id": spec["sku"],
            "external_product_id": spec["model"],
            "sync_status": MappingSyncStatus.SYNCED,
        },
    )
    now = timezone.now()
    inventory = spec["inventory"]
    InventorySnapshot.objects.update_or_create(
        organization=organization,
        connection=connection,
        external_sku_id=spec["sku"],
        warehouse_id="FSN-01",
        location_id="A-12",
        defaults={
            "sku_mapping": mapping,
            "variant": variant,
            "warehouse_name": "Foshan Bonded Warehouse",
            "location_name": "Aisle A",
            "on_hand_quantity": Decimal(inventory["on_hand"]),
            "available_quantity": Decimal(inventory["available"]),
            "reserved_quantity": Decimal(inventory["reserved"]),
            "inventory_status": inventory["status"],
            "source_updated_at": now,
            "synced_at": now,
            "raw_payload": {"authority": "external", "demo_fixture": True},
        },
    )


def _assets(organization, product, spec) -> tuple[Asset, Asset]:
    original_key = f"lumenfilm/{spec['model']}/original.png"
    public_key = f"lumenfilm/{spec['model']}/white-background.png"
    _write_png(original_key, spec["model"], "Warehouse original", spec["color"])
    _write_png(public_key, spec["model"], "Catalog photo", spec["color"])
    original, _ = Asset.objects.update_or_create(
        organization=organization,
        storage_key=original_key,
        defaults={
            "product": product,
            "type": AssetType.ORIGINAL_IMAGE,
            "source_asset_ids": [],
            "generated": False,
            "quality_level": "STANDARD",
            "qa_status": "PASSED",
            "width": 960,
            "height": 960,
            "mime_type": "image/png",
            "public_visibility": "PRIVATE",
            "review_metadata": {"ai_generated": False, "role": "immutable_original"},
        },
    )
    public, _ = Asset.objects.update_or_create(
        organization=organization,
        storage_key=public_key,
        defaults={
            "product": product,
            "type": AssetType.WHITE_BACKGROUND,
            "source_asset_ids": [str(original.id)],
            "generated": False,
            "quality_level": "STANDARD",
            "qa_status": "PASSED",
            "width": 960,
            "height": 960,
            "mime_type": "image/png",
            "public_visibility": "PUBLIC",
            "review_metadata": {"ai_generated": False, "role": "buyer_catalog_photo"},
        },
    )
    return original, public


def _write_png(storage_key: str, title: str, subtitle: str, color: tuple[int, int, int]) -> None:
    path = resolve_private_path(storage_key)
    if path.is_file():
        return
    image = Image.new("RGB", (960, 960), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((48, 48, 912, 912), outline=(255, 255, 255), width=6)
    draw.text((80, 430), title, fill=(255, 255, 255))
    draw.text((80, 490), subtitle, fill=(232, 244, 242))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    _save_private(storage_key, buffer, "image/png")


def _evidence(
    organization, product, evidence_type, raw_text, asset, *, created_by: str
) -> Evidence:
    evidence, _ = Evidence.objects.get_or_create(
        organization=organization,
        product=product,
        type=evidence_type,
        raw_text=raw_text,
        defaults={
            "source_asset_id": asset.id if asset else None,
            "created_by": created_by,
        },
    )
    return evidence


def _showroom(organization: Organization, products: list[Product]) -> SharePage:
    page, _ = SharePage.objects.update_or_create(
        public_slug=ORG_SLUG,
        defaults={
            "organization": organization,
            "name": "LumenFilm verified catalog",
            "type": SharePageType.PUBLIC_CATALOG,
            "status": SharePageStatus.PUBLISHED,
            "language": "en",
            "currency": "USD",
            "seo_index": True,
            "published_at": timezone.now(),
            "configuration": {
                "mcp_surface": True,
                "eyebrow": "Verified product facts",
                "hero_title": "Window film specs with evidence attached",
                "hero_description": (
                    "Measurements on this page come from warehouse photos and "
                    "instrument readings. Missing specs are left blank."
                ),
                "cta_label": "Request a quotation",
                "response_promise": "Sales replies with confirmed facts only.",
                "response_hours": 24,
                "visible_commercial_fields": [
                    "currency",
                    "moq",
                    "lead_time_days",
                    "trade_terms",
                    "selling_points",
                    "certifications",
                    "inventory",
                    "variant_options",
                ],
                "downloads_allowed": True,
                "ai_labels_visible": True,
            },
        },
    )
    for position, product in enumerate(products):
        SharePageProduct.objects.update_or_create(
            organization=organization,
            page=page,
            product=product,
            defaults={"position": position, "is_visible": True},
        )
    return page
