import json

import httpx
import pytest
from django.test import override_settings

from domains.ai.factory import build_model_gateway
from domains.ai.providers.base import (
    ProviderConfigurationError,
    ProviderHTTPError,
)
from domains.ai.providers.dashscope import DashScopeProvider
from domains.ai.resources import load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, QualityMode, ResolvedModelRoute


def _request() -> ModelRequest:
    return ModelRequest(
        logical_task=LogicalTask.STRUCTURED_EXTRACTION,
        quality_mode=QualityMode.FAST,
        payload={
            "media": [
                {
                    "id": "image-1",
                    "mime_type": "image/png",
                    "data_url": "data:image/png;base64,iVBORw0KGgo=",
                    "subject_hint": {"type": "crosshair", "x": 0.5, "y": 0.5},
                }
            ]
        },
        prompt_version="product_extract/v1",
        organization_id="org-id",
        trace_id="trace-id",
        response_schema=load_response_schema(),
    )


def _route() -> ResolvedModelRoute:
    return ResolvedModelRoute(
        provider="dashscope",
        model="qwen3-vl-flash",
        region="cn-beijing",
    )


def _asr_request() -> ModelRequest:
    return ModelRequest(
        logical_task=LogicalTask.FINAL_ASR,
        quality_mode=QualityMode.FAST,
        payload={
            "audio": {
                "id": "audio-1",
                "mime_type": "audio/wav",
                "data_url": "data:audio/wav;base64,UklGRg==",
            },
            "language": "zh-CN",
        },
        prompt_version="final_asr/v1",
        organization_id="org-id",
        trace_id="trace-id",
    )


def _asr_route() -> ResolvedModelRoute:
    return ResolvedModelRoute(
        provider="dashscope",
        model="qwen3-asr-flash",
        region="cn-beijing",
    )


def _quality_asr_route() -> ResolvedModelRoute:
    return ResolvedModelRoute(
        provider="dashscope",
        model="fun-asr-flash-2026-06-15",
        region="cn-beijing",
    )


def _valid_output() -> dict:
    return {
        "product_identity": {
            "name": {
                "key": "name",
                "value": "Sample Bottle",
                "source_type": "observed",
                "evidence_refs": ["image-1"],
                "confidence": 0.9,
            },
            "model_number": None,
        },
        "attributes": [
            {
                "key": "color",
                "display_name": "Color",
                "value": "Blue",
                "source_type": "observed",
                "evidence_refs": ["image-1"],
                "confidence": 0.8,
            }
        ],
        "conflicts": [],
        "missing_critical_fields": ["model_number"],
        "inferred_marketing_fields": [],
    }


def _valid_scene_plan() -> dict:
    return {
        "concept_title": "Focused gaming workstation",
        "environment": "A refined competitive gaming desk with visible working context",
        "visual_story": "The mouse is staged as the primary precision tool before a match",
        "camera": "Low three-quarter view at desk height with a natural 50mm lens feel",
        "composition": "Mouse fills 62 percent of the frame with layered desk and monitor depth",
        "lighting": "Soft monitor-side key, neutral fill, and a restrained cyan practical accent",
        "palette": ["graphite", "dark walnut", "restrained cyan"],
        "props": ["edge of a mechanical keyboard", "softly defocused monitor interface"],
        "must_show": ["mouse silhouette", "primary controls", "illuminated brand mark"],
        "avoid": ["empty studio", "second mouse", "busy RGB lighting"],
        "render_prompt": (
            "Build a refined competitive gaming workstation around the supplied mouse. Place it "
            "on a premium graphite desk mat beside the cropped edge of a mechanical keyboard, "
            "with a softly defocused monitor interface creating believable background depth. "
            "Use a low three-quarter desk-height camera, soft monitor-side key light, neutral "
            "fill, and a restrained cyan practical accent. Keep the mouse fully unobstructed, "
            "dominant, identity-accurate, and ready for professional catalog use."
        ),
    }


@pytest.mark.asyncio
async def test_dashscope_provider_maps_multimodal_json_response_without_retrying():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content)
        assert request.url.host == "dashscope.aliyuncs.com"
        assert request.headers["authorization"] == "Bearer test-key"
        assert body["model"] == "qwen3-vl-flash"
        assert body["response_format"] == {"type": "json_object"}
        assert body["enable_thinking"] is False
        assert body["messages"][1]["content"][1]["type"] == "image_url"
        assert "capture crosshair" in body["messages"][1]["content"][2]["text"]
        return httpx.Response(
            200,
            json={
                "model": "qwen3-vl-flash",
                "choices": [{"message": {"content": json.dumps(_valid_output())}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
            },
            headers={"x-request-id": "request-1"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(_route(), _request())

    assert len(calls) == 1
    assert response.parsed == _valid_output()
    assert response.schema_valid is True
    assert response.usage.input_tokens == 120
    assert response.usage.output_tokens == 40
    assert response.usage.image_count == 1


@pytest.mark.asyncio
async def test_dashscope_provider_transcribes_audio_with_final_asr_endpoint():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/api/v1/services/aigc/multimodal-generation/generation"
        assert request.headers["x-dashscope-sse"] == "disable"
        assert body == {
            "model": "qwen3-asr-flash",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"audio": "data:audio/wav;base64,UklGRg=="}],
                    }
                ]
            },
            "parameters": {
                "asr_options": {
                    "language": "zh",
                    "enable_itn": True,
                }
            },
        }
        return httpx.Response(
            200,
            json={
                "model": "qwen3-asr-flash",
                "output": {
                    "choices": [
                        {"message": {"content": [{"text": "黑色，型号 M-1，材质是铝合金。"}]}}
                    ]
                },
                "usage": {"seconds": 3.25},
            },
            headers={"x-request-id": "asr-request-1"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(_asr_route(), _asr_request())

    assert response.parsed == {
        "text": "黑色，型号 M-1，材质是铝合金。",
        "language": "zh-CN",
    }
    assert response.schema_valid is True
    assert response.usage.audio_duration_seconds == 3.25


@pytest.mark.asyncio
async def test_dashscope_provider_uses_fun_asr_protocol_for_quality_route():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.headers["x-dashscope-sse"] == "disable"
        assert body == {
            "model": "fun-asr-flash-2026-06-15",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {"data": "data:audio/wav;base64,UklGRg=="},
                            }
                        ],
                    }
                ]
            },
            "parameters": {
                "format": "wav",
                "language_hints": ["zh"],
                "sample_rate": "16000",
            },
        }
        return httpx.Response(
            200,
            json={
                "output": {
                    "sentence": {"text": "黑色鼠标，售价50元。", "sentence_end": True},
                    "text": "黑色鼠标，售价50元。",
                },
                "usage": {"duration": 2},
                "request_id": "fun-asr-request-1",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(_quality_asr_route(), _asr_request())

    assert response.parsed == {
        "text": "黑色鼠标，售价50元。",
        "language": "zh-CN",
    }
    assert response.usage.audio_duration_seconds == 2


@pytest.mark.asyncio
async def test_white_background_edit_uses_a_square_catalog_canvas():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "qwen-image-edit-plus"
        assert body["parameters"] == {
            "n": 1,
            "watermark": False,
            "size": "1600*1600",
            "prompt_extend": False,
            "negative_prompt": (
                "tiny product, excessive whitespace, cropped product, cut-off shadow, "
                "distortion, changed logo, duplicated product"
            ),
        }
        assert "about 80%" in body["input"]["messages"][0]["content"][-1]["text"]
        return httpx.Response(
            200,
            json={
                "output": {
                    "choices": [
                        {
                            "message": {
                                "content": [
                                    {
                                        "image": "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/white.png"
                                    }
                                ]
                            }
                        }
                    ]
                },
                "usage": {"height": 1600, "image_count": 1, "width": 1600},
            },
        )

    request = ModelRequest(
        logical_task=LogicalTask.WHITE_BACKGROUND_EDIT,
        quality_mode=QualityMode.FAST,
        payload={
            "media": [{"data_url": "data:image/png;base64,iVBORw0KGgo="}],
            "prompt": "Keep the full product and shadow at about 80% of the square canvas.",
        },
        prompt_version="white_background/v2",
        organization_id="org-id",
        trace_id="trace-id",
    )
    route = ResolvedModelRoute(
        provider="dashscope",
        model="qwen-image-edit-plus",
        region="cn-beijing",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        ).invoke(route, request)

    assert response.parsed == {
        "image_urls": ["https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/white.png"]
    }


@pytest.mark.asyncio
async def test_scene_generation_uses_a_landscape_catalog_canvas():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "wan2.7-image"
        assert body["parameters"] == {
            "n": 1,
            "watermark": False,
            "size": "2048*1536",
        }
        assert (
            "three-quarter hero perspective" in body["input"]["messages"][0]["content"][-1]["text"]
        )
        return httpx.Response(
            200,
            json={
                "output": {
                    "choices": [
                        {
                            "message": {
                                "content": [
                                    {
                                        "image": "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/result.png"
                                    }
                                ]
                            }
                        }
                    ]
                },
                "usage": {"input_tokens": 4000, "output_tokens": 2},
            },
        )

    request = ModelRequest(
        logical_task=LogicalTask.SCENE_GENERATION,
        quality_mode=QualityMode.FAST,
        payload={
            "media": [{"data_url": "data:image/png;base64,iVBORw0KGgo="}],
            "prompt": "Use a deliberate three-quarter hero perspective.",
        },
        prompt_version="scene_generation/v4",
        organization_id="org-id",
        trace_id="trace-id",
    )
    route = ResolvedModelRoute(
        provider="dashscope",
        model="wan2.7-image",
        region="cn-beijing",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(route, request)

    assert response.parsed == {
        "image_urls": ["https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/result.png"]
    }
    assert response.usage.generated_image_count == 1


@pytest.mark.asyncio
async def test_scene_planner_uses_product_facts_and_reference_image():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["model"] == "qwen3-vl-flash"
        assert body["response_format"] == {"type": "json_object"}
        assert body["enable_thinking"] is False
        content = body["messages"][1]["content"]
        assert "Gaming Mouse" in content[0]["text"]
        assert content[1]["type"] == "image_url"
        assert "visual_story" in content[-2]["text"]
        assert "comfortably below" in content[-2]["text"]
        assert "scene-plan JSON" in content[-1]["text"]
        assert '"render_prompt"' in content[-1]["text"]
        return httpx.Response(
            200,
            json={
                "model": "qwen3-vl-flash",
                "choices": [{"message": {"content": json.dumps(_valid_scene_plan())}}],
                "usage": {"prompt_tokens": 800, "completion_tokens": 300},
            },
        )

    request = ModelRequest(
        logical_task=LogicalTask.SCENE_PLANNING,
        quality_mode=QualityMode.FAST,
        payload={
            "product": {"name": "Gaming Mouse", "model_number": "M-1"},
            "media": [{"data_url": "data:image/png;base64,iVBORw0KGgo="}],
            "validation_feedback": [
                {
                    "path": "visual_story",
                    "validator": "maxLength",
                    "expected": 400,
                    "actual_length": 420,
                }
            ],
        },
        prompt_version="scene_planning/v1",
        organization_id="org-id",
        trace_id="trace-id",
        response_schema=load_response_schema("scene-plan"),
    )
    route = ResolvedModelRoute(
        provider="dashscope",
        model="qwen3-vl-flash",
        region="cn-beijing",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(route, request)

    assert response.parsed == _valid_scene_plan()
    assert response.schema_valid is True
    assert response.usage.image_count == 1


@pytest.mark.asyncio
async def test_scene_planner_ignores_schema_metadata_returned_by_model():
    plan_with_metadata = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://schemas.showra.local/scene-plan/v1.json",
        "title": "Showra Product-Specific Scene Plan",
        **_valid_scene_plan(),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen3-vl-flash",
                "choices": [{"message": {"content": json.dumps(plan_with_metadata)}}],
                "usage": {},
            },
        )

    request = ModelRequest(
        logical_task=LogicalTask.SCENE_PLANNING,
        quality_mode=QualityMode.FAST,
        payload={
            "product": {"name": "Gaming Mouse"},
            "media": [{"data_url": "data:image/png;base64,iVBORw0KGgo="}],
        },
        prompt_version="scene_planning/v1",
        organization_id="org-id",
        trace_id="trace-id",
        response_schema=load_response_schema("scene-plan"),
    )
    route = ResolvedModelRoute(
        provider="dashscope",
        model="qwen3-vl-flash",
        region="cn-beijing",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        ).invoke(route, request)

    assert response.parsed == _valid_scene_plan()
    assert response.schema_valid is True


@pytest.mark.asyncio
async def test_dashscope_provider_returns_invalid_schema_without_second_call():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"unexpected": True})}}],
                "usage": {},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        response = await provider.invoke(_route(), _request())

    assert calls == 1
    assert response.schema_valid is False
    assert response.parsed == {"unexpected": True}


@pytest.mark.asyncio
async def test_dashscope_provider_classifies_rate_limit_without_retrying():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={"message": "limited"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = DashScopeProvider(
            api_key="test-key",
            region="cn-beijing",
            client=client,
        )
        with pytest.raises(ProviderHTTPError) as captured:
            await provider.invoke(_route(), _request())

    assert calls == 1
    assert captured.value.retryable is True
    assert captured.value.status_code == 429
    assert "limited" not in str(captured.value)


def test_dashscope_provider_requires_key_before_any_request():
    with pytest.raises(ProviderConfigurationError):
        DashScopeProvider(api_key="", region="cn-beijing")


@override_settings(SHOWRA_MODEL_PROVIDER="mock", DASHSCOPE_API_KEY="real-key-must-not-be-used")
def test_factory_keeps_mock_isolated_when_a_key_exists():
    gateway = build_model_gateway()

    assert set(gateway.providers) == {"mock"}
    assert gateway.provider_override == "mock"


@override_settings(SHOWRA_MODEL_PROVIDER="unsupported")
def test_factory_rejects_unknown_provider():
    with pytest.raises(ProviderConfigurationError):
        build_model_gateway()
