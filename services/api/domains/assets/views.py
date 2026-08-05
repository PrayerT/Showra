import zipfile
from io import BytesIO
from pathlib import Path

from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.common.api import OrganizationContextMixin, idempotent_create
from domains.pages.access import (
    AccessGrantExpired,
    AccessGrantInvalid,
    public_page_state,
    resolve_access_grant,
)
from domains.pages.models import SharePage, SharePageStatus, SharePageType

from .models import (
    Asset,
    AssetPack,
    AssetPackItem,
    AssetPackItemStatus,
    AssetPackStatus,
    AssetType,
)
from .pack_service import PACK_SPECS, SAFE_FILENAME, generate_pack, render_pack_item
from .storage.local import resolve_private_path


def _file_response(asset):
    target = resolve_private_path(asset.storage_key)
    if not target.is_file():
        raise NotFound("资产文件不存在。")
    response = FileResponse(target.open("rb"), content_type=asset.mime_type)
    response["Content-Length"] = target.stat().st_size
    response["Content-Disposition"] = f'inline; filename="{Path(asset.storage_key).name}"'
    return response


class AssetContentView(OrganizationContextMixin, APIView):
    def get(self, request, asset_id):
        asset = get_object_or_404(Asset, id=asset_id, organization=request.organization)
        return _file_response(asset)


class PublicAssetContentView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, asset_id):
        assets = (
            Asset.objects.filter(
                id=asset_id,
                public_visibility="PUBLIC",
                product__status="ACTIVE",
                product__share_page_entries__is_visible=True,
            )
            .exclude(type=AssetType.ORIGINAL_IMAGE)
            .filter(
                Q(mime_type__istartswith="image/", qa_status="PASSED")
                | ~Q(mime_type__istartswith="image/")
            )
            .distinct()
        )
        page_id = request.query_params.get("page_id", "")
        access_token = request.headers.get("X-Page-Access-Token", "")
        if access_token:
            try:
                link = resolve_access_grant(access_token)
            except AccessGrantExpired:
                return HttpResponse(status=410)
            except AccessGrantInvalid:
                return HttpResponse(status=401)
            state = public_page_state(link.page, link=link)
            if state:
                raise NotFound()
            assets = assets.filter(product__share_page_entries__page=link.page)
        elif page_id:
            page = get_object_or_404(
                SharePage,
                id=page_id,
                type=SharePageType.PUBLIC_CATALOG,
                status=SharePageStatus.PUBLISHED,
            )
            if public_page_state(page):
                raise NotFound()
            assets = assets.filter(product__share_page_entries__page=page)
        else:
            assets = assets.filter(
                product__share_page_entries__page__type=SharePageType.PUBLIC_CATALOG,
                product__share_page_entries__page__status=SharePageStatus.PUBLISHED,
            ).filter(
                Q(product__share_page_entries__page__expires_at__isnull=True)
                | Q(product__share_page_entries__page__expires_at__gt=timezone.now())
            )
        asset = get_object_or_404(assets)
        return _file_response(asset)


def _pack_item_payload(item):
    return {
        "id": str(item.id),
        "asset_id": str(item.asset_id),
        "ratio": item.ratio,
        "width": item.width,
        "height": item.height,
        "filename": item.filename,
        "template_key": item.template_key,
        "source_asset_id": str(item.source_asset_id),
        "generation_label": item.generation_label,
        "generated_with_ai": item.generated_with_ai,
        "safe_area": item.safe_area,
        "safe_area_valid": item.safe_area_valid,
        "status": item.status,
        "retry_count": item.retry_count,
        "reviewed_by_id": item.reviewed_by_id,
        "reviewed_at": item.reviewed_at,
        "public_visibility": item.asset.public_visibility,
    }


def _pack_payload(pack):
    items = list(pack.items.select_related("asset", "reviewed_by").order_by("ratio"))
    download_ready = bool(items) and all(
        item.status == AssetPackItemStatus.APPROVED for item in items
    )
    return {
        "id": str(pack.id),
        "product_id": str(pack.product_id),
        "template_key": pack.template_key,
        "source_asset_id": str(pack.source_asset_id),
        "status": pack.status,
        "generation_label": pack.generation_label,
        "generated_with_ai": pack.generated_with_ai,
        "items": [_pack_item_payload(item) for item in items],
        "download_ready": download_ready,
        "download_url": (
            f"/api/v1/asset-packs/{pack.id}/download" if download_ready else None
        ),
        "created_at": pack.created_at,
        "updated_at": pack.updated_at,
    }


class ProductAssetPackListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": {"OWNER", "ADMIN", "EDITOR"}}

    def get(self, request, product_id):
        packs = AssetPack.objects.filter(
            organization=request.organization, product_id=product_id
        ).order_by("-created_at")
        return Response([_pack_payload(pack) for pack in packs])

    def post(self, request, product_id):
        source_asset_id = request.data.get("source_asset_id")
        template_key = request.data.get("template_key", "OVERSEAS_BASIC_V1")
        if template_key != "OVERSEAS_BASIC_V1":
            raise ValidationError({"template_key": "当前只支持固定模板 OVERSEAS_BASIC_V1。"})
        source_asset = get_object_or_404(
            Asset,
            id=source_asset_id,
            organization=request.organization,
            product_id=product_id,
            mime_type__in=["image/png", "image/jpeg", "image/webp"],
        )
        if source_asset.qa_status == "FAILED":
            raise ValidationError({"source_asset_id": "质检失败的源素材不能生成套图。"})

        def create():
            with transaction.atomic():
                pack = AssetPack.objects.create(
                    organization=request.organization,
                    product_id=product_id,
                    template_key=template_key,
                    source_asset=source_asset,
                    idempotency_key=request.headers["Idempotency-Key"],
                    created_by=request.user,
                )
                try:
                    generate_pack(pack)
                except (OSError, ValueError) as error:
                    raise ValidationError(
                        {"source_asset_id": "源图片无法用于套图生成。"}
                    ) from error
            return Response(_pack_payload(pack), status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)


class AssetPackDetailView(OrganizationContextMixin, APIView):
    def get(self, request, pack_id):
        pack = get_object_or_404(
            AssetPack, id=pack_id, organization=request.organization
        )
        return Response(_pack_payload(pack))


class AssetPackItemRetryView(OrganizationContextMixin, APIView):
    required_roles = {"OWNER", "ADMIN", "EDITOR"}

    def post(self, request, pack_id, item_id):
        item = get_object_or_404(
            AssetPackItem.objects.select_related("pack", "asset", "pack__source_asset"),
            id=item_id,
            pack_id=pack_id,
            organization=request.organization,
        )
        if item.retry_count >= 1:
            raise ValidationError({"retry": "每张套图只允许重试一次。"})
        spec = next(spec for spec in PACK_SPECS if spec["ratio"] == item.ratio)
        item.retry_count += 1
        render_pack_item(item.pack, spec, existing=item)
        item.refresh_from_db()
        item.pack.status = AssetPackStatus.IN_REVIEW
        item.pack.save(update_fields=["status", "updated_at"])
        item.asset.qa_status = "NEEDS_REVIEW"
        item.asset.public_visibility = "PRIVATE"
        item.asset.save(update_fields=["qa_status", "public_visibility", "updated_at"])
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="asset_pack.item_retried",
            entity_type="AssetPackItem",
            entity_id=item.id,
            after={"retry_count": item.retry_count},
        )
        return Response(_pack_payload(item.pack))


class AssetPackItemApproveView(OrganizationContextMixin, APIView):
    required_roles = {"OWNER", "ADMIN", "EDITOR"}

    def post(self, request, pack_id, item_id):
        item = get_object_or_404(
            AssetPackItem.objects.select_related("pack", "asset"),
            id=item_id,
            pack_id=pack_id,
            organization=request.organization,
        )
        path = resolve_private_path(item.asset.storage_key)
        if not SAFE_FILENAME.fullmatch(item.filename) or not item.safe_area_valid:
            raise ValidationError({"item": "文件名或安全区校验未通过。"})
        try:
            with Image.open(path) as image:
                if image.size != (item.width, item.height):
                    raise ValidationError({"item": "图片实际尺寸与模板要求不一致。"})
        except OSError as error:
            raise ValidationError({"item": "图片文件损坏。"}) from error
        item.status = AssetPackItemStatus.APPROVED
        item.reviewed_by = request.user
        item.reviewed_at = timezone.now()
        item.save(
            update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"]
        )
        item.asset.qa_status = "PASSED"
        item.asset.public_visibility = "PRIVATE"
        item.asset.reviewed_by = request.user
        item.asset.reviewed_at = item.reviewed_at
        item.asset.save(
            update_fields=[
                "qa_status",
                "public_visibility",
                "reviewed_by",
                "reviewed_at",
                "updated_at",
            ]
        )
        if not item.pack.items.exclude(status=AssetPackItemStatus.APPROVED).exists():
            item.pack.status = AssetPackStatus.APPROVED
            item.pack.save(update_fields=["status", "updated_at"])
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="asset_pack.item_approved",
            entity_type="AssetPackItem",
            entity_id=item.id,
            after={"ratio": item.ratio, "asset_visibility": "PRIVATE"},
        )
        return Response(_pack_payload(item.pack))


class AssetPackDownloadView(OrganizationContextMixin, APIView):
    def get(self, request, pack_id):
        pack = get_object_or_404(
            AssetPack, id=pack_id, organization=request.organization
        )
        items = list(pack.items.select_related("asset").order_by("filename"))
        if pack.status != AssetPackStatus.APPROVED or len(items) != len(PACK_SPECS):
            raise ValidationError({"pack": "三张套图全部审批通过后才能下载 ZIP。"})
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for item in items:
                if (
                    item.status != AssetPackItemStatus.APPROVED
                    or not item.safe_area_valid
                    or not SAFE_FILENAME.fullmatch(item.filename)
                ):
                    raise ValidationError({"pack": "套图文件名、安全区或审批状态无效。"})
                bundle.writestr(
                    item.filename,
                    resolve_private_path(item.asset.storage_key).read_bytes(),
                )
        response = HttpResponse(archive.getvalue(), content_type="application/zip")
        response["Content-Disposition"] = (
            f'attachment; filename="showra-asset-pack-{pack.id}.zip"'
        )
        return response
