from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus
from domains.pages.models import ShareLink, SharePage, SharePageStatus, SharePageType
from domains.transactions.models import Quote, QuoteVersion

User = get_user_model()


def at_local_noon(day):
    return timezone.make_aware(datetime.combine(day, time(hour=12)))


@pytest.fixture
def attribution_context(db):
    owner = User.objects.create_user(username="attribution-owner", email="owner@factory.example")
    organization = Organization.objects.create(name="Attribution Factory", slug="attr-factory")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    page = SharePage.objects.create(
        organization=organization,
        name="秋季展会页面",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=timezone.now(),
    )
    link = ShareLink.objects.create(
        organization=organization,
        page=page,
        source="TRADE_SHOW",
        campaign="autumn-2026",
        owner=owner,
    )
    contact = BuyerContact.objects.create(
        organization=organization,
        name="采购经理",
        company="Buyer Ltd",
        email="buyer@example.com",
    )
    return client, owner, organization, page, link, contact, headers


@pytest.mark.django_db
def test_attribution_snapshot_is_immutable_and_direct_includes_both_forms(
    attribution_context,
):
    client, owner, organization, page, link, contact, headers = attribution_context
    frozen = Inquiry.objects.create(
        organization=organization,
        number="RFQ-SNAPSHOT",
        contact=contact,
        page=page,
        share_link=link,
    )
    direct_page = SharePage.objects.create(
        organization=organization,
        name="直接访问页",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
    )
    direct_link = ShareLink.objects.create(
        organization=organization,
        page=direct_page,
        source="DIRECT",
    )
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-DIRECT-LINK",
        contact=contact,
        page=direct_page,
        share_link=direct_link,
    )
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-DIRECT-NO-LINK",
        contact=contact,
        page=direct_page,
    )

    link.source = "EMAIL"
    link.campaign = "renamed"
    link.owner = None
    link.save(update_fields=["source", "campaign", "owner", "updated_at"])
    page.name = "已改名页面"
    page.save(update_fields=["name", "updated_at"])
    frozen.refresh_from_db()
    assert frozen.attribution_source == "TRADE_SHOW"
    assert frozen.attribution_campaign == "autumn-2026"
    assert frozen.attribution_owner_id == owner.id
    assert frozen.attribution_page_name == "秋季展会页面"

    today = timezone.localdate()
    old_snapshot = client.get(
        reverse("attribution-summary"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "source": "TRADE_SHOW",
            "campaign": "autumn-2026",
            "owner_id": owner.id,
            "page_id": page.id,
            "link_id": link.id,
            "group_by": "page",
        },
        **headers,
    )
    assert old_snapshot.status_code == 200
    assert old_snapshot.data["totals"]["created_inquiries"] == 1
    assert old_snapshot.data["rows"][0]["page_name"] == "秋季展会页面"

    direct = client.get(
        reverse("attribution-summary"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "source": "DIRECT",
        },
        **headers,
    )
    assert direct.status_code == 200
    assert direct.data["totals"]["created_inquiries"] == 2

    unassigned_owner = client.get(
        reverse("attribution-detail"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "metric": "created_inquiries",
            "group_by": "owner",
            "group_key": "unassigned",
        },
        **headers,
    )
    assert unassigned_owner.status_code == 200
    assert unassigned_owner.data["count"] == 2
    assert all(
        row["inquiry"]["attribution"]["owner_id"] is None
        for row in unassigned_owner.data["results"]
    )


@pytest.mark.django_db
def test_period_cohort_cutoff_detail_csv_and_tenant_reconcile(attribution_context):
    client, owner, organization, page, link, contact, headers = attribution_context
    today = timezone.localdate()
    cohort_day = today - timedelta(days=30)
    old_inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-CROSS-PERIOD",
        contact=contact,
        page=page,
        share_link=link,
        status=InquiryStatus.WON,
        closed_at=at_local_noon(today),
    )
    Inquiry.objects.filter(id=old_inquiry.id).update(created_at=at_local_noon(cohort_day))
    old_inquiry.refresh_from_db()
    quote = Quote.objects.create(
        organization=organization,
        inquiry=old_inquiry,
        number="QT-ATTR-1",
        status="ACCEPTED",
        created_by=owner,
    )
    version = QuoteVersion.objects.create(
        organization=organization,
        quote=quote,
        version=1,
        status="ACCEPTED",
        total_amount=Decimal("1234.50"),
        currency="USD",
        buyer_decided_at=at_local_noon(today),
        created_by=owner,
    )
    quote.accepted_version = version
    quote.save(update_fields=["accepted_version", "updated_at"])
    cny_quote = Quote.objects.create(
        organization=organization,
        inquiry=old_inquiry,
        number="QT-ATTR-2",
        status="ACCEPTED",
        created_by=owner,
    )
    cny_version = QuoteVersion.objects.create(
        organization=organization,
        quote=cny_quote,
        version=1,
        status="ACCEPTED",
        total_amount=Decimal("888.00"),
        currency="CNY",
        buyer_decided_at=at_local_noon(today),
        created_by=owner,
    )
    cny_quote.accepted_version = cny_version
    cny_quote.save(update_fields=["accepted_version", "updated_at"])
    too_late = Inquiry.objects.create(
        organization=organization,
        number="RFQ-LATE-WON",
        contact=contact,
        page=page,
        share_link=link,
        status=InquiryStatus.WON,
        closed_at=at_local_noon(cohort_day + timedelta(days=20)),
    )
    Inquiry.objects.filter(id=too_late.id).update(created_at=at_local_noon(cohort_day))

    period = client.get(
        reverse("attribution-summary"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "metric_mode": "period",
            "source": "TRADE_SHOW",
        },
        **headers,
    )
    assert period.status_code == 200
    assert period.data["totals"] == {
        "created_inquiries": 0,
        "created_and_eventually_won": None,
        "cohort_win_rate": None,
        "won_closed": 1,
    }
    assert period.data["authoritative_revenue"]["amounts_by_currency"] == {
        "CNY": "888.00",
        "USD": "1234.50",
    }

    cohort = client.get(
        reverse("attribution-summary"),
        {
            "from": cohort_day.isoformat(),
            "to": cohort_day.isoformat(),
            "metric_mode": "cohort",
            "observation_window_days": 14,
            "source": "TRADE_SHOW",
        },
        **headers,
    )
    assert cohort.status_code == 200
    assert cohort.data["totals"]["created_inquiries"] == 2
    assert cohort.data["totals"]["won_closed"] == 0
    assert cohort.data["totals"]["cohort_win_rate"] == 0.0
    assert cohort.data["range"]["cohort_cutoff_exclusive"] is not None

    detail = client.get(
        reverse("attribution-detail"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "metric_mode": "period",
            "source": "TRADE_SHOW",
            "metric": "accepted_revenue",
            "currency": "USD",
            "page_size": 1,
        },
        **headers,
    )
    assert detail.status_code == 200
    assert detail.data["count"] == 1
    assert detail.data["filters"]["currency"] == "USD"
    row = detail.data["results"][0]
    assert row["inquiry"]["id"] == str(old_inquiry.id)
    assert row["accepted_quote_version"]["id"] == str(version.id)
    assert row["accepted_quote_version"]["total_amount"] == "1234.50"

    exported = client.get(
        reverse("attribution-export"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "metric_mode": "period",
            "source": "TRADE_SHOW",
            "metric": "accepted_revenue",
            "currency": "USD",
        },
        **headers,
    )
    assert exported.status_code == 200
    csv_text = exported.content.decode("utf-8-sig")
    assert str(old_inquiry.id) in csv_text
    assert str(version.id) in csv_text
    assert str(cny_version.id) not in csv_text
    assert "1234.50" in csv_text
    assert exported["X-Showra-Attribution-Currency"] == "USD"

    other_owner = User.objects.create_user(username="other-owner")
    other_org = Organization.objects.create(name="Other Factory", slug="other-attr-factory")
    OrganizationMember.objects.create(
        organization=other_org,
        user=other_owner,
        role=OrganizationRole.OWNER,
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    isolated = other_client.get(
        reverse("attribution-detail"),
        {
            "from": today.isoformat(),
            "to": today.isoformat(),
            "metric_mode": "period",
            "metric": "accepted_revenue",
        },
        HTTP_X_ORGANIZATION_ID=str(other_org.id),
    )
    assert isolated.status_code == 200
    assert isolated.data["count"] == 0
