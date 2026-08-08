import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from jsonschema import Draft202012Validator
from rest_framework.test import APIClient

from domains.accounts.models import (
    AuditLog,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from domains.ai.models import GenerationJob, GenerationJobStatus, ModelRun
from domains.ai.providers.dashscope import DashScopeProvider
from domains.ai.providers.mock import MockProvider
from domains.ai.resources import load_prompt, load_response_schema
from domains.ai.types import (
    LogicalTask,
    ModelRequest,
    QualityMode,
    ResolvedModelRoute,
)
from domains.products.models import (
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    OutboundClaimStatus,
    Product,
    ProductPromotionProfile,
    ProductPromotionProfileStatus,
)
from domains.products.promotion_profile_tasks import (
    _draft_document,
    process_promotion_profile_draft,
)

User = get_user_model()


def _product_with_evidence() -> tuple[Organization, Product, Evidence]:
    organization = Organization.objects.create(
        name="Powder Parts",
        slug="powder-promotion-ai",
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status="ACTIVE",
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        raw_text="产品名称是粉末冶金齿轮，材料和具体应用需要进一步确认。",
        created_by="USER",
    )
    product.name = {
        "value": "粉末冶金齿轮",
        "source_type": "declared",
        "evidence_ids": [str(evidence.id)],
        "confidence": 1,
        "confirmation_status": ConfirmationStatus.CONFIRMED,
    }
    product.save(update_fields=["name", "updated_at"])
    return organization, product, evidence


def _request(evidence_id: str) -> ModelRequest:
    payload = {
        "product_id": "product-id",
        "facts": [
            {
                "key": "name",
                "value": "粉末冶金齿轮",
                "unit": None,
                "source_type": "declared",
                "confirmation_status": "confirmed",
                "evidence_refs": [evidence_id],
            }
        ],
        "evidence": [
            {
                "evidence_id": evidence_id,
                "evidence_type": "USER_DECLARATION",
                "raw_text": "产品名称是粉末冶金齿轮。",
            }
        ],
        "allowed_evidence_ids": [evidence_id],
    }
    return ModelRequest(
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT,
        quality_mode=QualityMode.FAST,
        payload={**payload, "text": json.dumps(payload, ensure_ascii=False)},
        prompt_version="promotion_profile_draft/v1",
        organization_id="organization-id",
        trace_id="trace-id",
        response_schema=load_response_schema("promotion-profile-draft"),
        metadata={"product_id": "product-id"},
    )


def _owner_client(organization: Organization) -> tuple[APIClient, dict[str, str]]:
    owner = User.objects.create_user(username=f"promotion-job-owner-{organization.id}")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    client = APIClient()
    client.force_authenticate(owner)
    return client, {"HTTP_X_ORGANIZATION_ID": str(organization.id)}


@pytest.mark.asyncio
async def test_mock_draft_is_schema_valid_and_never_confirms_or_publishes():
    request = _request("evidence-1")
    route = ResolvedModelRoute(
        provider="mock",
        model="mock-promotion-profile",
        region="cn-beijing",
    )

    response = await MockProvider().invoke(route, request)

    assert Draft202012Validator(request.response_schema).is_valid(response.parsed)
    assert response.parsed["capacity"] == {"status": "UNKNOWN", "evidence_refs": []}
    assert response.parsed["certification"] == {
        "status": "NO_CLAIM",
        "evidence_refs": [],
    }
    assert {item["status"] for item in response.parsed["claim_candidates"]} == {"DRAFT"}
    assert {
        item["epistemic_status"]
        for key in ("applications", "technical_constraints", "claim_candidates", "cta_candidates")
        for item in response.parsed[key]
    } == {"HYPOTHESIS"}
    assert load_prompt("promotion_profile_draft/v1").startswith(
        "# Showra promotion profile draft v1"
    )


@pytest.mark.asyncio
async def test_schema_rejects_confirmation_capacity_and_certification_claims():
    schema = load_response_schema("promotion-profile-draft")
    request = _request("evidence-1")
    # Keep this fixture derived from the provider contract to detect accidental
    # weakening of the three fail-closed invariants independently.
    parsed = (
        await MockProvider().invoke(
            ResolvedModelRoute(
                provider="mock",
                model="mock-promotion-profile",
                region="cn-beijing",
            ),
            request,
        )
    ).parsed
    validator = Draft202012Validator(schema)

    confirmed = copy.deepcopy(parsed)
    confirmed["claim_candidates"][0]["status"] = "CONFIRMED"
    assert not validator.is_valid(confirmed)

    known_capacity = copy.deepcopy(parsed)
    known_capacity["capacity"] = {"status": "AVAILABLE", "evidence_refs": ["evidence-1"]}
    assert not validator.is_valid(known_capacity)

    certification_claim = copy.deepcopy(parsed)
    certification_claim["claim_candidates"][0]["claim_type"] = "CERTIFICATION"
    assert not validator.is_valid(certification_claim)


@pytest.mark.asyncio
async def test_profile_document_maps_only_growth_safe_cta_capabilities():
    parsed = (
        await MockProvider().invoke(
            ResolvedModelRoute(
                provider="mock",
                model="mock-promotion-profile",
                region="cn-beijing",
            ),
            _request("evidence-1"),
        )
    ).parsed
    template = parsed["cta_candidates"][0]
    parsed["cta_candidates"] = [
        {**template, "cta_key": "technical", "cta_type": "TECHNICAL_CONFIRMATION"},
        {**template, "cta_key": "sample", "cta_type": "SAMPLE_REQUEST"},
        {**template, "cta_key": "inquiry", "cta_type": "INQUIRY"},
        {**template, "cta_key": "contact", "cta_type": "CONTACT"},
    ]

    document = _draft_document(parsed)

    assert document["cta_capabilities"] == [
        "TECHNICAL_CONFIRMATION",
        "SAMPLE_REQUEST",
        "INQUIRY_SUBMISSION",
    ]


@pytest.mark.asyncio
async def test_dashscope_routes_promotion_draft_through_structured_json_validation():
    request = _request("evidence-1")
    mock_response = await MockProvider().invoke(
        ResolvedModelRoute(
            provider="mock",
            model="mock-promotion-profile",
            region="cn-beijing",
        ),
        request,
    )
    captured = {}

    def handler(http_request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(http_request.content))
        return httpx.Response(
            200,
            json={
                "model": "qwen3.7-flash",
                "choices": [
                    {"message": {"content": json.dumps(mock_response.parsed, ensure_ascii=False)}}
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 20},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(
            ResolvedModelRoute(
                provider="dashscope",
                model="qwen3.7-flash",
                region="cn-beijing",
                settings={"max_tokens": 4096},
            ),
            request,
        )

    assert response.schema_valid is True
    assert response.parsed == mock_response.parsed
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["temperature"] == 0
    assert "allowed_evidence_ids" in captured["messages"][1]["content"][0]["text"]


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_task_records_model_run_and_passes_review_only_document_to_domain_service(monkeypatch):
    organization, product, evidence = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:draft:1",
        input_payload={"product_id": str(product.id)},
    )
    captured = {}

    def fake_create_profile_draft(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(id="00000000-0000-0000-0000-000000000123", status="AI_DRAFT")

    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks._create_profile_draft",
        fake_create_profile_draft,
    )

    assert process_promotion_profile_draft(str(job.id)) == str(job.id)

    job.refresh_from_db()
    model_run = ModelRun.objects.get(job=job)
    assert job.status == GenerationJobStatus.SUCCEEDED
    assert job.output_payload["product_id"] == str(product.id)
    assert job.output_payload["promotion_profile_id"] == ("00000000-0000-0000-0000-000000000123")
    assert job.output_payload["promotion_profile_status"] == "AI_DRAFT"
    assert job.output_payload["review_required"] is True
    assert job.output_payload["published"] is False
    assert job.output_payload["confirmation_questions"]
    assert model_run.logical_task == LogicalTask.PROMOTION_PROFILE_DRAFT.value
    assert model_run.request_metadata["output_is_review_only"] is True
    assert model_run.request_metadata["evidence_ids"] == [str(evidence.id)]
    assert model_run.request_metadata["source_snapshot_id"]
    assert model_run.request_metadata["source_truth_hash"]
    assert captured["organization"] == organization
    assert captured["product_id"] == product.id
    assert captured["actor"] is None
    assert captured["generation_job_id"] == job.id
    assert captured["model_run_id"] == model_run.id
    assert captured["prompt_version"] == "promotion_profile_draft/v1"
    assert captured["idempotency_key"] == job.idempotency_key
    assert (
        str(captured["expected_source_snapshot_id"])
        == model_run.request_metadata["source_snapshot_id"]
    )
    assert captured["expected_source_truth_hash"] == model_run.request_metadata["source_truth_hash"]
    assert "claim_candidates" not in captured["draft_document"]
    assert set(captured["draft_document"]) == {
        "applications",
        "technical_constraints",
        "capacity_snapshot",
        "certification_snapshot",
        "cta_capabilities",
    }
    assert captured["draft_document"]["applications"][0] == {
        "key": "application-validation",
        "value": "粉末冶金齿轮可能适用于与其已记录特征相符的工业场景。",
        "unit": None,
        "epistemic_type": "HYPOTHESIS",
        "evidence_ids": [str(evidence.id)],
    }
    assert captured["draft_document"]["capacity_snapshot"] == {"status": "UNKNOWN"}
    assert captured["draft_document"]["certification_snapshot"] == {
        "scope_known": True,
        "claim_policy": "NO_CLAIM",
        "external_claim_allowed": False,
    }
    assert captured["draft_document"]["cta_capabilities"] == ["TECHNICAL_CONFIRMATION"]
    assert captured["claims"][0]["evidence_refs"] == [str(evidence.id)]
    assert set(captured["claims"][0]) == {
        "claim_key",
        "claim_type",
        "language",
        "draft_text",
        "evidence_refs",
    }


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_task_persists_ai_draft_through_real_domain_service():
    organization, product, evidence = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:real-domain",
        input_payload={"product_id": str(product.id)},
    )

    process_promotion_profile_draft(str(job.id))

    job.refresh_from_db()
    assert job.status == GenerationJobStatus.SUCCEEDED, job.last_error_code
    profile = ProductPromotionProfile.objects.get(id=job.output_payload["promotion_profile_id"])
    assert profile.status == ProductPromotionProfileStatus.AI_DRAFT
    assert profile.generation_job_id == job.id
    assert profile.model_run.job_id == job.id
    assert profile.created_by_id is None
    assert profile.confirmed_document is None
    assert profile.published_catalog_snapshot_id is None
    assert profile.draft_document["capacity_snapshot"] == {"status": "UNKNOWN"}
    assert profile.draft_document["applications"][0]["epistemic_type"] == "HYPOTHESIS"
    claim = profile.outbound_claims.get()
    assert claim.status == OutboundClaimStatus.AI_DRAFT
    assert claim.evidence_refs[0]["evidence_id"] == str(evidence.id)
    assert claim.confirmed_text == ""


@pytest.mark.django_db
def test_task_fails_closed_when_model_cites_evidence_outside_product(monkeypatch):
    organization, product, _ = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:outside-evidence",
        input_payload={"product_id": str(product.id)},
    )

    class HallucinatingGateway:
        async def invoke(self, request):
            response = await MockProvider().invoke(
                ResolvedModelRoute(
                    provider="mock",
                    model="mock-promotion-profile",
                    region="cn-beijing",
                ),
                request,
            )
            response.parsed["applications"][0]["evidence_refs"] = ["other-product-evidence"]
            return response

    domain_service_called = False

    def fail_if_called(**kwargs):
        nonlocal domain_service_called
        domain_service_called = True

    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks.build_model_gateway",
        lambda: HallucinatingGateway(),
    )
    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks._create_profile_draft",
        fail_if_called,
    )

    process_promotion_profile_draft(str(job.id))

    job.refresh_from_db()
    assert job.status == GenerationJobStatus.FAILED_FINAL
    assert job.last_error_code == "promotion_profile_draft_invalid"
    assert domain_service_called is False
    assert ModelRun.objects.filter(job=job).count() == 1


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_task_rejects_evidence_changed_after_model_read_before_profile_create(monkeypatch):
    organization, product, evidence = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:evidence-toctou",
        input_payload={"product_id": str(product.id)},
    )
    from domains.products import promotion_profile_tasks

    validate = promotion_profile_tasks._validated_draft

    def mutate_after_model_read(*args, **kwargs):
        parsed = validate(*args, **kwargs)
        Evidence.objects.filter(id=evidence.id).update(
            raw_text="模型读取完成后证据被修改，旧输出不得重新绑定。"
        )
        return parsed

    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks._validated_draft",
        mutate_after_model_read,
    )

    process_promotion_profile_draft(str(job.id))

    job.refresh_from_db()
    model_run = ModelRun.objects.get(job=job)
    assert job.status == GenerationJobStatus.FAILED_FINAL
    assert ProductPromotionProfile.objects.filter(product=product).count() == 0
    assert model_run.request_metadata["source_snapshot_id"]
    assert model_run.request_metadata["source_snapshot_content_hash"]
    assert model_run.request_metadata["source_truth_hash"]
    assert len(model_run.request_metadata["evidence_refs"]) == 1
    evidence_ref = model_run.request_metadata["evidence_refs"][0]
    assert evidence_ref["evidence_id"] == str(evidence.id)
    assert evidence_ref["content_hash"].startswith("sha256:")


@pytest.mark.django_db(transaction=True)
def test_retry_api_routes_promotion_draft_to_its_worker_once_and_never_product_generation():
    organization, product, _ = _product_with_evidence()
    client, headers = _owner_client(organization)
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:retry-route",
        status=GenerationJobStatus.FAILED_RETRYABLE,
        attempt=1,
        input_payload={
            "product_id": str(product.id),
            "review_required": True,
            "auto_confirm": False,
            "auto_publish": False,
        },
    )

    with (
        patch(
            "domains.products.promotion_profile_tasks.process_promotion_profile_draft.delay"
        ) as promotion_delay,
        patch("domains.products.tasks.process_product_generation.delay") as product_delay,
    ):
        first = client.post(
            reverse("job-action", args=[job.id, "retry"]),
            {},
            format="json",
            **headers,
        )
        repeated = client.post(
            reverse("job-action", args=[job.id, "retry"]),
            {},
            format="json",
            **headers,
        )

    assert first.status_code == 200, first.data
    assert repeated.status_code == 200, repeated.data
    promotion_delay.assert_called_once_with(str(job.id))
    product_delay.assert_not_called()
    job.refresh_from_db()
    assert job.status == GenerationJobStatus.QUEUED
    assert job.input_payload["auto_confirm"] is False
    assert job.input_payload["auto_publish"] is False
    assert ProductPromotionProfile.objects.filter(product=product).count() == 0
    assert (
        AuditLog.objects.filter(
            organization=organization,
            entity_id=job.id,
            action="job.retry",
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_retry_api_restores_retryable_state_when_broker_enqueue_fails():
    organization, product, _ = _product_with_evidence()
    client, headers = _owner_client(organization)
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:dispatch-failure",
        status=GenerationJobStatus.FAILED_RETRYABLE,
        attempt=1,
        input_payload={"product_id": str(product.id)},
    )

    with patch(
        "domains.products.promotion_profile_tasks.process_promotion_profile_draft.delay",
        side_effect=RuntimeError("broker unavailable"),
    ):
        response = client.post(
            reverse("job-action", args=[job.id, "retry"]),
            {},
            format="json",
            **headers,
        )

    assert response.status_code == 200, response.data
    job.refresh_from_db()
    assert job.status == GenerationJobStatus.FAILED_RETRYABLE
    assert job.last_error_code == "RuntimeError"
    assert job.failure_type == "task_dispatch_failed"
    assert job.retryable is True
    assert response.data["status"] == GenerationJobStatus.FAILED_RETRYABLE


@pytest.mark.django_db(transaction=True)
def test_retry_api_fails_closed_for_unregistered_task_instead_of_using_product_worker():
    organization, product, _ = _product_with_evidence()
    client, headers = _owner_client(organization)
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task="unregistered_generation_task",
        idempotency_key=f"promotion-profile:{product.id}:unknown-retry-route",
        status=GenerationJobStatus.FAILED_RETRYABLE,
        input_payload={"product_id": str(product.id)},
    )

    with patch("domains.products.tasks.process_product_generation.delay") as product_delay:
        response = client.post(
            reverse("job-action", args=[job.id, "retry"]),
            {},
            format="json",
            **headers,
        )

    assert response.status_code == 400
    product_delay.assert_not_called()
    job.refresh_from_db()
    assert job.status == GenerationJobStatus.FAILED_RETRYABLE


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_task_preserves_cancellation_that_wins_during_provider_work(monkeypatch):
    organization, product, _ = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:cancel-in-flight",
        input_payload={"product_id": str(product.id)},
    )
    from domains.products import promotion_profile_tasks

    validate = promotion_profile_tasks._validated_draft

    def cancel_then_validate(*args, **kwargs):
        GenerationJob.objects.filter(id=job.id).update(status=GenerationJobStatus.CANCELED)
        return validate(*args, **kwargs)

    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks._validated_draft",
        cancel_then_validate,
    )

    process_promotion_profile_draft(str(job.id))

    job.refresh_from_db()
    assert job.status == GenerationJobStatus.CANCELED
    assert job.output_payload is None
    assert ModelRun.objects.filter(job=job).count() == 1
    assert ProductPromotionProfile.objects.filter(product=product).count() == 0


@pytest.mark.django_db
@override_settings(SHOWRA_MODEL_PROVIDER="mock")
def test_task_rejects_catalog_truth_drift_after_model_input_was_frozen(monkeypatch):
    organization, product, _ = _product_with_evidence()
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:truth-drift",
        input_payload={"product_id": str(product.id)},
    )
    from domains.products import promotion_profile_tasks

    validate = promotion_profile_tasks._validated_draft

    def mutate_then_validate(*args, **kwargs):
        Product.objects.filter(id=product.id).update(
            description={
                "value": "模型读取完成后被修改的事实",
                "source_type": "declared",
                "evidence_ids": [],
                "confidence": 1,
                "confirmation_status": "confirmed",
            }
        )
        return validate(*args, **kwargs)

    monkeypatch.setattr(
        "domains.products.promotion_profile_tasks._validated_draft",
        mutate_then_validate,
    )

    process_promotion_profile_draft(str(job.id))

    job.refresh_from_db()
    assert job.status == GenerationJobStatus.FAILED_FINAL
    assert job.last_error_code == "PromotionProfileConflict"
    assert ModelRun.objects.filter(job=job).count() == 1
    assert ProductPromotionProfile.objects.filter(product=product).count() == 0


@pytest.mark.django_db
def test_cancel_api_is_idempotent_for_already_canceled_promotion_job():
    organization, product, _ = _product_with_evidence()
    client, headers = _owner_client(organization)
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=f"promotion-profile:{product.id}:cancel-api",
        input_payload={"product_id": str(product.id)},
    )

    first = client.post(
        reverse("job-action", args=[job.id, "cancel"]),
        {},
        format="json",
        **headers,
    )
    repeated = client.post(
        reverse("job-action", args=[job.id, "cancel"]),
        {},
        format="json",
        **headers,
    )

    assert first.status_code == 200, first.data
    assert repeated.status_code == 200, repeated.data
    job.refresh_from_db()
    assert job.status == GenerationJobStatus.CANCELED
    assert (
        AuditLog.objects.filter(
            organization=organization,
            entity_id=job.id,
            action="job.cancel",
        ).count()
        == 1
    )
