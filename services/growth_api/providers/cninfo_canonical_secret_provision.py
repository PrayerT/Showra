"""Local, non-echoing provisioner for canonical CNInfo exact-op secrets."""

from __future__ import annotations

import base64
import os
import re
import secrets
import stat
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")
_VARIABLE_NAMES = (
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64",
    "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID",
    "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION",
    "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH",
)
_MAX_EXISTING_ENV_BYTES = 2_000_000


class CninfoCanonicalSecretProvisionError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class CninfoCanonicalSecretProvisionResult:
    output_path: str
    variable_names: tuple[str, ...]
    file_mode: str = "0600"
    overwritten_existing_variables: bool = False
    secret_values_emitted: bool = False


def _fail(code: str) -> None:
    raise CninfoCanonicalSecretProvisionError(code)


def _write_all(file_descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(file_descriptor, content[offset:])
        if written < 1:
            _fail("CNINFO_CANONICAL_SECRET_FILE_WRITE_FAILED")
        offset += written


def provision_cninfo_canonical_exact_search_secrets(
    *,
    output_path: Path,
    allowed_root: Path,
    locator_key_id: str,
    locator_key_version: str,
    locator_rotation_epoch: int,
) -> CninfoCanonicalSecretProvisionResult:
    """Atomically append seven generated values without returning any value."""

    root = allowed_root.resolve(strict=True)
    output = output_path.resolve(strict=False)
    if output.parent != root or not output.name.startswith(".env"):
        _fail("CNINFO_CANONICAL_SECRET_OUTPUT_PATH_REJECTED")
    if output.is_symlink():
        _fail("CNINFO_CANONICAL_SECRET_OUTPUT_SYMLINK_REJECTED")
    if not _IDENTIFIER.fullmatch(locator_key_id) or not _IDENTIFIER.fullmatch(locator_key_version):
        _fail("CNINFO_CANONICAL_SECRET_METADATA_INVALID")
    if (
        not isinstance(locator_rotation_epoch, int)
        or isinstance(locator_rotation_epoch, bool)
        or locator_rotation_epoch < 1
    ):
        _fail("CNINFO_CANONICAL_SECRET_METADATA_INVALID")

    existing = b""
    if output.exists():
        file_stat = output.stat()
        if not stat.S_ISREG(file_stat.st_mode):
            _fail("CNINFO_CANONICAL_SECRET_OUTPUT_NOT_REGULAR")
        if file_stat.st_size > _MAX_EXISTING_ENV_BYTES:
            _fail("CNINFO_CANONICAL_SECRET_OUTPUT_TOO_LARGE")
        existing = output.read_bytes()
    try:
        existing_text = existing.decode("utf-8")
    except UnicodeDecodeError:
        _fail("CNINFO_CANONICAL_SECRET_OUTPUT_ENCODING_INVALID")
    existing_names = {
        match.group(1)
        for match in re.finditer(
            r"(?m)^([A-Za-z_][A-Za-z0-9_]*)=",
            existing_text,
        )
    }
    if existing_names.intersection(_VARIABLE_NAMES):
        _fail("CNINFO_CANONICAL_SECRET_VARIABLE_ALREADY_PRESENT")

    generated = {
        "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY": base64.urlsafe_b64encode(
            secrets.token_bytes(48)
        ).decode("ascii"),
        "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY": base64.urlsafe_b64encode(
            secrets.token_bytes(48)
        ).decode("ascii"),
        "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY": base64.urlsafe_b64encode(
            secrets.token_bytes(48)
        ).decode("ascii"),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": base64.b64encode(
            secrets.token_bytes(32)
        ).decode("ascii"),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID": locator_key_id,
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION": locator_key_version,
        "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH": str(locator_rotation_epoch),
    }
    generated_secret_values = tuple(generated[name] for name in _VARIABLE_NAMES[:4])
    if len(set(generated_secret_values)) != len(generated_secret_values):
        _fail("CNINFO_CANONICAL_SECRET_GENERATOR_COLLISION")
    separator = b"" if not existing or existing.endswith(b"\n") else b"\n"
    block = (
        "# Canonical CNInfo exact Search (generated locally; do not commit)\n"
        + "".join(f"{name}={generated[name]}\n" for name in _VARIABLE_NAMES)
    ).encode("utf-8")
    content = existing + separator + block

    temporary_path: str | None = None
    file_descriptor: int | None = None
    try:
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=".env.cninfo-provision.",
            dir=root,
        )
        os.fchmod(file_descriptor, 0o600)
        _write_all(file_descriptor, content)
        os.fsync(file_descriptor)
        os.close(file_descriptor)
        file_descriptor = None
        os.replace(temporary_path, output)
        temporary_path = None
        os.chmod(output, 0o600)
    except CninfoCanonicalSecretProvisionError:
        raise
    except OSError as error:
        raise CninfoCanonicalSecretProvisionError(
            "CNINFO_CANONICAL_SECRET_FILE_WRITE_FAILED"
        ) from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temporary_path)

    return CninfoCanonicalSecretProvisionResult(
        output_path=str(output),
        variable_names=_VARIABLE_NAMES,
    )


__all__ = [
    "CninfoCanonicalSecretProvisionError",
    "CninfoCanonicalSecretProvisionResult",
    "provision_cninfo_canonical_exact_search_secrets",
]
