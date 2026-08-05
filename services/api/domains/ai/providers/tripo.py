import asyncio
import base64
import binascii
import time
from urllib.parse import urlparse

import httpx

from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, ResolvedModelRoute, Usage

from .base import (
    ProviderConfigurationError,
    ProviderHTTPError,
    ProviderInputError,
    ProviderResponseError,
    ProviderTransportError,
)


class TripoProvider:
    """Official Tripo v2 task API adapter for private image-to-3D generation."""

    def __init__(self, *, api_key, region, base_url, client=None):
        self.api_key = api_key.strip()
        self.region = region.strip()
        self.base_url = base_url.rstrip("/")
        self.client = client

    @property
    def name(self):
        return "tripo"

    def _headers(self):
        if not self.api_key:
            raise ProviderConfigurationError("Tripo API key is not configured")
        return {"Authorization": f"Bearer {self.api_key}"}

    @staticmethod
    def _decode_data_url(data_url):
        try:
            header, encoded = data_url.split(",", 1)
            mime_type = header[5:].split(";", 1)[0]
            if not header.startswith("data:image/") or ";base64" not in header:
                raise ValueError
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ProviderInputError("Tripo input must be a base64 image Data URL") from error
        extension = {"image/jpeg": "jpg", "image/png": "png"}.get(mime_type)
        if extension is None:
            raise ProviderInputError("Tripo only accepts JPEG or PNG source images")
        return content, mime_type, extension

    async def _request(self, client, method, path, **kwargs):
        try:
            response = await client.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers(),
                **kwargs,
            )
        except httpx.HTTPError as error:
            raise ProviderTransportError(str(error), retryable=True) from error
        if response.status_code >= 400:
            raise ProviderHTTPError(
                f"Tripo HTTP {response.status_code}",
                retryable=response.status_code >= 500 or response.status_code == 429,
                status_code=response.status_code,
                request_id=response.headers.get("X-Tripo-Trace-ID"),
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise ProviderResponseError("Tripo returned non-JSON output") from error
        if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            raise ProviderResponseError(str(payload.get("message") or "Tripo request failed"))
        return payload["data"]

    async def _invoke(self, client, route, request):
        media = request.payload.get("media", [])
        if not isinstance(media, list) or len(media) < 2:
            raise ProviderInputError("3D generation requires at least two product angles")
        uploaded = []
        for index, item in enumerate(media[:4]):
            content, mime_type, extension = self._decode_data_url(item.get("data_url", ""))
            data = await self._request(
                client,
                "POST",
                "/upload",
                files={"file": (f"view-{index}.{extension}", content, mime_type)},
            )
            token = data.get("file_token")
            if not token:
                raise ProviderResponseError("Tripo upload returned no file_token")
            uploaded.append({"type": extension, "file_token": token})
        files = [*uploaded, *({} for _ in range(4 - len(uploaded)))]
        high_quality = request.logical_task == LogicalTask.THREE_D_HIGH_QUALITY
        task = await self._request(
            client,
            "POST",
            "/task",
            json={
                "type": "multiview_to_model",
                "model_version": "v3.1-20260211" if high_quality else "P1-20260311",
                "files": files,
                "texture": True,
                "pbr": True,
                "face_limit": 100000 if high_quality else 5000,
            },
        )
        task_id = task.get("task_id")
        if not task_id:
            raise ProviderResponseError("Tripo task response has no task_id")
        deadline = time.monotonic() + route.timeout_seconds
        while time.monotonic() < deadline:
            task = await self._request(client, "GET", f"/task/{task_id}")
            task_status = task.get("status")
            if task_status == "success":
                output = task.get("output", {})
                model_url = output.get("pbr_model") or output.get("model")
                parsed_url = urlparse(str(model_url or ""))
                if parsed_url.scheme != "https" or not parsed_url.hostname:
                    raise ProviderResponseError("Tripo returned an unsafe model URL")
                return ModelResponse(
                    raw=task,
                    parsed={"model_url": model_url, "task_id": task_id},
                    schema_valid=True,
                    usage=Usage(three_d_job_count=1),
                    latency_ms=0,
                    provider=self.name,
                    model_id=route.model,
                    region=self.region,
                )
            if task_status in {"failed", "banned", "expired", "cancelled", "unknown"}:
                raise ProviderResponseError(f"Tripo task ended with status {task_status}")
            await asyncio.sleep(2)
        raise ProviderTransportError("Tripo task polling timed out", retryable=True)

    async def invoke(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse:
        if request.logical_task not in {
            LogicalTask.THREE_D_PREVIEW,
            LogicalTask.THREE_D_HIGH_QUALITY,
        }:
            raise ProviderInputError("Tripo provider only supports 3D generation")
        if self.client is not None:
            return await self._invoke(self.client, route, request)
        async with httpx.AsyncClient(timeout=route.timeout_seconds, trust_env=False) as client:
            return await self._invoke(client, route, request)
