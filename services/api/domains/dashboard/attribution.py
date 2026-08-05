import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from uuid import UUID

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from domains.analytics.models import BuyerSession, TrackingEvent
from domains.inquiries.models import Inquiry, InquiryStatus
from domains.pages.models import ShareLinkSource
from domains.transactions.models import QuoteVersion

ATTRIBUTION_METRICS = {
    "attributed_sessions",
    "page_views",
    "product_views",
    "cart_adds",
    "created_inquiries",
    "won_closed",
    "accepted_revenue",
}
ATTRIBUTION_GROUPS = {"date", "source", "page", "owner", "campaign", "link"}
ATTRIBUTION_MODES = {"period", "cohort"}
DEFAULT_OBSERVATION_WINDOW_DAYS = 90
MAX_OBSERVATION_WINDOW_DAYS = 3650


@dataclass(frozen=True)
class AttributionQuery:
    organization: object
    start_date: object
    end_date: object
    start_at: object
    end_at: object
    metric_mode: str
    observation_window_days: int
    cutoff_at: object
    source: str
    campaign: str
    page_id: UUID | None
    owner_id: int | None
    link_id: UUID | None
    group_by: str
    group_key: str
    currency: str

    @property
    def filters_payload(self):
        return {
            "source": self.source or None,
            "campaign": self.campaign or None,
            "page_id": str(self.page_id) if self.page_id else None,
            "owner_id": str(self.owner_id) if self.owner_id else None,
            "link_id": str(self.link_id) if self.link_id else None,
            "group_by": self.group_by,
            "group_key": self.group_key or None,
            "currency": self.currency or None,
            "metric_mode": self.metric_mode,
            "observation_window_days": self.observation_window_days,
        }

    @property
    def range_payload(self):
        return {
            "from": self.start_date.isoformat(),
            "to": self.end_date.isoformat(),
            "timezone": str(timezone.get_current_timezone()),
            "start_inclusive": self.start_at,
            "end_exclusive": self.end_at,
            "cohort_cutoff_exclusive": self.cutoff_at if self.metric_mode == "cohort" else None,
        }

    def inquiry_base(self):
        inquiries = Inquiry.objects.filter(organization=self.organization).exclude(
            status=InquiryStatus.SPAM
        )
        if self.source:
            if self.source == ShareLinkSource.DIRECT:
                inquiries = inquiries.filter(
                    Q(attribution_source=ShareLinkSource.DIRECT)
                    | Q(attribution_link_id__isnull=True)
                )
            else:
                inquiries = inquiries.filter(attribution_source=self.source)
        if self.campaign:
            inquiries = inquiries.filter(attribution_campaign=self.campaign)
        if self.page_id:
            inquiries = inquiries.filter(attribution_page_id=self.page_id)
        if self.owner_id:
            inquiries = inquiries.filter(attribution_owner_id=self.owner_id)
        if self.link_id:
            inquiries = inquiries.filter(attribution_link_id=self.link_id)
        if self.group_key:
            if self.group_by == "source":
                if self.group_key == ShareLinkSource.DIRECT:
                    inquiries = inquiries.filter(
                        Q(attribution_source=ShareLinkSource.DIRECT)
                        | Q(attribution_link_id__isnull=True)
                    )
                else:
                    inquiries = inquiries.filter(attribution_source=self.group_key)
            elif self.group_by == "campaign":
                campaign = "" if self.group_key == "unassigned" else self.group_key
                inquiries = inquiries.filter(attribution_campaign=campaign)
            elif self.group_by == "page":
                inquiries = (
                    inquiries.filter(attribution_page_id__isnull=True)
                    if self.group_key == "unassigned"
                    else inquiries.filter(attribution_page_id=UUID(self.group_key))
                )
            elif self.group_by == "owner":
                inquiries = (
                    inquiries.filter(attribution_owner_id__isnull=True)
                    if self.group_key == "unassigned"
                    else inquiries.filter(attribution_owner_id=int(self.group_key))
                )
            elif self.group_by == "link":
                inquiries = (
                    inquiries.filter(attribution_link_id__isnull=True)
                    if self.group_key == "unassigned"
                    else inquiries.filter(attribution_link_id=UUID(self.group_key))
                )
        return inquiries

    def session_base(self):
        sessions = BuyerSession.objects.filter(organization=self.organization)
        if self.source:
            if self.source == ShareLinkSource.DIRECT:
                sessions = sessions.filter(
                    Q(attribution_source=ShareLinkSource.DIRECT) | Q(attribution_source="")
                )
            else:
                sessions = sessions.filter(attribution_source=self.source)
        if self.campaign:
            sessions = sessions.filter(attribution_campaign=self.campaign)
        if self.page_id:
            sessions = sessions.filter(attribution_page_id=self.page_id)
        if self.owner_id:
            sessions = sessions.filter(attribution_owner_id=self.owner_id)
        if self.link_id:
            sessions = sessions.filter(attribution_link_id=self.link_id)
        if self.group_key and self.group_by != "date":
            if self.group_by == "source":
                if self.group_key == ShareLinkSource.DIRECT:
                    sessions = sessions.filter(
                        Q(attribution_source=ShareLinkSource.DIRECT) | Q(attribution_source="")
                    )
                else:
                    sessions = sessions.filter(attribution_source=self.group_key)
            elif self.group_by == "campaign":
                sessions = sessions.filter(
                    attribution_campaign="" if self.group_key == "unassigned" else self.group_key
                )
            elif self.group_by == "page":
                sessions = (
                    sessions.filter(attribution_page_id__isnull=True)
                    if self.group_key == "unassigned"
                    else sessions.filter(attribution_page_id=UUID(self.group_key))
                )
            elif self.group_by == "owner":
                sessions = (
                    sessions.filter(attribution_owner_id__isnull=True)
                    if self.group_key == "unassigned"
                    else sessions.filter(attribution_owner_id=int(self.group_key))
                )
            elif self.group_by == "link":
                sessions = (
                    sessions.filter(attribution_link_id__isnull=True)
                    if self.group_key == "unassigned"
                    else sessions.filter(attribution_link_id=UUID(self.group_key))
                )
        return sessions

    def access_metric_querysets(self):
        sessions = self.session_base()
        attributed_sessions = sessions.filter(
            first_seen_at__gte=self.start_at, first_seen_at__lt=self.end_at
        )
        events = TrackingEvent.objects.filter(
            organization=self.organization,
            session__in=sessions,
            occurred_at__gte=self.start_at,
            occurred_at__lt=self.end_at,
        )
        if self.group_by == "date" and self.group_key:
            attributed_sessions = attributed_sessions.filter(first_seen_at__date=self.group_key)
            events = events.filter(occurred_at__date=self.group_key)
        return {
            "attributed_sessions": attributed_sessions,
            "page_views": events.filter(event_type="page_view"),
            "product_views": events.filter(event_type="product_view"),
            "cart_adds": events.filter(event_type="inquiry_cart_add"),
        }

    def metric_querysets(self):
        base = self.inquiry_base()
        created = base.filter(created_at__gte=self.start_at, created_at__lt=self.end_at)
        if self.group_by == "date" and self.group_key:
            created = created.filter(created_at__date=self.group_key)
        if self.metric_mode == "cohort":
            won = created.filter(
                status=InquiryStatus.WON,
                closed_at__lt=self.cutoff_at,
            )
            accepted = QuoteVersion.objects.filter(
                organization=self.organization,
                status="ACCEPTED",
                accepted_for_quotes__isnull=False,
                quote__inquiry__in=created,
                buyer_decided_at__lt=self.cutoff_at,
            ).distinct()
        else:
            won = base.filter(
                status=InquiryStatus.WON,
                closed_at__gte=self.start_at,
                closed_at__lt=self.end_at,
            )
            if self.group_by == "date" and self.group_key:
                won = won.filter(closed_at__date=self.group_key)
            accepted = QuoteVersion.objects.filter(
                organization=self.organization,
                status="ACCEPTED",
                accepted_for_quotes__isnull=False,
                quote__inquiry__in=base,
                buyer_decided_at__gte=self.start_at,
                buyer_decided_at__lt=self.end_at,
            ).distinct()
            if self.group_by == "date" and self.group_key:
                accepted = accepted.filter(buyer_decided_at__date=self.group_key)
        if self.currency:
            accepted = accepted.filter(currency=self.currency)
        return {
            **self.access_metric_querysets(),
            "created_inquiries": created,
            "won_closed": won,
            "accepted_revenue": accepted,
        }

    def event_at(self, metric, inquiry, version=None):
        if self.metric_mode == "cohort" or metric == "created_inquiries":
            return inquiry.created_at
        if metric == "won_closed":
            return inquiry.closed_at
        return version.buyer_decided_at


def _parse_uuid(request, name):
    raw = request.query_params.get(name, "").strip()
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError as error:
        raise ValidationError({name: "必须是有效 UUID。"}) from error


def build_attribution_query(request, report_range):
    start_date, end_date, start_at, end_at = report_range
    source = request.query_params.get("source", "").strip().upper()
    if source and source not in ShareLinkSource.values:
        raise ValidationError({"source": "不支持的归因渠道。"})
    owner_raw = request.query_params.get("owner_id", "").strip()
    try:
        owner_id = int(owner_raw) if owner_raw else None
        if owner_id is not None and owner_id < 1:
            raise ValueError
    except ValueError as error:
        raise ValidationError({"owner_id": "必须是有效用户 ID。"}) from error
    group_by = request.query_params.get("group_by", "source").strip().lower()
    if group_by not in ATTRIBUTION_GROUPS:
        raise ValidationError(
            {"group_by": "分组必须是 date、source、page、owner、campaign 或 link。"}
        )
    group_key = request.query_params.get("group_key", "").strip()
    if group_key:
        if group_by == "source" and group_key not in ShareLinkSource.values:
            raise ValidationError({"group_key": "来源分组键无效。"})
        if group_by in {"page", "link"} and group_key != "unassigned":
            try:
                UUID(group_key)
            except ValueError as error:
                raise ValidationError({"group_key": "页面或链接分组键必须是 UUID。"}) from error
        if group_by == "owner" and group_key != "unassigned":
            try:
                if int(group_key) < 1:
                    raise ValueError
            except ValueError as error:
                raise ValidationError({"group_key": "负责人分组键必须是有效用户 ID。"}) from error
        if group_by == "date":
            try:
                datetime.strptime(group_key, "%Y-%m-%d")
            except ValueError as error:
                raise ValidationError({"group_key": "日期分组键必须使用 YYYY-MM-DD。"}) from error
    currency = request.query_params.get("currency", "").strip().upper()
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValidationError({"currency": "币种必须是三个大写英文字母。"})
    # Cohort preserves the original endpoint's conversion-oriented default.  The
    # UI can request period explicitly for operating-period revenue/outcomes.
    metric_mode = request.query_params.get("metric_mode", "cohort").strip().lower()
    if metric_mode not in ATTRIBUTION_MODES:
        raise ValidationError({"metric_mode": "统计模式必须是 period 或 cohort。"})
    window_raw = request.query_params.get(
        "observation_window_days", str(DEFAULT_OBSERVATION_WINDOW_DAYS)
    ).strip()
    try:
        observation_window_days = int(window_raw)
        if not 0 <= observation_window_days <= MAX_OBSERVATION_WINDOW_DAYS:
            raise ValueError
    except ValueError as error:
        raise ValidationError(
            {
                "observation_window_days": (
                    f"观察窗口必须是 0 到 {MAX_OBSERVATION_WINDOW_DAYS} 天的整数。"
                )
            }
        ) from error
    cutoff_at = end_at + timedelta(days=observation_window_days)
    return AttributionQuery(
        organization=request.organization,
        start_date=start_date,
        end_date=end_date,
        start_at=start_at,
        end_at=end_at,
        metric_mode=metric_mode,
        observation_window_days=observation_window_days,
        cutoff_at=cutoff_at,
        source=source,
        campaign=request.query_params.get("campaign", "").strip(),
        page_id=_parse_uuid(request, "page_id"),
        owner_id=owner_id,
        link_id=_parse_uuid(request, "link_id"),
        group_by=group_by,
        group_key=group_key,
        currency=currency,
    )


def percentage(numerator, denominator):
    if not denominator:
        return None
    value = Decimal(numerator) * Decimal("100") / Decimal(denominator)
    return float(value.quantize(Decimal("0.01")))


def group_dimension(query, inquiry, event_at):
    values = {
        "date": timezone.localtime(event_at).date().isoformat(),
        "source": inquiry.attribution_source or "DIRECT",
        "page": str(inquiry.attribution_page_id) if inquiry.attribution_page_id else "unassigned",
        "owner": (
            str(inquiry.attribution_owner_id)
            if inquiry.attribution_owner_id is not None
            else "unassigned"
        ),
        "campaign": inquiry.attribution_campaign or "unassigned",
        "link": str(inquiry.attribution_link_id) if inquiry.attribution_link_id else "unassigned",
    }
    key = values[query.group_by]
    metadata = {
        "date": values["date"] if query.group_by == "date" else None,
        "source": values["source"] if query.group_by == "source" else None,
        "page_id": (
            str(inquiry.attribution_page_id)
            if query.group_by == "page" and inquiry.attribution_page_id
            else None
        ),
        "page_name": (inquiry.attribution_page_name if query.group_by == "page" else None),
        "owner_id": (
            str(inquiry.attribution_owner_id)
            if query.group_by == "owner" and inquiry.attribution_owner_id is not None
            else None
        ),
        "owner_label": (inquiry.attribution_owner_label if query.group_by == "owner" else None),
        # Kept for the existing web client while the frozen label becomes canonical.
        "owner_email": (inquiry.attribution_owner_label if query.group_by == "owner" else None),
        "campaign": values["campaign"] if query.group_by == "campaign" else None,
        "link_id": (
            str(inquiry.attribution_link_id)
            if query.group_by == "link" and inquiry.attribution_link_id
            else None
        ),
    }
    labels = {
        "date": values["date"],
        "source": values["source"],
        "page": inquiry.attribution_page_name or "未分配页面",
        "owner": inquiry.attribution_owner_label or "未分配负责人",
        "campaign": values["campaign"],
        "link": values["link"],
    }
    return key, labels[query.group_by], metadata


def attribution_summary(query):
    metrics = query.metric_querysets()
    attributed_sessions = list(metrics["attributed_sessions"])
    page_views = list(metrics["page_views"].select_related("session"))
    product_views = list(metrics["product_views"].select_related("session"))
    cart_adds = list(metrics["cart_adds"].select_related("session"))
    created = list(metrics["created_inquiries"])
    won = list(metrics["won_closed"])
    accepted = list(metrics["accepted_revenue"].select_related("quote__inquiry"))
    rows = {}

    def row_for(inquiry, event_at):
        key, label, metadata = group_dimension(query, inquiry, event_at)
        if key not in rows:
            rows[key] = {
                "group_by": query.group_by,
                "key": key,
                "label": label,
                **metadata,
                "created_inquiries": 0,
                "created_and_eventually_won": 0,
                "won_closed": 0,
                "accepted_quote_amounts": {},
                "attributed_sessions": 0,
                "page_views": 0,
                "product_views": 0,
                "cart_adds": 0,
            }
        return rows[key]

    for session in attributed_sessions:
        row_for(session, session.first_seen_at)["attributed_sessions"] += 1
    for metric, events in (
        ("page_views", page_views),
        ("product_views", product_views),
        ("cart_adds", cart_adds),
    ):
        for event in events:
            row_for(event.session, event.occurred_at)[metric] += 1

    won_ids = {inquiry.id for inquiry in won}
    for inquiry in created:
        row = row_for(inquiry, inquiry.created_at)
        row["created_inquiries"] += 1
        if inquiry.id in won_ids:
            row["created_and_eventually_won"] += 1
    for inquiry in won:
        event_at = query.event_at("won_closed", inquiry)
        row_for(inquiry, event_at)["won_closed"] += 1

    accepted_totals = defaultdict(Decimal)
    for version in accepted:
        inquiry = version.quote.inquiry
        event_at = query.event_at("accepted_revenue", inquiry, version)
        row = row_for(inquiry, event_at)
        currency = version.currency
        amount = Decimal(row["accepted_quote_amounts"].get(currency, "0"))
        row["accepted_quote_amounts"][currency] = str(amount + version.total_amount)
        accepted_totals[currency] += version.total_amount

    result_rows = sorted(
        rows.values(),
        key=lambda row: (-row["won_closed"], -row["created_inquiries"], row["key"]),
    )
    for row in result_rows:
        if query.metric_mode == "cohort":
            row["cohort_win_rate"] = percentage(
                row["created_and_eventually_won"], row["created_inquiries"]
            )
        else:
            row["created_and_eventually_won"] = None
            row["cohort_win_rate"] = None
    won_count = len(won)
    return {
        "range": query.range_payload,
        "filters": query.filters_payload,
        "definitions": {
            "metric_mode": (
                "期间视图：新增按 created_at，成交按 closed_at，成交额按买家接受时间分别入账。"
                if query.metric_mode == "period"
                else (
                    "Cohort 视图：仅取范围内创建的询价；成交和接受报价必须发生在固定的 "
                    "cohort_cutoff_exclusive 之前。"
                )
            ),
            "created_inquiries": "Inquiry.created_at 落在范围内，排除 SPAM。",
            "created_and_eventually_won": (
                "仅 Cohort 模式使用：范围内创建且 closed_at 早于固定 cutoff 的 WON 询价。"
            ),
            "cohort_win_rate": (
                "仅 Cohort 模式计算 created_and_eventually_won / created_inquiries；"
                "期间模式不计算转化率。"
            ),
            "won_closed": (
                "期间模式按 closed_at 入账；Cohort 模式归回询价创建批次并受固定 cutoff 限制。"
            ),
            "accepted_quote_amounts": (
                "权威 accepted QuoteVersion.total_amount，按币种分开且不跨币种相加。"
            ),
            "attribution_key": (
                "Inquiry 创建时冻结的 source/campaign/owner/link/page 快照；"
                "分享链接后续编辑不改写历史。无链接与显式 DIRECT 均归 DIRECT。"
            ),
            "cohort_cutoff": (
                "报告结束日次日 00:00 加 observation_window_days；固定由查询日期和窗口推导，"
                "不使用当前时间或当前 WON 状态代替历史关闭时间。"
            ),
            # Inquiry conversion/revenue attribution never infers source from
            # tracking events; only the explicitly named access funnel does.
            "tracking_events_used": False,
            "access_tracking_events_used": True,
            "access_funnel": (
                "BuyerSession 创建时冻结的访问归因；session 按 page + share-link/direct "
                "访问上下文区分。事件按唯一 event_id 去重并按 occurred_at 入账。"
            ),
        },
        "totals": {
            "created_inquiries": len(created),
            "created_and_eventually_won": won_count if query.metric_mode == "cohort" else None,
            "cohort_win_rate": (
                percentage(won_count, len(created)) if query.metric_mode == "cohort" else None
            ),
            "won_closed": won_count,
        },
        "access_funnel": {
            "attributed_sessions": len(attributed_sessions),
            "page_views": len(page_views),
            "product_views": len(product_views),
            "cart_adds": len(cart_adds),
        },
        "authoritative_revenue": {
            "source": "accepted_quote_versions",
            "amounts_by_currency": {
                currency: str(amount) for currency, amount in sorted(accepted_totals.items())
            },
        },
        "rows": result_rows,
    }


def detail_queryset(query, metric):
    if metric not in ATTRIBUTION_METRICS:
        raise ValidationError(
            {
                "metric": (
                    "明细指标必须是 attributed_sessions、page_views、product_views、cart_adds、"
                    "created_inquiries、won_closed 或 accepted_revenue。"
                )
            }
        )
    queryset = query.metric_querysets()[metric]
    if metric == "attributed_sessions":
        return queryset.order_by("-first_seen_at", "-id")
    if metric in {"page_views", "product_views", "cart_adds"}:
        return queryset.select_related("session", "product").order_by("-occurred_at", "-id")
    if metric == "accepted_revenue":
        return queryset.select_related("quote__inquiry__contact").order_by(
            "-buyer_decided_at", "-id"
        )
    return queryset.select_related("contact").order_by(
        "-created_at" if metric == "created_inquiries" else "-closed_at",
        "-id",
    )


def serialize_detail(metric, record):
    if metric in {"attributed_sessions", "page_views", "product_views", "cart_adds"}:
        session = record if metric == "attributed_sessions" else record.session
        event = None if metric == "attributed_sessions" else record
        return {
            "metric": metric,
            "event_at": session.first_seen_at if event is None else event.occurred_at,
            "buyer_session": {
                "id": str(session.id),
                "anonymous_id": session.anonymous_id,
                "identity_level": session.identity_level,
                "attribution": {
                    "source": session.attribution_source or "DIRECT",
                    "campaign": session.attribution_campaign or None,
                    "owner_id": (
                        str(session.attribution_owner_id)
                        if session.attribution_owner_id is not None
                        else None
                    ),
                    "owner_label": session.attribution_owner_label or None,
                    "link_id": (
                        str(session.attribution_link_id) if session.attribution_link_id else None
                    ),
                    "page_id": (
                        str(session.attribution_page_id) if session.attribution_page_id else None
                    ),
                    "page_name": session.attribution_page_name or None,
                    "captured_at": session.attribution_captured_at,
                },
            },
            "tracking_event": (
                {
                    "id": str(event.id),
                    "event_id": str(event.event_id),
                    "event_type": event.event_type,
                    "product_id": str(event.product_id) if event.product_id else None,
                }
                if event
                else None
            ),
            "inquiry": None,
            "accepted_quote_version": None,
        }
    version = record if metric == "accepted_revenue" else None
    inquiry = version.quote.inquiry if version else record
    return {
        "metric": metric,
        "event_at": (
            inquiry.created_at
            if metric == "created_inquiries"
            else inquiry.closed_at
            if metric == "won_closed"
            else version.buyer_decided_at
        ),
        "inquiry": {
            "id": str(inquiry.id),
            "number": inquiry.number,
            "status": inquiry.status,
            "created_at": inquiry.created_at,
            "closed_at": inquiry.closed_at,
            "buyer_name": inquiry.contact.name,
            "buyer_company": inquiry.contact.company,
            "attribution": {
                "source": inquiry.attribution_source or "DIRECT",
                "campaign": inquiry.attribution_campaign or None,
                "owner_id": (
                    str(inquiry.attribution_owner_id)
                    if inquiry.attribution_owner_id is not None
                    else None
                ),
                "owner_label": inquiry.attribution_owner_label or None,
                "link_id": (
                    str(inquiry.attribution_link_id) if inquiry.attribution_link_id else None
                ),
                "page_id": (
                    str(inquiry.attribution_page_id) if inquiry.attribution_page_id else None
                ),
                "page_name": inquiry.attribution_page_name or None,
                "captured_at": inquiry.attribution_captured_at,
            },
        },
        "accepted_quote_version": (
            {
                "id": str(version.id),
                "quote_id": str(version.quote_id),
                "quote_number": version.quote.number,
                "version": version.version,
                "currency": version.currency,
                "total_amount": str(version.total_amount),
                "buyer_decided_at": version.buyer_decided_at,
                "snapshot_hash": version.snapshot_hash,
            }
            if version
            else None
        ),
    }


def detail_csv(records):
    def csv_safe(value):
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + value
        return value

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "metric",
            "event_at",
            "buyer_session_id",
            "tracking_event_id",
            "tracking_event_uuid",
            "inquiry_id",
            "inquiry_number",
            "inquiry_status",
            "buyer_name",
            "buyer_company",
            "source",
            "campaign",
            "owner_id",
            "owner_label",
            "link_id",
            "page_id",
            "page_name",
            "quote_version_id",
            "quote_number",
            "quote_version",
            "currency",
            "accepted_amount",
            "accepted_at",
        ]
    )
    for record in records:
        inquiry = record["inquiry"] or {}
        buyer_session = record.get("buyer_session") or {}
        attribution = inquiry.get("attribution") or buyer_session.get("attribution") or {}
        tracking_event = record.get("tracking_event") or {}
        version = record["accepted_quote_version"] or {}
        writer.writerow(
            [
                csv_safe(value)
                for value in [
                    record["metric"],
                    record["event_at"].isoformat() if record["event_at"] else "",
                    buyer_session.get("id", ""),
                    tracking_event.get("id", ""),
                    tracking_event.get("event_id", ""),
                    inquiry.get("id", ""),
                    inquiry.get("number", ""),
                    inquiry.get("status", tracking_event.get("event_type", "")),
                    inquiry.get("buyer_name", ""),
                    inquiry.get("buyer_company", ""),
                    attribution.get("source", "DIRECT"),
                    attribution.get("campaign") or "",
                    attribution.get("owner_id") or "",
                    attribution.get("owner_label") or "",
                    attribution.get("link_id") or "",
                    attribution.get("page_id") or "",
                    attribution.get("page_name") or "",
                    version.get("id", ""),
                    version.get("quote_number", ""),
                    version.get("version", ""),
                    version.get("currency", ""),
                    version.get("total_amount", ""),
                    (
                        version["buyer_decided_at"].isoformat()
                        if version.get("buyer_decided_at")
                        else ""
                    ),
                ]
            ]
        )
    return "\ufeff" + output.getvalue()
