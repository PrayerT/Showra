from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class InventoryRecord:
    external_sku_id: str
    warehouse_id: str
    location_id: str
    on_hand_quantity: Decimal
    available_quantity: Decimal
    reserved_quantity: Decimal
    source_updated_at: datetime


class InventoryProvider(Protocol):
    """Contract for future WMS/ERP adapters; inventory remains provider-owned."""

    def health_check(self) -> dict: ...

    def list_warehouses(self) -> list[dict]: ...

    def list_locations(self, warehouse_id: str) -> list[dict]: ...

    def get_inventory_changes(
        self, cursor: str | None = None
    ) -> tuple[list[InventoryRecord], str | None]: ...

    def upsert_sku_mapping(self, payload: dict) -> dict: ...

    def export_products(self, payload: list[dict]) -> dict: ...

    def subscribe_inventory_events(self, callback_url: str) -> dict: ...
