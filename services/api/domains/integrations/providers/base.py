from typing import Protocol


class InventoryProviderError(RuntimeError):
    def __init__(self, message, *, retryable=False, code="PROVIDER_ERROR"):
        super().__init__(message)
        self.retryable = retryable
        self.code = code


class InventoryProvider(Protocol):
    key: str
    capabilities: frozenset[str]
    unsupported_capabilities: frozenset[str]

    def health(self, *, config, credentials) -> dict: ...

    def list_warehouses(self, *, config, credentials) -> list[dict]: ...

    def list_locations(self, *, config, credentials, warehouse_id: str) -> list[dict]: ...

    def pull_inventory(self, *, config, credentials, cursor) -> dict: ...
