from django.db import models, transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.analytics.models import TrackingEvent
from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe
from domains.common.state_machine import InvalidStateTransition
from domains.products.models import Product, ProductStatus
from domains.products.serializers import PublicProductSerializer

from .access import (
    AccessGrantExpired,
    AccessGrantInvalid,
    issue_access_grant,
    password_is_valid,
    public_page_state,
    validate_access_grant,
)
from .growth_pages import (
    GrowthManagedPageMutationDenied,
    GrowthPageIntegrityError,
    frozen_public_payload_for_growth_page,
    is_growth_managed_page,
)
from .models import ShareLink, SharePage, SharePageStatus, SharePageType
from .serializers import (
    PAGE_LOCALIZATION_REQUIRED_FIELDS,
    PublicSharePageSerializer,
    ShareLinkSerializer,
    SharePageSerializer,
)
from .state_machines import SHARE_PAGE_STATE_MACHINE

PAGE_WRITE_ROLES = {"OWNER", "ADMIN", "SALES"}


def _require_user_managed_page(page):
    if is_growth_managed_page(page):
        raise GrowthManagedPageMutationDenied()


def _page_localization_coverage(page, entries):
    required = len(entries)
    published = 0
    missing = []
    default_language = page.organization.default_language
    for entry in entries:
        product = entry.product
        if page.language == default_language:
            missing_fields = [
                field
                for field in ("name", "description")
                if not isinstance(getattr(product, field), dict)
                or getattr(product, field).get("confirmation_status") != "confirmed"
                or not str(getattr(product, field).get("value") or "").strip()
            ]
        else:
            localization = product.localizations.filter(language=page.language).first()
            missing_fields = []
            if localization is None or localization.status != "PUBLISHED":
                missing_fields.append("localization.status")
            elif not localization.name.strip():
                missing_fields.append("name")
            elif not localization.description.strip():
                missing_fields.append("description")
            elif not localization.selling_points:
                missing_fields.append("selling_points")
        if missing_fields:
            missing.append(
                {
                    "product_id": str(product.id),
                    "language": page.language,
                    "fields": missing_fields,
                    "fix_url": (
                        f"/products/{product.id}?tab=translations&language={page.language}"
                    ),
                }
            )
        else:
            published += 1
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    page_copy = (configuration.get("localizations") or {}).get(page.language, {})
    page_copy_missing = []
    if page.language != default_language:
        if not isinstance(page_copy, dict):
            page_copy = {}
        page_copy_missing = [
            field
            for field in PAGE_LOCALIZATION_REQUIRED_FIELDS
            if not str(page_copy.get(field, "")).strip()
        ]
    return {
        "required": required,
        "published": published,
        "missing": missing,
        "page_copy": {
            "language": page.language,
            "required": len(PAGE_LOCALIZATION_REQUIRED_FIELDS),
            "completed": len(PAGE_LOCALIZATION_REQUIRED_FIELDS) - len(page_copy_missing),
            "missing": page_copy_missing,
            "fix_url": f"/pages/{page.id}?step=content&language={page.language}",
        },
    }


def _page_queryset(organization):
    return (
        SharePage.objects.filter(organization=organization)
        .prefetch_related("page_products__product", "share_links")
        .annotate(product_count=Count("page_products"))
    )


class SharePageListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PAGE_WRITE_ROLES}

    def get(self, request):
        pages = _page_queryset(request.organization).order_by("-updated_at")
        return Response(SharePageSerializer(pages, many=True).data)

    def post(self, request):
        def create():
            serializer = SharePageSerializer(data=request.data, context={"request": request})
            serializer.is_valid(raise_exception=True)
            page = serializer.save(organization=request.organization)
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="share_page.created",
                entity_type="SharePage",
                entity_id=page.id,
                after=json_safe(SharePageSerializer(page).data),
            )
            return Response(
                SharePageSerializer(page).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class SharePageDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": PAGE_WRITE_ROLES, "DELETE": PAGE_WRITE_ROLES}

    def get_object(self, request, page_id):
        return get_object_or_404(_page_queryset(request.organization), id=page_id)

    def get(self, request, page_id):
        return Response(SharePageSerializer(self.get_object(request, page_id)).data)

    @transaction.atomic
    def patch(self, request, page_id):
        page = self.get_object(request, page_id)
        _require_user_managed_page(page)
        serializer = SharePageSerializer(
            page, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        page = serializer.save()
        return Response(SharePageSerializer(page).data)

    def delete(self, request, page_id):
        page = self.get_object(request, page_id)
        _require_user_managed_page(page)
        _transition_page(page, SharePageStatus.ARCHIVED, request.user, "share_page.archived")
        return Response(status=status.HTTP_204_NO_CONTENT)


def _transition_page(page, target, actor, action):
    try:
        SHARE_PAGE_STATE_MACHINE.require_transition(page.status, target)
    except InvalidStateTransition as error:
        raise ValidationError({"status": str(error)}) from error
    before = page.status
    page.status = target
    fields = ["status", "updated_at"]
    if target == SharePageStatus.PUBLISHED:
        page.published_at = timezone.now()
        fields.append("published_at")
    page.save(update_fields=fields)
    AuditLog.objects.create(
        organization=page.organization,
        actor=actor,
        action=action,
        entity_type="SharePage",
        entity_id=page.id,
        before={"status": before},
        after={"status": target},
    )


class SharePageTransitionView(OrganizationContextMixin, APIView):
    required_roles = PAGE_WRITE_ROLES

    def post(self, request, page_id, action):
        page = get_object_or_404(SharePage, id=page_id, organization=request.organization)
        _require_user_managed_page(page)
        targets = {
            "publish": SharePageStatus.PUBLISHED,
            "pause": SharePageStatus.PAUSED,
            "resume": SharePageStatus.PUBLISHED,
            "archive": SharePageStatus.ARCHIVED,
        }
        if action not in targets:
            raise NotFound()
        if action in {"publish", "resume"}:
            entries = list(
                page.page_products.filter(is_visible=True)
                .select_related("product")
                .prefetch_related("product__localizations")
            )
            if not entries:
                raise ValidationError({"products": "至少需要一个已发布产品。"})
            if any(entry.product.status != ProductStatus.ACTIVE for entry in entries):
                raise ValidationError({"products": "页面中仍有尚未发布的产品。"})
            if any(
                (entry.product.commercial_terms or {}).get("_demo_data") is True
                for entry in entries
            ):
                raise ValidationError({"products": "正式页面不能包含演示产品。"})
            if page.type == SharePageType.PUBLIC_CATALOG and not page.public_slug:
                raise ValidationError({"public_slug": "公开目录必须设置 slug。"})
            coverage = _page_localization_coverage(page, entries)
            if coverage["published"] != coverage["required"] or coverage["page_copy"]["missing"]:
                raise ValidationError({"localization_coverage": coverage})
        _transition_page(page, targets[action], request.user, f"share_page.{action}")
        return Response(SharePageSerializer(page).data)


class ShareLinkListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PAGE_WRITE_ROLES}

    def get_page(self, request, page_id):
        return get_object_or_404(SharePage, id=page_id, organization=request.organization)

    def get(self, request, page_id):
        page = self.get_page(request, page_id)
        return Response(ShareLinkSerializer(page.share_links.all(), many=True).data)

    def post(self, request, page_id):
        page = self.get_page(request, page_id)
        _require_user_managed_page(page)

        def create():
            serializer = ShareLinkSerializer(data=request.data, context={"request": request})
            serializer.is_valid(raise_exception=True)
            link = serializer.save(organization=request.organization, page=page)
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="share_link.created",
                entity_type="ShareLink",
                entity_id=link.id,
                after={
                    "page_id": str(page.id),
                    "label": link.label,
                    "recipient_name": link.recipient_name,
                    "expires_at": link.expires_at.isoformat() if link.expires_at else None,
                    "is_active": link.is_active,
                    "campaign": link.campaign,
                    "source": link.source,
                    "owner_id": link.owner_id,
                    "password_protected": bool(link.password_hash),
                },
            )
            return Response(ShareLinkSerializer(link).data, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class ShareLinkDetailView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"PATCH": PAGE_WRITE_ROLES}

    def get_object(self, request, page_id, link_id):
        return get_object_or_404(
            ShareLink,
            id=link_id,
            page_id=page_id,
            organization=request.organization,
        )

    def patch(self, request, page_id, link_id):
        link = self.get_object(request, page_id, link_id)
        _require_user_managed_page(link.page)
        before = {
            "label": link.label,
            "recipient_name": link.recipient_name,
            "source": link.source,
            "campaign": link.campaign,
            "owner_id": link.owner_id,
            "expires_at": link.expires_at.isoformat() if link.expires_at else None,
            "is_active": link.is_active,
            "password_protected": bool(link.password_hash),
        }
        serializer = ShareLinkSerializer(
            link,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        link = serializer.save()
        after = {
            "label": link.label,
            "recipient_name": link.recipient_name,
            "source": link.source,
            "campaign": link.campaign,
            "owner_id": link.owner_id,
            "expires_at": link.expires_at.isoformat() if link.expires_at else None,
            "is_active": link.is_active,
            "password_protected": bool(link.password_hash),
        }
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="share_link.updated",
            entity_type="ShareLink",
            entity_id=link.id,
            before=before,
            after=after,
        )
        return Response(ShareLinkSerializer(link).data)


class SharePageAnalyticsView(OrganizationContextMixin, APIView):
    def get(self, request, page_id):
        page = get_object_or_404(SharePage, id=page_id, organization=request.organization)
        events = TrackingEvent.objects.filter(page=page)
        counts = {
            row["event_type"]: row["count"]
            for row in events.values("event_type").annotate(count=Count("id"))
        }
        products = list(
            events.filter(product__isnull=False)
            .values("product_id", "product__name")
            .annotate(
                views=Count("id", filter=models.Q(event_type="product_view")),
                cart_adds=Count("id", filter=models.Q(event_type="inquiry_cart_add")),
            )
            .order_by("-views")[:10]
        )
        timeline = list(
            events.annotate(date=TruncDate("occurred_at"))
            .values("date")
            .annotate(
                page_views=Count("id", filter=models.Q(event_type="page_view")),
                product_views=Count("id", filter=models.Q(event_type="product_view")),
                cart_adds=Count("id", filter=models.Q(event_type="inquiry_cart_add")),
                inquiries=Count("id", filter=models.Q(event_type="inquiry_submit")),
            )
            .order_by("date")
        )
        return Response(
            {
                "page_id": str(page.id),
                "totals": counts,
                "sessions": events.values("session_id").distinct().count(),
                "top_products": products,
                "timeline": timeline,
            }
        )


class PublicCatalogView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, slug):
        page = get_object_or_404(
            SharePage.objects.select_related("organization").prefetch_related(
                "page_products__product__attributes",
                "page_products__product__variants",
                "page_products__product__assets",
                "page_products__product__localizations",
            ),
            public_slug=slug,
            type=SharePageType.PUBLIC_CATALOG,
        )
        state = public_page_state(page)
        if state == "expired":
            return Response({"state": state}, status=status.HTTP_410_GONE)
        if state:
            return Response(
                {"state": "paused"},
                status=status.HTTP_423_LOCKED,
            )
        payload = PublicSharePageSerializer(
            page,
            context={"language": request.query_params.get("lang") or page.language},
        ).data
        if not payload["products"]:
            return Response({"state": "paused"}, status=status.HTTP_423_LOCKED)
        return Response(payload)


class PublicCatalogIndexView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        pages = (
            SharePage.objects.filter(
                type=SharePageType.PUBLIC_CATALOG,
                status=SharePageStatus.PUBLISHED,
                seo_index=True,
                public_slug__isnull=False,
            )
            .filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=timezone.now()))
            .prefetch_related("page_products__product")
        )
        payload = []
        for page in pages:
            products = [
                {"id": str(entry.product_id)}
                for entry in page.page_products.all()
                if entry.is_visible
                and entry.product.status == ProductStatus.ACTIVE
                and (entry.product.commercial_terms or {}).get("_demo_data") is not True
            ]
            if products:
                payload.append(
                    {
                        "slug": page.public_slug,
                        "updated_at": page.updated_at,
                        "products": products,
                    }
                )
        return Response(payload)


class PublicTargetedPageView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, token):
        link = get_object_or_404(
            ShareLink.objects.select_related("page__organization"), token=token
        )
        state = public_page_state(link.page, link=link)
        if state == "expired":
            return Response({"state": "expired"}, status=status.HTTP_410_GONE)
        if state:
            return Response({"state": "paused"}, status=status.HTTP_423_LOCKED)
        access_token = request.headers.get("X-Page-Access-Token", "")
        if access_token:
            try:
                validate_access_grant(access_token, link=link)
            except AccessGrantExpired:
                return Response({"state": "access_expired"}, status=status.HTTP_410_GONE)
            except AccessGrantInvalid:
                return Response({"state": "invalid_access"}, status=status.HTTP_401_UNAUTHORIZED)
        elif not password_is_valid(link, request.headers.get("X-Page-Password", "")):
            return Response({"state": "password_required"}, status=status.HTTP_401_UNAUTHORIZED)
        if is_growth_managed_page(link.page):
            try:
                payload = frozen_public_payload_for_growth_page(link.page)
            except ValueError as error:
                raise GrowthPageIntegrityError() from error
        else:
            payload = PublicSharePageSerializer(
                link.page,
                context={"language": request.query_params.get("lang") or link.page.language},
            ).data
        if not payload["products"]:
            return Response({"state": "paused"}, status=status.HTTP_423_LOCKED)
        payload["recipient"] = {
            "name": link.recipient_name,
            "label": link.label,
            "expires_at": link.expires_at,
        }
        payload["share_token"] = link.token
        payload["access_token"], payload["access_token_expires_in"] = issue_access_grant(link)
        return Response(payload)


class PublicProductView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, page_id, product_id):
        page = get_object_or_404(SharePage, id=page_id)
        state = public_page_state(page)
        if state == "expired":
            return Response({"state": state}, status=status.HTTP_410_GONE)
        if state:
            return Response({"state": state}, status=status.HTTP_423_LOCKED)
        if page.type != SharePageType.PUBLIC_CATALOG:
            link = get_object_or_404(
                ShareLink,
                token=request.query_params.get("share_token", ""),
                page=page,
            )
            link_state = public_page_state(page, link=link)
            if link_state == "expired":
                return Response({"state": link_state}, status=status.HTTP_410_GONE)
            access_token = request.headers.get("X-Page-Access-Token", "")
            try:
                validate_access_grant(access_token, link=link)
            except AccessGrantExpired:
                return Response({"state": "access_expired"}, status=status.HTTP_410_GONE)
            except AccessGrantInvalid:
                return Response({"state": "invalid_access"}, status=status.HTTP_401_UNAUTHORIZED)
        if is_growth_managed_page(page):
            try:
                payload = frozen_public_payload_for_growth_page(page)
            except ValueError as error:
                raise GrowthPageIntegrityError() from error
            product = next(
                (
                    item
                    for item in payload.get("products", [])
                    if isinstance(item, dict) and item.get("id") == str(product_id)
                ),
                None,
            )
            if product is None:
                raise NotFound()
            return Response(product)
        product = get_object_or_404(
            Product.objects.prefetch_related("attributes", "variants", "assets", "localizations"),
            id=product_id,
            organization=page.organization,
            status=ProductStatus.ACTIVE,
            share_page_entries__page=page,
            share_page_entries__is_visible=True,
        )
        if (product.commercial_terms or {}).get("_demo_data") is True:
            raise NotFound()
        return Response(
            PublicProductSerializer(
                product,
                context={
                    "page": page,
                    "language": request.query_params.get("lang") or page.language,
                },
            ).data
        )
