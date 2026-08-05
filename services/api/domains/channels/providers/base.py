from typing import Protocol


class ChannelProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "CHANNEL_PROVIDER_ERROR",
        retryable: bool = False,
        status_code: int | None = None,
        field_errors: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.field_errors = field_errors or {}


class ChannelProvider(Protocol):
    key: str

    def health(self, *, config: dict, credentials: dict) -> dict: ...

    def validate(self, *, config: dict, credentials: dict, content: dict) -> dict: ...

    def publish(
        self,
        *,
        config: dict,
        credentials: dict,
        content: dict,
        idempotency_key: str,
    ) -> dict: ...

    def update(
        self,
        *,
        config: dict,
        credentials: dict,
        external_id: str,
        content: dict,
        idempotency_key: str,
    ) -> dict: ...

    def unpublish(
        self,
        *,
        config: dict,
        credentials: dict,
        external_id: str,
        idempotency_key: str,
    ) -> dict: ...

