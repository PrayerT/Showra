from django.utils import timezone

from .base import InventoryProviderError


class FixtureWmsProvider:
    """Concrete deterministic WMS adapter for integration tests and staging fixtures."""

    key = "fixture_wms"
    sandbox_token = "showra-sandbox-token"
    capabilities = frozenset({"health", "warehouses.locations", "inventory.pull.incremental"})
    unsupported_capabilities = frozenset(
        {"sku.mapping.push", "inventory.export", "inventory.subscribe"}
    )

    def _authorize(self, config, credentials):
        if config.get("force_failure"):
            raise InventoryProviderError(
                "Fixture WMS is unavailable",
                retryable=True,
                code="FIXTURE_UNAVAILABLE",
            )
        if config.get("require_token") and credentials.get("token") != self.sandbox_token:
            raise InventoryProviderError("Invalid WMS credentials", code="AUTH_FAILED")

    def _inventory(self, config):
        explicit = config.get("fixture_inventory")
        if isinstance(explicit, list) and explicit:
            return [dict(item) for item in explicit]
        records = []
        generated_at = timezone.now().isoformat()
        for index in range(1, 101):
            warehouse_number = ((index - 1) // 25) + 1
            # FIX-001 is the mapped SKU used by the owner demo. Keep its
            # documented baseline at 100, while the rest of the fixture still
            # varies predictably for reconciliation checks.
            available = 101 - index
            records.append(
                {
                    "cursor": index,
                    "external_sku_id": f"FIX-{index:03d}",
                    "warehouse_id": f"WH-{warehouse_number}",
                    "warehouse_name": f"Sandbox Warehouse {warehouse_number}",
                    "location_id": f"BIN-{index:03d}",
                    "location_name": f"Bin {index:03d}",
                    "on_hand_quantity": "100",
                    "available_quantity": str(available),
                    "reserved_quantity": str(100 - available),
                    "source_updated_at": generated_at,
                }
            )
        return records

    def health(self, *, config, credentials):
        self._authorize(config, credentials)
        return {
            "healthy": True,
            "provider": self.key,
            "inventory_count": len(self._inventory(config)),
            "warehouses": len(self.list_warehouses(config=config, credentials=credentials)),
        }

    def list_warehouses(self, *, config, credentials):
        self._authorize(config, credentials)
        explicit = config.get("warehouses")
        if isinstance(explicit, list):
            return explicit
        found = {}
        for item in self._inventory(config):
            warehouse_id = str(item.get("warehouse_id", ""))
            warehouse = found.setdefault(
                warehouse_id,
                {
                    "warehouse_id": warehouse_id,
                    "warehouse_name": str(item.get("warehouse_name", "")),
                    "locations": [],
                },
            )
            location_id = str(item.get("location_id", ""))
            location = {
                "location_id": location_id,
                "location_name": str(item.get("location_name", "")),
            }
            if location not in warehouse["locations"]:
                warehouse["locations"].append(location)
        return list(found.values())

    def list_locations(self, *, config, credentials, warehouse_id):
        warehouses = self.list_warehouses(config=config, credentials=credentials)
        for warehouse in warehouses:
            if str(warehouse.get("warehouse_id", "")) == str(warehouse_id):
                return list(warehouse.get("locations", []))
        return []

    def pull_inventory(self, *, config, credentials, cursor):
        self._authorize(config, credentials)
        try:
            cursor_number = int(cursor or 0)
        except ValueError:
            cursor_number = 0
        selected = {str(value) for value in config.get("selected_warehouse_ids", [])}
        records = [
            dict(item)
            for item in self._inventory(config)
            if int(item.get("cursor", 0)) > cursor_number
            and (not selected or str(item.get("warehouse_id", "")) in selected)
        ]
        records.sort(key=lambda item: int(item.get("cursor", 0)))
        next_cursor = str(max([cursor_number, *(int(item.get("cursor", 0)) for item in records)]))
        return {
            "records": records,
            "next_cursor": next_cursor,
            "has_more": False,
        }
