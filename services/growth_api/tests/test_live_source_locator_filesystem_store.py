from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from growth_runtime.live_source_locator_store import (
    FilesystemEncryptedSourceLocatorStoreV1,
    SourceLocatorBindingV1,
    SourceLocatorStoreError,
)

_HASH = "sha256:" + "a" * 64
_FIXED_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _binding(**overrides) -> SourceLocatorBindingV1:
    values = {
        "organization_id": "org-demo",
        "study_ref": "study-demo",
        "search_attempt_ref": "attempt-demo",
        "search_result_ref": "result-demo",
        "candidate_ref": "candidate-demo",
        "source_ref": "source-demo",
        "source_ref_document_hash": _HASH,
        "provider_binding_ref": "provider-binding-demo",
        "provider_id": "provider-demo",
        "provider_version": "v1",
        "provider_config_hash": _HASH,
        "source_policy_hash": _HASH,
        "network_policy_hash": _HASH,
        "binding_epoch": 1,
        "binding_generation": 1,
        "revocation_epoch": 1,
        "fetch_attempt_ref": "fetch-attempt-demo",
        "audience": "source-fetch-worker",
    }
    values.update(overrides)
    return SourceLocatorBindingV1(**values)


def _store(tmp_path, *, clock=None):
    return FilesystemEncryptedSourceLocatorStoreV1(
        directory=str(tmp_path),
        encryption_key=b"K" * 32,
        clock=clock,
    )


def test_issue_and_redeem_round_trip_is_single_use(tmp_path) -> None:
    clock = _Clock(_FIXED_NOW)
    store = _store(tmp_path, clock=clock)
    binding = _binding()
    capability = store.issue(
        source_url="https://example.com/announcement.pdf",
        binding=binding,
        ttl=timedelta(minutes=5),
    )
    assert store.redeem(capability, binding=binding) == "https://example.com/announcement.pdf"
    with pytest.raises(SourceLocatorStoreError, match="SOURCE_LOCATOR_CAPABILITY_REPLAYED"):
        store.redeem(capability, binding=binding)


def test_redeem_requires_exact_binding(tmp_path) -> None:
    store = _store(tmp_path, clock=_Clock(_FIXED_NOW))
    capability = store.issue(
        source_url="https://example.com/announcement.pdf",
        binding=_binding(),
        ttl=timedelta(minutes=5),
    )
    wrong = _binding(search_attempt_ref="attempt-other")
    with pytest.raises(SourceLocatorStoreError, match="SOURCE_LOCATOR_CAPABILITY_REJECTED"):
        store.redeem(capability, binding=wrong)


def test_object_persists_across_store_instances(tmp_path) -> None:
    clock = _Clock(_FIXED_NOW)
    binding = _binding()
    capability = _store(tmp_path, clock=clock).issue(
        source_url="https://example.com/announcement.pdf",
        binding=binding,
        ttl=timedelta(minutes=5),
    )
    reopened = _store(tmp_path, clock=clock)
    assert reopened.redeem(capability, binding=binding) == "https://example.com/announcement.pdf"


def test_expired_locator_is_rejected_and_tombstoned(tmp_path) -> None:
    clock = _Clock(_FIXED_NOW)
    binding = _binding()
    capability = _store(tmp_path, clock=clock).issue(
        source_url="https://example.com/announcement.pdf",
        binding=binding,
        ttl=timedelta(minutes=1),
    )
    clock.now = _FIXED_NOW + timedelta(minutes=2)
    with pytest.raises(SourceLocatorStoreError, match="SOURCE_LOCATOR_CAPABILITY_EXPIRED"):
        _store(tmp_path, clock=clock).redeem(capability, binding=binding)


def test_tampered_object_file_is_rejected(tmp_path) -> None:
    import os

    clock = _Clock(_FIXED_NOW)
    binding = _binding()
    store = _store(tmp_path, clock=clock)
    capability = store.issue(
        source_url="https://example.com/announcement.pdf",
        binding=binding,
        ttl=timedelta(minutes=5),
    )
    object_path = os.path.join(str(tmp_path), "objects", capability.locator_ref.replace(":", "_"))
    with open(object_path, "w", encoding="utf-8") as handle:
        handle.write('{"schema_version": "tampered"}')
    with pytest.raises(SourceLocatorStoreError, match="SOURCE_LOCATOR_CAPABILITY_REJECTED"):
        store.redeem(capability, binding=binding)


def test_gc_expired_tombstones_only_expired_objects(tmp_path) -> None:
    clock = _Clock(_FIXED_NOW)
    binding = _binding()
    store = _store(tmp_path, clock=clock)
    expired = store.issue(
        source_url="https://example.com/a.pdf",
        binding=binding,
        ttl=timedelta(minutes=1),
    )
    fresh = store.issue(
        source_url="https://example.com/b.pdf",
        binding=binding,
        ttl=timedelta(minutes=5),
    )
    clock.now = _FIXED_NOW + timedelta(minutes=2)
    assert store.gc_expired() == 1
    with pytest.raises(SourceLocatorStoreError, match="SOURCE_LOCATOR_CAPABILITY_REPLAYED"):
        store.redeem(expired, binding=binding)
    assert store.redeem(fresh, binding=binding) == "https://example.com/b.pdf"


def test_gc_expired_is_idempotent(tmp_path) -> None:
    clock = _Clock(_FIXED_NOW)
    binding = _binding()
    store = _store(tmp_path, clock=clock)
    store.issue(source_url="https://example.com/a.pdf", binding=binding, ttl=timedelta(minutes=1))
    clock.now = _FIXED_NOW + timedelta(minutes=2)
    assert store.gc_expired() == 1
    assert store.gc_expired() == 0
