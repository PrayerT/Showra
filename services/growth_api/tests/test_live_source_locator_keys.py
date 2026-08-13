from __future__ import annotations

import base64

import pytest

from growth_runtime.live_source_locator_keys import (
    LiveSourceLocatorKeyConfigurationError,
    load_live_source_locator_keyring_v1,
)


def _environment(key: bytes) -> dict[str, str]:
    return {
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": base64.b64encode(key).decode(),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID": "source-locator-aes-key",
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION": "v1",
        "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH": "1",
    }


def test_locator_key_loader_is_durable_exact_and_redacted() -> None:
    key = bytes(range(32))
    loaded = load_live_source_locator_keyring_v1(environment=_environment(key))

    assert loaded.encryption_key == key
    assert loaded.key_id == "source-locator-aes-key"
    assert loaded.key_version == "v1"
    assert loaded.rotation_epoch == 1
    assert base64.b64encode(key).decode() not in repr(loaded)
    assert key.hex() not in repr(loaded)


@pytest.mark.parametrize(
    ("updates", "code"),
    (
        (
            {"GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": ""},
            "LIVE_SOURCE_LOCATOR_KEY_CONFIGURATION_MISSING",
        ),
        (
            {"GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": "not-base64"},
            "LIVE_SOURCE_LOCATOR_KEY_ENCODING_INVALID",
        ),
        (
            {"GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": base64.b64encode(b"short").decode()},
            "LIVE_SOURCE_LOCATOR_KEY_LENGTH_INVALID",
        ),
        (
            {"GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH": "0"},
            "LIVE_SOURCE_LOCATOR_KEY_METADATA_INVALID",
        ),
    ),
)
def test_locator_key_loader_fails_closed(updates: dict[str, str], code: str) -> None:
    environment = _environment(bytes(range(32)))
    environment.update(updates)

    with pytest.raises(LiveSourceLocatorKeyConfigurationError) as caught:
        load_live_source_locator_keyring_v1(environment=environment)

    assert caught.value.code == code


def test_locator_key_must_be_distinct_from_every_loaded_secret() -> None:
    key = bytes(range(32))
    with pytest.raises(LiveSourceLocatorKeyConfigurationError) as caught:
        load_live_source_locator_keyring_v1(
            environment=_environment(key),
            forbidden_secret_material=(b"other-secret-material-at-least-32", key),
        )

    assert caught.value.code == "LIVE_SOURCE_LOCATOR_KEY_REUSE_FORBIDDEN"
    assert key.hex() not in str(caught.value)
