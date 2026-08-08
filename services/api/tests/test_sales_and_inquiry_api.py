import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import (
    AuditLog,
    Notification,
    NotificationReadReceipt,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from domains.ai.models import GenerationJobStatus
from domains.assets.models import Asset, AssetType
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus, Lead
from domains.pages.models import (
    ShareLink,
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import Evidence, Product, ProductAttribute, ProductStatus
from domains.products.tasks import process_product_generation

User = get_user_model()


def confirmed(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


def public_inquiry_payload(product, page, *, email="buyer@example.com"):
    return {
        "public_slug": page.public_slug,
        "contact": {
            "name": "Buyer One",
            "company": "Buyer Company",
            "country": "KR",
            "email": email,
            "phone": "",
        },
        "items": [{"product_id": str(product.id), "quantity": 300}],
    }


@pytest.fixture
def sales_context(db):
    user = User.objects.create_user(
        username="sales-owner",
        email="sales@example.com",
        password="test-password",
    )
    organization = Organization.objects.create(name="Test Lighting", slug="test-lighting")
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OWNER,
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="QUALITY",
        status=ProductStatus.ACTIVE,
        name=confirmed("Test Street Light"),
        model_number=confirmed("TL-100"),
        description=confirmed("Verified test product"),
        commercial_terms={"currency": "USD", "moq": 100},
        published_at=timezone.now(),
    )
    page = SharePage.objects.create(
        organization=organization,
        name="Test catalog",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="test-catalog",
        seo_index=True,
        published_at=timezone.now(),
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
    )
    client = APIClient()
    client.force_authenticate(user)
    return client, user, organization, product, page


@pytest.mark.django_db
def test_sales_page_rejects_unpublished_and_demo_products(sales_context):
    client, _, organization, _, _ = sales_context
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    unpublished = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.NEEDS_REVIEW,
        name=confirmed("待审核产品"),
        model_number=confirmed("DRAFT-1"),
    )
    demo = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("演示产品"),
        model_number=confirmed("DEMO-1"),
        commercial_terms={"_demo_data": True},
    )

    for product, key in ((unpublished, "unpublished"), (demo, "demo")):
        response = client.post(
            reverse("share-page-list"),
            {
                "name": f"Invalid {key}",
                "type": SharePageType.PUBLIC_CATALOG,
                "public_slug": f"invalid-{key}",
                "page_products": [{"product_id": str(product.id), "position": 0}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"invalid-page-{key}",
            **headers,
        )
        assert response.status_code == 400


@pytest.mark.django_db
def test_legacy_page_with_demo_product_cannot_publish(sales_context):
    client, _, organization, _, _ = sales_context
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    demo = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("历史演示产品"),
        model_number=confirmed("LEGACY-DEMO"),
        commercial_terms={"_demo_data": True},
    )
    page = SharePage.objects.create(
        organization=organization,
        name="Legacy demo page",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.DRAFT,
        public_slug="legacy-demo-page",
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=demo,
    )

    response = client.post(
        reverse("share-page-transition", args=[page.id, "publish"]),
        {},
        format="json",
        **headers,
    )

    assert response.status_code == 400
    page.refresh_from_db()
    assert page.status == SharePageStatus.DRAFT


@pytest.mark.django_db
def test_legacy_published_demo_products_never_reach_public_endpoints(sales_context):
    _, _, organization, real_product, page = sales_context
    demo = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("历史演示产品"),
        model_number=confirmed("LEGACY-PUBLIC-DEMO"),
        commercial_terms={"_demo_data": True},
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=demo,
        position=1,
    )
    demo_only_page = SharePage.objects.create(
        organization=organization,
        name="Legacy demo catalog",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="legacy-demo-catalog",
        seo_index=True,
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=demo_only_page,
        product=demo,
    )
    public = APIClient()

    catalog = public.get(reverse("public-catalog", args=[page.public_slug]))
    demo_catalog = public.get(reverse("public-catalog", args=[demo_only_page.public_slug]))
    direct_demo = public.get(reverse("public-product", args=[page.id, demo.id]))
    index = public.get(reverse("public-catalog-index"))

    assert catalog.status_code == 200
    assert [item["id"] for item in catalog.data["products"]] == [str(real_product.id)]
    assert demo_catalog.status_code == 423
    assert direct_demo.status_code == 404
    assert [item["slug"] for item in index.data] == [page.public_slug]


@pytest.mark.django_db
def test_paused_public_catalog_returns_explicit_state(sales_context):
    _, _, _, _, page = sales_context
    page.status = SharePageStatus.PAUSED
    page.save(update_fields=["status", "updated_at"])

    response = APIClient().get(reverse("public-catalog", args=[page.public_slug]))

    assert response.status_code == 423
    assert response.data == {"state": "paused"}


@pytest.mark.django_db
def test_expired_public_catalog_blocks_page_and_inquiry(sales_context):
    _, _, _, product, page = sales_context
    page.expires_at = timezone.now() - timedelta(seconds=1)
    page.save(update_fields=["expires_at", "updated_at"])

    catalog = APIClient().get(reverse("public-catalog", args=[page.public_slug]))
    inquiry = APIClient().post(
        reverse("public-inquiry-create"),
        public_inquiry_payload(product, page),
        format="json",
        HTTP_IDEMPOTENCY_KEY="expired-page-inquiry",
    )

    assert catalog.status_code == 410
    assert inquiry.status_code == 410


@pytest.mark.django_db
def test_public_product_payload_is_strictly_allowlisted(sales_context):
    _, _, organization, product, page = sales_context
    organization.contact_settings = {
        "sales_email": "sales@example.com",
        "internal_erp_token": "must-not-leak",
    }
    organization.save(update_fields=["contact_settings", "updated_at"])
    page.configuration = {
        "hero_title": "Public title",
        "internal_margin": 0.42,
    }
    page.save(update_fields=["configuration", "updated_at"])
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="rated_power",
        display_name="功率",
        value="100W",
        visibility="PUBLIC",
        source_type="confirmed",
        confidence=Decimal("1"),
        confirmation_status="confirmed",
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="internal_cost",
        display_name="内部成本",
        value="12.5",
        visibility="PRIVATE",
        source_type="confirmed",
        confidence=Decimal("1"),
        confirmation_status="confirmed",
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=product,
        key="dimensions",
        display_name="尺寸",
        value="10x20",
        visibility="PUBLIC",
        source_type="inferred",
        confidence=Decimal("0.8"),
    )
    Evidence.objects.create(
        organization=organization,
        product=product,
        type="AUDIO_SEGMENT",
        raw_text="internal spoken cost and customer name",
    )
    customer_asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        mime_type="image/png",
        storage_key="org/private/public-image.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    historical_original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key="org/private/historical-public-original.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    public_pdf = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.PDF_EXPORT,
        generated=True,
        mime_type="application/pdf",
        storage_key="org/private/public-product-sheet.pdf",
        public_visibility="PUBLIC",
        qa_status="NOT_REQUIRED",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_AUDIO,
        mime_type="audio/wav",
        storage_key="org/private/internal-audio.wav",
        public_visibility="PRIVATE",
        qa_status="PASSED",
    )

    response = APIClient().get(reverse("public-catalog", args=[page.public_slug]))

    assert response.status_code == 200
    public_product = response.data["products"][0]
    assert not {
        "evidences",
        "schema_state",
        "completeness",
        "capture_session_id",
        "category_confidence",
    }.intersection(public_product)
    assert [item["key"] for item in public_product["attributes"]] == ["rated_power"]
    assert {item["id"] for item in public_product["assets"]} == {
        str(customer_asset.id),
        str(public_pdf.id),
    }
    assert all("storage_key" not in item for item in public_product["assets"])
    assert "internal_erp_token" not in response.data["organization"]["contact_settings"]
    assert "internal_margin" not in response.data["configuration"]

    with patch(
        "domains.assets.views._file_response",
        return_value=HttpResponse(b"public", content_type="image/png"),
    ):
        original_content = APIClient().get(
            reverse("public-asset-content", args=[historical_original.id])
        )
        customer_content = APIClient().get(
            reverse("public-asset-content", args=[customer_asset.id])
        )
        pdf_content = APIClient().get(reverse("public-asset-content", args=[public_pdf.id]))
    assert original_content.status_code == 404
    assert customer_content.status_code == 200
    assert pdf_content.status_code == 200


@pytest.mark.django_db
def test_targeted_only_public_asset_requires_link_and_password(sales_context):
    _, _, organization, _, _ = sales_context
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("Targeted only product"),
    )
    page = SharePage.objects.create(
        organization=organization,
        name="Targeted only",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
    )
    link = ShareLink.objects.create(organization=organization, page=page)
    link.set_password("asset-password")
    link.save(update_fields=["password_hash", "updated_at"])
    asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        mime_type="image/png",
        storage_key="org/private/targeted-only.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    public = APIClient()
    unlock = public.get(
        reverse("public-targeted-page", args=[link.token]),
        HTTP_X_PAGE_PASSWORD="asset-password",
    )
    access_token = unlock.data["access_token"]

    without_context = public.get(reverse("public-asset-content", args=[asset.id]))
    without_password = public.get(
        reverse("public-asset-content", args=[asset.id]),
        {"share_token": link.token},
    )
    query_token = public.get(
        reverse("public-asset-content", args=[asset.id]),
        {"share_token": link.token, "access_token": access_token},
    )
    wrong_page = SharePage.objects.create(
        organization=organization,
        name="Wrong targeted page",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
    )
    wrong_product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("Wrong page product"),
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=wrong_page,
        product=wrong_product,
    )
    wrong_link = ShareLink.objects.create(organization=organization, page=wrong_page)
    wrong_unlock = public.get(reverse("public-targeted-page", args=[wrong_link.token]))
    wrong_grant = public.get(
        reverse("public-asset-content", args=[asset.id]),
        HTTP_X_PAGE_ACCESS_TOKEN=wrong_unlock.data["access_token"],
    )
    with patch(
        "domains.assets.views._file_response",
        return_value=HttpResponse(b"authorized", content_type="image/png"),
    ):
        authorized = public.get(
            reverse("public-asset-content", args=[asset.id]),
            HTTP_X_PAGE_ACCESS_TOKEN=access_token,
        )

    assert without_context.status_code == 404
    assert without_password.status_code == 404
    assert query_token.status_code == 404
    assert wrong_grant.status_code == 404
    assert authorized.status_code == 200


@pytest.mark.django_db
def test_attention_roles_and_sales_visibility_are_enforced(sales_context):
    _, owner, organization, _, _ = sales_context
    sales = User.objects.create_user(username="attention-sales")
    editor = User.objects.create_user(username="attention-editor")
    viewer = User.objects.create_user(username="attention-viewer")
    for user, role in (
        (sales, OrganizationRole.SALES),
        (editor, OrganizationRole.EDITOR),
        (viewer, OrganizationRole.VIEWER),
    ):
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Attention buyer",
        email="attention-role@example.com",
    )
    due = timezone.now() - timedelta(minutes=1)
    owned = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATT-OWNER",
        contact=contact,
        assigned_to=owner,
        first_response_due_at=due,
    )
    mine = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATT-SALES",
        contact=contact,
        assigned_to=sales,
        first_response_due_at=due,
    )
    unassigned = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATT-OPEN",
        contact=contact,
        first_response_due_at=due,
    )
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    sales_client = APIClient()
    sales_client.force_authenticate(sales)
    response = sales_client.get(reverse("inquiry-attention"), **headers)
    assert response.status_code == 200
    visible_ids = {
        item["id"]
        for group in ("unassigned", "due_today", "overdue")
        for item in response.data[group]
    }
    assert str(mine.id) in visible_ids
    assert str(unassigned.id) in visible_ids
    assert str(owned.id) not in visible_ids

    for user in (editor, viewer):
        denied_client = APIClient()
        denied_client.force_authenticate(user)
        assert denied_client.get(reverse("inquiry-attention"), **headers).status_code == 403


@pytest.mark.django_db
def test_notification_roles_and_organization_read_receipts_are_per_user(sales_context):
    owner_client, owner, organization, _, _ = sales_context
    sales = User.objects.create_user(username="notification-sales")
    editor = User.objects.create_user(username="notification-editor")
    viewer = User.objects.create_user(username="notification-viewer")
    for user, role in (
        (sales, OrganizationRole.SALES),
        (editor, OrganizationRole.EDITOR),
        (viewer, OrganizationRole.VIEWER),
    ):
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
    notification = Notification.objects.create(
        organization=organization,
        type="NEW_INQUIRY",
        title="新询价",
        entity_type="Inquiry",
    )
    Notification.objects.create(
        organization=organization,
        user=owner,
        type="OWNER_ONLY",
        title="仅本人",
    )
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    for user in (editor, viewer):
        denied_client = APIClient()
        denied_client.force_authenticate(user)
        assert denied_client.get(reverse("notification-list"), **headers).status_code == 403
        assert (
            denied_client.post(
                reverse("notification-read", args=[notification.id]),
                {},
                format="json",
                **headers,
            ).status_code
            == 403
        )

    sales_client = APIClient()
    sales_client.force_authenticate(sales)
    sales_list = sales_client.get(reverse("notification-list"), **headers)
    assert sales_list.status_code == 200
    assert [item["title"] for item in sales_list.data] == ["新询价"]
    assert sales_list.data[0]["read_at"] is None

    owner_read = owner_client.post(
        reverse("notification-read", args=[notification.id]),
        {},
        format="json",
        **headers,
    )
    assert owner_read.status_code == 200
    assert owner_read.data["read_at"] is not None
    assert sales_client.get(reverse("notification-list"), **headers).data[0]["read_at"] is None

    sales_read = sales_client.post(
        reverse("notification-read", args=[notification.id]),
        {},
        format="json",
        **headers,
    )
    assert sales_read.status_code == 200
    assert sales_read.data["read_at"] is not None
    assert NotificationReadReceipt.objects.filter(notification=notification).count() == 2


@pytest.mark.django_db
def test_public_catalog_events_and_inquiry_are_traceable_and_idempotent(sales_context):
    client, _, organization, product, page = sales_context
    public = APIClient()

    catalog = public.get(reverse("public-catalog", args=[page.public_slug]))
    assert catalog.status_code == 200
    assert catalog.data["products"][0]["id"] == str(product.id)
    index = public.get(reverse("public-catalog-index"))
    assert index.status_code == 200
    assert index.data[0]["slug"] == page.public_slug

    event_id = uuid.uuid4()
    events = {
        "anonymous_id": "browser-session-1",
        "events": [
            {
                "event_id": str(event_id),
                "event_type": "product_view",
                "page_id": str(page.id),
                "product_id": str(product.id),
                "occurred_at": timezone.now().isoformat(),
                "payload": {"source": "catalog"},
            }
        ],
    }
    first_event = public.post(reverse("public-event-batch"), events, format="json")
    replayed_event = public.post(reverse("public-event-batch"), events, format="json")
    assert first_event.status_code == 202
    assert first_event.data["accepted"] == 1
    assert replayed_event.data["accepted"] == 0

    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    analytics = client.get(reverse("share-page-analytics", args=[page.id]), **tenant_header)
    assert analytics.status_code == 200
    assert analytics.data["totals"]["product_view"] == 1
    assert analytics.data["timeline"][0]["product_views"] == 1
    assert analytics.data["top_products"][0]["views"] == 1

    inquiry_payload = {
        "public_slug": page.public_slug,
        "buyer_session_id": first_event.data["buyer_session_id"],
        "contact": {
            "name": "Buyer One",
            "company": "Buyer Company",
            "country": "KR",
            "email": "buyer@example.com",
            "phone": "",
        },
        "items": [
            {
                "product_id": str(product.id),
                "quantity": 300,
                "variant_selection": {"color": "gray"},
                "sample_requested": True,
            }
        ],
        "destination": "Busan",
        "requirements": "Need project logo",
    }
    first = public.post(
        reverse("public-inquiry-create"),
        inquiry_payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="public-inquiry-one",
    )
    replay = public.post(
        reverse("public-inquiry-create"),
        inquiry_payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="public-inquiry-one",
    )
    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == first.data

    inquiries = client.get(reverse("inquiry-list"), **tenant_header)
    assert inquiries.status_code == 200
    assert len(inquiries.data) == 1
    assert inquiries.data[0]["items"][0]["quantity"] == 300
    assert inquiries.data[0]["intent_score"] >= 35


@pytest.mark.django_db
def test_page_and_product_actions_enforce_state_and_tenant(sales_context):
    client, user, organization, product, source_page = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    product.commercial_terms = {
        **product.commercial_terms,
        "_confirmed_fields": ["moq"],
    }
    product.save(update_fields=["commercial_terms", "updated_at"])
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/resume-cover.jpg",
        public_visibility="PRIVATE",
        qa_status="NOT_REQUIRED",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/png",
        storage_key=f"org/{organization.id}/products/{product.id}/resume-cover-processed.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )

    paused = client.post(
        reverse("product-transition", args=[product.id, "pause"]),
        {},
        format="json",
        **tenant_header,
    )
    assert paused.status_code == 200
    assert paused.data["status"] == ProductStatus.PAUSED

    resumed = client.post(
        reverse("product-transition", args=[product.id, "resume"]),
        {},
        format="json",
        **tenant_header,
    )
    assert resumed.status_code == 200
    assert resumed.data["status"] == ProductStatus.ACTIVE

    other = Organization.objects.create(name="Other", slug="other")
    forbidden = client.get(
        reverse("product-detail", args=[product.id]),
        HTTP_X_ORGANIZATION_ID=str(other.id),
    )
    assert forbidden.status_code == 401

    draft_page = client.post(
        reverse("share-page-list"),
        {
            "name": "Targeted page",
            "type": SharePageType.TARGETED,
            "language": organization.default_language,
            "currency": "USD",
            "page_products": [{"product_id": str(product.id), "position": 0}],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="page-create-one",
        **tenant_header,
    )
    assert draft_page.status_code == 201
    published = client.post(
        reverse("share-page-transition", args=[draft_page.data["id"], "publish"]),
        {},
        format="json",
        **tenant_header,
    )
    assert published.status_code == 200
    assert published.data["status"] == SharePageStatus.PUBLISHED

    link = client.post(
        reverse("share-link-list", args=[draft_page.data["id"]]),
        {
            "label": "Protected buyer link",
            "recipient_name": "Test buyer",
            "password": "test-access-password",
            "is_active": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="protected-link-one",
        **tenant_header,
    )
    assert link.status_code == 201
    locked = APIClient().get(reverse("public-targeted-page", args=[link.data["token"]]))
    unlocked = APIClient().get(
        reverse("public-targeted-page", args=[link.data["token"]]),
        HTTP_X_PAGE_PASSWORD="test-access-password",
    )
    assert locked.status_code == 401
    assert unlocked.status_code == 200
    access_token = unlocked.data["access_token"]
    assert "test-access-password" not in access_token

    protected_inquiry = public_inquiry_payload(product, source_page)
    protected_inquiry.pop("public_slug")
    protected_inquiry["share_token"] = link.data["token"]
    bypass = APIClient().post(
        reverse("public-inquiry-create"),
        protected_inquiry,
        format="json",
        HTTP_IDEMPOTENCY_KEY="protected-inquiry-bypass",
    )
    authorized = APIClient().post(
        reverse("public-inquiry-create"),
        protected_inquiry,
        format="json",
        HTTP_IDEMPOTENCY_KEY="protected-inquiry-authorized",
        HTTP_X_PAGE_ACCESS_TOKEN=access_token,
    )
    assert bypass.status_code == 401
    assert authorized.status_code == 201
    invalid_grant = APIClient().post(
        reverse("public-inquiry-create"),
        protected_inquiry,
        format="json",
        HTTP_IDEMPOTENCY_KEY="protected-inquiry-invalid-grant",
        HTTP_X_PAGE_ACCESS_TOKEN="invalid-grant",
    )
    assert invalid_grant.status_code == 401
    with (
        override_settings(SHOWRA_PAGE_ACCESS_TTL_SECONDS=1),
        patch(
            "django.core.signing.time.time",
            return_value=timezone.now().timestamp() + 10,
        ),
    ):
        expired_grant = APIClient().post(
            reverse("public-inquiry-create"),
            protected_inquiry,
            format="json",
            HTTP_IDEMPOTENCY_KEY="protected-inquiry-expired-grant",
            HTTP_X_PAGE_ACCESS_TOKEN=access_token,
        )
    assert expired_grant.status_code == 410
    protected_product = APIClient().get(
        reverse("public-product", args=[draft_page.data["id"], product.id]),
        {"share_token": link.data["token"]},
        HTTP_X_PAGE_ACCESS_TOKEN=access_token,
    )
    protected_event = APIClient().post(
        reverse("public-event-batch"),
        {
            "anonymous_id": "protected-browser",
            "share_token": link.data["token"],
            "access_token": access_token,
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "event_type": "product_view",
                    "page_id": draft_page.data["id"],
                    "product_id": str(product.id),
                    "occurred_at": timezone.now().isoformat(),
                }
            ],
        },
        format="json",
    )
    assert protected_product.status_code == 200
    assert protected_event.status_code == 202
    ShareLink.objects.filter(token=link.data["token"]).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    expired = APIClient().post(
        reverse("public-inquiry-create"),
        protected_inquiry,
        format="json",
        HTTP_IDEMPOTENCY_KEY="protected-inquiry-expired",
        HTTP_X_PAGE_PASSWORD="test-access-password",
    )
    assert expired.status_code == 410


@pytest.mark.django_db
def test_business_write_role_matrix(sales_context):
    owner_client, owner, organization, product, page = sales_context
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    users = {}
    role_users = {}
    for role in (OrganizationRole.VIEWER, OrganizationRole.SALES, OrganizationRole.EDITOR):
        user = User.objects.create_user(username=f"{role.lower()}-matrix")
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
        client = APIClient()
        client.force_authenticate(user)
        users[role] = client
        role_users[role] = user
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Matrix Buyer",
        email="matrix@example.com",
    )
    inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-MATRIX",
        contact=contact,
    )
    private_inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-MATRIX-OWNER",
        contact=contact,
        assigned_to=owner,
    )
    draft_page = SharePage.objects.create(
        organization=organization,
        name="Matrix draft",
        type=SharePageType.PUBLIC_CATALOG,
        public_slug="matrix-draft",
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=draft_page,
        product=product,
    )

    viewer = users[OrganizationRole.VIEWER]
    assert viewer.get(reverse("inquiry-list"), **headers).status_code == 403
    for action in ("pause", "archive"):
        response = viewer.post(
            reverse("product-transition", args=[product.id, action]),
            {},
            format="json",
            **headers,
        )
        assert response.status_code == 403
    generated = viewer.post(
        reverse("product-generate", args=[product.id, "scene"]),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="viewer-generation",
        **headers,
    )
    assert generated.status_code == 403
    assert (
        viewer.post(
            reverse("product-classify", args=[product.id]),
            {},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("job-action", args=[uuid.uuid4(), "cancel"]),
            {},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("integration-list"),
            {"name": "forbidden", "provider": "CSV"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="viewer-integration",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("share-page-transition", args=[draft_page.id, "publish"]),
            {},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("share-page-transition", args=[page.id, "archive"]),
            {},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("inquiry-status", args=[inquiry.id]),
            {"assigned_to_id": owner.id},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("inquiry-note", args=[inquiry.id]),
            {"body": "forbidden"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="viewer-note",
            **headers,
        ).status_code
        == 403
    )
    assert (
        viewer.post(
            reverse("inquiry-activity", args=[inquiry.id]),
            {
                "channel": "EMAIL",
                "result": "forbidden",
                "next_follow_up_at": (timezone.now() + timedelta(days=1)).isoformat(),
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="viewer-activity",
            **headers,
        ).status_code
        == 403
    )

    sales = users[OrganizationRole.SALES]
    sales_list = sales.get(reverse("inquiry-list"), **headers)
    assert sales_list.status_code == 200
    assert str(private_inquiry.id) not in {item["id"] for item in sales_list.data}
    assert (
        sales.get(
            reverse("inquiry-detail", args=[private_inquiry.id]),
            **headers,
        ).status_code
        == 404
    )
    assert (
        sales.post(
            reverse("product-fact", args=[product.id, "name"]),
            {"confirmation_status": "confirmed"},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    sales_page = sales.post(
        reverse("share-page-list"),
        {
            "name": "Sales managed page",
            "type": SharePageType.PUBLIC_CATALOG,
            "public_slug": "sales-managed-page",
            "page_products": [{"product_id": str(product.id)}],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="sales-page",
        **headers,
    )
    assert sales_page.status_code == 201
    forbidden_assignment = sales.post(
        reverse("inquiry-status", args=[inquiry.id]),
        {"assigned_to_id": owner.id},
        format="json",
        **headers,
    )
    assert forbidden_assignment.status_code == 403
    sales_follow_up = sales.post(
        reverse("inquiry-status", args=[inquiry.id]),
        {
            "status": InquiryStatus.ACKNOWLEDGED,
            "assigned_to_id": role_users[OrganizationRole.SALES].id,
            "next_follow_up_at": (timezone.now() + timedelta(days=1)).isoformat(),
        },
        format="json",
        **headers,
    )
    assert sales_follow_up.status_code == 200

    editor = users[OrganizationRole.EDITOR]
    assert editor.get(reverse("inquiry-list"), **headers).status_code == 403
    assert (
        editor.post(
            reverse("share-page-list"),
            {
                "name": "Forbidden editor page",
                "type": SharePageType.PUBLIC_CATALOG,
                "public_slug": "forbidden-editor-page",
                "page_products": [{"product_id": str(product.id)}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="editor-page-forbidden",
            **headers,
        ).status_code
        == 403
    )
    assert (
        editor.post(
            reverse("share-page-transition", args=[draft_page.id, "publish"]),
            {},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        editor.patch(
            reverse("product-detail", args=[product.id]),
            {"description": confirmed("Editor approved description")},
            format="json",
            **headers,
        ).status_code
        == 200
    )
    assert (
        editor.patch(
            reverse("organization-detail", args=[organization.id]),
            {"brand_name": "Forbidden editor brand"},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    assert (
        owner_client.patch(
            reverse("organization-detail", args=[organization.id]),
            {"brand_name": "Owner brand"},
            format="json",
            **headers,
        ).status_code
        == 200
    )
    assert sales.get(reverse("audit-log-list"), **headers).status_code == 403
    assert editor.get(reverse("audit-log-list"), **headers).status_code == 403
    assert owner_client.get(reverse("audit-log-list"), **headers).status_code == 200


@pytest.mark.django_db
def test_new_inquiry_gets_24_hour_first_response_deadline(sales_context):
    _, _, _, product, page = sales_context
    before = timezone.now()

    response = APIClient().post(
        reverse("public-inquiry-create"),
        public_inquiry_payload(product, page),
        format="json",
        HTTP_IDEMPOTENCY_KEY="deadline-inquiry-one",
    )

    assert response.status_code == 201
    inquiry = Inquiry.objects.get(id=response.data["id"])
    assert before + timedelta(hours=24) <= inquiry.first_response_due_at
    assert inquiry.first_response_due_at <= timezone.now() + timedelta(hours=24)


@pytest.mark.django_db
def test_inquiry_deadline_and_public_promise_share_configured_response_hours(sales_context):
    _, _, organization, product, page = sales_context
    organization.business_defaults = {"inquiry_response_hours": 12}
    organization.save(update_fields=["business_defaults", "updated_at"])
    page.configuration = {"response_hours": 6}
    page.save(update_fields=["configuration", "updated_at"])
    before = timezone.now()

    public_page = APIClient().get(reverse("public-catalog", args=[page.public_slug]))
    created = APIClient().post(
        reverse("public-inquiry-create"),
        public_inquiry_payload(product, page, email="six-hours@example.com"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="six-hour-deadline",
    )

    assert public_page.status_code == 200
    assert public_page.data["response_hours"] == 6
    assert public_page.data["configuration"]["response_hours"] == 6
    inquiry = Inquiry.objects.get(id=created.data["id"])
    assert before + timedelta(hours=6) <= inquiry.first_response_due_at
    assert inquiry.first_response_due_at <= timezone.now() + timedelta(hours=6)


@pytest.mark.django_db
def test_inquiry_claim_activity_and_lost_reason_workflow(sales_context):
    client, user, organization, product, page = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    created = APIClient().post(
        reverse("public-inquiry-create"),
        public_inquiry_payload(product, page),
        format="json",
        HTTP_IDEMPOTENCY_KEY="follow-up-inquiry-one",
    )
    inquiry_id = created.data["id"]

    claimed = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {"assigned_to_id": str(user.id)},
        format="json",
        **tenant_header,
    )
    assert claimed.status_code == 200
    assert claimed.data["status"] == InquiryStatus.SUBMITTED
    assert claimed.data["assigned_to_email"] == user.email

    acknowledged_without_schedule = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {"status": InquiryStatus.ACKNOWLEDGED},
        format="json",
        **tenant_header,
    )
    assert acknowledged_without_schedule.status_code == 400
    assert "确认询价时必须安排下次跟进时间" in str(acknowledged_without_schedule.data)

    next_follow_up_at = timezone.now() + timedelta(days=2)
    acknowledged = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {
            "status": InquiryStatus.ACKNOWLEDGED,
            "next_follow_up_at": next_follow_up_at.isoformat(),
        },
        format="json",
        **tenant_header,
    )
    assert acknowledged.status_code == 200
    assert acknowledged.data["acknowledged_at"] is not None

    contacted_at = timezone.now() - timedelta(minutes=5)
    missing_activity_schedule = client.post(
        reverse("inquiry-activity", args=[inquiry_id]),
        {
            "channel": "WHATSAPP",
            "result": "客户确认了采购数量",
            "contacted_at": contacted_at.isoformat(),
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="activity-without-schedule",
        **tenant_header,
    )
    assert missing_activity_schedule.status_code == 400
    assert "必须安排下次跟进时间" in str(missing_activity_schedule.data)

    activity = client.post(
        reverse("inquiry-activity", args=[inquiry_id]),
        {
            "channel": "WHATSAPP",
            "result": "客户确认了采购数量",
            "note": "等待最终交期",
            "contacted_at": contacted_at.isoformat(),
            "next_follow_up_at": next_follow_up_at.isoformat(),
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="activity-one",
        **tenant_header,
    )
    assert activity.status_code == 201
    detail = client.get(reverse("inquiry-detail", args=[inquiry_id]), **tenant_header)
    assert detail.status_code == 200
    assert detail.data["activities"][0]["channel"] == "WHATSAPP"
    assert detail.data["activities"][0]["actor_email"] == user.email
    inquiry = Inquiry.objects.get(id=inquiry_id)
    assert inquiry.last_contacted_at == contacted_at
    assert inquiry.next_follow_up_at == next_follow_up_at

    missing_reason = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {"status": InquiryStatus.LOST},
        format="json",
        **tenant_header,
    )
    assert missing_reason.status_code == 400
    lost = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {"status": InquiryStatus.LOST, "lost_reason": "客户预算取消"},
        format="json",
        **tenant_header,
    )
    assert lost.status_code == 200
    assert lost.data["closed_at"] is not None
    assert lost.data["lost_reason"] == "客户预算取消"
    assert lost.data["next_follow_up_at"] is None


@pytest.mark.django_db
def test_first_activity_auto_acknowledges_and_switches_attention_to_follow_up(sales_context):
    client, _, organization, product, page = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    created = APIClient().post(
        reverse("public-inquiry-create"),
        public_inquiry_payload(product, page, email="auto-ack@example.com"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="auto-ack-inquiry-one",
    )
    inquiry_id = created.data["id"]
    now = timezone.now()
    tomorrow = timezone.make_aware(
        datetime.combine(timezone.localdate() + timedelta(days=1), time.min),
        timezone.get_current_timezone(),
    )
    next_follow_up_at = now + (tomorrow - now) / 2
    Inquiry.objects.filter(id=inquiry_id).update(first_response_due_at=now - timedelta(hours=1))

    activity = client.post(
        reverse("inquiry-activity", args=[inquiry_id]),
        {
            "channel": "PHONE",
            "result": "客户已接听，约定稍后确认规格",
            "contacted_at": now.isoformat(),
            "next_follow_up_at": next_follow_up_at.isoformat(),
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="auto-ack-activity-one",
        **tenant_header,
    )

    assert activity.status_code == 201
    inquiry = Inquiry.objects.get(id=inquiry_id)
    assert inquiry.status == InquiryStatus.ACKNOWLEDGED
    assert inquiry.acknowledged_at == now
    assert inquiry.next_follow_up_at == next_follow_up_at
    assert Lead.objects.get(inquiry=inquiry).status == InquiryStatus.ACKNOWLEDGED
    audit = AuditLog.objects.get(
        organization=organization,
        action="inquiry.activity_created",
        entity_id=inquiry.id,
    )
    assert audit.after["status_before"] == InquiryStatus.SUBMITTED
    assert audit.after["status_after"] == InquiryStatus.ACKNOWLEDGED
    assert audit.after["auto_acknowledged"] is True

    attention = client.get(reverse("inquiry-attention"), **tenant_header)
    assert attention.status_code == 200
    assert str(inquiry.id) not in {item["id"] for item in attention.data["overdue"]}
    assert str(inquiry.id) in {item["id"] for item in attention.data["due_today"]}

    quoting = client.post(
        reverse("inquiry-status", args=[inquiry_id]),
        {"status": InquiryStatus.QUOTING},
        format="json",
        **tenant_header,
    )
    assert quoting.status_code == 200
    another_activity = client.post(
        reverse("inquiry-activity", args=[inquiry_id]),
        {
            "channel": "EMAIL",
            "result": "已发送报价资料",
            "next_follow_up_at": (timezone.now() + timedelta(days=3)).isoformat(),
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="auto-ack-activity-two",
        **tenant_header,
    )
    assert another_activity.status_code == 201
    inquiry.refresh_from_db()
    assert inquiry.status == InquiryStatus.QUOTING


@pytest.mark.django_db
def test_inquiry_attention_groups_due_items_and_isolates_organizations(sales_context):
    client, user, organization, _, _ = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    now = timezone.now()
    tomorrow = timezone.make_aware(
        datetime.combine(
            timezone.localdate() + timedelta(days=1),
            time.min,
        ),
        timezone.get_current_timezone(),
    )
    due_later_today = now + (tomorrow - now) / 2
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Attention Buyer",
        email="attention@example.com",
    )
    overdue = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATTENTION-OVERDUE",
        contact=contact,
        first_response_due_at=now - timedelta(minutes=1),
    )
    due_today = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATTENTION-TODAY",
        contact=contact,
        assigned_to=user,
        first_response_due_at=due_later_today,
    )
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-ATTENTION-CLOSED",
        contact=contact,
        status=InquiryStatus.WON,
        closed_at=now,
        first_response_due_at=now - timedelta(hours=1),
    )
    other = Organization.objects.create(name="Other Attention", slug="other-attention")
    OrganizationMember.objects.create(
        organization=other,
        user=user,
        role=OrganizationRole.OWNER,
    )
    other_contact = BuyerContact.objects.create(
        organization=other,
        name="Other Buyer",
        email="other-attention@example.com",
    )
    other_inquiry = Inquiry.objects.create(
        organization=other,
        number="RFQ-OTHER-OVERDUE",
        contact=other_contact,
        first_response_due_at=now - timedelta(days=1),
    )

    response = client.get(reverse("inquiry-attention"), **tenant_header)

    assert response.status_code == 200
    assert {item["id"] for item in response.data["unassigned"]} == {str(overdue.id)}
    assert {item["id"] for item in response.data["due_today"]} == {str(due_today.id)}
    assert {item["id"] for item in response.data["overdue"]} == {str(overdue.id)}
    all_ids = {item["id"] for group in response.data.values() for item in group}
    assert str(other_inquiry.id) not in all_ids

    isolated_activity = client.post(
        reverse("inquiry-activity", args=[overdue.id]),
        {"channel": "EMAIL", "result": "should not cross tenant"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="cross-tenant-activity",
        HTTP_X_ORGANIZATION_ID=str(other.id),
    )
    assert isolated_activity.status_code == 404


@pytest.mark.django_db
def test_inquiry_attention_orders_every_group_by_effective_deadline(sales_context):
    client, _, organization, _, _ = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    now = timezone.now()
    tomorrow = timezone.make_aware(
        datetime.combine(timezone.localdate() + timedelta(days=1), time.min),
        timezone.get_current_timezone(),
    )
    remaining_today = tomorrow - now
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Deadline Order Buyer",
        email="deadline-order@example.com",
    )
    acknowledged_overdue = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ORDER-ACK-OVERDUE",
        contact=contact,
        status=InquiryStatus.ACKNOWLEDGED,
        acknowledged_at=now,
        first_response_due_at=tomorrow - timedelta(minutes=1),
        next_follow_up_at=now - timedelta(hours=2),
    )
    submitted_overdue = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ORDER-SUBMITTED-OVERDUE",
        contact=contact,
        first_response_due_at=now - timedelta(hours=1),
    )
    acknowledged_due = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ORDER-ACK-DUE",
        contact=contact,
        status=InquiryStatus.ACKNOWLEDGED,
        acknowledged_at=now,
        first_response_due_at=now + remaining_today * 3 / 4,
        next_follow_up_at=now + remaining_today / 4,
    )
    submitted_due = Inquiry.objects.create(
        organization=organization,
        number="RFQ-ORDER-SUBMITTED-DUE",
        contact=contact,
        first_response_due_at=now + remaining_today / 2,
    )

    response = client.get(reverse("inquiry-attention"), **tenant_header)

    assert response.status_code == 200
    assert [item["id"] for item in response.data["overdue"]] == [
        str(acknowledged_overdue.id),
        str(submitted_overdue.id),
    ]
    assert [item["id"] for item in response.data["due_today"]] == [
        str(acknowledged_due.id),
        str(submitted_due.id),
    ]
    assert [item["id"] for item in response.data["unassigned"]] == [
        str(acknowledged_overdue.id),
        str(submitted_overdue.id),
        str(acknowledged_due.id),
        str(submitted_due.id),
    ]


@pytest.mark.django_db
def test_active_follow_up_status_cannot_clear_existing_next_follow_up(sales_context):
    client, _, organization, _, _ = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    now = timezone.now()
    tomorrow = timezone.make_aware(
        datetime.combine(timezone.localdate() + timedelta(days=1), time.min),
        timezone.get_current_timezone(),
    )
    next_follow_up_at = now + (tomorrow - now) / 2
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Protected Schedule Buyer",
        email="protected-schedule@example.com",
    )
    inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-PROTECTED-SCHEDULE",
        contact=contact,
        status=InquiryStatus.QUOTING,
        acknowledged_at=now,
        first_response_due_at=now - timedelta(days=1),
        next_follow_up_at=next_follow_up_at,
    )

    rejected = client.post(
        reverse("inquiry-status", args=[inquiry.id]),
        {"status": InquiryStatus.QUOTING, "next_follow_up_at": None},
        format="json",
        **tenant_header,
    )

    assert rejected.status_code == 400
    assert "必须安排下次跟进时间" in str(rejected.data)
    inquiry.refresh_from_db()
    assert inquiry.next_follow_up_at == next_follow_up_at
    attention = client.get(reverse("inquiry-attention"), **tenant_header)
    assert str(inquiry.id) in {item["id"] for item in attention.data["due_today"]}

    unchanged = client.post(
        reverse("inquiry-status", args=[inquiry.id]),
        {"status": InquiryStatus.QUOTING},
        format="json",
        **tenant_header,
    )
    assert unchanged.status_code == 200
    inquiry.refresh_from_db()
    assert inquiry.next_follow_up_at == next_follow_up_at


@pytest.mark.django_db(transaction=True)
def test_product_generation_dispatches_and_persists_results(sales_context, tmp_path):
    client, _, organization, product, _ = sales_context
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    source_key = f"org/{organization.id}/products/{product.id}/original/source.png"
    source_path = tmp_path / "private" / source_key
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(b"not-decoded-by-the-mock-provider")
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        source_asset_ids=[],
        generated=False,
        qa_status="NOT_REQUIRED",
        mime_type="image/png",
        storage_key=source_key,
    )

    with patch("domains.products.views.process_product_generation.delay") as delay:
        created = client.post(
            reverse("product-generate", args=[product.id, "white-background"]),
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="generate-white-one",
            **tenant_header,
        )
    assert created.status_code == 202
    delay.assert_called_once_with(created.data["id"])

    from django.test import override_settings

    with override_settings(MEDIA_ROOT=tmp_path, SHOWRA_MODEL_PROVIDER="mock"):
        process_product_generation.run(created.data["id"])

    assert Asset.objects.filter(
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        qa_status="NEEDS_REVIEW",
    ).exists()
    assert product.organization.generationjob_set.get(id=created.data["id"]).status == (
        GenerationJobStatus.SUCCEEDED
    )
