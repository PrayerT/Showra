import json
import re
from time import perf_counter
from typing import Any

import httpx
from jsonschema import Draft202012Validator

from domains.ai.providers.base import (
    ProviderConfigurationError,
    ProviderHTTPError,
    ProviderInputError,
    ProviderResponseError,
    ProviderTransportError,
)
from domains.ai.resources import load_prompt
from domains.ai.types import LogicalTask, ModelRequest, ModelResponse, ResolvedModelRoute, Usage

WORKSPACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")
SHARED_BASE_URLS = {
    "cn-beijing": "https://dashscope.aliyuncs.com/compatible-mode/v1",
}
SCENE_PLAN_SCHEMA_METADATA_FIELDS = {"$schema", "$id", "title"}


def _normalize_scene_plan(candidate: Any) -> dict[str, Any] | None:
    if not isinstance(candidate, dict):
        return None
    return {
        key: value
        for key, value in candidate.items()
        if key not in SCENE_PLAN_SCHEMA_METADATA_FIELDS
    }


class DashScopeProvider:
    def __init__(
        self,
        *,
        api_key: str,
        region: str,
        workspace_id: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.region = region.strip()
        self.workspace_id = workspace_id.strip()
        self.client = client

        if not self.api_key:
            raise ProviderConfigurationError("DashScope API key is not configured")
        if self.region not in SHARED_BASE_URLS:
            raise ProviderConfigurationError("DashScope region is not supported")
        if self.workspace_id and not WORKSPACE_ID_PATTERN.fullmatch(self.workspace_id):
            raise ProviderConfigurationError("DashScope workspace ID is invalid")

    @property
    def name(self) -> str:
        return "dashscope"

    @property
    def base_url(self) -> str:
        if self.workspace_id:
            return f"https://{self.workspace_id}.{self.region}.maas.aliyuncs.com/compatible-mode/v1"
        return SHARED_BASE_URLS[self.region]

    async def invoke(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse:
        if route.region != self.region:
            raise ProviderConfigurationError("Model route region does not match DashScope region")
        if request.logical_task == LogicalTask.FINAL_ASR:
            return await self._invoke_asr(route, request)
        if request.logical_task == LogicalTask.COPY_GENERATION:
            return await self._invoke_copy(route, request)
        if request.logical_task == LogicalTask.SCENE_PLANNING:
            return await self._invoke_scene_planning(route, request)
        if request.logical_task in {
            LogicalTask.WHITE_BACKGROUND_EDIT,
            LogicalTask.SCENE_GENERATION,
        }:
            return await self._invoke_image(route, request)
        structured_tasks = {
            LogicalTask.STRUCTURED_EXTRACTION,
            LogicalTask.BATCH_OBJECT_LOCALIZATION,
            LogicalTask.BATCH_EXACT_GROUPING,
            LogicalTask.ATTRIBUTE_RESOLUTION,
            LogicalTask.ATTRIBUTE_BACKFILL,
            LogicalTask.CATEGORY_CLASSIFICATION,
            LogicalTask.PROMOTION_PROFILE_DRAFT,
        }
        if request.logical_task not in structured_tasks:
            raise ProviderInputError(f"DashScope task {request.logical_task} is not implemented")
        if request.response_schema is None:
            raise ProviderInputError("Structured extraction requires a response schema")

        payload = self._build_payload(route, request)
        started = perf_counter()
        response = await self._post(
            f"{self.base_url}/chat/completions",
            payload,
            timeout_seconds=route.timeout_seconds,
        )
        latency_ms = round((perf_counter() - started) * 1000)
        request_id = response.headers.get("x-request-id") or response.headers.get(
            "x-dashscope-request-id"
        )
        if response.status_code >= 400:
            retryable = response.status_code in {408, 429} or response.status_code >= 500
            raise ProviderHTTPError(
                f"DashScope request failed with HTTP {response.status_code}",
                retryable=retryable,
                status_code=response.status_code,
                request_id=request_id,
            )

        try:
            raw = response.json()
        except ValueError as error:
            raise ProviderResponseError(
                "DashScope returned a non-JSON response",
                request_id=request_id,
            ) from error
        if not isinstance(raw, dict):
            raise ProviderResponseError(
                "DashScope returned an invalid response envelope",
                request_id=request_id,
            )

        content = self._extract_content(raw, request_id=request_id)
        parsed: dict[str, Any] | None
        try:
            candidate = json.loads(content)
            parsed = candidate if isinstance(candidate, dict) else None
        except json.JSONDecodeError:
            parsed = None

        schema_valid = parsed is not None and Draft202012Validator(
            request.response_schema
        ).is_valid(parsed)
        usage_payload = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        usage = Usage(
            input_tokens=_non_negative_int(usage_payload.get("prompt_tokens")),
            output_tokens=_non_negative_int(usage_payload.get("completion_tokens")),
            image_count=len(request.payload.get("media", [])),
        )
        return ModelResponse(
            raw=raw,
            parsed=parsed,
            schema_valid=schema_valid,
            usage=usage,
            latency_ms=latency_ms,
            provider=self.name,
            model_id=str(raw.get("model") or route.model),
            region=route.region,
        )

    async def _invoke_asr(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse:
        audio = request.payload.get("audio")
        if not isinstance(audio, dict):
            raise ProviderInputError("Final ASR requires one audio input")
        data_url = audio.get("data_url")
        if not isinstance(data_url, str) or not data_url.startswith("data:audio/"):
            raise ProviderInputError("Final ASR audio must use an audio Data URL")

        language = str(request.payload.get("language") or "zh").split("-", 1)[0]
        if route.model.startswith(("fun-asr-flash", "qwen-audio-")):
            audio_format = {
                "audio/wav": "wav",
                "audio/mpeg": "mp3",
                "audio/mp4": "m4a",
                "audio/x-m4a": "m4a",
            }.get(str(audio.get("mime_type") or ""))
            if audio_format is None:
                raise ProviderInputError("Final ASR audio format is not supported")
            payload = {
                "model": route.model,
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_audio",
                                    "input_audio": {"data": data_url},
                                }
                            ],
                        }
                    ]
                },
                "parameters": {
                    "format": audio_format,
                    "language_hints": [language],
                },
            }
            if audio_format == "wav":
                payload["parameters"]["sample_rate"] = "16000"
        else:
            payload = {
                "model": route.model,
                "input": {
                    "messages": [
                        {
                            "role": "user",
                            "content": [{"audio": data_url}],
                        }
                    ]
                },
                "parameters": {
                    "asr_options": {
                        "language": language,
                        "enable_itn": True,
                    }
                },
            }
        started = perf_counter()
        response = await self._post(
            f"{self.api_base_url}/services/aigc/multimodal-generation/generation",
            payload,
            timeout_seconds=route.timeout_seconds,
            extra_headers={"X-DashScope-SSE": "disable"},
        )
        latency_ms = round((perf_counter() - started) * 1000)
        request_id = response.headers.get("x-request-id")
        raw = self._decode_success(response, request_id=request_id)
        text = self._extract_asr_text(raw, request_id=request_id)
        usage_payload = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        duration = usage_payload.get("seconds", usage_payload.get("duration", 0))
        try:
            duration_seconds = max(0.0, float(duration))
        except (TypeError, ValueError):
            duration_seconds = 0.0
        return ModelResponse(
            raw=raw,
            parsed={"text": text, "language": request.payload.get("language", "zh-CN")},
            schema_valid=bool(text),
            usage=Usage(
                input_tokens=_non_negative_int(usage_payload.get("input_tokens")),
                output_tokens=_non_negative_int(usage_payload.get("output_tokens")),
                audio_duration_seconds=duration_seconds,
            ),
            latency_ms=latency_ms,
            provider=self.name,
            model_id=str(raw.get("model") or route.model),
            region=route.region,
        )

    async def _invoke_copy(self, route: ResolvedModelRoute, request: ModelRequest) -> ModelResponse:
        payload = {
            "model": route.model,
            "messages": [
                {"role": "system", "content": load_prompt(request.prompt_version)},
                {
                    "role": "user",
                    "content": json.dumps(request.payload, ensure_ascii=False, default=str),
                },
            ],
            "response_format": {"type": "json_object"},
            "enable_thinking": False,
            "temperature": 0.2,
        }
        started = perf_counter()
        response = await self._post(
            f"{self.base_url}/chat/completions",
            payload,
            timeout_seconds=route.timeout_seconds,
        )
        latency_ms = round((perf_counter() - started) * 1000)
        request_id = response.headers.get("x-request-id")
        raw = self._decode_success(response, request_id=request_id)
        content = self._extract_content(raw, request_id=request_id)
        try:
            candidate = json.loads(content)
            parsed = candidate if isinstance(candidate, dict) else None
        except json.JSONDecodeError:
            parsed = None
        usage_payload = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        return ModelResponse(
            raw=raw,
            parsed=parsed,
            schema_valid=parsed is not None,
            usage=Usage(
                input_tokens=_non_negative_int(usage_payload.get("prompt_tokens")),
                output_tokens=_non_negative_int(usage_payload.get("completion_tokens")),
            ),
            latency_ms=latency_ms,
            provider=self.name,
            model_id=str(raw.get("model") or route.model),
            region=route.region,
        )

    async def _invoke_scene_planning(
        self, route: ResolvedModelRoute, request: ModelRequest
    ) -> ModelResponse:
        if request.response_schema is None:
            raise ProviderInputError("Scene planning requires a response schema")
        media = request.payload.get("media", [])
        if not isinstance(media, list) or not media:
            raise ProviderInputError("Scene planning requires a product reference image")

        user_content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "product": request.payload.get("product", {}),
                        "target_language": "English",
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            }
        ]
        for item in media[:3]:
            data_url = item.get("data_url") if isinstance(item, dict) else None
            if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
                raise ProviderInputError("Scene planning source must use an image Data URL")
            user_content.append({"type": "image_url", "image_url": {"url": data_url}})
        validation_feedback = request.payload.get("validation_feedback")
        if isinstance(validation_feedback, list) and validation_feedback:
            user_content.append(
                {
                    "type": "text",
                    "text": (
                        "A previous scene plan failed validation. Correct every listed issue and "
                        "keep all text comfortably below the declared limits: "
                        f"{json.dumps(validation_feedback, ensure_ascii=False)}"
                    ),
                }
            )
        user_content.append(
            {
                "type": "text",
                "text": (
                    "Return one scene-plan JSON object that conforms exactly to this JSON Schema: "
                    f"{json.dumps(request.response_schema, ensure_ascii=False)}"
                ),
            }
        )
        payload = {
            "model": route.model,
            "messages": [
                {"role": "system", "content": load_prompt(request.prompt_version)},
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
            "enable_thinking": False,
            "temperature": 0.45,
        }
        started = perf_counter()
        response = await self._post(
            f"{self.base_url}/chat/completions",
            payload,
            timeout_seconds=route.timeout_seconds,
        )
        latency_ms = round((perf_counter() - started) * 1000)
        request_id = response.headers.get("x-request-id")
        raw = self._decode_success(response, request_id=request_id)
        content = self._extract_content(raw, request_id=request_id)
        try:
            parsed = _normalize_scene_plan(json.loads(content))
        except json.JSONDecodeError:
            parsed = None
        schema_valid = parsed is not None and Draft202012Validator(
            request.response_schema
        ).is_valid(parsed)
        usage_payload = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        return ModelResponse(
            raw=raw,
            parsed=parsed,
            schema_valid=schema_valid,
            usage=Usage(
                input_tokens=_non_negative_int(usage_payload.get("prompt_tokens")),
                output_tokens=_non_negative_int(usage_payload.get("completion_tokens")),
                image_count=len(media),
            ),
            latency_ms=latency_ms,
            provider=self.name,
            model_id=str(raw.get("model") or route.model),
            region=route.region,
        )

    async def _invoke_image(
        self, route: ResolvedModelRoute, request: ModelRequest
    ) -> ModelResponse:
        media = request.payload.get("media", [])
        if not isinstance(media, list) or not media:
            raise ProviderInputError("Image generation requires at least one source image")
        content = []
        for item in media[:3]:
            data_url = item.get("data_url") if isinstance(item, dict) else None
            if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
                raise ProviderInputError("Image generation source must use an image Data URL")
            content.append({"image": data_url})
        prompt = request.payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ProviderInputError("Image generation prompt is empty")
        content.append({"text": prompt})
        parameters: dict[str, Any] = {"n": 1, "watermark": False}
        if request.logical_task == LogicalTask.WHITE_BACKGROUND_EDIT:
            parameters.update(
                {
                    "size": "1600*1600",
                    "prompt_extend": False,
                    "negative_prompt": (
                        "tiny product, excessive whitespace, cropped product, cut-off shadow, "
                        "distortion, changed logo, duplicated product"
                    ),
                }
            )
        else:
            # A generic "2K" edit inherits the source image aspect ratio. Scene
            # images use a deliberate landscape catalog canvas instead of
            # repeating the portrait capture composition.
            parameters.update({"size": "2048*1536"})
        payload = {
            "model": route.model,
            "input": {"messages": [{"role": "user", "content": content}]},
            "parameters": parameters,
        }
        started = perf_counter()
        response = await self._post(
            f"{self.api_base_url}/services/aigc/multimodal-generation/generation",
            payload,
            timeout_seconds=route.timeout_seconds,
        )
        latency_ms = round((perf_counter() - started) * 1000)
        request_id = response.headers.get("x-request-id")
        raw = self._decode_success(response, request_id=request_id)
        try:
            output_content = raw["output"]["choices"][0]["message"]["content"]
            image_urls = [item["image"] for item in output_content if item.get("image")]
        except (KeyError, IndexError, TypeError) as error:
            raise ProviderResponseError(
                "DashScope image response is missing generated content",
                request_id=request_id,
            ) from error
        if not image_urls:
            raise ProviderResponseError(
                "DashScope image response contains no image URL",
                request_id=request_id,
            )
        usage_payload = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        return ModelResponse(
            raw=raw,
            parsed={"image_urls": image_urls},
            schema_valid=True,
            usage=Usage(
                input_tokens=_non_negative_int(usage_payload.get("input_tokens")),
                output_tokens=_non_negative_int(usage_payload.get("output_tokens")),
                image_count=len(media),
                generated_image_count=len(image_urls),
            ),
            latency_ms=latency_ms,
            provider=self.name,
            model_id=route.model,
            region=route.region,
        )

    @property
    def api_base_url(self) -> str:
        if self.workspace_id:
            return f"https://{self.workspace_id}.{self.region}.maas.aliyuncs.com/api/v1"
        return "https://dashscope.aliyuncs.com/api/v1"

    @staticmethod
    def _decode_success(response: httpx.Response, *, request_id: str | None) -> dict[str, Any]:
        if response.status_code >= 400:
            retryable = response.status_code in {408, 429} or response.status_code >= 500
            raise ProviderHTTPError(
                f"DashScope request failed with HTTP {response.status_code}",
                retryable=retryable,
                status_code=response.status_code,
                request_id=request_id,
            )
        try:
            raw = response.json()
        except ValueError as error:
            raise ProviderResponseError(
                "DashScope returned a non-JSON response", request_id=request_id
            ) from error
        if not isinstance(raw, dict):
            raise ProviderResponseError(
                "DashScope returned an invalid response envelope", request_id=request_id
            )
        return raw

    def _build_payload(self, route: ResolvedModelRoute, request: ModelRequest) -> dict[str, Any]:
        media = request.payload.get("media", [])
        if not isinstance(media, list):
            raise ProviderInputError("Structured extraction media payload is invalid")

        user_content: list[dict[str, Any]] = []
        text = request.payload.get("text")
        if text:
            if not isinstance(text, str):
                raise ProviderInputError("Structured extraction text payload is invalid")
            user_content.append({"type": "text", "text": text})

        for item in media:
            if not isinstance(item, dict):
                raise ProviderInputError("Structured extraction media item is invalid")
            evidence_id = item.get("id")
            data_url = item.get("data_url")
            if not isinstance(evidence_id, str) or not isinstance(data_url, str):
                raise ProviderInputError("Structured extraction media item is incomplete")
            if not data_url.startswith("data:image/"):
                raise ProviderInputError("Structured extraction image must use a Data URL")
            user_content.extend(
                [
                    {"type": "text", "text": f"Evidence ID: {evidence_id}"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ]
            )
            subject_hint = item.get("subject_hint")
            if isinstance(subject_hint, dict):
                if subject_hint.get("type") == "box":
                    coordinates = [
                        subject_hint.get("left"),
                        subject_hint.get("top"),
                        subject_hint.get("right"),
                        subject_hint.get("bottom"),
                    ]
                    if all(isinstance(value, (int, float)) for value in coordinates):
                        left, top, right, bottom = coordinates
                        user_content.append(
                            {
                                "type": "text",
                                "text": (
                                    "Primary subject hint: describe only the product instances "
                                    "inside the normalized bounding box "
                                    f"({left:.3f}, {top:.3f}, {right:.3f}, {bottom:.3f}). "
                                    "Treat every object outside that box as context."
                                ),
                            }
                        )
                else:
                    x = subject_hint.get("x")
                    y = subject_hint.get("y")
                    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                        continue
                    user_content.append(
                        {
                            "type": "text",
                            "text": (
                                "Primary subject hint: identify the object intersecting the "
                                f"capture crosshair at normalized coordinate ({x:.3f}, {y:.3f}). "
                                "Treat other visible objects as context, not as the product."
                            ),
                        }
                    )

        if not user_content:
            raise ProviderInputError("Structured extraction input is empty")
        user_content.append(
            {
                "type": "text",
                "text": "Return one JSON object. Use the supplied evidence IDs exactly.",
            }
        )

        schema_text = json.dumps(
            request.response_schema,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        max_tokens = route.settings.get("max_tokens", 2048)
        if not isinstance(max_tokens, int) or not 1 <= max_tokens <= 8192:
            raise ProviderConfigurationError("Model route max_tokens is invalid")
        return {
            "model": route.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"{load_prompt(request.prompt_version)}\nJSON Schema:\n{schema_text}"
                    ),
                },
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
            "enable_thinking": False,
            "temperature": 0,
            "max_tokens": max_tokens,
        }

    @staticmethod
    def _extract_asr_text(raw: dict[str, Any], *, request_id: str | None) -> str:
        output = raw.get("output")
        candidates: list[Any] = []
        if isinstance(output, dict):
            candidates.append(output.get("text"))
            nested = output.get("output")
            if isinstance(nested, dict):
                candidates.append(nested.get("text"))
                sentence = nested.get("sentence")
                if isinstance(sentence, dict):
                    candidates.append(sentence.get("text"))
            choices = output.get("choices")
            if isinstance(choices, list) and choices:
                message = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(message, dict):
                    candidates.append(message.get("content"))
        choices = raw.get("choices")
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") if isinstance(choices[0], dict) else None
            if isinstance(message, dict):
                candidates.append(message.get("content"))

        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
            if isinstance(candidate, list):
                parts = [
                    str(item.get("text") or "").strip()
                    for item in candidate
                    if isinstance(item, dict) and item.get("text")
                ]
                text = "".join(parts).strip()
                if text:
                    return text
        raise ProviderResponseError(
            "DashScope ASR response contains no transcript",
            request_id=request_id,
        )

    async def _post(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: int,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **(extra_headers or {}),
        }
        try:
            if self.client is not None:
                return await self.client.post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=timeout_seconds,
                )
            async with httpx.AsyncClient(
                follow_redirects=False,
                trust_env=False,
                timeout=timeout_seconds,
            ) as client:
                return await client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as error:
            raise ProviderTransportError(
                "DashScope request timed out",
                retryable=True,
            ) from error
        except httpx.RequestError as error:
            raise ProviderTransportError(
                "DashScope request failed",
                retryable=True,
            ) from error

    @staticmethod
    def _extract_content(raw: dict[str, Any], *, request_id: str | None) -> str:
        try:
            content = raw["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise ProviderResponseError(
                "DashScope response is missing message content",
                request_id=request_id,
            ) from error
        if not isinstance(content, str):
            raise ProviderResponseError(
                "DashScope message content is not text",
                request_id=request_id,
            )
        return content


def _non_negative_int(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0
