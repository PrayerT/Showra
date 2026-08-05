import base64
import hashlib
from collections.abc import Iterable
from typing import Any

from django.conf import settings

from domains.ai.providers.base import ProviderConfigurationError, ProviderInputError
from domains.assets.storage.local import resolve_private_path
from domains.capture.models import CaptureMedia

SUPPORTED_IMAGE_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
SUPPORTED_AUDIO_MIME_TYPES = {
    "audio/mpeg",
    "audio/mp4",
    "audio/wav",
    "audio/x-m4a",
}


def _has_valid_signature(data: bytes, mime_type: str) -> bool:
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def prepare_image_inputs(media_items: Iterable[CaptureMedia]) -> list[dict[str, Any]]:
    if settings.SHOWRA_STORAGE_BACKEND != "local":
        raise ProviderConfigurationError(
            "Structured extraction currently supports local storage only"
        )

    prepared: list[dict[str, Any]] = []
    for media in media_items:
        if media.media_type != "IMAGE":
            continue
        if not media.upload_completed:
            raise ProviderInputError("Capture image upload is incomplete")
        if media.mime_type not in SUPPORTED_IMAGE_MIME_TYPES:
            raise ProviderInputError("Capture image MIME type is not supported")

        try:
            path = resolve_private_path(media.storage_key)
        except ValueError as error:
            raise ProviderInputError("Capture image storage key is invalid") from error
        if not path.is_file():
            raise ProviderInputError("Capture image is missing from private storage")
        size = path.stat().st_size
        if size == 0 or size > settings.SHOWRA_MODEL_IMAGE_MAX_BYTES:
            raise ProviderInputError("Capture image size is outside the model input limit")

        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != media.checksum:
            raise ProviderInputError("Capture image checksum does not match")
        if not _has_valid_signature(data, media.mime_type):
            raise ProviderInputError("Capture image content does not match its MIME type")

        encoded = base64.b64encode(data).decode("ascii")
        item: dict[str, Any] = {
            "id": str(media.id),
            "mime_type": media.mime_type,
            "data_url": f"data:{media.mime_type};base64,{encoded}",
        }
        subject_hint = getattr(media, "metadata", {}).get("subject_hint")
        if isinstance(subject_hint, dict):
            item["subject_hint"] = subject_hint
        prepared.append(item)

    if not prepared:
        raise ProviderInputError("Structured extraction requires at least one supported image")
    return prepared


def prepare_audio_input(media: CaptureMedia) -> dict[str, Any]:
    if settings.SHOWRA_STORAGE_BACKEND != "local":
        raise ProviderConfigurationError(
            "Audio transcription currently supports local storage only"
        )
    if media.media_type != "AUDIO":
        raise ProviderInputError("Audio transcription requires an audio capture")
    if not media.upload_completed:
        raise ProviderInputError("Capture audio upload is incomplete")
    if media.mime_type not in SUPPORTED_AUDIO_MIME_TYPES:
        raise ProviderInputError("Capture audio MIME type is not supported")

    try:
        path = resolve_private_path(media.storage_key)
    except ValueError as error:
        raise ProviderInputError("Capture audio storage key is invalid") from error
    if not path.is_file():
        raise ProviderInputError("Capture audio is missing from private storage")
    size = path.stat().st_size
    if size == 0 or size > settings.SHOWRA_MODEL_AUDIO_MAX_BYTES:
        raise ProviderInputError("Capture audio size is outside the model input limit")

    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != media.checksum:
        raise ProviderInputError("Capture audio checksum does not match")
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "id": str(media.id),
        "mime_type": media.mime_type,
        "data_url": f"data:{media.mime_type};base64,{encoded}",
        "size_bytes": size,
    }
