from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.ai.models import GenerationJob
from domains.ai.providers.tripo import TripoProvider
from domains.ai.types import LogicalTask, ModelRequest, QualityMode, ResolvedModelRoute
from domains.assets.models import Asset, AssetType
from domains.inquiries.models import BuyerContact, Inquiry, InquiryStatus
from domains.pages.models import (
    ShareLink,
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import Product, ProductLocalization, ProductStatus
from domains.products.tasks import _request_for, process_product_generation

User = get_user_model()


def fact(value, status="confirmed"):
    return {
        "value": value,
        "source_type": "confirmed" if status == "confirmed" else "declared",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": status,
    }


@pytest.mark.asyncio
async def test_tripo_provider_uses_official_upload_task_and_poll_contract():
    uploads = []

    def handler(request):
        if request.url.path.endswith("/upload"):
            uploads.append(request)
            return httpx.Response(
                200,
                json={"code": 0, "data": {"file_token": f"token-{len(uploads)}"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            return httpx.Response(200, json={"code": 0, "data": {"task_id": "task-1"}})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "task_id": "task-1",
                    "status": "success",
                    "output": {"pbr_model": "https://cdn.tripo3d.ai/models/task-1.glb"},
                },
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="https://api.tripo3d.ai",
    ) as http_client:
        provider = TripoProvider(
            api_key="test-key",
            region="global",
            base_url="https://api.tripo3d.ai/v2/openapi",
            client=http_client,
        )
        response = await provider.invoke(
            ResolvedModelRoute(
                provider="tripo",
                model="P1-20260311",
                region="global",
                timeout_seconds=10,
            ),
            ModelRequest(
                logical_task=LogicalTask.THREE_D_PREVIEW,
                quality_mode=QualityMode.FAST,
                payload={
                    "media": [
                        {"data_url": "data:image/png;base64,aW1hZ2U="},
                        {"data_url": "data:image/png;base64,aW1hZ2U="},
                    ]
                },
                prompt_version="three_d_preview/v1",
                organization_id="org-1",
                trace_id="trace-1",
            ),
        )
    assert len(uploads) == 2
    assert response.provider == "tripo"
    assert response.parsed["model_url"].startswith("https://")
    assert response.usage.three_d_job_count == 1


@pytest.fixture
def p2_context(db):
    owner = User.objects.create_user(username="p2-owner", email="p2-owner@example.com")
    organization = Organization.objects.create(
        name="P2 Factory",
        slug="p2-factory",
        default_language="zh-CN",
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="QUALITY",
        status=ProductStatus.ACTIVE,
        name=fact("基础名称"),
        model_number=fact("P2-1"),
        description=fact("基础描述"),
        selling_points=["基础卖点"],
        commercial_terms={
            "price": "99.00",
            "internal_cost": "10.00",
            "_confirmed_fields": ["selling_points"],
        },
        published_at=timezone.now(),
    )
    page = SharePage.objects.create(
        organization=organization,
        name="P2 catalog",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="p2-catalog",
        language="en",
        published_at=timezone.now(),
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return client, owner, organization, product, page, headers


@pytest.mark.django_db
def test_public_localization_fallback_status_and_seo_fields(p2_context):
    _, _, organization, product, page, _ = p2_context
    ProductLocalization.objects.create(
        organization=organization,
        product=product,
        language="en",
        name="Localized name",
        description="Localized description",
        selling_points=["Localized point"],
        status="APPROVED",
    )
    ProductLocalization.objects.create(
        organization=organization,
        product=product,
        language="zh-CN",
        name="企业默认语言名称",
        description="企业默认语言描述",
        selling_points=["企业默认语言卖点"],
        status="PUBLISHED",
    )
    hidden = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=fact("secret base", "unconfirmed"),
        description=fact("secret description", "unconfirmed"),
        published_at=timezone.now(),
    )
    ProductLocalization.objects.create(
        organization=organization,
        product=hidden,
        language="en",
        name="must not leak",
        description="must not leak",
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=hidden,
        position=2,
    )

    approved_hidden = APIClient().get(reverse("public-catalog", args=[page.public_slug]))
    assert approved_hidden.data["products"][0]["name"]["value"] == "企业默认语言名称"
    assert (
        approved_hidden.data["products"][0]["localization_status"]["resolved_status"]
        == "FALLBACK_DEFAULT"
    )
    assert approved_hidden.data["seo"]["available_languages"] == ["zh-CN"]
    ProductLocalization.objects.filter(product=product, language="en").update(status="PUBLISHED")

    response = APIClient().get(reverse("public-catalog", args=[page.public_slug]))
    assert response.status_code == 200
    localized = response.data["products"][0]
    assert localized["name"]["value"] == "Localized name"
    assert localized["description"]["value"] == "Localized description"
    assert localized["selling_points"] == ["Localized point"]
    assert localized["localization_status"]["resolved_status"] == "LOCALIZED"
    assert response.data["seo"]["requested_language"] == "en"
    assert response.data["seo"]["available_languages"] == ["en", "zh-CN"]
    assert {item["language"] for item in response.data["seo"]["alternate_refs"]} == {
        "en",
        "zh-CN",
    }
    assert response.data["products"][1]["name"]["value"] is None
    assert response.data["products"][1]["description"]["value"] is None

    fallback = APIClient().get(
        reverse("public-catalog", args=[page.public_slug]),
        {"lang": "zh-CN"},
    )
    assert fallback.data["products"][0]["name"]["value"] == "企业默认语言名称"
    assert fallback.data["products"][0]["localization_status"]["resolved_status"] == ("LOCALIZED")

    default_fallback = APIClient().get(
        reverse("public-catalog", args=[page.public_slug]),
        {"lang": "de"},
    )
    assert default_fallback.data["products"][0]["name"]["value"] == "企业默认语言名称"
    assert (
        default_fallback.data["products"][0]["localization_status"]["resolved_status"]
        == "FALLBACK_DEFAULT"
    )


@pytest.mark.django_db(transaction=True)
def test_batch_localization_is_idempotent_status_visible_and_filters_model_input(p2_context):
    client, _, organization, product, _, headers = p2_context
    with patch("domains.products.views.process_product_generation.delay") as delay:
        created = client.post(
            reverse("product-localization-batch"),
            {"product_ids": [str(product.id)], "languages": ["zh-CN", "en"]},
            format="json",
            HTTP_IDEMPOTENCY_KEY="p2-localize-one",
            **headers,
        )
    assert created.status_code == 202
    assert len(created.data["jobs"]) == 2
    assert delay.call_count == 2
    jobs = list(GenerationJob.objects.filter(id__in=[item["id"] for item in created.data["jobs"]]))
    request = _request_for(jobs[0], product)
    assert request.payload["product"]["commercial_terms"] == {}
    assert "internal_cost" not in str(request.payload)

    repeated = client.post(
        reverse("product-localization-batch"),
        {"product_ids": [str(product.id)], "languages": ["zh-CN", "en"]},
        format="json",
        HTTP_IDEMPOTENCY_KEY="p2-localize-one",
        **headers,
    )
    assert repeated.status_code == 202
    assert GenerationJob.objects.filter(organization=organization).count() == 2

    with override_settings(SHOWRA_MODEL_PROVIDER="mock"):
        for job in jobs:
            process_product_generation.run(str(job.id))
    assert set(product.localizations.values_list("language", flat=True)) == {"en", "zh-CN"}
    assert set(product.localizations.values_list("status", flat=True)) == {"DRAFT"}
    assert set(product.localizations.values_list("generation_status", flat=True)) == {
        "NEEDS_REVIEW"
    }
    public_draft = APIClient().get(reverse("public-catalog", args=["p2-catalog"]))
    assert public_draft.data["products"][0]["localization_status"]["resolved_status"] != (
        "LOCALIZED"
    )
    approved = client.post(
        reverse("product-localization-transition", args=[product.id, "en", "approve"]),
        {},
        format="json",
        **headers,
    )
    assert approved.status_code == 200
    assert approved.data["status"] == "APPROVED"
    assert approved.data["reviewed_at"] is not None
    published = client.post(
        reverse("product-localization-transition", args=[product.id, "en", "publish"]),
        {},
        format="json",
        **headers,
    )
    assert published.status_code == 200
    assert published.data["status"] == "PUBLISHED"
    assert published.data["published_at"] is not None
    localization_list = client.get(
        reverse("product-localization-list", args=[product.id]),
        **headers,
    )
    assert localization_list.status_code == 200
    assert len(localization_list.data) == 2
    assert (
        AuditLog.objects.filter(
            entity_type="ProductLocalization",
            action__in=["product_localization.approve", "product_localization.publish"],
        ).count()
        == 2
    )
    status_response = client.get(reverse("job-detail", args=[jobs[0].id]), **headers)
    assert status_response.status_code == 200
    assert status_response.data["status"] == "SUCCEEDED"


@pytest.mark.django_db(transaction=True)
def test_fixture_translation_failure_retry_terms_and_coverage(p2_context):
    client, _, _, product, _, headers = p2_context
    with patch("domains.products.views.process_product_generation.delay"):
        failed_batch = client.post(
            reverse("product-localization-batch"),
            {
                "product_ids": [str(product.id)],
                "languages": ["en"],
                "provider_key": "fixture_translation",
                "fixture_behaviors": {"en": "timeout"},
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="fixture-translation-timeout",
            **headers,
        )
    failed_job = GenerationJob.objects.get(id=failed_batch.data["jobs"][0]["id"])
    process_product_generation.run(str(failed_job.id))
    failed_job.refresh_from_db()
    failed_localization = ProductLocalization.objects.get(product=product, language="en")
    assert failed_localization.generation_status == "FAILED"
    assert failed_localization.generation_error_code == "provider_transport_error"

    with patch("domains.products.views.process_product_generation.delay"):
        retry_batch = client.post(
            reverse("product-localization-batch"),
            {
                "product_ids": [str(product.id)],
                "languages": ["en"],
                "provider_key": "fixture_translation",
                "glossary": {"基础": "Foundation"},
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="fixture-translation-retry",
            **headers,
        )
    retry_job = GenerationJob.objects.get(id=retry_batch.data["jobs"][0]["id"])
    process_product_generation.run(str(retry_job.id))
    localization = ProductLocalization.objects.get(product=product, language="en")
    assert localization.status == "DRAFT"
    assert localization.generation_status == "NEEDS_REVIEW"
    assert localization.terminology_sources["provider"] == "fixture_translation"
    assert "P2-1" in localization.terminology_sources["protected_terms"]
    assert "Foundation" in localization.name

    coverage = client.get(
        reverse("product-localization-coverage", args=[product.id]),
        {"languages": "zh-CN,en"},
        **headers,
    )
    assert coverage.status_code == 200
    assert coverage.data["required"] == 2
    assert coverage.data["published"] == 1
    en_item = next(item for item in coverage.data["items"] if item["language"] == "en")
    assert en_item["generation_status"] == "NEEDS_REVIEW"


@pytest.mark.django_db
def test_localization_completion_and_page_publish_are_backend_gates(p2_context):
    client, _, organization, product, _, headers = p2_context
    localization = ProductLocalization.objects.create(
        organization=organization,
        product=product,
        language="en",
        name="Complete name",
        description="Complete description",
        selling_points=[],
        status="DRAFT",
    )
    incomplete = client.post(
        reverse("product-localization-transition", args=[product.id, "en", "approve"]),
        {},
        format="json",
        **headers,
    )
    assert incomplete.status_code == 400
    incomplete_coverage = incomplete.data["details"]["coverage"]
    assert int(incomplete_coverage["required"]) == 3
    assert int(incomplete_coverage["published"]) == 2
    assert incomplete_coverage["missing"] == ["selling_points"]
    localization.selling_points = ["Complete point"]
    localization.save(update_fields=["selling_points", "updated_at"])
    approved = client.post(
        reverse("product-localization-transition", args=[product.id, "en", "approve"]),
        {},
        format="json",
        **headers,
    )
    assert approved.status_code == 200

    page = SharePage.objects.create(
        organization=organization,
        name="English gate",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.DRAFT,
        public_slug="english-gate",
        language="en",
        configuration={
            "localizations": {
                "en": {
                    "name": "English catalog",
                    "eyebrow": "Verified supplier",
                    "hero_title": "English product catalog",
                    "hero_description": "Reviewed products for international buyers.",
                    "cta_label": "Submit inquiry",
                    "response_promise": "We reply within one business day.",
                }
            }
        },
    )
    SharePageProduct.objects.create(organization=organization, page=page, product=product)
    blocked = client.post(
        reverse("share-page-transition", args=[page.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert blocked.status_code == 400
    gate = blocked.data["details"]["localization_coverage"]
    assert int(gate["required"]) == 1
    assert int(gate["published"]) == 0
    assert gate["missing"][0]["product_id"] == str(product.id)
    client.post(
        reverse("product-localization-transition", args=[product.id, "en", "publish"]),
        {},
        format="json",
        **headers,
    )
    page.configuration["localizations"]["en"]["cta_label"] = ""
    page.save(update_fields=["configuration", "updated_at"])
    page_copy_blocked = client.post(
        reverse("share-page-transition", args=[page.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert page_copy_blocked.status_code == 400
    assert page_copy_blocked.data["details"]["localization_coverage"]["page_copy"]["missing"] == [
        "cta_label"
    ]
    page.configuration["localizations"]["en"]["cta_label"] = "Submit inquiry"
    page.save(update_fields=["configuration", "updated_at"])
    published = client.post(
        reverse("share-page-transition", args=[page.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert published.status_code == 200
    public_page = APIClient().get(
        reverse("public-catalog", args=[page.public_slug]),
        {"lang": "en"},
    )
    assert public_page.status_code == 200
    assert public_page.data["name"] == "English catalog"
    assert public_page.data["configuration"]["cta_label"] == "Submit inquiry"
    assert public_page.data["page_localization"]["status"] == "LOCALIZED"

    default_page = SharePage.objects.create(
        organization=organization,
        name="Default language gate",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.DRAFT,
        public_slug="default-language-gate",
        language="zh-CN",
    )
    SharePageProduct.objects.create(organization=organization, page=default_page, product=product)
    default_published = client.post(
        reverse("share-page-transition", args=[default_page.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    assert default_published.status_code == 200


def _source_asset(organization, product, media_root, index):
    storage_key = f"org/{organization.id}/products/{product.id}/original/view-{index}.png"
    path = Path(media_root) / "private" / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"mock-image")
    return Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        generated=False,
        qa_status="PASSED",
        mime_type="image/png",
        storage_key=storage_key,
    )


@pytest.mark.django_db(transaction=True)
def test_3d_feature_coverage_types_storage_and_authenticated_download(p2_context, tmp_path):
    client, _, organization, product, _, headers = p2_context
    disabled = client.post(
        reverse("product-generate", args=[product.id, "3d"]),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="3d-off",
        **headers,
    )
    assert disabled.status_code == 400

    with override_settings(SHOWRA_ENABLE_3D=True):
        insufficient = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {"cost_confirmed": True, "provider_key": "fixture_3d"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="3d-insufficient",
            **headers,
        )
    assert insufficient.status_code == 400
    assert int(insufficient.data["details"]["required_angles"]) == 2

    for index in range(2):
        _source_asset(organization, product, tmp_path, index)
    with (
        override_settings(SHOWRA_ENABLE_3D=True),
        patch("domains.products.views.process_product_generation.delay") as delay,
    ):
        created = client.post(
            reverse("product-generate", args=[product.id, "3d"]),
            {"cost_confirmed": True, "provider_key": "fixture_3d"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="3d-preview",
            **headers,
        )
    assert created.status_code == 202
    delay.assert_called_once()
    with override_settings(
        MEDIA_ROOT=tmp_path,
        SHOWRA_MODEL_PROVIDER="mock",
        SHOWRA_ENABLE_3D=True,
    ):
        process_product_generation.run(created.data["id"])
        asset = Asset.objects.get(product=product, type=AssetType.THREE_D_PREVIEW)
        assert asset.mime_type == "model/gltf-binary"
        assert asset.type != AssetType.SCENE_IMAGE
        content = (tmp_path / "private" / asset.storage_key).read_bytes()
        assert content[:4] == b"glTF"
        downloaded = client.get(reverse("asset-content", args=[asset.id]), **headers)
        assert downloaded.status_code == 200
        assert b"".join(downloaded.streaming_content) == content

    with override_settings(SHOWRA_ENABLE_3D=True):
        high_insufficient = client.post(
            reverse("product-generate", args=[product.id, "3d-high-quality"]),
            {"cost_confirmed": True, "provider_key": "fixture_3d"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="3d-high-insufficient",
            **headers,
        )
    assert high_insufficient.status_code == 400
    assert int(high_insufficient.data["details"]["required_angles"]) == 4
    for index in range(2, 4):
        _source_asset(organization, product, tmp_path, index)
    with (
        override_settings(SHOWRA_ENABLE_3D=True),
        patch("domains.products.views.process_product_generation.delay"),
    ):
        high_created = client.post(
            reverse("product-generate", args=[product.id, "3d-high-quality"]),
            {"cost_confirmed": True, "provider_key": "fixture_3d"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="3d-high-quality",
            **headers,
        )
    assert high_created.status_code == 202
    with override_settings(
        MEDIA_ROOT=tmp_path,
        SHOWRA_MODEL_PROVIDER="mock",
        SHOWRA_ENABLE_3D=True,
    ):
        process_product_generation.run(high_created.data["id"])
    high_asset = Asset.objects.get(product=product, type=AssetType.THREE_D_HIGH_QUALITY)
    assert high_asset.mime_type == "model/gltf-binary"
    assert high_asset.quality_level == "QUALITY"
    assert not Asset.objects.filter(
        product=product,
        model_run_id=high_asset.model_run_id,
        type=AssetType.SCENE_IMAGE,
    ).exists()


@pytest.mark.django_db
def test_share_link_attribution_uses_inquiry_chain_not_tracking(p2_context):
    client, owner, organization, product, _, headers = p2_context
    target_page = SharePage.objects.create(
        organization=organization,
        name="Campaign page",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
        published_at=timezone.now(),
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=target_page,
        product=product,
    )
    created_link = client.post(
        reverse("share-link-list", args=[target_page.id]),
        {
            "label": "Autumn fair",
            "campaign": "autumn-2026",
            "source": "TRADE_SHOW",
            "owner_id": owner.id,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="campaign-link-one",
        **headers,
    )
    assert created_link.status_code == 201
    link = ShareLink.objects.get(id=created_link.data["id"])
    updated_link = client.patch(
        reverse("share-link-detail", args=[target_page.id, link.id]),
        {
            "label": "Autumn fair VIP",
            "recipient_name": "VIP buyer",
            "campaign": "autumn-2026",
            "source": "TRADE_SHOW",
            "owner_id": owner.id,
            "password": "private-pass",
            "is_active": False,
        },
        format="json",
        **headers,
    )
    assert updated_link.status_code == 200
    assert "password" not in updated_link.data
    link.refresh_from_db()
    assert link.verify_password("private-pass") is True
    audit = AuditLog.objects.get(action="share_link.updated", entity_id=link.id)
    assert "private-pass" not in str(audit.before)
    assert "private-pass" not in str(audit.after)

    editor = User.objects.create_user(username="link-editor")
    OrganizationMember.objects.create(
        organization=organization,
        user=editor,
        role=OrganizationRole.EDITOR,
    )
    editor_client = APIClient()
    editor_client.force_authenticate(editor)
    assert (
        editor_client.patch(
            reverse("share-link-detail", args=[target_page.id, link.id]),
            {"label": "Forbidden"},
            format="json",
            **headers,
        ).status_code
        == 403
    )
    outsider = User.objects.create_user(username="link-outsider")
    assert (
        client.patch(
            reverse("share-link-detail", args=[target_page.id, link.id]),
            {"owner_id": outsider.id},
            format="json",
            **headers,
        ).status_code
        == 400
    )
    other = Organization.objects.create(name="Other attribution", slug="other-attribution")
    other_owner = User.objects.create_user(username="other-attribution-owner")
    OrganizationMember.objects.create(
        organization=other,
        user=other_owner,
        role=OrganizationRole.OWNER,
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    assert (
        other_client.patch(
            reverse("share-link-detail", args=[target_page.id, link.id]),
            {"label": "Cross tenant"},
            format="json",
            HTTP_X_ORGANIZATION_ID=str(other.id),
        ).status_code
        == 404
    )
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Campaign buyer",
        email="campaign@example.com",
    )
    inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-CAMPAIGN",
        contact=contact,
        page=target_page,
        share_link=link,
        assigned_to=owner,
        status=InquiryStatus.WON,
        closed_at=timezone.now(),
    )
    assert inquiry.share_link.source == "TRADE_SHOW"
    second_link = ShareLink.objects.create(
        organization=organization,
        page=target_page,
        campaign="autumn-2026-second",
        source="TRADE_SHOW",
        owner=owner,
    )
    Inquiry.objects.create(
        organization=organization,
        number="RFQ-CAMPAIGN-2",
        contact=contact,
        page=target_page,
        share_link=second_link,
        assigned_to=owner,
    )
    other_organization = Organization.objects.create(name="Other org", slug="other-p2-org")
    other_contact = BuyerContact.objects.create(
        organization=other_organization,
        name="Other buyer",
    )
    Inquiry.objects.create(
        organization=other_organization,
        number="RFQ-OTHER-P2",
        contact=other_contact,
        status=InquiryStatus.WON,
        closed_at=timezone.now(),
    )

    today = timezone.localdate()
    response = client.get(
        reverse("attribution-summary"),
        {
            "from": (today - timedelta(days=1)).isoformat(),
            "to": (today + timedelta(days=1)).isoformat(),
            "source": "TRADE_SHOW",
            "page_id": str(target_page.id),
            "owner_id": owner.id,
            "group_by": "source",
        },
        **headers,
    )
    assert response.status_code == 200
    assert response.data["definitions"]["tracking_events_used"] is False
    assert response.data["totals"] == {
        "created_inquiries": 2,
        "created_and_eventually_won": 1,
        "cohort_win_rate": 50.0,
        "won_closed": 1,
    }
    assert len(response.data["rows"]) == 1
    assert response.data["rows"][0]["source"] == "TRADE_SHOW"
    assert response.data["rows"][0]["created_inquiries"] == 2
    assert response.data["rows"][0]["cohort_win_rate"] == 50.0

    campaign_response = client.get(
        reverse("attribution-summary"),
        {
            "from": (today - timedelta(days=1)).isoformat(),
            "to": (today + timedelta(days=1)).isoformat(),
            "campaign": "autumn-2026",
            "group_by": "campaign",
        },
        **headers,
    )
    assert campaign_response.status_code == 200
    assert campaign_response.data["totals"]["created_inquiries"] == 1
    assert campaign_response.data["rows"][0]["campaign"] == "autumn-2026"

    for group_by, field in (("date", "date"), ("page", "page_id"), ("owner", "owner_id")):
        grouped = client.get(
            reverse("attribution-summary"),
            {
                "from": (today - timedelta(days=1)).isoformat(),
                "to": (today + timedelta(days=1)).isoformat(),
                "source": "TRADE_SHOW",
                "group_by": group_by,
            },
            **headers,
        )
        assert grouped.status_code == 200
        assert grouped.data["rows"][0][field] is not None
