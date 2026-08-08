import hashlib
import json
import uuid
from collections.abc import Callable

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from rest_framework.exceptions import (
    APIException,
    NotAuthenticated,
    PermissionDenied,
    ValidationError,
)
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from domains.accounts.models import IdempotencyRecord, Organization, OrganizationMember


def json_safe(value):
    """Normalize serializer output before storing it in a JSONField."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


class IdempotencyConflict(APIException):
    status_code = 409
    default_code = "idempotency_conflict"
    default_detail = "该 Idempotency-Key 已用于不同的请求。"


class OrganizationContextMixin:
    organization_header = "HTTP_X_ORGANIZATION_ID"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not request.user or not request.user.is_authenticated:
            raise NotAuthenticated()

        organization_id = request.META.get(self.organization_header)
        if not organization_id:
            raise ValidationError({"organization": "租户接口必须提供 X-Organization-ID 请求头。"})

        membership = (
            OrganizationMember.objects.select_related("organization")
            .filter(
                organization_id=organization_id,
                user=request.user,
                is_active=True,
            )
            .first()
        )
        if membership is None:
            # Deliberately do not disclose whether the organization exists.
            raise NotAuthenticated("当前用户无权访问该组织。")
        request.organization = membership.organization
        request.organization_membership = membership

        required_roles_by_method = getattr(self, "required_roles_by_method", {})
        required_roles = required_roles_by_method.get(
            request.method,
            getattr(self, "required_roles", None),
        )
        if required_roles and membership.role not in required_roles:
            raise PermissionDenied("当前角色无权执行此操作。")


class PlatformOperatorMixin:
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not request.user or not request.user.is_authenticated:
            raise NotAuthenticated()
        membership = OrganizationMember.objects.filter(
            user=request.user,
            role="PLATFORM_OPERATOR",
            is_active=True,
        ).first()
        if membership is None:
            raise PermissionDenied("仅平台运营人员可访问。")
        request.operator_membership = membership


def _request_hash(request) -> str:
    try:
        body = json.dumps(request.data, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError) as error:
        raise ValidationError({"body": "请求体无法用于幂等校验。"}) from error
    return hashlib.sha256(body.encode()).hexdigest()


def idempotent_create(
    request,
    operation: Callable[[], Response],
    *,
    organization: Organization | None,
) -> Response:
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key:
        raise ValidationError({"idempotency_key": "创建请求必须提供 Idempotency-Key。"})
    if len(key) > 255:
        raise ValidationError({"idempotency_key": "Idempotency-Key 不能超过 255 个字符。"})

    request_hash = _request_hash(request)
    principal = request.user if request.user and request.user.is_authenticated else None
    is_service_principal = bool(principal and getattr(principal, "is_catalog_service", False))
    user = None if is_service_principal else principal
    if is_service_principal:
        actor_key = f"service:{principal.subject}:{principal.organization_id}"
    elif user:
        actor_key = f"user:{user.pk}"
    else:
        actor_key = "public"
    lookup = {
        "actor_key": actor_key,
        "scope_key": f"org:{organization.pk}" if organization else "global",
        "method": request.method,
        "path": request.path,
        "key": key,
    }
    existing = IdempotencyRecord.objects.filter(**lookup).first()
    if existing:
        if existing.request_hash != request_hash:
            raise IdempotencyConflict()
        response = Response(existing.response_body, status=existing.status_code)
        response["Idempotency-Replayed"] = "true"
        return response

    with transaction.atomic():
        response = operation()
        if 200 <= response.status_code < 300:
            response_body = json_safe(response.data)
            try:
                # Keep uniqueness races inside a savepoint so the surrounding
                # transaction remains usable when another identical request wins.
                with transaction.atomic():
                    IdempotencyRecord.objects.create(
                        **lookup,
                        user=user,
                        organization=organization,
                        request_hash=request_hash,
                        status_code=response.status_code,
                        response_body=response_body,
                    )
                response.data = response_body
            except IntegrityError:
                replay = IdempotencyRecord.objects.get(**lookup)
                if replay.request_hash != request_hash:
                    raise IdempotencyConflict() from None
                response = Response(replay.response_body, status=replay.status_code)
                response["Idempotency-Replayed"] = "true"
        return response


def showra_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    request = context.get("request")
    trace_id = getattr(request, "trace_id", "") or uuid.uuid4().hex
    if isinstance(response.data, dict) and "detail" in response.data:
        message = str(response.data["detail"])
        details = {key: value for key, value in response.data.items() if key != "detail"}
    else:
        message = "请求参数无效。" if response.status_code == 400 else str(exc)
        details = response.data
    code = getattr(exc, "default_code", None) or getattr(exc, "code", None)
    if not isinstance(code, str):
        code = "request_error"
    response.data = {
        "code": code,
        "message": message,
        "details": details,
        "trace_id": trace_id,
    }
    response["X-Trace-ID"] = trace_id
    return response
