import os

import pytest
from django.conf import settings

from domains.ai.providers.dashscope import DashScopeProvider
from domains.ai.registry import ModelRegistry
from domains.ai.resources import load_response_schema
from domains.ai.types import LogicalTask, ModelRequest, QualityMode

LIVE_ENABLED = (
    os.environ.get("SHOWRA_ALLOW_LIVE_TESTS") == "1"
    and os.environ.get("SHOWRA_DASHSCOPE_LIVE_SMOKE") == "1"
)


@pytest.mark.skipif(not LIVE_ENABLED, reason="DashScope live smoke is explicitly disabled")
@pytest.mark.asyncio
async def test_dashscope_live_structured_extraction_once():
    registry = ModelRegistry.from_yaml(settings.SHOWRA_MODEL_ROUTING_PATH)
    route = registry.resolve(LogicalTask.STRUCTURED_EXTRACTION, QualityMode.FAST)
    provider = DashScopeProvider(
        api_key=settings.DASHSCOPE_API_KEY,
        region=settings.DASHSCOPE_REGION,
        workspace_id=settings.DASHSCOPE_WORKSPACE_ID,
    )
    request = ModelRequest(
        logical_task=LogicalTask.STRUCTURED_EXTRACTION,
        quality_mode=QualityMode.FAST,
        payload={
            "text": (
                "This is a synthetic blank image. Return valid JSON and mark unsupported "
                "fields missing."
            ),
            "media": [
                {
                    "id": "synthetic-image-1",
                    "mime_type": "image/png",
                    "data_url": (
                        "data:image/png;base64,"
                        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAJklEQVR4nO3N"
                        "MQ0AAAwDoEqv9KrYsQQMkB6LQCAQCAQCgUAg+BIMLd4AW+JNPdoAAAAASUVORK5CYII="
                    ),
                }
            ],
        },
        prompt_version="product_extract/v1",
        organization_id="live-smoke",
        trace_id="live-smoke-once",
        response_schema=load_response_schema(),
    )

    response = await provider.invoke(route, request)

    assert response.provider == "dashscope"
    assert response.model_id
    assert response.region == "cn-beijing"
    assert response.schema_valid is True
    assert response.parsed is not None
    assert response.usage.image_count == 1
