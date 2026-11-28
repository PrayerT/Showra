import json

import pytest
from django.core.management import call_command

from domains.accounts.models import Organization
from domains.assets.models import Asset, AssetType
from domains.capture.models import WarehouseCaptureRequest
from domains.integrations.models import InventorySnapshot
from domains.mcp_surface.services import get_inventory_snapshot, get_product_fact
from domains.pages.models import SharePage, SharePageStatus
from domains.products.models import Evidence, Product, ProductStatus


@pytest.mark.django_db
def test_accelerator_demo_seed_is_english_evidence_backed_and_idempotent(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"

    call_command("seed_accelerator_demo", password="test-password")
    call_command("seed_accelerator_demo", password="test-password")

    organization = Organization.objects.get(slug="lumenfilm")
    products = Product.objects.filter(organization=organization)
    assert organization.default_language == "en"
    assert organization.default_currency == "USD"
    assert products.count() == 3
    assert set(products.values_list("status", flat=True)) == {ProductStatus.ACTIVE}
    assert all("_demo_data" not in product.commercial_terms for product in products)
    assert Evidence.objects.filter(organization=organization).count() == 3 * 5
    assert (
        Asset.objects.filter(
            organization=organization,
            type=AssetType.ORIGINAL_IMAGE,
            public_visibility="PRIVATE",
            generated=False,
        ).count()
        == 3
    )
    assert (
        Asset.objects.filter(
            organization=organization,
            type=AssetType.WHITE_BACKGROUND,
            public_visibility="PUBLIC",
        ).count()
        == 3
    )

    fact = get_product_fact(organization, model_number="LF-ARC-70")
    encoded = json.dumps(fact)
    quotable = {item["key"]: item for item in fact["buyer_quotable_facts"]}
    missing = {item["key"]: item for item in fact["missing_facts"]}
    withheld = {item["key"]: item for item in fact["withheld_facts"]}
    assert quotable["visible_light_transmission"]["value"] == "70"
    assert quotable["visible_light_transmission"]["evidence_ids"]
    assert missing["solar_heat_gain_coefficient"]["value"] is None
    assert withheld["fire_rating"]["value"] is None
    assert "B1" not in encoded
    assert fact["name"]["value"] == "Architectural Solar-Control Window Film"
    price = next(item for item in fact["commercial"]["withheld"] if item["key"] == "price")
    assert price["value"] is None
    moq = next(item for item in fact["commercial"]["quotable"] if item["key"] == "moq")
    assert moq["value"] == 100
    assert moq["source_type"] == "declared"

    inventory = get_inventory_snapshot(organization, sku="LF-ARC-70-60")
    assert inventory["snapshots"][0]["source"] == "Foshan WMS"
    assert inventory["snapshots"][0]["available_quantity"] == "420"
    assert inventory["snapshots"][0]["warehouse_name"] == "Foshan Bonded Warehouse"
    assert InventorySnapshot.objects.filter(organization=organization).count() == 3

    page = SharePage.objects.get(public_slug="lumenfilm")
    assert page.language == "en"
    assert page.status == SharePageStatus.PUBLISHED
    assert page.page_products.count() == 3
    assert WarehouseCaptureRequest.objects.filter(organization=organization).count() == 0

    auto = get_product_fact(organization, model_number="LF-AUTO-IR15")
    auto_withheld = {item["key"]: item for item in auto["withheld_facts"]}
    auto_missing = {item["key"]: item for item in auto["missing_facts"]}
    assert auto_withheld["warranty_years"]["value"] is None
    assert "10" not in json.dumps(auto_withheld["warranty_years"])
    assert auto_missing["windshield_compliance"]["value"] is None
