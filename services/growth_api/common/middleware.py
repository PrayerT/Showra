import re
import uuid

from .request_context import request_id_context


class RequestIdMiddleware:
    header_name = "HTTP_X_REQUEST_ID"
    allowed_request_id = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        supplied_request_id = request.META.get(self.header_name, "").strip()
        request.request_id = (
            supplied_request_id
            if self.allowed_request_id.fullmatch(supplied_request_id)
            else uuid.uuid4().hex
        )
        token = request_id_context.set(request.request_id)
        try:
            response = self.get_response(request)
            response["X-Request-ID"] = request.request_id
            return response
        finally:
            request_id_context.reset(token)
