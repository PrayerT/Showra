from __future__ import annotations

from typing import NoReturn

from rest_framework.exceptions import APIException, NotFound, ParseError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from common.exceptions import GrowthConflict, GrowthServiceUnavailable

from .serializers import WebhookIngestionResponseSerializer
from .services import WebhookApplicationError, WebhookKind, ingest_signed_webhook


class WebhookUnauthorized(APIException):
    status_code = 401
    default_detail = "Webhook 认证失败。"
    default_code = "webhook_authentication_failed"


def _raise_webhook_error(exc: WebhookApplicationError) -> NoReturn:
    code = exc.reason_code.lower()
    if exc.http_status == 400:
        raise ParseError(exc.message, code=code) from exc
    if exc.http_status == 401:
        raise WebhookUnauthorized(exc.message, code=code) from exc
    if exc.http_status == 404:
        raise NotFound(exc.message, code=code) from exc
    if exc.http_status == 409:
        raise GrowthConflict(exc.message, code=code) from exc
    if exc.http_status == 503:
        raise GrowthServiceUnavailable(exc.message, code=code) from exc
    raise APIException(exc.message, code=code) from exc


class ProviderWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    webhook_kind: WebhookKind

    def post(self, request):
        try:
            result = ingest_signed_webhook(
                kind=self.webhook_kind,
                raw_body=request.body,
                headers=request.headers,
                request_id=request.request_id,
            )
        except WebhookApplicationError as exc:
            _raise_webhook_error(exc)
        return Response(WebhookIngestionResponseSerializer(result).data)


class ShowraEventsWebhookView(ProviderWebhookView):
    webhook_kind = WebhookKind.SHOWRA


class ChannelEventsWebhookView(ProviderWebhookView):
    webhook_kind = WebhookKind.CHANNEL
