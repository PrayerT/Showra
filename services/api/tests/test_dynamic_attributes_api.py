from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.ai.models import GenerationJob
from domains.ai.types import ModelResponse, Usage
from domains.products.models import (
    AttributeDefinition,
    AttributeValueStatus,
    Category,
    CategoryAttribute,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductSchemaState,
    ProductVariant,
    VariantAttributeValue,
)
from domains.products.services import resolve_or_create_definition
from domains.products.tasks import (
    process_attribute_backfill,
    process_category_schema_backfill,
    process_product_classification,
)

User = get_user_model()


@pytest.fixture
def dynamic_tenant(db):
    user = User.objects.create_user(username="dynamic-owner")
    organization = Organization.objects.create(name="Dynamic Factory", slug="dynamic-factory")
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OWNER,
    )
    client = APIClient()
    client.force_authenticate(user)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return user, organization, client, headers


def _fact(value):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "unconfirmed",
    }


class StaticGateway:
    def __init__(self, parsed):
        self.parsed = parsed

    async def invoke(self, request):
        return ModelResponse(
            raw={"output": self.parsed},
            parsed=self.parsed,
            schema_valid=True,
            usage=Usage(),
            latency_ms=0,
            provider="mock",
            model_id=f"mock/{request.logical_task}",
            region="local",
        )


@pytest.mark.django_db(transaction=True)
def test_new_category_attribute_versions_schema_and_backfills_old_product(dynamic_tenant, settings):
    user, organization, client, headers = dynamic_tenant
    settings.SHOWRA_MODEL_PROVIDER = "mock"
    category_response = client.post(
        reverse("category-list"),
        {"display_name": "鼠标", "key": "mouse"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="category-mouse",
        **headers,
    )
    assert category_response.status_code == 201
    category_id = category_response.data["id"]
    product_response = client.post(
        reverse("product-list"),
        {
            "capture_profile": "FAST",
            "category_id": category_id,
            "name": _fact("旧鼠标"),
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="old-mouse",
        **headers,
    )
    assert product_response.status_code == 201
    product = Product.objects.get(id=product_response.data["id"])

    with patch("domains.products.tasks.process_category_schema_backfill.delay") as delay:
        attribute_response = client.post(
            reverse("category-attribute-list", args=[category_id]),
            {
                "definition": {
                    "key": "polling_rate",
                    "display_name": "回报率",
                    "scope": "PRODUCT",
                    "data_type": "NUMBER",
                    "canonical_unit": "Hz",
                }
            },
            format="json",
            **headers,
        )

    assert attribute_response.status_code == 202
    assert attribute_response.data["affected_product_count"] == 1
    category = Category.objects.get(id=category_id)
    assert category.schema_version == 1
    state = ProductSchemaState.objects.get(product=product)
    assert state.status == "QUEUED"
    assert state.target_schema_version == 1
    delay.assert_called_once()

    schema = client.get(
        reverse("product-table-schema"),
        {"category_id": category_id},
        **headers,
    )
    assert schema.status_code == 200
    assert schema.data["schema_version"] == 1
    assert schema.data["dynamic_columns"][0]["display_name"] == "回报率"
    column = schema.data["dynamic_columns"][0]
    saved_columns = client.patch(
        reverse("product-table-schema"),
        {
            "category_id": category_id,
            "columns": [
                {
                    "attribute_definition_id": column["attribute_definition_id"],
                    "visible": False,
                    "position": 20,
                    "width": 240,
                    "frozen": True,
                }
            ],
        },
        format="json",
        **headers,
    )
    assert saved_columns.status_code == 200
    assert saved_columns.data["dynamic_columns"][0]["visible"] is False
    assert saved_columns.data["dynamic_columns"][0]["width"] == 240
    assert saved_columns.data["dynamic_columns"][0]["frozen"] is True

    coordinator = GenerationJob.objects.get(id=attribute_response.data["backfill_job_id"])
    with patch("domains.products.tasks.process_attribute_backfill.delay") as child_delay:
        process_category_schema_backfill(str(coordinator.id))
    child = GenerationJob.objects.get(logical_task="attribute_backfill")
    child_delay.assert_called_once_with(str(child.id))
    process_attribute_backfill(str(child.id))

    value = ProductAttribute.objects.get(product=product, key="polling_rate")
    assert value.value is None
    assert value.value_status == AttributeValueStatus.MISSING
    state.refresh_from_db()
    assert state.status == "CURRENT"
    assert state.applied_schema_version == 1


@pytest.mark.django_db(transaction=True)
def test_new_sku_attribute_becomes_variant_column_and_old_sku_is_adapted(dynamic_tenant, settings):
    user, organization, client, headers = dynamic_tenant
    settings.SHOWRA_MODEL_PROVIDER = "mock"
    category = Category.objects.create(
        organization=organization,
        key="t-shirt",
        display_name="T恤",
    )
    product = Product.objects.create(
        organization=organization,
        category=category,
        capture_profile="FAST",
        name=_fact("基础 T 恤"),
        model_number=_fact("TS-1"),
        description=_fact(None),
    )
    old_variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="TS-1-M",
        option_values={},
    )

    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        response = client.post(
            reverse("product-variant-list", args=[product.id]),
            {
                "sku": "TS-1-BLUE-L",
                "attributes": [
                    {
                        "key": "color",
                        "display_name": "颜色",
                        "value": "蓝色",
                    },
                    {"key": "size", "display_name": "尺码", "value": "L"},
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="blue-large",
            **headers,
        )

    assert response.status_code == 201
    assert response.data["option_values"] == {"color": "蓝色", "size": "L"}
    assert len(response.data["attribute_values"]) == 2
    schema = client.get(
        reverse("product-table-schema"),
        {"category_id": category.id},
        **headers,
    )
    assert {item["scope"] for item in schema.data["dynamic_columns"]} == {"VARIANT"}
    assert {item["display_name"] for item in schema.data["dynamic_columns"]} == {
        "颜色",
        "尺码",
    }

    coordinator = GenerationJob.objects.get(logical_task="category_schema_backfill")
    with patch("domains.products.tasks.process_attribute_backfill.delay"):
        process_category_schema_backfill(str(coordinator.id))
    child = GenerationJob.objects.get(logical_task="attribute_backfill")
    process_attribute_backfill(str(child.id))
    old_values = VariantAttributeValue.objects.filter(variant=old_variant)
    assert old_values.count() == 2
    assert set(old_values.values_list("value_status", flat=True)) == {"MISSING"}


@pytest.mark.django_db
def test_cross_tenant_category_cannot_receive_foreign_attribute(dynamic_tenant):
    _, organization, client, headers = dynamic_tenant
    other = Organization.objects.create(name="Other", slug="dynamic-other")
    category = Category.objects.create(
        organization=organization,
        key="mouse",
        display_name="鼠标",
    )
    from domains.products.models import AttributeDefinition

    definition = AttributeDefinition.objects.create(
        organization=other,
        key="color",
        display_name="颜色",
        scope="PRODUCT",
    )
    response = client.post(
        reverse("category-attribute-list", args=[category.id]),
        {"attribute_definition_id": str(definition.id)},
        format="json",
        **headers,
    )
    assert response.status_code == 404


@pytest.mark.django_db(transaction=True)
def test_new_category_triggers_non_blocking_classification_for_uncategorized_products(
    dynamic_tenant, settings
):
    _, organization, client, headers = dynamic_tenant
    settings.SHOWRA_MODEL_PROVIDER = "mock"
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        name=_fact("无线鼠标"),
        model_number=_fact("M-1"),
        description=_fact(None),
    )

    with patch("domains.products.tasks.process_product_classification.delay") as delay:
        response = client.post(
            reverse("category-list"),
            {"display_name": "鼠标", "key": "mouse"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="create-mouse-for-classification",
            **headers,
        )

    assert response.status_code == 201
    classification = GenerationJob.objects.get(logical_task="category_classification")
    delay.assert_called_once_with(str(classification.id))
    process_product_classification(str(classification.id))
    product.refresh_from_db()
    assert str(product.category_id) == response.data["id"]
    assert product.category_source == "MODEL"
    assert product.category_confidence == 1


@pytest.mark.django_db(transaction=True)
def test_parent_attribute_is_inherited_without_affecting_unrelated_categories(dynamic_tenant):
    _, organization, client, headers = dynamic_tenant
    parent = Category.objects.create(
        organization=organization,
        key="computer-accessories",
        display_name="电脑配件",
    )
    child = Category.objects.create(
        organization=organization,
        parent=parent,
        key="mouse",
        display_name="鼠标",
    )
    unrelated = Category.objects.create(
        organization=organization,
        key="lighting",
        display_name="灯具",
    )
    product = Product.objects.create(
        organization=organization,
        category=child,
        capture_profile="FAST",
        name=_fact("旧鼠标"),
    )

    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        response = client.post(
            reverse("category-attribute-list", args=[parent.id]),
            {
                "definition": {
                    "key": "brand",
                    "display_name": "品牌",
                    "scope": "PRODUCT",
                    "data_type": "TEXT",
                }
            },
            format="json",
            **headers,
        )

    assert response.status_code == 202
    parent.refresh_from_db()
    child.refresh_from_db()
    unrelated.refresh_from_db()
    assert (parent.schema_version, child.schema_version, unrelated.schema_version) == (1, 1, 0)
    assert ProductSchemaState.objects.get(product=product).target_schema_version == 1
    child_schema = client.get(
        reverse("product-table-schema"),
        {"category_id": child.id},
        **headers,
    )
    assert [item["key"] for item in child_schema.data["dynamic_columns"]] == ["brand"]

    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        child_response = client.post(
            reverse("category-attribute-list", args=[child.id]),
            {
                "definition": {
                    "key": "dpi",
                    "display_name": "DPI",
                    "scope": "PRODUCT",
                    "data_type": "NUMBER",
                }
            },
            format="json",
            **headers,
        )
    assert child_response.status_code == 202
    parent.refresh_from_db()
    child.refresh_from_db()
    assert parent.schema_version == 1
    assert child.schema_version == 2


@pytest.mark.django_db
def test_attribute_aliases_resolve_to_one_definition_without_activating_a_column(dynamic_tenant):
    _, organization, _, _ = dynamic_tenant
    definition = AttributeDefinition.objects.create(
        organization=organization,
        key="color",
        display_name="颜色",
        scope="PRODUCT",
        aliases=["产品颜色", "Colour", "Color"],
    )

    resolved_ids = set()
    for name in ["颜色", "产品颜色", "Colour", "Color", "color"]:
        resolved, created = resolve_or_create_definition(
            organization=organization,
            raw_name=name,
            scope="PRODUCT",
        )
        assert created is False
        resolved_ids.add(resolved.id)

    assert resolved_ids == {definition.id}
    assert AttributeDefinition.objects.filter(organization=organization).count() == 1
    assert CategoryAttribute.objects.filter(organization=organization).count() == 0


@pytest.mark.django_db(transaction=True)
def test_retry_routes_attribute_backfill_to_its_own_worker(dynamic_tenant):
    _, organization, client, headers = dynamic_tenant
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task="attribute_backfill",
        idempotency_key="retry-attribute-backfill",
        status="FAILED_RETRYABLE",
        input_payload={"product_id": "unused"},
    )

    with patch("domains.products.tasks.process_attribute_backfill.delay") as delay:
        response = client.post(
            reverse("job-action", args=[job.id, "retry"]),
            {},
            format="json",
            **headers,
        )

    assert response.status_code == 200
    delay.assert_called_once_with(str(job.id))
    job.refresh_from_db()
    assert job.status == "QUEUED"


@pytest.mark.django_db(transaction=True)
def test_backfill_rejects_unknown_attribute_ids_and_writes_no_value(dynamic_tenant):
    _, organization, _, _ = dynamic_tenant
    category = Category.objects.create(
        organization=organization,
        key="mouse",
        display_name="鼠标",
        schema_version=1,
    )
    definition = AttributeDefinition.objects.create(
        organization=organization,
        key="dpi",
        display_name="DPI",
        scope="PRODUCT",
    )
    CategoryAttribute.objects.create(
        organization=organization,
        category=category,
        attribute_definition=definition,
        status="ACTIVE",
    )
    product = Product.objects.create(
        organization=organization,
        category=category,
        capture_profile="FAST",
        name=_fact("鼠标"),
    )
    state = ProductSchemaState.objects.create(
        organization=organization,
        product=product,
        category=category,
        target_schema_version=1,
        status="QUEUED",
    )
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task="attribute_backfill",
        idempotency_key=f"product:{product.id}:schema:1",
        input_payload={
            "product_id": str(product.id),
            "category_id": str(category.id),
            "schema_version": 1,
        },
    )
    invalid_result = {
        "results": [
            {
                "attribute_definition_id": "00000000-0000-0000-0000-000000000001",
                "status": "FOUND",
                "value": 3200,
                "unit": "DPI",
                "confidence": 1,
                "evidence_refs": [],
            }
        ]
    }

    with patch(
        "domains.products.tasks.build_model_gateway",
        return_value=StaticGateway(invalid_result),
    ):
        process_attribute_backfill(str(job.id))

    job.refresh_from_db()
    state.refresh_from_db()
    assert job.status == "FAILED_FINAL"
    assert state.status == "FAILED"
    assert ProductAttribute.objects.filter(product=product).count() == 0


@pytest.mark.django_db(transaction=True)
def test_classification_rejects_unknown_category_and_preserves_current_facts(dynamic_tenant):
    _, organization, _, _ = dynamic_tenant
    current = Category.objects.create(
        organization=organization,
        key="mouse",
        display_name="鼠标",
    )
    Category.objects.create(
        organization=organization,
        key="keyboard",
        display_name="键盘",
    )
    product = Product.objects.create(
        organization=organization,
        category=current,
        capture_profile="FAST",
        name=_fact("无线鼠标"),
    )
    attribute = ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="material",
        display_name="材质",
        value="ABS",
        source_type="declared",
        confidence=1,
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text="外壳是 ABS",
    )
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task="category_classification",
        idempotency_key=f"classify:{product.id}",
        input_payload={"product_id": str(product.id)},
    )
    invalid_result = {
        "category_id": "00000000-0000-0000-0000-000000000002",
        "confidence": 1,
        "signals": [],
    }

    with patch(
        "domains.products.tasks.build_model_gateway",
        return_value=StaticGateway(invalid_result),
    ):
        process_product_classification(str(job.id))

    job.refresh_from_db()
    product.refresh_from_db()
    assert job.status == "FAILED_FINAL"
    assert product.category_id == current.id
    assert ProductAttribute.objects.filter(id=attribute.id, value="ABS").exists()
    assert Evidence.objects.filter(id=evidence.id, raw_text="外壳是 ABS").exists()


@pytest.mark.django_db(transaction=True)
def test_consecutive_schema_versions_converge_on_latest_without_duplicate_values(
    dynamic_tenant, settings
):
    _, organization, client, headers = dynamic_tenant
    settings.SHOWRA_MODEL_PROVIDER = "mock"
    category = Category.objects.create(
        organization=organization,
        key="mouse",
        display_name="鼠标",
    )
    product = Product.objects.create(
        organization=organization,
        category=category,
        capture_profile="FAST",
        name=_fact("旧鼠标"),
    )

    with patch("domains.products.tasks.process_category_schema_backfill.delay"):
        for key, display_name in [("dpi", "DPI"), ("polling_rate", "回报率")]:
            response = client.post(
                reverse("category-attribute-list", args=[category.id]),
                {
                    "definition": {
                        "key": key,
                        "display_name": display_name,
                        "scope": "PRODUCT",
                        "data_type": "NUMBER",
                    }
                },
                format="json",
                **headers,
            )
            assert response.status_code == 202

    category.refresh_from_db()
    assert category.schema_version == 2
    coordinators = list(
        GenerationJob.objects.filter(logical_task="category_schema_backfill").order_by("created_at")
    )
    assert len(coordinators) == 2
    with patch("domains.products.tasks.process_attribute_backfill.delay"):
        process_category_schema_backfill(str(coordinators[0].id))
        process_category_schema_backfill(str(coordinators[1].id))

    children = GenerationJob.objects.filter(logical_task="attribute_backfill")
    assert children.count() == 1
    child = children.get()
    assert child.input_payload["schema_version"] == 2
    process_attribute_backfill(str(child.id))
    process_attribute_backfill(str(child.id))

    assert ProductAttribute.objects.filter(product=product).count() == 2
    assert set(
        ProductAttribute.objects.filter(product=product).values_list("value_status", flat=True)
    ) == {"MISSING"}
    state = ProductSchemaState.objects.get(product=product)
    assert state.status == "CURRENT"
    assert state.applied_schema_version == 2


@pytest.mark.django_db(transaction=True)
def test_manual_category_change_preserves_existing_attributes_and_evidence(dynamic_tenant):
    _, organization, client, headers = dynamic_tenant
    old_category = Category.objects.create(
        organization=organization,
        key="accessory",
        display_name="配件",
    )
    new_category = Category.objects.create(
        organization=organization,
        key="mouse",
        display_name="鼠标",
        schema_version=1,
    )
    product = Product.objects.create(
        organization=organization,
        category=old_category,
        capture_profile="FAST",
        name=_fact("无线鼠标"),
    )
    attribute = ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="material",
        display_name="材质",
        value="ABS",
        source_type="declared",
        evidence_ids=[],
        confidence=1,
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text="外壳是 ABS",
    )

    with patch("domains.products.tasks.process_attribute_backfill.delay") as delay:
        response = client.patch(
            reverse("product-detail", args=[product.id]),
            {"category_id": str(new_category.id)},
            format="json",
            **headers,
        )

    assert response.status_code == 200
    product.refresh_from_db()
    assert product.category_id == new_category.id
    assert product.category_source == "USER"
    assert ProductAttribute.objects.filter(id=attribute.id, value="ABS").exists()
    assert Evidence.objects.filter(id=evidence.id, raw_text="外壳是 ABS").exists()
    state = ProductSchemaState.objects.get(product=product)
    assert state.category_id == new_category.id
    assert state.target_schema_version == 1
    delay.assert_called_once()
