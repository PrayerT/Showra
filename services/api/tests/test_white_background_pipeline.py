import uuid
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from PIL import Image, ImageDraw

from domains.accounts.models import AuditLog, Notification, Organization
from domains.ai.models import GenerationJob, ModelRun
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, QualityMode, Usage
from domains.assets.models import Asset, AssetType
from domains.assets.storage.local import _save_private, resolve_private_path
from domains.products.image_normalization import WHITE_BACKGROUND_NORMALIZATION_VERSION
from domains.products.models import Product
from domains.products.tasks import _enqueue_scene_after_white_background, _persist_result


def _generated_png(*, background=(254, 254, 254), touches_edge=False):
    image = Image.new("RGB", (768, 1376), background)
    draw = ImageDraw.Draw(image)
    left = 0 if touches_edge else 130
    draw.ellipse((left + 30, 915, 700, 990), fill=(230, 230, 230))
    draw.rounded_rectangle(
        (left, 445, 710, 950),
        radius=30,
        fill=(245, 245, 240),
        outline=(70, 75, 80),
        width=8,
    )
    draw.rectangle((250, 545, 570, 690), fill=(90, 110, 90))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _pipeline_objects(organization, product, *, key):
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.WHITE_BACKGROUND_EDIT.value,
        idempotency_key=key,
        input_payload={
            "product_id": str(product.id),
            "trigger": "fast_intake",
        },
    )
    request = ModelRequest(
        logical_task=LogicalTask.WHITE_BACKGROUND_EDIT,
        quality_mode=QualityMode.FAST,
        payload={"media": [{"id": str(uuid.uuid4())}], "prompt": "white background"},
        prompt_version="white_background/v2",
        organization_id=str(organization.id),
        trace_id=str(job.id),
    )
    response = ModelResponse(
        raw={"usage": {"width": 768, "height": 1376}},
        parsed={"image_urls": ["https://dashscope-result.example.aliyuncs.com/output.png"]},
        schema_valid=True,
        usage=Usage(image_count=1, generated_image_count=1),
        latency_ms=10,
        provider="dashscope",
        model_id="qwen-image-edit-plus",
        region="cn-beijing",
    )
    run = ModelRun.objects.create(
        organization=organization,
        job=job,
        logical_task=LogicalTask.WHITE_BACKGROUND_EDIT.value,
        provider="dashscope",
        model_id="qwen-image-edit-plus",
        region="cn-beijing",
        prompt_version="white_background/v2",
    )
    return job, request, response, run


@pytest.mark.django_db
def test_white_background_persistence_keeps_raw_and_gates_scene_on_framing(tmp_path):
    organization = Organization.objects.create(name="Framing Factory", slug="framing-factory")
    product = Product.objects.create(organization=organization, capture_profile="FAST")
    job, request, response, run = _pipeline_objects(organization, product, key="framing-applied")
    raw_content = _generated_png()

    with (
        override_settings(MEDIA_ROOT=tmp_path),
        patch(
            "domains.products.tasks._download_image",
            return_value=(raw_content, "image/png"),
        ),
    ):
        output = _persist_result(job, product, request, response, run)
        job.output_payload = output
        job.save(update_fields=["output_payload", "updated_at"])
        asset = Asset.objects.get(id=output["asset_id"])
        framing = asset.review_metadata["automatic"]["framing"]
        assert output["framing_applied"] is True
        assert framing["applied"] is True
        assert framing["normalization_version"] == WHITE_BACKGROUND_NORMALIZATION_VERSION
        assert (asset.width, asset.height) == (1600, 1600)
        assert asset.mime_type == "image/png"
        assert asset.qa_status == "NEEDS_REVIEW"
        assert asset.public_visibility == "PRIVATE"
        assert resolve_private_path(framing["raw_storage_key"]).read_bytes() == raw_content
        with Image.open(resolve_private_path(asset.storage_key)) as normalized:
            assert normalized.size == (1600, 1600)

        with patch("domains.products.tasks.process_product_generation.delay") as delay:
            _enqueue_scene_after_white_background(job, product, actor=None)
        delay.assert_called_once()
        assert GenerationJob.objects.filter(
            logical_task=LogicalTask.SCENE_GENERATION.value,
            input_payload__source_job_id=str(job.id),
        ).exists()

        fallback_job, fallback_request, fallback_response, fallback_run = _pipeline_objects(
            organization, product, key="framing-fallback"
        )
        with patch(
            "domains.products.tasks._download_image",
            return_value=(_generated_png(background=(205, 210, 215)), "image/png"),
        ):
            fallback_output = _persist_result(
                fallback_job,
                product,
                fallback_request,
                fallback_response,
                fallback_run,
            )
        fallback_job.output_payload = fallback_output
        fallback_job.save(update_fields=["output_payload", "updated_at"])
        assert fallback_output["framing_applied"] is False
        with patch("domains.products.tasks.process_product_generation.delay") as fallback_delay:
            _enqueue_scene_after_white_background(fallback_job, product, actor=None)
        fallback_delay.assert_called_once()
        repair_job = GenerationJob.objects.get(
            logical_task=LogicalTask.WHITE_BACKGROUND_EDIT.value,
            input_payload__source_job_id=str(fallback_job.id),
            input_payload__trigger="subject_isolation_repair",
        )
        assert repair_job.input_payload["failure_reason"] == (
            "background_not_confidently_near_white"
        )
        assert not GenerationJob.objects.filter(
            logical_task=LogicalTask.SCENE_GENERATION.value,
            input_payload__source_job_id=str(fallback_job.id),
        ).exists()

        repair_job.output_payload = {
            "product_id": str(product.id),
            "framing_applied": False,
            "framing_failure_reason": "subject_touches_source_edge",
        }
        repair_job.save(update_fields=["output_payload", "updated_at"])
        with patch("domains.products.tasks.process_product_generation.delay") as repair_delay:
            _enqueue_scene_after_white_background(repair_job, product, actor=None)
        repair_delay.assert_not_called()
        assert Notification.objects.filter(
            organization=organization,
            type="PRODUCT_ATTENTION_REQUIRED",
            entity_id=product.id,
        ).exists()


@pytest.mark.django_db
def test_white_background_backfill_is_dry_run_by_default_and_safe_on_apply(tmp_path):
    organization = Organization.objects.create(name="Backfill Factory", slug="backfill-factory")
    product = Product.objects.create(organization=organization, capture_profile="FAST")
    source_key = f"org/{organization.id}/products/{product.id}/generated/legacy.png"
    original_content = _generated_png()
    with override_settings(MEDIA_ROOT=tmp_path):
        _save_private(source_key, BytesIO(original_content), "image/png")
        asset = Asset.objects.create(
            organization=organization,
            product=product,
            type=AssetType.WHITE_BACKGROUND,
            generated=True,
            qa_status="NEEDS_REVIEW",
            mime_type="image/png",
            storage_key=source_key,
            public_visibility="PRIVATE",
        )
        protected_key = f"org/{organization.id}/products/{product.id}/generated/protected.png"
        _save_private(protected_key, BytesIO(original_content), "image/png")
        protected = Asset.objects.create(
            organization=organization,
            product=product,
            type=AssetType.WHITE_BACKGROUND,
            generated=True,
            qa_status="PASSED",
            mime_type="image/png",
            storage_key=protected_key,
            public_visibility="PUBLIC",
        )

        dry_output = StringIO()
        call_command("normalize_white_background_assets", stdout=dry_output)
        asset.refresh_from_db()
        assert asset.storage_key == source_key
        assert asset.width is None and asset.height is None
        assert "DRY RUN" in dry_output.getvalue()
        assert not list(Path(tmp_path).glob("private/**/raw/backfill-*"))

        apply_output = StringIO()
        call_command(
            "normalize_white_background_assets",
            "--apply",
            stdout=apply_output,
        )
        asset.refresh_from_db()
        protected.refresh_from_db()
        framing = asset.review_metadata["automatic"]["framing"]
        assert framing["normalization_version"] == WHITE_BACKGROUND_NORMALIZATION_VERSION
        assert framing["backfilled"] is True
        assert resolve_private_path(framing["raw_storage_key"]).read_bytes() == original_content
        assert resolve_private_path(asset.storage_key).is_file()
        assert (asset.width, asset.height) == (1600, 1600)
        assert protected.storage_key == protected_key
        assert protected.public_visibility == "PUBLIC"
        assert (
            AuditLog.objects.filter(
                action="asset.white_background_normalized",
                entity_id=asset.id,
            ).count()
            == 1
        )

        repeat_output = StringIO()
        call_command(
            "normalize_white_background_assets",
            "--apply",
            stdout=repeat_output,
        )
        assert "skipped=1" in repeat_output.getvalue()
        assert (
            AuditLog.objects.filter(
                action="asset.white_background_normalized",
                entity_id=asset.id,
            ).count()
            == 1
        )
