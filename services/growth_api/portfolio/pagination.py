from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.core import signing
from django.db.models import QuerySet
from rest_framework.exceptions import ValidationError

CURSOR_SALT = "showra.growth.portfolio.read-cursor.v1"
DEFAULT_PAGE_LIMIT = 100
MAX_PAGE_LIMIT = 100


@dataclass(frozen=True, slots=True)
class CursorPage:
    items: tuple[Any, ...]
    count: int
    limit: int
    next_cursor: str | None


def _invalid_cursor() -> ValidationError:
    return ValidationError({"cursor": ["cursor 无效，或不属于当前组织和筛选条件。"]})


def _decode_cursor(
    raw_cursor: str,
    *,
    resource: str,
    organization_id: str,
    query_scope: dict[str, object],
) -> tuple[int, int]:
    try:
        payload = signing.loads(raw_cursor, salt=CURSOR_SALT)
    except signing.BadSignature as exc:
        raise _invalid_cursor() from exc
    if not isinstance(payload, dict) or set(payload) != {
        "version",
        "resource",
        "organization_id",
        "query_scope",
        "offset",
        "limit",
    }:
        raise _invalid_cursor()
    if (
        payload["version"] != "1.0"
        or payload["resource"] != resource
        or payload["organization_id"] != organization_id
        or payload["query_scope"] != query_scope
        or type(payload["offset"]) is not int
        or payload["offset"] < 1
        or type(payload["limit"]) is not int
        or not 1 <= payload["limit"] <= MAX_PAGE_LIMIT
    ):
        raise _invalid_cursor()
    return payload["offset"], payload["limit"]


def _encode_cursor(
    *,
    resource: str,
    organization_id: str,
    query_scope: dict[str, object],
    offset: int,
    limit: int,
) -> str:
    return signing.dumps(
        {
            "version": "1.0",
            "resource": resource,
            "organization_id": organization_id,
            "query_scope": query_scope,
            "offset": offset,
            "limit": limit,
        },
        salt=CURSOR_SALT,
        compress=True,
    )


def paginate_queryset(
    queryset: QuerySet,
    *,
    resource: str,
    organization_id,
    query_scope: dict[str, object],
    cursor: str | None,
    requested_limit: int | None,
) -> CursorPage:
    """Return one opaque, tenant-and-filter-bound read page.

    The selectors own deterministic ordering. The cursor deliberately carries no
    record data; it is a signed continuation position bound to that exact ordered
    resource and query scope.
    """

    normalized_organization_id = str(organization_id)
    if cursor:
        offset, cursor_limit = _decode_cursor(
            cursor,
            resource=resource,
            organization_id=normalized_organization_id,
            query_scope=query_scope,
        )
        if requested_limit is not None and requested_limit != cursor_limit:
            raise ValidationError({"limit": ["使用 cursor 翻页时不能改变 limit。"]})
        limit = cursor_limit
    else:
        offset = 0
        limit = requested_limit or DEFAULT_PAGE_LIMIT

    count = queryset.count()
    rows = list(queryset[offset : offset + limit + 1])
    has_next = len(rows) > limit
    items = tuple(rows[:limit])
    next_cursor = None
    if has_next:
        next_cursor = _encode_cursor(
            resource=resource,
            organization_id=normalized_organization_id,
            query_scope=query_scope,
            offset=offset + len(items),
            limit=limit,
        )
    return CursorPage(
        items=items,
        count=count,
        limit=limit,
        next_cursor=next_cursor,
    )


def paginated_payload(page: CursorPage, serialized_results) -> dict[str, object]:
    return {
        "count": page.count,
        "limit": page.limit,
        "returned_count": len(page.items),
        "next_cursor": page.next_cursor,
        "results": serialized_results,
    }
