import uuid
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset, AssetType
from domains.products.models import (
    AttributeDefinition,
    Category,
    CategoryAttribute,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductAttribute,
    ProductStatus,
)
from domains.products.tasks import _product_payload

User = get_user_model()


def _fact(value, *, confirmation_status=ConfirmationStatus.UNCONFIRMED):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": [],
        "confidence": 0.8,
        "confirmation_status": confirmation_status,
    }


@pytest.fixture
def review_context(db):
    user = User.objects.create_user(username="review-owner")
    organization = Organization.objects.create(name="Review Factory", slug="review-factory")
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OWNER,
    )
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        name=_fact("测试商品"),
        model_number=_fact("MODEL-1"),
        description=_fact("测试描述"),
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/review-cover.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/customer-cover.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    client = APIClient()
    client.force_authenticate(user)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return organization, product, client, headers


@pytest.mark.django_db
def test_review_save_serializes_uuid_in_audit_log(review_context):
    _, product, client, headers = review_context

    response = client.patch(
        reverse("product-detail", args=[product.id]),
        {"commercial_terms": {"currency": "CNY"}},
        format="json",
        **headers,
    )

    assert response.status_code == 200
    audit = AuditLog.objects.get(action="product.updated", entity_id=product.id)
    assert audit.before["id"] == str(product.id)
    assert audit.after["id"] == str(product.id)


@pytest.mark.django_db
def test_product_api_reports_one_customer_ready_result(review_context):
    organization, product, client, headers = review_context
    category = Category.objects.create(
        organization=organization,
        key="remote-controls",
        display_name="遥控器",
    )
    product.status = ProductStatus.ACTIVE
    product.category = category
    product.name = _fact("空调遥控器", confirmation_status=ConfirmationStatus.CONFIRMED)
    product.model_number = _fact("RC-100", confirmation_status=ConfirmationStatus.CONFIRMED)
    product.description = _fact(
        "适用于常见空调设备。", confirmation_status=ConfirmationStatus.CONFIRMED
    )
    product.save(
        update_fields=[
            "status",
            "category",
            "name",
            "model_number",
            "description",
            "updated_at",
        ]
    )

    ready = client.get(reverse("product-detail", args=[product.id]), **headers)
    assert ready.status_code == 200
    assert ready.data["customer_ready"] is True
    assert ready.data["customer_ready_reasons"] == []

    product.commercial_terms = {"price": 100}
    product.save(update_fields=["commercial_terms", "updated_at"])
    blocked = client.get(reverse("product-detail", args=[product.id]), **headers)
    assert blocked.data["customer_ready"] is False
    assert "价格尚未确认" in blocked.data["customer_ready_reasons"]


@pytest.mark.django_db
def test_review_confirm_attribute_and_publish(review_context):
    _, product, client, headers = review_context
    attribute = ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="weight",
        display_name="重量",
        value="120",
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0.85"),
    )

    for field_key in ("name", "model_number", attribute.key):
        response = client.post(
            reverse("product-fact", args=[product.id, field_key]),
            {"confirmation_status": ConfirmationStatus.CONFIRMED},
            format="json",
            **headers,
        )
        assert response.status_code == 200

    fact_audit = AuditLog.objects.filter(
        action="product.fact_confirmed",
        entity_id=product.id,
    ).latest("created_at")
    assert fact_audit.after["fact"]["confidence"] == 1.0

    response = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )

    assert response.status_code == 200
    assert response.data["status"] == ProductStatus.ACTIVE
    product.refresh_from_db()
    assert product.status == ProductStatus.ACTIVE
    assert AuditLog.objects.filter(action="product.publish", entity_id=product.id).exists()


@pytest.mark.django_db
def test_review_promotes_pending_image_attribute_only_after_confirmation(review_context):
    _, product, client, headers = review_context
    category = Category.objects.create(
        organization=product.organization,
        key="keyboard",
        display_name="键盘",
    )
    product.category = category
    product.pending_attributes = [
        {
            "key": "backlighting",
            "display_name": "背光",
            "value": "蓝色",
            "unit": "",
            "source_type": "observed",
            "evidence_ids": [],
            "confidence": 0.92,
            "confirmation_status": "unconfirmed",
            "reason_codes": [
                "IMAGE_ANALYSIS_REQUIRES_CONFIRMATION",
                "MISSING_EVIDENCE_REF",
            ],
        }
    ]
    product.completeness = {
        "pending_attribute_count": 1,
        "risk_status": "ATTENTION",
        "risk_reasons": ["图片分析属性待人工确认"],
    }
    product.save(update_fields=["category", "pending_attributes", "completeness", "updated_at"])

    before = client.get(reverse("product-detail", args=[product.id]), **headers)
    assert before.status_code == 200
    assert before.data["attributes"] == []
    assert before.data["pending_attributes"][0]["key"] == "backlighting"
    assert not AttributeDefinition.objects.filter(organization=product.organization).exists()

    confirmed = client.post(
        reverse("product-fact", args=[product.id, "backlighting"]),
        {"confirmation_status": ConfirmationStatus.CONFIRMED},
        format="json",
        **headers,
    )

    assert confirmed.status_code == 200
    assert confirmed.data["promoted_from_pending"] is True
    product.refresh_from_db()
    attribute = ProductAttribute.objects.get(product=product, key="backlighting")
    assert attribute.value == "蓝色"
    assert attribute.confirmation_status == ConfirmationStatus.CONFIRMED
    assert product.pending_attributes == []
    assert product.completeness["pending_attribute_count"] == 0
    assert CategoryAttribute.objects.filter(
        category=category,
        attribute_definition=attribute.attribute_definition,
        status="ACTIVE",
    ).exists()


@pytest.mark.django_db
def test_unknown_public_attribute_can_be_completed_after_publish(review_context):
    _, product, client, headers = review_context
    attribute = ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="material",
        display_name="材质",
        value=None,
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0"),
    )

    for field_key in ("name", "model_number"):
        response = client.post(
            reverse("product-fact", args=[product.id, field_key]),
            {"confirmation_status": ConfirmationStatus.CONFIRMED},
            format="json",
            **headers,
        )
        assert response.status_code == 200

    response = client.post(
        reverse("product-fact", args=[product.id, attribute.key]),
        {"value": None, "confirmation_status": ConfirmationStatus.UNKNOWN},
        format="json",
        **headers,
    )
    assert response.status_code == 200
    assert response.data["confirmation_status"] == ConfirmationStatus.UNKNOWN

    response = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )

    assert response.status_code == 200
    assert response.data["status"] == ProductStatus.ACTIVE


@pytest.mark.django_db
def test_publish_does_not_auto_confirm_unreviewed_identity_fields(review_context):
    _, product, client, headers = review_context
    product.model_number = _fact(None)
    product.save(update_fields=["model_number", "updated_at"])
    attribute = ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="material",
        display_name="材质",
        value=None,
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0"),
    )

    response = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )

    assert response.status_code == 400
    assert "商品名称尚未人工确认" in str(response.data)
    product.refresh_from_db()
    attribute.refresh_from_db()
    assert product.status == ProductStatus.NEEDS_REVIEW
    assert product.name["confirmation_status"] == ConfirmationStatus.UNCONFIRMED
    assert product.model_number["confirmation_status"] == ConfirmationStatus.UNCONFIRMED
    assert attribute.confirmation_status == ConfirmationStatus.UNCONFIRMED


@pytest.mark.django_db
def test_publish_blocks_unconfirmed_high_risk_public_facts(review_context):
    _, product, client, headers = review_context
    for field_key in ("name", "model_number"):
        confirmed_response = client.post(
            reverse("product-fact", args=[product.id, field_key]),
            {"confirmation_status": ConfirmationStatus.CONFIRMED},
            format="json",
            **headers,
        )
        assert confirmed_response.status_code == 200
    dimension = ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="dimensions",
        display_name="产品尺寸",
        value="100 × 200 mm",
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0.9"),
    )
    product.commercial_terms = {"currency": "CNY", "moq": 100}
    product.save(update_fields=["commercial_terms", "updated_at"])

    blocked = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )

    assert blocked.status_code == 400
    assert "产品尺寸" in str(blocked.data)
    assert "moq" in str(blocked.data)
    product.refresh_from_db()
    dimension.refresh_from_db()
    assert product.status == ProductStatus.NEEDS_REVIEW
    assert dimension.confirmation_status == ConfirmationStatus.UNCONFIRMED

    client.post(
        reverse("product-fact", args=[product.id, dimension.key]),
        {"confirmation_status": ConfirmationStatus.CONFIRMED},
        format="json",
        **headers,
    )
    product.commercial_terms = {
        "currency": "CNY",
        "moq": 100,
        "_confirmed_fields": ["moq"],
    }
    product.save(update_fields=["commercial_terms", "updated_at"])
    private_asset = Asset.objects.create(
        organization=product.organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        mime_type="image/png",
        storage_key="org/private/review-required.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )
    published = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert published.status_code == 200
    private_asset.refresh_from_db()
    assert private_asset.public_visibility == "PRIVATE"


@pytest.mark.django_db
def test_commercial_confirmation_metadata_requires_audited_endpoint(review_context):
    organization, product, client, headers = review_context
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text='{"moq":200}',
        created_by="USER",
    )
    evidence_id = evidence.id
    product.commercial_terms = {"_demo_data": True}
    product.save(update_fields=["commercial_terms", "updated_at"])
    confirmed_response = client.post(
        reverse("product-commercial-fact", args=[product.id, "moq"]),
        {
            "value": 200,
            "confirmation_status": "confirmed",
            "source_type": "declared",
            "evidence_ids": [str(evidence_id)],
        },
        format="json",
        **headers,
    )
    assert confirmed_response.status_code == 200
    product.refresh_from_db()
    assert product.commercial_terms["moq"] == 200
    assert product.commercial_terms["_confirmed_fields"] == ["moq"]
    assert product.commercial_terms["_fact_metadata"]["moq"]["evidence_ids"] == [str(evidence_id)]
    assert AuditLog.objects.filter(
        action="product.commercial_fact_updated",
        entity_id=product.id,
    ).exists()

    forged = client.patch(
        reverse("product-detail", args=[product.id]),
        {"commercial_terms": {"moq": 200, "_confirmed_fields": ["price"]}},
        format="json",
        **headers,
    )
    assert forged.status_code == 400
    product.refresh_from_db()
    assert product.commercial_terms["_confirmed_fields"] == ["moq"]

    unchanged = client.patch(
        reverse("product-detail", args=[product.id]),
        {"commercial_terms": {"moq": 200, "currency": "CNY"}},
        format="json",
        **headers,
    )
    assert unchanged.status_code == 200
    product.refresh_from_db()
    assert product.commercial_terms["_confirmed_fields"] == ["moq"]
    assert product.commercial_terms["_demo_data"] is True

    changed = client.patch(
        reverse("product-detail", args=[product.id]),
        {"commercial_terms": {"moq": 300, "currency": "CNY"}},
        format="json",
        **headers,
    )
    assert changed.status_code == 200
    product.refresh_from_db()
    assert product.commercial_terms["_confirmed_fields"] == []
    assert product.commercial_terms["_demo_data"] is True


@pytest.mark.django_db
def test_commercial_confirmation_rejects_empty_duplicate_or_foreign_evidence(review_context):
    organization, product, client, headers = review_context
    own_evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text='{"moq":200}',
        created_by="USER",
    )
    other_product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        name=_fact("另一商品"),
    )
    other_product_evidence = Evidence.objects.create(
        organization=organization,
        product=other_product,
        type=EvidenceType.USER_DECLARATION,
        raw_text='{"moq":300}',
        created_by="USER",
    )
    other_organization = Organization.objects.create(
        name="Other Review Factory",
        slug="other-review-factory",
    )
    foreign_product = Product.objects.create(
        organization=other_organization,
        capture_profile="FAST",
        name=_fact("跨租户商品"),
    )
    foreign_evidence = Evidence.objects.create(
        organization=other_organization,
        product=foreign_product,
        type=EvidenceType.USER_DECLARATION,
        raw_text='{"moq":400}',
        created_by="USER",
    )

    for evidence_ids in (
        [],
        [str(own_evidence.id), str(own_evidence.id)],
        [str(other_product_evidence.id)],
        [str(foreign_evidence.id)],
    ):
        response = client.post(
            reverse("product-commercial-fact", args=[product.id, "moq"]),
            {
                "value": 200,
                "confirmation_status": "confirmed",
                "source_type": "declared",
                "evidence_ids": evidence_ids,
            },
            format="json",
            **headers,
        )
        assert response.status_code == 400

    product.refresh_from_db()
    assert "moq" not in product.commercial_terms


@pytest.mark.django_db
def test_commercial_confirmation_accepts_traceable_allowed_regions(review_context):
    organization, product, client, headers = review_context
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text='{"allowed_regions":["CN-JS"]}',
        created_by="USER",
    )

    response = client.post(
        reverse("product-commercial-fact", args=[product.id, "allowed_regions"]),
        {
            "value": ["CN-JS"],
            "confirmation_status": "confirmed",
            "source_type": "declared",
            "evidence_ids": [str(evidence.id)],
        },
        format="json",
        **headers,
    )

    assert response.status_code == 200
    product.refresh_from_db()
    assert product.commercial_terms["allowed_regions"] == ["CN-JS"]
    assert product.commercial_terms["_fact_metadata"]["allowed_regions"]["evidence_ids"] == [
        str(evidence.id)
    ]


@pytest.mark.django_db
def test_resume_rechecks_product_publish_blockers(review_context):
    _, product, client, headers = review_context
    product.status = ProductStatus.PAUSED
    product.save(update_fields=["status", "updated_at"])

    blocked = client.post(
        reverse("product-transition", args=[product.id, "resume"]),
        {},
        format="json",
        **headers,
    )

    assert blocked.status_code == 400
    assert "商品名称尚未人工确认" in str(blocked.data)
    product.refresh_from_db()
    assert product.status == ProductStatus.PAUSED


@pytest.mark.django_db
def test_asset_visibility_requires_non_failed_qa_and_is_audited(review_context):
    organization, product, client, headers = review_context
    failed = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        mime_type="image/png",
        storage_key="org/private/failed-scene.png",
        public_visibility="PRIVATE",
        qa_status="FAILED",
    )
    rejected = client.post(
        reverse("product-asset-visibility", args=[product.id, failed.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert rejected.status_code == 400
    assert "只有检查通过的处理素材才能公开" in str(rejected.data)
    failed.refresh_from_db()
    assert failed.public_visibility == "PRIVATE"

    approved = (
        product.assets.filter(qa_status="PASSED").exclude(type=AssetType.ORIGINAL_IMAGE).first()
    )
    approved.public_visibility = "PRIVATE"
    approved.save(update_fields=["public_visibility", "updated_at"])
    made_public = client.post(
        reverse("product-asset-visibility", args=[product.id, approved.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert made_public.status_code == 200
    approved.refresh_from_db()
    assert approved.public_visibility == "PUBLIC"
    assert AuditLog.objects.filter(
        action="asset.visibility_changed",
        entity_id=approved.id,
    ).exists()

    original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key="org/private/original-capture.jpg",
        public_visibility="PRIVATE",
        qa_status="NOT_REQUIRED",
    )
    original_public = client.post(
        reverse("product-asset-visibility", args=[product.id, original.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert original_public.status_code == 400
    assert "仅供内部留档和处理" in str(original_public.data)
    original.refresh_from_db()
    assert original.public_visibility == "PRIVATE"


@pytest.mark.django_db
def test_historical_public_original_image_does_not_make_product_customer_ready(
    review_context,
):
    organization, _, client, headers = review_context
    category = Category.objects.create(
        organization=organization,
        key="historical-originals",
        display_name="历史原图测试",
    )
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        category=category,
        name=_fact("仅有原图商品", confirmation_status=ConfirmationStatus.CONFIRMED),
        model_number=_fact("RAW-ONLY", confirmation_status=ConfirmationStatus.CONFIRMED),
        description=_fact("只有内部原图。", confirmation_status=ConfirmationStatus.CONFIRMED),
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/historical-public.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )

    blocked_publish = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert blocked_publish.status_code == 400
    assert "至少需要一张已审核并允许公开的产品图片" in str(blocked_publish.data)

    product.status = ProductStatus.ACTIVE
    product.save(update_fields=["status", "updated_at"])
    detail = client.get(reverse("product-detail", args=[product.id]), **headers)
    assert detail.status_code == 200
    assert detail.data["customer_ready"] is False
    assert "还没有选好给客户看的图片" in detail.data["customer_ready_reasons"]


@pytest.mark.django_db
def test_owner_can_approve_generated_image_then_make_it_public(review_context):
    organization, product, client, headers = review_context
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/generated/white.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )

    reviewed = client.post(
        reverse("product-image-review", args=[product.id, asset.id]),
        {"decision": "approve", "comment": "图片与实物一致"},
        format="json",
        **headers,
    )

    assert reviewed.status_code == 200
    assert reviewed.data["qa_status"] == "PASSED"
    assert reviewed.data["public_visibility"] == "PRIVATE"
    asset.refresh_from_db()
    assert asset.qa_status == "PASSED"
    assert asset.public_visibility == "PRIVATE"
    assert asset.reviewed_by.username == "review-owner"
    assert asset.reviewed_at is not None
    assert asset.review_metadata["human"] == {"decision": "approve"}
    assert asset.review_metadata["comment"] == "图片与实物一致"
    assert asset.review_metadata["all_passed"] is True
    audit = AuditLog.objects.get(action="asset.image_reviewed", entity_id=asset.id)
    assert audit.before["qa_status"] == "NEEDS_REVIEW"
    assert audit.after["decision"] == "approve"
    assert audit.after["qa_status"] == "PASSED"

    made_public = client.post(
        reverse("product-asset-visibility", args=[product.id, asset.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert made_public.status_code == 200
    asset.refresh_from_db()
    assert asset.public_visibility == "PUBLIC"


@pytest.mark.django_db
def test_owner_can_reject_generated_image_only_once(review_context):
    organization, product, client, headers = review_context
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        generated=True,
        mime_type="image/webp",
        storage_key=f"org/{organization.id}/products/{product.id}/generated/scene.webp",
        public_visibility="PUBLIC",
        qa_status="NEEDS_REVIEW",
    )

    rejected = client.post(
        reverse("product-image-review", args=[product.id, asset.id]),
        {"decision": "reject", "comment": "产品外形失真"},
        format="json",
        **headers,
    )

    assert rejected.status_code == 200
    assert rejected.data["qa_status"] == "FAILED"
    assert rejected.data["public_visibility"] == "PRIVATE"
    asset.refresh_from_db()
    assert asset.qa_status == "FAILED"
    assert asset.public_visibility == "PRIVATE"
    assert asset.review_metadata["human"] == {"decision": "reject"}
    assert asset.review_metadata["all_passed"] is False

    repeated = client.post(
        reverse("product-image-review", args=[product.id, asset.id]),
        {"decision": "approve"},
        format="json",
        **headers,
    )
    assert repeated.status_code == 400
    assert "仅待审核" in str(repeated.data)

    made_public = client.post(
        reverse("product-asset-visibility", args=[product.id, asset.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert made_public.status_code == 400


@pytest.mark.django_db
def test_owner_can_batch_approve_and_publish_generated_images_idempotently(review_context):
    organization, product, client, headers = review_context
    assets = [
        Asset.objects.create(
            organization=organization,
            product=product,
            type=asset_type,
            generated=True,
            mime_type="image/png",
            storage_key=f"org/{organization.id}/products/{product.id}/generated/{index}.png",
            public_visibility="PRIVATE",
            qa_status="NEEDS_REVIEW",
        )
        for index, asset_type in enumerate(
            [AssetType.WHITE_BACKGROUND, AssetType.SCENE_IMAGE],
            start=1,
        )
    ]
    payload = {
        "reviews": [
            {
                "product_id": str(product.id),
                "asset_id": str(asset.id),
                "decision": "approve",
                "public_visibility": "PUBLIC",
                "comment": "批量人工检查通过",
            }
            for asset in assets
        ]
    }

    reviewed = client.post(
        reverse("product-image-review-batch"),
        payload,
        format="json",
        **headers,
    )

    assert reviewed.status_code == 200
    assert reviewed.data["requested_count"] == 2
    assert reviewed.data["succeeded_count"] == 2
    assert reviewed.data["failed_count"] == 0
    assert all(item["status"] == "SUCCEEDED" for item in reviewed.data["results"])
    assert all(item["changed"] is True for item in reviewed.data["results"])
    for asset in assets:
        asset.refresh_from_db()
        assert asset.qa_status == "PASSED"
        assert asset.public_visibility == "PUBLIC"
        assert asset.review_metadata["comment"] == "批量人工检查通过"
    assert (
        AuditLog.objects.filter(
            action="asset.image_reviewed", entity_id__in=[asset.id for asset in assets]
        ).count()
        == 2
    )
    assert (
        AuditLog.objects.filter(
            action="asset.visibility_changed", entity_id__in=[asset.id for asset in assets]
        ).count()
        == 2
    )

    replayed = client.post(
        reverse("product-image-review-batch"),
        payload,
        format="json",
        **headers,
    )

    assert replayed.status_code == 200
    assert replayed.data["succeeded_count"] == 2
    assert all(item["changed"] is False for item in replayed.data["results"])
    assert (
        AuditLog.objects.filter(
            action="asset.image_reviewed", entity_id__in=[asset.id for asset in assets]
        ).count()
        == 2
    )


@pytest.mark.django_db
def test_batch_image_review_returns_partial_failures_without_rolling_back_valid_items(
    review_context,
):
    organization, product, client, headers = review_context
    valid = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/generated/valid.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )
    original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/original.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )

    response = client.post(
        reverse("product-image-review-batch"),
        {
            "reviews": [
                {
                    "product_id": str(product.id),
                    "asset_id": str(valid.id),
                    "decision": "approve",
                    "public_visibility": "PUBLIC",
                },
                {
                    "product_id": str(product.id),
                    "asset_id": str(original.id),
                    "decision": "approve",
                    "public_visibility": "PUBLIC",
                },
            ]
        },
        format="json",
        **headers,
    )

    assert response.status_code == 200
    assert response.data["succeeded_count"] == 1
    assert response.data["failed_count"] == 1
    assert [item["status"] for item in response.data["results"]] == [
        "SUCCEEDED",
        "FAILED",
    ]
    valid.refresh_from_db()
    original.refresh_from_db()
    assert (valid.qa_status, valid.public_visibility) == ("PASSED", "PUBLIC")
    assert (original.qa_status, original.public_visibility) == (
        "NEEDS_REVIEW",
        "PRIVATE",
    )


@pytest.mark.django_db
def test_batch_image_review_rejects_duplicate_asset_ids(review_context):
    organization, product, client, headers = review_context
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/generated/duplicate.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )
    item = {
        "product_id": str(product.id),
        "asset_id": str(asset.id),
        "decision": "approve",
        "public_visibility": "PRIVATE",
    }

    response = client.post(
        reverse("product-image-review-batch"),
        {"reviews": [item, item]},
        format="json",
        **headers,
    )

    assert response.status_code == 400
    assert "不能在一批审核中重复出现" in str(response.data)
    asset.refresh_from_db()
    assert asset.qa_status == "NEEDS_REVIEW"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("asset_type", "mime_type", "generated"),
    [
        (AssetType.ORIGINAL_IMAGE, "image/png", True),
        (AssetType.WHITE_BACKGROUND, "image/png", False),
        (AssetType.THREE_D_PREVIEW, "image/png", True),
        (AssetType.SCENE_IMAGE, "application/pdf", True),
    ],
)
def test_image_review_rejects_assets_outside_generated_2d_images(
    review_context, asset_type, mime_type, generated
):
    organization, product, client, headers = review_context
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=asset_type,
        generated=generated,
        mime_type=mime_type,
        storage_key=f"org/{organization.id}/products/{product.id}/review/{uuid.uuid4()}",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )

    response = client.post(
        reverse("product-image-review", args=[product.id, asset.id]),
        {"decision": "approve"},
        format="json",
        **headers,
    )

    assert response.status_code == 400
    asset.refresh_from_db()
    assert asset.qa_status == "NEEDS_REVIEW"
    assert asset.reviewed_by is None


@pytest.mark.django_db
def test_image_review_enforces_role_and_tenant_boundaries(review_context):
    organization, product, owner_client, headers = review_context
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/generated/restricted.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )
    sales_user = User.objects.create_user(username="image-review-sales")
    OrganizationMember.objects.create(
        organization=organization,
        user=sales_user,
        role=OrganizationRole.SALES,
    )
    sales_client = APIClient()
    sales_client.force_authenticate(sales_user)

    forbidden = sales_client.post(
        reverse("product-image-review", args=[product.id, asset.id]),
        {"decision": "approve"},
        format="json",
        **headers,
    )
    assert forbidden.status_code == 403

    other_organization = Organization.objects.create(
        name="Other Review Factory", slug="other-review-factory"
    )
    other_product = Product.objects.create(
        organization=other_organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        name=_fact("其他租户商品"),
        model_number=_fact("OTHER-1"),
        description=_fact("其他租户商品描述"),
    )
    other_asset = Asset.objects.create(
        organization=other_organization,
        product=other_product,
        type=AssetType.SCENE_IMAGE,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{other_organization.id}/products/{other_product.id}/generated/scene.png",
        public_visibility="PRIVATE",
        qa_status="NEEDS_REVIEW",
    )

    hidden = owner_client.post(
        reverse("product-image-review", args=[other_product.id, other_asset.id]),
        {"decision": "approve"},
        format="json",
        **headers,
    )
    assert hidden.status_code == 404
    other_asset.refresh_from_db()
    assert other_asset.qa_status == "NEEDS_REVIEW"


@pytest.mark.django_db
def test_publish_requires_at_least_one_public_image(review_context):
    organization, _, client, headers = review_context
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        name=_fact("No image", confirmation_status=ConfirmationStatus.CONFIRMED),
        model_number=_fact("NO-IMAGE", confirmation_status=ConfirmationStatus.CONFIRMED),
    )
    response = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert response.status_code == 400
    assert "至少需要一张已审核并允许公开的产品图片" in str(response.data)

    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.CHANNEL_PACK_IMAGE,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/channel-pack.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    published = client.post(
        reverse("product-transition", args=[product.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert published.status_code == 200
    assert published.data["status"] == ProductStatus.ACTIVE


@pytest.mark.django_db
def test_ai_generation_payload_excludes_unconfirmed_high_risk_facts(review_context):
    _, product, _, _ = review_context
    product.commercial_terms = {
        "price": "SECRET-PRICE",
        "moq": 999,
        "lead_time_days": 88,
    }
    product.certifications = ["UNVERIFIED-CERT"]
    product.save(update_fields=["commercial_terms", "certifications", "updated_at"])
    ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="dimensions",
        display_name="尺寸",
        value="SECRET-DIMENSIONS",
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0.9"),
    )
    ProductAttribute.objects.create(
        organization=product.organization,
        product=product,
        key="material",
        display_name="材质",
        value="CONFIRMED-MATERIAL",
        visibility="PUBLIC",
        source_type="confirmed",
        confidence=Decimal("1"),
        confirmation_status=ConfirmationStatus.CONFIRMED,
    )

    payload = _product_payload(product)
    snapshot = str(payload)

    assert "SECRET-PRICE" not in snapshot
    assert "SECRET-DIMENSIONS" not in snapshot
    assert "UNVERIFIED-CERT" not in snapshot
    assert "CONFIRMED-MATERIAL" in snapshot
