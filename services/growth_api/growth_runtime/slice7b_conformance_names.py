"""Persisted names for the isolated Slice 7B no-socket conformance chain."""

SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1 = "showra-growth-slice7b-conformance-workflow-v1"
SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1 = "showra-growth-slice7b-conformance-ledger-v1"
SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1 = "showra-growth-slice7b-conformance-network-v1"

SLICE7B_CONFORMANCE_WORKFLOW_V1 = "showra.growth.slice7b.encrypted_no_socket.v1"
SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1 = "showra.growth.slice7b.prepare_transfer.v1"
SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1 = "showra.growth.slice7b.execute_no_socket.v1"
SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1 = "showra.growth.slice7b.commit_receipt.v1"

SLICE7B_PREPARE_ACTIVITY_ID_V1 = "slice7b-prepare-transfer-v1"
SLICE7B_NETWORK_ACTIVITY_ID_V1 = "slice7b-execute-no-socket-v1"
SLICE7B_COMMIT_ACTIVITY_ID_V1 = "slice7b-commit-receipt-v1"

SLICE7B_LEDGER_ACTIVITY_ALLOWLIST_V1 = (
    SLICE7B_PREPARE_TRANSFER_ACTIVITY_V1,
    SLICE7B_COMMIT_RECEIPT_ACTIVITY_V1,
)
SLICE7B_NETWORK_ACTIVITY_ALLOWLIST_V1 = (SLICE7B_EXECUTE_NO_SOCKET_ACTIVITY_V1,)
SLICE7B_ACTIVITY_ALLOWLIST_V1 = (
    *SLICE7B_LEDGER_ACTIVITY_ALLOWLIST_V1,
    *SLICE7B_NETWORK_ACTIVITY_ALLOWLIST_V1,
)


def assert_slice7b_conformance_names() -> None:
    queues = {
        SLICE7B_CONFORMANCE_WORKFLOW_TASK_QUEUE_V1,
        SLICE7B_CONFORMANCE_LEDGER_TASK_QUEUE_V1,
        SLICE7B_CONFORMANCE_NETWORK_TASK_QUEUE_V1,
    }
    if len(queues) != 3:
        raise RuntimeError("Slice 7B conformance trust zones require distinct task queues")
    if set(SLICE7B_LEDGER_ACTIVITY_ALLOWLIST_V1) & set(SLICE7B_NETWORK_ACTIVITY_ALLOWLIST_V1):
        raise RuntimeError("Slice 7B Ledger and Network activities must be disjoint")
    if len(SLICE7B_ACTIVITY_ALLOWLIST_V1) != len(set(SLICE7B_ACTIVITY_ALLOWLIST_V1)):
        raise RuntimeError("Slice 7B activity names must be unique")
    forbidden = ("source_fetch", "channel", "delivery", "send", "publish", "webhook")
    if any(term in name.casefold() for name in SLICE7B_ACTIVITY_ALLOWLIST_V1 for term in forbidden):
        raise RuntimeError("Slice 7B conformance allowlist exposes a forbidden capability")
