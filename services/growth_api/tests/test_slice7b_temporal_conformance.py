from __future__ import annotations

import base64
import hashlib
import json
import socket
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from pydantic import ValidationError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.live_shadow_encrypted_transfer import (
    DeterministicNoSocketSearchProviderV1,
    ImmutableEncryptedTransferStoreV1,
    LedgerEncryptedSearchTransferV1,
    LedgerTransferKeyringV1,
    NetworkTransferKeyringV1,
    NoSocketEncryptedSearchNetworkV1,
    TransferKeyRefV1,
)
from growth_runtime.slice7b_conformance_activities import (
    ConformanceFrozenSearchRequestVaultV1,
    Slice7BLedgerConformanceActivitiesV1,
    Slice7BNetworkConformanceActivitiesV1,
)
from growth_runtime.slice7b_conformance_contracts import (
    Slice7BConformanceWorkflowInputV1,
    Slice7BConformanceWorkflowResultV1,
    Slice7BEncryptedTransferRefV1,
    Slice7BLineageSeedV1,
    Slice7BNoSocketSearchReceiptV1,
    Slice7BSearchExecutionLineageV1,
)
from growth_runtime.slice7b_conformance_names import (
    SLICE7B_COMMIT_ACTIVITY_ID_V1,
    SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1,
    SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
    SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
    SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1,
    SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,
    SLICE7B_NETWORK_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
    assert_slice7b_conformance_names,
)
from growth_runtime.slice7b_conformance_runtime import (
    build_slice7b_conformance_ledger_worker,
    build_slice7b_conformance_network_worker,
    build_slice7b_conformance_workflow_worker,
)
from growth_runtime.slice7b_conformance_workflow import (
    Slice7BEncryptedNoSocketConformanceWorkflowV1,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveSearchExecutionRequestV1,
)

pytestmark = pytest.mark.asyncio

_PRIVATE_PRODUCT_TERM = "confidential-powder-metallurgy-gerotor"
_PRIVATE_ACCOUNT_TYPE = "Confidential automotive pump manufacturer"
_RECEIPT_HMAC_SECRET = b"slice7b-conformance-only-symmetric-hmac-secret-v1"


def _hash(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


@dataclass
class _Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


class _RecordingTransferStore(ImmutableEncryptedTransferStoreV1):
    def __init__(self, *, root: Path) -> None:
        super().__init__(root=root)
        self.staged_blobs: list[bytes] = []

    def stage_once(self, *, object_ref: str, blob: bytes) -> None:
        self.staged_blobs.append(bytes(blob))
        super().stage_once(object_ref=object_ref, blob=blob)


@dataclass(frozen=True)
class _ConformanceFixture:
    store: _RecordingTransferStore
    provider: DeterministicNoSocketSearchProviderV1
    ledger_activities: Slice7BLedgerConformanceActivitiesV1
    network_activities: Slice7BNetworkConformanceActivitiesV1
    request_vault: ConformanceFrozenSearchRequestVaultV1
    run_input: Slice7BConformanceWorkflowInputV1
    execution_request: LiveSearchExecutionRequestV1
    raw_key_material: tuple[bytes, ...]


def _key_ref(name: str) -> TransferKeyRefV1:
    return TransferKeyRefV1(key_id=name, key_version="v1", revocation_epoch=7)


def _private_bytes(key: Ed25519PrivateKey | X25519PrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _public_bytes(key: object) -> bytes:
    return key.public_bytes(  # type: ignore[union-attr]
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def _fixture(
    *,
    tmp_path: Path,
    now: datetime,
    workflow_id: str,
    temporal_namespace: str = "default",
) -> _ConformanceFixture:
    clock = _Clock(now)
    ledger_request_signing = Ed25519PrivateKey.generate()
    network_request_decryption = X25519PrivateKey.generate()
    ledger_result_decryption = X25519PrivateKey.generate()
    network_result_signing = Ed25519PrivateKey.generate()

    ledger_signing_ref = _key_ref("slice7b-ledger-request-signing")
    network_request_ref = _key_ref("slice7b-network-request-encryption")
    ledger_result_ref = _key_ref("slice7b-ledger-result-encryption")
    network_result_ref = _key_ref("slice7b-network-result-signing")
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
        query_id="slice7b-temporal-query-one",
        source_ids=("approved-public-source",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot:private-one:v1",
        product_terms=(_PRIVATE_PRODUCT_TERM,),
        application_terms=("automotive oil pump",),
        target_account_type_hypothesis=_PRIVATE_ACCOUNT_TYPE,
        published_after=now - timedelta(days=30),
        published_before=now,
        page_size=5,
    )
    execution_request = LiveSearchExecutionRequestV1(
        search_attempt_ref="slice7b-search-attempt-one",
        provider_binding_ref="slice7b-provider-binding-no-socket",
        request_nonce=_hash("slice7b-request-nonce"),
        provider_capabilities_hash=_hash("slice7b-provider-capabilities"),
        query_hash=canonical_sha256(query),
        query=query,
    )
    execution_request_hash = canonical_sha256(execution_request)
    frozen_request_ref = "frozen-search-request:" + execution_request_hash.removeprefix("sha256:")
    seed = Slice7BLineageSeedV1(
        organization_id="slice7b-organization-one",
        study_ref="slice7b-study-one",
        search_run_ref="slice7b-search-run-one",
        round_ordinal=1,
        search_attempt_ref=execution_request.search_attempt_ref,
        operation_key="slice7b-live-search:run-one:attempt-one",
        provider_admission_ref="slice7b-provider-admission-one",
        provider_admission_hash=_hash("slice7b-provider-admission"),
        provider_binding_ref=execution_request.provider_binding_ref,
        provider_id="slice7b-no-socket-search-v1",
        provider_version="conformance-v1",
        provider_capabilities_hash=execution_request.provider_capabilities_hash,
        provider_registry_hash=_hash("slice7b-provider-registry"),
        source_policy_set_hash=_hash("slice7b-source-policy-set"),
        source_policy_hash=_hash("slice7b-source-policy"),
        network_policy_hash=_hash("slice7b-network-policy"),
        query_hash=execution_request.query_hash,
        execution_request_hash=execution_request_hash,
        request_nonce=execution_request.request_nonce,
        temporal_namespace=temporal_namespace,
        dispatch_nonce=_hash("slice7b-dispatch-nonce"),
        network_workload_identity="slice7b-no-socket-network-worker-v1",
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        revocation_epoch=7,
    )
    run_input = Slice7BConformanceWorkflowInputV1(
        workflow_id=workflow_id,
        frozen_execution_request_ref=frozen_request_ref,
        execution_request_hash=execution_request_hash,
        lineage_seed=seed,
    )
    provider = DeterministicNoSocketSearchProviderV1(
        provider_id=seed.provider_id,
        response_receipt_key_id="slice7b-conformance-hmac-key",
        response_receipt_key_version="v1",
        response_receipt_hmac_key=_RECEIPT_HMAC_SECRET,
    )
    store = _RecordingTransferStore(root=tmp_path / "slice7b-transfer-store")
    ledger = LedgerEncryptedSearchTransferV1(
        store=store,
        keys=ledger_keys,
        clock=clock,
    )
    network = NoSocketEncryptedSearchNetworkV1(
        store=store,
        keys=network_keys,
        workload_identity=seed.network_workload_identity,
        provider=provider,
        clock=clock,
    )
    vault = ConformanceFrozenSearchRequestVaultV1(requests={frozen_request_ref: execution_request})
    ledger_activities = Slice7BLedgerConformanceActivitiesV1(
        transfer=ledger,
        request_vault=vault,
        receipt_verifier=provider,
        fail_after_receipt_persist_once=True,
    )
    network_activities = Slice7BNetworkConformanceActivitiesV1(
        network=network,
        fail_after_result_stage_once=True,
    )
    raw_key_material = (
        _private_bytes(ledger_request_signing),
        _public_bytes(ledger_request_signing.public_key()),
        _private_bytes(network_request_decryption),
        _public_bytes(network_request_decryption.public_key()),
        _private_bytes(ledger_result_decryption),
        _public_bytes(ledger_result_decryption.public_key()),
        _private_bytes(network_result_signing),
        _public_bytes(network_result_signing.public_key()),
        _RECEIPT_HMAC_SECRET,
    )
    return _ConformanceFixture(
        store=store,
        provider=provider,
        ledger_activities=ledger_activities,
        network_activities=network_activities,
        request_vault=vault,
        run_input=run_input,
        execution_request=execution_request,
        raw_key_material=raw_key_material,
    )


def _scheduled_activity_projection(history: object) -> list[tuple[str, str, str]]:
    return [
        (
            event.activity_task_scheduled_event_attributes.activity_type.name,
            event.activity_task_scheduled_event_attributes.activity_id,
            event.activity_task_scheduled_event_attributes.task_queue.name,
        )
        for event in history.events  # type: ignore[union-attr]
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


def _assert_history_is_ref_only(
    *,
    history: object,
    fixture: _ConformanceFixture,
    result: Slice7BConformanceWorkflowResultV1,
) -> None:
    history_proto = b"".join(
        event.SerializeToString()
        for event in history.events  # type: ignore[union-attr]
    )
    history_json = history.to_json()  # type: ignore[union-attr]
    assert len(history_proto) < 250_000
    assert _PRIVATE_PRODUCT_TERM.encode() not in history_proto
    assert _PRIVATE_ACCOUNT_TYPE.encode() not in history_proto
    assert b"ciphertext_b64" not in history_proto
    assert b"wrapped_dek_b64" not in history_proto
    assert b"VerifiedSearchResultSinkWriteV1" not in history_proto
    assert b"VerifiedSearchResultSinkIntentV1" not in history_proto
    assert b"sink_intent" not in history_proto
    assert b"showra.growth.verified-search-result-sink-intent.v1" not in history_proto
    for secret in fixture.raw_key_material:
        assert secret not in history_proto
        assert secret.hex() not in history_json
        assert base64.b64encode(secret).decode() not in history_json
    for blob in fixture.store.staged_blobs:
        envelope = json.loads(blob)
        assert blob not in history_proto
        for field in (
            "ephemeral_public_key_b64",
            "wrap_nonce_b64",
            "wrapped_dek_b64",
            "payload_nonce_b64",
            "ciphertext_b64",
            "signature_b64",
        ):
            assert envelope[field].encode() not in history_proto
            assert envelope[field] not in history_json
    assert result.request_transfer.object_ref.encode() in history_proto
    assert result.result_transfer.object_ref.encode() in history_proto
    assert result.receipt.search_receipt_ref.encode() in history_proto
    assert result.receipt.result_transfer_hash.encode() in history_proto


async def test_encrypted_no_socket_temporal_chain_retries_converge_and_replay_ref_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_id = "slice7b-encrypted-no-socket-temporal-v1"
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    ) as environment:
        fixture = _fixture(
            tmp_path=tmp_path,
            now=await environment.get_current_time(),
            workflow_id=workflow_id,
            temporal_namespace=environment.client.namespace,
        )
        workflow_worker = build_slice7b_conformance_workflow_worker(environment.client)
        ledger_worker = build_slice7b_conformance_ledger_worker(
            environment.client,
            activities=fixture.ledger_activities,
        )
        network_worker = build_slice7b_conformance_network_worker(
            environment.client,
            activities=fixture.network_activities,
        )
        with pytest.raises(ValueError, match="dedicated task queue"):
            build_slice7b_conformance_workflow_worker(
                environment.client,
                task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
            )
        with pytest.raises(ValueError, match="dedicated task queue"):
            build_slice7b_conformance_ledger_worker(
                environment.client,
                activities=fixture.ledger_activities,
                task_queue=SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
            )
        with pytest.raises(ValueError, match="dedicated task queue"):
            build_slice7b_conformance_network_worker(
                environment.client,
                activities=fixture.network_activities,
                task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
            )
        async with workflow_worker, ledger_worker, network_worker:

            def forbidden_socket(*_args: object, **_kwargs: object) -> None:
                raise AssertionError("Slice 7B conformance attempted Python network access")

            with monkeypatch.context() as socket_guard:
                socket_guard.setattr(socket, "getaddrinfo", forbidden_socket)
                socket_guard.setattr(socket, "create_connection", forbidden_socket)
                socket_guard.setattr(socket, "socket", forbidden_socket)
                handle = await environment.client.start_workflow(
                    Slice7BEncryptedNoSocketConformanceWorkflowV1.run,
                    fixture.run_input,
                    id=workflow_id,
                    task_queue=SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1,
                )
                result = await handle.result()
                history = await handle.fetch_history()

    assert result.status == "COMPLETED"
    assert result.lineage.temporal_workflow_id == workflow_id
    assert result.lineage.temporal_activity_id == SLICE7B_NETWORK_ACTIVITY_ID_V1
    assert result.request_transfer.lineage == result.lineage
    assert result.result_transfer.lineage == result.lineage
    assert result.receipt.operation_key == result.lineage.operation_key
    assert result.receipt.result_transfer_ref == result.result_transfer.object_ref
    assert result.receipt.result_transfer_hash == result.result_transfer.object_hash
    assert (
        result.receipt.raw_hit_count,
        result.receipt.accepted_hit_count,
        result.receipt.rejected_hit_count,
    ) == (0, 0, 0)
    assert result.external_network_provider_request_count == 0
    assert result.source_fetch_count == 0
    assert result.customer_write_operation_count == 0
    assert result.channel_send_count == 0
    assert result.page_publish_count == 0
    assert fixture.provider.search_call_count == 1
    assert fixture.provider.source_fetch_count == 0
    assert fixture.network_activities.execute_calls == 2
    assert len(fixture.network_activities.staged_results) == 2
    assert (
        fixture.network_activities.staged_results[0]
        == (fixture.network_activities.staged_results[1])
    )
    assert fixture.ledger_activities.prepare_calls == 1
    assert fixture.request_vault.resolve_calls == 1
    assert fixture.ledger_activities.commit_calls == 2
    assert len(fixture.ledger_activities.committed_receipts) == 2
    assert (
        fixture.ledger_activities.committed_receipts[0]
        == (fixture.ledger_activities.committed_receipts[1])
    )
    assert _scheduled_activity_projection(history) == [
        (
            SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
            SLICE7B_PREPARE_ACTIVITY_ID_V1,
            SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        ),
        (
            SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,
            SLICE7B_NETWORK_ACTIVITY_ID_V1,
            SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
        ),
        (
            SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1,
            SLICE7B_COMMIT_ACTIVITY_ID_V1,
            SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        ),
    ]
    started_attempts = [
        event.activity_task_started_event_attributes.attempt
        for event in history.events
        if event.HasField("activity_task_started_event_attributes")
    ]
    # Temporal compacts intermediate retry failures from successful Activity
    # history; the final Started event records attempt 2 for both probes.
    assert started_attempts == [1, 2, 2]
    _assert_history_is_ref_only(history=history, fixture=fixture, result=result)
    cross_bound_result = result.model_dump(mode="python")
    cross_bound_result["receipt"]["operation_key"] = "slice7b-cross-bound-operation"
    with pytest.raises(ValidationError, match="crossed its execution lineage"):
        Slice7BConformanceWorkflowResultV1.model_validate(cross_bound_result)
    replay = await Replayer(
        workflows=[Slice7BEncryptedNoSocketConformanceWorkflowV1],
        data_converter=pydantic_data_converter,
    ).replay_workflow(history)
    assert replay.replay_failure is None


async def test_conformance_contracts_reject_plaintext_and_cross_bound_results(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    fixture = _fixture(
        tmp_path=tmp_path,
        now=now,
        workflow_id="slice7b-contract-rejection-v1",
    )
    unsafe_input = fixture.run_input.model_dump(mode="python")
    unsafe_input["plaintext_execution_request"] = fixture.execution_request.model_dump(mode="json")
    with pytest.raises(ValidationError, match="plaintext_execution_request"):
        Slice7BConformanceWorkflowInputV1.model_validate(unsafe_input)

    lineage_data = {
        **fixture.run_input.lineage_seed.model_dump(mode="python", exclude={"schema_version"}),
        "temporal_namespace": "default",
        "temporal_workflow_id": fixture.run_input.workflow_id,
        "temporal_workflow_run_id": "run-one",
        "temporal_activity_id": SLICE7B_NETWORK_ACTIVITY_ID_V1,
    }
    lineage = Slice7BSearchExecutionLineageV1(**lineage_data)
    with pytest.raises(ValidationError, match="fixed Network Activity id"):
        Slice7BSearchExecutionLineageV1(
            **{
                **lineage_data,
                "temporal_activity_id": SLICE7B_PREPARE_ACTIVITY_ID_V1,
            }
        )
    bad_ref = {
        "direction": "EXECUTION_REQUEST",
        "object_ref": "transfer-object:" + "1" * 64,
        "object_hash": _hash("object"),
        "plaintext_hash": _hash("plaintext"),
        "lineage": lineage,
        "lineage_hash": _hash("wrong-lineage"),
        "sender_signing_key": {
            "key_id": "sender",
            "key_version": "v1",
            "revocation_epoch": 7,
        },
        "recipient_encryption_key": {
            "key_id": "recipient",
            "key_version": "v1",
            "revocation_epoch": 7,
        },
        "created_at": now,
        "expires_at": now + timedelta(minutes=1),
        "byte_size": 100,
        "object_epoch": 1,
    }
    with pytest.raises(ValidationError, match="lineage hash mismatch"):
        Slice7BEncryptedTransferRefV1.model_validate(bad_ref)
    bad_ref["lineage_hash"] = canonical_sha256(lineage)
    bad_ref["expires_at"] = lineage.expires_at + timedelta(seconds=1)
    with pytest.raises(ValidationError, match="cannot outlive its lineage"):
        Slice7BEncryptedTransferRefV1.model_validate(bad_ref)

    bad_receipt = {
        "search_receipt_ref": "receipt-one",
        "successful_attempt_ref": lineage.search_attempt_ref,
        "operation_key": lineage.operation_key,
        "result_transfer_ref": "transfer-object:" + "2" * 64,
        "result_transfer_hash": _hash("result"),
        "execution_request_hash": lineage.execution_request_hash,
        "provider_response_hash": _hash("provider-response"),
        "result_set_hash": _hash("result-set"),
        "raw_hit_count": 2,
        "accepted_hit_count": 0,
        "rejected_hit_count": 0,
        "committed_at": now,
    }
    with pytest.raises(ValidationError, match="counts do not balance"):
        Slice7BNoSocketSearchReceiptV1.model_validate(bad_receipt)
    assert_slice7b_conformance_names()
