from collections.abc import Awaitable, Callable, Mapping

from domains.ai.providers.base import ModelProvider
from domains.ai.registry import ModelRegistry
from domains.ai.types import ModelRequest, ModelResponse

ModelRunRecorder = Callable[[ModelRequest, ModelResponse], Awaitable[None]]


class UnknownModelProvider(LookupError):
    pass


async def _no_op_recorder(request: ModelRequest, response: ModelResponse) -> None:
    return None


class ModelGateway:
    """The only business-facing entry point for model calls."""

    def __init__(
        self,
        registry: ModelRegistry,
        providers: Mapping[str, ModelProvider],
        recorder: ModelRunRecorder = _no_op_recorder,
        provider_override: str | None = None,
    ) -> None:
        self.registry = registry
        self.providers = providers
        self.recorder = recorder
        self.provider_override = provider_override

    async def invoke(self, request: ModelRequest) -> ModelResponse:
        route = self.registry.resolve(request.logical_task, request.quality_mode)
        provider_name = self.provider_override or route.provider
        try:
            provider = self.providers[provider_name]
        except KeyError as error:
            raise UnknownModelProvider(f"Provider {provider_name!r} is not registered") from error

        response = await provider.invoke(route, request)
        await self.recorder(request, response)
        return response
