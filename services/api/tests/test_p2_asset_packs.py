import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset, AssetPack, AssetPackItem, AssetType
from domains.products.models import Product, ProductStatus

User = get_user_model()


@pytest.fixture
def pack_context(db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    owner = User.objects.create_user(username="pack-owner")
    organization = Organization.objects.create(name="Pack Factory", slug="pack-factory")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.ACTIVE,
        name={"value": "Safe product", "confirmation_status": "confirmed"},
    )
    storage_key = f"org/{organization.id}/products/{product.id}/source.png"
    source_path = Path(tmp_path) / "private" / storage_key
    source_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (900, 700), "#315d62").save(source_path, format="PNG")
    source = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        qa_status="PASSED",
        mime_type="image/png",
        storage_key=storage_key,
        public_visibility="PRIVATE",
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return client, owner, organization, product, source, headers, tmp_path


@pytest.mark.django_db(transaction=True)
def test_fixed_asset_pack_private_idempotent_and_approved_zip(pack_context):
    client, owner, _, product, source, headers, tmp_path = pack_context
    payload = {"source_asset_id": str(source.id), "template_key": "OVERSEAS_BASIC_V1"}
    first = client.post(
        reverse("product-asset-pack-list", args=[product.id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="pack-fixed-v1",
        **headers,
    )
    replay = client.post(
        reverse("product-asset-pack-list", args=[product.id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="pack-fixed-v1",
        **headers,
    )
    assert first.status_code == 201
    assert replay.status_code == 201
    assert first.data["id"] == replay.data["id"]
    assert AssetPack.objects.count() == 1
    assert first.data["generated_with_ai"] is False
    assert first.data["generation_label"] == "规则模板生成（非 AI）"
    assert {(item["ratio"], item["width"], item["height"]) for item in first.data["items"]} == {
        ("1:1", 1200, 1200),
        ("4:5", 1200, 1500),
        ("16:9", 1600, 900),
    }
    items = list(AssetPackItem.objects.select_related("asset").order_by("ratio"))
    for item in items:
        assert item.asset.public_visibility == "PRIVATE"
        assert item.safe_area_valid is True
        assert item.asset.review_metadata["contains_marketing_claims"] is False
        with Image.open(Path(tmp_path) / "private" / item.asset.storage_key) as image:
            assert image.size == (item.width, item.height)

    before_approval = client.get(
        reverse("asset-pack-download", args=[first.data["id"]]), **headers
    )
    assert before_approval.status_code == 400
    for item in items:
        approved = client.post(
            reverse("asset-pack-item-approve", args=[first.data["id"], item.id]),
            {},
            format="json",
            **headers,
        )
        assert approved.status_code == 200
    archive = client.get(
        reverse("asset-pack-download", args=[first.data["id"]]), **headers
    )
    assert archive.status_code == 200
    with zipfile.ZipFile(BytesIO(archive.content)) as bundle:
        names = bundle.namelist()
        assert len(names) == 3
        assert all("/" not in name and ".." not in name for name in names)
    for item in AssetPackItem.objects.select_related("asset"):
        assert item.reviewed_by == owner
        assert item.asset.public_visibility == "PRIVATE"


@pytest.mark.django_db(transaction=True)
def test_asset_pack_single_retry_preserves_old_asset_and_validates_safe_area(pack_context):
    client, _, _, product, source, headers, tmp_path = pack_context
    created = client.post(
        reverse("product-asset-pack-list", args=[product.id]),
        {"source_asset_id": str(source.id)},
        format="json",
        HTTP_IDEMPOTENCY_KEY="pack-retry",
        **headers,
    )
    item = AssetPackItem.objects.select_related("asset").first()
    old_asset_id = item.asset_id
    old_path = Path(tmp_path) / "private" / item.asset.storage_key
    old_bytes = old_path.read_bytes()
    retried = client.post(
        reverse("asset-pack-item-retry", args=[created.data["id"], item.id]),
        {},
        format="json",
        **headers,
    )
    assert retried.status_code == 200
    item.refresh_from_db()
    assert item.retry_count == 1
    assert item.asset_id != old_asset_id
    assert old_path.read_bytes() == old_bytes
    assert Asset.objects.filter(id=old_asset_id).exists()
    second = client.post(
        reverse("asset-pack-item-retry", args=[created.data["id"], item.id]),
        {},
        format="json",
        **headers,
    )
    assert second.status_code == 400
    item.safe_area_valid = False
    item.save(update_fields=["safe_area_valid", "updated_at"])
    invalid = client.post(
        reverse("asset-pack-item-approve", args=[created.data["id"], item.id]),
        {},
        format="json",
        **headers,
    )
    assert invalid.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_asset_pack_rejects_invalid_source_and_cross_tenant_access(pack_context):
    client, _, organization, product, source, headers, tmp_path = pack_context
    source.qa_status = "FAILED"
    source.save(update_fields=["qa_status", "updated_at"])
    rejected = client.post(
        reverse("product-asset-pack-list", args=[product.id]),
        {"source_asset_id": str(source.id)},
        format="json",
        HTTP_IDEMPOTENCY_KEY="bad-source",
        **headers,
    )
    assert rejected.status_code == 400

    corrupt_key = f"org/{organization.id}/products/{product.id}/corrupt.png"
    corrupt_path = Path(tmp_path) / "private" / corrupt_key
    corrupt_path.write_bytes(b"not-an-image")
    corrupt = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        qa_status="PASSED",
        mime_type="image/png",
        storage_key=corrupt_key,
    )
    unreadable = client.post(
        reverse("product-asset-pack-list", args=[product.id]),
        {"source_asset_id": str(corrupt.id)},
        format="json",
        HTTP_IDEMPOTENCY_KEY="corrupt-source",
        **headers,
    )
    assert unreadable.status_code == 400
    assert not AssetPack.objects.filter(idempotency_key="corrupt-source").exists()

    outsider = User.objects.create_user(username="pack-outsider")
    other = Organization.objects.create(name="Other Factory", slug="other-pack-factory")
    OrganizationMember.objects.create(
        organization=other, user=outsider, role=OrganizationRole.OWNER
    )
    other_client = APIClient()
    other_client.force_authenticate(outsider)
    denied = other_client.get(
        reverse("product-asset-pack-list", args=[product.id]),
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    assert denied.status_code == 401
