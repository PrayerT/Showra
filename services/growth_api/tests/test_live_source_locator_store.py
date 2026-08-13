from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from growth_runtime.live_source_locator_store import (
    InMemoryEncryptedSourceLocatorStoreV1,
    SourceLocatorBindingV1,
    SourceLocatorCapabilityV1,
    SourceLocatorStoreError,
    canonicalize_https_source_url,
)


@dataclass
class _Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


def _binding(**changes: object) -> SourceLocatorBindingV1:
    values: dict[str, object] = {
        "organization_id": "organization-one",
        "study_ref": "study-one",
        "search_attempt_ref": "search-attempt-one",
        "search_result_ref": "search-result-one",
        "candidate_ref": "candidate-one",
        "source_ref": "official-source-one",
        "source_ref_document_hash": "sha256:" + "1" * 64,
        "provider_binding_ref": "provider-binding-one",
        "provider_id": "official-public-document-v2",
        "provider_version": "adapter-v2.6.14.2",
        "provider_config_hash": "sha256:" + "2" * 64,
        "source_policy_hash": "sha256:" + "3" * 64,
        "network_policy_hash": "sha256:" + "4" * 64,
        "binding_epoch": 3,
        "binding_generation": 7,
        "revocation_epoch": 2,
        "fetch_attempt_ref": "fetch-attempt-one",
        "audience": "source-fetch-network-worker-v1",
    }
    values.update(changes)
    return SourceLocatorBindingV1(**values)  # type: ignore[arg-type]


def _fixture() -> tuple[
    InMemoryEncryptedSourceLocatorStoreV1,
    _Clock,
    bytes,
]:
    key = bytes(range(32))
    clock = _Clock(datetime(2026, 8, 10, 8, tzinfo=UTC))
    return (
        InMemoryEncryptedSourceLocatorStoreV1(encryption_key=key, clock=clock),
        clock,
        key,
    )


def _assert_safe_error(error: SourceLocatorStoreError) -> None:
    rendered = str(error)
    assert rendered == error.code
    assert "https://" not in rendered
    assert bytes(range(32)).hex() not in rendered


def test_issue_keeps_url_only_in_aes_gcm_object_and_returns_ref_hash() -> None:
    store, _, key = _fixture()
    raw_url = "https://EXAMPLE.com:443/公开/%7ereport.pdf?B=2&a=1"
    canonical_url = "https://example.com/%E5%85%AC%E5%BC%80/%7Ereport.pdf?B=2&a=1"

    capability = store.issue(
        source_url=raw_url,
        binding=_binding(),
        ttl=timedelta(minutes=5),
    )

    assert asdict(capability).keys() == {"locator_ref", "locator_hash"}
    assert raw_url not in repr(capability)
    assert canonical_url not in repr(capability)
    encrypted_object = store._objects[capability.locator_ref]
    persisted_representation = repr(encrypted_object)
    assert raw_url not in persisted_representation
    assert canonical_url not in persisted_representation
    assert canonical_url.encode() not in encrypted_object.ciphertext

    plaintext = AESGCM(key).decrypt(
        encrypted_object.encryption_nonce,
        encrypted_object.ciphertext,
        store._aad(capability.locator_ref),
    )
    payload = json.loads(plaintext)
    assert payload["canonical_url"] == canonical_url
    assert payload["binding"] == _binding().document()
    assert payload["issued_at"] == "2026-08-10T08:00:00Z"
    assert payload["expires_at"] == "2026-08-10T08:05:00Z"
    assert len(payload["capability_nonce"]) >= 32

    assert store.redeem(capability, binding=_binding()) == canonical_url


@pytest.mark.parametrize(
    "source_url",
    [
        "http://example.com/report.pdf",
        "https://user@example.com/report.pdf",
        "https://user:secret@example.com/report.pdf",
        "https://example.com/report.pdf#section",
        "https://example.com:8443/report.pdf",
        "https://localhost/report.pdf",
        "https://api.localhost/report.pdf",
        "https://127.0.0.1/report.pdf",
        "https://10.0.0.1/report.pdf",
        "https://169.254.169.254/latest/meta-data",
        "https://192.0.2.1/report.pdf",
        "https://[::1]/report.pdf",
        "https://[fc00::1]/report.pdf",
        "https://127.1/report.pdf",
        "https://2130706433/report.pdf",
        "https://0x7f.0.0.1/report.pdf",
        "https://example.com/%0d%0aInjected",
    ],
)
def test_url_policy_rejects_unsafe_locators_without_echoing_input(source_url: str) -> None:
    with pytest.raises(SourceLocatorStoreError) as raised:
        canonicalize_https_source_url(source_url)

    assert raised.value.code == "SOURCE_LOCATOR_URL_REJECTED"
    _assert_safe_error(raised.value)
    assert source_url not in str(raised.value)


def test_public_ip_literal_and_explicit_443_are_canonicalized() -> None:
    assert canonicalize_https_source_url("https://8.8.8.8:443/a") == "https://8.8.8.8/a"
    assert (
        canonicalize_https_source_url("https://[2606:4700:4700::1111]:443/a")
        == "https://[2606:4700:4700::1111]/a"
    )


@pytest.mark.parametrize(
    ("field_name", "replacement"),
    [
        ("organization_id", "organization-two"),
        ("study_ref", "study-two"),
        ("search_attempt_ref", "search-attempt-two"),
        ("search_result_ref", "search-result-two"),
        ("candidate_ref", "candidate-two"),
        ("source_ref", "official-source-two"),
        ("source_ref_document_hash", "sha256:" + "5" * 64),
        ("provider_binding_ref", "provider-binding-two"),
        ("provider_id", "different-provider"),
        ("provider_version", "adapter-v3.0.0"),
        ("provider_config_hash", "sha256:" + "6" * 64),
        ("source_policy_hash", "sha256:" + "7" * 64),
        ("network_policy_hash", "sha256:" + "8" * 64),
        ("binding_epoch", 4),
        ("binding_generation", 8),
        ("revocation_epoch", 3),
        ("fetch_attempt_ref", "fetch-attempt-two"),
        ("audience", "different-fetch-worker"),
    ],
)
def test_cross_binding_redemption_fails_closed(
    field_name: str,
    replacement: object,
) -> None:
    store, _, _ = _fixture()
    capability = store.issue(
        source_url="https://example.com/report.pdf",
        binding=_binding(),
        ttl=timedelta(minutes=5),
    )

    with pytest.raises(SourceLocatorStoreError) as raised:
        store.redeem(capability, binding=_binding(**{field_name: replacement}))

    assert raised.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"
    _assert_safe_error(raised.value)
    assert store.redeem(capability, binding=_binding()) == "https://example.com/report.pdf"


def test_successful_redemption_is_atomic_and_one_time() -> None:
    store, _, _ = _fixture()
    capability = store.issue(
        source_url="https://example.com/report.pdf",
        binding=_binding(),
        ttl=timedelta(minutes=5),
    )
    barrier = threading.Barrier(3)
    results: list[str] = []
    errors: list[str] = []

    def redeem() -> None:
        barrier.wait()
        try:
            results.append(store.redeem(capability, binding=_binding()))
        except SourceLocatorStoreError as error:
            errors.append(error.code)

    first = threading.Thread(target=redeem)
    second = threading.Thread(target=redeem)
    first.start()
    second.start()
    barrier.wait()
    first.join()
    second.join()

    assert results == ["https://example.com/report.pdf"]
    assert errors == ["SOURCE_LOCATOR_CAPABILITY_REPLAYED"]

    with pytest.raises(SourceLocatorStoreError) as raised:
        store.redeem(capability, binding=_binding())
    assert raised.value.code == "SOURCE_LOCATOR_CAPABILITY_REPLAYED"


def test_expiry_and_ttl_boundaries_fail_closed() -> None:
    store, clock, _ = _fixture()
    capability = store.issue(
        source_url="https://example.com/report.pdf",
        binding=_binding(),
        ttl=timedelta(minutes=10),
    )
    clock.value += timedelta(minutes=10)

    with pytest.raises(SourceLocatorStoreError) as raised:
        store.redeem(capability, binding=_binding())
    assert raised.value.code == "SOURCE_LOCATOR_CAPABILITY_EXPIRED"
    _assert_safe_error(raised.value)

    for invalid_ttl in (timedelta(0), timedelta(seconds=-1), timedelta(minutes=10, microseconds=1)):
        with pytest.raises(SourceLocatorStoreError) as invalid:
            store.issue(
                source_url="https://example.com/another.pdf",
                binding=_binding(fetch_attempt_ref="fetch-attempt-two"),
                ttl=invalid_ttl,
            )
        assert invalid.value.code == "SOURCE_LOCATOR_TTL_REJECTED"


def test_hash_ciphertext_and_aad_tampering_fail_closed() -> None:
    store, _, _ = _fixture()
    capability = store.issue(
        source_url="https://example.com/report.pdf",
        binding=_binding(),
        ttl=timedelta(minutes=5),
    )
    forged_hash = SourceLocatorCapabilityV1(
        locator_ref=capability.locator_ref,
        locator_hash="sha256:" + "0" * 64,
    )
    with pytest.raises(SourceLocatorStoreError) as hash_error:
        store.redeem(forged_hash, binding=_binding())
    assert hash_error.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"

    encrypted_object = store._objects[capability.locator_ref]
    tampered_ciphertext = encrypted_object.ciphertext[:-1] + bytes(
        [encrypted_object.ciphertext[-1] ^ 1]
    )
    store._objects[capability.locator_ref] = replace(
        encrypted_object,
        ciphertext=tampered_ciphertext,
        object_hash=store._object_hash(
            locator_ref=encrypted_object.locator_ref,
            encryption_nonce=encrypted_object.encryption_nonce,
            ciphertext=tampered_ciphertext,
        ),
    )
    tampered_capability = SourceLocatorCapabilityV1(
        locator_ref=capability.locator_ref,
        locator_hash=store._objects[capability.locator_ref].object_hash,
    )
    with pytest.raises(SourceLocatorStoreError) as ciphertext_error:
        store.redeem(tampered_capability, binding=_binding())
    assert ciphertext_error.value.code == "SOURCE_LOCATOR_CAPABILITY_REJECTED"
    _assert_safe_error(ciphertext_error.value)


def test_key_is_explicit_aes256_only_and_errors_do_not_echo_key() -> None:
    with pytest.raises(TypeError):
        InMemoryEncryptedSourceLocatorStoreV1()  # type: ignore[call-arg]

    key = b"obviously-invalid-key-material"
    with pytest.raises(SourceLocatorStoreError) as raised:
        InMemoryEncryptedSourceLocatorStoreV1(encryption_key=key)
    assert raised.value.code == "SOURCE_LOCATOR_KEY_REJECTED"
    assert key.hex() not in str(raised.value)


@pytest.mark.parametrize(
    ("field_name", "replacement"),
    [
        ("organization_id", "https://example.com/tenant"),
        ("source_ref_document_hash", "sha256:not-a-hash"),
        ("provider_config_hash", "sha256:" + "A" * 64),
        ("binding_epoch", -1),
        ("binding_generation", True),
        ("revocation_epoch", "2"),
    ],
)
def test_binding_rejects_uri_shaped_refs_bad_hashes_and_invalid_epochs(
    field_name: str,
    replacement: object,
) -> None:
    with pytest.raises(SourceLocatorStoreError) as raised:
        _binding(**{field_name: replacement})

    assert raised.value.code == "SOURCE_LOCATOR_BINDING_REJECTED"
    _assert_safe_error(raised.value)
