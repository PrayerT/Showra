from __future__ import annotations

import base64
import io
import stat
from pathlib import Path

import httpx
import pytest
from django.core.management import call_command

from providers.jiangsu_registry_identifier_discovery_loader import (
    JiangsuRegistryIdentifierLoaderError,
    load_jiangsu_registry_identifier_discovery_v1,
)
from providers.jiangsu_registry_identifier_discovery_secret_provision import (
    JiangsuRegistryIdentifierSecretProvisionError,
    provision_jiangsu_registry_identifier_discovery_secrets,
)


def _assignments(path: Path) -> dict[str, str]:
    return {
        name: value
        for name, value in (
            line.split("=", 1)
            for line in path.read_text().splitlines()
            if line and not line.startswith("#") and "=" in line
        )
    }


def _provision(tmp_path: Path, *, output: Path | None = None):
    return provision_jiangsu_registry_identifier_discovery_secrets(
        output_path=output or tmp_path / ".env",
        allowed_root=tmp_path,
        receipt_key_id="showra-jiangsu-identifier-receipt",
        receipt_key_version="v1",
    )


def test_identifier_provision_is_atomic_private_distinct_non_echoing_and_loadable(
    tmp_path: Path,
) -> None:
    output = tmp_path / ".env"
    output.write_text(
        "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY=" + "a" * 48 + "\n"
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY=" + "b" * 48 + "\n"
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64="
        + base64.b64encode(b"c" * 32).decode()
        + "\n"
    )
    result = _provision(tmp_path, output=output)
    values = _assignments(output)
    key = values["GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY"]

    assert len(key.encode()) >= 32
    assert key not in {"a" * 48, "b" * 48, "c" * 32}
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert result.secret_values_emitted is False
    assert result.overwritten_existing_variables is False
    assert key not in repr(result)

    def forbidden_network(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("loading a Provider cannot open network")

    with load_jiangsu_registry_identifier_discovery_v1(
        environment=values,
        transport=httpx.MockTransport(forbidden_network),
    ) as loaded:
        assert loaded.receipt_key_id == "showra-jiangsu-identifier-receipt"
        assert loaded.receipt_key_version == "v1"

    frozen = output.read_bytes()
    with pytest.raises(
        JiangsuRegistryIdentifierSecretProvisionError,
        match="JIANGSU_IDENTIFIER_SECRET_VARIABLE_ALREADY_PRESENT",
    ):
        _provision(tmp_path, output=output)
    assert output.read_bytes() == frozen


@pytest.mark.parametrize("outside_target", [False, True])
def test_identifier_provision_rejects_output_symlink(
    tmp_path: Path,
    outside_target: bool,
) -> None:
    real_env = (
        tmp_path.parent / f"{tmp_path.name}-outside.env"
        if outside_target
        else tmp_path / ".env.real"
    )
    real_env.write_text("")
    output_link = tmp_path / ".env"
    output_link.symlink_to(real_env)

    with pytest.raises(
        JiangsuRegistryIdentifierSecretProvisionError,
        match="JIANGSU_IDENTIFIER_SECRET_OUTPUT_SYMLINK_REJECTED",
    ):
        _provision(tmp_path, output=output_link)


def test_identifier_loader_rejects_receipt_key_reuse() -> None:
    shared = "r" * 48
    environment = {
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY": shared,
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_ID": "identifier-key",
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_VERSION": "v1",
        "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY": shared,
    }
    with (
        pytest.raises(JiangsuRegistryIdentifierLoaderError) as captured,
        load_jiangsu_registry_identifier_discovery_v1(environment=environment),
    ):
        pass
    assert captured.value.code == "JIANGSU_IDENTIFIER_RECEIPT_KEY_REUSE_FORBIDDEN"


def test_identifier_provision_write_failure_preserves_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / ".env"
    output.write_text("UNCHANGED=value\n")
    frozen = output.read_bytes()

    def fail_replace(_source: str, _target: Path) -> None:
        raise OSError("synthetic replace failure")

    monkeypatch.setattr(
        "providers.jiangsu_registry_identifier_discovery_secret_provision.os.replace",
        fail_replace,
    )
    with pytest.raises(
        JiangsuRegistryIdentifierSecretProvisionError,
        match="JIANGSU_IDENTIFIER_SECRET_FILE_WRITE_FAILED",
    ):
        _provision(tmp_path, output=output)

    assert output.read_bytes() == frozen
    assert list(tmp_path.glob(".env.jiangsu-identifier-provision.*")) == []


def test_identifier_provision_command_never_echoes_key(
    tmp_path: Path,
    settings,
) -> None:
    settings.REPO_ROOT = tmp_path
    output = tmp_path / ".env.identifier"
    stdout = io.StringIO()
    call_command(
        "provision_jiangsu_registry_identifier_discovery_secrets",
        output=str(output),
        receipt_key_id="showra-jiangsu-identifier-receipt",
        receipt_key_version="v1",
        stdout=stdout,
    )

    values = _assignments(output)
    key = values["GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY"]
    command_output = stdout.getvalue()
    assert key not in command_output
    assert '"secret_values_emitted": false' in command_output
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_runtime_env_whitelists_every_identifier_discovery_setting() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    runtime_env = (repo_root / "scripts" / "growth" / "runtime-env.sh").read_text()
    for name in (
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY",
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_ID",
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_VERSION",
    ):
        assert runtime_env.count(name) >= 3
