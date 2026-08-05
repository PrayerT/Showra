import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.test import override_settings

from domains.ai.media import prepare_image_inputs
from domains.ai.providers.base import ProviderConfigurationError, ProviderInputError
from domains.ai.resources import load_prompt, load_response_schema

PNG_BYTES = b"\x89PNG\r\n\x1a\nshowra-test-image"


def _media(*, storage_key: str, checksum: str, mime_type: str = "image/png"):
    return SimpleNamespace(
        id=uuid4(),
        media_type="IMAGE",
        upload_completed=True,
        mime_type=mime_type,
        storage_key=storage_key,
        checksum=checksum,
        metadata={"subject_hint": {"type": "crosshair", "x": 0.5, "y": 0.5}},
    )


def _write_private(tmp_path, storage_key: str, data: bytes) -> None:
    target = tmp_path / "private" / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def test_model_resources_load_versioned_prompt_and_valid_schema():
    assert "Return JSON" in load_prompt("product_extract/v1")
    schema = load_response_schema()
    assert schema["$schema"].endswith("draft/2020-12/schema")
    assert schema["properties"]["product_identity"]["additionalProperties"] is False


def test_prompt_loader_rejects_path_traversal():
    with pytest.raises(ProviderConfigurationError):
        load_prompt("../../outside")


def test_prepare_image_inputs_validates_and_encodes_private_image(tmp_path):
    storage_key = "org/test/image.png"
    checksum = hashlib.sha256(PNG_BYTES).hexdigest()
    _write_private(tmp_path, storage_key, PNG_BYTES)

    with override_settings(
        MEDIA_ROOT=tmp_path,
        SHOWRA_STORAGE_BACKEND="local",
        SHOWRA_MODEL_IMAGE_MAX_BYTES=1024,
    ):
        prepared = prepare_image_inputs([_media(storage_key=storage_key, checksum=checksum)])

    assert len(prepared) == 1
    assert prepared[0]["data_url"].startswith("data:image/png;base64,")
    assert str(prepared[0]["id"])
    assert prepared[0]["subject_hint"] == {
        "type": "crosshair",
        "x": 0.5,
        "y": 0.5,
    }


def test_prepare_image_inputs_rejects_checksum_mismatch(tmp_path):
    storage_key = "org/test/image.png"
    _write_private(tmp_path, storage_key, PNG_BYTES)

    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_IMAGE_MAX_BYTES=1024,
        ),
        pytest.raises(ProviderInputError, match="checksum"),
    ):
        prepare_image_inputs([_media(storage_key=storage_key, checksum="wrong")])


def test_prepare_image_inputs_rejects_path_traversal(tmp_path):
    with (
        override_settings(
            MEDIA_ROOT=tmp_path,
            SHOWRA_STORAGE_BACKEND="local",
            SHOWRA_MODEL_IMAGE_MAX_BYTES=1024,
        ),
        pytest.raises(ProviderInputError, match="storage key"),
    ):
        prepare_image_inputs([_media(storage_key="../../outside.png", checksum="unused")])


def test_prepare_image_inputs_rejects_non_local_storage():
    with (
        override_settings(SHOWRA_STORAGE_BACKEND="oss"),
        pytest.raises(ProviderConfigurationError, match="local storage"),
    ):
        prepare_image_inputs([])
