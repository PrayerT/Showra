import httpx
from django.conf import settings

from .gateway import ModelGateway
from .providers.base import ProviderConfigurationError
from .providers.dashscope import DashScopeProvider
from .providers.mock import MockProvider
from .providers.tripo import TripoProvider
from .registry import ModelRegistry


def build_model_gateway(*, client: httpx.AsyncClient | None = None) -> ModelGateway:
    registry = ModelRegistry.from_yaml(settings.SHOWRA_MODEL_ROUTING_PATH)
    provider_name = settings.SHOWRA_MODEL_PROVIDER.strip().lower()
    if provider_name == "mock":
        return ModelGateway(
            registry=registry,
            providers={"mock": MockProvider()},
            provider_override="mock",
        )
    if provider_name == "dashscope":
        provider = DashScopeProvider(
            api_key=settings.DASHSCOPE_API_KEY,
            region=settings.DASHSCOPE_REGION,
            workspace_id=settings.DASHSCOPE_WORKSPACE_ID,
            client=client,
        )
        tripo = TripoProvider(
            api_key=settings.TRIPO_API_KEY,
            region=settings.TRIPO_REGION,
            base_url=settings.TRIPO_API_BASE_URL,
            client=client,
        )
        return ModelGateway(
            registry=registry,
            providers={provider.name: provider, tripo.name: tripo},
        )
    raise ProviderConfigurationError("Configured model provider is not supported")
