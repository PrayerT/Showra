from typing import Protocol

from domains.ai.types import ModelRequest, ModelResponse, ResolvedModelRoute


class ModelProviderError(RuntimeError):
    code = "model_provider_error"

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.request_id = request_id


class ProviderConfigurationError(ModelProviderError):
    code = "provider_configuration_error"


class ProviderInputError(ModelProviderError):
    code = "provider_input_error"


class ProviderTransportError(ModelProviderError):
    code = "provider_transport_error"


class ProviderHTTPError(ModelProviderError):
    code = "provider_http_error"


class ProviderResponseError(ModelProviderError):
    code = "provider_response_error"


class ModelProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def invoke(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse: ...
