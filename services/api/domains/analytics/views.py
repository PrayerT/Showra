from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import Notification
from domains.pages.access import (
    AccessGrantExpired,
    AccessGrantInvalid,
    password_is_valid,
    public_page_state,
    validate_access_grant,
)
from domains.pages.growth_pages import is_controlled_private_growth_page
from domains.pages.models import ShareLink, SharePage, SharePageType
from domains.products.models import Product, ProductStatus

from .models import BuyerSession, TrackingEvent
from .serializers import TrackingBatchSerializer
from .services import score_session


class PublicEventBatchView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = TrackingBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        page_id = data["events"][0]["page_id"]
        page = get_object_or_404(SharePage, id=page_id)
        if is_controlled_private_growth_page(page):
            return Response(
                {"accepted": 0, "tracking_level": "OFF"}, status=status.HTTP_202_ACCEPTED
            )
        state = public_page_state(page)
        if state:
            return Response(
                {"state": state},
                status=status.HTTP_410_GONE if state == "expired" else status.HTTP_423_LOCKED,
            )
        if page.tracking_level == "OFF":
            return Response(
                {"accepted": 0, "tracking_level": "OFF"}, status=status.HTTP_202_ACCEPTED
            )
        share_link = None
        if data.get("share_token"):
            share_link = ShareLink.objects.filter(token=data["share_token"], page=page).first()
        if page.type != SharePageType.PUBLIC_CATALOG:
            if share_link is None or public_page_state(page, link=share_link):
                return Response({"state": "expired"}, status=status.HTTP_410_GONE)
            access_token = request.headers.get("X-Page-Access-Token", "") or data.get(
                "access_token", ""
            )
            if access_token:
                try:
                    validate_access_grant(access_token, link=share_link)
                except AccessGrantExpired:
                    return Response({"state": "access_expired"}, status=status.HTTP_410_GONE)
                except AccessGrantInvalid:
                    return Response(
                        {"state": "invalid_access"}, status=status.HTTP_401_UNAUTHORIZED
                    )
            elif not password_is_valid(
                share_link,
                request.headers.get("X-Page-Password", "") or data.get("page_password", ""),
            ):
                return Response(
                    {"state": "password_required"},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
        context_key = BuyerSession.context_key(share_link)
        session, _ = BuyerSession.objects.get_or_create(
            organization=page.organization,
            page=page,
            anonymous_id=data["anonymous_id"],
            attribution_context_key=context_key,
            defaults={
                "share_link": share_link,
                "identity_level": "KNOWN_RECIPIENT_LINK" if share_link else "ANONYMOUS_SESSION",
            },
        )
        created = 0
        with transaction.atomic():
            for event in data["events"]:
                product = None
                if event.get("product_id"):
                    product = Product.objects.filter(
                        id=event["product_id"],
                        organization=page.organization,
                        status=ProductStatus.ACTIVE,
                        share_page_entries__page=page,
                        share_page_entries__is_visible=True,
                    ).first()
                    if product is None:
                        continue
                _, was_created = TrackingEvent.objects.get_or_create(
                    organization=page.organization,
                    event_id=event["event_id"],
                    defaults={
                        "session": session,
                        "page": page,
                        "product": product,
                        "event_type": event["event_type"],
                        "payload": event.get("payload", {}),
                        "occurred_at": event["occurred_at"],
                    },
                )
                created += int(was_created)
            session.last_seen_at = timezone.now()
            session.save(update_fields=["last_seen_at", "updated_at"])
        score, summary = score_session(session)
        if any(event["event_type"] == "document_download" for event in data["events"]):
            Notification.objects.get_or_create(
                organization=page.organization,
                type="IMPORTANT_DOWNLOAD",
                entity_type="BuyerSession",
                entity_id=session.id,
                defaults={
                    "title": "买家下载了重要文件",
                    "message": "买家查看或下载了目录/认证文件，可结合其他行为评估意向。",
                    "action_url": "/inquiries",
                },
            )
        if (
            score >= 70
            and not Notification.objects.filter(
                organization=page.organization,
                type="HIGH_INTENT",
                entity_type="BuyerSession",
                entity_id=session.id,
            ).exists()
        ):
            Notification.objects.create(
                organization=page.organization,
                type="HIGH_INTENT",
                title="检测到高意向买家会话",
                message="买家产生了多项强意向行为，建议销售优先查看。",
                entity_type="BuyerSession",
                entity_id=session.id,
                action_url="/inquiries",
            )
        return Response(
            {
                "accepted": created,
                "buyer_session_id": str(session.id),
                "intent_score": score,
                "signal_summary": summary,
            },
            status=status.HTTP_202_ACCEPTED,
        )
