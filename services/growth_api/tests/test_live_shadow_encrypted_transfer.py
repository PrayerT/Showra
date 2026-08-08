from __future__ import annotations

import hashlib
import inspect
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from growth_runtime import live_shadow_encrypted_transfer as transfer_module
from growth_runtime.live_shadow_encrypted_transfer import (
    DeterministicNoSocketSearchProviderV1,
    EncryptedSearchTransferRefV1,
    EncryptedTransferError,
    ImmutableEncryptedTransferStoreV1,
    LedgerEncryptedSearchTransferV1,
    LedgerTransferKeyringV1,
    NetworkTransferKeyringV1,
    NoSocketEncryptedSearchNetworkV1,
    SearchExecutionLineageV1,
    SearchResultConsumptionRoute,
    TransferKeyRefV1,
    TransferObjectState,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveSearchExecutionRequestV1,
)


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


@dataclass
class _Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


class _AdvancingClock:
    def __init__(self, value: datetime) -> None:
        self._value = value
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            current = self._value
            self._value += timedelta(microseconds=1)
            return current


@dataclass(frozen=True)
class _Fixture:
    store: ImmutableEncryptedTransferStoreV1
    ledger_keys: LedgerTransferKeyringV1
    network_keys: NetworkTransferKeyringV1
    provider: DeterministicNoSocketSearchProviderV1
    ledger: LedgerEncryptedSearchTransferV1
    network: NoSocketEncryptedSearchNetworkV1
    lineage: SearchExecutionLineageV1
    execution_request: LiveSearchExecutionRequestV1
    clock: _Clock
    receipt_key: bytes


def _key_ref(name: str, *, epoch: int = 7) -> TransferKeyRefV1:
    return TransferKeyRefV1(key_id=name, key_version="v1", revocation_epoch=epoch)


def _fixture(tmp_path: Path) -> _Fixture:
    now = datetime(2026, 8, 7, 12, tzinfo=UTC)
    clock = _Clock(now)
    ledger_request_signing = Ed25519PrivateKey.generate()
    network_request_decryption = X25519PrivateKey.generate()
    ledger_result_decryption = X25519PrivateKey.generate()
    network_result_signing = Ed25519PrivateKey.generate()
    ledger_signing_ref = _key_ref("ledger-request-signing")
    network_request_ref = _key_ref("network-request-encryption")
    ledger_result_ref = _key_ref("ledger-result-encryption")
    network_result_ref = _key_ref("network-result-signing")
    ledger_keys = LedgerTransferKeyringV1(
        request_signing_key_ref=ledger_signing_ref,
        request_signing_private_key=ledger_request_signing,
        network_request_encryption_key_ref=network_request_ref,
        network_request_encryption_public_key=network_request_decryption.public_key(),
        result_decryption_key_ref=ledger_result_ref,
        result_decryption_private_key=ledger_result_decryption,
        network_result_signing_key_ref=network_result_ref,
        network_result_signing_public_key=network_result_signing.public_key(),
        current_execution_revocation_epoch=7,
    )
    network_keys = NetworkTransferKeyringV1(
        ledger_request_signing_key_ref=ledger_signing_ref,
        ledger_request_signing_public_key=ledger_request_signing.public_key(),
        request_decryption_key_ref=network_request_ref,
        request_decryption_private_key=network_request_decryption,
        result_signing_key_ref=network_result_ref,
        result_signing_private_key=network_result_signing,
        ledger_result_encryption_key_ref=ledger_result_ref,
        ledger_result_encryption_public_key=ledger_result_decryption.public_key(),
        current_execution_revocation_epoch=7,
    )
    query = LiveBuyerEvidenceSearchQueryV1(
        query_id="query-no-socket-one",
        source_ids=("approved-public-source",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-one",
        product_terms=("powder metallurgy gerotor",),
        application_terms=("automotive oil pump",),
        target_account_type_hypothesis="Automotive pump manufacturer",
        published_after=now - timedelta(days=90),
        published_before=now,
        page_size=10,
    )
    execution_request = LiveSearchExecutionRequestV1(
        search_attempt_ref="search-attempt-one",
        provider_binding_ref="provider-binding-no-socket",
        request_nonce=_hash("request-nonce-one"),
        provider_capabilities_hash=_hash("provider-capabilities"),
        query_hash=canonical_sha256(query),
        query=query,
    )
    lineage = SearchExecutionLineageV1(
        organization_id="organization-one",
        study_ref="study-one",
        search_run_ref="search-run-one",
        round_ordinal=1,
        search_attempt_ref=execution_request.search_attempt_ref,
        operation_key="live-search:search-run-one:page:1:attempt:1",
        provider_admission_ref="provider-admission-one",
        provider_admission_hash=_hash("provider-admission"),
        provider_binding_ref=execution_request.provider_binding_ref,
        provider_id="no-socket-search-v1",
        provider_version="conformance-v1",
        provider_capabilities_hash=execution_request.provider_capabilities_hash,
        provider_registry_hash=_hash("provider-registry"),
        source_policy_set_hash=_hash("source-policy-set"),
        source_policy_hash=_hash("source-policy"),
        network_policy_hash=_hash("network-policy"),
        query_hash=execution_request.query_hash,
        execution_request_hash=canonical_sha256(execution_request),
        request_nonce=execution_request.request_nonce,
        temporal_namespace="showra-live-shadow",
        temporal_workflow_id="live-shadow-study-one-round-one",
        temporal_workflow_run_id="temporal-run-one",
        temporal_activity_id="execute-live-shadow-search-v1",
        dispatch_nonce=_hash("dispatch-nonce-one"),
        network_workload_identity="no-socket-network-worker-v1",
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        revocation_epoch=7,
    )
    receipt_key = b"ephemeral-no-socket-provider-receipt-key-v1"
    provider = DeterministicNoSocketSearchProviderV1(
        provider_id=lineage.provider_id,
        response_receipt_key_id="no-socket-receipt-key",
        response_receipt_key_version="v1",
        response_receipt_hmac_key=receipt_key,
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "encrypted-transfer-store")
    ledger = LedgerEncryptedSearchTransferV1(store=store, keys=ledger_keys, clock=clock)
    network = NoSocketEncryptedSearchNetworkV1(
        store=store,
        keys=network_keys,
        workload_identity=lineage.network_workload_identity,
        provider=provider,
        clock=clock,
    )
    return _Fixture(
        store=store,
        ledger_keys=ledger_keys,
        network_keys=network_keys,
        provider=provider,
        ledger=ledger,
        network=network,
        lineage=lineage,
        execution_request=execution_request,
        clock=clock,
        receipt_key=receipt_key,
    )


def _issue_and_execute(fixture: _Fixture):
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    result_ref = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    return request_ref, result_ref


def test_encrypted_no_socket_zero_hit_success_is_idempotently_committed_and_ref_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("no-socket provider attempted network access")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)

    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    request_blob = fixture.store.read_verified(request_ref)
    assert fixture.lineage.organization_id.encode() not in request_blob
    assert fixture.execution_request.query.product_terms[0].encode() not in request_blob
    assert fixture.receipt_key not in request_blob
    assert fixture.store.state(request_ref.object_ref) is TransferObjectState.STAGED

    result_ref = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    assert fixture.store.state(request_ref.object_ref) is TransferObjectState.TOMBSTONED
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED
    assert fixture.provider.search_call_count == 1

    retry_result = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    assert retry_result == result_ref
    assert fixture.provider.search_call_count == 1

    receipt = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    assert (receipt.raw_hit_count, receipt.accepted_hit_count, receipt.rejected_hit_count) == (
        0,
        0,
        0,
    )
    assert receipt.customer_write_operation_count == 0
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED

    replay = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    assert replay == receipt
    with pytest.raises(EncryptedTransferError, match="TRANSFER_RESULT_ALREADY_CONSUMED"):
        fixture.network.execute(
            expected_lineage=fixture.lineage,
            request_ref=request_ref,
        )


def test_concurrent_network_retry_stages_one_result_and_calls_provider_once(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = tuple(
            executor.map(
                lambda _: fixture.network.execute(
                    expected_lineage=fixture.lineage,
                    request_ref=request_ref,
                ),
                range(16),
            )
        )

    assert len({item.object_ref for item in results}) == 1
    assert len({item.object_hash for item in results}) == 1
    assert fixture.provider.search_call_count == 1


def test_concurrent_ledger_commit_linearizes_one_receipt_with_one_timestamp(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    _request_ref, result_ref = _issue_and_execute(fixture)
    concurrent_ledger = LedgerEncryptedSearchTransferV1(
        store=fixture.store,
        keys=fixture.ledger_keys,
        clock=_AdvancingClock(fixture.clock.value),
    )

    with ThreadPoolExecutor(max_workers=8) as executor:
        receipts = tuple(
            executor.map(
                lambda _: concurrent_ledger.commit_search_result(
                    expected_lineage=fixture.lineage,
                    result_ref=result_ref,
                    receipt_verifier=fixture.provider,
                    consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
                ),
                range(16),
            )
        )

    assert len({item.search_receipt_ref for item in receipts}) == 1
    assert len({item.committed_at for item in receipts}) == 1
    assert len({canonical_sha256(item) for item in receipts}) == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("organization_id", "organization-other"),
        ("study_ref", "study-other"),
        ("search_attempt_ref", "search-attempt-other"),
        ("operation_key", "live-search:other:page:1:attempt:1"),
        ("provider_binding_ref", "provider-binding-other"),
        ("query_hash", _hash("other-query")),
        ("source_policy_hash", _hash("other-source-policy")),
    ],
)
def test_network_rejects_wrong_tenant_attempt_provider_query_or_policy(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    wrong_lineage = fixture.lineage.model_copy(update={field: value})

    with pytest.raises(EncryptedTransferError, match="TRANSFER_NETWORK_LINEAGE_MISMATCH"):
        fixture.network.execute(expected_lineage=wrong_lineage, request_ref=request_ref)
    assert fixture.provider.search_call_count == 0


def test_store_rejects_ciphertext_tamper_before_decryption(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    object_path = (
        tmp_path
        / "encrypted-transfer-store"
        / "staged"
        / request_ref.object_ref.removeprefix("transfer-object:")
    )
    blob = bytearray(object_path.read_bytes())
    blob[len(blob) // 2] ^= 1
    object_path.write_bytes(blob)
    object_path.chmod(0o600)

    with pytest.raises(EncryptedTransferError, match="TRANSFER_OBJECT_HASH_MISMATCH"):
        fixture.network.execute(
            expected_lineage=fixture.lineage,
            request_ref=request_ref,
        )
    assert fixture.provider.search_call_count == 0


def test_forged_object_hash_still_fails_signature_or_aead(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    object_path = (
        tmp_path
        / "encrypted-transfer-store"
        / "staged"
        / request_ref.object_ref.removeprefix("transfer-object:")
    )
    blob = bytearray(object_path.read_bytes())
    blob[-20] ^= 1
    tampered = bytes(blob)
    object_path.write_bytes(tampered)
    object_path.chmod(0o600)
    forged_ref = request_ref.model_copy(
        update={
            "object_hash": f"sha256:{hashlib.sha256(tampered).hexdigest()}",
            "byte_size": len(tampered),
        }
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_(ENVELOPE_INVALID|SIGNATURE_INVALID|AEAD_AUTHENTICATION_FAILED)",
    ):
        fixture.network.execute(
            expected_lineage=fixture.lineage,
            request_ref=forged_ref,
        )
    assert fixture.provider.search_call_count == 0


def test_expired_request_fails_closed_and_gc_tombstones_with_audit(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    fixture.clock.value = fixture.lineage.expires_at

    with pytest.raises(EncryptedTransferError, match="TRANSFER_EXPIRED"):
        fixture.network.execute(
            expected_lineage=fixture.lineage,
            request_ref=request_ref,
        )
    audit = fixture.store.gc_expired(now=fixture.clock.value)
    assert len(audit) == 1
    assert audit[0].object_ref == request_ref.object_ref
    assert audit[0].reason == "TRANSFER_TTL_EXPIRED"
    assert fixture.store.state(request_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_revocation_epoch_and_wrong_signing_key_fail_closed(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    with pytest.raises(ValueError, match="every transfer key ref"):
        NetworkTransferKeyringV1(
            ledger_request_signing_key_ref=(fixture.network_keys.ledger_request_signing_key_ref),
            ledger_request_signing_public_key=(
                fixture.network_keys.ledger_request_signing_public_key
            ),
            request_decryption_key_ref=fixture.network_keys.request_decryption_key_ref,
            request_decryption_private_key=(fixture.network_keys.request_decryption_private_key),
            result_signing_key_ref=fixture.network_keys.result_signing_key_ref,
            result_signing_private_key=fixture.network_keys.result_signing_private_key,
            ledger_result_encryption_key_ref=(
                fixture.network_keys.ledger_result_encryption_key_ref
            ),
            ledger_result_encryption_public_key=(
                fixture.network_keys.ledger_result_encryption_public_key
            ),
            current_execution_revocation_epoch=8,
        )

    wrong_key_network = NoSocketEncryptedSearchNetworkV1(
        store=fixture.store,
        keys=NetworkTransferKeyringV1(
            ledger_request_signing_key_ref=(fixture.network_keys.ledger_request_signing_key_ref),
            ledger_request_signing_public_key=Ed25519PrivateKey.generate().public_key(),
            request_decryption_key_ref=fixture.network_keys.request_decryption_key_ref,
            request_decryption_private_key=fixture.network_keys.request_decryption_private_key,
            result_signing_key_ref=fixture.network_keys.result_signing_key_ref,
            result_signing_private_key=fixture.network_keys.result_signing_private_key,
            ledger_result_encryption_key_ref=(
                fixture.network_keys.ledger_result_encryption_key_ref
            ),
            ledger_result_encryption_public_key=(
                fixture.network_keys.ledger_result_encryption_public_key
            ),
            current_execution_revocation_epoch=7,
        ),
        workload_identity=fixture.lineage.network_workload_identity,
        provider=fixture.provider,
        clock=fixture.clock,
    )
    with pytest.raises(EncryptedTransferError, match="TRANSFER_SIGNATURE_INVALID"):
        wrong_key_network.execute(
            expected_lineage=fixture.lineage,
            request_ref=request_ref,
        )


def test_ledger_keyring_rejects_one_stale_key_ref_before_any_transfer(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    stale_ref = fixture.ledger_keys.result_decryption_key_ref.model_copy(
        update={"revocation_epoch": 6}
    )
    with pytest.raises(ValueError, match="every transfer key ref"):
        LedgerTransferKeyringV1(
            request_signing_key_ref=fixture.ledger_keys.request_signing_key_ref,
            request_signing_private_key=fixture.ledger_keys.request_signing_private_key,
            network_request_encryption_key_ref=(
                fixture.ledger_keys.network_request_encryption_key_ref
            ),
            network_request_encryption_public_key=(
                fixture.ledger_keys.network_request_encryption_public_key
            ),
            result_decryption_key_ref=stale_ref,
            result_decryption_private_key=fixture.ledger_keys.result_decryption_private_key,
            network_result_signing_key_ref=(fixture.ledger_keys.network_result_signing_key_ref),
            network_result_signing_public_key=(
                fixture.ledger_keys.network_result_signing_public_key
            ),
            current_execution_revocation_epoch=7,
        )


def test_post_commit_crash_recovers_same_receipt_without_duplicate_provider_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    _request_ref, result_ref = _issue_and_execute(fixture)
    original_tombstone = fixture.store.tombstone_once
    crashes = 0

    def crash_after_receipt_commit(**_kwargs):
        nonlocal crashes
        crashes += 1
        raise RuntimeError("simulated ledger worker kill after commit")

    monkeypatch.setattr(fixture.store, "tombstone_once", crash_after_receipt_commit)
    with pytest.raises(RuntimeError, match="simulated ledger worker kill"):
        fixture.ledger.commit_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
            receipt_verifier=fixture.provider,
            consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
        )
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED
    assert fixture.provider.search_call_count == 1

    monkeypatch.setattr(fixture.store, "tombstone_once", original_tombstone)
    restarted_ledger = LedgerEncryptedSearchTransferV1(
        store=fixture.store,
        keys=fixture.ledger_keys,
        clock=fixture.clock,
    )
    receipt = restarted_ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    replay = restarted_ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    assert replay == receipt
    assert crashes == 1
    assert fixture.provider.search_call_count == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_network_recovers_result_staged_before_request_tombstone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    original_tombstone = fixture.store.tombstone_once

    def crash_before_request_marker(**_kwargs):
        raise RuntimeError("simulated kill before request tombstone")

    monkeypatch.setattr(fixture.store, "tombstone_once", crash_before_request_marker)
    with pytest.raises(RuntimeError, match="before request tombstone"):
        fixture.network.execute(
            expected_lineage=fixture.lineage,
            request_ref=request_ref,
        )
    assert fixture.provider.search_call_count == 1
    assert fixture.store.state(request_ref.object_ref) is TransferObjectState.STAGED

    monkeypatch.setattr(fixture.store, "tombstone_once", original_tombstone)
    result_ref = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    assert fixture.provider.search_call_count == 1
    assert fixture.store.state(request_ref.object_ref) is TransferObjectState.TOMBSTONED
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED


def test_tombstone_replay_cleans_crash_residue_for_network_and_ledger(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    request_blob = fixture.store.read_verified(request_ref)
    result_ref = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    result_blob = fixture.store.read_verified(result_ref)
    request_residue = (
        tmp_path
        / "encrypted-transfer-store"
        / "staged"
        / request_ref.object_ref.removeprefix("transfer-object:")
    )
    request_residue.write_bytes(request_blob)
    request_residue.chmod(0o600)
    assert request_residue.exists()

    replayed_result = fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )
    assert replayed_result == result_ref
    assert not request_residue.exists()

    receipt = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    result_residue = (
        tmp_path
        / "encrypted-transfer-store"
        / "committed"
        / result_ref.object_ref.removeprefix("transfer-object:")
    )
    result_residue.write_bytes(result_blob)
    result_residue.chmod(0o600)
    assert result_residue.exists()

    replayed_receipt = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    assert replayed_receipt == receipt
    assert not result_residue.exists()


def test_commit_rejects_wrong_tenant_attempt_and_result_substitution(tmp_path: Path) -> None:
    first = _fixture(tmp_path / "one")
    _first_request, first_result = _issue_and_execute(first)
    second = _fixture(tmp_path / "two")
    _second_request, second_result = _issue_and_execute(second)

    wrong_lineage = first.lineage.model_copy(update={"organization_id": "organization-other"})
    with pytest.raises(EncryptedTransferError, match="TRANSFER_RESULT_LINEAGE_MISMATCH"):
        first.ledger.commit_search_result(
            expected_lineage=wrong_lineage,
            result_ref=first_result,
            receipt_verifier=first.provider,
            consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
        )
    substituted_lineage = second_result.lineage.model_copy(
        update={"search_attempt_ref": "search-attempt-substituted"}
    )
    substituted_result = second_result.model_copy(
        update={
            "lineage": substituted_lineage,
            "lineage_hash": canonical_sha256(substituted_lineage),
        }
    )
    with pytest.raises(EncryptedTransferError, match="TRANSFER_RESULT_LINEAGE_MISMATCH"):
        first.ledger.commit_search_result(
            expected_lineage=first.lineage,
            result_ref=substituted_result,
            receipt_verifier=first.provider,
            consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
        )


def test_store_rejects_wide_root_path_traversal_symlink_and_immutable_conflict(
    tmp_path: Path,
) -> None:
    with pytest.raises(EncryptedTransferError, match="TRANSFER_STORE_ROOT_TOO_BROAD"):
        ImmutableEncryptedTransferStoreV1(root="/")
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "secure-store")
    with pytest.raises(EncryptedTransferError, match="TRANSFER_OBJECT_REF_INVALID"):
        store.stage_once(object_ref="transfer-object:../../escape", blob=b"ciphertext")

    object_ref = f"transfer-object:{'a' * 64}"
    staged_path = tmp_path / "secure-store" / "staged" / ("a" * 64)
    staged_path.symlink_to(tmp_path / "outside")
    with pytest.raises(EncryptedTransferError, match="TRANSFER_OBJECT_OPEN_FAILED"):
        store.stage_once(object_ref=object_ref, blob=b"ciphertext")

    staged_path.unlink()
    store.stage_once(object_ref=object_ref, blob=b"ciphertext")
    with pytest.raises(EncryptedTransferError, match="TRANSFER_IMMUTABLE_PUT_CONFLICT"):
        store.stage_once(object_ref=object_ref, blob=b"different")


def test_private_keys_are_injected_redacted_and_module_has_no_db_or_socket_import(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    assert "PrivateKey" not in repr(fixture.ledger_keys)
    assert "PrivateKey" not in repr(fixture.network_keys)
    assert "<redacted>" in repr(fixture.provider)
    assert "<redacted>" in repr(fixture.store)
    source = inspect.getsource(transfer_module)
    assert "import socket" not in source
    assert "django.db" not in source
    assert "httpx" not in source
    assert "import requests" not in source
    assert "showra-live-shadow-in-memory-transfer-key" not in source


def test_transfer_ref_rejects_path_like_object_reference(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    payload = request_ref.model_dump(mode="python")
    payload["object_ref"] = "transfer-object:../bad"
    with pytest.raises(ValueError):
        EncryptedSearchTransferRefV1.model_validate(payload)
