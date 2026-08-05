from unittest.mock import patch

import pytest

from domains.accounts.models import Organization
from domains.ai.models import GenerationJob, ModelRun
from domains.ai.types import LogicalTask, ModelResponse, Usage
from domains.products.models import Product
from domains.products.tasks import ScenePlanValidationError, _plan_scene


def _scene_plan(**overrides):
    plan = {
        "concept_title": "Precision component inspection",
        "environment": "A clean industrial inspection bench with neutral workshop depth.",
        "visual_story": "The isolated component is presented for a careful visual review.",
        "camera": "A restrained three-quarter product view.",
        "composition": "The single product remains centered, complete, and unobstructed.",
        "lighting": "Soft directional light reveals form without changing the product surface.",
        "palette": ["steel gray", "white", "charcoal"],
        "props": ["plain inspection mat", "unmarked caliper"],
        "must_show": ["complete product silhouette", "visible functional surfaces"],
        "avoid": ["unsupported markings", "duplicate products", "invented accessories"],
        "render_prompt": (
            "Create a restrained industrial inspection scene on a clean neutral bench. Keep the "
            "single supplied product centered, complete, and unobstructed. Use a three-quarter "
            "camera view, soft directional light, shallow background depth, and only an unmarked "
            "caliper plus a plain inspection mat as secondary props. Preserve every visible shape, "
            "surface, color, and marking exactly; add no specifications, logos, duplicate "
            "products, connections, or compatibility claims."
        ),
    }
    plan.update(overrides)
    return plan


class _Gateway:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def invoke(self, request):
        self.requests.append(request)
        return self.responses.pop(0)


def _response(parsed, *, schema_valid):
    return ModelResponse(
        raw={"parsed": parsed},
        parsed=parsed,
        schema_valid=schema_valid,
        usage=Usage(input_tokens=10, output_tokens=20, image_count=1),
        latency_ms=10,
        provider="mock",
        model_id="scene-planner",
        region="cn-beijing",
    )


@pytest.mark.django_db
def test_scene_plan_repairs_overlong_text_before_generation():
    organization = Organization.objects.create(name="Scene Factory", slug="scene-factory")
    product = Product.objects.create(organization=organization, capture_profile="FAST")
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.SCENE_GENERATION.value,
        idempotency_key="scene-repair",
        input_payload={"product_id": str(product.id)},
    )
    overlong = _scene_plan(
        visual_story="word " * 100,
        composition="detail " * 80,
    )
    gateway = _Gateway([_response(overlong, schema_valid=False)])

    with (
        patch("domains.products.tasks.build_model_gateway", return_value=gateway),
        patch(
            "domains.products.tasks._image_inputs",
            return_value=[{"id": "asset-1", "data_url": "data:image/png;base64,aW1hZ2U="}],
        ),
    ):
        result = _plan_scene(job, product)

    assert len(gateway.requests) == 1
    assert len(result["visual_story"]) <= 400
    assert len(result["composition"]) <= 400
    run = ModelRun.objects.get(job=job)
    assert run.schema_valid is False
    assert run.request_metadata["repaired_schema_valid"] is True
    assert {item["path"] for item in run.request_metadata["scene_plan_repairs"]} == {
        "visual_story",
        "composition",
    }


@pytest.mark.django_db
def test_scene_plan_replans_once_and_returns_field_diagnostics():
    organization = Organization.objects.create(name="Retry Factory", slug="retry-factory")
    product = Product.objects.create(organization=organization, capture_profile="FAST")
    job = GenerationJob.objects.create(
        organization=organization,
        logical_task=LogicalTask.SCENE_GENERATION.value,
        idempotency_key="scene-invalid",
        input_payload={"product_id": str(product.id)},
    )
    invalid = _scene_plan()
    invalid.pop("render_prompt")
    gateway = _Gateway(
        [
            _response(invalid, schema_valid=False),
            _response(invalid, schema_valid=False),
        ]
    )

    with (
        patch("domains.products.tasks.build_model_gateway", return_value=gateway),
        patch(
            "domains.products.tasks._image_inputs",
            return_value=[{"id": "asset-1", "data_url": "data:image/png;base64,aW1hZ2U="}],
        ),
        pytest.raises(ScenePlanValidationError) as captured,
    ):
        _plan_scene(job, product)

    assert len(gateway.requests) == 2
    assert gateway.requests[1].payload["validation_feedback"]
    assert captured.value.code == "scene_plan_schema_invalid"
    assert captured.value.diagnostics[0]["validator"] == "required"
    assert ModelRun.objects.filter(job=job).count() == 2
