import uuid

from rest_framework.views import exception_handler as drf_exception_handler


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
