from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus
from domains.integrations.models import (
    ExternalSystemConnection,
    InventoryAlert,
    InventoryAlertRule,
    InventoryAlertType,
)
from domains.products.models import Product, ProductStatus, ProductVariant
from domains.transactions.models import (
    ApprovalRequest,
    ExternalOrder,
    OrchestrationStep,
    Quote,
    QuoteVersion,
)

User = get_user_model()


def authenticated_client(user, organization):
    client = APIClient()
    client.force_authenticate(user)
    return client, {"HTTP_X_ORGANIZATION_ID": str(organization.id)}


def make_inquiry(
    organization,
    contact,
    number,
    *,
    created_at,
    due_at,
    assigned_to=None,
    status=InquiryStatus.SUBMITTED,
):
    inquiry = Inquiry.objects.create(
        organization=organization,
        contact=contact,
        number=number,
        status=status,
        assigned_to=assigned_to,
        first_response_due_at=due_at,
    )
    Inquiry.objects.filter(id=inquiry.id).update(created_at=created_at, updated_at=created_at)
    inquiry.refresh_from_db()
    return inquiry


def make_quote(
    organization,
    inquiry,
    actor,
    number,
    *,
    currency,
    total,
    status,
    sent_at=None,
    accepted_at=None,
):
    quote = Quote.objects.create(
        organization=organization,
        inquiry=inquiry,
        number=number,
        status=status,
        created_by=actor,
    )
    version = QuoteVersion.objects.create(
        organization=organization,
        quote=quote,
        version=1,
        status=status,
        currency=currency,
        total_amount=Decimal(total),
        sent_at=sent_at,
        buyer_decided_at=accepted_at,
        created_by=actor,
    )
    if accepted_at:
        quote.accepted_version = version
        quote.save(update_fields=["accepted_version", "updated_at"])
    return quote, version


@pytest.mark.django_db
def test_owner_command_center_contract_totals_sorting_and_safe_labels():
    organization = Organization.objects.create(name="Owner Factory", slug="owner-command")
    owner = User.objects.create_user(username="owner-command", email="owner@example.com")
    sales = User.objects.create_user(
        username="sales-command",
        email="sales@example.com",
        first_name="林",
        last_name="晨",
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=sales,
        role=OrganizationRole.SALES,
    )
    contact = BuyerContact.objects.create(
        organization=organization,
        name="采购负责人",
        company="客户工厂",
    )
    as_of = datetime(2026, 8, 15, 12, tzinfo=UTC)

    overdue = make_inquiry(
        organization,
        contact,
        "RFQ-OVERDUE",
        created_at=as_of - timedelta(days=4),
        due_at=as_of - timedelta(days=2),
        assigned_to=sales,
    )
    unassigned = make_inquiry(
        organization,
        contact,
        "RFQ-UNASSIGNED",
        created_at=as_of - timedelta(days=1),
        due_at=as_of + timedelta(hours=2),
    )
    order_inquiry = make_inquiry(
        organization,
        contact,
        "RFQ-ORDER",
        created_at=as_of - timedelta(days=3),
        due_at=as_of + timedelta(days=1),
        assigned_to=sales,
        status=InquiryStatus.WON,
    )
    euro_inquiry = make_inquiry(
        organization,
        contact,
        "RFQ-EUR",
        created_at=as_of - timedelta(days=2),
        due_at=as_of + timedelta(days=1),
        assigned_to=sales,
        status=InquiryStatus.WON,
    )
    spam = make_inquiry(
        organization,
        contact,
        "RFQ-SPAM",
        created_at=as_of - timedelta(days=2),
        due_at=as_of - timedelta(days=1),
        status=InquiryStatus.SPAM,
    )

    approval_quote, approval_version = make_quote(
        organization,
        overdue,
        owner,
        "QT-APPROVAL",
        currency="usd",
        total="60.00",
        status="PENDING_APPROVAL",
    )
    approval = ApprovalRequest.objects.create(
        organization=organization,
        version=approval_version,
        submitted_by=sales,
        status="PENDING",
        reasons=["AMOUNT_THRESHOLD"],
    )
    ApprovalRequest.objects.filter(id=approval.id).update(created_at=as_of - timedelta(days=2))

    usd_quote, usd_version = make_quote(
        organization,
        order_inquiry,
        owner,
        "QT-USD",
        currency="USD",
        total="120.00",
        status="ACCEPTED",
        sent_at=as_of - timedelta(days=2),
        accepted_at=as_of - timedelta(days=1),
    )
    order = ExternalOrder.objects.create(
        organization=organization,
        version=usd_version,
        external_id="",
        idempotency_key="owner-command-order",
    )
    ExternalOrder.objects.filter(id=order.id).update(created_at=as_of - timedelta(days=1))
    OrchestrationStep.objects.create(
        organization=organization,
        version=usd_version,
        step="CARRIER_CREATE",
        status="FAILED",
        last_error="provider unavailable",
    )
    make_quote(
        organization,
        euro_inquiry,
        owner,
        "QT-EUR",
        currency="eur",
        total="80.00",
        status="ACCEPTED",
        sent_at=as_of - timedelta(days=1),
        accepted_at=as_of - timedelta(hours=2),
    )

    spam_quote, spam_version = make_quote(
        organization,
        spam,
        owner,
        "QT-SPAM",
        currency="USD",
        total="999.00",
        status="ACCEPTED",
        sent_at=as_of - timedelta(days=1),
        accepted_at=as_of - timedelta(hours=1),
    )
    spam_order = ExternalOrder.objects.create(
        organization=organization,
        version=spam_version,
        external_id="spam-order",
        idempotency_key="owner-command-spam-order",
    )
    OrchestrationStep.objects.create(
        organization=organization,
        version=spam_version,
        step="ORDER_CREATE",
        status="FAILED",
    )

    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name={"value": "电机", "confirmation_status": "confirmed"},
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="MOTOR-A",
    )
    connection_item = ExternalSystemConnection.objects.create(
        organization=organization,
        name="Owner WMS",
        provider_key="fixture_wms",
        kind="WMS",
    )
    stale_rule = InventoryAlertRule.objects.create(
        organization=organization,
        name="库存数据超过一小时未更新",
        type=InventoryAlertType.STALE,
        connection=connection_item,
    )
    alert = InventoryAlert.objects.create(
        organization=organization,
        rule=stale_rule,
        connection=connection_item,
        variant=variant,
        dedupe_key="owner-stale",
        opened_at=as_of - timedelta(hours=3),
        assigned_to=sales,
    )
    InventoryAlert.objects.create(
        organization=organization,
        rule=stale_rule,
        connection=connection_item,
        dedupe_key="owner-stale-acknowledged",
        opened_at=as_of - timedelta(hours=4),
        acknowledged_at=as_of - timedelta(hours=1),
    )

    client, headers = authenticated_client(owner, organization)
    with patch("domains.dashboard.views.timezone.now", return_value=as_of):
        response = client.get(reverse("owner-command-center"), **headers)

    assert response.status_code == 200
    assert response.data["as_of"] == as_of.isoformat()
    assert response.data["range"] == {
        "from": "2026-08-01",
        "to": "2026-08-15",
        "timezone": "Asia/Shanghai",
    }
    assert response.data["freshness"] == {
        "status": "LIVE",
        "checked_at": as_of.isoformat(),
    }
    assert response.data["totals"] == {
        "pending_approvals": 1,
        "overdue_inquiries": 1,
        "unassigned_inquiries": 1,
        "exception_orders": 1,
        "open_inventory_alerts": 1,
        "new_inquiries": 4,
        "quotes_sent": 2,
        "orders_created": 1,
        "accepted_quote_amounts_by_currency": {"EUR": "80.00", "USD": "120.00"},
    }

    actions = response.data["action_items"]
    assert len(actions) == 5
    assert [item["type"] for item in actions] == [
        "ORDER_EXCEPTION",
        "INQUIRY_OVERDUE",
        "APPROVAL",
        "INQUIRY_UNASSIGNED",
        "INVENTORY_ALERT",
    ]
    expected_keys = {
        "id",
        "type",
        "severity",
        "title",
        "summary",
        "amounts",
        "owner",
        "due_at",
        "action_url",
        "action_label",
    }
    assert all(set(item) == expected_keys for item in actions)
    assert actions[0]["title"] == f"订单 {usd_quote.number} 履约异常"
    assert actions[0]["summary"] == "履约环节失败，需要人工处理。"
    assert "FAILED" not in str(actions[0])
    assert actions[0]["amounts"] == [{"currency": "USD", "value": "120.00"}]
    assert actions[0]["action_url"] == f"/orders/{order.id}"
    assert actions[1]["due_at"] == (as_of - timedelta(days=2)).isoformat()
    assert actions[2]["amounts"] == [{"currency": "USD", "value": "60.00"}]
    assert actions[2]["owner"] == {
        "id": str(sales.id),
        "name": "林 晨",
        "email": "sales@example.com",
    }
    assert actions[3]["id"] == str(unassigned.id)
    assert actions[4]["id"] == str(alert.id)
    assert actions[4]["action_url"] == "/inventory"
    assert "规格 MOTOR-A" in actions[4]["summary"]
    assert "SKU" not in str(actions)
    assert str(spam_quote.id) not in str(response.data)
    assert str(spam_order.id) not in str(response.data)
    assert approval_quote.number in actions[2]["title"]


@pytest.mark.django_db
def test_owner_command_center_permission_matrix_and_url():
    organization = Organization.objects.create(name="Role Factory", slug="owner-command-roles")
    expected_by_role = {
        OrganizationRole.OWNER: 200,
        OrganizationRole.ADMIN: 200,
        OrganizationRole.SALES: 403,
        OrganizationRole.EDITOR: 403,
        OrganizationRole.VIEWER: 403,
        OrganizationRole.PLATFORM_OPERATOR: 403,
    }
    assert reverse("owner-command-center") == "/api/v1/dashboard/owner-command-center"
    for index, (role, expected) in enumerate(expected_by_role.items()):
        user = User.objects.create_user(username=f"command-role-{index}")
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
        client, headers = authenticated_client(user, organization)
        response = client.get(reverse("owner-command-center"), **headers)
        assert response.status_code == expected


@pytest.mark.django_db
def test_owner_command_center_uses_organization_timezone_month_boundary():
    organization = Organization.objects.create(name="Timezone Factory", slug="owner-command-tz")
    owner = User.objects.create_user(username="owner-command-tz")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    contact = BuyerContact.objects.create(organization=organization, name="Buyer")
    as_of = datetime(2026, 7, 31, 16, 30, tzinfo=UTC)  # 2026-08-01 00:30 in Shanghai.
    make_inquiry(
        organization,
        contact,
        "RFQ-AUGUST",
        created_at=datetime(2026, 7, 31, 16, 10, tzinfo=UTC),
        due_at=as_of + timedelta(days=1),
        assigned_to=owner,
        status=InquiryStatus.WON,
    )
    make_inquiry(
        organization,
        contact,
        "RFQ-JULY",
        created_at=datetime(2026, 7, 31, 15, 50, tzinfo=UTC),
        due_at=as_of + timedelta(days=1),
        assigned_to=owner,
        status=InquiryStatus.WON,
    )
    client, headers = authenticated_client(owner, organization)
    with (
        timezone.override(ZoneInfo("Asia/Shanghai")),
        patch("domains.dashboard.views.timezone.now", return_value=as_of),
    ):
        response = client.get(reverse("owner-command-center"), **headers)

    assert response.status_code == 200
    assert response.data["range"] == {
        "from": "2026-08-01",
        "to": "2026-08-01",
        "timezone": "Asia/Shanghai",
    }
    assert response.data["totals"]["new_inquiries"] == 1


@pytest.mark.django_db
def test_owner_command_center_does_not_double_count_overdue_unassigned_inquiries():
    organization = Organization.objects.create(name="Dedupe Factory", slug="owner-command-dedupe")
    owner = User.objects.create_user(username="owner-command-dedupe")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    contact = BuyerContact.objects.create(organization=organization, name="Buyer")
    as_of = datetime(2026, 8, 15, 12, tzinfo=UTC)
    overdue = make_inquiry(
        organization,
        contact,
        "RFQ-DEDUPE-OVERDUE",
        created_at=as_of - timedelta(days=2),
        due_at=as_of - timedelta(hours=1),
    )
    future = make_inquiry(
        organization,
        contact,
        "RFQ-DEDUPE-FUTURE",
        created_at=as_of - timedelta(days=1),
        due_at=as_of + timedelta(hours=1),
    )
    client, headers = authenticated_client(owner, organization)
    with patch("domains.dashboard.views.timezone.now", return_value=as_of):
        response = client.get(reverse("owner-command-center"), **headers)

    assert response.status_code == 200
    assert response.data["totals"]["overdue_inquiries"] == 1
    assert response.data["totals"]["unassigned_inquiries"] == 1
    assert [(item["id"], item["type"]) for item in response.data["action_items"]] == [
        (str(overdue.id), "INQUIRY_OVERDUE"),
        (str(future.id), "INQUIRY_UNASSIGNED"),
    ]


@pytest.mark.django_db
def test_owner_command_center_is_tenant_isolated_and_empty_safe():
    first = Organization.objects.create(name="First Factory", slug="owner-command-first")
    second = Organization.objects.create(name="Second Factory", slug="owner-command-second")
    first_owner = User.objects.create_user(username="owner-command-first")
    second_owner = User.objects.create_user(username="owner-command-second")
    OrganizationMember.objects.create(
        organization=first,
        user=first_owner,
        role=OrganizationRole.OWNER,
    )
    OrganizationMember.objects.create(
        organization=second,
        user=second_owner,
        role=OrganizationRole.OWNER,
    )
    contact = BuyerContact.objects.create(organization=first, name="First Buyer")
    now = timezone.now()
    make_inquiry(
        first,
        contact,
        "RFQ-FIRST",
        created_at=now - timedelta(minutes=1),
        due_at=now + timedelta(days=1),
        assigned_to=first_owner,
    )

    second_client, second_headers = authenticated_client(second_owner, second)
    response = second_client.get(reverse("owner-command-center"), **second_headers)
    assert response.status_code == 200
    assert response.data["totals"] == {
        "pending_approvals": 0,
        "overdue_inquiries": 0,
        "unassigned_inquiries": 0,
        "exception_orders": 0,
        "open_inventory_alerts": 0,
        "new_inquiries": 0,
        "quotes_sent": 0,
        "orders_created": 0,
        "accepted_quote_amounts_by_currency": {},
    }
    assert response.data["action_items"] == []
    assert (
        second_client.get(
            reverse("owner-command-center"),
            HTTP_X_ORGANIZATION_ID=str(first.id),
        ).status_code
        == 401
    )


@pytest.mark.django_db
def test_owner_command_center_query_count_is_bounded_by_action_limit():
    organization = Organization.objects.create(name="Scale Factory", slug="owner-command-scale")
    owner = User.objects.create_user(username="owner-command-scale")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    contact = BuyerContact.objects.create(organization=organization, name="Scale Buyer")
    now = timezone.now()
    for index in range(30):
        make_inquiry(
            organization,
            contact,
            f"RFQ-SCALE-{index:03d}",
            created_at=now - timedelta(minutes=index + 1),
            due_at=now - timedelta(hours=index + 1),
            assigned_to=owner,
        )
    client, headers = authenticated_client(owner, organization)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("owner-command-center"), **headers)

    assert response.status_code == 200
    assert response.data["totals"]["overdue_inquiries"] == 30
    assert len(response.data["action_items"]) == 5
    assert len(queries) <= 20
