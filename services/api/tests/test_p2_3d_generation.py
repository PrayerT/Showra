from pathlib import Path
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.ai.models import GenerationJob, GenerationJobStatus
from domains.assets.models import Asset, AssetType
from domains.capture.models import CaptureMedia, CaptureSession
from domains.products.models import Product, ProductStatus
from domains.products.tasks import process_product_generation

User = get_user_model()


def _fact(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


@pytest.fixture
def three_d_context(db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    owner = User.objects.create_user(username="3d-owner", email="3d-owner@example.com")
    organization = Organization.objects.create(name="3D Factory", slug="3d-factory")
    OrganizationMember.objects.create(
        organization=organization, user=owner, role=OrganizationRole.OWNER
    )
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.ACTIVE,
        capture_profile="QUALITY",
        name=_fact("Fixture pump"),
        model_number=_fact("FP-01"),
        description=_fact("A fixture-only product"),
    )
    for index in range(4):
        storage_key = f"org/{organization.id}/3d/source-{index}.png"
        path = Path(tmp_path) / "private" / storage_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture-image")
        Asset.objects.create(
            organization=organization,
            product=product,
            type=AssetType.ORIGINAL_IMAGE,
            generated=False,
            qa_status="PASSED",
            mime_type="image/png",
            storage_key=storage_key,
        )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return client, owner, organization, product, headers, tmp_path


@pytest.mark.django_db(transaction=True)
def test_3d_preflight_requires_explicit_cost_confirmation_and_is_idempotent(three_d_context):
    client, _, _, product, headers, _ = three_d_context
    preflight = client.get(
        reverse("product-3d-preflight", args=[product.id, "3d"]),
        {"provider_key": "fixture_3d"},
        **headers,
    )
    assert preflight.status_code == 200
    assert preflight.data["required_angles"] == 2
    assert preflight.data["missing_angles"] == []
    assert preflight.data["provider"]["paid"] is False
    assert preflight.data["cost_estimate"]["currency"] == "CNY"
    assert preflight.data["cost_estimate"]["min"] == "0.00"
    assert preflight.data["cost_estimate"]["is_estimate"] is True
    assert preflight.data["fixture_sequence_simulation"] is True
    assert len(preflight.data["unlabeled"]) == 4

    key = "fixture-3d-cost-gate"
    rejected = client.post(
        reverse("product-generate", args=[product.id, "3d"]),
        {"provider_key": "fixture_3d", "cost_confirmed": False},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
        **headers,
    )
    assert rejected.status_code == 400
    assert not GenerationJob.objects.filter(idempotency_key=key).exists()

    with patch("domains.products.views.process_product_generation.delay"):
        first = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {"provider_key": "fixture_3d", "cost_confirmed": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
            **headers,
        )
        second = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {"provider_key": "fixture_3d", "cost_confirmed": True},
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
            **headers,
        )
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.data["id"] == second.data["id"]
    assert GenerationJob.objects.filter(idempotency_key=key).count() == 1


@pytest.mark.django_db(transaction=True)
def test_fixture_3d_success_review_then_explicit_public(three_d_context):
    client, owner, _, product, headers, tmp_path = three_d_context
    with patch("domains.products.views.process_product_generation.delay"):
        response = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {
                "provider_key": "fixture_3d",
                "fixture_scenario": "success",
                "cost_confirmed": True,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="fixture-3d-success",
            **headers,
        )
    process_product_generation.run(response.data["id"])
    job = GenerationJob.objects.get(id=response.data["id"])
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert job.progress == 100
    assert job.provider_task_id.startswith("fixture3d-")
    assert job.failure_type == ""

    asset = Asset.objects.get(id=job.output_payload["asset_id"])
    content = (Path(tmp_path) / "private" / asset.storage_key).read_bytes()
    assert content[:4] == b"glTF"
    assert b"showra-fixture-3d-v1" in content
    assert asset.public_visibility == "PRIVATE"
    assert asset.qa_status == "NEEDS_REVIEW"

    blocked = client.post(
        reverse("product-asset-visibility", args=[product.id, asset.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert blocked.status_code == 400
    checks = {
        "geometry": True,
        "texture": True,
        "scale": True,
        "orientation": True,
        "product_match": True,
    }
    reviewed = client.post(
        reverse("product-3d-review", args=[product.id, asset.id]),
        checks,
        format="json",
        **headers,
    )
    assert reviewed.status_code == 200
    asset.refresh_from_db()
    assert asset.qa_status == "PASSED"
    assert asset.reviewed_by == owner
    assert asset.reviewed_at is not None
    assert asset.public_visibility == "PRIVATE"
    published = client.post(
        reverse("product-asset-visibility", args=[product.id, asset.id]),
        {"public_visibility": "PUBLIC"},
        format="json",
        **headers,
    )
    assert published.status_code == 200
    asset.refresh_from_db()
    assert asset.public_visibility == "PUBLIC"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("scenario", "status_value", "failure_type", "retryable"),
    [
        ("timeout", GenerationJobStatus.FAILED_RETRYABLE, "fixture_3d_timeout", True),
        ("failure", GenerationJobStatus.FAILED_FINAL, "fixture_3d_failure", False),
        ("corrupt", GenerationJobStatus.FAILED_FINAL, "provider_response_error", False),
        ("oversize", GenerationJobStatus.FAILED_FINAL, "fixture_3d_oversize", False),
    ],
)
def test_fixture_3d_failure_types(
    three_d_context, scenario, status_value, failure_type, retryable
):
    client, _, _, product, headers, _ = three_d_context
    with patch("domains.products.views.process_product_generation.delay"):
        response = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {
                "provider_key": "fixture_3d",
                "fixture_scenario": scenario,
                "cost_confirmed": True,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=f"fixture-3d-{scenario}",
            **headers,
        )
    process_product_generation.run(response.data["id"])
    job = GenerationJob.objects.get(id=response.data["id"])
    assert job.status == status_value
    assert job.failure_type == failure_type
    assert job.retryable is retryable
    assert not Asset.objects.filter(model_run_id__in=job.model_runs.values("id")).exists()


@pytest.mark.django_db(transaction=True)
def test_wrong_product_cannot_pass_human_review_and_preview_hq_are_independent(
    three_d_context,
):
    client, _, _, product, headers, _ = three_d_context
    ids = []
    with patch("domains.products.views.process_product_generation.delay"):
        for kind, scenario in [("3d", "wrong_product"), ("3d-high-quality", "success")]:
            response = client.post(
                reverse("product-generate", args=[product.id, kind]),
                {
                    "provider_key": "fixture_3d",
                    "fixture_scenario": scenario,
                    "cost_confirmed": True,
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY=f"fixture-{kind}-{scenario}",
                **headers,
            )
            ids.append(response.data["id"])
    for job_id in ids:
        process_product_generation.run(job_id)
    preview = Asset.objects.get(product=product, type=AssetType.THREE_D_PREVIEW)
    high = Asset.objects.get(product=product, type=AssetType.THREE_D_HIGH_QUALITY)
    assert preview.id != high.id
    assert preview.quality_level == "STANDARD"
    assert high.quality_level == "QUALITY"
    assert preview.review_metadata["automatic"]["product_match"] is False

    rejected = client.post(
        reverse("product-3d-review", args=[product.id, preview.id]),
        {
            "geometry": True,
            "texture": True,
            "scale": True,
            "orientation": True,
            "product_match": True,
        },
        format="json",
        **headers,
    )
    assert rejected.status_code == 400
    preview.refresh_from_db()
    assert preview.public_visibility == "PRIVATE"


@pytest.mark.django_db(transaction=True)
def test_default_provider_requires_distinct_capture_angle_evidence(
    three_d_context, settings
):
    client, _, organization, product, headers, _ = three_d_context
    session = CaptureSession.objects.create(organization=organization, profile="QUALITY")
    assets = list(
        product.assets.filter(type=AssetType.ORIGINAL_IMAGE).order_by("created_at")
    )
    for index, asset in enumerate(assets[:2]):
        media = CaptureMedia.objects.create(
            organization=organization,
            session=session,
            media_type="IMAGE",
            original_filename=f"front-{index}.png",
            storage_key=f"capture/front-{index}.png",
            mime_type="image/png",
            checksum=f"front-{index}",
            upload_completed=True,
            metadata={"capture_angle": "front"},
        )
        asset.source_asset_ids = [str(media.id)]
        asset.save(update_fields=["source_asset_ids", "updated_at"])
    settings.SHOWRA_ENABLE_3D = True
    settings.TRIPO_API_KEY = "configured-for-preflight"
    unknown = client.get(
        reverse("product-3d-preflight", args=[product.id, "3d"]),
        {"provider_key": "unknown"},
        **headers,
    )
    assert unknown.status_code == 400
    preflight = client.get(
        reverse("product-3d-preflight", args=[product.id, "3d"]),
        {"provider_key": "default"},
        **headers,
    )
    assert preflight.status_code == 200
    assert preflight.data["provider"]["actual_provider"] == "tripo"
    assert preflight.data["provider"]["configured"] is True
    assert preflight.data["missing_angles"] == ["侧面"]
    assert preflight.data["can_generate"] is False
    rejected = client.post(
        reverse("product-generate", args=[product.id, "3d"]),
        {"provider_key": "default", "cost_confirmed": True},
        format="json",
        HTTP_IDEMPOTENCY_KEY="duplicate-fronts",
        **headers,
    )
    assert rejected.status_code == 400
    assert not GenerationJob.objects.filter(idempotency_key="duplicate-fronts").exists()
