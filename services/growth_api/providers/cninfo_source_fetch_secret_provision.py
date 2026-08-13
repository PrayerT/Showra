"""Non-echoing local provisioner for canonical CNInfo SourceFetch V2."""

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
    "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_REF",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_ID",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_VERSION",
    "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_REVOCATION_EPOCH",
    "GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT",
)
_EXISTING_SECRET_NAMES = (
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64",
)
_MAX_EXISTING_ENV_BYTES = 2_000_000


class CninfoSourceFetchSecretProvisionError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class CninfoSourceFetchSecretProvisionResult:
    output_path: str
    transfer_root: str
    variable_names: tuple[str, ...]
    env_file_mode: str = "0600"
    transfer_root_mode: str = "0700"
    overwritten_existing_variables: bool = False
    secret_values_emitted: bool = False


def _fail(code: str) -> None:
    raise CninfoSourceFetchSecretProvisionError(code)


def _write_all(file_descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(file_descriptor, content[offset:])
        if written < 1:
            _fail("CNINFO_SOURCE_FETCH_SECRET_FILE_WRITE_FAILED")
        offset += written


def _env_values(existing_text: str) -> dict[str, str]:
    return {
        match.group(1): match.group(2)
        for match in re.finditer(
            r"(?m)^([A-Za-z_][A-Za-z0-9_]*)=(.*)$",
            existing_text,
        )
    }


def provision_cninfo_canonical_source_fetch_secrets(
    *,
    output_path: Path,
    allowed_root: Path,
    transfer_root: Path,
    admission_issuer_ref: str,
    admission_key_id: str,
    admission_key_version: str,
    admission_revocation_epoch: int,
) -> CninfoSourceFetchSecretProvisionResult:
    """Append seven durable settings atomically without returning key values."""

    root = allowed_root.resolve(strict=True)
    raw_output = output_path.absolute()
    raw_transfer = transfer_root.absolute()
    if raw_output.is_symlink():
        _fail("CNINFO_SOURCE_FETCH_SECRET_OUTPUT_SYMLINK_REJECTED")
    try:
        transfer_relative = raw_transfer.relative_to(root)
    except ValueError:
        _fail("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_REJECTED")
    cursor = root
    for part in transfer_relative.parts:
        cursor /= part
        if cursor.is_symlink():
            _fail("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_REJECTED")
    output = raw_output.resolve(strict=False)
    transfer = raw_transfer.resolve(strict=False)
    if output.parent != root or not output.name.startswith(".env"):
        _fail("CNINFO_SOURCE_FETCH_SECRET_OUTPUT_PATH_REJECTED")
    if (
        transfer == root
        or not transfer.is_relative_to(root)
        or transfer.name in {"", ".", ".."}
        or transfer.is_symlink()
    ):
        _fail("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_REJECTED")
    if any(
        _IDENTIFIER.fullmatch(value) is None
        for value in (
            admission_issuer_ref,
            admission_key_id,
            admission_key_version,
        )
    ):
        _fail("CNINFO_SOURCE_FETCH_SECRET_METADATA_INVALID")
    if (
        not isinstance(admission_revocation_epoch, int)
        or isinstance(admission_revocation_epoch, bool)
        or admission_revocation_epoch < 1
    ):
        _fail("CNINFO_SOURCE_FETCH_SECRET_METADATA_INVALID")

    existing = b""
    if output.exists():
        file_stat = output.stat()
        if not stat.S_ISREG(file_stat.st_mode):
            _fail("CNINFO_SOURCE_FETCH_SECRET_OUTPUT_NOT_REGULAR")
        if file_stat.st_size > _MAX_EXISTING_ENV_BYTES:
            _fail("CNINFO_SOURCE_FETCH_SECRET_OUTPUT_TOO_LARGE")
        existing = output.read_bytes()
    try:
        existing_text = existing.decode("utf-8")
    except UnicodeDecodeError:
        _fail("CNINFO_SOURCE_FETCH_SECRET_OUTPUT_ENCODING_INVALID")
    existing_values = _env_values(existing_text)
    if set(existing_values).intersection(_VARIABLE_NAMES):
        _fail("CNINFO_SOURCE_FETCH_SECRET_VARIABLE_ALREADY_PRESENT")

    fetch_receipt_key = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii")
    admission_key = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode("ascii")
    forbidden_values = {
        existing_values[name] for name in _EXISTING_SECRET_NAMES if existing_values.get(name)
    }
    if (
        fetch_receipt_key == admission_key
        or fetch_receipt_key in forbidden_values
        or admission_key in forbidden_values
    ):
        _fail("CNINFO_SOURCE_FETCH_SECRET_GENERATOR_COLLISION")
    generated = {
        "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY": fetch_receipt_key,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY": admission_key,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_REF": admission_issuer_ref,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_ID": admission_key_id,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_VERSION": admission_key_version,
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_REVOCATION_EPOCH": str(admission_revocation_epoch),
        "GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT": str(transfer),
    }
    separator = b"" if not existing or existing.endswith(b"\n") else b"\n"
    block = (
        "# Canonical CNInfo SourceFetch V2 (generated locally; do not commit)\n"
        + "".join(f"{name}={generated[name]}\n" for name in _VARIABLE_NAMES)
    ).encode("utf-8")
    content = existing + separator + block

    created_transfer = False
    env_replaced = False
    temporary_path: str | None = None
    file_descriptor: int | None = None
    try:
        if transfer.exists():
            mode = stat.S_IMODE(transfer.stat().st_mode)
            if not transfer.is_dir() or mode & 0o077:
                _fail("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_REJECTED")
        else:
            transfer.mkdir(mode=0o700, parents=True, exist_ok=False)
            os.chmod(transfer, 0o700)
            created_transfer = True
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=".env.cninfo-source-fetch-provision.",
            dir=root,
        )
        os.fchmod(file_descriptor, 0o600)
        _write_all(file_descriptor, content)
        os.fsync(file_descriptor)
        os.close(file_descriptor)
        file_descriptor = None
        os.replace(temporary_path, output)
        temporary_path = None
        env_replaced = True
        os.chmod(output, 0o600)
    except CninfoSourceFetchSecretProvisionError:
        raise
    except OSError as error:
        raise CninfoSourceFetchSecretProvisionError(
            "CNINFO_SOURCE_FETCH_SECRET_FILE_WRITE_FAILED"
        ) from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temporary_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temporary_path)
        if created_transfer and not env_replaced:
            with suppress(OSError):
                transfer.rmdir()

    return CninfoSourceFetchSecretProvisionResult(
        output_path=str(output),
        transfer_root=str(transfer),
        variable_names=_VARIABLE_NAMES,
    )


__all__ = [
    "CninfoSourceFetchSecretProvisionError",
    "CninfoSourceFetchSecretProvisionResult",
    "provision_cninfo_canonical_source_fetch_secrets",
]
