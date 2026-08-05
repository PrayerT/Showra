import csv
import io
import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.integrations.models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationSyncRun,
    InventorySnapshot,
)
from domains.pages.models import SharePage, SharePageProduct, SharePageStatus, SharePageType
from domains.products.models import (
    Product,
    ProductAttribute,
    ProductStatus,
    ProductVariant,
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


@pytest.fixture
def integration_context(db):
    user = User.objects.create_user(username="inventory-owner")
    organization = Organization.objects.create(name="Inventory Factory", slug="inventory-factory")
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OWNER,
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("仓库鼠标"),
        model_number=fact("M-100"),
        description=fact("测试产品"),
        published_at=timezone.now(),
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="M-100-BLACK",
        option_values={"color": "黑色"},
    )
    client = APIClient()
    client.force_authenticate(user)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return client, user, organization, product, variant, headers


def create_connection(client, headers, name="主仓 WMS"):
    response = client.post(
        reverse("integration-list"),
        {
            "name": name,
            "provider_key": "csv",
            "kind": "WMS",
            "direction": "BIDIRECTIONAL",
            "status": "ACTIVE",
            "capabilities": ["PRODUCT_EXPORT", "INVENTORY_IMPORT"],
            "config": {},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"connection-{name}",
        **headers,
    )
    assert response.status_code == 201
    return response.data


def inventory_file(rows):
    columns = (
        "external_sku_id,sku,warehouse_id,warehouse_name,location_id,location_name,"
        "on_hand_quantity,available_quantity,reserved_quantity,inventory_status,"
        "source_updated_at\n"
    )
    return SimpleUploadedFile(
        "inventory.csv",
        (columns + "\n".join(rows)).encode(),
        content_type="text/csv",
    )


def product_file(rows):
    columns = [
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
    ]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return SimpleUploadedFile(
        "products.csv",
        output.getvalue().encode(),
        content_type="text/csv",
    )


@pytest.mark.django_db
def test_inventory_csv_creates_mapping_and_never_overwrites_newer_snapshot(
    integration_context,
):
    client, _, organization, _, variant, headers = integration_context
    connection = create_connection(client, headers)
    current_time = timezone.now()
    first = client.post(
        reverse("integration-inventory-import", args=[connection["id"]]),
        {
            "file": inventory_file(
                [
                    f"EXT-M-100,M-100-BLACK,WH-1,主仓,A-01,A区,12,9,3,IN_STOCK,{current_time.isoformat()}"
                ]
            )
        },
        format="multipart",
        **headers,
    )
    assert first.status_code == 200
    assert first.data["imported"] == 1
    assert first.data["mappings_created"] == 1
    mapping = ExternalSkuMapping.objects.get(
        organization=organization, connection_id=connection["id"]
    )
    assert mapping.variant == variant
    assert mapping.external_sku_id == "EXT-M-100"
    snapshot = InventorySnapshot.objects.get(sku_mapping=mapping)
    assert snapshot.available_quantity == 9

    older_time = current_time - timedelta(hours=2)
    older = client.post(
        reverse("integration-inventory-import", args=[connection["id"]]),
        {
            "file": inventory_file(
                [
                    f"EXT-M-100,M-100-BLACK,WH-1,主仓,A-01,A区,99,99,0,IN_STOCK,{older_time.isoformat()}"
                ]
            )
        },
        format="multipart",
        **headers,
    )
    assert older.status_code == 200
    assert older.data["imported"] == 0
    assert older.data["skipped_older"] == 1
    snapshot.refresh_from_db()
    assert snapshot.available_quantity == 9
    assert snapshot.source_updated_at == current_time


@pytest.mark.django_db
def test_invalid_inventory_file_is_atomic_and_returns_row_error(integration_context):
    client, _, organization, _, _, headers = integration_context
    connection = create_connection(client, headers)
    source_time = timezone.now().isoformat()
    response = client.post(
        reverse("integration-inventory-import", args=[connection["id"]]),
        {
            "file": inventory_file(
                [
                    f"EXT-VALID,M-100-BLACK,WH-1,主仓,A-01,A区,12,9,3,IN_STOCK,{source_time}",
                    f"EXT-VALID,M-100-BLACK,WH-1,主仓,A-02,A区,5,8,0,IN_STOCK,{source_time}",
                ]
            )
        },
        format="multipart",
        **headers,
    )
    assert response.status_code == 400
    assert int(response.data["details"]["rows"][0]["row"]) == 3
    assert "不能大于" in response.data["details"]["rows"][0]["message"]
    assert not InventorySnapshot.objects.filter(organization=organization).exists()
    assert not ExternalSkuMapping.objects.filter(organization=organization).exists()


@pytest.mark.django_db
def test_connections_are_tenant_isolated_and_product_csv_contains_sku(integration_context):
    client, user, organization, _, variant, headers = integration_context
    create_connection(client, headers)
    other = Organization.objects.create(name="Other Factory", slug="other-inventory-factory")
    OrganizationMember.objects.create(
        organization=other,
        user=user,
        role=OrganizationRole.OWNER,
    )
    ExternalSystemConnection.objects.create(
        organization=other,
        name="Other WMS",
        provider_key="csv",
        kind="WMS",
        status="ACTIVE",
    )
    own_list = client.get(reverse("integration-list"), **headers)
    assert own_list.status_code == 200
    assert [item["name"] for item in own_list.data] == ["主仓 WMS"]

    exported = client.get(reverse("product-csv-export"), **headers)
    assert exported.status_code == 200
    body = exported.content.decode("utf-8-sig")
    assert variant.sku in body
    assert "仓库鼠标" in body
    assert "Other WMS" not in body


@pytest.mark.django_db
def test_public_inventory_obeys_mode_scope_and_stale_policy(integration_context):
    client, _, organization, product, _, headers = integration_context
    connection = create_connection(client, headers)
    now = timezone.now()
    imported = client.post(
        reverse("integration-inventory-import", args=[connection["id"]]),
        {
            "file": inventory_file(
                [f"EXT-M-100,M-100-BLACK,WH-1,主仓,A-01,A区,12,9,3,IN_STOCK,{now.isoformat()}"]
            )
        },
        format="multipart",
        **headers,
    )
    assert imported.status_code == 200
    page = SharePage.objects.create(
        organization=organization,
        name="库存测试图册",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="inventory-policy-catalog",
        published_at=now,
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
    )

    saved = client.patch(
        reverse("inventory-display-policy"),
        {
            "mode": "EXACT_AVAILABLE",
            "targeted_only": False,
            "stale_after_minutes": 60,
            "hide_when_stale": True,
        },
        format="json",
        **headers,
    )
    assert saved.status_code == 200
    public = APIClient()
    catalog = public.get(reverse("public-catalog", args=[page.public_slug]))
    inventory = catalog.data["products"][0]["inventory"]
    assert inventory["available_quantity"] == "9.0000"
    assert inventory["source"] == "主仓 WMS"
    assert inventory["is_snapshot"] is True

    client.patch(
        reverse("inventory-display-policy"),
        {"targeted_only": True},
        format="json",
        **headers,
    )
    hidden_public = public.get(reverse("public-catalog", args=[page.public_slug]))
    assert hidden_public.data["products"][0]["inventory"] is None

    client.patch(
        reverse("inventory-display-policy"),
        {"targeted_only": False},
        format="json",
        **headers,
    )
    InventorySnapshot.objects.filter(organization=organization).update(
        source_updated_at=now - timedelta(hours=2)
    )
    stale = public.get(reverse("public-catalog", args=[page.public_slug]))
    assert stale.data["products"][0]["inventory"] is None


@pytest.mark.django_db(transaction=True)
def test_product_csv_dry_run_then_import_creates_spu_skus_attributes_and_mappings(
    integration_context,
):
    client, _, organization, _, _, headers = integration_context
    connection = create_connection(client, headers)
    shared = {
        "external_product_id": "ERP-P-200",
        "product_name": "工业键盘",
        "model_number": "KB-200",
        "description": "仓库导入商品",
        "category_key": "keyboard",
        "category": "键盘",
        "product_attributes_json": json.dumps(
            {"material": {"value": "ABS", "display_name": "材质"}},
            ensure_ascii=False,
        ),
        "moq": "10",
        "price": "18.5",
        "currency": "CNY",
        "lead_time_days": "3",
    }
    rows = [
        {
            **shared,
            "external_sku_id": "ERP-KB-200-B",
            "sku": "KB-200-BLACK",
            "variant_attributes_json": json.dumps(
                {"color": {"value": "黑色", "display_name": "颜色"}},
                ensure_ascii=False,
            ),
        },
        {
            **shared,
            "external_sku_id": "ERP-KB-200-W",
            "sku": "KB-200-WHITE",
            "variant_attributes_json": json.dumps(
                {"color": {"value": "白色", "display_name": "颜色"}},
                ensure_ascii=False,
            ),
        },
    ]
    preview = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {
            "file": product_file(rows),
            "conflict_policy": "FILL_MISSING",
            "dry_run": "true",
        },
        format="multipart",
        **headers,
    )
    assert preview.status_code == 200
    assert preview.data["new_products"] == 1
    assert preview.data["new_variants"] == 2
    assert not Product.objects.filter(
        organization=organization, model_number__value="KB-200"
    ).exists()

    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        imported = client.post(
            reverse("integration-product-import", args=[connection["id"]]),
            {
                "file": product_file(rows),
                "conflict_policy": "FILL_MISSING",
                "dry_run": "false",
            },
            format="multipart",
            **headers,
        )
    assert imported.status_code == 200
    assert imported.data["products_created"] == 1
    assert imported.data["variants_created"] == 2
    assert imported.data["mappings_created"] == 2
    product = Product.objects.get(organization=organization, model_number__value="KB-200")
    assert product.status == ProductStatus.NEEDS_REVIEW
    assert product.name["source_type"] == "imported"
    assert product.variants.count() == 2
    assert ProductAttribute.objects.get(product=product, key="material").value == "ABS"
    assert set(
        VariantAttributeValue.objects.filter(variant__product=product).values_list(
            "value", flat=True
        )
    ) == {"黑色", "白色"}
    assert (
        ExternalSkuMapping.objects.filter(
            organization=organization, connection_id=connection["id"]
        ).count()
        == 2
    )
    run = IntegrationSyncRun.objects.get(id=imported.data["run_id"])
    assert run.status == "SUCCEEDED"
    assert run.total_rows == 2
    assert run.processed_rows == 2


@pytest.mark.django_db(transaction=True)
def test_product_csv_errors_are_structured_downloadable_and_never_partially_write(
    integration_context,
):
    client, _, organization, _, _, headers = integration_context
    connection = create_connection(client, headers)
    valid_row = {
        "external_product_id": "ERP-VALID",
        "external_sku_id": "ERP-VALID-A",
        "sku": "VALID-A",
        "product_name": "Valid but must not import",
        "model_number": "VALID-1",
        "price": "10.5",
        "currency": "USD",
    }
    invalid_row = {
        "external_product_id": "ERP-BAD",
        "external_sku_id": "ERP-BAD-A",
        "sku": "BAD-A",
        "product_name": "Bad row",
        "model_number": "BAD-1",
        "price": "not-a-number",
        "currency": "USD",
    }
    before = {
        "products": Product.objects.filter(organization=organization).count(),
        "variants": ProductVariant.objects.filter(organization=organization).count(),
        "mappings": ExternalSkuMapping.objects.filter(organization=organization).count(),
    }

    preview = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {
            "file": product_file([valid_row, invalid_row]),
            "dry_run": "true",
        },
        format="multipart",
        **headers,
    )
    assert preview.status_code == 400
    assert preview.data["dry_run"] is True
    error = preview.data["errors"][0]
    assert set(error) == {"row", "field", "message", "original_row"}
    assert error["row"] == 3
    assert error["field"] == "price"
    assert error["original_row"]["price"] == "not-a-number"
    assert Product.objects.filter(organization=organization).count() == before["products"]

    csv_response = client.post(
        reverse("integration-product-import", args=[connection["id"]]) + "?error_format=csv",
        {
            "file": product_file([valid_row, invalid_row]),
            "dry_run": "true",
        },
        format="multipart",
        **headers,
    )
    assert csv_response.status_code == 400
    assert csv_response["Content-Type"].startswith("text/csv")
    assert csv_response["X-Import-Error-Count"] == "1"
    csv_text = csv_response.content.decode("utf-8-sig")
    assert "row,field,message,original_row" in csv_text
    assert "not-a-number" in csv_text

    failed_import = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {
            "file": product_file([valid_row, invalid_row]),
            "dry_run": "false",
        },
        format="multipart",
        **headers,
    )
    assert failed_import.status_code == 400
    assert failed_import.data["dry_run"] is False
    assert failed_import.data["errors"][0]["field"] == "price"
    assert Product.objects.filter(organization=organization).count() == before["products"]
    assert ProductVariant.objects.filter(organization=organization).count() == before["variants"]
    assert (
        ExternalSkuMapping.objects.filter(organization=organization).count()
        == before["mappings"]
    )


@pytest.mark.django_db(transaction=True)
def test_product_reimport_never_overwrites_confirmed_or_user_modified_values(
    integration_context,
):
    client, _, organization, product, variant, headers = integration_context
    connection = create_connection(client, headers)
    row = {
        "product_id": str(product.id),
        "external_product_id": "ERP-M-100",
        "external_sku_id": "ERP-M-100-BLACK",
        "sku": variant.sku,
        "product_name": "外部名称不应覆盖",
        "model_number": "M-100",
        "category_key": "mouse",
        "category": "鼠标",
        "product_attributes_json": json.dumps(
            {"material": {"value": "ABS", "display_name": "材质"}},
            ensure_ascii=False,
        ),
        "variant_attributes_json": json.dumps(
            {"color": {"value": "黑色", "display_name": "颜色"}},
            ensure_ascii=False,
        ),
        "price": "10",
        "currency": "CNY",
    }
    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        first = client.post(
            reverse("integration-product-import", args=[connection["id"]]),
            {"file": product_file([row]), "conflict_policy": "FILL_MISSING"},
            format="multipart",
            **headers,
        )
    assert first.status_code == 200
    product.refresh_from_db()
    variant.refresh_from_db()
    assert product.name["value"] == "仓库鼠标"
    assert variant.price == 10

    row["price"] = "20"
    row["product_name"] = "再次尝试覆盖"
    row["product_attributes_json"] = json.dumps(
        {"material": {"value": "PC", "display_name": "材质"}},
        ensure_ascii=False,
    )
    second = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {"file": product_file([row]), "conflict_policy": "OVERWRITE_IMPORTED"},
        format="multipart",
        **headers,
    )
    assert second.status_code == 200
    product.refresh_from_db()
    variant.refresh_from_db()
    assert product.name["value"] == "仓库鼠标"
    assert variant.price == 20
    assert ProductAttribute.objects.get(product=product, key="material").value == "PC"

    variant.price = 99
    variant.save(update_fields=["price", "updated_at"])
    row["price"] = "30"
    third = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {"file": product_file([row]), "conflict_policy": "OVERWRITE_IMPORTED"},
        format="multipart",
        **headers,
    )
    assert third.status_code == 200
    product.refresh_from_db()
    variant.refresh_from_db()
    assert product.name["value"] == "仓库鼠标"
    assert variant.price == 99
    assert ProductAttribute.objects.get(product=product, key="material").value == "PC"


@pytest.mark.django_db
def test_failed_product_import_is_recorded_without_partial_business_writes(
    integration_context,
):
    client, _, organization, _, _, headers = integration_context
    connection = create_connection(client, headers)
    response = client.post(
        reverse("integration-product-import", args=[connection["id"]]),
        {
            "file": product_file(
                [
                    {
                        "external_product_id": "ERP-BAD",
                        "external_sku_id": "ERP-BAD-SKU",
                        "sku": "BAD-SKU",
                        "product_name": "错误商品",
                        "price": "不是数字",
                    }
                ]
            ),
            "conflict_policy": "FILL_MISSING",
        },
        format="multipart",
        **headers,
    )
    assert response.status_code == 400
    assert not ProductVariant.objects.filter(organization=organization, sku="BAD-SKU").exists()
    run = IntegrationSyncRun.objects.get(
        organization=organization,
        connection_id=connection["id"],
        type="PRODUCT_IMPORT",
    )
    assert run.status == "FAILED"
    assert run.error_summary["rows"][0]["row"] == "2"

    runs = client.get(
        reverse("integration-sync-run-list", args=[connection["id"]]),
        **headers,
    )
    assert runs.status_code == 200
    assert runs.data[0]["status"] == "FAILED"
