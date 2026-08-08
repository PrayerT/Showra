"""Ref-only Temporal Workflow for the encrypted Slice 7B conformance chain."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from .slice7b_conformance_contracts import (
    Slice7BCommitTransferRequestV1,
    Slice7BConformanceWorkflowInputV1,
    Slice7BConformanceWorkflowResultV1,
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
    SLICE7B_CONFORMANCE_WORKFLOW_V1,
    SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,
    SLICE7B_NETWORK_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_ACTIVITY_ID_V1,
    SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
)

_CONFORMANCE_RETRY = RetryPolicy(
    initial_interval=timedelta(milliseconds=50),
    backoff_coefficient=1,
    maximum_interval=timedelta(milliseconds=50),
    maximum_attempts=3,
)


async def _execute_activity(
    *,
    name: str,
    activity_id: str,
    argument: Any,
    result_type: type[Any],
    task_queue: str,
) -> Any:
    return await workflow.execute_activity(
        name,
        argument,
        activity_id=activity_id,
        result_type=result_type,
        task_queue=task_queue,
        schedule_to_close_timeout=timedelta(seconds=30),
        start_to_close_timeout=timedelta(seconds=10),
        retry_policy=_CONFORMANCE_RETRY,
    )


@workflow.defn(name=SLICE7B_CONFORMANCE_WORKFLOW_V1)
class Slice7BEncryptedNoSocketConformanceWorkflowV1:
    """Run exactly Ledger prepare -> Network execute -> Ledger commit.

    The Workflow module deliberately imports neither the encrypted-object
    implementation nor provider code.  History can therefore contain only
    the bounded DTOs used below, never request plaintext, ciphertext, or keys.
    """

    @workflow.run
    async def run(
        self,
        run_input: Slice7BConformanceWorkflowInputV1,
    ) -> Slice7BConformanceWorkflowResultV1:
        info = workflow.info()
        if run_input.workflow_id != info.workflow_id:
            raise ApplicationError(
                "Slice 7B Workflow input crossed its frozen Workflow id",
                type="Slice7BWorkflowLineageMismatch",
                non_retryable=True,
            )
        seed = run_input.lineage_seed
        # Replayer uses a synthetic namespace, so the admitted namespace is
        # frozen in the seed. Every real Activity compares it with ActivityInfo.
        lineage = Slice7BSearchExecutionLineageV1(
            **seed.model_dump(mode="python", exclude={"schema_version"}),
            temporal_workflow_id=info.workflow_id,
            temporal_workflow_run_id=info.run_id,
            temporal_activity_id=SLICE7B_NETWORK_ACTIVITY_ID_V1,
        )
        request_transfer = await _execute_activity(
            name=SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
            activity_id=SLICE7B_PREPARE_ACTIVITY_ID_V1,
            argument=Slice7BPrepareTransferRequestV1(
                frozen_execution_request_ref=run_input.frozen_execution_request_ref,
                execution_request_hash=run_input.execution_request_hash,
                lineage=lineage,
            ),
            result_type=Slice7BEncryptedTransferRefV1,
            task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        )
        result_transfer = await _execute_activity(
            name=SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,
            activity_id=SLICE7B_NETWORK_ACTIVITY_ID_V1,
            argument=Slice7BExecuteTransferRequestV1(
                lineage=lineage,
                request_transfer=request_transfer,
            ),
            result_type=Slice7BEncryptedTransferRefV1,
            task_queue=SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
        )
        receipt = await _execute_activity(
            name=SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1,
            activity_id=SLICE7B_COMMIT_ACTIVITY_ID_V1,
            argument=Slice7BCommitTransferRequestV1(
                lineage=lineage,
                result_transfer=result_transfer,
            ),
            result_type=Slice7BNoSocketSearchReceiptV1,
            task_queue=SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        )
        return Slice7BConformanceWorkflowResultV1(
            lineage=lineage,
            request_transfer=request_transfer,
            result_transfer=result_transfer,
            receipt=receipt,
        )
