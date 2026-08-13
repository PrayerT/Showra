from __future__ import annotations

import stat
from pathlib import Path

import httpx
import pytest

from providers.jiangsu_official_registry_loader import (
    JiangsuOfficialRegistryLoaderError,
    load_jiangsu_official_registry_v1,
)
from providers.jiangsu_official_registry_secret_provision import (
    JiangsuRegistrySecretProvisionError,
    provision_jiangsu_registry_secrets,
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


def test_provision_is_atomic_private_non_echoing_and_loadable(tmp_path: Path) -> None:
    output = tmp_path / ".env.registry"
    result = provision_jiangsu_registry_secrets(
        output_path=output,
        allowed_root=tmp_path,
        receipt_key_id="jiangsu-registry-receipt-key",
        receipt_key_version="v1",
    )

    values = _assignments(output)
    key = values["GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY"]
    assert len(key.encode()) >= 32
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert result.secret_values_emitted is False
    assert result.overwritten_existing_variables is False
    assert key not in repr(result)

    def forbidden_network(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("loading a Provider cannot open network")

    with load_jiangsu_official_registry_v1(
        environment=values,
        transport=httpx.MockTransport(forbidden_network),
    ) as loaded:
        assert loaded.receipt_key_id == "jiangsu-registry-receipt-key"
        assert loaded.receipt_key_version == "v1"


def test_provision_refuses_overwrite_and_preserves_existing_file(tmp_path: Path) -> None:
    output = tmp_path / ".env"
    output.write_text("UNCHANGED=value\n")
    provision_jiangsu_registry_secrets(
        output_path=output,
        allowed_root=tmp_path,
        receipt_key_id="jiangsu-registry-receipt-key",
        receipt_key_version="v1",
    )
    first = output.read_bytes()

    with pytest.raises(JiangsuRegistrySecretProvisionError) as captured:
        provision_jiangsu_registry_secrets(
            output_path=output,
            allowed_root=tmp_path,
            receipt_key_id="jiangsu-registry-receipt-key",
            receipt_key_version="v1",
        )
    assert captured.value.code == "JIANGSU_REGISTRY_SECRET_VARIABLE_ALREADY_PRESENT"
    assert output.read_bytes() == first


def test_loader_rejects_short_key_bad_metadata_and_secret_reuse() -> None:
    base = {
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": "x" * 32,
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": "registry-key",
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION": "v1",
    }
    cases = (
        (
            {
                **base,
                "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": "short",
            },
            "JIANGSU_REGISTRY_RECEIPT_KEY_TOO_SHORT",
        ),
        (
            {
                **base,
                "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": "bad id",
            },
            "JIANGSU_REGISTRY_RECEIPT_KEY_METADATA_INVALID",
        ),
        (
            {
                **base,
                "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY": "x" * 32,
            },
            "JIANGSU_REGISTRY_RECEIPT_KEY_REUSE_FORBIDDEN",
        ),
    )
    for environment, expected_code in cases:
        with (
            pytest.raises(JiangsuOfficialRegistryLoaderError) as captured,
            load_jiangsu_official_registry_v1(environment=environment),
        ):
            pass
        assert captured.value.code == expected_code
