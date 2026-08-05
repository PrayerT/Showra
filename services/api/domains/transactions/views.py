import hashlib
import json
import re
import secrets
import time
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import Organization
from domains.common.api import OrganizationContextMixin, idempotent_create
from domains.inquiries.models import Inquiry

from .models import (
    ApprovalPolicy,
    ApprovalRequest,
    ContractEnvelope,
    ExternalEntityMapping,
    ExternalOrder,
    OrchestrationStep,
    PaymentAttempt,
    Quote,
    QuoteVersion,
    Shipment,
    TransactionProviderConfig,
    TransactionTimelineEvent,
    WebhookReceipt,
)
from .providers import MockPaymentProvider, ProviderUnavailable
from .serializers import (
    ApprovalPolicySerializer,
    ContractSerializer,
    MappingSerializer,
    OrchestrationStepSerializer,
    OrderSerializer,
    PaymentSerializer,
    ProviderConfigSerializer,
    PublicQuoteVersionSerializer,
    QuoteSerializer,
    QuoteVersionSerializer,
    ShipmentSerializer,
    TimelineSerializer,
    WebhookReceiptSerializer,
)
from .services import (
    PROVIDER_DEFAULTS,
    approval_risks,
    audit,
    create_version,
    ensure_contract_and_payment,
    ensure_crm,
    ensure_order,
    freeze_and_document,
    process_webhook,
    provider_config,
    provider_states,
    sign_webhook,
    timeline,
)

DRAFT_ROLES = {"OWNER", "ADMIN", "SALES"}
SENSITIVE_ROLES = {"OWNER", "ADMIN"}
READ_ROLES = DRAFT_ROLES


def visible_inquiries(request):
    queryset = Inquiry.objects.filter(organization=request.organization)
    if request.organization_membership.role == "SALES":
        queryset = queryset.filter(Q(assigned_to=request.user) | Q(assigned_to__isnull=True))
    return queryset


def visible_quotes(request):
    return (
        Quote.objects.filter(
            organization=request.organization, inquiry__in=visible_inquiries(request)
        )
        .select_related("inquiry__contact", "created_by")
        .prefetch_related(
            "versions__lines",
            "versions__approval",
            "versions__contract",
            "versions__payments",
            "versions__orchestration_steps",
            "versions__external_order__shipments",
        )
    )


def quote_version(quote):
    return get_object_or_404(
        quote.versions.prefetch_related("lines"), version=quote.current_version
    )


class InquiryQuoteListCreateView(OrganizationContextMixin, APIView):
    required_roles = DRAFT_ROLES

    def get(self, request, inquiry_id):
        inquiry = get_object_or_404(visible_inquiries(request), id=inquiry_id)
        return Response(QuoteSerializer(inquiry.quotes.order_by("-created_at"), many=True).data)

    def post(self, request, inquiry_id):
        inquiry = get_object_or_404(visible_inquiries(request), id=inquiry_id)

        def create():
            with transaction.atomic():
                count = Quote.objects.filter(organization=request.organization).count() + 1
                quote = Quote.objects.create(
                    organization=request.organization,
                    inquiry=inquiry,
                    number=f"QT-{timezone.localdate():%y%m%d}-{count:05d}",
                    created_by=request.user,
                )
                create_version(quote=quote, data=request.data, actor=request.user)
            return Response(QuoteSerializer(quote).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class QuoteVersionListCreateView(OrganizationContextMixin, APIView):
    required_roles = DRAFT_ROLES

    def get(self, request, quote_id):
        quote = get_object_or_404(visible_quotes(request), id=quote_id)
        return Response(
            QuoteVersionSerializer(quote.versions.prefetch_related("lines"), many=True).data
        )

    def post(self, request, quote_id):
        get_object_or_404(visible_quotes(request), id=quote_id)
        raise ValidationError("新版本只能由老板通过“发起修订”创建。")


class QuoteVersionDetailView(OrganizationContextMixin, APIView):
    required_roles = DRAFT_ROLES

    def get(self, request, quote_id, version_number):
        quote = get_object_or_404(visible_quotes(request), id=quote_id)
        version = get_object_or_404(
            quote.versions.prefetch_related("lines"), version=version_number
        )
        return Response(QuoteVersionSerializer(version).data)

    def patch(self, request, quote_id, version_number):
        with transaction.atomic():
            scoped = get_object_or_404(visible_quotes(request), id=quote_id)
            quote = Quote.objects.select_for_update().get(id=scoped.id)
            old = get_object_or_404(
                QuoteVersion.objects.select_for_update().prefetch_related("lines"),
                quote=quote,
                version=version_number,
            )
            if version_number != quote.current_version:
                raise ValidationError("只能编辑当前草稿版本。")
            if old.status != "DRAFT" or old.frozen_at:
                raise ValidationError("该版本已提交或冻结，请由老板发起修订。")
            old.lines.all().delete()
            old.delete()
            quote.current_version = version_number - 1
            quote.save(update_fields=["current_version", "updated_at"])
            new = create_version(
                quote=quote,
                data=request.data,
                actor=request.user,
                allow_subsequent=version_number > 1,
            )
        return Response(QuoteVersionSerializer(new).data)


class QuoteLifecycleView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, quote_id, action):
        scoped = get_object_or_404(visible_quotes(request), id=quote_id)

        def operate():
            with transaction.atomic():
                quote = (
                    Quote.objects.select_for_update().select_related("inquiry").get(id=scoped.id)
                )
                version = QuoteVersion.objects.select_for_update().get(
                    quote=quote, version=quote.current_version
                )
                if quote.accepted_version_id or quote.status == "ACCEPTED":
                    raise ValidationError("买家已接受的报价不能撤回或修订。")
                if action == "withdraw":
                    if quote.status != "SENT" or version.status != "SENT":
                        raise ValidationError("只有已发送且尚未决定的报价可以撤回。")
                    before = {"quote_status": quote.status, "version_status": version.status}
                    quote.status = "WITHDRAWN"
                    quote.buyer_token_hash = ""
                    quote.buyer_token_expires_at = None
                    quote.withdrawn_at = timezone.now()
                    quote.withdrawn_by = request.user
                    quote.save()
                    version.status = "WITHDRAWN"
                    version.save(update_fields=["status", "updated_at"])
                    timeline(
                        inquiry=quote.inquiry,
                        event_type="QUOTE_WITHDRAWN",
                        title=f"报价 V{version.version} 已由老板撤回，旧链接已作废",
                        status="WITHDRAWN",
                        entity=version,
                        actor=request.user,
                        dedupe_key=f"quote-version:{version.id}:withdrawn",
                    )
                    audit(
                        organization=request.organization,
                        actor=request.user,
                        action="quote.withdrawn",
                        entity=quote,
                        before=before,
                        after={"quote_status": quote.status, "version_status": version.status},
                    )
                    return Response(QuoteSerializer(quote).data)
                if action == "revise":
                    if quote.status == "SENT":
                        raise ValidationError("已发送报价必须先撤回，旧链接作废后才能修订。")
                    if quote.status not in {"WITHDRAWN", "APPROVED", "REJECTED", "EXPIRED"}:
                        raise ValidationError("当前报价状态不能发起修订。")
                    # A prior buyer URL must never become usable again after a new
                    # commercial version starts, including buyer-rejected quotes.
                    quote.buyer_token_hash = ""
                    quote.buyer_token_expires_at = None
                    quote.save(
                        update_fields=[
                            "buyer_token_hash",
                            "buyer_token_expires_at",
                            "updated_at",
                        ]
                    )
                    new_version = create_version(
                        quote=quote,
                        data=request.data,
                        actor=request.user,
                        allow_subsequent=True,
                    )
                    audit(
                        organization=request.organization,
                        actor=request.user,
                        action="quote.revision_started",
                        entity=quote,
                        after={"version": new_version.version, "previous_version": version.version},
                    )
                    return Response(
                        QuoteVersionSerializer(new_version).data,
                        status=status.HTTP_201_CREATED,
                    )
                raise NotFound()

        return idempotent_create(request, operate, organization=request.organization)


class QuoteSubmitApprovalView(OrganizationContextMixin, APIView):
    required_roles = DRAFT_ROLES

    @transaction.atomic
    def post(self, request, quote_id):
        scoped = get_object_or_404(visible_quotes(request), id=quote_id)
        quote = Quote.objects.select_for_update().select_related("inquiry").get(id=scoped.id)
        version = QuoteVersion.objects.select_for_update().get(
            quote=quote, version=quote.current_version
        )
        if version.status != "DRAFT":
            raise ValidationError("只有草稿版本可以提交审批。")
        reasons, risk = approval_risks(version)
        approval, created = ApprovalRequest.objects.get_or_create(
            organization=request.organization,
            version=version,
            defaults={
                "status": "PENDING" if reasons else "NOT_REQUIRED",
                "reasons": reasons,
                "risk_snapshot": risk,
                "submitted_by": request.user,
            },
        )
        if not created:
            raise ValidationError("该版本已经提交审批。")
        now = timezone.now()
        version.submitted_at = now
        if reasons:
            version.status = "PENDING_APPROVAL"
            quote.status = "PENDING_APPROVAL"
        else:
            version.status = "APPROVED"
            version.approved_at = now
            quote.status = "APPROVED"
        version.save()
        quote.save(update_fields=["status", "updated_at"])
        timeline(
            inquiry=quote.inquiry,
            event_type="APPROVAL_SUBMITTED",
            title="报价已提交审批",
            status=approval.status,
            entity=approval,
            actor=request.user,
            details={"reasons": reasons, "risk": risk},
            dedupe_key=f"approval:{approval.id}:submitted",
        )
        audit(
            organization=request.organization,
            actor=request.user,
            action="quote.approval_submitted",
            entity=approval,
            after={"status": approval.status, "reasons": reasons},
        )
        return Response(QuoteVersionSerializer(version).data)


class QuoteApprovalDecisionView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    @transaction.atomic
    def post(self, request, quote_id, decision):
        scoped = get_object_or_404(visible_quotes(request), id=quote_id)
        quote = Quote.objects.select_for_update().select_related("inquiry").get(id=scoped.id)
        version = QuoteVersion.objects.select_for_update().get(
            quote=quote, version=quote.current_version
        )
        approval = get_object_or_404(
            ApprovalRequest.objects.select_for_update(),
            version=version,
            organization=request.organization,
        )
        if approval.status != "PENDING":
            raise ValidationError("审批已经处理，不能重复决定。")
        if decision not in {"approve", "reject"}:
            raise NotFound()
        comment = str(request.data.get("comment", "")).strip()
        if decision == "reject" and not comment:
            raise ValidationError({"comment": "拒绝时必须填写原因。"})
        now = timezone.now()
        target = "APPROVED" if decision == "approve" else "REJECTED"
        approval.status = target
        approval.decided_by = request.user
        approval.decided_at = now
        approval.comment = comment
        approval.save()
        version.status = target
        if target == "APPROVED":
            version.approved_at = now
        version.save()
        quote.status = target
        quote.save(update_fields=["status", "updated_at"])
        timeline(
            inquiry=quote.inquiry,
            event_type="APPROVAL_DECIDED",
            title=f"老板审批：{target}",
            status=target,
            entity=approval,
            actor=request.user,
            details={"comment": comment},
            dedupe_key=f"approval:{approval.id}:{target}",
        )
        audit(
            organization=request.organization,
            actor=request.user,
            action=f"quote.{decision}",
            entity=approval,
            after={"status": target, "comment": comment},
        )
        return Response(QuoteVersionSerializer(version).data)


class QuoteSendView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, quote_id):
        if not request.headers.get("Idempotency-Key", "").strip():
            raise ValidationError({"idempotency_key": "发送请求必须提供 Idempotency-Key。"})
        scoped = get_object_or_404(visible_quotes(request), id=quote_id)
        with transaction.atomic():
            quote = Quote.objects.select_for_update().select_related("inquiry").get(id=scoped.id)
            version = QuoteVersion.objects.select_for_update().get(
                quote=quote, version=quote.current_version
            )
            if version.status == "SENT":
                return Response(
                    {
                        "state": "already_sent",
                        "buyer_token": None,
                        "notice": "报价已发送；为安全起见不会再次返回明文链接令牌。",
                    }
                )
            if version.status != "APPROVED":
                raise ValidationError("只有已批准的当前版本可以发送。")
            freeze_and_document(version)
            raw_token = secrets.token_urlsafe(32)
            quote.buyer_token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
            quote.buyer_token_expires_at = version.valid_until
            quote.status = "SENT"
            quote.save()
            version.status = "SENT"
            version.sent_at = timezone.now()
            version.save()
            timeline(
                inquiry=quote.inquiry,
                event_type="QUOTE_SENT",
                title=f"报价 V{version.version} 已安全发送",
                status="SENT",
                entity=version,
                actor=request.user,
                details={"valid_until": version.valid_until, "pdf_hash": version.pdf_hash},
                dedupe_key=f"quote-version:{version.id}:sent",
            )
            audit(
                organization=request.organization,
                actor=request.user,
                action="quote.sent",
                entity=version,
                after={
                    "version": version.version,
                    "valid_until": version.valid_until,
                    "pdf_hash": version.pdf_hash,
                },
            )
            ensure_crm(version, "QUOTE_SENT", occurred_at=version.sent_at)
        return Response(
            {
                "quote": QuoteSerializer(quote).data,
                "buyer_token": raw_token,
                "buyer_path": f"/public/quotes/{raw_token}",
                "notice": "仅 Sandbox 交易编排；此链接只在本次响应展示且服务端只存哈希。",
            }
        )


def _public_quote(token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    quote = Quote.objects.filter(buyer_token_hash=digest).select_related("inquiry__contact").first()
    if not quote:
        raise NotFound("报价链接不存在。")
    version = quote.versions.filter(version=quote.current_version).prefetch_related("lines").first()
    if not version or version.status not in {"SENT", "ACCEPTED", "REJECTED"}:
        raise NotFound("报价链接不存在。")
    return quote, version


class PublicQuoteView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, token):
        quote, version = _public_quote(token)
        expired = bool(
            quote.buyer_token_expires_at and quote.buyer_token_expires_at < timezone.now()
        )
        return Response(
            {
                "number": quote.number,
                "expired": expired,
                "buyer_company": quote.inquiry.contact.company,
                "version": PublicQuoteVersionSerializer(version).data,
            }
        )


class PublicQuoteDecisionView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, token, decision):
        if decision not in {"accept", "reject"}:
            raise NotFound()
        quote, _ = _public_quote(token)
        token_hash = hashlib.sha256(token.encode()).hexdigest()

        def decide():
            with transaction.atomic():
                locked_quote = (
                    Quote.objects.select_for_update()
                    .select_related("inquiry")
                    .filter(id=quote.id, buyer_token_hash=token_hash)
                    .first()
                )
                if not locked_quote:
                    raise NotFound("报价链接已撤回或失效。")
                version = QuoteVersion.objects.select_for_update().get(
                    quote=locked_quote, version=locked_quote.current_version
                )
                if (
                    locked_quote.buyer_token_expires_at
                    and locked_quote.buyer_token_expires_at < timezone.now()
                ):
                    version.status = "EXPIRED"
                    locked_quote.status = "EXPIRED"
                    locked_quote.buyer_token_hash = ""
                    locked_quote.buyer_token_expires_at = None
                    version.save(update_fields=["status", "updated_at"])
                    locked_quote.save()
                    timeline(
                        inquiry=locked_quote.inquiry,
                        event_type="QUOTE_EXPIRED",
                        title=f"报价 V{version.version} 已过期",
                        status="EXPIRED",
                        entity=version,
                        dedupe_key=f"quote-version:{version.id}:expired",
                    )
                    audit(
                        organization=locked_quote.organization,
                        actor=None,
                        action="quote.expired",
                        entity=version,
                        after={"version": version.version},
                    )
                    return Response({"state": "expired"}, status=status.HTTP_410_GONE)
                target = "ACCEPTED" if decision == "accept" else "REJECTED"
                if version.status == target:
                    return Response({"state": target.lower(), "replayed": True})
                if version.status != "SENT":
                    raise ValidationError("该报价已处理，不能再次决定。")
                version.status = target
                version.buyer_decided_at = timezone.now()
                version.buyer_decision_note = str(request.data.get("note", ""))
                version.save()
                locked_quote.status = target
                if target == "ACCEPTED":
                    locked_quote.accepted_version = version
                locked_quote.save()
                timeline(
                    inquiry=locked_quote.inquiry,
                    event_type="BUYER_DECISION",
                    title=f"买家{('接受' if decision == 'accept' else '拒绝')}报价",
                    status=target,
                    entity=version,
                    details={"note": version.buyer_decision_note},
                    dedupe_key=f"quote-version:{version.id}:buyer:{target}",
                )
                audit(
                    organization=locked_quote.organization,
                    actor=None,
                    action=f"quote.buyer_{decision}",
                    entity=version,
                    after={"version": version.version, "status": target},
                )
                if target == "ACCEPTED":
                    inquiry = locked_quote.inquiry
                    inquiry.status = "WON"
                    inquiry.closed_at = inquiry.closed_at or timezone.now()
                    inquiry.next_follow_up_at = None
                    inquiry.save(
                        update_fields=["status", "closed_at", "next_follow_up_at", "updated_at"]
                    )
                    try:
                        ensure_contract_and_payment(version)
                        ensure_crm(
                            version,
                            "ACCEPTED",
                            occurred_at=version.buyer_decided_at,
                        )
                    except ProviderUnavailable as error:
                        timeline(
                            inquiry=locked_quote.inquiry,
                            event_type="PROVIDER_FAILED",
                            title="外部服务暂时不可用",
                            status="RETRYABLE",
                            entity=version,
                            details={"error": str(error)},
                            dedupe_key=f"accept-provider-failed:{version.id}",
                        )
            return Response(
                {
                    "state": target.lower(),
                    "providers": provider_states(locked_quote.organization),
                }
            )

        return idempotent_create(request, decide, organization=quote.organization)


class QuotePdfView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request, quote_id, version_number):
        quote = get_object_or_404(visible_quotes(request), id=quote_id)
        version = get_object_or_404(quote.versions, version=version_number)
        if not version.pdf_content:
            raise NotFound("该版本尚未生成正式 PDF。")
        response = HttpResponse(bytes(version.pdf_content), content_type="application/pdf")
        response["Content-Disposition"] = (
            f'attachment; filename="{quote.number}-V{version.version}.pdf"'
        )
        response["X-Content-SHA256"] = version.pdf_hash
        return response


class PublicQuotePdfView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, token):
        quote, version = _public_quote(token)
        if quote.buyer_token_expires_at and quote.buyer_token_expires_at < timezone.now():
            return Response({"state": "expired"}, status=status.HTTP_410_GONE)
        if not version.pdf_content:
            raise NotFound()
        response = HttpResponse(bytes(version.pdf_content), content_type="application/pdf")
        response["Content-Disposition"] = (
            f'attachment; filename="{quote.number}-V{version.version}.pdf"'
        )
        response["X-Content-SHA256"] = version.pdf_hash
        return response


class ApprovalPolicyView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"GET": READ_ROLES, "PATCH": SENSITIVE_ROLES}

    def get(self, request):
        policy, _ = ApprovalPolicy.objects.get_or_create(organization=request.organization)
        return Response(ApprovalPolicySerializer(policy).data)

    def patch(self, request):
        policy, _ = ApprovalPolicy.objects.get_or_create(organization=request.organization)
        serializer = ApprovalPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        audit(
            organization=request.organization,
            actor=request.user,
            action="approval_policy.updated",
            entity=policy,
            after=serializer.data,
        )
        return Response(serializer.data)


class ApprovalInboxView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def get(self, request):
        queryset = (
            ApprovalRequest.objects.filter(organization=request.organization)
            .select_related("version__quote__inquiry__contact", "submitted_by", "decided_by")
            .prefetch_related("version__lines")
            .order_by("-created_at")
        )
        requested_status = request.query_params.get("status", "PENDING").upper()
        if requested_status != "ALL":
            queryset = queryset.filter(status=requested_status)
        rows = []
        for approval in queryset:
            quote = approval.version.quote
            inquiry = quote.inquiry
            rows.append(
                {
                    "id": str(approval.id),
                    "status": approval.status,
                    "reasons": approval.reasons,
                    "risk_snapshot": approval.risk_snapshot,
                    "comment": approval.comment,
                    "submitted_at": approval.created_at,
                    "submitted_by_email": approval.submitted_by.email,
                    "decided_at": approval.decided_at,
                    "decided_by_email": (
                        approval.decided_by.email if approval.decided_by else None
                    ),
                    "quote": {
                        "id": str(quote.id),
                        "number": quote.number,
                        "status": quote.status,
                        "version": approval.version.version,
                        "total_amount": approval.version.total_amount,
                        "currency": approval.version.currency,
                    },
                    "inquiry": {
                        "id": str(inquiry.id),
                        "number": inquiry.number,
                        "buyer_company": inquiry.contact.company,
                        "assigned_to_id": (
                            str(inquiry.assigned_to_id) if inquiry.assigned_to_id else None
                        ),
                    },
                }
            )
        return Response({"status": requested_status, "count": len(rows), "results": rows})


def _visible_orders(request):
    return (
        ExternalOrder.objects.filter(
            organization=request.organization,
            version__quote__inquiry__in=visible_inquiries(request),
        )
        .select_related("version__quote__inquiry__contact")
        .prefetch_related("shipments", "version__payments", "version__orchestration_steps")
    )


def _order_payload(order):
    quote = order.version.quote
    inquiry = quote.inquiry
    return {
        "order": OrderSerializer(order).data,
        "quote": {
            "id": str(quote.id),
            "number": quote.number,
            "version": order.version.version,
            "total_amount": order.version.total_amount,
            "currency": order.version.currency,
        },
        "inquiry": {
            "id": str(inquiry.id),
            "number": inquiry.number,
            "buyer_company": inquiry.contact.company,
            "assigned_to_id": str(inquiry.assigned_to_id) if inquiry.assigned_to_id else None,
        },
        "payments": PaymentSerializer(order.version.payments.all(), many=True).data,
        "steps": OrchestrationStepSerializer(
            order.version.orchestration_steps.all(), many=True
        ).data,
    }


class FulfillmentOrderListView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request):
        queryset = _visible_orders(request).order_by("-created_at")
        requested_status = request.query_params.get("status", "").upper()
        if requested_status:
            queryset = queryset.filter(status=requested_status)
        return Response(
            {"count": queryset.count(), "results": [_order_payload(x) for x in queryset]}
        )


class FulfillmentOrderDetailView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request, order_id):
        order = get_object_or_404(_visible_orders(request), id=order_id)
        return Response(_order_payload(order))


class TransactionProviderListView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"GET": READ_ROLES, "POST": SENSITIVE_ROLES}

    def get(self, request):
        return Response(
            {
                "production_ready": False,
                "notice": "本地仅提供 Sandbox，不代表真实合同、收款、物流或 CRM 已接通。",
                "providers": provider_states(request.organization),
            }
        )

    def post(self, request):
        kind = str(request.data.get("kind", "")).upper()
        if kind not in PROVIDER_DEFAULTS:
            raise ValidationError({"kind": "Provider 类型无效。"})
        enabled = request.data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValidationError({"enabled": "必须是布尔值。"})
        item, _ = TransactionProviderConfig.objects.update_or_create(
            organization=request.organization,
            kind=kind,
            defaults={
                "provider_key": PROVIDER_DEFAULTS[kind],
                "enabled": enabled,
                "environment": "SANDBOX",
                "health_status": "HEALTHY",
                "last_health_at": timezone.now(),
            },
        )
        audit(
            organization=request.organization,
            actor=request.user,
            action="transaction_provider.configured",
            entity=item,
            after={"kind": kind, "enabled": item.enabled, "environment": "SANDBOX"},
        )
        return Response(ProviderConfigSerializer(item).data, status=status.HTTP_201_CREATED)


class TransactionProviderActionView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, kind, action):
        kind = kind.upper()
        item = get_object_or_404(
            TransactionProviderConfig, organization=request.organization, kind=kind
        )
        if action == "test":
            item.health_status = "DOWN" if item.failure_mode else "HEALTHY"
            item.last_health_at = timezone.now()
        elif action == "enable":
            item.enabled = True
        elif action == "disable":
            item.enabled = False
        elif action == "outage":
            item.failure_mode = True
            item.health_status = "DOWN"
            item.last_health_at = timezone.now()
        elif action == "recover":
            item.failure_mode = False
            item.health_status = "HEALTHY"
            item.last_health_at = timezone.now()
        else:
            raise NotFound()
        item.save()
        audit(
            organization=request.organization,
            actor=request.user,
            action=f"transaction_provider.{action}",
            entity=item,
            after={"enabled": item.enabled, "health": item.health_status},
        )
        return Response(ProviderConfigSerializer(item).data)


class ContractSendView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, contract_id):
        contract = get_object_or_404(
            ContractEnvelope.objects.select_related("version__quote__inquiry"),
            id=contract_id,
            organization=request.organization,
        )
        if contract.status == "CREATED":
            contract.status = "SENT"
            contract.sent_at = timezone.now()
            contract.save()
        return Response(ContractSerializer(contract).data)


class PaymentCheckoutView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, payment_id):
        payment = get_object_or_404(
            PaymentAttempt.objects.select_related("version"),
            id=payment_id,
            organization=request.organization,
        )
        config = provider_config(request.organization, "PAYMENT")
        MockPaymentProvider.ensure_available(config)
        return Response(
            {
                "payment": PaymentSerializer(payment).data,
                "checkout_url": f"/sandbox/payments/{payment.id}",
                "notice": "Sandbox 支付，不会发生真实扣款。",
            }
        )


class ShipmentDetailView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request, shipment_id):
        item = get_object_or_404(Shipment, id=shipment_id, organization=request.organization)
        return Response(ShipmentSerializer(item).data)


class ShipmentManualView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    @transaction.atomic
    def post(self, request, shipment_id):
        item = get_object_or_404(
            Shipment.objects.select_for_update().select_related("order__version__quote__inquiry"),
            id=shipment_id,
            organization=request.organization,
        )
        status_value = str(request.data.get("status", "")).upper()
        ranks = {"CREATED": 10, "PICKED_UP": 20, "IN_TRANSIT": 30, "DELIVERED": 40}
        transitions = {
            "CREATED": {"PICKED_UP"},
            "PICKED_UP": {"IN_TRANSIT"},
            "IN_TRANSIT": {"DELIVERED"},
            "DELIVERED": set(),
        }
        if status_value not in ranks or status_value not in transitions.get(item.status, set()):
            raise ValidationError("物流状态无效；必须按已创建、已揽收、运输中、已签收推进。")
        item.status = status_value
        item.status_rank = ranks[status_value]
        item.occurred_at = timezone.now()
        history = list(item.history)
        history.append(
            {
                "status": status_value,
                "occurred_at": item.occurred_at.isoformat(),
                "source": "MANUAL",
            }
        )
        item.history = history
        if status_value == "DELIVERED":
            item.delivered_at = item.occurred_at
        item.save()
        version = item.order.version
        timeline(
            inquiry=version.quote.inquiry,
            event_type="SHIPMENT_STATUS",
            title=f"人工补录物流状态：{status_value}",
            status=status_value,
            entity=item,
            external_id=item.external_id,
            details={"source": "MANUAL", "note": str(request.data.get("note", ""))},
            actor=request.user,
            dedupe_key=f"shipment:{item.id}:manual:{len(history)}",
        )
        ensure_crm(version, status_value, occurred_at=item.occurred_at)
        audit(
            organization=request.organization,
            actor=request.user,
            action="shipment.manual_recorded",
            entity=item,
            after={"status": status_value, "note": str(request.data.get("note", ""))},
        )
        return Response(ShipmentSerializer(item).data)


class CrmSyncView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request):
        quote = get_object_or_404(visible_quotes(request), id=request.data.get("quote_id"))
        version = quote_version(quote)
        occurred_at = timezone.now()
        if request.data.get("occurred_at"):
            occurred_at = parse_datetime(str(request.data["occurred_at"]))
            if occurred_at is None or timezone.is_naive(occurred_at):
                raise ValidationError({"occurred_at": "必须是包含时区的 ISO 8601 时间。"})
        try:
            result = ensure_crm(
                version,
                str(request.data.get("stage", quote.status)),
                occurred_at=occurred_at,
            )
        except ProviderUnavailable as error:
            raise ValidationError(str(error)) from error
        classification = result.get("classification") if result else None
        return Response(
            {
                "state": "synced" if result else "not_enabled",
                "classification": classification,
                "external_ids": (
                    {key: value for key, value in result.items() if key != "classification"}
                    if result
                    else None
                ),
            }
        )


class MappingListView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request):
        items = ExternalEntityMapping.objects.filter(organization=request.organization).order_by(
            "-updated_at"
        )
        return Response(MappingSerializer(items, many=True).data)


class InquiryTransactionTimelineView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request, inquiry_id):
        inquiry = get_object_or_404(visible_inquiries(request), id=inquiry_id)
        events = TransactionTimelineEvent.objects.filter(inquiry=inquiry).select_related("actor")
        quotes = QuoteSerializer(
            inquiry.quotes.prefetch_related("versions__lines", "versions__approval"), many=True
        ).data
        return Response(
            {
                "inquiry_id": str(inquiry.id),
                "inquiry_number": inquiry.number,
                "assigned_to": (
                    {
                        "id": str(inquiry.assigned_to_id),
                        "email": inquiry.assigned_to.email,
                    }
                    if inquiry.assigned_to_id
                    else None
                ),
                "quotes": quotes,
                "providers": provider_states(request.organization),
                "events": TimelineSerializer(events, many=True).data,
            }
        )


def _valid_event_id(event_id):
    return bool(event_id and len(event_id) <= 160 and re.fullmatch(r"[A-Za-z0-9_.:-]+", event_id))


def _safe_payload(raw):
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError) as error:
        raise ValidationError("Webhook JSON 无效。") from error
    if not isinstance(payload, dict):
        raise ValidationError("Webhook payload 必须是对象。")
    return payload


def _record_rejected_webhook(*, provider, event_id, raw, payload, reason):
    try:
        organization_id = UUID(str(payload.get("organization_id", "")))
    except (TypeError, ValueError, AttributeError):
        return
    organization = Organization.objects.filter(id=organization_id).first()
    if not organization or not _valid_event_id(event_id):
        return
    # Keep verification evidence without persisting attacker-controlled/sensitive payload fields.
    WebhookReceipt.objects.get_or_create(
        organization=organization,
        provider=f"rejected_{provider}"[:32],
        event_id=event_id,
        defaults={
            "payload_hash": hashlib.sha256(raw).hexdigest(),
            "status": "REJECTED",
            "payload": {},
            "signature_verified": False,
            "rejection_reason": reason,
            "error": reason,
        },
    )


def _ingest_signed_webhook(*, provider, raw, timestamp, event_id, signature, expected_org=None):
    if provider not in {"esign", "payment", "carrier", "crm"}:
        return Response({"state": "unknown_provider"}, status=404)
    if not _valid_event_id(event_id):
        return Response({"state": "invalid_event_id"}, status=400)
    try:
        payload = _safe_payload(raw)
    except ValidationError:
        return Response({"state": "invalid_payload"}, status=400)
    try:
        stamp = int(timestamp)
    except (TypeError, ValueError):
        _record_rejected_webhook(
            provider=provider, event_id=event_id, raw=raw, payload=payload, reason="BAD_TIMESTAMP"
        )
        return Response({"state": "bad_signature"}, status=401)
    if abs(int(time.time()) - stamp) > 300:
        _record_rejected_webhook(
            provider=provider, event_id=event_id, raw=raw, payload=payload, reason="EXPIRED_HEADER"
        )
        return Response({"state": "expired"}, status=401)
    expected = sign_webhook(provider, str(timestamp), raw)
    if not secrets.compare_digest(signature.removeprefix("sha256="), expected):
        _record_rejected_webhook(
            provider=provider, event_id=event_id, raw=raw, payload=payload, reason="BAD_SIGNATURE"
        )
        return Response({"state": "bad_signature"}, status=401)
    occurred = parse_datetime(str(payload.get("occurred_at", "")))
    if not occurred or not timezone.is_aware(occurred):
        return Response({"state": "invalid_occurred_at"}, status=400)
    if abs((timezone.now() - occurred).total_seconds()) > 300:
        _record_rejected_webhook(
            provider=provider, event_id=event_id, raw=raw, payload=payload, reason="EXPIRED_PAYLOAD"
        )
        return Response({"state": "expired"}, status=400)
    try:
        organization_id = UUID(str(payload.get("organization_id", "")))
    except (TypeError, ValueError, AttributeError):
        return Response({"state": "invalid_organization"}, status=400)
    if expected_org and organization_id != expected_org.id:
        return Response({"state": "organization_mismatch"}, status=400)
    organization = expected_org or Organization.objects.filter(id=organization_id).first()
    if not organization:
        raise NotFound("组织不存在。")
    try:
        receipt, classification = process_webhook(
            organization=organization,
            provider=provider,
            event_id=event_id,
            payload=payload,
            payload_hash=hashlib.sha256(raw).hexdigest(),
            occurred_at=occurred,
        )
    except ValidationError as error:
        if "EVENT_ID_CONFLICT" in str(error):
            return Response({"state": "event_id_conflict"}, status=409)
        raise
    state = {
        "APPLIED": "processed",
        "DUPLICATE": "duplicate",
        "IN_PROGRESS": "in_progress",
        "FAILED_RETRYABLE": "failed_retryable",
    }.get(classification, classification.lower())
    return Response(
        {
            "state": state,
            "classification": classification,
            "retryable": receipt.retryable,
            "attempt_count": receipt.attempt_count,
            "receipt": WebhookReceiptSerializer(receipt).data,
        },
        status=202 if classification == "FAILED_RETRYABLE" else 200,
    )


class TransactionWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, provider):
        return _ingest_signed_webhook(
            provider=provider,
            raw=request.body,
            timestamp=request.headers.get("X-Showra-Timestamp", ""),
            event_id=request.headers.get("X-Showra-Event-ID", ""),
            signature=request.headers.get("X-Showra-Signature", ""),
        )


class SandboxEventView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request):
        provider = str(request.data.get("provider", "")).lower()
        if provider not in {"esign", "payment", "carrier", "crm"}:
            raise ValidationError({"provider": "Sandbox Provider 无效。"})
        payload = dict(request.data.get("payload", {}))
        payload["organization_id"] = str(request.organization.id)
        event_id = str(request.data.get("event_id") or f"sandbox-{provider}-{secrets.token_hex(8)}")
        occurred_at = request.data.get("occurred_at")
        if not occurred_at:
            existing = WebhookReceipt.objects.filter(
                organization=request.organization, provider=provider, event_id=event_id
            ).first()
            occurred_at = (
                existing.payload.get("occurred_at") if existing else timezone.now().isoformat()
            )
        payload["occurred_at"] = occurred_at
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        response = _ingest_signed_webhook(
            provider=provider,
            raw=raw,
            timestamp=timestamp,
            event_id=event_id,
            signature=f"sha256={sign_webhook(provider, timestamp, raw)}",
            expected_org=request.organization,
        )
        if response.status_code >= 400:
            return response
        response.data["notice"] = "这是经同一验签入口处理的本地 Sandbox 事件，不代表生产平台回调。"
        return response


class WebhookReceiptListView(OrganizationContextMixin, APIView):
    required_roles = READ_ROLES

    def get(self, request):
        items = WebhookReceipt.objects.filter(organization=request.organization).order_by(
            "-created_at"
        )
        return Response(WebhookReceiptSerializer(items, many=True).data)


class OrchestrationRetryView(OrganizationContextMixin, APIView):
    required_roles = SENSITIVE_ROLES

    def post(self, request, step_id):
        step = get_object_or_404(
            OrchestrationStep.objects.select_related("version__quote__inquiry"),
            id=step_id,
            organization=request.organization,
        )
        version = step.version
        if step.status == "SUCCEEDED":
            return Response({"state": "already_succeeded", "step": step.step})
        if step.step in {"ESIGN_CREATE", "PAYMENT_CREATE"}:
            ensure_contract_and_payment(version)
        elif step.step in {"ORDER_CREATE", "CARRIER_CREATE"}:
            ensure_order(version)
        elif step.step.startswith("CRM_"):
            ensure_crm(version, step.step.removeprefix("CRM_"))
        else:
            raise ValidationError("该编排步骤不支持重试。")
        step.refresh_from_db()
        audit(
            organization=request.organization,
            actor=request.user,
            action="orchestration.retry",
            entity=step,
            after={"status": step.status, "attempts": step.attempts},
        )
        return Response(
            {
                "state": step.status.lower(),
                "step": step.step,
                "attempts": step.attempts,
                "last_error": step.last_error,
                "external_id": step.external_id,
            }
        )
