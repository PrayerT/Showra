"""Ref-only Temporal contracts for the Slice 7B no-socket conformance chain.

This module intentionally does not import the cryptographic transfer adapter.
Workflow sandbox payloads carry only lineage, bounded hashes, opaque transfer
references and the final safe receipt.  Plaintext requests, encrypted object
bytes and every key remain inside Activity objects and the transfer store.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    model_validator,
)

from .slice7b_conformance_names import SLICE7B_NETWORK_ACTIVITY_ID_V1

Sha256 = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
ObjectRef = Annotated[StrictStr, Field(pattern=r"^transfer-object:[a-f0-9]{64}$")]
FrozenRequestRef = Annotated[
    StrictStr,
    Field(pattern=r"^frozen-search-request:[a-f0-9]{64}$"),
]
KeyIdentifier = Annotated[StrictStr, Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,127}$")]
SafeReference = Annotated[StrictStr, Field(min_length=1, max_length=256)]


class _StrictConformanceDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _canonical_sha256(value: BaseModel) -> str:
    encoded = json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


class Slice7BTransferKeyRefV1(_StrictConformanceDTO):
    key_id: KeyIdentifier
    key_version: KeyIdentifier
    revocation_epoch: StrictInt = Field(ge=0)


class Slice7BLineageSeedV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.slice7b-lineage-seed.v1"] = (
        "showra.growth.slice7b-lineage-seed.v1"
    )
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    round_ordinal: StrictInt = Field(ge=1, le=3)
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_admission_ref: SafeReference
    provider_admission_hash: Sha256
    provider_binding_ref: SafeReference
    provider_id: SafeReference
    provider_version: SafeReference
    provider_capabilities_hash: Sha256
    provider_registry_hash: Sha256
    source_policy_set_hash: Sha256
    source_policy_hash: Sha256
    network_policy_hash: Sha256
    query_hash: Sha256
    execution_request_hash: Sha256
    request_nonce: Sha256
    temporal_namespace: SafeReference
    dispatch_nonce: Sha256
    network_workload_identity: SafeReference
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    revocation_epoch: StrictInt = Field(ge=0)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_window(self) -> Slice7BLineageSeedV1:
        if self.expires_at <= self.issued_at:
            raise ValueError("Slice 7B lineage must expire after issuance")
        if self.expires_at - self.issued_at > timedelta(minutes=10):
            raise ValueError("Slice 7B lineage cannot exceed ten minutes")
        return self


class Slice7BSearchExecutionLineageV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.search-execution-lineage.v1"] = (
        "showra.growth.search-execution-lineage.v1"
    )
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    round_ordinal: StrictInt = Field(ge=1, le=3)
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_admission_ref: SafeReference
    provider_admission_hash: Sha256
    provider_binding_ref: SafeReference
    provider_id: SafeReference
    provider_version: SafeReference
    provider_capabilities_hash: Sha256
    provider_registry_hash: Sha256
    source_policy_set_hash: Sha256
    source_policy_hash: Sha256
    network_policy_hash: Sha256
    query_hash: Sha256
    execution_request_hash: Sha256
    request_nonce: Sha256
    temporal_namespace: SafeReference
    temporal_workflow_id: SafeReference
    temporal_workflow_run_id: SafeReference
    temporal_activity_id: SafeReference
    dispatch_nonce: Sha256
    network_workload_identity: SafeReference
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    revocation_epoch: StrictInt = Field(ge=0)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_window(self) -> Slice7BSearchExecutionLineageV1:
        if self.expires_at <= self.issued_at:
            raise ValueError("Slice 7B execution lineage must expire after issuance")
        if self.expires_at - self.issued_at > timedelta(minutes=10):
            raise ValueError("Slice 7B execution lineage cannot exceed ten minutes")
        if self.temporal_activity_id != SLICE7B_NETWORK_ACTIVITY_ID_V1:
            raise ValueError("Slice 7B lineage must bind the fixed Network Activity id")
        return self


class Slice7BEncryptedTransferRefV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.encrypted-search-transfer-ref.v1"] = (
        "showra.growth.encrypted-search-transfer-ref.v1"
    )
    direction: Literal["EXECUTION_REQUEST", "SEARCH_RESULT"]
    object_ref: ObjectRef
    object_hash: Sha256
    plaintext_hash: Sha256
    lineage: Slice7BSearchExecutionLineageV1
    lineage_hash: Sha256
    sender_signing_key: Slice7BTransferKeyRefV1
    recipient_encryption_key: Slice7BTransferKeyRefV1
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: StrictInt = Field(ge=1, le=2_000_000)
    object_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_ref_metadata(self) -> Slice7BEncryptedTransferRefV1:
        if self.lineage_hash != _canonical_sha256(self.lineage):
            raise ValueError("Slice 7B transfer lineage hash mismatch")
        if self.expires_at <= self.created_at:
            raise ValueError("Slice 7B transfer object must have a positive lifetime")
        if self.expires_at > self.lineage.expires_at:
            raise ValueError("Slice 7B transfer object cannot outlive its lineage")
        if self.created_at < self.lineage.issued_at:
            raise ValueError("Slice 7B transfer object cannot predate its lineage")
        if (
            self.sender_signing_key.revocation_epoch != self.lineage.revocation_epoch
            or self.recipient_encryption_key.revocation_epoch != self.lineage.revocation_epoch
        ):
            raise ValueError("Slice 7B transfer key refs crossed the lineage epoch")
        return self


class Slice7BNoSocketSearchReceiptV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.no-socket-search-receipt.v1"] = (
        "showra.growth.no-socket-search-receipt.v1"
    )
    search_receipt_ref: SafeReference
    successful_attempt_ref: SafeReference
    operation_key: SafeReference
    result_transfer_ref: ObjectRef
    result_transfer_hash: Sha256
    execution_request_hash: Sha256
    provider_response_hash: Sha256
    result_set_hash: Sha256
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    committed_at: AwareDatetime
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def counts_balance(self) -> Slice7BNoSocketSearchReceiptV1:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("Slice 7B receipt hit counts do not balance")
        return self


class Slice7BConformanceWorkflowInputV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.slice7b-conformance-input.v1"] = (
        "showra.growth.slice7b-conformance-input.v1"
    )
    workflow_id: SafeReference
    frozen_execution_request_ref: FrozenRequestRef
    execution_request_hash: Sha256
    lineage_seed: Slice7BLineageSeedV1
    external_network_provider_request_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0

    @model_validator(mode="after")
    def request_hash_is_frozen(self) -> Slice7BConformanceWorkflowInputV1:
        if self.execution_request_hash != self.lineage_seed.execution_request_hash:
            raise ValueError("workflow request hash must match its frozen lineage")
        expected_ref = "frozen-search-request:" + self.execution_request_hash.removeprefix(
            "sha256:"
        )
        if self.frozen_execution_request_ref != expected_ref:
            raise ValueError("workflow request ref must bind its frozen request hash")
        return self


class Slice7BPrepareTransferRequestV1(_StrictConformanceDTO):
    frozen_execution_request_ref: FrozenRequestRef
    execution_request_hash: Sha256
    lineage: Slice7BSearchExecutionLineageV1

    @model_validator(mode="after")
    def request_ref_and_lineage_are_frozen(self) -> Slice7BPrepareTransferRequestV1:
        expected_ref = "frozen-search-request:" + self.execution_request_hash.removeprefix(
            "sha256:"
        )
        if (
            self.execution_request_hash != self.lineage.execution_request_hash
            or self.frozen_execution_request_ref != expected_ref
        ):
            raise ValueError("Ledger prepare request crossed its frozen hash lineage")
        return self


class Slice7BExecuteTransferRequestV1(_StrictConformanceDTO):
    lineage: Slice7BSearchExecutionLineageV1
    request_transfer: Slice7BEncryptedTransferRefV1

    @model_validator(mode="after")
    def request_direction_and_lineage(self) -> Slice7BExecuteTransferRequestV1:
        if self.request_transfer.direction != "EXECUTION_REQUEST":
            raise ValueError("Network Activity requires an encrypted execution request")
        if self.request_transfer.lineage != self.lineage:
            mismatched = tuple(
                field_name
                for field_name in type(self.lineage).model_fields
                if getattr(self.request_transfer.lineage, field_name)
                != getattr(self.lineage, field_name)
            )
            raise ValueError(f"Network Activity request crossed lineage fields: {mismatched}")
        return self


class Slice7BCommitTransferRequestV1(_StrictConformanceDTO):
    lineage: Slice7BSearchExecutionLineageV1
    result_transfer: Slice7BEncryptedTransferRefV1

    @model_validator(mode="after")
    def result_direction_and_lineage(self) -> Slice7BCommitTransferRequestV1:
        if self.result_transfer.direction != "SEARCH_RESULT":
            raise ValueError("Ledger commit requires an encrypted Search result")
        if self.result_transfer.lineage != self.lineage:
            mismatched = tuple(
                field_name
                for field_name in type(self.lineage).model_fields
                if getattr(self.result_transfer.lineage, field_name)
                != getattr(self.lineage, field_name)
            )
            raise ValueError(f"Ledger commit result crossed lineage fields: {mismatched}")
        return self


class Slice7BConformanceWorkflowResultV1(_StrictConformanceDTO):
    schema_version: Literal["showra.growth.slice7b-conformance-result.v1"] = (
        "showra.growth.slice7b-conformance-result.v1"
    )
    status: Literal["COMPLETED"] = "COMPLETED"
    lineage: Slice7BSearchExecutionLineageV1
    request_transfer: Slice7BEncryptedTransferRefV1
    result_transfer: Slice7BEncryptedTransferRefV1
    receipt: Slice7BNoSocketSearchReceiptV1
    external_network_provider_request_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0

    @model_validator(mode="after")
    def one_exact_lineage(self) -> Slice7BConformanceWorkflowResultV1:
        if (
            self.request_transfer.direction != "EXECUTION_REQUEST"
            or self.result_transfer.direction != "SEARCH_RESULT"
            or self.request_transfer.lineage != self.lineage
            or self.result_transfer.lineage != self.lineage
            or self.receipt.successful_attempt_ref != self.lineage.search_attempt_ref
            or self.receipt.operation_key != self.lineage.operation_key
            or self.receipt.result_transfer_ref != self.result_transfer.object_ref
            or self.receipt.result_transfer_hash != self.result_transfer.object_hash
            or self.receipt.execution_request_hash != self.lineage.execution_request_hash
        ):
            raise ValueError("Slice 7B result crossed its execution lineage")
        return self
