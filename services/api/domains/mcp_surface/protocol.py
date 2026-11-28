"""Minimal MCP JSON-RPC adapter over the Showra product-truth tools."""

from __future__ import annotations

import json

from domains.accounts.models import Organization
from domains.mcp_surface.services import (
    McpSurfaceError,
    answer_buyer_spec,
    get_buyer_showroom_url,
    get_inventory_snapshot,
    get_product_fact,
    list_verified_products,
    request_warehouse_capture,
)

PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
SERVER_NAME = "showra"
SERVER_VERSION = "0.1.0"
INSTRUCTIONS = (
    "Showra is the verified physical-product truth layer. Quote only fields this server "
    "marks buyer_quotable or QUOTE_VERIFIED. Missing and withheld values are null on purpose. "
    "Do not guess specs, certifications, prices, or inventory. The organization is fixed by "
    "the server credential; do not pass a different organization id."
)

TOOLS = {
    "list_verified_products": list_verified_products,
    "get_product_fact": get_product_fact,
    "get_inventory_snapshot": get_inventory_snapshot,
    "get_buyer_showroom_url": get_buyer_showroom_url,
    "request_warehouse_capture": request_warehouse_capture,
    "answer_buyer_spec": answer_buyer_spec,
}

TOOL_SCHEMAS = [
    {
        "name": "list_verified_products",
        "description": (
            "List products in the configured organization. Names are included only when they "
            "are buyer-quotable. Counts of withheld and missing facts never include guessed values."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_product_fact",
        "description": (
            "Fetch one product fact record. Quotable facts include source, confidence, "
            "confirmation status, and evidence ids. Evidence text is included only when the "
            "source asset is public. Withheld and missing facts have value null."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "sku": {"type": "string"},
                "model_number": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_inventory_snapshot",
        "description": (
            "Read the latest external WMS/ERP inventory snapshot, including source and timestamps. "
            "This does not change stock and is not a live warehouse balance."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "sku": {"type": "string"},
                "model_number": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_buyer_showroom_url",
        "description": (
            "Return an English buyer URL. Without page_id this uses a dedicated non-indexed, "
            "token-gated page containing only this product and does not edit the supplier "
            "catalog. Pass page_id only for a "
            "published, unexpired English page that already lists the product. Pass buyer_label "
            "and idempotency_key for a tailored inquiry link. This tool does not send email."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "sku": {"type": "string"},
                "model_number": {"type": "string"},
                "buyer_label": {"type": "string"},
                "idempotency_key": {"type": "string"},
                "language": {"type": "string", "enum": ["en"]},
                "page_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "request_warehouse_capture",
        "description": (
            "Log a warehouse capture request when a buyer asks for a spec with no verified "
            "evidence. If the spec is already quotable, no request is created. Idempotency-Key "
            "is required."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "sku": {"type": "string"},
                "model_number": {"type": "string"},
                "requested_spec": {"type": "string"},
                "buyer_question": {"type": "string"},
                "buyer_label": {"type": "string"},
                "idempotency_key": {"type": "string"},
                "agent_id": {"type": "string"},
            },
            "required": ["requested_spec", "idempotency_key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "answer_buyer_spec",
        "description": (
            "Answer a B2B spec or quotation question from verified Showra evidence only. "
            "The idempotency key covers the whole request. Reuse it only when the product, "
            "specs, question, and buyer label are unchanged. A different spec list is a conflict."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string"},
                "sku": {"type": "string"},
                "model_number": {"type": "string"},
                "requested_specs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "buyer_question": {"type": "string"},
                "buyer_label": {"type": "string"},
                "idempotency_key": {"type": "string"},
                "agent_id": {"type": "string"},
            },
            "required": ["requested_specs", "idempotency_key"],
            "additionalProperties": False,
        },
    },
]


def handle_message(message: dict, *, organization: Organization | None) -> dict | None:
    if not isinstance(message, dict):
        return _rpc_error(None, -32600, "Invalid request")
    method = message.get("method")
    message_id = message.get("id")
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if "id" not in message:
        return None
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _rpc_error(message_id, -32602, "Invalid params")
    try:
        result = dispatch_method(method, params, organization)
    except McpSurfaceError as error:
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": message_id, "result": tool_error(error)}
        return _rpc_error(message_id, -32000, str(error), error.code)
    except Exception:
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": message_id, "result": _internal_tool_error()}
        return _rpc_error(message_id, -32603, "Internal error")
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def dispatch_method(method: str, params: dict, organization: Organization | None):
    if method == "initialize":
        requested = str(params.get("protocolVersion") or "")
        return {
            "protocolVersion": requested if requested in PROTOCOL_VERSIONS else "2024-11-05",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOL_SCHEMAS}
    if method == "tools/call":
        if organization is None:
            raise McpSurfaceError(
                "ORGANIZATION_NOT_CONFIGURED",
                "Set SHOWRA_MCP_ORGANIZATION_SLUG to the supplier organization.",
            )
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise McpSurfaceError("INVALID_ARGUMENTS", "Tool arguments must be an object.")
        return {
            "content": [{"type": "text", "text": _dump(call_tool(organization, name, arguments))}],
            "isError": False,
        }
    if not isinstance(method, str):
        raise McpSurfaceError("METHOD_NOT_FOUND", "Method not found")
    raise McpSurfaceError("METHOD_NOT_FOUND", f"Method not found: {method}")


def call_tool(organization: Organization, name: str, arguments: dict) -> dict:
    if not isinstance(name, str):
        raise McpSurfaceError("INVALID_ARGUMENTS", "Tool name must be a string.")
    if name not in TOOLS:
        raise McpSurfaceError("TOOL_NOT_FOUND", f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise McpSurfaceError("INVALID_ARGUMENTS", "Tool arguments must be an object.")
    payload = dict(arguments)
    _reject_tenant_override(organization, payload)
    payload.pop("organization_id", None)
    payload.pop("organization_slug", None)
    _validate_tool_arguments(name, payload)
    try:
        return TOOLS[name](organization, **payload)
    except TypeError as error:
        raise McpSurfaceError(
            "INVALID_ARGUMENTS",
            "Tool arguments do not match the schema.",
        ) from error


def _validate_tool_arguments(name: str, arguments: dict) -> None:
    schema = next(item["inputSchema"] for item in TOOL_SCHEMAS if item["name"] == name)
    properties = schema["properties"]
    for key in schema.get("required", []):
        if key not in arguments:
            raise McpSurfaceError("INVALID_ARGUMENTS", f"Missing argument: {key}.")
    for key, value in arguments.items():
        spec = properties.get(key)
        if spec is None:
            raise McpSurfaceError("INVALID_ARGUMENTS", f"Unexpected argument: {key}.")
        expected = spec.get("type")
        if not _matches_schema_type(expected, value):
            raise McpSurfaceError("INVALID_ARGUMENTS", f"Argument {key} must be {expected}.")
        if expected == "array":
            item_type = (spec.get("items") or {}).get("type")
            if item_type and any(not _matches_schema_type(item_type, item) for item in value):
                raise McpSurfaceError(
                    "INVALID_ARGUMENTS",
                    f"Argument {key} must be an array of {item_type}.",
                )
        allowed = spec.get("enum")
        if allowed is not None and value not in allowed:
            raise McpSurfaceError(
                "INVALID_ARGUMENTS",
                f"Argument {key} is not an allowed value.",
            )


def _matches_schema_type(expected: str | None, value) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "boolean":
        return isinstance(value, bool)
    return True


def _internal_tool_error() -> dict:
    return {
        "content": [
            {
                "type": "text",
                "text": _dump(
                    {
                        "code": "TOOL_FAILED",
                        "message": "The tool could not complete this request.",
                    }
                ),
            }
        ],
        "isError": True,
    }


def tool_error(error: McpSurfaceError) -> dict:
    return {
        "content": [{"type": "text", "text": _dump({"code": error.code, "message": str(error)})}],
        "isError": True,
    }


def encode_message(payload: dict) -> bytes:
    return (_dump(payload) + "\n").encode()


def _reject_tenant_override(organization: Organization, arguments: dict) -> None:
    slug = arguments.get("organization_slug")
    if isinstance(slug, str) and slug and slug != organization.slug:
        raise McpSurfaceError(
            "TENANT_MISMATCH",
            "Organization is fixed by the MCP server credential.",
        )
    organization_id = arguments.get("organization_id")
    if organization_id and str(organization_id) != str(organization.id):
        raise McpSurfaceError(
            "TENANT_MISMATCH",
            "Organization is fixed by the MCP server credential.",
        )


def _dump(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def _rpc_error(message_id, code: int, message: str, showra_code: str | None = None) -> dict:
    error = {"code": code, "message": message}
    if showra_code:
        error["data"] = {"code": showra_code}
    return {"jsonrpc": "2.0", "id": message_id, "error": error}
