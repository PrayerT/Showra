import hashlib
from io import BytesIO
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from domains.accounts.models import Notification, Organization, OrganizationMember, OrganizationRole
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.base import ProviderResponseError
from domains.ai.types import LogicalTask, ModelResponse, Usage
from domains.assets.models import Asset, AssetType
from domains.capture.asr_ticket import decode_realtime_asr_ticket
from domains.capture.batch_localization import (
    apply_strict_exact_groups,
    normalize_localization_result,
)
from domains.capture.models import (
    AudioTranscript,
    CaptureMedia,
    CaptureSession,
    CaptureSessionStatus,
)
from domains.capture.tasks import _validate_extraction, process_capture_session
from domains.products.models import (
    ConfirmationStatus,
    Evidence,
    Product,
    ProductAttribute,
    ProductStatus,
)
from domains.products.tasks import process_product_generation

User = get_user_model()


@pytest.fixture
def tenant():
    user = User.objects.create_user(username="collector")
    organization = Organization.objects.create(name="Factory", slug="factory")
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.EDITOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return user, organization, client


@pytest.mark.django_db
def test_capture_list_requires_server_verified_organization_membership(tenant):
    user, organization, client = tenant
    other = Organization.objects.create(name="Other", slug="other")
    CaptureSession.objects.create(organization=other, profile="FAST")

    missing = client.get(reverse("capture-session-list"))
    unauthorized = client.get(reverse("capture-session-list"), HTTP_X_ORGANIZATION_ID=str(other.id))
    allowed = client.get(
        reverse("capture-session-list"), HTTP_X_ORGANIZATION_ID=str(organization.id)
    )

    assert missing.status_code == 400
    assert unauthorized.status_code == 401
    assert allowed.status_code == 200
    assert allowed.data == []
    assert OrganizationMember.objects.filter(user=user).count() == 1


@pytest.mark.django_db
def test_realtime_asr_ticket_is_short_lived_and_tenant_scoped(tenant):
    user, organization, client = tenant
    session = CaptureSession.objects.create(organization=organization, profile="FAST")

    response = client.post(
        reverse("capture-asr-ticket", args=[session.id]),
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.data["expires_in"] == 60
    payload = decode_realtime_asr_ticket(response.data["ticket"])
    assert payload == {
        "user_id": str(user.id),
        "organization_id": str(organization.id),
        "session_id": str(session.id),
    }
    assert "token=" not in response.data["ticket"]


def test_batch_localization_normalizes_qwen_boxes_without_trusting_coarse_grouping():
    parsed = {
        "objects": [
            {
                "object_id": "one",
                "label": "泵候选",
                "box_2d": [100, 200, 400, 500],
            },
            {
                "object_id": "two",
                "label": "泵候选",
                "box_2d": [500, 100, 900, 450],
            },
        ],
        "warnings": [],
    }

    pending = normalize_localization_result(parsed, auto_merge=True)
    separate = normalize_localization_result(parsed, auto_merge=False)

    assert pending["objects"][0]["box"] == {
        "left": 0.1,
        "top": 0.2,
        "right": 0.4,
        "bottom": 0.5,
    }
    assert [item["group_id"] for item in pending["objects"]] == ["A", "B"]
    assert [item["group_id"] for item in separate["objects"]] == ["A", "B"]
    assert pending["objects"][0]["exact_match_status"] == "PENDING"
    assert pending["source_type"] == "inferred"


def test_batch_localization_never_exposes_english_hint_labels():
    parsed = {
        "objects": [
            {
                "object_id": "mouse",
                "label": "Razer gaming mouse",
                "box_2d": [100, 100, 400, 500],
            },
            {
                "object_id": "unknown",
                "label": "industrial widget",
                "box_2d": [500, 100, 900, 500],
            },
        ],
        "warnings": [],
    }

    result = normalize_localization_result(parsed, auto_merge=False)

    assert [item["hint_label"] for item in result["objects"]] == ["鼠标", "待确认产品"]


def _exact_assessment(object_id: str, group: str, **overrides):
    return {
        "object_id": object_id,
        "exact_group_key": group,
        "exact_match_confidence": 0.995,
        "evidence_quality": "GOOD",
        "product_type": "external gear",
        "outline_signature": "round 12-tooth outline",
        "size_signature": "diameter ratio 1.0",
        "interface_signature": "round center bore",
        "marking_signature": "none-visible",
        "variant_signature": "dark steel finish",
        "exact_match_checks": {
            "same_product_type": True,
            "same_outline": True,
            "same_size": True,
            "same_interface": True,
            "same_marking": True,
            "same_variant": True,
            "no_visible_conflict": True,
            "sufficient_evidence": True,
        },
        "conflicts": [],
        **overrides,
    }


def test_strict_grouping_merges_only_complete_identical_fingerprints():
    detected = normalize_localization_result(
        {
            "objects": [
                {"object_id": "one", "label": "齿轮", "box_2d": [0, 0, 400, 400]},
                {"object_id": "two", "label": "齿轮", "box_2d": [500, 0, 900, 400]},
            ],
            "warnings": [],
        },
        auto_merge=True,
    )["objects"]

    merged = apply_strict_exact_groups(
        detected,
        {"objects": [_exact_assessment("one", "gear"), _exact_assessment("two", "gear")]},
    )
    different = apply_strict_exact_groups(
        detected,
        {
            "objects": [
                _exact_assessment("one", "gear"),
                _exact_assessment(
                    "two",
                    "gear",
                    outline_signature="round 14-tooth outline",
                    conflicts=["tooth count differs"],
                ),
            ]
        },
    )
    uncertain = apply_strict_exact_groups(
        detected,
        {
            "objects": [
                _exact_assessment("one", "gear"),
                _exact_assessment("two", "gear", evidence_quality="PARTIAL"),
            ]
        },
    )

    assert [item["group_id"] for item in merged] == ["A", "A"]
    assert [item["exact_match_status"] for item in merged] == ["CONFIRMED", "CONFIRMED"]
    assert [item["group_id"] for item in different] == ["A", "B"]
    assert [item["group_id"] for item in uncertain] == ["A", "B"]


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_batch_localization_endpoint_returns_interactive_inferred_groups(tenant):
    _, organization, client = tenant
    buffer = BytesIO()
    Image.new("RGB", (1000, 1000), "white").save(buffer, format="PNG")
    body = buffer.getvalue()
    checksum = hashlib.sha256(body).hexdigest()

    response = client.post(
        reverse("capture-batch-localize"),
        {
            "image": SimpleUploadedFile("batch.png", body, content_type="image/png"),
            "mime_type": "image/png",
            "checksum": checksum,
            "auto_merge": "true",
        },
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="batch-localize-one",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )

    assert response.status_code == 200
    assert response.data["source_type"] == "inferred"
    assert response.data["group_count"] == 5
    assert response.data["strict_grouping_available"] is True
    assert [item["group_id"] for item in response.data["objects"]] == ["A", "B", "C", "D", "E"]
    assert all(item["exact_match_status"] == "PENDING" for item in response.data["objects"])
    assert response.data["objects"][0]["hint_label"] == "液压泵候选"
    job = GenerationJob.objects.get(id=response.data["job_id"])
    assert job.status == GenerationJobStatus.SUCCEEDED
    runs = ModelRun.objects.filter(job=job)
    assert runs.count() == 1
    assert runs.get().logical_task == LogicalTask.BATCH_OBJECT_LOCALIZATION
    assert all(run.schema_valid for run in runs)

    grouping = client.post(
        reverse("capture-batch-group-exact"),
        {
            "image": SimpleUploadedFile("batch.png", body, content_type="image/png"),
            "mime_type": "image/png",
            "checksum": checksum,
            "localization_job_id": response.data["job_id"],
        },
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="batch-group-one",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    assert grouping.status_code == 200
    assert grouping.data["group_count"] == 3
    assert grouping.data["auto_merge_applied"] is True
    assert [item["group_id"] for item in grouping.data["objects"]] == [
        "A",
        "A",
        "A",
        "B",
        "C",
    ]
    grouping_job = GenerationJob.objects.get(id=grouping.data["job_id"])
    assert grouping_job.logical_task == LogicalTask.BATCH_EXACT_GROUPING
    grouping_run = ModelRun.objects.get(job=grouping_job)
    assert grouping_run.logical_task == LogicalTask.BATCH_EXACT_GROUPING
    assert grouping_run.schema_valid

    replay = client.post(
        reverse("capture-batch-localize"),
        {
            "image": SimpleUploadedFile("batch.png", body, content_type="image/png"),
            "mime_type": "image/png",
            "checksum": checksum,
            "auto_merge": "true",
        },
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="batch-localize-one",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    assert replay.status_code == 200
    assert replay.data["job_id"] == response.data["job_id"]
    assert ModelRun.objects.filter(job=job).count() == 1

    grouping_replay = client.post(
        reverse("capture-batch-group-exact"),
        {
            "image": SimpleUploadedFile("batch.png", body, content_type="image/png"),
            "mime_type": "image/png",
            "checksum": checksum,
            "localization_job_id": response.data["job_id"],
        },
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="batch-group-one",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    assert grouping_replay.status_code == 200
    assert grouping_replay.data["job_id"] == grouping.data["job_id"]
    assert ModelRun.objects.filter(job=grouping_job).count() == 1


@pytest.mark.django_db
def test_media_presign_accepts_group_bounding_box(tenant):
    _, organization, client = tenant
    session = CaptureSession.objects.create(organization=organization, profile="FAST")
    body = b"\x89PNG\r\n\x1a\nshowra-group-image"
    checksum = hashlib.sha256(body).hexdigest()

    response = client.post(
        reverse("capture-media-presign", args=[session.id]),
        {
            "media_type": "IMAGE",
            "capture_angle": "MAIN",
            "subject_left": 0.1,
            "subject_top": 0.2,
            "subject_right": 0.7,
            "subject_bottom": 0.8,
            "filename": "batch.png",
            "mime_type": "image/png",
            "checksum": checksum,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-box-presign",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )

    assert response.status_code == 201
    media = CaptureMedia.objects.get(id=response.data["media_id"])
    assert media.metadata["subject_hint"] == {
        "type": "box",
        "left": 0.1,
        "top": 0.2,
        "right": 0.7,
        "bottom": 0.8,
    }


@pytest.mark.django_db(transaction=True)
def test_answering_needs_input_queues_resumed_capture_processing(tenant):
    user, organization, client = tenant
    session = CaptureSession.objects.create(
        organization=organization,
        profile="QUALITY",
        status=CaptureSessionStatus.NEEDS_INPUT,
    )

    with patch("domains.capture.views.process_capture_session.delay") as delay:
        response = client.post(
            reverse("capture-answer", args=[session.id]),
            {
                "question_key": "commercial_terms",
                "question_text": "最小起订量是多少？",
                "answer_text": "100 件",
                "marked_unknown": False,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="resume-needs-input",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
        )

    assert response.status_code == 201
    session.refresh_from_db()
    assert session.status == CaptureSessionStatus.PROCESSING
    job = GenerationJob.objects.get(
        organization=organization,
        logical_task="capture_pipeline",
        input_payload__capture_session_id=str(session.id),
    )
    assert job.status == GenerationJobStatus.QUEUED
    assert job.input_payload["actor_id"] == user.pk
    delay.assert_called_once_with(str(job.id))


@pytest.mark.django_db(transaction=True)
def test_photo_upload_finalize_and_mock_product_draft(tenant, tmp_path):
    user, organization, client = tenant
    tenant_header = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    with override_settings(
        MEDIA_ROOT=tmp_path,
        SHOWRA_STORAGE_BACKEND="local",
        SHOWRA_MODEL_PROVIDER="mock",
    ):
        create = client.post(
            reverse("capture-session-list"),
            {"profile": "FAST"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="capture-one",
            **tenant_header,
        )
        assert create.status_code == 201
        session_id = create.data["id"]

        body = b"\x89PNG\r\n\x1a\nshowra-test-image"
        checksum = hashlib.sha256(body).hexdigest()
        presign = client.post(
            reverse("capture-media-presign", args=[session_id]),
            {
                "media_type": "IMAGE",
                "capture_angle": "MAIN",
                "subject_x": 0.5,
                "subject_y": 0.5,
                "filename": "product.png",
                "mime_type": "image/png",
                "checksum": checksum,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="media-one",
            **tenant_header,
        )
        assert presign.status_code == 201
        media_id = presign.data["media_id"]
        media_metadata = CaptureMedia.objects.get(id=media_id).metadata
        assert media_metadata["capture_angle"] == "MAIN"
        assert media_metadata["subject_hint"] == {
            "type": "crosshair",
            "x": 0.5,
            "y": 0.5,
        }
        upload_path = urlparse(presign.data["upload"]["upload_url"]).path

        repeated_presign = client.post(
            reverse("capture-media-presign", args=[session_id]),
            {
                "media_type": "IMAGE",
                "capture_angle": "MAIN",
                "subject_x": 0.5,
                "subject_y": 0.5,
                "filename": "product.png",
                "mime_type": "image/png",
                "checksum": checksum,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="media-retry",
            **tenant_header,
        )
        assert repeated_presign.status_code == 201
        assert repeated_presign.data["media_id"] == media_id
        assert CaptureMedia.objects.filter(session_id=session_id).count() == 1

        upload = client.put(upload_path, body, content_type="image/png")
        assert upload.status_code == 201
        assert upload.data["checksum"] == checksum

        complete = client.post(
            reverse("capture-media-complete", args=[session_id]),
            {"media_id": media_id, "size_bytes": len(body)},
            format="json",
            HTTP_IDEMPOTENCY_KEY="complete-one",
            **tenant_header,
        )
        assert complete.status_code == 200
        assert complete.data["quality_feedback"] == {
            "skipped": True,
            "issues": [],
            "retake": False,
        }
        assert complete.data["next_angle"] is None

        next_question = client.get(
            reverse("capture-next-question", args=[session_id]),
            **tenant_header,
        )
        assert next_question.status_code == 200
        assert next_question.data == {
            "question": None,
            "stop_reason": "fast_intake_no_questions",
        }

        with patch("domains.capture.views.process_capture_session.delay") as delay:
            finalize = client.post(
                reverse("capture-finalize", args=[session_id]),
                {},
                format="json",
                HTTP_IDEMPOTENCY_KEY="finalize-one",
                **tenant_header,
            )
        assert finalize.status_code == 202
        job_id = finalize.data["id"]
        delay.assert_called_once_with(job_id)
        immediate_product = Product.objects.get(capture_session_id=session_id)
        assert not GenerationJob.objects.filter(
            input_payload__product_id=str(immediate_product.id),
            input_payload__trigger="fast_intake",
        ).exists()
        assert finalize.data["output_payload"] == {
            "product_id": str(immediate_product.id),
            "intake_complete": True,
        }
        assert immediate_product.status == ProductStatus.PROCESSING
        assert immediate_product.completeness["fast_intake"] is True
        assert Asset.objects.get(product=immediate_product).type == AssetType.ORIGINAL_IMAGE

        session_detail = client.get(
            reverse("capture-session-detail", args=[session_id]),
            **tenant_header,
        )
        assert session_detail.status_code == 200
        assert session_detail.data["latest_job"]["id"] == str(job_id)

        media_content = client.get(
            reverse("capture-media-content", args=[session_id, media_id]),
            **tenant_header,
        )
        assert media_content.status_code == 200
        assert b"".join(media_content.streaming_content) == body
        assert media_content["Content-Type"] == "image/png"

        with patch("domains.products.tasks.process_product_generation.delay") as generation_delay:
            process_capture_session.run(job_id)
        generation_delay.assert_called_once()
        assert set(
            GenerationJob.objects.filter(
                input_payload__product_id=str(immediate_product.id),
                input_payload__trigger="fast_intake",
            ).values_list("logical_task", flat=True)
        ) == {"white_background_edit"}
        white_job = GenerationJob.objects.get(
            input_payload__product_id=str(immediate_product.id),
            logical_task="white_background_edit",
        )
        with patch(
            "domains.products.tasks.process_product_generation.delay"
        ) as scene_generation_delay:
            process_product_generation.run(str(white_job.id))
        scene_generation_delay.assert_called_once()
        scene_job = GenerationJob.objects.get(
            input_payload__source_job_id=str(white_job.id),
            logical_task="scene_generation",
        )
        process_product_generation.run(str(scene_job.id))

    session = CaptureSession.objects.get(id=session_id)
    job = GenerationJob.objects.get(id=job_id)
    product = Product.objects.get(capture_session=session)

    assert session.status == CaptureSessionStatus.REVIEW_READY
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert job.output_payload == {"product_id": str(product.id)}
    assert product.status == ProductStatus.NEEDS_REVIEW
    assert product.name["value"] is None
    assert product.name["evidence_ids"] == []
    assert Evidence.objects.filter(product=product).count() == 1
    original_asset = Asset.objects.get(product=product, type=AssetType.ORIGINAL_IMAGE)
    white_asset = Asset.objects.get(product=product, type=AssetType.WHITE_BACKGROUND)
    scene_asset = Asset.objects.get(product=product, type=AssetType.SCENE_IMAGE)
    assert white_asset.source_asset_ids == [str(original_asset.id)]
    assert scene_asset.source_asset_ids == [str(white_asset.id)]
    assert ModelRun.objects.get(job=job).provider == "mock"

    product_response = client.get(reverse("product-detail", args=[product.id]), **tenant_header)
    assert product_response.status_code == 200
    assert product_response.data["status"] == ProductStatus.NEEDS_REVIEW


def _create_processing_job(tenant, tmp_path):
    user, organization, _ = tenant
    session = CaptureSession.objects.create(
        organization=organization,
        profile="FAST",
        status=CaptureSessionStatus.PROCESSING,
    )
    body = b"\x89PNG\r\n\x1a\nshowra-real-provider-test"
    checksum = hashlib.sha256(body).hexdigest()
    storage_key = f"org/{organization.id}/capture/{session.id}/original/test.png"
    target = tmp_path / "private" / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    media = CaptureMedia.objects.create(
        organization=organization,
        session=session,
        media_type="IMAGE",
        original_filename="test.png",
        storage_key=storage_key,
        mime_type="image/png",
        checksum=checksum,
        upload_completed=True,
    )
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task="capture_pipeline",
        idempotency_key=f"job-{session.id}",
        input_payload={"capture_session_id": str(session.id), "actor_id": user.pk},
    )
    return session, media, job


def _add_audio_media(session, tmp_path):
    body = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00"
    checksum = hashlib.sha256(body).hexdigest()
    storage_key = f"org/{session.organization_id}/capture/{session.id}/original/note.wav"
    target = tmp_path / "private" / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return CaptureMedia.objects.create(
        organization=session.organization,
        session=session,
        media_type="AUDIO",
        original_filename="note.wav",
        storage_key=storage_key,
        mime_type="audio/wav",
        checksum=checksum,
        upload_completed=True,
    )


def _extraction_response(media_id: str) -> ModelResponse:
    parsed = {
        "product_identity": {
            "name": {
                "key": "name",
                "value": "Blue Bottle",
                "source_type": "observed",
                "evidence_refs": [media_id],
                "confidence": 0.95,
            },
            "model_number": None,
        },
        "attributes": [
            {
                "key": "color",
                "display_name": "Color",
                "value": "Blue",
                "source_type": "observed",
                "evidence_refs": [media_id],
                "confidence": 0.9,
            }
        ],
        "conflicts": [],
        "missing_critical_fields": ["model_number"],
        "inferred_marketing_fields": [],
    }
    return ModelResponse(
        raw={"choices": [{"message": {"content": "valid JSON"}}]},
        parsed=parsed,
        schema_valid=True,
        usage=Usage(input_tokens=100, output_tokens=30, image_count=1),
        latency_ms=20,
        provider="dashscope",
        model_id="qwen3-vl-flash",
        region="cn-beijing",
    )


def test_extraction_discards_primitive_identity_guessed_from_image():
    media_id = "media-one"
    response = _extraction_response(media_id)
    response.parsed["product_identity"]["name"] = "剪刀"
    response.schema_valid = False

    parsed = _validate_extraction(response, {media_id})

    assert parsed["product_identity"]["name"] is None
    assert parsed["missing_critical_fields"] == ["name", "model_number"]


def test_extraction_discards_observed_identity_even_with_high_confidence():
    media_id = "media-one"
    response = _extraction_response(media_id)
    response.parsed["product_identity"] = {
        "name": {
            "key": "product_identity.name",
            "value": "剪刀",
            "source_type": "observed",
            "evidence_refs": [media_id],
            "confidence": 1.0,
        },
        "model_number": {
            "key": "product_identity.model_number",
            "value": None,
            "source_type": "observed",
            "evidence_refs": [media_id],
            "confidence": 0.0,
        },
    }
    response.parsed["missing_critical_fields"] = []
    response.schema_valid = False

    parsed = _validate_extraction(response, {media_id})

    assert parsed["product_identity"]["name"] is None
    assert parsed["product_identity"]["model_number"] is None
    assert parsed["missing_critical_fields"] == ["name", "model_number"]


def test_extraction_accepts_identity_only_from_operator_speech():
    image_id = "image-one"
    audio_id = "audio-one"
    response = _extraction_response(image_id)
    response.parsed["product_identity"] = {
        "name": {
            "key": "product_identity.name",
            "value": "雷蛇巴塞利斯蛇 V3 专业版",
            "source_type": "declared",
            "evidence_refs": [audio_id, image_id],
            "confidence": 0.72,
        },
        "model_number": {
            "key": "model_number",
            "value": "图片猜测型号",
            "source_type": "observed",
            "evidence_refs": [image_id],
            "confidence": 1,
        },
    }
    response.parsed["missing_critical_fields"] = []

    parsed = _validate_extraction(
        response,
        {image_id, audio_id},
        {audio_id: "员工说：这是雷蛇巴塞利斯蛇 V3 专业版。"},
    )

    assert parsed["product_identity"]["name"] == {
        "key": "name",
        "value": "雷蛇巴塞利斯蛇 V3 专业版",
        "source_type": "declared",
        "evidence_refs": [audio_id],
        "confidence": 1,
    }
    assert parsed["product_identity"]["model_number"] is None
    assert parsed["missing_critical_fields"] == ["model_number"]


def test_extraction_discards_identity_tokens_not_present_in_operator_speech():
    audio_id = "audio-one"
    response = _extraction_response(audio_id)
    response.parsed["product_identity"]["name"] = {
        "key": "name",
        "value": "雷蛇巴塞利斯蛇 V3 专业版游戏鼠标",
        "source_type": "declared",
        "evidence_refs": [audio_id],
        "confidence": 1,
    }

    parsed = _validate_extraction(
        response,
        {audio_id},
        {audio_id: "这是一个雷蛇鼠标。"},
    )

    assert parsed["product_identity"]["name"] is None
    assert "name" in parsed["missing_critical_fields"]


def test_image_attributes_without_evidence_refs_move_to_pending_array():
    media_id = "image-one"
    response = _extraction_response(media_id)
    response.parsed["attributes"][0]["evidence_refs"] = []
    response.schema_valid = False

    parsed = _validate_extraction(response, {media_id})

    assert parsed["attributes"] == []
    assert parsed["pending_attributes"] == [
        {
            "key": "color",
            "display_name": "Color",
            "value": "Blue",
            "unit": "",
            "source_type": "observed",
            "evidence_refs": [],
            "confidence": 0.9,
            "confirmation_status": ConfirmationStatus.UNCONFIRMED,
            "reason_codes": [
                "IMAGE_ANALYSIS_REQUIRES_CONFIRMATION",
                "MISSING_EVIDENCE_REF",
            ],
        }
    ]


@pytest.mark.django_db(transaction=True)
def test_image_only_extraction_keeps_pending_attributes_but_not_product_identity(tenant, tmp_path):
    session, media, job = _create_processing_job(tenant, tmp_path)
    response = _extraction_response(str(media.id))

    class FakeGateway:
        async def invoke(self, request):
            assert request.response_schema is not None
            assert request.payload["target_language"] == "zh-CN"
            assert request.payload["media"][0]["data_url"].startswith("data:image/png;base64,")
            assert "storage_key" not in request.payload["media"][0]
            return response

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_PROVIDER="dashscope",
            DASHSCOPE_WORKSPACE_ID="",
        ),
        patch("domains.capture.tasks.build_model_gateway", return_value=FakeGateway()),
    ):
        process_capture_session.run(str(job.id))

    session.refresh_from_db()
    job.refresh_from_db()
    product = Product.objects.get(capture_session=session)
    evidence = Evidence.objects.get(product=product, source_asset_id=media.id)
    model_run = ModelRun.objects.get(job=job)

    assert session.status == CaptureSessionStatus.REVIEW_READY
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert product.name["value"] is None
    assert product.name["evidence_ids"] == []
    assert not ProductAttribute.objects.filter(product=product, key="color").exists()
    assert product.pending_attributes == [
        {
            "key": "color",
            "display_name": "Color",
            "value": "Blue",
            "unit": "",
            "source_type": "observed",
            "evidence_ids": [str(evidence.id)],
            "confidence": 0.9,
            "confirmation_status": ConfirmationStatus.UNCONFIRMED,
            "reason_codes": ["IMAGE_ANALYSIS_REQUIRES_CONFIRMATION"],
        }
    ]
    assert evidence.model_run_id == model_run.id
    assert model_run.provider == "dashscope"
    assert model_run.request_metadata["media_ids"] == [str(media.id)]
    assert product.completeness["content_status"] == "INCOMPLETE"
    assert product.completeness["risk_status"] == "ATTENTION"
    assert product.completeness["risk_reasons"] == [
        "员工尚未通过语音录入商品名称",
        "图片分析属性待人工确认",
    ]
    assert Notification.objects.filter(type="PRODUCT_ATTENTION_REQUIRED").exists()


@pytest.mark.django_db(transaction=True)
def test_audio_transcript_becomes_declared_product_fact_with_traceable_evidence(tenant, tmp_path):
    session, image, job = _create_processing_job(tenant, tmp_path)
    audio = _add_audio_media(session, tmp_path)
    transcript_text = "材质是铝合金，型号是 M-1。"
    requests = []

    class FakeGateway:
        async def invoke(self, request):
            requests.append(request)
            if request.logical_task == LogicalTask.FINAL_ASR:
                assert request.payload["audio"]["id"] == str(audio.id)
                assert request.payload["audio"]["data_url"].startswith("data:audio/wav;base64,")
                return ModelResponse(
                    raw={"output": {"text": transcript_text}},
                    parsed={"text": transcript_text, "language": "zh-CN"},
                    schema_valid=True,
                    usage=Usage(audio_duration_seconds=2.5),
                    latency_ms=10,
                    provider="dashscope",
                    model_id="qwen3-asr-flash",
                    region="cn-beijing",
                )

            assert request.logical_task == LogicalTask.STRUCTURED_EXTRACTION
            assert transcript_text in request.payload["text"]
            assert f"Speech evidence ID: {audio.id}" in request.payload["text"]
            assert request.payload["evidence_ids"] == sorted([str(image.id), str(audio.id)])
            parsed = _extraction_response(str(image.id)).parsed
            parsed["product_identity"]["model_number"] = {
                "key": "model_number",
                "value": "M-1",
                "source_type": "declared",
                "evidence_refs": [str(audio.id)],
                "confidence": 0.99,
            }
            parsed["attributes"].append(
                {
                    "key": "material",
                    "display_name": "材质",
                    "value": "铝合金",
                    "source_type": "declared",
                    "evidence_refs": [str(audio.id)],
                    "confidence": 0.98,
                }
            )
            parsed["missing_critical_fields"] = []
            return ModelResponse(
                raw={"choices": [{"message": {"content": "valid JSON"}}]},
                parsed=parsed,
                schema_valid=True,
                usage=Usage(input_tokens=120, output_tokens=35, image_count=1),
                latency_ms=20,
                provider="dashscope",
                model_id="qwen3-vl-flash",
                region="cn-beijing",
            )

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_PROVIDER="dashscope",
            DASHSCOPE_WORKSPACE_ID="",
        ),
        patch("domains.capture.tasks.build_model_gateway", return_value=FakeGateway()),
    ):
        process_capture_session.run(str(job.id))

    job.refresh_from_db()
    product = Product.objects.get(capture_session=session)
    transcript = AudioTranscript.objects.get(session=session, media=audio, is_final=True)
    audio_evidence = Evidence.objects.get(product=product, source_asset_id=audio.id)
    material = ProductAttribute.objects.get(product=product, key="material")
    runs = ModelRun.objects.filter(job=job).order_by("created_at")

    assert [request.logical_task for request in requests] == [
        LogicalTask.FINAL_ASR,
        LogicalTask.STRUCTURED_EXTRACTION,
    ]
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert transcript.text == transcript_text
    assert transcript.model_run_id == runs[0].id
    assert audio_evidence.raw_text == transcript_text
    assert audio_evidence.model_run_id == runs[0].id
    assert material.value == "铝合金"
    assert material.source_type == "declared"
    assert material.evidence_ids == [str(audio_evidence.id)]
    assert product.name["value"] is None
    assert product.model_number["value"] == "M-1"
    assert product.model_number["source_type"] == "declared"
    assert product.model_number["evidence_ids"] == [str(audio_evidence.id)]
    assert product.model_number["confirmation_status"] == ConfirmationStatus.CONFIRMED
    assert product.completeness["audio_transcription"] == {
        "attempted": 1,
        "succeeded": 1,
        "failed": 0,
    }
    assert runs.count() == 2


@pytest.mark.django_db(transaction=True)
def test_realtime_transcript_is_reused_without_waiting_for_final_asr(tenant, tmp_path):
    session, image, job = _create_processing_job(tenant, tmp_path)
    audio = _add_audio_media(session, tmp_path)
    transcript_text = "型号是 M-1，材质是铝合金。"
    live_transcript = AudioTranscript.objects.create(
        organization=session.organization,
        session=session,
        text=transcript_text,
        language="zh-CN",
        is_final=True,
    )
    requests = []

    class FakeGateway:
        async def invoke(self, request):
            requests.append(request)
            assert request.logical_task == LogicalTask.STRUCTURED_EXTRACTION
            assert transcript_text in request.payload["text"]
            return _extraction_response(str(image.id))

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_PROVIDER="dashscope",
            DASHSCOPE_WORKSPACE_ID="",
        ),
        patch("domains.capture.tasks.build_model_gateway", return_value=FakeGateway()),
    ):
        process_capture_session.run(str(job.id))

    live_transcript.refresh_from_db()
    product = Product.objects.get(capture_session=session)
    assert live_transcript.media_id == audio.id
    assert [request.logical_task for request in requests] == [LogicalTask.STRUCTURED_EXTRACTION]
    assert product.completeness["audio_transcription"] == {
        "attempted": 1,
        "succeeded": 1,
        "failed": 0,
    }


@pytest.mark.django_db(transaction=True)
def test_audio_transcription_failure_does_not_block_fast_image_intake(tenant, tmp_path):
    session, image, job = _create_processing_job(tenant, tmp_path)
    _add_audio_media(session, tmp_path)
    extraction_response = _extraction_response(str(image.id))
    structured_requests = []

    class FakeGateway:
        async def invoke(self, request):
            if request.logical_task == LogicalTask.FINAL_ASR:
                raise ProviderResponseError("ASR unavailable")
            structured_requests.append(request)
            return extraction_response

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_PROVIDER="dashscope",
            DASHSCOPE_WORKSPACE_ID="",
        ),
        patch("domains.capture.tasks.build_model_gateway", return_value=FakeGateway()),
    ):
        process_capture_session.run(str(job.id))

    job.refresh_from_db()
    product = Product.objects.get(capture_session=session)
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert len(structured_requests) == 1
    assert "text" not in structured_requests[0].payload
    assert structured_requests[0].payload["evidence_ids"] == [str(image.id)]
    assert not AudioTranscript.objects.filter(session=session).exists()
    assert product.completeness["audio_transcription"] == {
        "attempted": 1,
        "succeeded": 0,
        "failed": 1,
    }


@pytest.mark.django_db(transaction=True)
def test_unknown_image_evidence_reference_is_quarantined_without_retry(tenant, tmp_path):
    session, _, job = _create_processing_job(tenant, tmp_path)
    unsupported_media = CaptureMedia.objects.create(
        organization=session.organization,
        session=session,
        media_type="VIDEO",
        original_filename="unsupported.mp4",
        storage_key="not-sent-to-model.mp4",
        mime_type="video/mp4",
        checksum="not-used",
        upload_completed=True,
    )
    response = _extraction_response(str(unsupported_media.id))
    calls = 0

    class FakeGateway:
        async def invoke(self, request):
            nonlocal calls
            calls += 1
            return response

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_PROVIDER="dashscope",
            DASHSCOPE_WORKSPACE_ID="",
        ),
        patch("domains.capture.tasks.build_model_gateway", return_value=FakeGateway()),
    ):
        process_capture_session.run(str(job.id))

    session.refresh_from_db()
    job.refresh_from_db()
    assert calls == 1
    assert session.status == CaptureSessionStatus.REVIEW_READY
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert job.attempt == 1
    assert ModelRun.objects.filter(job=job, schema_valid=True).count() == 1
    product = Product.objects.get(capture_session=session)
    assert product.status == ProductStatus.NEEDS_REVIEW
    assert product.completeness["risk_status"] == "ATTENTION"
    assert product.completeness["risk_reasons"] == [
        "员工尚未通过语音录入商品名称",
        "图片分析属性待人工确认",
    ]
    assert product.pending_attributes[0]["key"] == "color"
    assert product.pending_attributes[0]["evidence_ids"] == []
    assert product.pending_attributes[0]["reason_codes"] == [
        "IMAGE_ANALYSIS_REQUIRES_CONFIRMATION",
        "UNKNOWN_EVIDENCE_REF",
    ]
    assert Asset.objects.filter(product=product, type=AssetType.ORIGINAL_IMAGE).exists()
    assert response.parsed["product_identity"]["name"]["evidence_refs"] == [
        str(unsupported_media.id)
    ]


def test_declared_attribute_with_unknown_evidence_reference_still_fails():
    response = _extraction_response("unknown-media")
    response.parsed["attributes"][0]["source_type"] = "declared"

    with pytest.raises(ProviderResponseError, match="unknown evidence"):
        _validate_extraction(response, {"known-media"})


@pytest.mark.django_db
def test_local_upload_streams_body_larger_than_django_memory_default(tenant, tmp_path):
    _, organization, client = tenant
    session = CaptureSession.objects.create(organization=organization, profile="FAST")
    body = b"x" * (3 * 1024 * 1024)
    checksum = hashlib.sha256(body).hexdigest()

    with override_settings(
        MEDIA_ROOT=tmp_path,
        SHOWRA_STORAGE_BACKEND="local",
        SHOWRA_MAX_UPLOAD_BYTES=4 * 1024 * 1024,
        DATA_UPLOAD_MAX_MEMORY_SIZE=1024,
    ):
        presign = client.post(
            reverse("capture-media-presign", args=[session.id]),
            {
                "media_type": "IMAGE",
                "capture_angle": "FRONT",
                "filename": "large.jpg",
                "mime_type": "image/jpeg",
                "checksum": checksum,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="large-media",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
        )
        upload_path = urlparse(presign.data["upload"]["upload_url"]).path
        upload = client.put(upload_path, body, content_type="image/jpeg")

    assert presign.status_code == 201
    assert upload.status_code == 201
    assert upload.data["size_bytes"] == len(body)
    assert upload.data["checksum"] == checksum
