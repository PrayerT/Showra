import re
from io import BytesIO

from PIL import Image, ImageOps

from .models import Asset, AssetPack, AssetPackItem, AssetPackItemStatus, AssetType
from .storage.local import _save_private, resolve_private_path

PACK_SPECS = (
    {"ratio": "1:1", "width": 1200, "height": 1200, "suffix": "main-1x1"},
    {"ratio": "4:5", "width": 1200, "height": 1500, "suffix": "social-4x5"},
    {"ratio": "16:9", "width": 1600, "height": 900, "suffix": "banner-16x9"},
)
SAFE_FILENAME = re.compile(r"^[a-z0-9][a-z0-9._-]*\.jpg$")


def _render(source_asset: Asset, width: int, height: int) -> bytes:
    source_path = resolve_private_path(source_asset.storage_key)
    with Image.open(source_path) as source:
        normalized = ImageOps.exif_transpose(source).convert("RGB")
        rendered = ImageOps.fit(
            normalized,
            (width, height),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        output = BytesIO()
        rendered.save(
            output,
            format="JPEG",
            quality=90,
            optimize=False,
            progressive=False,
            subsampling=0,
        )
        return output.getvalue()


def render_pack_item(pack: AssetPack, spec: dict, *, existing=None) -> AssetPackItem:
    revision = existing.retry_count if existing else 0
    revision_suffix = f"-r{revision}" if revision else ""
    filename = f"showra-{str(pack.product_id)[:8]}-{spec['suffix']}{revision_suffix}.jpg"
    if not SAFE_FILENAME.fullmatch(filename):
        raise ValueError("Unsafe pack filename")
    width, height = spec["width"], spec["height"]
    content = _render(pack.source_asset, width, height)
    storage_key = (
        f"org/{pack.organization_id}/products/{pack.product_id}/packs/{pack.id}/{filename}"
    )
    _save_private(storage_key, BytesIO(content), "image/jpeg")
    safe_area = {
        "left": round(width * 0.05),
        "top": round(height * 0.05),
        "right": round(width * 0.95),
        "bottom": round(height * 0.95),
    }
    safe_area_valid = (
        0 <= safe_area["left"] < safe_area["right"] <= width
        and 0 <= safe_area["top"] < safe_area["bottom"] <= height
    )
    asset = Asset.objects.create(
        organization=pack.organization,
        product=pack.product,
        type=AssetType.CHANNEL_PACK_IMAGE,
        source_asset_ids=[str(pack.source_asset_id)],
        generated=True,
        qa_status="NEEDS_REVIEW",
        width=width,
        height=height,
        mime_type="image/jpeg",
        storage_key=storage_key,
        public_visibility="PRIVATE",
        review_metadata={
            "template_key": pack.template_key,
            "generation_label": pack.generation_label,
            "generated_with_ai": False,
            "contains_marketing_claims": False,
            "claim_policy": "图片裁切模板不添加认证、性能、价格或配件文案",
            "safe_area": safe_area,
            "safe_area_valid": safe_area_valid,
            "revision": revision,
        },
    )
    if existing:
        previous_asset_id = str(existing.asset_id)
        existing.asset = asset
        existing.filename = filename
        existing.safe_area = safe_area
        existing.safe_area_valid = safe_area_valid
        existing.status = AssetPackItemStatus.NEEDS_REVIEW
        existing.retry_count = existing.retry_count
        existing.save(
            update_fields=[
                "filename",
                "asset",
                "safe_area",
                "safe_area_valid",
                "status",
                "retry_count",
                "updated_at",
            ]
        )
        existing.asset.review_metadata["previous_asset_id"] = previous_asset_id
        existing.asset.save(update_fields=["review_metadata", "updated_at"])
        return existing
    return AssetPackItem.objects.create(
        organization=pack.organization,
        pack=pack,
        asset=asset,
        ratio=spec["ratio"],
        width=width,
        height=height,
        filename=filename,
        template_key=pack.template_key,
        source_asset=pack.source_asset,
        generation_label=pack.generation_label,
        generated_with_ai=False,
        safe_area=safe_area,
        safe_area_valid=safe_area_valid,
    )


def generate_pack(pack: AssetPack) -> list[AssetPackItem]:
    return [render_pack_item(pack, spec) for spec in PACK_SPECS]
