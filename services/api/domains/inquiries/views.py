import secrets
from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Case, DateTimeField, F, Q, When
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog, Notification
from domains.analytics.models import BuyerSession
from domains.analytics.services import score_session
from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe
from domains.common.state_machine import InvalidStateTransition
from domains.pages.access import (
    AccessGrantExpired,
    AccessGrantInvalid,
    password_is_valid,
    public_page_state,
    response_hours_for_page,
    validate_access_grant,
)
from domains.pages.models import ShareLink, SharePage, SharePageType
from domains.products.models import Product, ProductStatus, ProductVariant

from .models import BuyerContact, Inquiry, InquiryItem, InquiryNote, Lead
from .serializers import (
    InquiryActivitySerializer,
    InquiryNoteSerializer,
    InquirySerializer,
    InquiryStatusSerializer,
    LeadSerializer,
    PublicInquirySerializer,
)
from .state_machines import INQUIRY_STATE_MACHINE

User = get_user_model()
INQUIRY_WRITE_ROLES = {"OWNER", "ADMIN", "SALES"}
INQUIRY_READ_ROLES = INQUIRY_WRITE_ROLES


def _inquiry_queryset(organization):
    return (
        Inquiry.objects.filter(organization=organization)
        .select_related("contact", "page", "share_link", "assigned_to")
        .prefetch_related(
            "items__product__attributes",
            "items__product__variants",
            "items__product__assets",
            "items__product__localizations",
            "notes__author",
            "activities__actor",
            "transaction_events__actor",
            "quotes__accepted_version",
        )
    )


def _visible_inquiry_queryset(request):
    inquiries = _inquiry_queryset(request.organization)
    if request.organization_membership.role == "SALES":
        inquiries = inquiries.filter(Q(assigned_to=request.user) | Q(assigned_to__isnull=True))
    return inquiries


class PublicInquiryCreateView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = PublicInquirySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        page = None
        link = None
        if data.get("share_token"):
            link = get_object_or_404(ShareLink, token=data["share_token"])
            page = link.page
        elif data.get("public_slug"):
            page = get_object_or_404(
                SharePage,
                public_slug=data["public_slug"],
                type=SharePageType.PUBLIC_CATALOG,
            )
        if page is None:
            raise NotFound("销售页面不存在或未发布。")
        access_state = public_page_state(page, link=link)
        if access_state == "expired":
            return Response({"state": "expired"}, status=status.HTTP_410_GONE)
        if access_state:
            raise NotFound("销售页面不存在或未发布。")
        if link:
            access_token = request.headers.get("X-Page-Access-Token", "") or data.get(
                "access_token", ""
            )
            if access_token:
                try:
                    validate_access_grant(access_token, link=link)
                except AccessGrantExpired:
                    return Response({"state": "access_expired"}, status=status.HTTP_410_GONE)
                except AccessGrantInvalid:
                    return Response(
                        {"state": "invalid_access"}, status=status.HTTP_401_UNAUTHORIZED
                    )
            elif not password_is_valid(
                link,
                request.headers.get("X-Page-Password", "") or data.get("page_password", ""),
            ):
                return Response(
                    {"state": "password_required"},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

        def create():
            with transaction.atomic():
                contact = BuyerContact.objects.create(
                    organization=page.organization, **data["contact"]
                )
                session = None
                score = 35
                summary = {"strongest_signals": ["inquiry_submit"]}
                if data.get("buyer_session_id"):
                    session = BuyerSession.objects.filter(
                        id=data["buyer_session_id"], organization=page.organization, page=page
                    ).first()
                    if session:
                        session.identity_level = "SELF_IDENTIFIED_LEAD"
                        session.save(update_fields=["identity_level", "updated_at"])
                        score, summary = score_session(session)
                        score = min(100, score + 35)
                number = f"RFQ-{timezone.localdate():%y%m%d}-{secrets.randbelow(10000):04d}"
                inquiry = Inquiry.objects.create(
                    organization=page.organization,
                    number=number,
                    contact=contact,
                    page=page,
                    share_link=link,
                    buyer_session_id=session.id if session else None,
                    transaction_mode=data.get("transaction_mode", "QUOTE_REQUEST"),
                    target_delivery=data.get("target_delivery"),
                    destination=data.get("destination", ""),
                    requirements=data.get("requirements", ""),
                    trade_terms=data.get("trade_terms", ""),
                    intent_score=score,
                    signal_summary=summary,
                    first_response_due_at=(
                        timezone.now() + timedelta(hours=response_hours_for_page(page))
                    ),
                )
                for item in data["items"]:
                    product = get_object_or_404(
                        Product,
                        id=item["product_id"],
                        organization=page.organization,
                        status=ProductStatus.ACTIVE,
                        share_page_entries__page=page,
                        share_page_entries__is_visible=True,
                    )
                    variant = None
                    if item.get("variant_id"):
                        variant = get_object_or_404(
                            ProductVariant,
                            id=item["variant_id"],
                            product=product,
                            organization=page.organization,
                        )
                    InquiryItem.objects.create(
                        organization=page.organization,
                        inquiry=inquiry,
                        product=product,
                        variant=variant,
                        quantity=item["quantity"],
                        variant_selection=item.get("variant_selection", {}),
                        sample_requested=item.get("sample_requested", False),
                    )
                Lead.objects.create(
                    organization=page.organization,
                    contact=contact,
                    page=page,
                    share_link=link,
                    inquiry=inquiry,
                    intent_score=score,
                    signal_summary=summary,
                )
                Notification.objects.create(
                    organization=page.organization,
                    type="NEW_INQUIRY",
                    title=f"新询价 {number}",
                    message=(
                        f"{contact.company or contact.name} 提交了 "
                        f"{len(data['items'])} 个产品的采购需求。"
                    ),
                    entity_type="Inquiry",
                    entity_id=inquiry.id,
                    action_url=f"/inquiries/{inquiry.id}",
                )
            return Response(
                {
                    "id": str(inquiry.id),
                    "number": inquiry.number,
                    "status": inquiry.status,
                    "submitted_at": inquiry.created_at,
                },
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=page.organization)


class InquiryListView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_READ_ROLES

    def get(self, request):
        inquiries = _visible_inquiry_queryset(request).order_by("-created_at")
        if request.query_params.get("status"):
            inquiries = inquiries.filter(status=request.query_params["status"])
        return Response(InquirySerializer(inquiries, many=True).data)


class InquiryDetailView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_READ_ROLES

    def get(self, request, inquiry_id):
        inquiry = get_object_or_404(_visible_inquiry_queryset(request), id=inquiry_id)
        return Response(InquirySerializer(inquiry).data)


class InquiryStatusView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_WRITE_ROLES

    @transaction.atomic
    def post(self, request, inquiry_id):
        inquiry = get_object_or_404(_visible_inquiry_queryset(request), id=inquiry_id)
        serializer = InquiryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        target = data.get("status", inquiry.status)
        if target != inquiry.status:
            try:
                INQUIRY_STATE_MACHINE.require_transition(inquiry.status, target)
            except InvalidStateTransition as error:
                raise ValidationError({"status": str(error)}) from error
        proposed_next_follow_up_at = data.get(
            "next_follow_up_at",
            inquiry.next_follow_up_at,
        )
        if (
            target in {"ACKNOWLEDGED", "QUOTING", "NEGOTIATING"}
            and proposed_next_follow_up_at is None
        ):
            message = (
                "确认询价时必须安排下次跟进时间。"
                if target == "ACKNOWLEDGED"
                else "报价或谈判中的询价必须安排下次跟进时间。"
            )
            raise ValidationError({"next_follow_up_at": message})
        lost_reason = str(data.get("lost_reason", inquiry.lost_reason) or "").strip()
        if target == "LOST" and not lost_reason:
            raise ValidationError({"lost_reason": "标记为丢单时必须填写原因。"})

        before = {
            "status": inquiry.status,
            "assigned_to_id": str(inquiry.assigned_to_id) if inquiry.assigned_to_id else None,
            "next_follow_up_at": inquiry.next_follow_up_at,
            "lost_reason": inquiry.lost_reason,
        }
        inquiry.status = target
        update_fields = {"status", "updated_at"}
        if "assigned_to_id" in data:
            assigned_to_id = data["assigned_to_id"]
            if (
                request.organization_membership.role == "SALES"
                and assigned_to_id != request.user.id
            ):
                raise PermissionDenied("销售人员只能将未认领询价分配给自己。")
            if assigned_to_id is None:
                inquiry.assigned_to = None
            else:
                inquiry.assigned_to = get_object_or_404(
                    User,
                    id=assigned_to_id,
                    organizationmember__organization=request.organization,
                    organizationmember__is_active=True,
                )
            update_fields.add("assigned_to")
        if "next_follow_up_at" in data:
            inquiry.next_follow_up_at = data["next_follow_up_at"]
            update_fields.add("next_follow_up_at")
        if "lost_reason" in data or target == "LOST":
            inquiry.lost_reason = lost_reason
            update_fields.add("lost_reason")
        now = timezone.now()
        if target == "ACKNOWLEDGED" and inquiry.acknowledged_at is None:
            inquiry.acknowledged_at = now
            update_fields.add("acknowledged_at")
        if target in {"WON", "LOST", "SPAM"} and inquiry.closed_at is None:
            inquiry.closed_at = now
            inquiry.next_follow_up_at = None
            update_fields.update({"closed_at", "next_follow_up_at"})
        inquiry.save(update_fields=sorted(update_fields))
        Lead.objects.filter(inquiry=inquiry).update(
            status=target,
            assigned_to=inquiry.assigned_to,
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="inquiry.status_changed",
            entity_type="Inquiry",
            entity_id=inquiry.id,
            before=json_safe(before),
            after=json_safe(
                {
                    "status": target,
                    "assigned_to_id": (
                        str(inquiry.assigned_to_id) if inquiry.assigned_to_id else None
                    ),
                    "next_follow_up_at": inquiry.next_follow_up_at,
                    "lost_reason": inquiry.lost_reason,
                }
            ),
        )
        return Response(InquirySerializer(inquiry).data)


class InquiryActivityCreateView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_WRITE_ROLES

    def post(self, request, inquiry_id):
        inquiry = get_object_or_404(
            _visible_inquiry_queryset(request),
            id=inquiry_id,
        )

        def create():
            serializer = InquiryActivitySerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            with transaction.atomic():
                locked_inquiry = Inquiry.objects.select_for_update().get(
                    id=inquiry.id,
                    organization=request.organization,
                )
                status_before = locked_inquiry.status
                activity = serializer.save(
                    organization=request.organization,
                    inquiry=locked_inquiry,
                    actor=request.user,
                )
                if (
                    locked_inquiry.last_contacted_at is None
                    or activity.contacted_at > locked_inquiry.last_contacted_at
                ):
                    locked_inquiry.last_contacted_at = activity.contacted_at
                locked_inquiry.next_follow_up_at = activity.next_follow_up_at
                update_fields = {"last_contacted_at", "next_follow_up_at", "updated_at"}
                auto_acknowledged = locked_inquiry.status == "SUBMITTED"
                if auto_acknowledged:
                    locked_inquiry.status = "ACKNOWLEDGED"
                    locked_inquiry.acknowledged_at = activity.contacted_at
                    update_fields.update({"status", "acknowledged_at"})
                locked_inquiry.save(update_fields=sorted(update_fields))
                if auto_acknowledged:
                    Lead.objects.filter(inquiry=locked_inquiry).update(status="ACKNOWLEDGED")
                AuditLog.objects.create(
                    organization=request.organization,
                    actor=request.user,
                    action="inquiry.activity_created",
                    entity_type="Inquiry",
                    entity_id=inquiry.id,
                    after=json_safe(
                        {
                            "activity_id": str(activity.id),
                            "channel": activity.channel,
                            "contacted_at": activity.contacted_at,
                            "next_follow_up_at": activity.next_follow_up_at,
                            "status_before": status_before,
                            "status_after": locked_inquiry.status,
                            "auto_acknowledged": auto_acknowledged,
                        }
                    ),
                )
            return Response(
                InquiryActivitySerializer(activity).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class InquiryAttentionView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_READ_ROLES

    def get(self, request):
        now = timezone.now()
        tomorrow = timezone.make_aware(
            datetime.combine(timezone.localdate() + timedelta(days=1), time.min),
            timezone.get_current_timezone(),
        )
        active = (
            _visible_inquiry_queryset(request)
            .exclude(status__in=["WON", "LOST", "SPAM"])
            .annotate(
                effective_due_at=Case(
                    When(
                        acknowledged_at__isnull=True,
                        then=F("first_response_due_at"),
                    ),
                    default=F("next_follow_up_at"),
                    output_field=DateTimeField(),
                )
            )
        )
        effective_order = [F("effective_due_at").asc(nulls_last=True), "created_at"]
        overdue = active.filter(effective_due_at__lt=now).order_by(*effective_order)
        due_today = active.filter(
            effective_due_at__gte=now,
            effective_due_at__lt=tomorrow,
        ).order_by(*effective_order)
        unassigned = active.filter(assigned_to__isnull=True).order_by(*effective_order)
        return Response(
            {
                "unassigned": InquirySerializer(unassigned, many=True).data,
                "due_today": InquirySerializer(due_today, many=True).data,
                "overdue": InquirySerializer(overdue, many=True).data,
            }
        )


class InquiryNoteCreateView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_WRITE_ROLES

    def post(self, request, inquiry_id):
        inquiry = get_object_or_404(_visible_inquiry_queryset(request), id=inquiry_id)

        def create():
            body = str(request.data.get("body", "")).strip()
            if not body:
                raise ValidationError({"body": "备注不能为空。"})
            note = InquiryNote.objects.create(
                organization=request.organization,
                inquiry=inquiry,
                author=request.user,
                body=body,
            )
            return Response(InquiryNoteSerializer(note).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class LeadListView(OrganizationContextMixin, APIView):
    required_roles = INQUIRY_READ_ROLES

    def get(self, request):
        leads = (
            Lead.objects.filter(organization=request.organization)
            .select_related("contact", "inquiry", "page", "assigned_to")
            .order_by("-intent_score", "-created_at")
        )
        if request.organization_membership.role == "SALES":
            leads = leads.filter(Q(assigned_to=request.user) | Q(assigned_to__isnull=True))
        return Response(LeadSerializer(leads, many=True).data)
