"""Non-echoing local provisioner for the Jiangsu registry receipt key."""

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

from .jiangsu_official_registry_loader import (
    JIANGSU_REGISTRY_RECEIPT_KEY_ENV,
    JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV,
    JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV,
)

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")
_VARIABLE_NAMES = (
    JIANGSU_REGISTRY_RECEIPT_KEY_ENV,
    JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV,
    JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV,
)
_DISTINCT_RAW_SECRET_NAMES = (
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
)
_MAX_EXISTING_ENV_BYTES = 2_000_000


class JiangsuRegistrySecretProvisionError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class JiangsuRegistrySecretProvisionResult:
    output_path: str
    variable_names: tuple[str, ...]
    file_mode: str = "0600"
    overwritten_existing_variables: bool = False
    secret_values_emitted: bool = False


def _fail(code: str) -> None:
    raise JiangsuRegistrySecretProvisionError(code)


def _write_all(file_descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(file_descriptor, content[offset:])
        if written < 1:
            _fail("JIANGSU_REGISTRY_SECRET_FILE_WRITE_FAILED")
        offset += written


def _parse_assignments(content: str) -> dict[str, str]:
    return {
        match.group(1): match.group(2)
        for match in re.finditer(
            r"(?m)^([A-Za-z_][A-Za-z0-9_]*)=([^\r\n]*)$",
            content,
        )
    }


def provision_jiangsu_registry_secrets(
    *,
    output_path: Path,
    allowed_root: Path,
    receipt_key_id: str,
    receipt_key_version: str,
) -> JiangsuRegistrySecretProvisionResult:
    """Atomically append a generated key and metadata without returning the key."""

    root = allowed_root.resolve(strict=True)
    output = output_path.resolve(strict=False)
    if output.parent != root or not output.name.startswith(".env"):
        _fail("JIANGSU_REGISTRY_SECRET_OUTPUT_PATH_REJECTED")
    if output.is_symlink():
        _fail("JIANGSU_REGISTRY_SECRET_OUTPUT_SYMLINK_REJECTED")
    if not _IDENTIFIER.fullmatch(receipt_key_id) or not _IDENTIFIER.fullmatch(receipt_key_version):
        _fail("JIANGSU_REGISTRY_SECRET_METADATA_INVALID")

    existing = b""
    if output.exists():
        file_stat = output.stat()
        if not stat.S_ISREG(file_stat.st_mode):
            _fail("JIANGSU_REGISTRY_SECRET_OUTPUT_NOT_REGULAR")
        if file_stat.st_size > _MAX_EXISTING_ENV_BYTES:
            _fail("JIANGSU_REGISTRY_SECRET_OUTPUT_TOO_LARGE")
        existing = output.read_bytes()
    try:
        existing_text = existing.decode("utf-8")
    except UnicodeDecodeError:
        _fail("JIANGSU_REGISTRY_SECRET_OUTPUT_ENCODING_INVALID")
    assignments = _parse_assignments(existing_text)
    if set(assignments).intersection(_VARIABLE_NAMES):
        _fail("JIANGSU_REGISTRY_SECRET_VARIABLE_ALREADY_PRESENT")

    forbidden_values = {
        assignments[name] for name in _DISTINCT_RAW_SECRET_NAMES if assignments.get(name)
    }
    generated_key = ""
    while not generated_key or generated_key in forbidden_values:
        generated_key = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii")
    generated = {
        JIANGSU_REGISTRY_RECEIPT_KEY_ENV: generated_key,
        JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV: receipt_key_id,
        JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV: receipt_key_version,
    }
    separator = b"" if not existing or existing.endswith(b"\n") else b"\n"
    block = (
        "# Jiangsu official-registry exact operation (local; do not commit)\n"
        + "".join(f"{name}={generated[name]}\n" for name in _VARIABLE_NAMES)
    ).encode("utf-8")
    content = existing + separator + block

    temporary_path: str | None = None
    file_descriptor: int | None = None
    try:
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=".env.jiangsu-registry-provision.",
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
    except JiangsuRegistrySecretProvisionError:
        raise
    except OSError as error:
        raise JiangsuRegistrySecretProvisionError(
            "JIANGSU_REGISTRY_SECRET_FILE_WRITE_FAILED"
        ) from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temporary_path)

    return JiangsuRegistrySecretProvisionResult(
        output_path=str(output),
        variable_names=_VARIABLE_NAMES,
    )


__all__ = [
    "JiangsuRegistrySecretProvisionError",
    "JiangsuRegistrySecretProvisionResult",
    "provision_jiangsu_registry_secrets",
]
