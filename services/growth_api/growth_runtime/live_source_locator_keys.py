"""Fail-closed production key loader for encrypted source locators.

The locator key is an encryption secret, not a Provider/Search receipt key and
not a model credential.  Production callers must inject all four metadata
values explicitly.  No default, fixture key, settings fallback, or generated
process key is accepted because a later SourceFetch worker must be able to
redeem locators written by an earlier Search worker.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

_KEY_B64_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"
_KEY_ID_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID"
_KEY_VERSION_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION"
_ROTATION_EPOCH_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH"
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")


class LiveSourceLocatorKeyConfigurationError(RuntimeError):
    """Stable configuration error which never renders secret material."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True, repr=False)
class LiveSourceLocatorKeyringV1:
    key_id: str
    key_version: str
    rotation_epoch: int
    encryption_key: bytes

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(key_id={self.key_id!r}, "
            f"key_version={self.key_version!r}, rotation_epoch={self.rotation_epoch}, "
            "encryption_key=<redacted>)"
        )


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise LiveSourceLocatorKeyConfigurationError(
            "LIVE_SOURCE_LOCATOR_KEY_CONFIGURATION_MISSING"
        )
    return value.strip()


def load_live_source_locator_keyring_v1(
    *,
    environment: Mapping[str, str] | None = None,
    forbidden_secret_material: Sequence[bytes | str] = (),
) -> LiveSourceLocatorKeyringV1:
    """Load one exact 32-byte durable key and its rotation metadata.

    ``forbidden_secret_material`` lets the composition root prove the key is
    distinct from Provider, Search-receipt, model, and API secrets already
    loaded in that process.  Values are compared in constant time and are
    never included in an exception or repr.
    """

    source = os.environ if environment is None else environment
    encoded = _required(source, _KEY_B64_ENV)
    key_id = _required(source, _KEY_ID_ENV)
    key_version = _required(source, _KEY_VERSION_ENV)
    raw_epoch = _required(source, _ROTATION_EPOCH_ENV)
    if not _IDENTIFIER.fullmatch(key_id) or not _IDENTIFIER.fullmatch(key_version):
        raise LiveSourceLocatorKeyConfigurationError("LIVE_SOURCE_LOCATOR_KEY_METADATA_INVALID")
    try:
        rotation_epoch = int(raw_epoch, 10)
    except ValueError:
        raise LiveSourceLocatorKeyConfigurationError(
            "LIVE_SOURCE_LOCATOR_KEY_METADATA_INVALID"
        ) from None
    if str(rotation_epoch) != raw_epoch or rotation_epoch < 1:
        raise LiveSourceLocatorKeyConfigurationError("LIVE_SOURCE_LOCATOR_KEY_METADATA_INVALID")
    try:
        encryption_key = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise LiveSourceLocatorKeyConfigurationError(
            "LIVE_SOURCE_LOCATOR_KEY_ENCODING_INVALID"
        ) from None
    if len(encryption_key) != 32:
        raise LiveSourceLocatorKeyConfigurationError("LIVE_SOURCE_LOCATOR_KEY_LENGTH_INVALID")
    for forbidden in forbidden_secret_material:
        candidate = forbidden.encode() if isinstance(forbidden, str) else forbidden
        if not isinstance(candidate, bytes):
            raise LiveSourceLocatorKeyConfigurationError(
                "LIVE_SOURCE_LOCATOR_DISTINCTNESS_INPUT_INVALID"
            )
        if len(candidate) == len(encryption_key) and hmac.compare_digest(
            candidate,
            encryption_key,
        ):
            raise LiveSourceLocatorKeyConfigurationError("LIVE_SOURCE_LOCATOR_KEY_REUSE_FORBIDDEN")
    return LiveSourceLocatorKeyringV1(
        key_id=key_id,
        key_version=key_version,
        rotation_epoch=rotation_epoch,
        encryption_key=bytes(encryption_key),
    )


__all__ = [
    "LiveSourceLocatorKeyConfigurationError",
    "LiveSourceLocatorKeyringV1",
    "load_live_source_locator_keyring_v1",
]
