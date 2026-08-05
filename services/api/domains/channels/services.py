import hashlib
import json
from urllib.parse import urlparse

from domains.assets.models import AssetType
from domains.integrations.secret_store import get_secret_store
from domains.pages.models import SharePageStatus, SharePageType
from domains.pages.serializers import PAGE_LOCALIZATION_REQUIRED_FIELDS
from domains.products.models import ProductLocalizationStatus, ProductStatus
from domains.products.serializers import PUBLIC_COMMERCIAL_FIELDS


def connection_credentials(connection):
    if not connection.secret_ref:
        return {}
    return get_secret_store().get(
        organization=connection.organization,
        ref=connection.secret_ref,
    )


def canonical_hash(payload):
    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(serialized.encode()).hexdigest()


def _fix(product_id, language, tab="translations"):
    return f"/products/{product_id}?tab={tab}&language={language}"


def _error(*, code, message, field, product_id=None, language=None, fix_url=None):
    return {
        "code": code,
        "message": message,
        "field": field,
        "product_id": str(product_id) if product_id else None,
        "language": language,
        "fix_url": fix_url,
    }


def build_channel_content(*, connection, page, language):
    errors = []
    if connection.status != "ACTIVE":
        errors.append(
            _error(
                code="CONNECTION_NOT_ACTIVE",
                message="渠道连接尚未激活。",
                field="connection",
                fix_url=f"/channels/connections/{connection.id}",
            )
        )
    if page.status != SharePageStatus.PUBLISHED:
        errors.append(
            _error(
                code="PAGE_NOT_PUBLISHED",
                message="销售页面必须先发布。",
                field="page.status",
                fix_url=f"/pages/{page.id}",
            )
        )
    if page.type != SharePageType.PUBLIC_CATALOG or not page.public_slug:
        errors.append(
            _error(
                code="PUBLIC_CATALOG_REQUIRED",
                message="海外渠道只能发布带公开 slug 的公开目录，不能使用专属页。",
                field="page.type",
                fix_url=f"/pages/{page.id}",
            )
        )
    configuration = page.configuration if isinstance(page.configuration, dict) else {}
    page_localizations = configuration.get("localizations", {})
    localized_page = (
        page_localizations.get(language, {}) if isinstance(page_localizations, dict) else {}
    )
    if language != page.organization.default_language:
        missing_page_fields = [
            field
            for field in PAGE_LOCALIZATION_REQUIRED_FIELDS
            if not str(localized_page.get(field, "")).strip()
        ]
        if missing_page_fields:
            errors.append(
                _error(
                    code="PAGE_LOCALIZATION_INCOMPLETE",
                    message=(
                        f"{language} 页面文案不完整：{', '.join(missing_page_fields)}。"
                    ),
                    field="page.configuration.localizations",
                    language=language,
                    fix_url=f"/pages/{page.id}?step=content&language={language}",
                )
            )
    public_origin = str((connection.config or {}).get("public_origin", "")).rstrip("/")
    parsed_origin = urlparse(public_origin)
    if parsed_origin.scheme not in {"http", "https"} or not parsed_origin.netloc:
        errors.append(
            _error(
                code="PUBLIC_ORIGIN_REQUIRED",
                message="渠道连接必须配置绝对 public_origin。",
                field="connection.config.public_origin",
                fix_url=f"/channels/connections/{connection.id}",
            )
        )

    entries = list(
        page.page_products.filter(is_visible=True)
        .select_related("product")
        .prefetch_related(
            "product__localizations",
            "product__assets",
            "product__variants",
        )
        .order_by("position", "created_at")
    )
    if not entries:
        errors.append(
            _error(
                code="PAGE_HAS_NO_PRODUCTS",
                message="页面没有可发布商品。",
                field="products",
                fix_url=f"/pages/{page.id}",
            )
        )

    products = []
    for entry in entries:
        product = entry.product
        product_errors = []
        fix_url = _fix(product.id, language)
        if product.status != ProductStatus.ACTIVE:
            product_errors.append(
                _error(
                    code="PRODUCT_NOT_ACTIVE",
                    message="商品必须处于 ACTIVE 状态。",
                    field="status",
                    product_id=product.id,
                    language=language,
                    fix_url=f"/products/{product.id}",
                )
            )
        if (product.commercial_terms or {}).get("_demo_data") is True:
            product_errors.append(
                _error(
                    code="DEMO_PRODUCT_FORBIDDEN",
                    message="演示商品不能发布到海外渠道。",
                    field="commercial_terms._demo_data",
                    product_id=product.id,
                    language=language,
                    fix_url=f"/products/{product.id}",
                )
            )
        localization = next(
            (
                item
                for item in product.localizations.all()
                if item.language == language
                and item.status == ProductLocalizationStatus.PUBLISHED
            ),
            None,
        )
        if localization is None:
            product_errors.append(
                _error(
                    code="LOCALIZATION_NOT_PUBLISHED",
                    message=f"{language} 译文尚未审核并发布。",
                    field="localization.status",
                    product_id=product.id,
                    language=language,
                    fix_url=fix_url,
                )
            )

        facts = {"name": product.name, "description": product.description}
        for field, fact in facts.items():
            if not isinstance(fact, dict) or fact.get("confirmation_status") != "confirmed":
                product_errors.append(
                    _error(
                        code="PUBLIC_FIELD_NOT_CONFIRMED",
                        message=f"公开字段 {field} 尚未确认。",
                        field=field,
                        product_id=product.id,
                        language=language,
                        fix_url=f"/products/{product.id}",
                    )
                )
        if localization is not None:
            for field in ("name", "description"):
                if not str(getattr(localization, field, "") or "").strip():
                    product_errors.append(
                        _error(
                            code="LOCALIZED_FIELD_REQUIRED",
                            message=f"渠道必填译文字段 {field} 不能为空。",
                            field=field,
                            product_id=product.id,
                            language=language,
                            fix_url=fix_url,
                        )
                    )
        if product_errors:
            errors.extend(product_errors)
            continue

        terms = product.commercial_terms or {}
        confirmed_terms = set(terms.get("_confirmed_fields", []))
        commercial = {
            key: terms[key]
            for key in sorted(PUBLIC_COMMERCIAL_FIELDS & confirmed_terms)
            if key in terms
        }
        publishable_assets = [
            asset
            for asset in product.assets.all()
            if asset.public_visibility == "PUBLIC"
            and asset.type != AssetType.ORIGINAL_IMAGE
            and asset.qa_status == "PASSED"
            and asset.mime_type.startswith("image/")
        ]
        if not publishable_assets:
            errors.append(
                _error(
                    code="ASSET_REQUIRED",
                    message="每个渠道商品至少需要一张公开且质检通过的图片。",
                    field="assets",
                    product_id=product.id,
                    language=language,
                    fix_url=f"/products/{product.id}?tab=assets",
                )
            )
            continue
        assets = [
            {
                "id": str(asset.id),
                "type": asset.type,
                "content_url": f"{public_origin}/api/v1/public/assets/{asset.id}/content",
            }
            for asset in publishable_assets
        ]
        variants = [
            {
                "id": str(variant.id),
                "sku": variant.sku,
                "moq": variant.moq,
                "price_policy": variant.price_policy,
                "price": str(variant.price) if variant.price is not None else None,
                "currency": variant.currency,
                "lead_time_days": variant.lead_time_days,
            }
            for variant in product.variants.all()
            if variant.status == "ACTIVE"
        ]
        item = {
            "product_id": str(product.id),
            "language": language,
            "name": localization.name,
            "description": localization.description,
            "selling_points": list(localization.selling_points or []),
            "commercial_terms": commercial,
            "assets": assets,
            "variants": variants,
        }
        item["content_hash"] = canonical_hash(item)
        products.append(item)

    content = {
        "schema": "showra.channel-feed.v1",
        "provider": connection.provider_key,
        "page": {
            "id": str(page.id),
            "name": str(localized_page.get("name") or page.name),
            "type": page.type,
            "language": language,
        },
        "products": products,
    }
    return {
        "valid": not errors,
        "errors": errors,
        "content": content,
        "content_hash": canonical_hash(content),
    }
