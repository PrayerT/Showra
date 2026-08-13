from __future__ import annotations

import stat
from pathlib import Path

import pytest

from providers.cninfo_source_fetch_loader import (
    validate_source_fetch_transfer_root_v1,
)
from providers.cninfo_source_fetch_secret_provision import (
    CninfoSourceFetchSecretProvisionError,
    provision_cninfo_canonical_source_fetch_secrets,
)


def _provision(tmp_path: Path, *, output: Path | None = None, transfer: Path | None = None):
    return provision_cninfo_canonical_source_fetch_secrets(
        output_path=output or tmp_path / ".env",
        allowed_root=tmp_path,
        transfer_root=transfer or tmp_path / ".data" / "source-fetch-v2",
        admission_issuer_ref="canonical-source-fetch-authority",
        admission_key_id="canonical-source-fetch-admission-key",
        admission_key_version="v1",
        admission_revocation_epoch=1,
    )


def test_source_fetch_provision_is_private_non_echoing_persistent_and_no_overwrite(
    tmp_path,
) -> None:
    output = tmp_path / ".env"
    output.write_text("GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY=" + "a" * 40 + "\n")
    result = _provision(tmp_path, output=output)
    values = dict(
        line.split("=", 1)
        for line in output.read_text().splitlines()
        if line and not line.startswith("#")
    )
    transfer = Path(values["GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT"])
    assert transfer == tmp_path / ".data" / "source-fetch-v2"
    assert transfer.is_dir()
    assert stat.S_IMODE(transfer.stat().st_mode) == 0o700
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert len(values["GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY"]) >= 32
    assert len(values["GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY"]) >= 32
    assert result.secret_values_emitted is False
    assert all(
        values[name] not in repr(result)
        for name in (
            "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY",
            "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY",
        )
    )
    assert validate_source_fetch_transfer_root_v1(environment=values) == transfer

    frozen = output.read_bytes()
    with pytest.raises(
        CninfoSourceFetchSecretProvisionError,
        match="CNINFO_SOURCE_FETCH_SECRET_VARIABLE_ALREADY_PRESENT",
    ):
        _provision(tmp_path, output=output)
    assert output.read_bytes() == frozen


def test_source_fetch_provision_rejects_output_and_transfer_symlinks(tmp_path) -> None:
    real_env = tmp_path / ".env.real"
    real_env.write_text("")
    output_link = tmp_path / ".env"
    output_link.symlink_to(real_env)
    with pytest.raises(
        CninfoSourceFetchSecretProvisionError,
        match="CNINFO_SOURCE_FETCH_SECRET_OUTPUT_SYMLINK_REJECTED",
    ):
        _provision(tmp_path, output=output_link)

    output_link.unlink()
    outside = tmp_path.parent / f"{tmp_path.name}-outside-transfer"
    outside.mkdir(mode=0o700)
    transfer_link = tmp_path / "transfer-link"
    transfer_link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(
        CninfoSourceFetchSecretProvisionError,
        match="CNINFO_SOURCE_FETCH_TRANSFER_ROOT_REJECTED",
    ):
        _provision(tmp_path, transfer=transfer_link)


def test_runtime_env_whitelists_every_source_fetch_setting() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    runtime_env = (repo_root / "scripts" / "growth" / "runtime-env.sh").read_text()
    for name in (
        "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_HMAC_KEY",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_ISSUER_REF",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_ID",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_KEY_VERSION",
        "GROWTH_LIVE_SOURCE_FETCH_ADMISSION_REVOCATION_EPOCH",
        "GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT",
    ):
        assert runtime_env.count(name) >= 3
