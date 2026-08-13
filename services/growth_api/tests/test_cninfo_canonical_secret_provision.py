from __future__ import annotations

import base64
import stat

import pytest

from providers.cninfo_canonical_secret_provision import (
    CninfoCanonicalSecretProvisionError,
    provision_cninfo_canonical_exact_search_secrets,
)


def test_provision_is_atomic_private_non_echoing_and_refuses_overwrite(tmp_path) -> None:
    output = tmp_path / ".env"
    output.write_text("EXISTING_SAFE_SETTING=kept\n")
    result = provision_cninfo_canonical_exact_search_secrets(
        output_path=output,
        allowed_root=tmp_path,
        locator_key_id="showra-cninfo-source-locator",
        locator_key_version="v1",
        locator_rotation_epoch=1,
    )

    values = dict(
        line.split("=", 1)
        for line in output.read_text().splitlines()
        if line and not line.startswith("#")
    )
    assert values["EXISTING_SAFE_SETTING"] == "kept"
    assert len(values["GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY"].encode()) >= 32
    assert len(values["GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY"].encode()) >= 32
    assert len(values["GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY"].encode()) >= 32
    assert (
        len(
            base64.b64decode(
                values["GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"],
                validate=True,
            )
        )
        == 32
    )
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert result.secret_values_emitted is False
    assert "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64" in result.variable_names
    secret_names = (
        "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
        "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
        "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64",
    )
    assert all(values[name] not in repr(result) for name in secret_names)

    frozen = output.read_bytes()
    with pytest.raises(
        CninfoCanonicalSecretProvisionError,
        match="CNINFO_CANONICAL_SECRET_VARIABLE_ALREADY_PRESENT",
    ):
        provision_cninfo_canonical_exact_search_secrets(
            output_path=output,
            allowed_root=tmp_path,
            locator_key_id="showra-cninfo-source-locator",
            locator_key_version="v1",
            locator_rotation_epoch=1,
        )
    assert output.read_bytes() == frozen


def test_provision_rejects_path_outside_explicit_root(tmp_path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    with pytest.raises(
        CninfoCanonicalSecretProvisionError,
        match="CNINFO_CANONICAL_SECRET_OUTPUT_PATH_REJECTED",
    ):
        provision_cninfo_canonical_exact_search_secrets(
            output_path=tmp_path / ".env",
            allowed_root=allowed,
            locator_key_id="showra-cninfo-source-locator",
            locator_key_version="v1",
            locator_rotation_epoch=1,
        )
