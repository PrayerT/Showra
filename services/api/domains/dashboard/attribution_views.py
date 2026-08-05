from datetime import datetime, time, timedelta

from django.http import HttpResponse
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import OrganizationRole
from domains.common.api import OrganizationContextMixin

from .attribution import (
    attribution_summary,
    build_attribution_query,
    detail_csv,
    detail_queryset,
    serialize_detail,
)

ATTRIBUTION_ROLES = {OrganizationRole.OWNER, OrganizationRole.ADMIN}


def _date_param(request, name):
    raw = request.query_params.get(name, "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as error:
        raise ValidationError({name: "日期必须使用 YYYY-MM-DD 格式。"}) from error


def attribution_report_range(request):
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
        datetime.combine(end_date + timedelta(days=1), time.min), current_timezone
    )
    return start_date, end_date, start_at, end_at


def _query(request):
    return build_attribution_query(request, attribution_report_range(request))


class AttributionSummaryView(OrganizationContextMixin, APIView):
    required_roles = ATTRIBUTION_ROLES

    def get(self, request):
        return Response(attribution_summary(_query(request)))


class AttributionDetailPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200


class AttributionDetailView(OrganizationContextMixin, APIView):
    required_roles = ATTRIBUTION_ROLES

    def get(self, request):
        query = _query(request)
        metric = request.query_params.get("metric", "").strip()
        queryset = detail_queryset(query, metric)
        paginator = AttributionDetailPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return Response(
            {
                "range": query.range_payload,
                "filters": query.filters_payload,
                "metric": metric,
                "count": paginator.page.paginator.count,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
                "results": [serialize_detail(metric, record) for record in page],
            }
        )


class AttributionExportView(OrganizationContextMixin, APIView):
    required_roles = ATTRIBUTION_ROLES

    def get(self, request):
        query = _query(request)
        metric = request.query_params.get("metric", "").strip()
        records = [serialize_detail(metric, record) for record in detail_queryset(query, metric)]
        response = HttpResponse(detail_csv(records), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="showra-attribution-{metric}-{query.start_date}-'
            f'{query.end_date}.csv"'
        )
        response["X-Showra-Attribution-Mode"] = query.metric_mode
        if query.group_key:
            response["X-Showra-Attribution-Group-Key"] = query.group_key
        if query.currency:
            response["X-Showra-Attribution-Currency"] = query.currency
        return response
