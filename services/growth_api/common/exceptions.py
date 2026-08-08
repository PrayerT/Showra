import uuid

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler as drf_exception_handler


class GrowthConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "当前资源状态与请求冲突。"
    default_code = "growth_conflict"


class GrowthPreconditionFailed(APIException):
    status_code = status.HTTP_412_PRECONDITION_FAILED
    default_detail = "资源版本已变化，请刷新后重试。"
    default_code = "growth_precondition_failed"


class GrowthServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Growth 运行时暂不可用。"
    default_code = "growth_runtime_unavailable"


def growth_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is None:
        return None

    request = context.get("request")
    request_id = getattr(request, "request_id", "") or uuid.uuid4().hex
    codes = exc.get_codes() if hasattr(exc, "get_codes") else "request_error"
    code = codes if isinstance(codes, str) else "validation_error"

    if isinstance(response.data, dict) and "detail" in response.data:
        message = str(response.data["detail"])
        details = {key: value for key, value in response.data.items() if key != "detail"}
    else:
        message = "请求参数无效。" if response.status_code == 400 else str(exc)
        details = response.data

    response.data = {
        "code": code,
        "message": message,
        "details": details,
        "request_id": request_id,
    }
    response["X-Request-ID"] = request_id
    return response
