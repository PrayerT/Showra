import pytest

from domains.ai.gateway import ModelGateway
from domains.ai.providers.mock import MockProvider
from domains.ai.registry import ModelRegistry
from domains.ai.types import LogicalTask, ModelRequest, QualityMode


@pytest.mark.asyncio
async def test_gateway_uses_deterministic_mock_without_exposing_provider_details():
    registry = ModelRegistry(
        {"structured_extraction": {"fast": {"provider": "dashscope", "model": "configured-model"}}}
    )
    gateway = ModelGateway(
        registry=registry,
        providers={"mock": MockProvider()},
        provider_override="mock",
    )
    request = ModelRequest(
        logical_task=LogicalTask.STRUCTURED_EXTRACTION,
        quality_mode=QualityMode.FAST,
        payload={"evidence_ids": ["one"]},
        prompt_version="product_extract/v1",
        organization_id="org-id",
        trace_id="trace-id",
    )

    first = await gateway.invoke(request)
    second = await gateway.invoke(request)

    assert first.parsed == second.parsed
    assert first.provider == "mock"
    assert first.schema_valid is True
