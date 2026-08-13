from collections import defaultdict
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .base import InventoryProviderError


class InvenTreeProvider:
    """Read-only adapter for the official InvenTree REST API."""

    key = "inventree"
    capabilities = frozenset({"health", "warehouses.locations", "inventory.pull.full"})
    unsupported_capabilities = frozenset(
        {"sku.mapping.push", "inventory.export", "inventory.subscribe"}
    )
    allowed_sku_fields = frozenset({"part_id", "stock_item_id", "ipn", "supplier_sku"})

    def __init__(self, *, transport=None):
        self.transport = transport

    def _settings(self, config, credentials):
        base_url = str((config or {}).get("base_url", "")).strip().rstrip("/")
        if base_url.endswith("/api"):
            base_url = base_url[:-4]
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise InventoryProviderError(
                "InvenTree base_url must be an absolute HTTP(S) URL",
                code="CONFIGURATION_ERROR",
            )
        if parsed.username is not None or parsed.password is not None:
            raise InventoryProviderError(
                "InvenTree base_url must not contain credentials",
                code="CONFIGURATION_ERROR",
            )
        if parsed.query or parsed.fragment:
            raise InventoryProviderError(
                "InvenTree base_url must not contain a query or fragment",
                code="CONFIGURATION_ERROR",
            )

        token = str((credentials or {}).get("token", "")).strip()
        if not token:
            raise InventoryProviderError(
                "InvenTree API token is required",
                code="CONFIGURATION_ERROR",
            )

        try:
            timeout = float((config or {}).get("timeout_seconds", 10))
            page_size = int((config or {}).get("page_size", 100))
        except (TypeError, ValueError) as error:
            raise InventoryProviderError(
                "InvenTree timeout_seconds or page_size is invalid",
                code="CONFIGURATION_ERROR",
            ) from error
        if not 0 < timeout <= 120:
            raise InventoryProviderError(
                "InvenTree timeout_seconds must be between 0 and 120",
                code="CONFIGURATION_ERROR",
            )
        if not 1 <= page_size <= 1000:
            raise InventoryProviderError(
                "InvenTree page_size must be between 1 and 1000",
                code="CONFIGURATION_ERROR",
            )

        sku_field = str((config or {}).get("sku_field", "part_id")).strip().lower()
        if sku_field not in self.allowed_sku_fields:
            raise InventoryProviderError(
                "InvenTree sku_field must be one of: " + ", ".join(sorted(self.allowed_sku_fields)),
                code="CONFIGURATION_ERROR",
            )

        selected = (config or {}).get("selected_warehouse_ids", [])
        if not isinstance(selected, list):
            raise InventoryProviderError(
                "InvenTree selected_warehouse_ids must be a list",
                code="CONFIGURATION_ERROR",
            )
        source_timezone_name = str((config or {}).get("source_timezone", "UTC")).strip()
        try:
            source_timezone = ZoneInfo(source_timezone_name)
        except ZoneInfoNotFoundError as error:
            raise InventoryProviderError(
                "InvenTree source_timezone is invalid",
                code="CONFIGURATION_ERROR",
            ) from error
        return {
            "base_url": base_url,
            "token": token,
            "timeout": timeout,
            "page_size": page_size,
            "verify_ssl": bool((config or {}).get("verify_ssl", True)),
            "sku_field": sku_field,
            "selected_warehouse_ids": {str(value) for value in selected},
            "source_timezone": source_timezone,
        }

    def _client(self, settings):
        return httpx.Client(
            base_url=settings["base_url"],
            headers={
                "Accept": "application/json",
                "Authorization": f"Token {settings['token']}",
                "User-Agent": "Showra-InvenTree/1.0",
            },
            timeout=settings["timeout"],
            verify=settings["verify_ssl"],
            follow_redirects=True,
            transport=self.transport,
        )

    @staticmethod
    def _request_json(client, path, *, params=None):
        try:
            response = client.get(path, params=params)
        except httpx.TimeoutException as error:
            raise InventoryProviderError(
                "InvenTree request timed out",
                retryable=True,
                code="TIMEOUT",
            ) from error
        except httpx.TransportError as error:
            raise InventoryProviderError(
                "InvenTree is unavailable",
                retryable=True,
                code="PROVIDER_UNAVAILABLE",
            ) from error

        if response.status_code in {401, 403}:
            raise InventoryProviderError(
                "InvenTree credentials were rejected",
                code="AUTH_FAILED",
            )
        if response.status_code == 429:
            raise InventoryProviderError(
                "InvenTree rate limit was reached",
                retryable=True,
                code="RATE_LIMITED",
            )
        if response.status_code >= 500:
            raise InventoryProviderError(
                "InvenTree is unavailable",
                retryable=True,
                code="PROVIDER_UNAVAILABLE",
            )
        if response.status_code >= 400:
            raise InventoryProviderError(
                f"InvenTree returned HTTP {response.status_code}",
                code="HTTP_ERROR",
            )
        try:
            return response.json()
        except ValueError as error:
            raise InventoryProviderError(
                "InvenTree returned invalid JSON",
                retryable=True,
                code="INVALID_RESPONSE",
            ) from error

    def _list(self, client, path, *, page_size, params=None):
        items = []
        offset = 0
        while True:
            query = {**(params or {}), "limit": page_size, "offset": offset}
            payload = self._request_json(client, path, params=query)
            if isinstance(payload, list):
                items.extend(payload)
                break
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise InventoryProviderError(
                    "InvenTree returned an invalid paginated response",
                    retryable=True,
                    code="INVALID_RESPONSE",
                )
            page = payload["results"]
            items.extend(page)
            if not page:
                break
            offset += len(page)
            count = payload.get("count")
            if isinstance(count, int) and offset >= count:
                break
            if count is None and not payload.get("next"):
                break
        return items

    def health(self, *, config, credentials):
        settings = self._settings(config, credentials)
        with self._client(settings) as client:
            server = self._request_json(client, "/api/")
            inventory = self._request_json(
                client,
                "/api/stock/",
                params={"limit": 1, "offset": 0},
            )
        if not isinstance(server, dict) or not isinstance(inventory, (dict, list)):
            raise InventoryProviderError(
                "InvenTree health response is invalid",
                retryable=True,
                code="INVALID_RESPONSE",
            )
        inventory_count = (
            inventory.get("count", len(inventory))
            if isinstance(inventory, dict)
            else len(inventory)
        )
        return {
            # The adapter health contract is about the read path. InvenTree's
            # system_health also covers background workers and can be false
            # while authenticated inventory reads are fully available.
            "healthy": True,
            "provider": self.key,
            "server_version": server.get("version", ""),
            "api_version": server.get("apiVersion", ""),
            "system_health": server.get("system_health"),
            "inventory_count": inventory_count,
        }

    def health_check(self, *, config, credentials):
        return self.health(config=config, credentials=credentials)

    @staticmethod
    def _location_index(locations):
        by_id = {str(item.get("pk")): item for item in locations if item.get("pk") is not None}

        def root_id(location_id):
            current = str(location_id)
            visited = set()
            while current in by_id and current not in visited:
                visited.add(current)
                parent = by_id[current].get("parent")
                if parent in {None, ""}:
                    return current
                current = str(parent)
            return str(location_id)

        return by_id, {location_id: root_id(location_id) for location_id in by_id}

    def _locations(self, client, settings):
        return self._list(
            client,
            "/api/stock/location/",
            page_size=settings["page_size"],
            params={"ordering": "pathstring", "path_detail": "true"},
        )

    @staticmethod
    def _location_payload(item):
        return {
            "location_id": str(item.get("pk", "")),
            "location_name": str(item.get("name", "")),
            "parent_location_id": (
                str(item["parent"]) if item.get("parent") not in {None, ""} else ""
            ),
            "path": str(item.get("pathstring", "")),
        }

    def _warehouse_payloads(self, locations, selected):
        by_id, roots = self._location_index(locations)
        warehouses = []
        for warehouse_id, item in by_id.items():
            if item.get("parent") not in {None, ""}:
                continue
            if selected and warehouse_id not in selected:
                continue
            child_locations = [
                self._location_payload(by_id[location_id])
                for location_id, root in roots.items()
                if root == warehouse_id and location_id != warehouse_id
            ]
            warehouses.append(
                {
                    "warehouse_id": warehouse_id,
                    "warehouse_name": str(item.get("name", "")),
                    "locations": child_locations,
                }
            )
        return warehouses

    def list_warehouses(self, *, config, credentials):
        settings = self._settings(config, credentials)
        with self._client(settings) as client:
            locations = self._locations(client, settings)
        return self._warehouse_payloads(
            locations,
            settings["selected_warehouse_ids"],
        )

    def list_locations(self, *, config, credentials, warehouse_id):
        settings = self._settings(config, credentials)
        with self._client(settings) as client:
            locations = self._locations(client, settings)
        by_id, roots = self._location_index(locations)
        warehouse_id = str(warehouse_id)
        return [
            self._location_payload(by_id[location_id])
            for location_id, root in roots.items()
            if root == warehouse_id and location_id != warehouse_id
        ]

    @staticmethod
    def _decimal(value, field):
        try:
            parsed = Decimal(str(value if value is not None else 0))
        except (InvalidOperation, ValueError) as error:
            raise InventoryProviderError(
                f"InvenTree {field} is invalid",
                code="INVALID_RESPONSE",
            ) from error
        if parsed < 0:
            raise InventoryProviderError(
                f"InvenTree {field} is negative",
                code="INVALID_RESPONSE",
            )
        return parsed

    @staticmethod
    def _updated_at(item, source_timezone):
        raw_value = item.get("updated") or item.get("creation_date")
        parsed = parse_datetime(str(raw_value or ""))
        if parsed is None:
            raise InventoryProviderError(
                "InvenTree stock item has no valid updated timestamp",
                code="INVALID_RESPONSE",
            )
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, source_timezone)
        return parsed

    def _part_ipns(self, client, settings):
        parts = self._list(
            client,
            "/api/part/",
            page_size=settings["page_size"],
            params={"ordering": "id"},
        )
        return {
            str(part.get("pk")): str(part.get("IPN", "")).strip()
            for part in parts
            if part.get("pk") is not None
        }

    @staticmethod
    def _external_sku(item, sku_field, part_ipns):
        if sku_field == "part_id":
            value = item.get("part")
        elif sku_field == "stock_item_id":
            value = item.get("pk")
        elif sku_field == "supplier_sku":
            value = item.get("SKU")
        else:
            detail = item.get("part_detail")
            value = detail.get("IPN") if isinstance(detail, dict) else None
            value = value or part_ipns.get(str(item.get("part")))
        external_sku = str(value if value is not None else "").strip()
        if not external_sku:
            raise InventoryProviderError(
                f"InvenTree stock item is missing configured sku_field={sku_field}",
                code="MISSING_SKU_FIELD",
            )
        return external_sku

    def pull_inventory(self, *, config, credentials, cursor):
        settings = self._settings(config, credentials)
        with self._client(settings) as client:
            locations = self._locations(client, settings)
            stock_items = self._list(
                client,
                "/api/stock/",
                page_size=settings["page_size"],
                params={
                    "ordering": "updated",
                    "location_detail": "true",
                    "part_detail": "true",
                },
            )
            part_ipns = {}
            if settings["sku_field"] == "ipn" and any(
                not isinstance(item.get("part_detail"), dict) or not item["part_detail"].get("IPN")
                for item in stock_items
            ):
                part_ipns = self._part_ipns(client, settings)

        by_location, roots = self._location_index(locations)
        selected = settings["selected_warehouse_ids"]
        grouped = defaultdict(
            lambda: {
                "on_hand": Decimal("0"),
                "reserved": Decimal("0"),
                "updated": None,
                "stock_item_ids": [],
                "batch_codes": [],
                "part_id": "",
            }
        )
        for item in stock_items:
            external_sku = self._external_sku(
                item,
                settings["sku_field"],
                part_ipns,
            )
            location_id = str(item.get("location") or "")
            warehouse_id = roots.get(location_id, location_id)
            if selected and warehouse_id not in selected:
                continue
            quantity = self._decimal(item.get("quantity"), "quantity")
            allocated = self._decimal(item.get("allocated"), "allocated")
            if allocated > quantity:
                raise InventoryProviderError(
                    "InvenTree allocated quantity exceeds quantity",
                    code="INVALID_RESPONSE",
                )
            updated = self._updated_at(item, settings["source_timezone"])
            group = grouped[(external_sku, warehouse_id, location_id)]
            group["on_hand"] += quantity
            group["reserved"] += allocated
            if group["updated"] is None or updated > group["updated"]:
                group["updated"] = updated
            group["stock_item_ids"].append(str(item.get("pk", "")))
            if item.get("batch"):
                group["batch_codes"].append(str(item["batch"]))
            group["part_id"] = str(item.get("part", ""))

        records = []
        for (external_sku, warehouse_id, location_id), group in sorted(grouped.items()):
            location = by_location.get(location_id, {})
            warehouse = by_location.get(warehouse_id, {})
            available = group["on_hand"] - group["reserved"]
            records.append(
                {
                    "external_sku_id": external_sku,
                    "inventree_part_id": group["part_id"],
                    "warehouse_id": warehouse_id,
                    "warehouse_name": str(warehouse.get("name", "")),
                    "location_id": location_id,
                    "location_name": str(location.get("pathstring") or location.get("name", "")),
                    "on_hand_quantity": str(group["on_hand"]),
                    "available_quantity": str(available),
                    "reserved_quantity": str(group["reserved"]),
                    "source_updated_at": group["updated"].isoformat(),
                    "raw_payload": {
                        "provider": self.key,
                        "sku_field": settings["sku_field"],
                        "inventree_part_id": group["part_id"],
                        "inventree_stock_item_ids": group["stock_item_ids"],
                        "batch_codes": group["batch_codes"],
                    },
                }
            )
        return {
            "records": records,
            "next_cursor": str(cursor or ""),
            "has_more": False,
            "full_snapshot": True,
        }

    def get_inventory_changes(self, *, config, credentials, cursor=None):
        result = self.pull_inventory(
            config=config,
            credentials=credentials,
            cursor=cursor,
        )
        return result["records"], result["next_cursor"]
