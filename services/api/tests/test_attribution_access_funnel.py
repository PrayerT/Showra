import uuid

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.analytics.models import BuyerSession, TrackingEvent
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus
from domains.pages.models import ShareLink, SharePage, SharePageStatus, SharePageType

User = get_user_model()


@pytest.mark.django_db
def test_access_funnel_freezes_dimensions_splits_link_context_and_reconciles_csv():
    owner = User.objects.create_user(username="funnel-owner", email="owner@funnel.test")
    organization = Organization.objects.create(name="Funnel Factory", slug="funnel-factory")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    page = SharePage.objects.create(
        organization=organization,
        name="原始客户页",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=timezone.now(),
    )
    first_link = ShareLink.objects.create(
        organization=organization,
        page=page,
        source="TRADE_SHOW",
        campaign="booth-a",
        owner=owner,
    )
    second_link = ShareLink.objects.create(
        organization=organization,
        page=page,
        source="EMAIL",
        campaign="follow-up",
        owner=owner,
    )
    now = timezone.now()
    event_ids = [uuid.uuid4() for _ in range(4)]
    first_payload = {
        "anonymous_id": "same-browser",
        "share_token": first_link.token,
        "events": [
            {
                "event_id": str(event_ids[0]),
                "event_type": "page_view",
                "page_id": str(page.id),
                "occurred_at": now.isoformat(),
            },
            {
                "event_id": str(event_ids[1]),
                "event_type": "product_view",
                "page_id": str(page.id),
                "occurred_at": now.isoformat(),
            },
            {
                "event_id": str(event_ids[2]),
                "event_type": "inquiry_cart_add",
                "page_id": str(page.id),
                "occurred_at": now.isoformat(),
            },
        ],
    }
    public = APIClient()
    first = public.post(reverse("public-event-batch"), first_payload, format="json")
    replay = public.post(reverse("public-event-batch"), first_payload, format="json")
    second = public.post(
        reverse("public-event-batch"),
        {
            "anonymous_id": "same-browser",
            "share_token": second_link.token,
            "events": [
                {
                    "event_id": str(event_ids[3]),
                    "event_type": "page_view",
                    "page_id": str(page.id),
                    "occurred_at": now.isoformat(),
                }
            ],
        },
        format="json",
    )
    assert first.status_code == replay.status_code == second.status_code == 202
    assert first.data["accepted"] == 3
    assert replay.data["accepted"] == 0
    assert second.data["accepted"] == 1
    assert first.data["buyer_session_id"] != second.data["buyer_session_id"]
    assert BuyerSession.objects.filter(anonymous_id="same-browser", page=page).count() == 2
    assert TrackingEvent.objects.filter(organization=organization).count() == 4

    first_link.source = "SOCIAL"
    first_link.campaign = "mutated"
    first_link.owner = None
    first_link.save(update_fields=["source", "campaign", "owner", "updated_at"])
    page.name = "后来改名"
    page.save(update_fields=["name", "updated_at"])
    first_link.delete()
    frozen = BuyerSession.objects.get(id=first.data["buyer_session_id"])
    assert frozen.share_link_id is None
    assert frozen.attribution_source == "TRADE_SHOW"
    assert frozen.attribution_campaign == "booth-a"
    assert frozen.attribution_page_name == "原始客户页"
    assert frozen.attribution_owner_id == owner.id

    contact = BuyerContact.objects.create(organization=organization, name="Buyer")
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-GOOD",
        contact=contact,
        page=page,
    )
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-SPAM",
        contact=contact,
        page=page,
        status=InquiryStatus.SPAM,
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    day = timezone.localdate().isoformat()
    summary = client.get(
        reverse("attribution-summary"),
        {
            "from": day,
            "to": day,
            "metric_mode": "period",
            "source": "TRADE_SHOW",
            "campaign": "booth-a",
            "owner_id": owner.id,
            "page_id": page.id,
            "link_id": frozen.attribution_link_id,
            "group_by": "source",
        },
        **headers,
    )
    assert summary.status_code == 200
    assert summary.data["access_funnel"] == {
        "attributed_sessions": 1,
        "page_views": 1,
        "product_views": 1,
        "cart_adds": 1,
    }
    assert summary.data["rows"][0]["source"] == "TRADE_SHOW"

    all_sources = client.get(
        reverse("attribution-summary"),
        {"from": day, "to": day, "metric_mode": "period", "group_by": "source"},
        **headers,
    )
    assert all_sources.data["access_funnel"]["attributed_sessions"] == 2
    assert all_sources.data["access_funnel"]["page_views"] == 2
    assert all_sources.data["totals"]["created_inquiries"] == 1

    detail = client.get(
        reverse("attribution-detail"),
        {
            "from": day,
            "to": day,
            "metric_mode": "period",
            "metric": "page_views",
            "group_by": "source",
            "group_key": "TRADE_SHOW",
        },
        **headers,
    )
    assert detail.status_code == 200
    assert detail.data["count"] == 1
    assert detail.data["results"][0]["tracking_event"]["event_id"] == str(event_ids[0])

    exported = client.get(
        reverse("attribution-export"),
        {
            "from": day,
            "to": day,
            "metric_mode": "period",
            "metric": "page_views",
            "group_by": "source",
            "group_key": "TRADE_SHOW",
        },
        **headers,
    )
    csv_text = exported.content.decode("utf-8-sig")
    assert exported.status_code == 200
    assert str(event_ids[0]) in csv_text
    assert str(event_ids[3]) not in csv_text

    other_owner = User.objects.create_user(username="other-funnel-owner")
    other_org = Organization.objects.create(name="Other Funnel", slug="other-funnel")
    OrganizationMember.objects.create(
        organization=other_org, user=other_owner, role=OrganizationRole.OWNER
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    isolated = other_client.get(
        reverse("attribution-detail"),
        {"from": day, "to": day, "metric_mode": "period", "metric": "page_views"},
        HTTP_X_ORGANIZATION_ID=str(other_org.id),
    )
    assert isolated.status_code == 200
    assert isolated.data["count"] == 0


@pytest.mark.django_db
def test_direct_session_context_is_stable_and_event_ids_are_tenant_scoped():
    event_id = uuid.uuid4()
    for suffix in ("a", "b"):
        organization = Organization.objects.create(name=f"Direct {suffix}", slug=f"direct-{suffix}")
        page = SharePage.objects.create(
            organization=organization,
            name="Direct",
            type=SharePageType.PUBLIC_CATALOG,
            status=SharePageStatus.PUBLISHED,
            public_slug=f"direct-{suffix}",
            published_at=timezone.now(),
        )
        payload = {
            "anonymous_id": "direct-browser",
            "events": [
                {
                    "event_id": str(event_id),
                    "event_type": "page_view",
                    "page_id": str(page.id),
                    "occurred_at": timezone.now().isoformat(),
                }
            ],
        }
        first = APIClient().post(reverse("public-event-batch"), payload, format="json")
        second = APIClient().post(reverse("public-event-batch"), payload, format="json")
        assert first.data["accepted"] == 1
        assert second.data["accepted"] == 0
        session = BuyerSession.objects.get(organization=organization)
        assert session.attribution_context_key == "DIRECT"
        assert session.attribution_source == "DIRECT"
    assert TrackingEvent.objects.filter(event_id=event_id).count() == 2
