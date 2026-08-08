from __future__ import annotations

import ast
import hashlib
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from growth_runtime.live_shadow_encrypted_transfer import (
    DeterministicNoSocketSearchProviderV1,
    EncryptedSearchTransferRefV1,
    EncryptedTransferError,
    ImmutableEncryptedTransferStoreV1,
    LedgerEncryptedSearchTransferV1,
    LedgerTransferKeyringV1,
    LedgerVerifiedSearchResultSinkBridgeV1,
    NetworkTransferKeyringV1,
    NoSocketEncryptedSearchNetworkV1,
    SearchExecutionLineageV1,
    SearchResultConsumptionRoute,
    TransferKeyRefV1,
    TransferObjectState,
    VerifiedSearchResultDurableAckV1,
    VerifiedSearchResultSinkIntentV1,
    VerifiedSearchResultSinkWriteV1,
    verified_search_result_durable_ack_hash,
    verified_search_result_sink_ack_claim_hash,
    verified_search_result_sink_idempotency_key,
    verified_search_result_sink_intent_hash,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveSearchExecutionRequestV1,
)

_PRIVATE_PRODUCT_TERM = "private-sink-only-powder-metallurgy-gear"


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


@dataclass
class _Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


@dataclass(frozen=True)
class _Fixture:
    store: ImmutableEncryptedTransferStoreV1
    ledger_keys: LedgerTransferKeyringV1
    provider: DeterministicNoSocketSearchProviderV1
    ledger: LedgerEncryptedSearchTransferV1
    network: NoSocketEncryptedSearchNetworkV1
    lineage: SearchExecutionLineageV1
    execution_request: LiveSearchExecutionRequestV1
    clock: _Clock


def _key_ref(name: str) -> TransferKeyRefV1:
    return TransferKeyRefV1(key_id=name, key_version="v1", revocation_epoch=11)


def _fixture(tmp_path: Path, *, suffix: str = "one") -> _Fixture:
    now = datetime(2026, 8, 7, 16, tzinfo=UTC)
    clock = _Clock(now)
    ledger_request_signing = Ed25519PrivateKey.generate()
    network_request_decryption = X25519PrivateKey.generate()
    ledger_result_decryption = X25519PrivateKey.generate()
    network_result_signing = Ed25519PrivateKey.generate()
    ledger_signing_ref = _key_ref(f"sink-ledger-request-signing-{suffix}")
    network_request_ref = _key_ref(f"sink-network-request-encryption-{suffix}")
    ledger_result_ref = _key_ref(f"sink-ledger-result-encryption-{suffix}")
    network_result_ref = _key_ref(f"sink-network-result-signing-{suffix}")
    ledger_keys = LedgerTransferKeyringV1(
        request_signing_key_ref=ledger_signing_ref,
        request_signing_private_key=ledger_request_signing,
        network_request_encryption_key_ref=network_request_ref,
        network_request_encryption_public_key=network_request_decryption.public_key(),
        result_decryption_key_ref=ledger_result_ref,
        result_decryption_private_key=ledger_result_decryption,
        network_result_signing_key_ref=network_result_ref,
        network_result_signing_public_key=network_result_signing.public_key(),
        current_execution_revocation_epoch=11,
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
        current_execution_revocation_epoch=11,
    )
    query = LiveBuyerEvidenceSearchQueryV1(
        query_id=f"sink-query-{suffix}",
        source_ids=("approved-public-source",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref=f"product-snapshot:sink-{suffix}:v1",
        product_terms=(_PRIVATE_PRODUCT_TERM,),
        application_terms=("automotive oil pump",),
        target_account_type_hypothesis="Automotive pump manufacturer",
        published_after=now - timedelta(days=30),
        published_before=now,
        page_size=5,
    )
    execution_request = LiveSearchExecutionRequestV1(
        search_attempt_ref=f"sink-search-attempt-{suffix}",
        provider_binding_ref=f"sink-provider-binding-{suffix}",
        request_nonce=_hash(f"sink-request-nonce-{suffix}"),
        provider_capabilities_hash=_hash(f"sink-provider-capabilities-{suffix}"),
        query_hash=canonical_sha256(query),
        query=query,
    )
    lineage = SearchExecutionLineageV1(
        organization_id=f"sink-organization-{suffix}",
        study_ref=f"sink-study-{suffix}",
        search_run_ref=f"sink-search-run-{suffix}",
        round_ordinal=1,
        search_attempt_ref=execution_request.search_attempt_ref,
        operation_key=f"sink-operation:{suffix}:attempt:1",
        provider_admission_ref=f"sink-provider-admission-{suffix}",
        provider_admission_hash=_hash(f"sink-provider-admission-{suffix}"),
        provider_binding_ref=execution_request.provider_binding_ref,
        provider_id=f"sink-no-socket-provider-{suffix}",
        provider_version="conformance-v1",
        provider_capabilities_hash=execution_request.provider_capabilities_hash,
        provider_registry_hash=_hash(f"sink-provider-registry-{suffix}"),
        source_policy_set_hash=_hash(f"sink-source-policy-set-{suffix}"),
        source_policy_hash=_hash(f"sink-source-policy-{suffix}"),
        network_policy_hash=_hash(f"sink-network-policy-{suffix}"),
        query_hash=execution_request.query_hash,
        execution_request_hash=canonical_sha256(execution_request),
        request_nonce=execution_request.request_nonce,
        temporal_namespace="showra-slice7b-conformance",
        temporal_workflow_id=f"sink-workflow-{suffix}",
        temporal_workflow_run_id=f"sink-workflow-run-{suffix}",
        temporal_activity_id="slice7b-execute-no-socket-v1",
        dispatch_nonce=_hash(f"sink-dispatch-nonce-{suffix}"),
        network_workload_identity=f"sink-network-worker-{suffix}",
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        revocation_epoch=11,
    )
    provider = DeterministicNoSocketSearchProviderV1(
        provider_id=lineage.provider_id,
        response_receipt_key_id=f"sink-receipt-key-{suffix}",
        response_receipt_key_version="v1",
        response_receipt_hmac_key=(
            f"sink-conformance-hmac-secret-{suffix}-minimum-32-bytes".encode()
        ),
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / f"verified-result-store-{suffix}")
    ledger = LedgerEncryptedSearchTransferV1(
        store=store,
        keys=ledger_keys,
        clock=clock,
    )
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
        provider=provider,
        ledger=ledger,
        network=network,
        lineage=lineage,
        execution_request=execution_request,
        clock=clock,
    )


def _issue_and_execute(fixture: _Fixture) -> EncryptedSearchTransferRefV1:
    request_ref = fixture.ledger.issue_execution_request(
        lineage=fixture.lineage,
        execution_request=fixture.execution_request,
    )
    return fixture.network.execute(
        expected_lineage=fixture.lineage,
        request_ref=request_ref,
    )


class _ImmutableVerifiedResultSink:
    sink_id = "immutable-conformance-result-sink"
    sink_version = "v1"

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        committed_at: datetime,
        fail_after_first_durable_commit: bool = False,
        wrong_provider_response_hash: bool = False,
        wrong_idempotency_key: bool = False,
        clock: _Clock | None = None,
        advance_clock_on_persist: timedelta | None = None,
        persist_entered: Event | None = None,
        persist_release: Event | None = None,
    ) -> None:
        self._store = store
        self._committed_at = committed_at
        self._fail_after_first_durable_commit = fail_after_first_durable_commit
        self._failure_injected = False
        self._wrong_provider_response_hash = wrong_provider_response_hash
        self._wrong_idempotency_key = wrong_idempotency_key
        self._clock = clock
        self._advance_clock_on_persist = advance_clock_on_persist
        self._persist_entered = persist_entered
        self._persist_release = persist_release
        self._records: dict[
            str,
            tuple[str, VerifiedSearchResultDurableAckV1],
        ] = {}
        self.call_count = 0
        self.lookup_count = 0
        self.durable_commit_count = 0
        self.observed_transfer_states: list[TransferObjectState] = []
        self.received_writes: list[VerifiedSearchResultSinkWriteV1] = []
        self.received_lookup_intents: list[VerifiedSearchResultSinkIntentV1] = []

    def persist_verified_result(
        self,
        write: VerifiedSearchResultSinkWriteV1,
    ) -> VerifiedSearchResultDurableAckV1:
        self.call_count += 1
        self.received_writes.append(write)
        self.observed_transfer_states.append(self._store.state(write.transfer_ref.object_ref))
        if self._persist_entered is not None:
            self._persist_entered.set()
        if self._persist_release is not None and not self._persist_release.wait(timeout=10):
            raise RuntimeError("timed out waiting to release fake durable sink")
        if self._advance_clock_on_persist is not None:
            if self._clock is None:
                raise RuntimeError("fake sink clock is required for time advance")
            self._clock.value += self._advance_clock_on_persist
            self._committed_at = self._clock.value
        page = write.verified_result.result_page
        lineage = write.verified_result.lineage
        claim = write.sink_idempotency_key
        write_hash = canonical_sha256(
            {
                "intent": write.sink_intent,
                "result": write.verified_result,
                "transfer": write.transfer_ref,
            }
        )
        existing = self._records.get(claim)
        if existing is not None:
            if existing[0] != write_hash:
                raise RuntimeError("immutable sink write conflict")
            return existing[1]
        ack_data: dict[str, object] = {
            "organization_id": lineage.organization_id,
            "study_ref": lineage.study_ref,
            "search_run_ref": lineage.search_run_ref,
            "search_attempt_ref": lineage.search_attempt_ref,
            "operation_key": lineage.operation_key,
            "provider_id": lineage.provider_id,
            "result_transfer_ref": write.transfer_ref.object_ref,
            "result_transfer_hash": write.transfer_ref.object_hash,
            "result_plaintext_hash": write.transfer_ref.plaintext_hash,
            "result_lineage_hash": write.transfer_ref.lineage_hash,
            "execution_request_hash": write.verified_result.execution_request_hash,
            "provider_response_hash": (
                _hash("wrong-provider-response")
                if self._wrong_provider_response_hash
                else page.provider_response_hash
            ),
            "result_set_hash": page.result_set_hash,
            "raw_hit_count": page.raw_hit_count,
            "accepted_hit_count": page.accepted_hit_count,
            "rejected_hit_count": page.rejected_hit_count,
            "sink_id": self.sink_id,
            "sink_version": self.sink_version,
            "sink_idempotency_key": (
                _hash("wrong-sink-idempotency-key")
                if self._wrong_idempotency_key
                else write.sink_idempotency_key
            ),
            "sink_commit_ref": ("sink-commit:" + claim.removeprefix("sha256:")),
            "sink_committed_at": self._committed_at,
            "durability": "DURABLE",
            "customer_write_operation_count": 0,
        }
        ack = VerifiedSearchResultDurableAckV1(
            **ack_data,
            ack_hash=verified_search_result_durable_ack_hash(ack_data),
        )
        self._records[claim] = (write_hash, ack)
        self.durable_commit_count += 1
        if self._fail_after_first_durable_commit and not self._failure_injected:
            self._failure_injected = True
            raise RuntimeError("simulated process failure after durable sink commit")
        return ack

    def lookup_durable_ack(
        self,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> VerifiedSearchResultDurableAckV1 | None:
        self.lookup_count += 1
        self.received_lookup_intents.append(intent)
        existing = self._records.get(intent.sink_idempotency_key)
        return None if existing is None else existing[1]


def _bridge(
    fixture: _Fixture,
    sink: _ImmutableVerifiedResultSink,
) -> LedgerVerifiedSearchResultSinkBridgeV1:
    return LedgerVerifiedSearchResultSinkBridgeV1(
        store=fixture.store,
        keys=fixture.ledger_keys,
        receipt_verifier=fixture.provider,
        sink=sink,
        clock=fixture.clock,
    )


def test_verified_result_reaches_only_sink_then_ack_drives_tombstone(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )

    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )

    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    assert sink.observed_transfer_states == [TransferObjectState.COMMITTED]
    assert len(sink.received_writes) == 1
    write = sink.received_writes[0]
    assert write.verified_result.result_page.raw_hit_count == 0
    assert write.verified_result.lineage == fixture.lineage
    assert "verified_result=<redacted>" in repr(write)
    assert "sink_intent=<redacted>" in repr(write)
    assert ack.organization_id == fixture.lineage.organization_id
    assert ack.study_ref == fixture.lineage.study_ref
    assert ack.search_run_ref == fixture.lineage.search_run_ref
    assert ack.search_attempt_ref == fixture.lineage.search_attempt_ref
    assert ack.operation_key == fixture.lineage.operation_key
    assert ack.result_transfer_ref == result_ref.object_ref
    assert ack.result_transfer_hash == result_ref.object_hash
    assert ack.execution_request_hash == fixture.lineage.execution_request_hash
    assert ack.provider_response_hash == (
        sink.received_writes[0].verified_result.result_page.provider_response_hash
    )
    assert ack.result_set_hash == (
        sink.received_writes[0].verified_result.result_page.result_set_hash
    )
    assert ack.ack_hash == verified_search_result_durable_ack_hash(ack)
    assert ack.sink_idempotency_key == verified_search_result_sink_idempotency_key(
        lineage=fixture.lineage,
        result_ref=result_ref,
        sink_id=sink.sink_id,
        sink_version=sink.sink_version,
    )
    intent = fixture.store.read_sink_intent(result_ref.object_ref)
    assert intent is not None
    assert intent.result_transfer_hash == result_ref.object_hash
    assert intent.result_lineage_hash == result_ref.lineage_hash
    assert intent.sink_idempotency_key == ack.sink_idempotency_key
    assert intent.sink_version == sink.sink_version
    assert write.sink_intent == intent
    assert intent.intent_hash not in repr(write)
    assert intent.provider_response_hash not in repr(write)
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    marker = fixture.store.read_tombstone(result_ref.object_ref)
    assert marker is not None
    assert marker.acknowledged_hash == ack.ack_hash
    assert marker.reason == "VERIFIED_SINK_DURABLE_ACK"

    contracts_source = (
        Path(__file__).parents[1] / "growth_runtime" / "slice7b_conformance_contracts.py"
    ).read_text()
    workflow_source = (
        Path(__file__).parents[1] / "growth_runtime" / "slice7b_conformance_workflow.py"
    ).read_text()
    assert "FrozenSearchResultPayloadV1" not in contracts_source
    assert "FrozenSearchResultPayloadV1" not in workflow_source
    assert "VerifiedSearchResultSinkWriteV1" not in contracts_source
    assert "VerifiedSearchResultSinkWriteV1" not in workflow_source
    assert "VerifiedSearchResultSinkIntentV1" not in contracts_source
    assert "VerifiedSearchResultSinkIntentV1" not in workflow_source


def test_verified_sink_write_rejects_every_cross_bound_intent_projection(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )

    _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    write = sink.received_writes[0]

    def rewritten_intent(**updates: object) -> VerifiedSearchResultSinkIntentV1:
        intent_data = write.sink_intent.model_dump(
            mode="python",
            exclude={"intent_hash"},
        )
        intent_data.update(updates)
        return VerifiedSearchResultSinkIntentV1(
            **intent_data,
            intent_hash=verified_search_result_sink_intent_hash(intent_data),
        )

    cross_bound_intents = (
        rewritten_intent(organization_id="org-cross-bound"),
        rewritten_intent(study_ref="study-cross-bound"),
        rewritten_intent(search_run_ref="run-cross-bound"),
        rewritten_intent(search_attempt_ref="attempt-cross-bound"),
        rewritten_intent(operation_key="operation-cross-bound"),
        rewritten_intent(provider_id="provider-cross-bound"),
        rewritten_intent(result_transfer_ref="transfer-object:" + "a" * 64),
        rewritten_intent(result_transfer_hash=_hash("cross-bound-transfer")),
        rewritten_intent(result_plaintext_hash=_hash("cross-bound-plaintext")),
        rewritten_intent(result_lineage_hash=_hash("cross-bound-lineage")),
        rewritten_intent(execution_request_hash=_hash("cross-bound-request")),
        rewritten_intent(provider_response_hash=_hash("cross-bound-response")),
        rewritten_intent(result_set_hash=_hash("cross-bound-result-set")),
        rewritten_intent(raw_hit_count=1, rejected_hit_count=1),
        rewritten_intent(sink_id="cross-bound-sink"),
        rewritten_intent(sink_version="cross-bound-version"),
        rewritten_intent(sink_idempotency_key=_hash("cross-bound-idempotency")),
        rewritten_intent(prepared_at=result_ref.created_at - timedelta(microseconds=1)),
        rewritten_intent(prepared_at=result_ref.expires_at),
    )
    for cross_bound_intent in cross_bound_intents:
        with pytest.raises(ValueError, match="crossed transfer lineage"):
            replace(write, sink_intent=cross_bound_intent)

    invalid_hashed_intent = write.sink_intent.model_copy(
        update={"intent_hash": _hash("invalid-intent-hash")}
    )
    with pytest.raises(ValueError, match="invalid frozen DTO"):
        replace(write, sink_intent=invalid_hashed_intent)

    wrong_plaintext_ref = write.transfer_ref.model_copy(
        update={"plaintext_hash": _hash("different-result-plaintext")}
    )
    wrong_idempotency_key = verified_search_result_sink_idempotency_key(
        lineage=write.verified_result.lineage,
        result_ref=wrong_plaintext_ref,
        sink_id=write.sink_id,
        sink_version=write.sink_version,
    )
    wrong_plaintext_intent = rewritten_intent(
        result_plaintext_hash=wrong_plaintext_ref.plaintext_hash,
        sink_idempotency_key=wrong_idempotency_key,
    )
    with pytest.raises(ValueError, match="crossed transfer lineage"):
        replace(
            write,
            transfer_ref=wrong_plaintext_ref,
            sink_intent=wrong_plaintext_intent,
            sink_idempotency_key=wrong_idempotency_key,
        )


def test_failure_after_sink_commit_reconciles_ref_only_after_ttl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        fail_after_first_durable_commit=True,
    )
    bridge = _bridge(fixture, sink)

    with pytest.raises(EncryptedTransferError, match="TRANSFER_VERIFIED_SINK_FAILED"):
        bridge.ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1

    fixture.clock.value = result_ref.expires_at + timedelta(seconds=1)
    assert fixture.store.gc_expired(now=fixture.clock.value) == ()
    restarted_bridge = _bridge(fixture, sink)

    def expired_payload_must_not_be_opened(**_kwargs: object) -> None:
        raise AssertionError("expired payload was decrypted during ref-only reconciliation")

    monkeypatch.setattr(
        restarted_bridge,
        "_open_verified_result",
        expired_payload_must_not_be_opened,
    )
    ack = restarted_bridge.ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert ack.result_transfer_ref == result_ref.object_ref
    assert sink.call_count == 1
    assert sink.lookup_count == 1
    assert sink.durable_commit_count == 1
    assert sink.observed_transfer_states == [TransferObjectState.COMMITTED]
    assert sink.received_lookup_intents[0].sink_idempotency_key == (
        sink.received_writes[0].sink_idempotency_key
    )
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_failure_after_ack_journal_reconciles_without_calling_sink_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    bridge = _bridge(fixture, sink)
    original_write_ack = fixture.store.write_sink_ack_once

    def write_ack_then_fail(**kwargs: object) -> VerifiedSearchResultDurableAckV1:
        original_write_ack(**kwargs)
        raise RuntimeError("simulated process failure after ack journal")

    monkeypatch.setattr(fixture.store, "write_sink_ack_once", write_ack_then_fail)
    with pytest.raises(RuntimeError, match="after ack journal"):
        bridge.ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1

    fixture.clock.value = result_ref.expires_at + timedelta(seconds=1)
    assert fixture.store.gc_expired(now=fixture.clock.value) == ()
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED

    monkeypatch.setattr(fixture.store, "write_sink_ack_once", original_write_ack)
    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    marker = fixture.store.read_tombstone(result_ref.object_ref)
    assert marker is not None
    assert marker.acknowledged_hash == ack.ack_hash


def test_failure_after_tombstone_marker_before_payload_cleanup_is_reconciled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    bridge = _bridge(fixture, sink)
    original_cleanup = fixture.store._cleanup_payload_copies

    def fail_after_marker(_object_ref: str) -> None:
        raise RuntimeError("simulated process failure after tombstone marker")

    monkeypatch.setattr(fixture.store, "_cleanup_payload_copies", fail_after_marker)
    with pytest.raises(RuntimeError, match="after tombstone marker"):
        bridge.ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    committed_residue = (
        fixture.store._root / "committed" / result_ref.object_ref.removeprefix("transfer-object:")
    )
    assert committed_residue.exists()

    monkeypatch.setattr(fixture.store, "_cleanup_payload_copies", original_cleanup)
    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert ack.result_transfer_ref == result_ref.object_ref
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    assert not committed_residue.exists()


def test_wrong_sink_ack_fails_closed_and_retains_committed_result(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        wrong_provider_response_hash=True,
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_VERIFIED_SINK_ACK_CONTENT_MISMATCH",
    ):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED
    claim = verified_search_result_sink_ack_claim_hash(
        lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert fixture.store.read_sink_ack(claim) is None


def test_wrong_sink_idempotency_key_fails_before_ack_journal_or_tombstone(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        wrong_idempotency_key=True,
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_VERIFIED_SINK_ACK_LINEAGE_MISMATCH",
    ):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    claim = verified_search_result_sink_ack_claim_hash(
        lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert fixture.store.read_sink_ack(claim) is None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED


def test_future_sink_ack_fails_before_ack_journal_or_tombstone(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value + timedelta(seconds=1),
    )

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_VERIFIED_SINK_ACK_LINEAGE_MISMATCH",
    ):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    claim = verified_search_result_sink_ack_claim_hash(
        lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert fixture.store.read_sink_ack(claim) is None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED


def test_sink_commit_after_initial_read_uses_fresh_ledger_clock(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    initial_now = fixture.clock.value
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=initial_now,
        clock=fixture.clock,
        advance_clock_on_persist=timedelta(seconds=2),
    )

    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )

    assert ack.sink_committed_at == initial_now + timedelta(seconds=2)
    assert fixture.clock.value == ack.sink_committed_at
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_crash_after_fsynced_intent_retries_same_key_before_ttl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    original_write_intent = fixture.store.write_sink_intent_once

    def write_intent_then_fail(**kwargs: object) -> VerifiedSearchResultSinkIntentV1:
        original_write_intent(**kwargs)
        raise RuntimeError("simulated process failure after sink intent fsync")

    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        write_intent_then_fail,
    )
    with pytest.raises(RuntimeError, match="after sink intent fsync"):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    intent = fixture.store.read_sink_intent(result_ref.object_ref)
    assert intent is not None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED
    assert sink.call_count == 0

    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        original_write_intent,
    )
    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert sink.lookup_count == 1
    assert sink.call_count == 1
    assert sink.received_writes[0].sink_idempotency_key == intent.sink_idempotency_key
    assert ack.sink_idempotency_key == intent.sink_idempotency_key


def test_crash_after_commit_retries_same_intent_and_sink_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    original_commit = fixture.store.commit_once

    def commit_then_fail(transfer_ref: EncryptedSearchTransferRefV1) -> None:
        original_commit(transfer_ref)
        raise RuntimeError("simulated process failure after encrypted commit")

    monkeypatch.setattr(fixture.store, "commit_once", commit_then_fail)
    with pytest.raises(RuntimeError, match="after encrypted commit"):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    intent = fixture.store.read_sink_intent(result_ref.object_ref)
    assert intent is not None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.COMMITTED
    assert sink.call_count == 0

    monkeypatch.setattr(fixture.store, "commit_once", original_commit)
    ack = _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert sink.lookup_count == 1
    assert sink.call_count == 1
    assert ack.sink_idempotency_key == intent.sink_idempotency_key


def test_expired_pending_intent_without_sink_ack_is_retained_and_waits_for_reconciler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    original_write_intent = fixture.store.write_sink_intent_once

    def write_intent_then_fail(**kwargs: object) -> VerifiedSearchResultSinkIntentV1:
        original_write_intent(**kwargs)
        raise RuntimeError("simulated process failure after sink intent fsync")

    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        write_intent_then_fail,
    )
    with pytest.raises(RuntimeError, match="after sink intent fsync"):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        original_write_intent,
    )
    fixture.clock.value = result_ref.expires_at + timedelta(seconds=1)

    assert fixture.store.gc_expired(now=fixture.clock.value) == ()
    restarted_bridge = _bridge(fixture, sink)

    def expired_payload_must_not_be_opened(**_kwargs: object) -> None:
        raise AssertionError("expired payload was decrypted without a durable ack")

    monkeypatch.setattr(
        restarted_bridge,
        "_open_verified_result",
        expired_payload_must_not_be_opened,
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_VERIFIED_SINK_RECONCILIATION_PENDING",
    ):
        restarted_bridge.ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert sink.lookup_count == 1
    assert sink.call_count == 0
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED


def test_sink_version_drift_from_frozen_intent_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    original_sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    original_write_intent = fixture.store.write_sink_intent_once

    def write_intent_then_fail(**kwargs: object) -> VerifiedSearchResultSinkIntentV1:
        original_write_intent(**kwargs)
        raise RuntimeError("simulated process failure after sink intent fsync")

    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        write_intent_then_fail,
    )
    with pytest.raises(RuntimeError, match="after sink intent fsync"):
        _bridge(fixture, original_sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    monkeypatch.setattr(
        fixture.store,
        "write_sink_intent_once",
        original_write_intent,
    )
    replacement_sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    replacement_sink.sink_version = "v2"

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_VERIFIED_SINK_INTENT_MISMATCH",
    ):
        _bridge(fixture, replacement_sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    assert replacement_sink.lookup_count == 0
    assert replacement_sink.call_count == 0
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED


def test_sink_blocking_and_expired_gc_share_object_lock_and_recheck(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    persist_entered = Event()
    persist_release = Event()
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        persist_entered=persist_entered,
        persist_release=persist_release,
    )
    bridge = _bridge(fixture, sink)

    with ThreadPoolExecutor(max_workers=2) as executor:
        bridge_future = executor.submit(
            bridge.ingest_verified_search_result,
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
        assert persist_entered.wait(timeout=5)
        gc_future = executor.submit(
            fixture.store.gc_expired,
            now=result_ref.expires_at + timedelta(seconds=1),
        )
        try:
            with pytest.raises(FutureTimeoutError):
                gc_future.result(timeout=0.1)
        finally:
            persist_release.set()
        ack = bridge_future.result(timeout=5)
        gc_audit = gc_future.result(timeout=5)

    assert ack.result_transfer_ref == result_ref.object_ref
    assert gc_audit == ()
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_two_store_and_bridge_instances_share_flock_and_one_durable_sink_commit(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    persist_entered = Event()
    persist_release = Event()
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        persist_entered=persist_entered,
        persist_release=persist_release,
    )
    second_store = ImmutableEncryptedTransferStoreV1(root=fixture.store._root)
    first_bridge = _bridge(fixture, sink)
    second_bridge = LedgerVerifiedSearchResultSinkBridgeV1(
        store=second_store,
        keys=fixture.ledger_keys,
        receipt_verifier=fixture.provider,
        sink=sink,
        clock=fixture.clock,
    )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(
                first_bridge.ingest_verified_search_result,
                expected_lineage=fixture.lineage,
                result_ref=result_ref,
            )
            assert persist_entered.wait(timeout=5)
            second_future = executor.submit(
                second_bridge.ingest_verified_search_result,
                expected_lineage=fixture.lineage,
                result_ref=result_ref,
            )
            try:
                with pytest.raises(FutureTimeoutError):
                    second_future.result(timeout=0.1)
            finally:
                persist_release.set()
            first_ack = first_future.result(timeout=5)
            second_ack = second_future.result(timeout=5)
    finally:
        second_store.close()

    assert second_ack == first_ack
    assert sink.call_count == 1
    assert sink.durable_commit_count == 1
    assert sink.lookup_count == 0
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_gc_still_collects_expired_committed_object_without_intent_or_ack(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    fixture.store.commit_once(result_ref)
    gc_now = result_ref.expires_at + timedelta(seconds=1)

    audit = fixture.store.gc_expired(now=gc_now)

    assert len(audit) == 1
    assert audit[0].object_ref == result_ref.object_ref
    assert audit[0].previous_state is TransferObjectState.COMMITTED
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED


def test_legacy_commit_requires_explicit_conformance_route_and_cannot_select_production(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)

    with pytest.raises(TypeError, match="consumption_route"):
        fixture.ledger.commit_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
            receipt_verifier=fixture.provider,
        )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_LEGACY_ROUTE_NOT_ALLOWED",
    ):
        fixture.ledger.commit_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
            receipt_verifier=fixture.provider,
            consumption_route=SearchResultConsumptionRoute.VERIFIED_SINK,
        )

    class _UnmarkedReceiptVerifier:
        @staticmethod
        def verify_search_receipt(_page: object) -> bool:
            return True

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_LEGACY_VERIFIER_NOT_CONFORMANCE_ONLY",
    ):
        fixture.ledger.commit_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
            receipt_verifier=_UnmarkedReceiptVerifier(),
            consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
        )
    assert fixture.store.read_consumption_owner(result_ref.object_ref) is None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.STAGED

    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    _bridge(fixture, sink).ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    owner = fixture.store.read_consumption_owner(result_ref.object_ref)
    assert owner is not None
    assert owner.route is SearchResultConsumptionRoute.VERIFIED_SINK


def test_legacy_consumer_call_site_is_isolated_to_no_socket_conformance_adapter() -> None:
    service_root = Path(__file__).parents[1]
    runtime_root = service_root / "growth_runtime"
    definition_path = runtime_root / "live_shadow_encrypted_transfer.py"
    allowed_call_site = runtime_root / "slice7b_conformance_activities.py"
    legacy_call_sites: list[str] = []
    forbidden_consumer_references: list[str] = []

    for source_path in sorted(service_root.rglob("*.py")):
        if service_root / "tests" in source_path.parents:
            continue
        source = source_path.read_text()
        relative = source_path.relative_to(service_root).as_posix()
        if (
            source_path not in {definition_path, allowed_call_site}
            and "LedgerEncryptedSearchTransferV1" in source
        ):
            forbidden_consumer_references.append(relative)
        if (
            source_path not in {definition_path, allowed_call_site}
            and "SearchResultConsumptionRoute.LEGACY_CONFORMANCE" in source
        ):
            forbidden_consumer_references.append(relative)

        tree = ast.parse(source, filename=str(source_path))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "commit_search_result"
            ):
                continue
            route_keywords = tuple(
                keyword for keyword in node.keywords if keyword.arg == "consumption_route"
            )
            if any(
                isinstance(keyword.value, ast.Attribute)
                and keyword.value.attr == "LEGACY_CONFORMANCE"
                for keyword in route_keywords
            ):
                legacy_call_sites.append(relative)

    assert forbidden_consumer_references == []
    assert legacy_call_sites == ["growth_runtime/slice7b_conformance_activities.py"]
    conformance_source = allowed_call_site.read_text()
    assert "NoSocket" in conformance_source
    assert "SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1" in conformance_source


def test_legacy_first_owns_route_and_verified_sink_cannot_replace_it(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )

    receipt = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    owner = fixture.store.read_consumption_owner(result_ref.object_ref)
    assert owner is not None
    assert owner.route is SearchResultConsumptionRoute.LEGACY_CONFORMANCE

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_CONSUMPTION_ROUTE_CONFLICT",
    ):
        _bridge(fixture, sink).ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    replay = fixture.ledger.commit_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
        receipt_verifier=fixture.provider,
        consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
    )
    assert replay == receipt
    assert sink.call_count == 0
    assert fixture.store.read_sink_intent(result_ref.object_ref) is None
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    marker = fixture.store.read_tombstone(result_ref.object_ref)
    assert marker is not None
    assert marker.reason == "LEDGER_COMMITTED"


def test_verified_sink_first_owns_route_and_legacy_cannot_delete_its_state(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
    )
    bridge = _bridge(fixture, sink)

    ack = bridge.ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    owner = fixture.store.read_consumption_owner(result_ref.object_ref)
    intent = fixture.store.read_sink_intent(result_ref.object_ref)
    claim = verified_search_result_sink_ack_claim_hash(
        lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert owner is not None
    assert owner.route is SearchResultConsumptionRoute.VERIFIED_SINK
    assert intent is not None
    assert fixture.store.read_sink_ack(claim) == ack

    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_CONSUMPTION_ROUTE_CONFLICT",
    ):
        fixture.ledger.commit_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
            receipt_verifier=fixture.provider,
            consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
        )
    replay = bridge.ingest_verified_search_result(
        expected_lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert replay == ack
    assert fixture.store.read_sink_intent(result_ref.object_ref) == intent
    assert fixture.store.read_sink_ack(claim) == ack
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    marker = fixture.store.read_tombstone(result_ref.object_ref)
    assert marker is not None
    assert marker.reason == "VERIFIED_SINK_DURABLE_ACK"


def test_two_store_instances_concurrent_cross_route_keep_verified_owner_recoverable(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    result_ref = _issue_and_execute(fixture)
    persist_entered = Event()
    persist_release = Event()
    sink = _ImmutableVerifiedResultSink(
        store=fixture.store,
        committed_at=fixture.clock.value,
        persist_entered=persist_entered,
        persist_release=persist_release,
    )
    second_store = ImmutableEncryptedTransferStoreV1(root=fixture.store._root)
    sink_bridge = _bridge(fixture, sink)
    competing_legacy = LedgerEncryptedSearchTransferV1(
        store=second_store,
        keys=fixture.ledger_keys,
        clock=fixture.clock,
    )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            sink_future = executor.submit(
                sink_bridge.ingest_verified_search_result,
                expected_lineage=fixture.lineage,
                result_ref=result_ref,
            )
            assert persist_entered.wait(timeout=5)
            legacy_future = executor.submit(
                competing_legacy.commit_search_result,
                expected_lineage=fixture.lineage,
                result_ref=result_ref,
                receipt_verifier=fixture.provider,
                consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
            )
            try:
                with pytest.raises(FutureTimeoutError):
                    legacy_future.result(timeout=0.1)
            finally:
                persist_release.set()
            ack = sink_future.result(timeout=5)
            with pytest.raises(
                EncryptedTransferError,
                match="TRANSFER_CONSUMPTION_ROUTE_CONFLICT",
            ):
                legacy_future.result(timeout=5)

        restarted_bridge = LedgerVerifiedSearchResultSinkBridgeV1(
            store=second_store,
            keys=fixture.ledger_keys,
            receipt_verifier=fixture.provider,
            sink=sink,
            clock=fixture.clock,
        )
        replay = restarted_bridge.ingest_verified_search_result(
            expected_lineage=fixture.lineage,
            result_ref=result_ref,
        )
    finally:
        second_store.close()

    owner = fixture.store.read_consumption_owner(result_ref.object_ref)
    claim = verified_search_result_sink_ack_claim_hash(
        lineage=fixture.lineage,
        result_ref=result_ref,
    )
    assert replay == ack
    assert owner is not None
    assert owner.route is SearchResultConsumptionRoute.VERIFIED_SINK
    assert fixture.store.read_sink_intent(result_ref.object_ref) is not None
    assert fixture.store.read_sink_ack(claim) == ack
    assert sink.call_count == 1
    assert fixture.store.state(result_ref.object_ref) is TransferObjectState.TOMBSTONED
    marker = fixture.store.read_tombstone(result_ref.object_ref)
    assert marker is not None
    assert marker.reason == "VERIFIED_SINK_DURABLE_ACK"


def test_substituted_ack_journal_fails_closed_and_retains_result(
    tmp_path: Path,
) -> None:
    first = _fixture(tmp_path / "first", suffix="first")
    first_result = _issue_and_execute(first)
    first.store.commit_once(first_result)
    first_sink = _ImmutableVerifiedResultSink(
        store=first.store,
        committed_at=first.clock.value,
    )

    second = _fixture(tmp_path / "second", suffix="second")
    second_result = _issue_and_execute(second)
    second_sink = _ImmutableVerifiedResultSink(
        store=second.store,
        committed_at=second.clock.value,
    )
    substituted_ack = _bridge(second, second_sink).ingest_verified_search_result(
        expected_lineage=second.lineage,
        result_ref=second_result,
    )
    first_claim = verified_search_result_sink_ack_claim_hash(
        lineage=first.lineage,
        result_ref=first_result,
    )
    with pytest.raises(
        EncryptedTransferError,
        match="TRANSFER_SINK_ACK_CLAIM_MISMATCH",
    ):
        first.store.write_sink_ack_once(
            sink_ack_claim_hash=first_claim,
            ack=substituted_ack,
        )
    assert first_sink.call_count == 0
    assert first.store.state(first_result.object_ref) is TransferObjectState.COMMITTED
