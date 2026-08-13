"""Non-echoing provisioner for the Jiangsu identifier-discovery receipt key."""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import re
import secrets
import stat
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .jiangsu_registry_identifier_discovery_loader import (
    JIANGSU_IDENTIFIER_RECEIPT_KEY_ENV,
    JIANGSU_IDENTIFIER_RECEIPT_KEY_ID_ENV,
    JIANGSU_IDENTIFIER_RECEIPT_KEY_VERSION_ENV,
)

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")
_VARIABLE_NAMES = (
    JIANGSU_IDENTIFIER_RECEIPT_KEY_ENV,
    JIANGSU_IDENTIFIER_RECEIPT_KEY_ID_ENV,
    JIANGSU_IDENTIFIER_RECEIPT_KEY_VERSION_ENV,
)
_DISTINCT_RAW_SECRET_NAMES = (
    "GROWTH_LIVE_SEARCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY",
    "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY",
)
_LOCATOR_ENCRYPTION_KEY_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"
_MAX_EXISTING_ENV_BYTES = 2_000_000


class JiangsuRegistryIdentifierSecretProvisionError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class JiangsuRegistryIdentifierSecretProvisionResult:
    output_path: str
    variable_names: tuple[str, ...]
    file_mode: str = "0600"
    overwritten_existing_variables: bool = False
    secret_values_emitted: bool = False


def _fail(code: str) -> None:
    raise JiangsuRegistryIdentifierSecretProvisionError(code)


def _write_all(file_descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(file_descriptor, content[offset:])
        if written < 1:
            _fail("JIANGSU_IDENTIFIER_SECRET_FILE_WRITE_FAILED")
        offset += written


def _parse_assignments(content: str) -> dict[str, str]:
    return {
        match.group(1): match.group(2)
        for match in re.finditer(
            r"(?m)^([A-Za-z_][A-Za-z0-9_]*)=([^\r\n]*)$",
            content,
        )
    }


def _forbidden_secret_values(assignments: dict[str, str]) -> tuple[bytes, ...]:
    forbidden = [
        assignments[name].encode("utf-8")
        for name in _DISTINCT_RAW_SECRET_NAMES
        if assignments.get(name)
    ]
    locator = assignments.get(_LOCATOR_ENCRYPTION_KEY_ENV, "")
    if locator:
        try:
            decoded = base64.b64decode(locator, validate=True)
        except (binascii.Error, ValueError):
            decoded = b""
        if decoded:
            forbidden.append(decoded)
    return tuple(forbidden)


def provision_jiangsu_registry_identifier_discovery_secrets(
    *,
    output_path: Path,
    allowed_root: Path,
    receipt_key_id: str,
    receipt_key_version: str,
) -> JiangsuRegistryIdentifierSecretProvisionResult:
    """Atomically append the distinct durable key without returning its value."""

    root = allowed_root.resolve(strict=True)
    raw_output = output_path.absolute()
    if raw_output.is_symlink():
        _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_SYMLINK_REJECTED")
    if raw_output.parent != root or not raw_output.name.startswith(".env"):
        _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_PATH_REJECTED")
    output = raw_output.resolve(strict=False)
    if output.parent != root:
        _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_PATH_REJECTED")
    if not _IDENTIFIER.fullmatch(receipt_key_id) or not _IDENTIFIER.fullmatch(receipt_key_version):
        _fail("JIANGSU_IDENTIFIER_SECRET_METADATA_INVALID")

    existing = b""
    if output.exists():
        file_stat = output.stat()
        if not stat.S_ISREG(file_stat.st_mode):
            _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_NOT_REGULAR")
        if file_stat.st_size > _MAX_EXISTING_ENV_BYTES:
            _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_TOO_LARGE")
        existing = output.read_bytes()
    try:
        existing_text = existing.decode("utf-8")
    except UnicodeDecodeError:
        _fail("JIANGSU_IDENTIFIER_SECRET_OUTPUT_ENCODING_INVALID")
    assignments = _parse_assignments(existing_text)
    if set(assignments).intersection(_VARIABLE_NAMES):
        _fail("JIANGSU_IDENTIFIER_SECRET_VARIABLE_ALREADY_PRESENT")

    forbidden_values = _forbidden_secret_values(assignments)
    generated_key = b""
    while not generated_key or any(
        hmac.compare_digest(generated_key, forbidden) for forbidden in forbidden_values
    ):
        generated_key = base64.urlsafe_b64encode(secrets.token_bytes(48))
    generated = {
        JIANGSU_IDENTIFIER_RECEIPT_KEY_ENV: generated_key.decode("ascii"),
        JIANGSU_IDENTIFIER_RECEIPT_KEY_ID_ENV: receipt_key_id,
        JIANGSU_IDENTIFIER_RECEIPT_KEY_VERSION_ENV: receipt_key_version,
    }
    separator = b"" if not existing or existing.endswith(b"\n") else b"\n"
    block = (
        "# Jiangsu registry identifier discovery (local; do not commit)\n"
        + "".join(f"{name}={generated[name]}\n" for name in _VARIABLE_NAMES)
    ).encode("utf-8")
    content = existing + separator + block

    temporary_path: str | None = None
    file_descriptor: int | None = None
    try:
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=".env.jiangsu-identifier-provision.",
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
    except JiangsuRegistryIdentifierSecretProvisionError:
        raise
    except OSError as error:
        raise JiangsuRegistryIdentifierSecretProvisionError(
            "JIANGSU_IDENTIFIER_SECRET_FILE_WRITE_FAILED"
        ) from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temporary_path)

    return JiangsuRegistryIdentifierSecretProvisionResult(
        output_path=str(output),
        variable_names=_VARIABLE_NAMES,
    )


__all__ = [
    "JiangsuRegistryIdentifierSecretProvisionError",
    "JiangsuRegistryIdentifierSecretProvisionResult",
    "provision_jiangsu_registry_identifier_discovery_secrets",
]
