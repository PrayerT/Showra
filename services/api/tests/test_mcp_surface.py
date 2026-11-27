import json
from decimal import Decimal

import pytest
from django.utils import timezone

from domains.accounts.models import Organization
from domains.assets.models import Asset, AssetType
from domains.capture.models import CaptureSession, WarehouseCaptureRequest
from domains.integrations.models import (
    ConnectionStatus,
    ExternalSystemConnection,
    ExternalSystemKind,
    InventorySnapshot,
    InventoryStatus,
)
from domains.mcp_surface.protocol import handle_message
from domains.mcp_surface.services import (
    McpSurfaceError,
    answer_buyer_spec,
    get_buyer_showroom_url,
    get_inventory_snapshot,
    get_product_fact,
    request_warehouse_capture,
)
from domains.products.models import (
    AttributeDefinition,
    AttributeScope,
    AttributeValueStatus,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductStatus,
    ProductVariant,
    SourceType,
)


def confirmed_fact(value, evidence_id):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [evidence_id],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


@pytest.fixture
def catalog(db):
    organization = Organization.objects.create(
        name="North Glass",
        slug="north-glass",
        default_language="en",
        default_currency="USD",
        brand_name="NORTH GLASS",
    )
    other = Organization.objects.create(name="Other Mill", slug="other-mill")
    product = Product.objects.create(
        organization=organization,
        capture_profile="QUALITY",
        status=ProductStatus.ACTIVE,
        name={"value": "Draft name", "confirmation_status": "unconfirmed"},
        model_number={"value": "NG-1", "confirmation_status": "unconfirmed"},
        description={"value": "Draft description", "confirmation_status": "unconfirmed"},
        commercial_terms={"currency": "USD", "moq": 10},
        published_at=timezone.now(),
    )
    hidden = Product.objects.create(
        organization=other,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed_fact("Hidden product", "not-evidence"),
        model_number={"value": "NG-1", "confirmation_status": "confirmed"},
    )
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        mime_type="image/png",
        storage_key="north-glass/original.png",
        public_visibility="PRIVATE",
        qa_status="PASSED",
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.IMAGE_OBSERVATION,
        source_asset_id=asset.id,
        raw_text="Meter photo: VLT 72%.",
        created_by="USER",
    )
    product.name = confirmed_fact("Clear architectural film", str(evidence.id))
    product.model_number = confirmed_fact("NG-1", str(evidence.id))
    product.description = confirmed_fact("Warehouse-measured film.", str(evidence.id))
    product.save(update_fields=["name", "model_number", "description", "updated_at"])
    vlt = AttributeDefinition.objects.create(
        organization=organization,
        key="visible_light_transmission",
        scope=AttributeScope.PRODUCT,
        display_name="Visible light transmission",
        aliases=["VLT", "visible light transmittance"],
    )
    shgc = AttributeDefinition.objects.create(
        organization=organization,
        key="solar_heat_gain_coefficient",
        scope=AttributeScope.PRODUCT,
        display_name="Solar heat gain coefficient",
        aliases=["SHGC"],
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        attribute_definition=vlt,
        key="visible_light_transmission",
        display_name="Visible light transmission",
        value="72",
        unit="%",
        source_type=SourceType.OBSERVED,
        evidence_ids=[str(evidence.id)],
        confidence=Decimal("0.9800"),
        confirmation_status=ConfirmationStatus.CONFIRMED,
        visibility="PUBLIC",
        value_status=AttributeValueStatus.PRESENT,
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        attribute_definition=shgc,
        key="solar_heat_gain_coefficient",
        display_name="Solar heat gain coefficient",
        value=None,
        unit="",
        source_type=SourceType.DECLARED,
        evidence_ids=[],
        confidence=Decimal("0"),
        confirmation_status=ConfirmationStatus.UNKNOWN,
        visibility="PUBLIC",
        value_status=AttributeValueStatus.MISSING,
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="fire_rating",
        display_name="Fire rating",
        value="B1",
        unit="",
        source_type=SourceType.INFERRED,
        evidence_ids=[],
        confidence=Decimal("0.4000"),
        confirmation_status=ConfirmationStatus.UNCONFIRMED,
        visibility="PUBLIC",
        value_status=AttributeValueStatus.PRESENT,
    )
    private_evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text="Internal adhesive note.",
        created_by="USER",
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="internal_note",
        display_name="Internal note",
        value="warehouse-only",
        unit="",
        source_type=SourceType.CONFIRMED,
        evidence_ids=[str(private_evidence.id)],
        confidence=Decimal("1"),
        confirmation_status=ConfirmationStatus.CONFIRMED,
        visibility="PRIVATE",
        value_status=AttributeValueStatus.PRESENT,
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="NG-1-60",
        option_values={"roll_width_in": "60"},
        status="ACTIVE",
    )
    connection = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Mill WMS",
        kind=ExternalSystemKind.WMS,
        status=ConnectionStatus.ACTIVE,
    )
    InventorySnapshot.objects.create(
        organization=organization,
        connection=connection,
        variant=variant,
        external_sku_id="NG-1-60",
        warehouse_id="W1",
        warehouse_name="Main warehouse",
        location_id="",
        on_hand_quantity=Decimal("10"),
        available_quantity=Decimal("8"),
        reserved_quantity=Decimal("2"),
        inventory_status=InventoryStatus.IN_STOCK,
        source_updated_at=timezone.now(),
    )
    return {
        "organization": organization,
        "other": other,
        "product": product,
        "hidden": hidden,
        "evidence": evidence,
    }


@pytest.mark.django_db
def test_product_fact_quotes_evidence_and_hides_guesses(catalog):
    fact = get_product_fact(catalog["organization"], model_number="NG-1")
    encoded = json.dumps(fact)
    quotable = {item["key"]: item for item in fact["buyer_quotable_facts"]}
    withheld = {item["key"]: item for item in fact["withheld_facts"]}
    missing = {item["key"]: item for item in fact["missing_facts"]}

    assert quotable["visible_light_transmission"]["value"] == "72"
    assert quotable["visible_light_transmission"]["source_type"] == "observed"
    assert quotable["visible_light_transmission"]["confidence"] == "0.9800"
    assert quotable["visible_light_transmission"]["confirmation_status"] == "confirmed"
    assert quotable["visible_light_transmission"]["evidence_ids"] == [str(catalog["evidence"].id)]
    assert fact["evidence"][0]["immutable_original"] is True
    assert missing["solar_heat_gain_coefficient"]["value"] is None
    assert withheld["fire_rating"]["value"] is None
    assert withheld["fire_rating"]["gap_reason"] == "INFERRED_ONLY"
    assert withheld["fire_rating"]["value_recorded"] is True
    assert withheld["internal_note"]["gap_reason"] == "NOT_BUYER_VISIBLE"
    assert "B1" not in encoded
    assert "warehouse-only" not in encoded
    assert fact["commercial"]["withheld"]
    assert all(item["value"] is None for item in fact["commercial"]["withheld"])


@pytest.mark.django_db
def test_missing_spec_creates_one_capture_request_and_replays(catalog):
    organization = catalog["organization"]
    product = catalog["product"]
    first = answer_buyer_spec(
        organization,
        product_id=str(product.id),
        requested_specs=["SHGC", "VLT"],
        buyer_question="Need SHGC and VLT for a facade bid.",
        idempotency_key="inquiry-1",
    )
    answers = {item["requested_spec"]: item for item in first["answers"]}
    assert answers["VLT"]["answer_policy"] == "QUOTE_VERIFIED"
    assert answers["VLT"]["value"] == "72"
    assert answers["VLT"]["capture_request"] is None
    assert answers["SHGC"]["answer_policy"] == "REFUSE_AND_REQUEST_CAPTURE"
    assert answers["SHGC"]["value"] is None
    assert answers["SHGC"]["capture_request"]["value"] is None

    assert WarehouseCaptureRequest.objects.filter(organization=organization).count() == 1
    sessions = CaptureSession.objects.filter(organization=organization, status="NEEDS_INPUT")
    assert sessions.count() == 1

    second = answer_buyer_spec(
        organization,
        product_id=str(product.id),
        requested_specs=["SHGC", "VLT"],
        buyer_question="Need SHGC and VLT for a facade bid.",
        idempotency_key="inquiry-1",
    )
    assert second["answers"][0]["capture_request"]["replayed"] is True
    assert WarehouseCaptureRequest.objects.filter(organization=organization).count() == 1

    third = request_warehouse_capture(
        organization,
        product_id=str(product.id),
        requested_spec="solar heat gain coefficient",
        idempotency_key="inquiry-2",
    )
    assert third["capture_request"]["deduped"] is True
    assert WarehouseCaptureRequest.objects.filter(organization=organization).count() == 1


@pytest.mark.django_db
def test_idempotency_key_conflict_and_price_are_not_guessed(catalog):
    organization = catalog["organization"]
    product = catalog["product"]
    request_warehouse_capture(
        organization,
        product_id=str(product.id),
        requested_spec="SHGC",
        buyer_question="first",
        idempotency_key="same-key",
    )
    with pytest.raises(McpSurfaceError) as error:
        request_warehouse_capture(
            organization,
            product_id=str(product.id),
            requested_spec="SHGC",
            buyer_question="different question",
            idempotency_key="same-key",
        )
    assert error.value.code == "IDEMPOTENCY_CONFLICT"

    price = answer_buyer_spec(
        organization,
        product_id=str(product.id),
        requested_specs=["unit price"],
        idempotency_key="price-1",
    )["answers"][0]
    assert price["answer_policy"] == "REFUSE_UNCONFIRMED_COMMERCIAL"
    assert price["value"] is None
    assert price["capture_request"] is None
    assert WarehouseCaptureRequest.objects.filter(attribute_key="price").count() == 0


@pytest.mark.django_db
def test_inventory_snapshot_is_read_only_and_sourced(catalog):
    before = InventorySnapshot.objects.count()
    payload = get_inventory_snapshot(catalog["organization"], sku="NG-1-60")
    assert InventorySnapshot.objects.count() == before
    assert payload["read_only"] is True
    assert payload["is_snapshot"] is True
    assert payload["authoritative_live"] is False
    assert payload["snapshots"][0]["source"] == "Mill WMS"
    assert payload["snapshots"][0]["available_quantity"] == "8"
    assert payload["snapshots"][0]["source_updated_at"]

    empty = Product.objects.create(
        organization=catalog["organization"],
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed_fact("Bare SKU", str(catalog["evidence"].id)),
        model_number=confirmed_fact("NG-BARE", str(catalog["evidence"].id)),
    )
    ProductVariant.objects.create(
        organization=catalog["organization"],
        product=empty,
        sku="NG-BARE",
        option_values={},
    )
    missing = get_inventory_snapshot(catalog["organization"], sku="NG-BARE")
    assert missing["snapshots"] == []
    assert missing["gap_reason"] == "NO_SNAPSHOT"
    assert "8" not in json.dumps(missing["snapshots"])


@pytest.mark.django_db
def test_showroom_link_is_english_and_idempotent(catalog):
    first = get_buyer_showroom_url(
        catalog["organization"],
        product_id=str(catalog["product"].id),
        buyer_label="Northwind Facades",
        idempotency_key="buyer-link",
    )
    second = get_buyer_showroom_url(
        catalog["organization"],
        product_id=str(catalog["product"].id),
        buyer_label="Northwind Facades",
        idempotency_key="buyer-link",
    )
    assert first["language"] == "en"
    assert first["catalog_url"].endswith("?lang=en")
    assert "/p/north-glass-en" in first["catalog_url"]
    assert first["share_url"] == second["share_url"]
    assert second["replayed"] is True
    assert catalog["product"].share_page_entries.filter(is_visible=True).count() == 1


@pytest.mark.django_db
def test_other_organization_products_are_not_visible(catalog):
    with pytest.raises(McpSurfaceError) as error:
        get_product_fact(catalog["organization"], product_id=str(catalog["hidden"].id))
    assert error.value.code == "PRODUCT_NOT_FOUND"
    listed = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_verified_products", "arguments": {"query": "Hidden"}},
        },
        organization=catalog["organization"],
    )
    body = json.loads(listed["result"]["content"][0]["text"])
    assert body["products"] == []


@pytest.mark.django_db
def test_protocol_lists_tools_and_rejects_tenant_override(catalog):
    listed = handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        organization=catalog["organization"],
    )
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert "answer_buyer_spec" in names
    assert "get_inventory_snapshot" in names

    denied = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "get_product_fact",
                "arguments": {
                    "model_number": "NG-1",
                    "organization_slug": catalog["other"].slug,
                },
            },
        },
        organization=catalog["organization"],
    )
    assert denied["result"]["isError"] is True
    assert "TENANT_MISMATCH" in denied["result"]["content"][0]["text"]

    quoted = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "get_product_fact",
                "arguments": {"model_number": "NG-1"},
            },
        },
        organization=catalog["organization"],
    )
    fact = json.loads(quoted["result"]["content"][0]["text"])
    assert fact["buyer_quotable_facts"][0]["value"] == "72"
    assert "B1" not in quoted["result"]["content"][0]["text"]
