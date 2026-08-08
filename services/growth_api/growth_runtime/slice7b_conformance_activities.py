"""Activities for the isolated encrypted no-socket Slice 7B conformance chain.

Plaintext Search requests and all cryptographic/provider keys are constructor
dependencies of these Activity objects.  They never cross the Workflow API.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from temporalio import activity
from temporalio.exceptions import ApplicationError

from providers.contracts import canonical_sha256
from providers.live_search_contracts import LiveSearchExecutionRequestV1

from .live_shadow_encrypted_transfer import (
    EncryptedSearchTransferRefV1,
    LedgerEncryptedSearchTransferV1,
    NoSocketEncryptedSearchNetworkV1,
    NoSocketSearchReceiptV1,
    SearchExecutionLineageV1,
    SearchReceiptVerifierV1,
    SearchResultConsumptionRoute,
)
from .slice7b_conformance_contracts import (
    Slice7BCommitTransferRequestV1,
    Slice7BEncryptedTransferRefV1,
    Slice7BExecuteTransferRequestV1,
    Slice7BNoSocketSearchReceiptV1,
    Slice7BPrepareTransferRequestV1,
    Slice7BSearchExecutionLineageV1,
)
from .slice7b_conformance_names import (
    SLICE7B_COMMIT_ACTIVITY_ID_V1,
    SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1,
    SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
    SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
    SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,
    SLICE7B_NETWORK_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
)


def _crypto_lineage(value: Slice7BSearchExecutionLineageV1) -> SearchExecutionLineageV1:
    return SearchExecutionLineageV1.model_validate_json(value.model_dump_json())


def _temporal_transfer_ref(
    value: EncryptedSearchTransferRefV1,
) -> Slice7BEncryptedTransferRefV1:
    return Slice7BEncryptedTransferRefV1.model_validate_json(value.model_dump_json())


def _crypto_transfer_ref(
    value: Slice7BEncryptedTransferRefV1,
) -> EncryptedSearchTransferRefV1:
    return EncryptedSearchTransferRefV1.model_validate_json(value.model_dump_json())


def _temporal_receipt(value: NoSocketSearchReceiptV1) -> Slice7BNoSocketSearchReceiptV1:
    return Slice7BNoSocketSearchReceiptV1.model_validate_json(value.model_dump_json())


def _assert_activity_lineage(
    *,
    lineage: Slice7BSearchExecutionLineageV1,
    expected_activity_id: str,
    expected_task_queue: str,
) -> None:
    info = activity.info()
    if (
        info.activity_id != expected_activity_id
        or info.task_queue != expected_task_queue
        or info.workflow_id != lineage.temporal_workflow_id
        or info.workflow_run_id != lineage.temporal_workflow_run_id
        or info.workflow_namespace != lineage.temporal_namespace
        or lineage.temporal_activity_id != SLICE7B_NETWORK_ACTIVITY_ID_V1
    ):
        raise ApplicationError(
            "Slice 7B Activity crossed its frozen Temporal lineage",
            type="Slice7BTemporalLineageMismatch",
            non_retryable=True,
        )


class ConformanceFrozenSearchRequestVaultV1:
    """Activity-local plaintext vault; never serializable into Workflow history."""

    def __init__(self, *, requests: Mapping[str, LiveSearchExecutionRequestV1]) -> None:
        if not requests:
            raise ValueError("Slice 7B conformance vault requires a frozen Search request")
        copied: dict[str, LiveSearchExecutionRequestV1] = {}
        for reference, request in requests.items():
            if not isinstance(request, LiveSearchExecutionRequestV1):
                raise TypeError("conformance vault accepts typed frozen Search requests only")
            expected_reference = "frozen-search-request:" + canonical_sha256(request).removeprefix(
                "sha256:"
            )
            if reference != expected_reference:
                raise ValueError("frozen Search request ref must bind its request hash")
            copied[reference] = request
        self.__requests = MappingProxyType(copied)
        self.resolve_calls = 0

    def __repr__(self) -> str:
        return f"{type(self).__name__}(requests=<redacted>)"

    def resolve(
        self,
        *,
        reference: str,
        expected_hash: str,
    ) -> LiveSearchExecutionRequestV1:
        self.resolve_calls += 1
        request = self.__requests.get(reference)
        if request is None or canonical_sha256(request) != expected_hash:
            raise ApplicationError(
                "frozen Search request did not reconcile",
                type="Slice7BFrozenRequestMismatch",
                non_retryable=True,
            )
        return request


class Slice7BLedgerConformanceActivitiesV1:
    """Ledger Activities with an optional same-Worker post-persist retry probe."""

    def __init__(
        self,
        *,
        transfer: LedgerEncryptedSearchTransferV1,
        request_vault: ConformanceFrozenSearchRequestVaultV1,
        receipt_verifier: SearchReceiptVerifierV1,
        fail_after_receipt_persist_once: bool = False,
    ) -> None:
        self._transfer = transfer
        self._request_vault = request_vault
        self._receipt_verifier = receipt_verifier
        self._fail_after_receipt_persist_once = fail_after_receipt_persist_once
        self._receipt_failure_injected = False
        self.prepare_calls = 0
        self.commit_calls = 0
        self.committed_receipts: list[Slice7BNoSocketSearchReceiptV1] = []

    @activity.defn(name=SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1)
    async def prepare_transfer(
        self,
        request: Slice7BPrepareTransferRequestV1,
    ) -> Slice7BEncryptedTransferRefV1:
        _assert_activity_lineage(
            lineage=request.lineage,
            expected_activity_id=SLICE7B_PREPARE_ACTIVITY_ID_V1,
            expected_task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        )
        self.prepare_calls += 1
        execution_request = self._request_vault.resolve(
            reference=request.frozen_execution_request_ref,
            expected_hash=request.execution_request_hash,
        )
        transfer_ref = self._transfer.issue_execution_request(
            lineage=_crypto_lineage(request.lineage),
            execution_request=execution_request,
        )
        return _temporal_transfer_ref(transfer_ref)

    @activity.defn(name=SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1)
    async def commit_receipt(
        self,
        request: Slice7BCommitTransferRequestV1,
    ) -> Slice7BNoSocketSearchReceiptV1:
        _assert_activity_lineage(
            lineage=request.lineage,
            expected_activity_id=SLICE7B_COMMIT_ACTIVITY_ID_V1,
            expected_task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        )
        self.commit_calls += 1
        receipt = _temporal_receipt(
            self._transfer.commit_search_result(
                expected_lineage=_crypto_lineage(request.lineage),
                result_ref=_crypto_transfer_ref(request.result_transfer),
                receipt_verifier=self._receipt_verifier,
                consumption_route=SearchResultConsumptionRoute.LEGACY_CONFORMANCE,
            )
        )
        self.committed_receipts.append(receipt)
        if self._fail_after_receipt_persist_once and not self._receipt_failure_injected:
            self._receipt_failure_injected = True
            raise ApplicationError(
                "injected failure after Slice 7B receipt persistence",
                type="Slice7BInjectedPostReceiptFailure",
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.prepare_transfer, self.commit_receipt)


class Slice7BNetworkConformanceActivitiesV1:
    """Network Activity with an optional same-Worker post-stage retry probe.

    A process crash after the Provider returns but before result staging can still
    invoke the deterministic local Provider again.  A real Network adapter
    must settle that uncertainty as AMBIGUOUS instead of retrying.
    """

    def __init__(
        self,
        *,
        network: NoSocketEncryptedSearchNetworkV1,
        fail_after_result_stage_once: bool = False,
    ) -> None:
        self._network = network
        self._fail_after_result_stage_once = fail_after_result_stage_once
        self._result_failure_injected = False
        self.execute_calls = 0
        self.staged_results: list[Slice7BEncryptedTransferRefV1] = []

    @activity.defn(name=SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1)
    async def execute_no_socket(
        self,
        request: Slice7BExecuteTransferRequestV1,
    ) -> Slice7BEncryptedTransferRefV1:
        _assert_activity_lineage(
            lineage=request.lineage,
            expected_activity_id=SLICE7B_NETWORK_ACTIVITY_ID_V1,
            expected_task_queue=SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
        )
        self.execute_calls += 1
        result_ref = _temporal_transfer_ref(
            self._network.execute(
                expected_lineage=_crypto_lineage(request.lineage),
                request_ref=_crypto_transfer_ref(request.request_transfer),
            )
        )
        self.staged_results.append(result_ref)
        if self._fail_after_result_stage_once and not self._result_failure_injected:
            self._result_failure_injected = True
            raise ApplicationError(
                "injected failure after Slice 7B result staging",
                type="Slice7BInjectedPostResultStageFailure",
            )
        return result_ref

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.execute_no_socket,)
