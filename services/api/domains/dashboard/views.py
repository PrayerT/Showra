from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db.models import (
    Case,
    Count,
    DateTimeField,
    Exists,
    F,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
    When,
)
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import OrganizationRole
from domains.common.api import OrganizationContextMixin
from domains.inquiries.models import Inquiry, InquiryStatus
from domains.integrations.models import InventoryAlert, InventoryAlertType
from domains.pages.models import ShareLinkSource, SharePage, SharePageType
from domains.products.models import Product
from domains.transactions.models import (
    ApprovalRequest,
    ExternalOrder,
    OrchestrationStep,
    PaymentAttempt,
    Quote,
    QuoteVersion,
)

User = get_user_model()

DASHBOARD_ROLES = {
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
}
CUSTOMER_PAGE_TYPES = {SharePageType.TARGETED, SharePageType.QUICK_QUOTE}


def _date_param(request, name):
    raw = request.query_params.get(name, "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as error:
        raise ValidationError({name: "日期必须使用 YYYY-MM-DD 格式。"}) from error


def _report_range(request):
    today = timezone.localdate()
    start_date = _date_param(request, "from") or today - timedelta(days=today.weekday())
    end_date = _date_param(request, "to") or start_date + timedelta(days=6)
    if end_date < start_date:
        raise ValidationError({"to": "结束日期不能早于开始日期。"})
    if (end_date - start_date).days > 366:
        raise ValidationError({"to": "单次统计范围不能超过 367 天。"})
    current_timezone = timezone.get_current_timezone()
    start_at = timezone.make_aware(datetime.combine(start_date, time.min), current_timezone)
    end_at = timezone.make_aware(
        datetime.combine(end_date + timedelta(days=1), time.min),
        current_timezone,
    )
    return start_date, end_date, start_at, end_at


def _percentage(numerator, denominator):
    if not denominator:
        return None
    percentage = Decimal(numerator) * Decimal("100") / Decimal(denominator)
    return float(percentage.quantize(Decimal("0.01")))


def _assignee_key(inquiry):
    return inquiry.assigned_to_id or "unassigned"


class OwnerDashboardSummaryView(OrganizationContextMixin, APIView):
    required_roles = DASHBOARD_ROLES

    def get(self, request):
        start_date, end_date, start_at, end_at = _report_range(request)
        inquiry_base = Inquiry.objects.filter(organization=request.organization).exclude(
            status=InquiryStatus.SPAM
        )

        new_inquiries = list(
            inquiry_base.filter(created_at__gte=start_at, created_at__lt=end_at).select_related(
                "assigned_to"
            )
        )
        response_cutoff = min(timezone.now(), end_at)
        eligible_inquiries = [
            inquiry
            for inquiry in new_inquiries
            if inquiry.acknowledged_at is not None
            or inquiry.first_response_due_at <= response_cutoff
        ]
        on_time_inquiries = [
            inquiry
            for inquiry in eligible_inquiries
            if inquiry.acknowledged_at is not None
            and inquiry.acknowledged_at <= inquiry.first_response_due_at
        ]
        closed_inquiries = list(
            inquiry_base.filter(
                status__in=[InquiryStatus.WON, InquiryStatus.LOST],
                closed_at__gte=start_at,
                closed_at__lt=end_at,
            ).select_related("assigned_to")
        )
        won = [inquiry for inquiry in closed_inquiries if inquiry.status == InquiryStatus.WON]
        lost = [inquiry for inquiry in closed_inquiries if inquiry.status == InquiryStatus.LOST]

        by_assignee = defaultdict(
            lambda: {
                "new_inquiries": 0,
                "first_response_eligible": 0,
                "first_response_on_time": 0,
                "won": 0,
                "lost": 0,
            }
        )
        for inquiry in new_inquiries:
            by_assignee[_assignee_key(inquiry)]["new_inquiries"] += 1
        for inquiry in eligible_inquiries:
            by_assignee[_assignee_key(inquiry)]["first_response_eligible"] += 1
        for inquiry in on_time_inquiries:
            by_assignee[_assignee_key(inquiry)]["first_response_on_time"] += 1
        for inquiry in won:
            by_assignee[_assignee_key(inquiry)]["won"] += 1
        for inquiry in lost:
            by_assignee[_assignee_key(inquiry)]["lost"] += 1

        user_ids = [key for key in by_assignee if key != "unassigned"]
        users = User.objects.in_bulk(user_ids)
        assignee_rows = []
        for key, values in by_assignee.items():
            user = users.get(key) if key != "unassigned" else None
            assignee_rows.append(
                {
                    "assignee_id": str(key) if user else None,
                    "assignee_email": user.email if user else None,
                    "assignee_name": (user.get_full_name() or user.username if user else "未分配"),
                    **values,
                    "first_response_on_time_rate": _percentage(
                        values["first_response_on_time"],
                        values["first_response_eligible"],
                    ),
                }
            )
        assignee_rows.sort(
            key=lambda item: (
                item["assignee_id"] is None,
                (item["assignee_name"] or "").casefold(),
            )
        )

        lost_reasons = Counter(
            reason for inquiry in lost if (reason := inquiry.lost_reason.strip())
        )
        page_base = SharePage.objects.filter(
            organization=request.organization,
            type__in=CUSTOMER_PAGE_TYPES,
        )
        metrics = {
            "products_published": Product.objects.filter(
                organization=request.organization,
                published_at__gte=start_at,
                published_at__lt=end_at,
            ).count(),
            "customer_pages": {
                "created": page_base.filter(
                    created_at__gte=start_at,
                    created_at__lt=end_at,
                ).count(),
                "published": page_base.filter(
                    published_at__gte=start_at,
                    published_at__lt=end_at,
                ).count(),
            },
            "new_inquiries": len(new_inquiries),
            "first_response": {
                "eligible": len(eligible_inquiries),
                "on_time": len(on_time_inquiries),
                "on_time_rate": _percentage(
                    len(on_time_inquiries),
                    len(eligible_inquiries),
                ),
            },
            "outcomes": {"won": len(won), "lost": len(lost)},
            "top_lost_reasons": [
                {"reason": reason, "count": count} for reason, count in lost_reasons.most_common(5)
            ],
            "by_assignee": assignee_rows,
        }
        return Response(
            {
                "scope": "ORGANIZATION",
                "range": {
                    "from": start_date.isoformat(),
                    "to": end_date.isoformat(),
                    "timezone": str(timezone.get_current_timezone()),
                    "start_inclusive": start_at,
                    "end_exclusive": end_at,
                },
                "definitions": {
                    "source": "business_tables",
                    "products_published": (
                        "Product.published_at 落在范围内的真实发布事件；不依赖当前状态。"
                    ),
                    "new_inquiries": "Inquiry.created_at 落在范围内且当前状态非 SPAM。",
                    "first_response_denominator": (
                        "范围内新询价中，已首次回复或截至统计时点已到回复期限的询价；SPAM 不计入。"
                    ),
                    "first_response_on_time": ("acknowledged_at 不晚于 first_response_due_at。"),
                    "won_lost": "closed_at 落在范围内且当前状态为 WON/LOST。",
                    "customer_pages": "TARGETED 与 QUICK_QUOTE 类型页面。",
                    "tracking_events_used": False,
                },
                "metrics": metrics,
            }
        )


OWNER_ACTION_TYPE_PRIORITY = {
    "ORDER_EXCEPTION": 0,
    "APPROVAL": 1,
    "INQUIRY_OVERDUE": 2,
    "INQUIRY_UNASSIGNED": 2,
    "INVENTORY_ALERT": 3,
}
OWNER_ACTION_SEVERITY_PRIORITY = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
ACTIVE_INQUIRY_STATUSES = {
    InquiryStatus.SUBMITTED,
    InquiryStatus.ACKNOWLEDGED,
    InquiryStatus.QUOTING,
    InquiryStatus.NEGOTIATING,
}
ORDER_EXCEPTION_STATUSES = {"FAILED", "CANCELLED", "ON_HOLD"}
PAYMENT_EXCEPTION_STATUSES = {"FAILED", "REFUNDED"}
CONTRACT_EXCEPTION_STATUSES = {"DECLINED", "EXPIRED"}


def _month_to_date_range(as_of):
    current_timezone = timezone.get_current_timezone()
    local_day = timezone.localdate(as_of, current_timezone)
    month_start = timezone.make_aware(
        datetime.combine(local_day.replace(day=1), time.min),
        current_timezone,
    )
    return local_day, month_start, current_timezone


def _owner_payload(user):
    if user is None:
        return None
    return {
        "id": str(user.id),
        "name": user.get_full_name() or user.username,
        "email": user.email,
    }


def _amounts(currency, value):
    if not currency or value is None:
        return []
    return [
        {
            "currency": str(currency).upper(),
            "value": str(Decimal(value).quantize(Decimal("0.01"))),
        }
    ]


def _action_item(
    *,
    item_id,
    item_type,
    severity,
    title,
    summary,
    owner,
    due_at,
    created_at,
    action_url,
    action_label,
    amounts=None,
):
    payload = {
        "id": str(item_id),
        "type": item_type,
        "severity": severity,
        "title": title,
        "summary": summary,
        "amounts": amounts or [],
        "owner": _owner_payload(owner),
        "due_at": due_at.isoformat() if due_at else None,
        "action_url": action_url,
        "action_label": action_label,
    }
    return payload, created_at


def _action_sort_key(candidate):
    item, created_at = candidate
    due_at = item["due_at"] or "9999-12-31T23:59:59+00:00"
    return (
        OWNER_ACTION_SEVERITY_PRIORITY[item["severity"]],
        OWNER_ACTION_TYPE_PRIORITY[item["type"]],
        due_at,
        created_at,
        item["id"],
    )


def _order_exception_summary(order):
    if order.status in ORDER_EXCEPTION_STATUSES:
        return "订单已暂停，需要人工处理。"
    if order.latest_payment_status in PAYMENT_EXCEPTION_STATUSES:
        if order.latest_payment_status == "REFUNDED":
            return "收款已退款，需要人工处理。"
        return "收款失败，需要人工处理。"
    contract = getattr(order.version, "contract", None)
    if contract and contract.status in CONTRACT_EXCEPTION_STATUSES:
        return "合同未完成，需要人工处理。"
    failed_steps = getattr(order, "failed_steps", [])
    if failed_steps:
        return "履约环节失败，需要人工处理。"
    return "订单履约存在明确失败状态，需要人工处理。"


class OwnerCommandCenterView(OrganizationContextMixin, APIView):
    required_roles = DASHBOARD_ROLES

    def get(self, request):
        as_of = timezone.now()
        local_day, month_start, current_timezone = _month_to_date_range(as_of)
        organization = request.organization

        inquiry_base = Inquiry.objects.filter(organization=organization).exclude(
            status=InquiryStatus.SPAM
        )
        active_inquiries = inquiry_base.filter(status__in=ACTIVE_INQUIRY_STATUSES).annotate(
            effective_due_at=Case(
                When(acknowledged_at__isnull=True, then=F("first_response_due_at")),
                default=F("next_follow_up_at"),
                output_field=DateTimeField(),
            )
        )
        overdue_inquiries = active_inquiries.filter(effective_due_at__lt=as_of)
        unassigned_inquiries = active_inquiries.filter(assigned_to__isnull=True).filter(
            Q(effective_due_at__gte=as_of) | Q(effective_due_at__isnull=True)
        )

        pending_approvals = ApprovalRequest.objects.filter(
            organization=organization,
            status="PENDING",
        ).exclude(version__quote__inquiry__status=InquiryStatus.SPAM)

        latest_payment_status = (
            PaymentAttempt.objects.filter(
                organization=organization,
                version_id=OuterRef("version_id"),
            )
            .order_by("-attempt_number", "-created_at")
            .values("status")[:1]
        )
        failed_steps = OrchestrationStep.objects.filter(
            organization=organization,
            version_id=OuterRef("version_id"),
            status="FAILED",
        )
        exception_orders = (
            ExternalOrder.objects.filter(organization=organization)
            .exclude(version__quote__inquiry__status=InquiryStatus.SPAM)
            .annotate(
                latest_payment_status=Subquery(latest_payment_status),
                has_failed_step=Exists(failed_steps),
            )
            .filter(
                Q(status__in=ORDER_EXCEPTION_STATUSES)
                | Q(latest_payment_status__in=PAYMENT_EXCEPTION_STATUSES)
                | Q(version__contract__status__in=CONTRACT_EXCEPTION_STATUSES)
                | Q(has_failed_step=True)
            )
            .distinct()
        )

        open_alerts = InventoryAlert.objects.filter(
            organization=organization,
            status="OPEN",
        )
        alert_totals = open_alerts.aggregate(
            unacknowledged=Count("id", filter=Q(acknowledged_at__isnull=True)),
        )

        accepted_amounts = {}
        accepted_rows = (
            Quote.objects.filter(
                organization=organization,
                accepted_version__isnull=False,
                accepted_version__buyer_decided_at__gte=month_start,
                accepted_version__buyer_decided_at__lte=as_of,
            )
            .exclude(inquiry__status=InquiryStatus.SPAM)
            .values("accepted_version__currency")
            .annotate(value=Sum("accepted_version__total_amount"))
        )
        for row in accepted_rows:
            currency = str(row["accepted_version__currency"] or "").upper()
            if not currency:
                continue
            accepted_amounts[currency] = str(
                (
                    Decimal(accepted_amounts.get(currency, "0"))
                    + Decimal(row["value"] or 0)
                ).quantize(Decimal("0.01"))
            )

        totals = {
            "pending_approvals": pending_approvals.count(),
            "overdue_inquiries": overdue_inquiries.count(),
            "unassigned_inquiries": unassigned_inquiries.count(),
            "exception_orders": exception_orders.count(),
            "open_inventory_alerts": alert_totals["unacknowledged"],
            "new_inquiries": inquiry_base.filter(
                created_at__gte=month_start,
                created_at__lte=as_of,
            ).count(),
            "quotes_sent": QuoteVersion.objects.filter(
                organization=organization,
                sent_at__gte=month_start,
                sent_at__lte=as_of,
            )
            .exclude(quote__inquiry__status=InquiryStatus.SPAM)
            .count(),
            "orders_created": ExternalOrder.objects.filter(
                organization=organization,
                created_at__gte=month_start,
                created_at__lte=as_of,
            )
            .exclude(version__quote__inquiry__status=InquiryStatus.SPAM)
            .count(),
            "accepted_quote_amounts_by_currency": accepted_amounts,
        }

        candidates = []
        approval_rows = pending_approvals.select_related(
            "version__quote__inquiry__contact",
            "version__quote__inquiry__assigned_to",
        ).order_by("created_at", "id")[:5]
        for approval in approval_rows:
            version = approval.version
            quote = version.quote
            inquiry = quote.inquiry
            buyer = inquiry.contact.company or inquiry.contact.name or "未填写客户"
            candidates.append(
                _action_item(
                    item_id=approval.id,
                    item_type="APPROVAL",
                    severity="HIGH",
                    title=f"待审批报价 {quote.number}",
                    summary=f"{buyer} · 报价 V{version.version} 等待老板决定。",
                    amounts=_amounts(version.currency, version.total_amount),
                    owner=inquiry.assigned_to,
                    due_at=None,
                    created_at=approval.created_at,
                    action_url="/approvals",
                    action_label="审批报价",
                )
            )

        overdue_rows = overdue_inquiries.select_related("contact", "assigned_to").order_by(
            "effective_due_at", "created_at", "id"
        )[:5]
        for inquiry in overdue_rows:
            buyer = inquiry.contact.company or inquiry.contact.name or "未填写客户"
            candidates.append(
                _action_item(
                    item_id=inquiry.id,
                    item_type="INQUIRY_OVERDUE",
                    severity="CRITICAL",
                    title=f"询价 {inquiry.number} 已逾期",
                    summary=f"{buyer} 的询价已超过当前处理期限。",
                    owner=inquiry.assigned_to,
                    due_at=inquiry.effective_due_at,
                    created_at=inquiry.created_at,
                    action_url=f"/inquiries/{inquiry.id}",
                    action_label="处理询价",
                )
            )

        unassigned_rows = (
            unassigned_inquiries.select_related("contact")
            .order_by(F("effective_due_at").asc(nulls_last=True), "created_at", "id")[:5]
        )
        three_days_from_now = as_of + timedelta(days=3)
        for inquiry in unassigned_rows:
            buyer = inquiry.contact.company or inquiry.contact.name or "未填写客户"
            due_at = inquiry.effective_due_at
            severity = "MEDIUM"
            if due_at and timezone.localdate(due_at, current_timezone) == local_day:
                severity = "HIGH"
            elif due_at and due_at <= three_days_from_now:
                severity = "MEDIUM"
            candidates.append(
                _action_item(
                    item_id=inquiry.id,
                    item_type="INQUIRY_UNASSIGNED",
                    severity=severity,
                    title=f"询价 {inquiry.number} 尚未分配",
                    summary=f"{buyer} 的询价还没有负责人。",
                    owner=None,
                    due_at=due_at,
                    created_at=inquiry.created_at,
                    action_url=f"/inquiries/{inquiry.id}",
                    action_label="分配询价",
                )
            )

        exception_rows = list(
            exception_orders.select_related(
                "version__quote__inquiry__assigned_to",
                "version__contract",
            )
            .prefetch_related(
                Prefetch(
                    "version__orchestration_steps",
                    queryset=OrchestrationStep.objects.filter(status="FAILED").order_by(
                        "created_at"
                    ),
                    to_attr="command_center_failed_steps",
                )
            )
            .order_by("created_at", "id")[:5]
        )
        for order in exception_rows:
            order.failed_steps = getattr(order.version, "command_center_failed_steps", [])
            version = order.version
            quote = version.quote
            candidates.append(
                _action_item(
                    item_id=order.id,
                    item_type="ORDER_EXCEPTION",
                    severity="CRITICAL",
                    title=f"订单 {order.external_id or quote.number} 履约异常",
                    summary=_order_exception_summary(order),
                    amounts=_amounts(version.currency, version.total_amount),
                    owner=quote.inquiry.assigned_to,
                    due_at=None,
                    created_at=order.created_at,
                    action_url=f"/orders/{order.id}",
                    action_label="查看订单",
                )
            )

        alert_rows = (
            open_alerts.filter(acknowledged_at__isnull=True)
            .select_related("rule", "assigned_to", "variant")
            .order_by("opened_at", "id")[:5]
        )
        for alert in alert_rows:
            severity = (
                "HIGH"
                if alert.rule.type
                in {InventoryAlertType.CONNECTION_FAILURE, InventoryAlertType.STALE}
                else "MEDIUM"
            )
            specification = f" · 规格 {alert.variant.sku}" if alert.variant_id else ""
            candidates.append(
                _action_item(
                    item_id=alert.id,
                    item_type="INVENTORY_ALERT",
                    severity=severity,
                    title=alert.rule_name if hasattr(alert, "rule_name") else alert.rule.name,
                    summary=f"库存告警尚未确认{specification}。",
                    owner=alert.assigned_to,
                    due_at=None,
                    created_at=alert.opened_at,
                    action_url="/inventory",
                    action_label="查看库存告警",
                )
            )

        action_items = [item for item, _ in sorted(candidates, key=_action_sort_key)[:5]]
        return Response(
            {
                "as_of": as_of.isoformat(),
                "range": {
                    "from": month_start.date().isoformat(),
                    "to": local_day.isoformat(),
                    "timezone": str(current_timezone),
                },
                "freshness": {
                    "status": "LIVE",
                    "checked_at": as_of.isoformat(),
                },
                "totals": totals,
                "action_items": action_items,
            }
        )


class AttributionSummaryView(OrganizationContextMixin, APIView):
    required_roles = DASHBOARD_ROLES

    def get(self, request):
        start_date, end_date, start_at, end_at = _report_range(request)
        inquiries = Inquiry.objects.filter(organization=request.organization).exclude(
            status=InquiryStatus.SPAM
        )
        source = request.query_params.get("source", "").strip().upper()
        campaign = request.query_params.get("campaign", "").strip()
        page_id = request.query_params.get("page_id", "").strip()
        owner_id = request.query_params.get("owner_id", "").strip()
        group_by = request.query_params.get("group_by", "source").strip().lower()
        allowed_groups = {"date", "source", "page", "owner", "campaign"}
        if group_by not in allowed_groups:
            raise ValidationError(
                {"group_by": "分组必须是 date、source、page、owner 或 campaign。"}
            )
        if source:
            if source not in ShareLinkSource.values:
                raise ValidationError({"source": "不支持的归因渠道。"})
            inquiries = inquiries.filter(share_link__source=source)
        if campaign:
            inquiries = inquiries.filter(share_link__campaign=campaign)
        if page_id:
            try:
                page_uuid = UUID(page_id)
            except ValueError as error:
                raise ValidationError({"page_id": "必须是有效 UUID。"}) from error
            inquiries = inquiries.filter(page_id=page_uuid)
        if owner_id:
            try:
                owner_number = int(owner_id)
            except ValueError as error:
                raise ValidationError({"owner_id": "必须是有效用户 ID。"}) from error
            inquiries = inquiries.filter(share_link__owner_id=owner_number)

        created = list(
            inquiries.filter(created_at__gte=start_at, created_at__lt=end_at).select_related(
                "page", "share_link__owner"
            )
        )
        won = list(
            inquiries.filter(
                status=InquiryStatus.WON,
                closed_at__gte=start_at,
                closed_at__lt=end_at,
            ).select_related("page", "share_link__owner")
        )
        accepted_versions = list(
            QuoteVersion.objects.filter(
                organization=request.organization,
                status="ACCEPTED",
                accepted_for_quotes__isnull=False,
                buyer_decided_at__gte=start_at,
                buyer_decided_at__lt=end_at,
                quote__inquiry__in=inquiries,
            ).select_related("quote__inquiry__page", "quote__inquiry__share_link__owner")
        )
        rows = {}

        def group_dimension(inquiry, event_at):
            link = inquiry.share_link
            owner = link.owner if link else None
            values = {
                "date": timezone.localtime(event_at).date().isoformat(),
                "source": link.source if link else "DIRECT",
                "page": str(inquiry.page_id) if inquiry.page_id else "unassigned",
                "owner": str(owner.id) if owner else "unassigned",
                "campaign": link.campaign if link and link.campaign else "unassigned",
            }
            key = values[group_by]
            metadata = {
                "date": values["date"] if group_by == "date" else None,
                "source": values["source"] if group_by == "source" else None,
                "page_id": (
                    str(inquiry.page_id) if group_by == "page" and inquiry.page_id else None
                ),
                "page_name": inquiry.page.name if group_by == "page" and inquiry.page else None,
                "owner_id": str(owner.id) if group_by == "owner" and owner else None,
                "owner_email": owner.email if group_by == "owner" and owner else None,
                "campaign": values["campaign"] if group_by == "campaign" else None,
            }
            label = {
                "date": values["date"],
                "source": values["source"],
                "page": inquiry.page.name if inquiry.page else "未分配页面",
                "owner": owner.email if owner else "未分配负责人",
                "campaign": values["campaign"],
            }[group_by]
            return key, label, metadata

        def row_for(inquiry, event_at):
            key, label, metadata = group_dimension(inquiry, event_at)
            if key not in rows:
                rows[key] = {
                    "group_by": group_by,
                    "key": key,
                    "label": label,
                    **metadata,
                    "created_inquiries": 0,
                    "created_and_eventually_won": 0,
                    "won_closed": 0,
                    "accepted_quote_amounts": {},
                }
            return rows[key]

        for inquiry in created:
            row = row_for(inquiry, inquiry.created_at)
            row["created_inquiries"] += 1
            if inquiry.status == InquiryStatus.WON:
                row["created_and_eventually_won"] += 1
        for inquiry in won:
            row_for(inquiry, inquiry.closed_at)["won_closed"] += 1
        accepted_totals = defaultdict(Decimal)
        for version in accepted_versions:
            inquiry = version.quote.inquiry
            row = row_for(inquiry, version.buyer_decided_at)
            currency = version.currency
            row["accepted_quote_amounts"][currency] = str(
                Decimal(row["accepted_quote_amounts"].get(currency, "0")) + version.total_amount
            )
            accepted_totals[currency] += version.total_amount
        result_rows = sorted(
            rows.values(),
            key=lambda row: (-row["won_closed"], -row["created_inquiries"], row["key"]),
        )
        for row in result_rows:
            row["cohort_win_rate"] = _percentage(
                row["created_and_eventually_won"],
                row["created_inquiries"],
            )
        return Response(
            {
                "range": {"from": start_date.isoformat(), "to": end_date.isoformat()},
                "filters": {
                    "source": source or None,
                    "campaign": campaign or None,
                    "page_id": page_id or None,
                    "owner_id": owner_id or None,
                    "group_by": group_by,
                },
                "definitions": {
                    "created_inquiries": "Inquiry.created_at 落在范围内，排除 SPAM。",
                    "created_and_eventually_won": (
                        "本期 created_inquiries 中当前权威状态为 WON 的同 cohort 询价。"
                    ),
                    "cohort_win_rate": (
                        "created_and_eventually_won / created_inquiries；不是本期结案事件比率。"
                    ),
                    "won_closed": "权威 Inquiry.status=WON 且 closed_at 落在范围内。",
                    "accepted_quote_amounts": (
                        "买家在本期接受的冻结 QuoteVersion.total_amount，按币种分开；"
                        "不使用询价意向金额，也不跨币种相加。"
                    ),
                    "attribution_key": ("Inquiry.share_link；无分享链接的询价归为 DIRECT。"),
                    "tracking_events_used": False,
                },
                "totals": {
                    "created_inquiries": len(created),
                    "created_and_eventually_won": sum(
                        inquiry.status == InquiryStatus.WON for inquiry in created
                    ),
                    "cohort_win_rate": _percentage(
                        sum(inquiry.status == InquiryStatus.WON for inquiry in created),
                        len(created),
                    ),
                    "won_closed": len(won),
                },
                "authoritative_revenue": {
                    "source": "accepted_quote_versions",
                    "amounts_by_currency": {
                        currency: str(amount)
                        for currency, amount in sorted(accepted_totals.items())
                    },
                },
                "rows": result_rows,
            }
        )
