from datetime import datetime

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus
from domains.pages.models import (
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import Product, ProductAttribute, ProductStatus, ProductVariant

User = get_user_model()


def fact(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


def aware(year, month, day, hour=12):
    return timezone.make_aware(datetime(year, month, day, hour))


def authenticated_client(user, organization):
    client = APIClient()
    client.force_authenticate(user)
    return client, {"HTTP_X_ORGANIZATION_ID": str(organization.id)}


@pytest.mark.django_db
def test_owner_dashboard_uses_business_tables_date_range_and_role_scope():
    organization = Organization.objects.create(name="Dashboard Factory", slug="dashboard-factory")
    owner = User.objects.create_user(username="dashboard-owner", email="owner@example.com")
    sales = User.objects.create_user(username="sales-a", email="sales-a@example.com")
    sales_b = User.objects.create_user(username="sales-b", email="sales-b@example.com")
    viewer = User.objects.create_user(username="dashboard-viewer")
    for user, role in (
        (owner, OrganizationRole.OWNER),
        (sales, OrganizationRole.SALES),
        (sales_b, OrganizationRole.SALES),
        (viewer, OrganizationRole.VIEWER),
    ):
        OrganizationMember.objects.create(organization=organization, user=user, role=role)

    active = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("Active"),
        published_at=aware(2026, 7, 8),
    )
    draft = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.NEEDS_REVIEW,
        name=fact("Draft"),
    )
    old_active = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("Old"),
        published_at=aware(2026, 7, 1),
    )
    Product.objects.filter(id=active.id).update(created_at=aware(2026, 7, 8))
    Product.objects.filter(id=draft.id).update(created_at=aware(2026, 7, 8))
    Product.objects.filter(id=old_active.id).update(created_at=aware(2026, 7, 1))

    page = SharePage.objects.create(
        organization=organization,
        name="Customer A",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=aware(2026, 7, 10),
    )
    old_page = SharePage.objects.create(
        organization=organization,
        name="Old Customer",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=aware(2026, 7, 2),
    )
    SharePage.objects.filter(id=page.id).update(created_at=aware(2026, 7, 8))
    SharePage.objects.filter(id=old_page.id).update(created_at=aware(2026, 7, 1))

    contact = BuyerContact.objects.create(organization=organization, name="Buyer")

    def inquiry(
        number,
        *,
        assignee,
        created,
        due,
        acknowledged=None,
        status_value="SUBMITTED",
        closed=None,
        reason="",
    ):
        item = Inquiry.objects.create(
            organization=organization,
            number=number,
            contact=contact,
            assigned_to=assignee,
            first_response_due_at=due,
            acknowledged_at=acknowledged,
            status=status_value,
            closed_at=closed,
            lost_reason=reason,
        )
        Inquiry.objects.filter(id=item.id).update(created_at=created)
        return item

    inquiry(
        "RFQ-1",
        assignee=sales,
        created=aware(2026, 7, 8),
        due=aware(2026, 7, 9),
        acknowledged=aware(2026, 7, 8, 15),
        status_value=InquiryStatus.WON,
        closed=aware(2026, 7, 10),
    )
    inquiry(
        "RFQ-2",
        assignee=sales_b,
        created=aware(2026, 7, 9),
        due=aware(2026, 7, 10),
        acknowledged=aware(2026, 7, 11),
        status_value=InquiryStatus.LOST,
        closed=aware(2026, 7, 11),
        reason="价格",
    )
    inquiry(
        "RFQ-3",
        assignee=None,
        created=aware(2026, 7, 10),
        due=aware(2026, 7, 11),
    )
    inquiry(
        "RFQ-OLD",
        assignee=sales,
        created=aware(2026, 7, 2),
        due=aware(2026, 7, 3),
        acknowledged=aware(2026, 7, 2, 15),
    )

    owner_client, headers = authenticated_client(owner, organization)
    response = owner_client.get(
        reverse("owner-dashboard-summary"),
        {"from": "2026-07-07", "to": "2026-07-13"},
        **headers,
    )
    assert response.status_code == 200
    assert response.data["scope"] == "ORGANIZATION"
    assert response.data["definitions"]["tracking_events_used"] is False
    metrics = response.data["metrics"]
    assert metrics["products_published"] == 1
    assert metrics["customer_pages"] == {"created": 1, "published": 1}
    assert metrics["new_inquiries"] == 3
    assert metrics["first_response"] == {
        "eligible": 3,
        "on_time": 1,
        "on_time_rate": 33.33,
    }
    assert metrics["outcomes"] == {"won": 1, "lost": 1}
    assert metrics["top_lost_reasons"] == [{"reason": "价格", "count": 1}]
    assert len(metrics["by_assignee"]) == 3

    sales_client, sales_headers = authenticated_client(sales, organization)
    sales_response = sales_client.get(
        reverse("owner-dashboard-summary"),
        {"from": "2026-07-07", "to": "2026-07-13"},
        **sales_headers,
    )
    assert sales_response.status_code == 403

    viewer_client, viewer_headers = authenticated_client(viewer, organization)
    denied = viewer_client.get(reverse("owner-dashboard-summary"), **viewer_headers)
    assert denied.status_code == 403


@pytest.mark.django_db
def test_onboarding_actual_state_cannot_be_forged_and_can_resume():
    organization = Organization.objects.create(name="New Factory", slug="new-factory")
    owner = User.objects.create_user(username="onboarding-owner")
    viewer = User.objects.create_user(username="onboarding-viewer")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    OrganizationMember.objects.create(
        organization=organization, user=viewer, role=OrganizationRole.VIEWER
    )
    owner_client, headers = authenticated_client(owner, organization)
    initial = owner_client.get(reverse("onboarding"), **headers)
    assert initial.status_code == 200
    assert initial.data["completed_steps"] == 0
    assert initial.data["next_step"] == "company_profile"

    forged = owner_client.patch(
        reverse("onboarding"),
        {"step": "product", "status": "COMPLETED"},
        format="json",
        **headers,
    )
    assert forged.status_code == 400

    skipped = owner_client.patch(
        reverse("onboarding"),
        {"step": "page", "status": "SKIPPED"},
        format="json",
        **headers,
    )
    assert skipped.status_code == 200
    page_step = next(step for step in skipped.data["steps"] if step["key"] == "page")
    assert page_step["actual_completed"] is False
    assert page_step["status"] == "SKIPPED"

    viewer_client, viewer_headers = authenticated_client(viewer, organization)
    denied = viewer_client.patch(
        reverse("onboarding"),
        {"step": "product", "status": "SKIPPED"},
        format="json",
        **viewer_headers,
    )
    assert denied.status_code == 403

    Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.DRAFT,
        name={
            "value": None,
            "source_type": "declared",
            "confirmation_status": "unconfirmed",
        },
    )
    empty_draft = owner_client.get(reverse("onboarding"), **headers)
    empty_steps = {step["key"]: step for step in empty_draft.data["steps"]}
    assert empty_steps["product"]["actual_completed"] is False

    real_product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.NEEDS_REVIEW,
        name=fact("First product"),
    )
    ProductAttribute.objects.create(
        organization=organization,
        product=real_product,
        key="import-proof",
        display_name="Import proof",
        value="yes",
        source_type="imported",
        confidence=1,
        confirmation_status="unconfirmed",
    )
    SharePage.objects.create(
        organization=organization,
        name="First page",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=timezone.now(),
    )
    contact = BuyerContact.objects.create(organization=organization, name="Test Buyer")
    Inquiry.objects.create(organization=organization, number="RFQ-TEST", contact=contact)
    actual = owner_client.get(reverse("onboarding"), **headers)
    steps = {step["key"]: step for step in actual.data["steps"]}
    assert steps["product"]["actual_completed"] is True
    assert steps["page"]["actual_completed"] is True
    assert steps["page"]["status"] == "COMPLETED"
    assert steps["test_inquiry"]["actual_completed"] is True


@pytest.mark.django_db
def test_public_page_commercial_policy_intersects_confirmed_fields_and_overrides():
    organization = Organization.objects.create(name="Policy Factory", slug="policy-factory")
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("Policy product"),
        model_number=fact("P-1"),
        description=fact("Confirmed"),
        selling_points=["Fast"],
        certifications=[{"name": "CE"}],
        commercial_terms={
            "price": "20.00",
            "moq": 100,
            "lead_time_days": 7,
            "trade_terms": "FOB",
            "currency": "USD",
            "_confirmed_fields": [
                "price",
                "moq",
                "lead_time_days",
                "trade_terms",
                "currency",
                "selling_points",
                "certifications",
                "variant_options",
            ],
        },
        published_at=timezone.now(),
    )
    ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="P-1-A",
        option_values={"color": "black"},
        price="20.00",
        moq=100,
        currency="USD",
        lead_time_days=7,
    )
    page = SharePage.objects.create(
        organization=organization,
        name="Policy page",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="policy-page",
        configuration={
            "visible_commercial_fields": ["moq", "inventory", "certifications"],
            "response_hours": 12,
        },
        published_at=timezone.now(),
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
        recipient_override={
            "display_name": "Customer model",
            "price": "19.00",
            "moq": 80,
            "lead_time_days": 5,
            "internal_note": "must never leave server",
        },
    )
    public = APIClient()
    response = public.get(reverse("public-catalog", args=[page.public_slug]))
    assert response.status_code == 200
    public_product = response.data["products"][0]
    assert public_product["commercial_terms"] == {"moq": 100}
    assert public_product["selling_points"] == []
    assert public_product["certifications"] == [{"name": "CE"}]
    assert public_product["variants"][0] == {
        "id": str(product.variants.get().id),
        "sku": "P-1-A",
        "option_values": {},
        "moq": 100,
    }
    assert public_product["recipient_override"] == {
        "display_name": "Customer model",
        "moq": 80,
    }
    assert "inventory" in public_product
    assert response.data["configuration"]["visible_commercial_fields"] == [
        "moq",
        "inventory",
        "certifications",
    ]

    detail = public.get(reverse("public-product", args=[page.id, product.id]))
    assert detail.status_code == 200
    assert detail.data["commercial_terms"] == {"moq": 100}


@pytest.mark.django_db
def test_page_configuration_and_recipient_override_are_validated():
    organization = Organization.objects.create(name="Validation Factory", slug="validation-factory")
    owner = User.objects.create_user(username="policy-owner")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("Validated product"),
    )
    client, headers = authenticated_client(owner, organization)
    invalid = client.post(
        reverse("share-page-list"),
        {
            "name": "Invalid policy",
            "type": SharePageType.TARGETED,
            "configuration": {
                "response_hours": 0,
                "visible_commercial_fields": ["internal_cost"],
            },
            "page_products": [
                {
                    "product_id": str(product.id),
                    "recipient_override": {"internal_note": "secret"},
                }
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="invalid-policy-page",
        **headers,
    )
    assert invalid.status_code == 400
