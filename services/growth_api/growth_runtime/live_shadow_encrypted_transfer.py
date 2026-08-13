"""Encrypted, no-socket research transfer boundary for Slice 7B.

The module deliberately has no Django, Temporal, HTTP, DNS, or socket import.
It is a local conformance boundary which proves that a frozen Search execution
request and its deterministic no-socket result can cross two process trust
zones without putting plaintext or key material in the transfer store.

The receipt commit is idempotent, and a result already staged before a Worker
restart is not submitted to the Provider again.  V2 writes a durable execution
claim before Provider I/O; a restart which finds that claim without a staged
result resolves to AMBIGUOUS and never re-invokes the Provider.

The deployed module code, Python interpreter, and module globals are part of
the startup trusted computing base.  The V2 registry detects Provider instance,
class, callable, code-artifact, and descriptor drift; it does not claim to
resist arbitrary code execution inside the same trusted process.

V2 remains the frozen Search-only replay contract.  V3 adds a hash- and
signature-bound ``operation_kind`` for ``SEARCH`` and ``ACCOUNT_DISCOVERY``;
the dispatcher and result commit route consume that enum directly and never
infer an operation from an identifier prefix.  V3 is still no-socket-only in
this module and does not enable a production Network Worker or Provider.

Production key material is always injected.  There are no default keys and no
environment-variable fallback in this module.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import marshal
import os
import secrets
import stat
from collections.abc import Callable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from types import FunctionType
from typing import Annotated, Literal, NoReturn, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)

from providers.contracts import ExecutionMode, ProviderKind, canonical_sha256
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryProviderV1,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoveryResultPageV2,
)
from providers.live_search_contracts import (
    LiveSearchExecutionRequestV1,
    LiveSearchResultPageV1,
)
from providers.registry import ProviderRegistrySnapshot, RegistryPurpose

Sha256 = Annotated[StrictStr, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
Base64Text = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9+/]*={0,2}$")]
ObjectRef = Annotated[StrictStr, Field(pattern=r"^transfer-object:[a-f0-9]{64}$")]
KeyIdentifier = Annotated[StrictStr, Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,127}$")]
SafeReference = Annotated[StrictStr, Field(min_length=1, max_length=256)]
LedgerIdentifier = Annotated[
    StrictStr,
    Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$"),
]
DispatchAuthorizationRef = Annotated[
    StrictStr,
    Field(
        pattern=(
            r"^network-dispatch-auth:"
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
            r":epoch:[1-9][0-9]*$"
        )
    ),
]
DispatchEnvelopeBindingRef = Annotated[
    StrictStr,
    Field(
        pattern=(
            r"^network-dispatch-envelope:"
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
            r":epoch:[1-9][0-9]*$"
        )
    ),
]
DispatchCapabilityToken = Annotated[
    StrictStr,
    Field(pattern=r"^[A-Za-z0-9_-]{43}$"),
]
Ed25519SignatureB64 = Annotated[
    StrictStr,
    Field(pattern=r"^[A-Za-z0-9+/]{86}==$"),
]

_OBJECT_REF_PATTERN_PREFIX = "transfer-object:"
_MAX_OBJECT_BYTES = 2_000_000
_MAX_TRANSFER_TTL = timedelta(minutes=10)
_REQUEST_SIGNATURE_DOMAIN = b"showra-live-shadow-request-transfer-ed25519-v1\0"
_RESULT_SIGNATURE_DOMAIN = b"showra-live-shadow-result-transfer-ed25519-v1\0"
_REQUEST_WRAP_INFO = b"showra-live-shadow-request-wrap-aes256gcm-v1"
_RESULT_WRAP_INFO = b"showra-live-shadow-result-wrap-aes256gcm-v1"
_PROVIDER_RECEIPT_DOMAIN = b"showra-live-shadow-no-socket-provider-receipt-v1\0"
_PROVIDER_ACCOUNT_DISCOVERY_RECEIPT_DOMAIN_V2 = (
    b"showra-live-shadow-no-socket-account-discovery-provider-receipt-v2\0"
)
_VERIFIED_SINK_ACK_DOMAIN = "showra-live-shadow-verified-result-sink-ack-v1"
_VERIFIED_SINK_INTENT_DOMAIN = "showra-live-shadow-verified-result-sink-intent-v1"
_CONSUMPTION_OWNER_DOMAIN = "showra-live-shadow-result-consumption-owner-v1"
_NETWORK_DISPATCH_CAPABILITY_DOMAIN_V2 = (
    b"showra-growth-network-dispatch-capability-hmac-sha256-v2\0"
)
_NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V2 = (
    b"showra-growth-network-dispatch-envelope-binding-ed25519-v2\0"
)
_NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V2 = (
    b"showra-growth-network-dispatch-start-permit-ed25519-v2\0"
)
_NETWORK_DISPATCH_CAPABILITY_DOMAIN_V3 = (
    b"showra-growth-network-dispatch-capability-hmac-sha256-v3\0"
)
_NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V3 = (
    b"showra-growth-network-dispatch-envelope-binding-ed25519-v3\0"
)
_NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V3 = (
    b"showra-growth-network-dispatch-start-permit-ed25519-v3\0"
)

TransferTombstoneReason = Literal[
    "LEDGER_COMMITTED",
    "NETWORK_RESULT_STAGED",
    "TRANSFER_TTL_EXPIRED",
    "VERIFIED_SINK_DURABLE_ACK",
]


class EncryptedTransferError(RuntimeError):
    """Fail-closed transfer error which never includes payload or key material."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _raise_safe_transfer_error(code: str) -> NoReturn:
    """Raise from a frame which has never held raw payload or key material."""

    raise EncryptedTransferError(code)


def _raise_safe_value_error(message: str) -> NoReturn:
    """Raise from a frame which has never held raw payload or key material."""

    raise ValueError(message)


def _raise_sanitized_validation_error(error: ValidationError) -> NoReturn:
    """Raise an input-free Pydantic error outside the original exception handler."""

    raise error


class _StrictTransferDTO(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        hide_input_in_errors=True,
    )


class TransferDirection(StrEnum):
    EXECUTION_REQUEST = "EXECUTION_REQUEST"
    SEARCH_RESULT = "SEARCH_RESULT"


class NetworkDispatchOperationKindV3(StrEnum):
    """Explicit V3 dispatch route; operation keys are never parsed for routing."""

    SEARCH = "SEARCH"
    ACCOUNT_DISCOVERY = "ACCOUNT_DISCOVERY"


class TransferObjectState(StrEnum):
    ABSENT = "ABSENT"
    STAGED = "STAGED"
    COMMITTED = "COMMITTED"
    TOMBSTONED = "TOMBSTONED"


class SearchResultConsumptionRoute(StrEnum):
    VERIFIED_SINK = "VERIFIED_SINK"
    LEGACY_CONFORMANCE = "LEGACY_CONFORMANCE"


class TransferKeyRefV1(_StrictTransferDTO):
    key_id: KeyIdentifier
    key_version: KeyIdentifier
    revocation_epoch: StrictInt = Field(ge=0)


class SearchExecutionLineageV1(_StrictTransferDTO):
    """Exact policy, provider, operation and Workflow lineage for one request."""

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
    def bounded_one_time_execution(self) -> SearchExecutionLineageV1:
        if self.expires_at <= self.issued_at:
            raise ValueError("execution lineage must expire after issuance")
        if self.expires_at - self.issued_at > _MAX_TRANSFER_TTL:
            raise ValueError("execution lineage lifetime exceeds ten minutes")
        return self


class EncryptedSearchTransferRefV1(_StrictTransferDTO):
    """Ref-only object safe for Workflow history and ordinary ledger columns."""

    schema_version: Literal["showra.growth.encrypted-search-transfer-ref.v1"] = (
        "showra.growth.encrypted-search-transfer-ref.v1"
    )
    direction: TransferDirection
    object_ref: ObjectRef
    object_hash: Sha256
    plaintext_hash: Sha256
    lineage: SearchExecutionLineageV1
    lineage_hash: Sha256
    sender_signing_key: TransferKeyRefV1
    recipient_encryption_key: TransferKeyRefV1
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: StrictInt = Field(ge=1, le=_MAX_OBJECT_BYTES)
    object_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_ref_metadata(self) -> EncryptedSearchTransferRefV1:
        if self.lineage_hash != canonical_sha256(self.lineage):
            raise ValueError("transfer lineage hash mismatch")
        if self.expires_at <= self.created_at:
            raise ValueError("encrypted transfer object must have a positive lifetime")
        if self.expires_at > self.lineage.expires_at:
            raise ValueError("transfer object cannot outlive execution lineage")
        if self.created_at < self.lineage.issued_at:
            raise ValueError("transfer object cannot predate execution lineage")
        return self


class _EncryptedObjectEnvelopeV1(_StrictTransferDTO):
    schema_version: Literal["showra.growth.encrypted-object-envelope.v1"] = (
        "showra.growth.encrypted-object-envelope.v1"
    )
    direction: TransferDirection
    object_ref: ObjectRef
    lineage_hash: Sha256
    plaintext_hash: Sha256
    sender_signing_key: TransferKeyRefV1
    recipient_encryption_key: TransferKeyRefV1
    created_at: AwareDatetime
    expires_at: AwareDatetime
    object_epoch: StrictInt = Field(ge=1)
    aead_algorithm: Literal["AES-256-GCM"] = "AES-256-GCM"
    key_agreement: Literal["X25519-HKDF-SHA256"] = "X25519-HKDF-SHA256"
    signature_algorithm: Literal["Ed25519"] = "Ed25519"
    ephemeral_public_key_b64: Base64Text
    wrap_nonce_b64: Base64Text
    wrapped_dek_b64: Base64Text
    payload_nonce_b64: Base64Text
    ciphertext_b64: Base64Text
    signature_b64: Base64Text


class FrozenSearchExecutionPayloadV1(_StrictTransferDTO):
    schema_version: Literal["showra.growth.frozen-search-execution-payload.v1"] = (
        "showra.growth.frozen-search-execution-payload.v1"
    )
    lineage: SearchExecutionLineageV1
    execution_request: LiveSearchExecutionRequestV1

    @model_validator(mode="after")
    def request_matches_lineage(self) -> FrozenSearchExecutionPayloadV1:
        request = self.execution_request
        lineage = self.lineage
        if (
            request.search_attempt_ref != lineage.search_attempt_ref
            or request.provider_binding_ref != lineage.provider_binding_ref
            or request.request_nonce != lineage.request_nonce
            or request.provider_capabilities_hash != lineage.provider_capabilities_hash
            or request.query_hash != lineage.query_hash
            or canonical_sha256(request) != lineage.execution_request_hash
        ):
            raise ValueError("execution request crossed its frozen lineage")
        return self


class FrozenSearchResultPayloadV1(_StrictTransferDTO):
    schema_version: Literal["showra.growth.frozen-search-result-payload.v1"] = (
        "showra.growth.frozen-search-result-payload.v1"
    )
    lineage: SearchExecutionLineageV1
    execution_request_hash: Sha256
    result_page: LiveSearchResultPageV1

    @model_validator(mode="after")
    def result_matches_lineage(self) -> FrozenSearchResultPayloadV1:
        page = self.result_page
        lineage = self.lineage
        if (
            self.execution_request_hash != lineage.execution_request_hash
            or page.search_attempt_ref != lineage.search_attempt_ref
            or page.provider_binding_ref != lineage.provider_binding_ref
            or page.provider_id != lineage.provider_id
            or page.request_nonce != lineage.request_nonce
            or page.provider_capabilities_hash != lineage.provider_capabilities_hash
            or page.query_hash != lineage.query_hash
        ):
            raise ValueError("search result crossed its frozen lineage")
        return self


class NetworkDispatchAuthorizationV2(_StrictTransferDTO):
    """Exact typed projection of the independently committed dispatch authority A."""

    schema_version: Literal["showra.growth.network-dispatch-authorization.v2"] = (
        "showra.growth.network-dispatch-authorization.v2"
    )
    authorization_id: UUID
    authorization_ref: DispatchAuthorizationRef
    dispatch_intent_audit_id: UUID
    dispatch_intent_consumed_at: AwareDatetime
    dispatch_lease_id: UUID
    dispatch_nonce: Sha256
    execution_grant_hash: Sha256
    execution_grant_id: UUID
    execution_request_hash: Sha256
    expires_at: AwareDatetime
    initial_status: Literal["CLAIMED"] = "CLAIMED"
    issued_at: AwareDatetime
    jti: UUID
    lease_revocation_epoch: StrictInt = Field(ge=1)
    network_policy_hash: Sha256
    network_worker_identity: LedgerIdentifier
    operation_key: LedgerIdentifier
    organization_id: UUID
    provider_admission_hash: Sha256
    provider_admission_id: UUID
    provider_binding_fingerprint: Sha256
    provider_binding_id: UUID
    provider_capability_hash: Sha256
    provider_id: LedgerIdentifier
    provider_registry_hash: Sha256
    provider_version: LedgerIdentifier
    query_hash: Sha256
    request_nonce: Sha256
    round_ordinal: StrictInt = Field(ge=1, le=3)
    search_attempt_id: UUID
    search_run_id: UUID
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)
    source_policy_hash: Sha256
    source_policy_set_hash: Sha256
    study_id: UUID
    temporal_activity_attempt: StrictInt = Field(ge=1)
    temporal_activity_id: LedgerIdentifier
    temporal_namespace: LedgerIdentifier
    temporal_scheduled_at: AwareDatetime
    temporal_workflow_id: LedgerIdentifier
    temporal_workflow_run_id: LedgerIdentifier
    authorization_hash: Sha256

    @model_validator(mode="after")
    def exact_authority(self) -> NetworkDispatchAuthorizationV2:
        expected_ref = f"network-dispatch-auth:{self.authorization_id}:epoch:{self.signing_epoch}"
        if self.authorization_ref != expected_ref:
            raise ValueError("dispatch authorization ref is not canonical")
        if any(
            value.utcoffset() != timedelta(0)
            for value in (
                self.dispatch_intent_consumed_at,
                self.temporal_scheduled_at,
                self.issued_at,
                self.expires_at,
            )
        ):
            raise ValueError("dispatch authorization timestamps must use UTC")
        if (
            self.dispatch_intent_consumed_at > self.issued_at
            or self.temporal_scheduled_at > self.issued_at
            or self.expires_at <= self.issued_at
            or self.expires_at - self.issued_at > timedelta(seconds=60)
        ):
            raise ValueError("dispatch authorization time window is invalid")
        if self.authorization_hash != network_dispatch_authorization_hash_v2(self):
            raise ValueError("dispatch authorization hash mismatch")
        return self


def network_dispatch_authorization_document_v2(
    authorization: NetworkDispatchAuthorizationV2,
) -> dict[str, object]:
    """Return the exact 44-key PostgreSQL canonical A document."""

    return {
        "authorization_id": str(authorization.authorization_id),
        "authorization_ref": authorization.authorization_ref,
        "dispatch_intent_audit_id": str(authorization.dispatch_intent_audit_id),
        "dispatch_intent_consumed_at": authorization.dispatch_intent_consumed_at.isoformat(),
        "dispatch_lease_id": str(authorization.dispatch_lease_id),
        "dispatch_nonce": authorization.dispatch_nonce,
        "execution_grant_hash": authorization.execution_grant_hash,
        "execution_grant_id": str(authorization.execution_grant_id),
        "execution_request_hash": authorization.execution_request_hash,
        "expires_at": authorization.expires_at.isoformat(),
        "initial_status": authorization.initial_status,
        "issued_at": authorization.issued_at.isoformat(),
        "jti": str(authorization.jti),
        "lease_revocation_epoch": authorization.lease_revocation_epoch,
        "network_policy_hash": authorization.network_policy_hash,
        "network_worker_identity": authorization.network_worker_identity,
        "operation_key": authorization.operation_key,
        "organization_id": str(authorization.organization_id),
        "provider_admission_hash": authorization.provider_admission_hash,
        "provider_admission_id": str(authorization.provider_admission_id),
        "provider_binding_fingerprint": authorization.provider_binding_fingerprint,
        "provider_binding_id": str(authorization.provider_binding_id),
        "provider_capability_hash": authorization.provider_capability_hash,
        "provider_id": authorization.provider_id,
        "provider_registry_hash": authorization.provider_registry_hash,
        "provider_version": authorization.provider_version,
        "query_hash": authorization.query_hash,
        "request_nonce": authorization.request_nonce,
        "round_ordinal": authorization.round_ordinal,
        "schema_version": authorization.schema_version,
        "search_attempt_id": str(authorization.search_attempt_id),
        "search_run_id": str(authorization.search_run_id),
        "signer_key_id": authorization.signer_key_id,
        "signer_key_version": authorization.signer_key_version,
        "signing_epoch": authorization.signing_epoch,
        "source_policy_hash": authorization.source_policy_hash,
        "source_policy_set_hash": authorization.source_policy_set_hash,
        "study_id": str(authorization.study_id),
        "temporal_activity_attempt": authorization.temporal_activity_attempt,
        "temporal_activity_id": authorization.temporal_activity_id,
        "temporal_namespace": authorization.temporal_namespace,
        "temporal_scheduled_at": authorization.temporal_scheduled_at.isoformat(),
        "temporal_workflow_id": authorization.temporal_workflow_id,
        "temporal_workflow_run_id": authorization.temporal_workflow_run_id,
    }


def network_dispatch_authorization_hash_v2(
    value: NetworkDispatchAuthorizationV2 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_authorization_document_v2(value)
        if isinstance(value, NetworkDispatchAuthorizationV2)
        else dict(value)
    )
    document.pop("authorization_hash", None)
    return canonical_sha256(document)


class NetworkDispatchSearchProviderBindingManifestV2(_StrictTransferDTO):
    """Exact 25-field manifest hashed by Django ``search_provider_binding_fingerprint``."""

    access_method: LedgerIdentifier
    authorization_basis: LedgerIdentifier
    binding_id: UUID
    binding_version: LedgerIdentifier
    capability_hash: Sha256
    customer_side_effects: Literal[False] = False
    customer_write_operations: Literal[False] = False
    execution_mode: Literal["LIVE"] = "LIVE"
    network_policy_hash: Sha256
    organization_id: UUID
    persisted_personal_data: Literal[False] = False
    provider_contract_version: LedgerIdentifier
    provider_id: LedgerIdentifier
    provider_version: LedgerIdentifier
    redaction_policy_version: LedgerIdentifier
    registry_snapshot_hash: Sha256
    response_receipt_key_id: KeyIdentifier
    response_receipt_key_version: KeyIdentifier
    simulation: Literal[False] = False
    source_id: LedgerIdentifier
    source_policy_hash: Sha256
    source_policy_id: LedgerIdentifier
    source_policy_set_hash: Sha256
    source_policy_version: LedgerIdentifier
    supports_fetch: StrictBool


def network_dispatch_search_provider_binding_document_v2(
    manifest: NetworkDispatchSearchProviderBindingManifestV2,
) -> dict[str, object]:
    return {
        "access_method": manifest.access_method,
        "authorization_basis": manifest.authorization_basis,
        "binding_id": str(manifest.binding_id),
        "binding_version": manifest.binding_version,
        "capability_hash": manifest.capability_hash,
        "customer_side_effects": manifest.customer_side_effects,
        "customer_write_operations": manifest.customer_write_operations,
        "execution_mode": manifest.execution_mode,
        "network_policy_hash": manifest.network_policy_hash,
        "organization_id": str(manifest.organization_id),
        "persisted_personal_data": manifest.persisted_personal_data,
        "provider_contract_version": manifest.provider_contract_version,
        "provider_id": manifest.provider_id,
        "provider_version": manifest.provider_version,
        "redaction_policy_version": manifest.redaction_policy_version,
        "registry_snapshot_hash": manifest.registry_snapshot_hash,
        "response_receipt_key_id": manifest.response_receipt_key_id,
        "response_receipt_key_version": manifest.response_receipt_key_version,
        "simulation": manifest.simulation,
        "source_id": manifest.source_id,
        "source_policy_hash": manifest.source_policy_hash,
        "source_policy_id": manifest.source_policy_id,
        "source_policy_set_hash": manifest.source_policy_set_hash,
        "source_policy_version": manifest.source_policy_version,
        "supports_fetch": manifest.supports_fetch,
    }


def network_dispatch_search_provider_binding_fingerprint_v2(
    manifest: NetworkDispatchSearchProviderBindingManifestV2,
) -> str:
    return canonical_sha256(network_dispatch_search_provider_binding_document_v2(manifest))


def provider_registry_snapshot_content_hash_v2(
    snapshot: ProviderRegistrySnapshot,
) -> str:
    """Recompute ``ProviderRegistry.snapshot()`` byte-for-byte from its full document."""

    document: dict[str, object] = {
        "execution_mode": snapshot.execution_mode.value,
        "live_send_enabled": snapshot.live_send_enabled,
        "sealed": snapshot.sealed,
        "registrations": [
            registration.model_dump(mode="json") for registration in snapshot.registrations
        ],
    }
    if snapshot.registry_purpose is RegistryPurpose.LIVE_SHADOW_READ_ONLY:
        document.update(
            {
                "registry_purpose": snapshot.registry_purpose.value,
                "source_policy_set_hash": snapshot.source_policy_set_hash,
                "source_fetch_policy_set_hash": snapshot.source_fetch_policy_set_hash,
                "source_fetch_admission_set_hash": snapshot.source_fetch_admission_set_hash,
                "network_policy_hash": snapshot.network_policy_hash,
            }
        )
    return canonical_sha256(document)


def _validated_live_shadow_provider_registry_snapshot_v2(
    snapshot: ProviderRegistrySnapshot,
) -> ProviderRegistrySnapshot:
    if type(snapshot) is not ProviderRegistrySnapshot:
        raise ValueError("V2 Provider registry snapshot must use the formal snapshot type")
    try:
        validated = ProviderRegistrySnapshot.model_validate_json(snapshot.model_dump_json())
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("V2 Provider registry snapshot is invalid") from error
    ordered_registrations = tuple(
        sorted(
            validated.registrations,
            key=lambda item: (item.provider_kind.value, item.provider_id),
        )
    )
    if (
        validated.execution_mode is not ExecutionMode.LIVE
        or validated.registry_purpose is not RegistryPurpose.LIVE_SHADOW_READ_ONLY
        or validated.live_send_enabled
        or not validated.sealed
        or validated.registrations != ordered_registrations
        or validated.source_policy_set_hash is None
        or validated.network_policy_hash is None
        or not hmac.compare_digest(
            validated.content_hash,
            provider_registry_snapshot_content_hash_v2(validated),
        )
    ):
        raise ValueError("V2 Provider registry snapshot is not a sealed LIVE Shadow snapshot")
    return validated


class NetworkDispatchSearchProviderDescriptorV2(_StrictTransferDTO):
    """Immutable runtime/receipt identity; binding identity comes only from a manifest."""

    schema_version: Literal["showra.growth.network-dispatch-search-provider.v2"] = (
        "showra.growth.network-dispatch-search-provider.v2"
    )
    provider_id: LedgerIdentifier
    provider_version: LedgerIdentifier
    provider_capabilities_hash: Sha256
    response_receipt_key_id: KeyIdentifier
    response_receipt_key_version: KeyIdentifier
    response_receipt_key_sha256: Sha256
    receipt_algorithm: Literal["HMAC-SHA256"] = "HMAC-SHA256"
    no_socket: Literal[True] = True
    customer_side_effects: Literal[False] = False
    provider_descriptor_hash: Sha256

    @model_validator(mode="after")
    def exact_provider_descriptor(self) -> NetworkDispatchSearchProviderDescriptorV2:
        if self.provider_descriptor_hash != network_dispatch_search_provider_descriptor_hash_v2(
            self
        ):
            raise ValueError("network dispatch Provider descriptor hash mismatch")
        return self


def network_dispatch_search_provider_document_v2(
    descriptor: NetworkDispatchSearchProviderDescriptorV2,
) -> dict[str, object]:
    return {
        "customer_side_effects": descriptor.customer_side_effects,
        "no_socket": descriptor.no_socket,
        "provider_capabilities_hash": descriptor.provider_capabilities_hash,
        "provider_id": descriptor.provider_id,
        "provider_version": descriptor.provider_version,
        "receipt_algorithm": descriptor.receipt_algorithm,
        "response_receipt_key_id": descriptor.response_receipt_key_id,
        "response_receipt_key_sha256": descriptor.response_receipt_key_sha256,
        "response_receipt_key_version": descriptor.response_receipt_key_version,
        "schema_version": descriptor.schema_version,
    }


def network_dispatch_search_provider_descriptor_hash_v2(
    value: NetworkDispatchSearchProviderDescriptorV2 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_search_provider_document_v2(value)
        if isinstance(value, NetworkDispatchSearchProviderDescriptorV2)
        else dict(value)
    )
    document.pop("provider_descriptor_hash", None)
    return canonical_sha256(document)


def network_dispatch_search_provider_descriptor_set_hash_v2(
    entries: tuple[
        tuple[
            NetworkDispatchSearchProviderBindingManifestV2,
            NetworkDispatchSearchProviderDescriptorV2,
        ],
        ...,
    ],
) -> str:
    if type(entries) is not tuple or not entries:
        raise ValueError("network dispatch Provider descriptor entries must be non-empty")
    if any(
        type(entry) is not tuple
        or len(entry) != 2
        or type(entry[0]) is not NetworkDispatchSearchProviderBindingManifestV2
        or type(entry[1]) is not NetworkDispatchSearchProviderDescriptorV2
        for entry in entries
    ):
        raise ValueError("network dispatch Provider descriptor entry is invalid")
    documents = sorted(
        (
            {
                "provider_binding_fingerprint": (
                    network_dispatch_search_provider_binding_fingerprint_v2(manifest)
                ),
                "provider_descriptor_hash": (
                    network_dispatch_search_provider_descriptor_hash_v2(descriptor)
                ),
            }
            for manifest, descriptor in entries
        ),
        key=lambda entry: str(entry["provider_binding_fingerprint"]),
    )
    return canonical_sha256(
        {
            "providers": documents,
            "schema_version": "showra.growth.network-dispatch-provider-descriptor-set.v2",
        }
    )


class SearchExecutionLineageV2(_StrictTransferDTO):
    """Production lineage binding A without the post-envelope binding B."""

    schema_version: Literal["showra.growth.search-execution-lineage.v2"] = (
        "showra.growth.search-execution-lineage.v2"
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
    provider_binding_fingerprint: Sha256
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
    temporal_activity_attempt: StrictInt = Field(ge=1)
    temporal_scheduled_at: AwareDatetime
    dispatch_nonce: Sha256
    network_workload_identity: SafeReference
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    revocation_epoch: StrictInt = Field(ge=1)
    dispatch_authorization_ref: DispatchAuthorizationRef
    dispatch_authorization_hash: Sha256
    dispatch_authorization_jti: UUID
    dispatch_authorization_signing_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_authorized_execution(self) -> SearchExecutionLineageV2:
        if self.expires_at <= self.issued_at:
            raise ValueError("execution lineage must expire after issuance")
        if self.expires_at - self.issued_at > timedelta(seconds=60):
            raise ValueError("V2 execution lineage lifetime exceeds dispatch authority")
        if self.temporal_scheduled_at > self.issued_at:
            raise ValueError("execution lineage predates its Temporal schedule")
        expected_suffix = f":epoch:{self.dispatch_authorization_signing_epoch}"
        if not self.dispatch_authorization_ref.endswith(expected_suffix):
            raise ValueError("execution lineage crossed dispatch authorization epoch")
        return self


def search_execution_lineage_v2_from_authorization(
    authorization: NetworkDispatchAuthorizationV2,
) -> SearchExecutionLineageV2:
    return SearchExecutionLineageV2(
        organization_id=str(authorization.organization_id),
        study_ref=str(authorization.study_id),
        search_run_ref=str(authorization.search_run_id),
        round_ordinal=authorization.round_ordinal,
        search_attempt_ref=str(authorization.search_attempt_id),
        operation_key=authorization.operation_key,
        provider_admission_ref=str(authorization.provider_admission_id),
        provider_admission_hash=authorization.provider_admission_hash,
        provider_binding_ref=str(authorization.provider_binding_id),
        provider_binding_fingerprint=authorization.provider_binding_fingerprint,
        provider_id=authorization.provider_id,
        provider_version=authorization.provider_version,
        provider_capabilities_hash=authorization.provider_capability_hash,
        provider_registry_hash=authorization.provider_registry_hash,
        source_policy_set_hash=authorization.source_policy_set_hash,
        source_policy_hash=authorization.source_policy_hash,
        network_policy_hash=authorization.network_policy_hash,
        query_hash=authorization.query_hash,
        execution_request_hash=authorization.execution_request_hash,
        request_nonce=authorization.request_nonce,
        temporal_namespace=authorization.temporal_namespace,
        temporal_workflow_id=authorization.temporal_workflow_id,
        temporal_workflow_run_id=authorization.temporal_workflow_run_id,
        temporal_activity_id=authorization.temporal_activity_id,
        temporal_activity_attempt=authorization.temporal_activity_attempt,
        temporal_scheduled_at=authorization.temporal_scheduled_at,
        dispatch_nonce=authorization.dispatch_nonce,
        network_workload_identity=authorization.network_worker_identity,
        issued_at=authorization.issued_at,
        expires_at=authorization.expires_at,
        revocation_epoch=authorization.lease_revocation_epoch,
        dispatch_authorization_ref=authorization.authorization_ref,
        dispatch_authorization_hash=authorization.authorization_hash,
        dispatch_authorization_jti=authorization.jti,
        dispatch_authorization_signing_epoch=authorization.signing_epoch,
    )


def _lineage_v2_matches_authorization(
    lineage: SearchExecutionLineageV2,
    authorization: NetworkDispatchAuthorizationV2,
) -> bool:
    return lineage == search_execution_lineage_v2_from_authorization(authorization)


def _provider_descriptor_v2_matches_manifest(
    manifest: NetworkDispatchSearchProviderBindingManifestV2,
    descriptor: NetworkDispatchSearchProviderDescriptorV2,
) -> bool:
    return (
        descriptor.provider_id == manifest.provider_id
        and descriptor.provider_version == manifest.provider_version
        and descriptor.provider_capabilities_hash == manifest.capability_hash
        and descriptor.response_receipt_key_id == manifest.response_receipt_key_id
        and descriptor.response_receipt_key_version == manifest.response_receipt_key_version
        and descriptor.provider_descriptor_hash
        == network_dispatch_search_provider_descriptor_hash_v2(descriptor)
    )


def _provider_manifest_v2_matches_registry_snapshot(
    manifest: NetworkDispatchSearchProviderBindingManifestV2,
    registry_snapshot: ProviderRegistrySnapshot,
) -> bool:
    search_registrations = tuple(
        registration
        for registration in registry_snapshot.registrations
        if registration.provider_kind is ProviderKind.SEARCH
    )
    return (
        len(search_registrations) == 1
        and manifest.registry_snapshot_hash == registry_snapshot.content_hash
        and manifest.source_policy_set_hash == registry_snapshot.source_policy_set_hash
        and manifest.network_policy_hash == registry_snapshot.network_policy_hash
        and search_registrations[0].provider_id == manifest.provider_id
        and search_registrations[0].provider_version == manifest.provider_version
        and search_registrations[0].capabilities_hash == manifest.capability_hash
    )


def _provider_registration_v2_matches_lineage(
    manifest: NetworkDispatchSearchProviderBindingManifestV2,
    descriptor: NetworkDispatchSearchProviderDescriptorV2,
    registry_snapshot: ProviderRegistrySnapshot,
    lineage: SearchExecutionLineageV2,
) -> bool:
    return (
        registry_snapshot.content_hash == lineage.provider_registry_hash
        and registry_snapshot.source_policy_set_hash == lineage.source_policy_set_hash
        and registry_snapshot.network_policy_hash == lineage.network_policy_hash
        and _provider_manifest_v2_matches_registry_snapshot(manifest, registry_snapshot)
        and manifest.registry_snapshot_hash == registry_snapshot.content_hash
        and str(manifest.organization_id) == lineage.organization_id
        and str(manifest.binding_id) == lineage.provider_binding_ref
        and network_dispatch_search_provider_binding_fingerprint_v2(manifest)
        == lineage.provider_binding_fingerprint
        and manifest.provider_id == lineage.provider_id
        and manifest.provider_version == lineage.provider_version
        and manifest.capability_hash == lineage.provider_capabilities_hash
        and manifest.source_policy_set_hash == lineage.source_policy_set_hash
        and manifest.source_policy_hash == lineage.source_policy_hash
        and manifest.network_policy_hash == lineage.network_policy_hash
        and descriptor.provider_id == lineage.provider_id
        and descriptor.provider_version == lineage.provider_version
        and descriptor.provider_capabilities_hash == lineage.provider_capabilities_hash
        and _provider_descriptor_v2_matches_manifest(manifest, descriptor)
    )


class FrozenSearchExecutionPayloadV2(_StrictTransferDTO):
    """Encrypted-only request payload; the raw capability is never a ref DTO."""

    schema_version: Literal["showra.growth.frozen-search-execution-payload.v2"] = (
        "showra.growth.frozen-search-execution-payload.v2"
    )
    lineage: SearchExecutionLineageV2
    dispatch_authorization: NetworkDispatchAuthorizationV2 = Field(repr=False)
    dispatch_capability_token: DispatchCapabilityToken = Field(repr=False, exclude=True)
    execution_request: LiveSearchExecutionRequestV1 = Field(repr=False)

    def __init__(self, **data: object) -> None:
        sanitized_error: ValidationError | None = None
        try:
            super().__init__(**data)
        except ValidationError as error:
            sanitized_error = ValidationError.from_exception_data(
                type(self).__name__,
                error.errors(include_url=False, include_input=False),
                hide_input=True,
            )
        if sanitized_error is not None:
            # Raise only after leaving the handler.  ``raise ... from None`` inside
            # it still preserves the original ValidationError in ``__context__``.
            data.clear()
            with suppress(Exception):
                self.__dict__.clear()
            _raise_sanitized_validation_error(sanitized_error)

    @model_validator(mode="after")
    def request_matches_authority(self) -> FrozenSearchExecutionPayloadV2:
        request = self.execution_request
        lineage = self.lineage
        invalid_authority = (
            not _lineage_v2_matches_authorization(lineage, self.dispatch_authorization)
            or request.search_attempt_ref != lineage.search_attempt_ref
            or request.provider_binding_ref != lineage.provider_binding_ref
            or request.request_nonce != lineage.request_nonce
            or request.provider_capabilities_hash != lineage.provider_capabilities_hash
            or request.query_hash != lineage.query_hash
            or canonical_sha256(request) != lineage.execution_request_hash
        )
        if invalid_authority:
            request = None
            lineage = None
            with suppress(Exception):
                self.__dict__.clear()
            raise ValueError("V2 execution payload crossed its dispatch authority")
        return self

    def __repr__(self) -> str:
        lineage = getattr(self, "lineage", "<unavailable>")
        return (
            f"{type(self).__name__}(lineage={lineage!r}, "
            "dispatch_authorization=<redacted>, "
            "dispatch_capability_token=<redacted>, execution_request=<redacted>)"
        )

    def __str__(self) -> str:
        return self.__repr__()


def _frozen_search_execution_payload_plaintext_v2(
    payload: FrozenSearchExecutionPayloadV2,
) -> bytes:
    """The only serializer allowed to expose the token, directly into encryption."""

    serialized: bytes | None = None
    serialization_failed = False
    try:
        serialized = _canonical_bytes(
            {
                "dispatch_authorization": payload.dispatch_authorization.model_dump(mode="json"),
                "dispatch_capability_token": payload.dispatch_capability_token,
                "execution_request": payload.execution_request.model_dump(mode="json"),
                "lineage": payload.lineage.model_dump(mode="json"),
                "schema_version": payload.schema_version,
            }
        )
    except Exception:
        serialization_failed = True
    if serialization_failed or serialized is None:
        del payload
        _raise_safe_transfer_error("TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
    return serialized


def _try_parse_frozen_search_execution_payload_plaintext_v2(
    plaintext: str | bytes | bytearray,
) -> tuple[FrozenSearchExecutionPayloadV2 | None, str | None]:
    """Contain all request/query fields and return only a payload or safe code."""

    decoded: object | None = None
    document: dict[str, object] | None = None
    capability: object | None = None
    lineage: SearchExecutionLineageV2 | None = None
    authorization: NetworkDispatchAuthorizationV2 | None = None
    execution_request: LiveSearchExecutionRequestV1 | None = None
    schema_version: object | None = None
    parsed: FrozenSearchExecutionPayloadV2 | None = None
    error_code: str | None = None
    try:
        decoded = json.loads(plaintext)
        if type(decoded) is not dict:
            raise TypeError("execution payload must be an object")
        document = decoded
        lineage = SearchExecutionLineageV2.model_validate_json(
            json.dumps(document.pop("lineage"), separators=(",", ":"))
        )
        authorization = NetworkDispatchAuthorizationV2.model_validate_json(
            json.dumps(document.pop("dispatch_authorization"), separators=(",", ":"))
        )
        execution_request = LiveSearchExecutionRequestV1.model_validate_json(
            json.dumps(document.pop("execution_request"), separators=(",", ":"))
        )
        capability = document.pop("dispatch_capability_token")
        schema_version = document.pop("schema_version")
        if document:
            raise ValueError("execution payload contains extra fields")
        parsed = FrozenSearchExecutionPayloadV2(
            schema_version=schema_version,
            lineage=lineage,
            dispatch_authorization=authorization,
            dispatch_capability_token=capability,
            execution_request=execution_request,
        )
    except Exception:
        error_code = "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    plaintext = b""
    capability = None
    if document is not None:
        document.clear()
    elif isinstance(decoded, (dict, list)):
        decoded.clear()
    decoded = None
    document = None
    lineage = None
    authorization = None
    execution_request = None
    schema_version = None
    if error_code is not None or parsed is None:
        parsed = None
        return None, error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    return parsed, None


def _parse_frozen_search_execution_payload_plaintext_v2(
    plaintext: str | bytes | bytearray,
) -> FrozenSearchExecutionPayloadV2:
    """Parse through a containment frame, then raise only after clearing input."""

    parsed, error_code = _try_parse_frozen_search_execution_payload_plaintext_v2(plaintext)
    plaintext = b""
    if error_code is not None or parsed is None:
        parsed = None
        _raise_safe_transfer_error(error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
    return parsed


class EncryptedSearchTransferRefV2(_StrictTransferDTO):
    """V2 ref safe for Temporal history; it never contains A, B or the raw token."""

    schema_version: Literal["showra.growth.encrypted-search-transfer-ref.v2"] = (
        "showra.growth.encrypted-search-transfer-ref.v2"
    )
    direction: TransferDirection
    object_ref: ObjectRef
    object_hash: Sha256
    plaintext_hash: Sha256
    lineage: SearchExecutionLineageV2
    lineage_hash: Sha256
    sender_signing_key: TransferKeyRefV1
    recipient_encryption_key: TransferKeyRefV1
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: StrictInt = Field(ge=1, le=_MAX_OBJECT_BYTES)
    object_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_v2_ref(self) -> EncryptedSearchTransferRefV2:
        if self.lineage_hash != canonical_sha256(self.lineage):
            raise ValueError("V2 transfer lineage hash mismatch")
        if (
            self.expires_at <= self.created_at
            or self.expires_at > self.lineage.expires_at
            or self.created_at < self.lineage.issued_at
        ):
            raise ValueError("V2 transfer object exceeded dispatch authority")
        return self


class NetworkDispatchEnvelopeBindingRefV2(_StrictTransferDTO):
    """Signed post-transfer B; contains hashes and signature, never the raw capability."""

    schema_version: Literal["showra.growth.network-dispatch-envelope-binding.v2"] = (
        "showra.growth.network-dispatch-envelope-binding.v2"
    )
    authorization_hash: Sha256
    authorization_id: UUID
    authorization_ref: DispatchAuthorizationRef
    binding_id: UUID
    binding_ref: DispatchEnvelopeBindingRef
    capability_token_sha256: Sha256
    expires_at: AwareDatetime
    initial_status: Literal["ISSUED"] = "ISSUED"
    issued_at: AwareDatetime
    jti: UUID
    network_worker_identity: LedgerIdentifier
    request_lineage_hash: Sha256
    request_object_hash: Sha256
    request_object_ref: ObjectRef
    request_plaintext_hash: Sha256
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)
    binding_hash: Sha256
    signature_b64: Ed25519SignatureB64

    @model_validator(mode="after")
    def exact_signed_binding(self) -> NetworkDispatchEnvelopeBindingRefV2:
        expected_authorization_ref = (
            f"network-dispatch-auth:{self.authorization_id}:epoch:{self.signing_epoch}"
        )
        expected_ref = (
            f"network-dispatch-envelope:{self.authorization_id}:epoch:{self.signing_epoch}"
        )
        if self.authorization_ref != expected_authorization_ref:
            raise ValueError("dispatch envelope authorization ref is not canonical")
        if self.binding_ref != expected_ref:
            raise ValueError("dispatch envelope binding ref is not canonical")
        if any(value.utcoffset() != timedelta(0) for value in (self.issued_at, self.expires_at)):
            raise ValueError("dispatch envelope timestamps must use UTC")
        if self.expires_at <= self.issued_at or self.expires_at - self.issued_at > timedelta(
            seconds=60
        ):
            raise ValueError("dispatch envelope time window is invalid")
        if self.binding_hash != network_dispatch_envelope_binding_hash_v2(self):
            raise ValueError("dispatch envelope binding hash mismatch")
        return self


def network_dispatch_envelope_binding_document_v2(
    binding: NetworkDispatchEnvelopeBindingRefV2,
) -> dict[str, object]:
    """Return the exact 19-key PostgreSQL canonical B document."""

    return {
        "authorization_hash": binding.authorization_hash,
        "authorization_id": str(binding.authorization_id),
        "authorization_ref": binding.authorization_ref,
        "binding_id": str(binding.binding_id),
        "binding_ref": binding.binding_ref,
        "capability_token_sha256": binding.capability_token_sha256,
        "expires_at": binding.expires_at.isoformat(),
        "initial_status": binding.initial_status,
        "issued_at": binding.issued_at.isoformat(),
        "jti": str(binding.jti),
        "network_worker_identity": binding.network_worker_identity,
        "request_lineage_hash": binding.request_lineage_hash,
        "request_object_hash": binding.request_object_hash,
        "request_object_ref": binding.request_object_ref,
        "request_plaintext_hash": binding.request_plaintext_hash,
        "schema_version": binding.schema_version,
        "signer_key_id": binding.signer_key_id,
        "signer_key_version": binding.signer_key_version,
        "signing_epoch": binding.signing_epoch,
    }


def network_dispatch_envelope_binding_hash_v2(
    value: NetworkDispatchEnvelopeBindingRefV2 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_envelope_binding_document_v2(value)
        if isinstance(value, NetworkDispatchEnvelopeBindingRefV2)
        else dict(value)
    )
    document.pop("binding_hash", None)
    document.pop("signature_b64", None)
    return canonical_sha256(document)


class CommittedNetworkDispatchStartV2(_StrictTransferDTO):
    """Exact strict result returned only after PostgreSQL commits ISSUED -> STARTED."""

    schema_version: Literal["showra.growth.committed-network-dispatch-start.v2"] = (
        "showra.growth.committed-network-dispatch-start.v2"
    )
    state: Literal["STARTED"] = "STARTED"
    organization_id: UUID
    authorization_id: UUID
    authorization_hash: Sha256
    binding_id: UUID
    binding_hash: Sha256
    jti: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    network_worker_identity: LedgerIdentifier
    started_at: AwareDatetime
    expires_at: AwareDatetime
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def exact_committed_start(self) -> CommittedNetworkDispatchStartV2:
        if (
            self.started_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.started_at >= self.expires_at
        ):
            raise ValueError("committed dispatch START window is invalid")
        return self


class StartedNetworkDispatchBindingEvidenceV2(_StrictTransferDTO):
    """Broker-signed proof that the DB START latch committed before Network I/O."""

    schema_version: Literal["showra.growth.started-network-dispatch-binding-evidence.v2"] = (
        "showra.growth.started-network-dispatch-binding-evidence.v2"
    )
    binding: NetworkDispatchEnvelopeBindingRefV2
    organization_id: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    status: Literal["STARTED"] = "STARTED"
    started_at: AwareDatetime
    started_by_workload: LedgerIdentifier
    expires_at: AwareDatetime
    start_permit_hash: Sha256
    signature_b64: Ed25519SignatureB64

    @model_validator(mode="after")
    def exact_start_evidence(self) -> StartedNetworkDispatchBindingEvidenceV2:
        binding = self.binding
        if (
            self.started_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.started_at < binding.issued_at
            or self.started_at >= binding.expires_at
            or self.started_by_workload != binding.network_worker_identity
            or self.expires_at != binding.expires_at
        ):
            raise ValueError("dispatch START evidence crossed signed binding B")
        if self.start_permit_hash != network_dispatch_start_permit_hash_v2(self):
            raise ValueError("dispatch START permit hash mismatch")
        return self


def network_dispatch_start_permit_document_v2(
    permit: StartedNetworkDispatchBindingEvidenceV2,
) -> dict[str, object]:
    binding = permit.binding
    return {
        "authorization_hash": binding.authorization_hash,
        "authorization_id": str(binding.authorization_id),
        "authorization_ref": binding.authorization_ref,
        "binding_hash": binding.binding_hash,
        "binding_id": str(binding.binding_id),
        "binding_ref": binding.binding_ref,
        "expires_at": permit.expires_at.isoformat(),
        "jti": str(binding.jti),
        "operation_key": permit.operation_key,
        "organization_id": str(permit.organization_id),
        "schema_version": permit.schema_version,
        "search_attempt_id": str(permit.search_attempt_id),
        "started_at": permit.started_at.isoformat(),
        "started_by_workload": permit.started_by_workload,
        "status": permit.status,
    }


def network_dispatch_start_permit_hash_v2(
    value: StartedNetworkDispatchBindingEvidenceV2 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_start_permit_document_v2(value)
        if isinstance(value, StartedNetworkDispatchBindingEvidenceV2)
        else dict(value)
    )
    document.pop("start_permit_hash", None)
    document.pop("signature_b64", None)
    return canonical_sha256(document)


class NetworkDispatchExecutionClaimV2(_StrictTransferDTO):
    """Durable, one-use Network admission written before request read or Provider I/O."""

    schema_version: Literal["showra.growth.network-dispatch-execution-claim.v2"] = (
        "showra.growth.network-dispatch-execution-claim.v2"
    )
    start_permit_hash: Sha256
    binding_hash: Sha256
    authorization_hash: Sha256
    organization_id: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    network_worker_identity: LedgerIdentifier
    request_object_ref: ObjectRef
    request_object_hash: Sha256
    request_plaintext_hash: Sha256
    request_lineage_hash: Sha256
    claimed_at: AwareDatetime
    expires_at: AwareDatetime
    status: Literal["CLAIMED"] = "CLAIMED"
    claim_hash: Sha256

    @model_validator(mode="after")
    def exact_execution_claim(self) -> NetworkDispatchExecutionClaimV2:
        if (
            self.claimed_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.claimed_at >= self.expires_at
        ):
            raise ValueError("network dispatch execution claim window is invalid")
        if self.claim_hash != network_dispatch_execution_claim_hash_v2(self):
            raise ValueError("network dispatch execution claim hash mismatch")
        return self


def network_dispatch_execution_claim_hash_v2(
    value: NetworkDispatchExecutionClaimV2 | Mapping[str, object],
) -> str:
    if isinstance(value, NetworkDispatchExecutionClaimV2):
        document: dict[str, object] = {
            "authorization_hash": value.authorization_hash,
            "binding_hash": value.binding_hash,
            "claimed_at": value.claimed_at.isoformat(),
            "expires_at": value.expires_at.isoformat(),
            "network_worker_identity": value.network_worker_identity,
            "operation_key": value.operation_key,
            "organization_id": str(value.organization_id),
            "request_lineage_hash": value.request_lineage_hash,
            "request_object_hash": value.request_object_hash,
            "request_object_ref": value.request_object_ref,
            "request_plaintext_hash": value.request_plaintext_hash,
            "schema_version": value.schema_version,
            "search_attempt_id": str(value.search_attempt_id),
            "start_permit_hash": value.start_permit_hash,
            "status": value.status,
        }
    else:
        document = dict(value)
        document.pop("claim_hash", None)
        document.setdefault(
            "schema_version",
            "showra.growth.network-dispatch-execution-claim.v2",
        )
        document.setdefault("status", "CLAIMED")
    return canonical_sha256(document)


class NetworkDispatchExecutionAdmissionStatus(StrEnum):
    AUTHORIZED = "AUTHORIZED"
    RECOVERED_RESULT = "RECOVERED_RESULT"


class NetworkDispatchSearchOutcomeStatus(StrEnum):
    RESULT_STAGED = "RESULT_STAGED"
    RESULT_RECOVERED = "RESULT_RECOVERED"


@dataclass(frozen=True, slots=True)
class NetworkDispatchExecutionAdmissionV2:
    """Network-local outcome containing only a capability-free execution request."""

    status: NetworkDispatchExecutionAdmissionStatus
    execution_claim: NetworkDispatchExecutionClaimV2
    execution_request: LiveSearchExecutionRequestV1 | None = field(
        default=None,
        repr=False,
    )
    recovered_result_ref: EncryptedSearchTransferRefV2 | None = None

    def __post_init__(self) -> None:
        authorized = self.status is NetworkDispatchExecutionAdmissionStatus.AUTHORIZED
        if authorized != (self.execution_request is not None):
            raise ValueError("authorized admission must contain exactly one execution request")
        if authorized == (self.recovered_result_ref is not None):
            raise ValueError("network admission must choose payload or recovered result")

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(status={self.status!r}, "
            f"execution_claim={self.execution_claim!r}, "
            "execution_request=<redacted>, "
            f"recovered_result_ref={self.recovered_result_ref!r})"
        )


class NetworkDispatchSearchOutcomeV2(_StrictTransferDTO):
    """Ref-only result of the sole provider-owning V2 execution entry point."""

    schema_version: Literal["showra.growth.network-dispatch-search-outcome.v2"] = (
        "showra.growth.network-dispatch-search-outcome.v2"
    )
    status: NetworkDispatchSearchOutcomeStatus
    result_ref: EncryptedSearchTransferRefV2


class FrozenSearchResultPayloadV2(_StrictTransferDTO):
    schema_version: Literal["showra.growth.frozen-search-result-payload.v2"] = (
        "showra.growth.frozen-search-result-payload.v2"
    )
    lineage: SearchExecutionLineageV2
    execution_request_hash: Sha256
    dispatch_binding: StartedNetworkDispatchBindingEvidenceV2
    result_page: LiveSearchResultPageV1

    @model_validator(mode="after")
    def result_matches_started_dispatch(self) -> FrozenSearchResultPayloadV2:
        page = self.result_page
        lineage = self.lineage
        binding = self.dispatch_binding.binding
        if (
            self.execution_request_hash != lineage.execution_request_hash
            or page.search_attempt_ref != lineage.search_attempt_ref
            or page.provider_binding_ref != lineage.provider_binding_ref
            or page.provider_id != lineage.provider_id
            or page.request_nonce != lineage.request_nonce
            or page.provider_capabilities_hash != lineage.provider_capabilities_hash
            or page.query_hash != lineage.query_hash
            or binding.authorization_ref != lineage.dispatch_authorization_ref
            or binding.authorization_hash != lineage.dispatch_authorization_hash
            or binding.jti != lineage.dispatch_authorization_jti
            or binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
            or binding.request_lineage_hash != canonical_sha256(lineage)
            or binding.network_worker_identity != lineage.network_workload_identity
        ):
            raise ValueError("V2 search result crossed dispatch binding B")
        return self


class StagedNetworkDispatchRequestV2(_StrictTransferDTO):
    """Ref-only broker output safe for persistence and Temporal history."""

    schema_version: Literal["showra.growth.staged-network-dispatch-request.v2"] = (
        "showra.growth.staged-network-dispatch-request.v2"
    )
    request_ref: EncryptedSearchTransferRefV2
    binding: NetworkDispatchEnvelopeBindingRefV2

    @model_validator(mode="after")
    def exact_staged_request(self) -> StagedNetworkDispatchRequestV2:
        lineage = self.request_ref.lineage
        binding = self.binding
        if (
            self.request_ref.direction is not TransferDirection.EXECUTION_REQUEST
            or binding.authorization_ref != lineage.dispatch_authorization_ref
            or binding.authorization_hash != lineage.dispatch_authorization_hash
            or binding.jti != lineage.dispatch_authorization_jti
            or binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
            or binding.network_worker_identity != lineage.network_workload_identity
            or binding.request_object_ref != self.request_ref.object_ref
            or binding.request_object_hash != self.request_ref.object_hash
            or binding.request_plaintext_hash != self.request_ref.plaintext_hash
            or binding.request_lineage_hash != self.request_ref.lineage_hash
        ):
            raise ValueError("staged V2 request crossed dispatch binding B")
        return self


class _NetworkDispatchSigningKeyMetadataV2(_StrictTransferDTO):
    key_id: LedgerIdentifier
    key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)


def _validate_sha256_text(value: object, label: str) -> str:
    if type(value) is not str or not value.startswith("sha256:"):
        raise ValueError(f"{label} is invalid")
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError(f"{label} is invalid")
    return value


def ed25519_public_key_sha256_v2(public_key: Ed25519PublicKey) -> str:
    _require_key_type(public_key, Ed25519PublicKey, "dispatch binding public key")
    raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return _sha256_bytes(raw)


@dataclass(frozen=True, slots=True)
class NetworkDispatchBindingSigningKeyV2:
    key_id: str
    key_version: str
    signing_epoch: int
    public_key_sha256: str
    private_key: Ed25519PrivateKey = field(repr=False)

    def __post_init__(self) -> None:
        _NetworkDispatchSigningKeyMetadataV2(
            key_id=self.key_id,
            key_version=self.key_version,
            signing_epoch=self.signing_epoch,
        )
        _require_key_type(self.private_key, Ed25519PrivateKey, "dispatch binding private key")
        _validate_sha256_text(self.public_key_sha256, "dispatch public key pin")
        if not hmac.compare_digest(
            self.public_key_sha256,
            ed25519_public_key_sha256_v2(self.private_key.public_key()),
        ):
            raise ValueError("dispatch private key does not match its pinned public key")

    def sign_binding_hash(self, binding_hash: str) -> str:
        _validate_sha256_text(binding_hash, "dispatch binding hash")
        signature = self.private_key.sign(
            _NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V2 + binding_hash.encode("ascii")
        )
        return base64.b64encode(signature).decode("ascii")

    def sign_start_permit_hash(self, start_permit_hash: str) -> str:
        _validate_sha256_text(start_permit_hash, "dispatch START permit hash")
        signature = self.private_key.sign(
            _NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V2 + start_permit_hash.encode("ascii")
        )
        return base64.b64encode(signature).decode("ascii")

    def verification_key(self) -> NetworkDispatchBindingVerificationKeyV2:
        return NetworkDispatchBindingVerificationKeyV2(
            key_id=self.key_id,
            key_version=self.key_version,
            signing_epoch=self.signing_epoch,
            public_key_sha256=self.public_key_sha256,
            public_key=self.private_key.public_key(),
        )


@dataclass(frozen=True, slots=True)
class NetworkDispatchBindingVerificationKeyV2:
    key_id: str
    key_version: str
    signing_epoch: int
    public_key_sha256: str
    public_key: Ed25519PublicKey = field(repr=False)

    def __post_init__(self) -> None:
        _NetworkDispatchSigningKeyMetadataV2(
            key_id=self.key_id,
            key_version=self.key_version,
            signing_epoch=self.signing_epoch,
        )
        _require_key_type(self.public_key, Ed25519PublicKey, "dispatch binding public key")
        _validate_sha256_text(self.public_key_sha256, "dispatch public key pin")
        if not hmac.compare_digest(
            self.public_key_sha256,
            ed25519_public_key_sha256_v2(self.public_key),
        ):
            raise ValueError("dispatch verification key does not match its public key pin")


@dataclass(frozen=True, slots=True)
class NetworkDispatchBindingVerifierKeyringV2:
    keys: tuple[NetworkDispatchBindingVerificationKeyV2, ...] = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.keys) is not tuple or not self.keys:
            raise ValueError("dispatch binding verifier keyring must be non-empty")
        identities = {
            (key.key_id, key.key_version, key.signing_epoch)
            for key in self.keys
            if isinstance(key, NetworkDispatchBindingVerificationKeyV2)
        }
        if len(identities) != len(self.keys):
            raise ValueError("dispatch binding verifier keyring contains invalid or duplicate keys")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(keys=<redacted:{len(self.keys)}>)"

    def verify(
        self,
        binding: NetworkDispatchEnvelopeBindingRefV2,
    ) -> NetworkDispatchEnvelopeBindingRefV2:
        try:
            validated = NetworkDispatchEnvelopeBindingRefV2.model_validate_json(
                binding.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_BINDING_INVALID") from error
        identity = (
            validated.signer_key_id,
            validated.signer_key_version,
            validated.signing_epoch,
        )
        key = next(
            (
                candidate
                for candidate in self.keys
                if (candidate.key_id, candidate.key_version, candidate.signing_epoch) == identity
            ),
            None,
        )
        if key is None:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_SIGNING_KEY_UNTRUSTED")
        try:
            signature = base64.b64decode(validated.signature_b64, validate=True)
            key.public_key.verify(
                signature,
                _NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V2
                + validated.binding_hash.encode("ascii"),
            )
        except (InvalidSignature, ValueError) as error:
            raise EncryptedTransferError(
                "TRANSFER_V2_DISPATCH_BINDING_SIGNATURE_INVALID"
            ) from error
        return validated

    def verify_start_permit(
        self,
        permit: StartedNetworkDispatchBindingEvidenceV2,
    ) -> StartedNetworkDispatchBindingEvidenceV2:
        try:
            validated = StartedNetworkDispatchBindingEvidenceV2.model_validate_json(
                permit.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_START_EVIDENCE_INVALID") from error
        binding = self.verify(validated.binding)
        identity = (
            binding.signer_key_id,
            binding.signer_key_version,
            binding.signing_epoch,
        )
        key = next(
            (
                candidate
                for candidate in self.keys
                if (candidate.key_id, candidate.key_version, candidate.signing_epoch) == identity
            ),
            None,
        )
        if key is None:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_SIGNING_KEY_UNTRUSTED")
        try:
            signature = base64.b64decode(validated.signature_b64, validate=True)
            key.public_key.verify(
                signature,
                _NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V2
                + validated.start_permit_hash.encode("ascii"),
            )
        except (InvalidSignature, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_START_SIGNATURE_INVALID") from error
        return validated


@dataclass(frozen=True, slots=True)
class DeterministicHmacDispatchCapabilityDeriverV2:
    key_id: str
    key_version: str
    derivation_epoch: int
    secret_sha256: str
    secret: bytes = field(repr=False)

    def __post_init__(self) -> None:
        _NetworkDispatchSigningKeyMetadataV2(
            key_id=self.key_id,
            key_version=self.key_version,
            signing_epoch=self.derivation_epoch,
        )
        if type(self.secret) is not bytes or len(self.secret) < 32:
            raise ValueError("dispatch capability HMAC secret must contain at least 32 bytes")
        object.__setattr__(self, "secret", bytes(self.secret))
        _validate_sha256_text(self.secret_sha256, "dispatch capability secret pin")
        if not hmac.compare_digest(self.secret_sha256, _sha256_bytes(self.secret)):
            raise ValueError("dispatch capability secret does not match its pin")

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(key_id={self.key_id!r}, "
            f"key_version={self.key_version!r}, derivation_epoch={self.derivation_epoch!r}, "
            f"secret_sha256={self.secret_sha256!r}, secret=<redacted>)"
        )

    def derive(self, authorization: NetworkDispatchAuthorizationV2) -> str:
        try:
            validated = NetworkDispatchAuthorizationV2.model_validate_json(
                authorization.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("dispatch authorization is invalid") from error
        if (
            validated.signer_key_id != self.key_id
            or validated.signer_key_version != self.key_version
            or validated.signing_epoch != self.derivation_epoch
        ):
            raise ValueError("dispatch capability deriver crossed authorization key epoch")
        projection = {
            "authorization_hash": validated.authorization_hash,
            "authorization_ref": validated.authorization_ref,
            "jti": str(validated.jti),
            "key_id": self.key_id,
            "key_version": self.key_version,
            "operation_key": validated.operation_key,
            "organization_id": str(validated.organization_id),
            "schema_version": "showra.growth.network-dispatch-capability-kdf.v2",
            "search_attempt_id": str(validated.search_attempt_id),
            "signing_epoch": self.derivation_epoch,
        }
        digest = hmac.new(
            self.secret,
            _NETWORK_DISPATCH_CAPABILITY_DOMAIN_V2 + _canonical_bytes(projection),
            hashlib.sha256,
        ).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True, slots=True)
class NetworkDispatchBrokerAuthorityBundleV2:
    """One pinned signer+KDF authority; rotation requires a new identity triple."""

    signing_key: NetworkDispatchBindingSigningKeyV2 = field(repr=False)
    capability_deriver: DeterministicHmacDispatchCapabilityDeriverV2 = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.signing_key, NetworkDispatchBindingSigningKeyV2):
            raise TypeError("dispatch authority bundle signing key is invalid")
        if not isinstance(
            self.capability_deriver,
            DeterministicHmacDispatchCapabilityDeriverV2,
        ):
            raise TypeError("dispatch authority bundle capability deriver is invalid")
        if self.identity != (
            self.capability_deriver.key_id,
            self.capability_deriver.key_version,
            self.capability_deriver.derivation_epoch,
        ):
            raise ValueError("dispatch authority signer and capability KDF identities differ")

    @property
    def identity(self) -> tuple[str, str, int]:
        return (
            self.signing_key.key_id,
            self.signing_key.key_version,
            self.signing_key.signing_epoch,
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(identity={self.identity!r}, "
            f"public_key_sha256={self.signing_key.public_key_sha256!r}, "
            f"capability_secret_sha256={self.capability_deriver.secret_sha256!r}, "
            "key_material=<redacted>)"
        )


@dataclass(frozen=True, slots=True)
class NetworkDispatchBrokerAuthorityRegistryV2:
    """Immutable startup-pinned registry; callers cannot inject sign/verify callbacks."""

    authorities: tuple[NetworkDispatchBrokerAuthorityBundleV2, ...] = field(repr=False)
    active_identity: tuple[str, str, int]

    def __post_init__(self) -> None:
        if type(self.authorities) is not tuple or not self.authorities:
            raise ValueError("dispatch broker authority registry must be non-empty")
        identities = {
            authority.identity
            for authority in self.authorities
            if isinstance(authority, NetworkDispatchBrokerAuthorityBundleV2)
        }
        if len(identities) != len(self.authorities):
            raise ValueError("dispatch broker authority registry has invalid or duplicate identity")
        if (
            type(self.active_identity) is not tuple
            or len(self.active_identity) != 3
            or self.active_identity not in identities
        ):
            raise ValueError("dispatch broker active authority identity is not pinned")

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(active_identity={self.active_identity!r}, "
            f"authorities=<redacted:{len(self.authorities)}>)"
        )

    def _authority_for(
        self,
        authorization: NetworkDispatchAuthorizationV2,
    ) -> NetworkDispatchBrokerAuthorityBundleV2:
        try:
            validated = NetworkDispatchAuthorizationV2.model_validate_json(
                authorization.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_AUTHORIZATION_INVALID") from error
        identity = (
            validated.signer_key_id,
            validated.signer_key_version,
            validated.signing_epoch,
        )
        authority = next(
            (candidate for candidate in self.authorities if candidate.identity == identity),
            None,
        )
        if authority is None:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_AUTHORITY_UNTRUSTED")
        return authority

    def _derive_capability(self, authorization: NetworkDispatchAuthorizationV2) -> str:
        authority = self._authority_for(authorization)
        try:
            return authority.capability_deriver.derive(authorization)
        except ValueError as error:
            raise EncryptedTransferError(
                "TRANSFER_V2_DISPATCH_CAPABILITY_DERIVATION_FAILED"
            ) from error

    def capability_token_sha256(
        self,
        authorization: NetworkDispatchAuthorizationV2,
    ) -> str:
        """Re-derive then immediately hash; the raw capability never crosses the facade."""

        capability: str | None = None
        capability_hash: str | None = None
        error_code: str | None = None
        try:
            capability = self._derive_capability(authorization)
            capability_hash = dispatch_capability_token_sha256_v2(capability)
        except EncryptedTransferError as error:
            error_code = error.code
        except Exception:
            error_code = "TRANSFER_V2_DISPATCH_CAPABILITY_DERIVATION_FAILED"
        capability = None
        if error_code is not None or capability_hash is None:
            _raise_safe_transfer_error(
                error_code or "TRANSFER_V2_DISPATCH_CAPABILITY_DERIVATION_FAILED"
            )
        return capability_hash

    def capability_token_sha256_for_bound_request(
        self,
        *,
        lineage: SearchExecutionLineageV2,
        binding: NetworkDispatchEnvelopeBindingRefV2,
    ) -> str:
        """Crash-safe re-derivation from ref-only lineage plus a verified signed B."""

        try:
            validated_lineage = SearchExecutionLineageV2.model_validate_json(
                lineage.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_EXECUTION_LINEAGE_INVALID") from error
        validated_binding = self.verifier_keyring().verify(binding)
        identity = (
            validated_binding.signer_key_id,
            validated_binding.signer_key_version,
            validated_binding.signing_epoch,
        )
        authority = next(
            (candidate for candidate in self.authorities if candidate.identity == identity),
            None,
        )
        if authority is None:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_AUTHORITY_UNTRUSTED")
        if (
            validated_binding.authorization_ref != validated_lineage.dispatch_authorization_ref
            or validated_binding.authorization_hash != validated_lineage.dispatch_authorization_hash
            or validated_binding.jti != validated_lineage.dispatch_authorization_jti
            or validated_binding.signing_epoch
            != validated_lineage.dispatch_authorization_signing_epoch
            or validated_binding.network_worker_identity
            != validated_lineage.network_workload_identity
            or validated_binding.request_lineage_hash != canonical_sha256(validated_lineage)
        ):
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_BINDING_MISMATCH")
        projection = {
            "authorization_hash": validated_binding.authorization_hash,
            "authorization_ref": validated_binding.authorization_ref,
            "jti": str(validated_binding.jti),
            "key_id": authority.capability_deriver.key_id,
            "key_version": authority.capability_deriver.key_version,
            "operation_key": validated_lineage.operation_key,
            "organization_id": validated_lineage.organization_id,
            "schema_version": "showra.growth.network-dispatch-capability-kdf.v2",
            "search_attempt_id": validated_lineage.search_attempt_ref,
            "signing_epoch": authority.capability_deriver.derivation_epoch,
        }
        capability: str | None = None
        capability_hash: str | None = None
        derivation_failed = False
        try:
            capability = (
                base64.urlsafe_b64encode(
                    hmac.new(
                        authority.capability_deriver.secret,
                        _NETWORK_DISPATCH_CAPABILITY_DOMAIN_V2 + _canonical_bytes(projection),
                        hashlib.sha256,
                    ).digest()
                )
                .decode("ascii")
                .rstrip("=")
            )
            capability_hash = dispatch_capability_token_sha256_v2(capability)
        except Exception:
            derivation_failed = True
        capability = None
        if derivation_failed or capability_hash is None:
            _raise_safe_transfer_error("TRANSFER_V2_DISPATCH_CAPABILITY_DERIVATION_FAILED")
        if not hmac.compare_digest(
            capability_hash,
            validated_binding.capability_token_sha256,
        ):
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_CAPABILITY_HASH_MISMATCH")
        return capability_hash

    def build_binding(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV2,
        request_ref: EncryptedSearchTransferRefV2,
        binding_id: UUID,
    ) -> NetworkDispatchEnvelopeBindingRefV2:
        authority = self._authority_for(authorization)
        try:
            validated_ref = EncryptedSearchTransferRefV2.model_validate_json(
                request_ref.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_REQUEST_REF_INVALID") from error
        if (
            type(binding_id) is not UUID
            or validated_ref.direction is not TransferDirection.EXECUTION_REQUEST
            or not _lineage_v2_matches_authorization(validated_ref.lineage, authorization)
            or validated_ref.lineage_hash != canonical_sha256(validated_ref.lineage)
        ):
            raise EncryptedTransferError("TRANSFER_V2_BINDING_REQUEST_MISMATCH")
        capability_hash = self.capability_token_sha256(authorization)
        document: dict[str, object] = {
            "authorization_hash": authorization.authorization_hash,
            "authorization_id": str(authorization.authorization_id),
            "authorization_ref": authorization.authorization_ref,
            "binding_id": str(binding_id),
            "binding_ref": (
                f"network-dispatch-envelope:{authorization.authorization_id}:"
                f"epoch:{authorization.signing_epoch}"
            ),
            "capability_token_sha256": capability_hash,
            "expires_at": authorization.expires_at.isoformat(),
            "initial_status": "ISSUED",
            "issued_at": authorization.issued_at.isoformat(),
            "jti": str(authorization.jti),
            "network_worker_identity": authorization.network_worker_identity,
            "request_lineage_hash": validated_ref.lineage_hash,
            "request_object_hash": validated_ref.object_hash,
            "request_object_ref": validated_ref.object_ref,
            "request_plaintext_hash": validated_ref.plaintext_hash,
            "schema_version": "showra.growth.network-dispatch-envelope-binding.v2",
            "signer_key_id": authorization.signer_key_id,
            "signer_key_version": authorization.signer_key_version,
            "signing_epoch": authorization.signing_epoch,
        }
        binding_hash = network_dispatch_envelope_binding_hash_v2(document)
        signature = authority.signing_key.sign_binding_hash(binding_hash)
        return NetworkDispatchEnvelopeBindingRefV2(
            authorization_hash=authorization.authorization_hash,
            authorization_id=authorization.authorization_id,
            authorization_ref=authorization.authorization_ref,
            binding_id=binding_id,
            binding_ref=str(document["binding_ref"]),
            capability_token_sha256=str(document["capability_token_sha256"]),
            expires_at=authorization.expires_at,
            issued_at=authorization.issued_at,
            jti=authorization.jti,
            network_worker_identity=authorization.network_worker_identity,
            request_lineage_hash=validated_ref.lineage_hash,
            request_object_hash=validated_ref.object_hash,
            request_object_ref=validated_ref.object_ref,
            request_plaintext_hash=validated_ref.plaintext_hash,
            signer_key_id=authorization.signer_key_id,
            signer_key_version=authorization.signer_key_version,
            signing_epoch=authorization.signing_epoch,
            binding_hash=binding_hash,
            signature_b64=signature,
        )

    def sign_committed_start(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV2,
        binding: NetworkDispatchEnvelopeBindingRefV2,
        committed_start: CommittedNetworkDispatchStartV2,
    ) -> StartedNetworkDispatchBindingEvidenceV2:
        """Sign only after the facade's PostgreSQL ISSUED->STARTED CAS commits."""

        authority = self._authority_for(authorization)
        validated_binding = self.verifier_keyring().verify(binding)
        try:
            validated_start = CommittedNetworkDispatchStartV2.model_validate_json(
                committed_start.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_COMMITTED_START_INVALID") from error
        if (
            validated_binding.authorization_id != authorization.authorization_id
            or validated_binding.authorization_ref != authorization.authorization_ref
            or validated_binding.authorization_hash != authorization.authorization_hash
            or validated_binding.jti != authorization.jti
            or validated_binding.signer_key_id != authorization.signer_key_id
            or validated_binding.signer_key_version != authorization.signer_key_version
            or validated_binding.signing_epoch != authorization.signing_epoch
            or validated_binding.network_worker_identity != authorization.network_worker_identity
            or validated_binding.issued_at != authorization.issued_at
            or validated_binding.expires_at != authorization.expires_at
            or validated_start.organization_id != authorization.organization_id
            or validated_start.authorization_id != authorization.authorization_id
            or validated_start.authorization_hash != authorization.authorization_hash
            or validated_start.binding_id != validated_binding.binding_id
            or validated_start.binding_hash != validated_binding.binding_hash
            or validated_start.jti != authorization.jti
            or validated_start.search_attempt_id != authorization.search_attempt_id
            or validated_start.operation_key != authorization.operation_key
            or validated_start.network_worker_identity != authorization.network_worker_identity
            or validated_start.started_at < validated_binding.issued_at
            or validated_start.started_at >= validated_binding.expires_at
            or validated_start.expires_at != validated_binding.expires_at
            or validated_start.signer_key_id != authorization.signer_key_id
            or validated_start.signer_key_version != authorization.signer_key_version
            or validated_start.signing_epoch != authorization.signing_epoch
        ):
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_START_AUTHORITY_MISMATCH")
        document: dict[str, object] = {
            "authorization_hash": validated_binding.authorization_hash,
            "authorization_id": str(validated_binding.authorization_id),
            "authorization_ref": validated_binding.authorization_ref,
            "binding_hash": validated_binding.binding_hash,
            "binding_id": str(validated_binding.binding_id),
            "binding_ref": validated_binding.binding_ref,
            "expires_at": validated_start.expires_at.isoformat(),
            "jti": str(validated_binding.jti),
            "operation_key": validated_start.operation_key,
            "organization_id": str(validated_start.organization_id),
            "schema_version": ("showra.growth.started-network-dispatch-binding-evidence.v2"),
            "search_attempt_id": str(validated_start.search_attempt_id),
            "started_at": validated_start.started_at.isoformat(),
            "started_by_workload": validated_start.network_worker_identity,
            "status": "STARTED",
        }
        start_permit_hash = network_dispatch_start_permit_hash_v2(document)
        signature = authority.signing_key.sign_start_permit_hash(start_permit_hash)
        try:
            return StartedNetworkDispatchBindingEvidenceV2.model_validate(
                {
                    "binding": validated_binding,
                    "organization_id": validated_start.organization_id,
                    "search_attempt_id": validated_start.search_attempt_id,
                    "operation_key": validated_start.operation_key,
                    "status": "STARTED",
                    "started_at": validated_start.started_at,
                    "started_by_workload": validated_start.network_worker_identity,
                    "expires_at": validated_start.expires_at,
                    "start_permit_hash": start_permit_hash,
                    "signature_b64": signature,
                }
            )
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_DISPATCH_START_EVIDENCE_INVALID") from error

    def verifier_keyring(self) -> NetworkDispatchBindingVerifierKeyringV2:
        return NetworkDispatchBindingVerifierKeyringV2(
            keys=tuple(authority.signing_key.verification_key() for authority in self.authorities)
        )


def dispatch_capability_token_sha256_v2(token: str) -> str:
    if type(token) is not str:
        token = ""
        _raise_safe_value_error("dispatch capability token is invalid")
    invalid_encoding = False
    try:
        encoded = token.encode("ascii")
    except UnicodeEncodeError:
        invalid_encoding = True
        encoded = b""
    if invalid_encoding:
        token = ""
        _raise_safe_value_error("dispatch capability token is invalid")
    if len(token) != 43 or any(
        character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
        for character in token
    ):
        token = ""
        encoded = b""
        _raise_safe_value_error("dispatch capability token is invalid")
    return _sha256_bytes(encoded)


def verify_network_dispatch_binding_for_request_v2(
    *,
    request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    binding: NetworkDispatchEnvelopeBindingRefV2,
    verifier_keyring: NetworkDispatchBindingVerifierKeyringV2,
    now: datetime,
) -> NetworkDispatchEnvelopeBindingRefV2:
    """Fail closed before decrypt/I/O; V1 is no-socket-only and production-blocked."""

    if not isinstance(request_ref, EncryptedSearchTransferRefV2):
        raise EncryptedTransferError("TRANSFER_V1_PRODUCTION_HARD_BLOCKED")
    validated_now = _validate_now(now)
    try:
        validated_ref = EncryptedSearchTransferRefV2.model_validate_json(
            request_ref.model_dump_json()
        )
    except (AttributeError, TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_V2_REQUEST_REF_INVALID") from error
    validated_binding = verifier_keyring.verify(binding)
    lineage = validated_ref.lineage
    if (
        validated_ref.direction is not TransferDirection.EXECUTION_REQUEST
        or not validated_binding.issued_at <= validated_now < validated_binding.expires_at
        or validated_binding.authorization_ref != lineage.dispatch_authorization_ref
        or validated_binding.authorization_hash != lineage.dispatch_authorization_hash
        or validated_binding.jti != lineage.dispatch_authorization_jti
        or validated_binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
        or validated_binding.network_worker_identity != lineage.network_workload_identity
        or validated_binding.request_object_ref != validated_ref.object_ref
        or validated_binding.request_object_hash != validated_ref.object_hash
        or validated_binding.request_plaintext_hash != validated_ref.plaintext_hash
        or validated_binding.request_lineage_hash != validated_ref.lineage_hash
    ):
        raise EncryptedTransferError("TRANSFER_V2_DISPATCH_BINDING_MISMATCH")
    return validated_binding


def verify_started_network_dispatch_for_request_v2(
    *,
    request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    started_binding: StartedNetworkDispatchBindingEvidenceV2,
    verifier_keyring: NetworkDispatchBindingVerifierKeyringV2,
    now: datetime,
) -> StartedNetworkDispatchBindingEvidenceV2:
    validated_now = _validate_now(now)
    validated_start = verifier_keyring.verify_start_permit(started_binding)
    verify_network_dispatch_binding_for_request_v2(
        request_ref=request_ref,
        binding=validated_start.binding,
        verifier_keyring=verifier_keyring,
        now=validated_now,
    )
    if not isinstance(request_ref, EncryptedSearchTransferRefV2):
        raise EncryptedTransferError("TRANSFER_V1_PRODUCTION_HARD_BLOCKED")
    lineage = request_ref.lineage
    if (
        validated_start.started_at > validated_now
        or str(validated_start.organization_id) != lineage.organization_id
        or str(validated_start.search_attempt_id) != lineage.search_attempt_ref
        or validated_start.operation_key != lineage.operation_key
        or validated_start.started_by_workload != lineage.network_workload_identity
    ):
        raise EncryptedTransferError("TRANSFER_V2_DISPATCH_START_EVIDENCE_INVALID")
    return validated_start


def verify_frozen_search_execution_payload_v2(
    *,
    payload: FrozenSearchExecutionPayloadV2,
    binding: NetworkDispatchEnvelopeBindingRefV2,
) -> FrozenSearchExecutionPayloadV2:
    validated: FrozenSearchExecutionPayloadV2 | None = None
    authorization: NetworkDispatchAuthorizationV2 | None = None
    lineage: SearchExecutionLineageV2 | None = None
    error_code: str | None = None
    try:
        validated = _parse_frozen_search_execution_payload_plaintext_v2(
            _frozen_search_execution_payload_plaintext_v2(payload)
        )
        validated_binding = NetworkDispatchEnvelopeBindingRefV2.model_validate_json(
            binding.model_dump_json()
        )
        authorization = validated.dispatch_authorization
        lineage = validated.lineage
        if (
            validated_binding.authorization_id != authorization.authorization_id
            or validated_binding.authorization_ref != authorization.authorization_ref
            or validated_binding.authorization_hash != authorization.authorization_hash
            or validated_binding.jti != authorization.jti
            or validated_binding.signer_key_id != authorization.signer_key_id
            or validated_binding.signer_key_version != authorization.signer_key_version
            or validated_binding.signing_epoch != authorization.signing_epoch
            or validated_binding.network_worker_identity != authorization.network_worker_identity
            or validated_binding.issued_at != authorization.issued_at
            or validated_binding.expires_at != authorization.expires_at
            or validated_binding.request_lineage_hash != canonical_sha256(lineage)
            or not hmac.compare_digest(
                validated_binding.capability_token_sha256,
                dispatch_capability_token_sha256_v2(validated.dispatch_capability_token),
            )
        ):
            error_code = "TRANSFER_V2_EXECUTION_AUTHORITY_MISMATCH"
    except EncryptedTransferError as error:
        error_code = error.code
    except (AttributeError, TypeError, ValueError):
        error_code = "TRANSFER_V2_DISPATCH_BINDING_INVALID"
    del payload
    authorization = None
    lineage = None
    if error_code is not None or validated is None:
        validated = None
        _raise_safe_transfer_error(error_code or "TRANSFER_V2_EXECUTION_AUTHORITY_MISMATCH")
    return validated


class NoSocketSearchReceiptV1(_StrictTransferDTO):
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
    def counts_balance(self) -> NoSocketSearchReceiptV1:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("receipt hit counts do not balance")
        return self


def verified_search_result_durable_ack_hash(
    value: BaseModel | Mapping[str, object],
) -> str:
    if isinstance(value, BaseModel):
        projection = value.model_dump(mode="json", exclude={"ack_hash"})
    else:
        projection = dict(value)
        projection.pop("ack_hash", None)
        projection.setdefault(
            "schema_version",
            "showra.growth.verified-search-result-durable-ack.v1",
        )
        projection.setdefault("durability", "DURABLE")
        projection.setdefault("customer_write_operation_count", 0)
    return canonical_sha256(
        {
            "ack": projection,
            "domain": _VERIFIED_SINK_ACK_DOMAIN,
        }
    )


def verified_search_result_sink_intent_hash(
    value: BaseModel | Mapping[str, object],
) -> str:
    if isinstance(value, BaseModel):
        projection = value.model_dump(mode="json", exclude={"intent_hash"})
    else:
        projection = dict(value)
        projection.pop("intent_hash", None)
        projection.setdefault(
            "schema_version",
            "showra.growth.verified-search-result-sink-intent.v1",
        )
        projection.setdefault("status", "PENDING")
        projection.setdefault("customer_write_operation_count", 0)
    return canonical_sha256(
        {
            "domain": _VERIFIED_SINK_INTENT_DOMAIN,
            "intent": projection,
        }
    )


def search_result_consumption_owner_hash(
    value: BaseModel | Mapping[str, object],
) -> str:
    if isinstance(value, BaseModel):
        projection = value.model_dump(mode="json", exclude={"owner_hash"})
    else:
        projection = dict(value)
        projection.pop("owner_hash", None)
        projection.setdefault(
            "schema_version",
            "showra.growth.search-result-consumption-owner.v1",
        )
        projection.setdefault("customer_write_operation_count", 0)
    return canonical_sha256(
        {
            "domain": _CONSUMPTION_OWNER_DOMAIN,
            "owner": projection,
        }
    )


def verified_search_result_sink_idempotency_key(
    *,
    lineage: SearchExecutionLineageV1,
    result_ref: EncryptedSearchTransferRefV1,
    sink_id: str,
    sink_version: str,
) -> str:
    """Freeze one sink operation to exact lineage, content and sink identity."""

    return canonical_sha256(
        {
            "execution_request_hash": lineage.execution_request_hash,
            "operation_key": lineage.operation_key,
            "organization_id": lineage.organization_id,
            "result_plaintext_hash": result_ref.plaintext_hash,
            "result_transfer_hash": result_ref.object_hash,
            "result_transfer_ref": result_ref.object_ref,
            "schema_version": "showra.growth.verified-result-sink-idempotency.v1",
            "search_attempt_ref": lineage.search_attempt_ref,
            "search_run_ref": lineage.search_run_ref,
            "sink_id": sink_id,
            "sink_version": sink_version,
            "study_ref": lineage.study_ref,
        }
    )


class VerifiedSearchResultDurableAckV1(_StrictTransferDTO):
    """Ref-only acknowledgement returned after an internal durable sink commit."""

    schema_version: Literal["showra.growth.verified-search-result-durable-ack.v1"] = (
        "showra.growth.verified-search-result-durable-ack.v1"
    )
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_id: SafeReference
    result_transfer_ref: ObjectRef
    result_transfer_hash: Sha256
    result_plaintext_hash: Sha256
    result_lineage_hash: Sha256
    execution_request_hash: Sha256
    provider_response_hash: Sha256
    result_set_hash: Sha256
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    sink_id: SafeReference
    sink_version: SafeReference
    sink_idempotency_key: Sha256
    sink_commit_ref: SafeReference
    sink_committed_at: AwareDatetime
    durability: Literal["DURABLE"] = "DURABLE"
    ack_hash: Sha256
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_ack(self) -> VerifiedSearchResultDurableAckV1:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("verified result sink ack hit counts do not balance")
        if self.ack_hash != verified_search_result_durable_ack_hash(self):
            raise ValueError("verified result sink ack hash mismatch")
        return self


class VerifiedSearchResultSinkIntentV1(_StrictTransferDTO):
    """Immutable, ref-only outbox intent protecting an in-flight sink write."""

    schema_version: Literal["showra.growth.verified-search-result-sink-intent.v1"] = (
        "showra.growth.verified-search-result-sink-intent.v1"
    )
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_id: SafeReference
    result_transfer_ref: ObjectRef
    result_transfer_hash: Sha256
    result_plaintext_hash: Sha256
    result_lineage_hash: Sha256
    execution_request_hash: Sha256
    provider_response_hash: Sha256
    result_set_hash: Sha256
    raw_hit_count: StrictInt = Field(ge=0, le=10_000)
    accepted_hit_count: StrictInt = Field(ge=0, le=10_000)
    rejected_hit_count: StrictInt = Field(ge=0, le=10_000)
    sink_id: SafeReference
    sink_version: SafeReference
    sink_idempotency_key: Sha256
    prepared_at: AwareDatetime
    status: Literal["PENDING"] = "PENDING"
    intent_hash: Sha256
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_intent(self) -> VerifiedSearchResultSinkIntentV1:
        if self.raw_hit_count != self.accepted_hit_count + self.rejected_hit_count:
            raise ValueError("verified result sink intent hit counts do not balance")
        if self.intent_hash != verified_search_result_sink_intent_hash(self):
            raise ValueError("verified result sink intent hash mismatch")
        return self


class SearchResultConsumptionOwnerV1(_StrictTransferDTO):
    """Immutable route claim deciding which consumer may tombstone a result."""

    schema_version: Literal["showra.growth.search-result-consumption-owner.v1"] = (
        "showra.growth.search-result-consumption-owner.v1"
    )
    route: SearchResultConsumptionRoute
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_id: SafeReference
    result_transfer_ref: ObjectRef
    result_transfer_hash: Sha256
    result_plaintext_hash: Sha256
    result_lineage_hash: Sha256
    claimed_at: AwareDatetime
    owner_hash: Sha256
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_owner(self) -> SearchResultConsumptionOwnerV1:
        if self.owner_hash != search_result_consumption_owner_hash(self):
            raise ValueError("search result consumption owner hash mismatch")
        return self


@dataclass(frozen=True, slots=True)
class VerifiedSearchResultSinkWriteV1:
    """Activity-local full result passed only from Ledger to its durable sink."""

    transfer_ref: EncryptedSearchTransferRefV1
    verified_result: FrozenSearchResultPayloadV1 = field(repr=False)
    sink_intent: VerifiedSearchResultSinkIntentV1 = field(repr=False)
    sink_id: str
    sink_version: str
    sink_idempotency_key: str

    def __post_init__(self) -> None:
        try:
            transfer_ref = EncryptedSearchTransferRefV1.model_validate_json(
                self.transfer_ref.model_dump_json()
            )
            verified_result = FrozenSearchResultPayloadV1.model_validate_json(
                self.verified_result.model_dump_json()
            )
            sink_intent = VerifiedSearchResultSinkIntentV1.model_validate_json(
                self.sink_intent.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("verified result sink write contains an invalid frozen DTO") from error

        lineage = verified_result.lineage
        page = verified_result.result_page
        expected_idempotency_key = verified_search_result_sink_idempotency_key(
            lineage=lineage,
            result_ref=transfer_ref,
            sink_id=self.sink_id,
            sink_version=self.sink_version,
        )
        if (
            transfer_ref != self.transfer_ref
            or verified_result != self.verified_result
            or sink_intent != self.sink_intent
            or transfer_ref.direction is not TransferDirection.SEARCH_RESULT
            or transfer_ref.lineage != lineage
            or transfer_ref.lineage_hash != canonical_sha256(lineage)
            or transfer_ref.plaintext_hash != _sha256_bytes(_canonical_bytes(verified_result))
            or verified_result.execution_request_hash != lineage.execution_request_hash
            or sink_intent.organization_id != lineage.organization_id
            or sink_intent.study_ref != lineage.study_ref
            or sink_intent.search_run_ref != lineage.search_run_ref
            or sink_intent.search_attempt_ref != lineage.search_attempt_ref
            or sink_intent.operation_key != lineage.operation_key
            or sink_intent.provider_id != lineage.provider_id
            or sink_intent.result_transfer_ref != transfer_ref.object_ref
            or sink_intent.result_transfer_hash != transfer_ref.object_hash
            or sink_intent.result_plaintext_hash != transfer_ref.plaintext_hash
            or sink_intent.result_lineage_hash != transfer_ref.lineage_hash
            or sink_intent.execution_request_hash != verified_result.execution_request_hash
            or sink_intent.provider_response_hash != page.provider_response_hash
            or sink_intent.result_set_hash != page.result_set_hash
            or sink_intent.raw_hit_count != page.raw_hit_count
            or sink_intent.accepted_hit_count != page.accepted_hit_count
            or sink_intent.rejected_hit_count != page.rejected_hit_count
            or sink_intent.sink_id != self.sink_id
            or sink_intent.sink_version != self.sink_version
            or sink_intent.sink_idempotency_key != self.sink_idempotency_key
            or sink_intent.prepared_at < transfer_ref.created_at
            or sink_intent.prepared_at >= transfer_ref.expires_at
            or self.sink_idempotency_key != expected_idempotency_key
        ):
            raise ValueError("verified result sink write crossed transfer lineage")

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(transfer_ref={self.transfer_ref.object_ref!r}, "
            f"sink_idempotency_key={self.sink_idempotency_key!r}, "
            "verified_result=<redacted>, sink_intent=<redacted>)"
        )


class VerifiedSearchResultSink(Protocol):
    """Internal sink contract; returning means the result is durably committed.

    This protocol is intended to be injected into a Ledger Activity boundary.
    Its full-result write object is not a Temporal Workflow DTO.
    """

    sink_id: str
    sink_version: str

    def persist_verified_result(
        self,
        write: VerifiedSearchResultSinkWriteV1,
    ) -> VerifiedSearchResultDurableAckV1: ...

    def lookup_durable_ack(
        self,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> VerifiedSearchResultDurableAckV1 | None: ...


class TransferTombstoneV1(_StrictTransferDTO):
    schema_version: Literal["showra.growth.transfer-tombstone.v1"] = (
        "showra.growth.transfer-tombstone.v1"
    )
    object_ref: ObjectRef
    object_hash: Sha256
    acknowledged_hash: Sha256
    consumed_at: AwareDatetime
    reason: TransferTombstoneReason


class TransferGcAuditV1(_StrictTransferDTO):
    object_ref: ObjectRef
    previous_state: Literal[TransferObjectState.STAGED, TransferObjectState.COMMITTED]
    object_hash: Sha256
    expired_at: AwareDatetime
    collected_at: AwareDatetime
    reason: Literal["TRANSFER_TTL_EXPIRED"] = "TRANSFER_TTL_EXPIRED"


@dataclass(frozen=True, slots=True)
class LedgerTransferKeyringV1:
    request_signing_key_ref: TransferKeyRefV1
    request_signing_private_key: Ed25519PrivateKey = field(repr=False)
    network_request_encryption_key_ref: TransferKeyRefV1
    network_request_encryption_public_key: X25519PublicKey = field(repr=False)
    result_decryption_key_ref: TransferKeyRefV1
    result_decryption_private_key: X25519PrivateKey = field(repr=False)
    network_result_signing_key_ref: TransferKeyRefV1
    network_result_signing_public_key: Ed25519PublicKey = field(repr=False)
    current_execution_revocation_epoch: int

    def __post_init__(self) -> None:
        _validate_keyring_epoch(self.current_execution_revocation_epoch)
        _require_key_ref_epochs(
            self.current_execution_revocation_epoch,
            self.request_signing_key_ref,
            self.network_request_encryption_key_ref,
            self.result_decryption_key_ref,
            self.network_result_signing_key_ref,
        )
        _require_key_type(
            self.request_signing_private_key,
            Ed25519PrivateKey,
            "request signing private key",
        )
        _require_key_type(
            self.network_request_encryption_public_key,
            X25519PublicKey,
            "network request encryption public key",
        )
        _require_key_type(
            self.result_decryption_private_key,
            X25519PrivateKey,
            "result decryption private key",
        )
        _require_key_type(
            self.network_result_signing_public_key,
            Ed25519PublicKey,
            "network result signing public key",
        )


@dataclass(frozen=True, slots=True)
class NetworkTransferKeyringV1:
    ledger_request_signing_key_ref: TransferKeyRefV1
    ledger_request_signing_public_key: Ed25519PublicKey = field(repr=False)
    request_decryption_key_ref: TransferKeyRefV1
    request_decryption_private_key: X25519PrivateKey = field(repr=False)
    result_signing_key_ref: TransferKeyRefV1
    result_signing_private_key: Ed25519PrivateKey = field(repr=False)
    ledger_result_encryption_key_ref: TransferKeyRefV1
    ledger_result_encryption_public_key: X25519PublicKey = field(repr=False)
    current_execution_revocation_epoch: int

    def __post_init__(self) -> None:
        _validate_keyring_epoch(self.current_execution_revocation_epoch)
        _require_key_ref_epochs(
            self.current_execution_revocation_epoch,
            self.ledger_request_signing_key_ref,
            self.request_decryption_key_ref,
            self.result_signing_key_ref,
            self.ledger_result_encryption_key_ref,
        )
        _require_key_type(
            self.ledger_request_signing_public_key,
            Ed25519PublicKey,
            "ledger request signing public key",
        )
        _require_key_type(
            self.request_decryption_private_key,
            X25519PrivateKey,
            "request decryption private key",
        )
        _require_key_type(
            self.result_signing_private_key,
            Ed25519PrivateKey,
            "result signing private key",
        )
        _require_key_type(
            self.ledger_result_encryption_public_key,
            X25519PublicKey,
            "ledger result encryption public key",
        )


def _validate_keyring_epoch(value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError("execution revocation epoch must be a non-negative strict integer")


def _require_key_ref_epochs(current_epoch: int, *key_refs: TransferKeyRefV1) -> None:
    if any(key_ref.revocation_epoch != current_epoch for key_ref in key_refs):
        raise ValueError("every transfer key ref must use the current execution revocation epoch")


def _require_key_type(value: object, expected: type[object], label: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{label} has the wrong cryptographic key type")


def _canonical_bytes(value: BaseModel | Mapping[str, object]) -> bytes:
    document = value.model_dump(mode="json") if isinstance(value, BaseModel) else dict(value)
    return json.dumps(
        document,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _unb64(value: str) -> bytes:
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as error:
        raise EncryptedTransferError("TRANSFER_BASE64_INVALID") from error


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _validate_now(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise EncryptedTransferError("TRANSFER_CLOCK_NOT_AWARE")
    return now.astimezone(UTC)


def _envelope_signature_projection(envelope: _EncryptedObjectEnvelopeV1) -> bytes:
    return _canonical_bytes(envelope.model_dump(mode="json", exclude={"signature_b64"}))


def _envelope_aad(document: Mapping[str, object]) -> bytes:
    return _canonical_bytes(document)


def _seal_payload(
    *,
    direction: TransferDirection,
    object_ref: str,
    lineage_hash: str,
    plaintext: bytes,
    sender_key_ref: TransferKeyRefV1,
    signing_private_key: Ed25519PrivateKey,
    recipient_key_ref: TransferKeyRefV1,
    recipient_public_key: X25519PublicKey,
    created_at: datetime,
    expires_at: datetime,
    object_epoch: int,
) -> bytes:
    if not 0 < len(plaintext) <= _MAX_OBJECT_BYTES:
        raise EncryptedTransferError("TRANSFER_PLAINTEXT_SIZE_INVALID")
    plaintext_hash = _sha256_bytes(plaintext)
    aad_document: dict[str, object] = {
        "created_at": created_at.isoformat(),
        "direction": direction.value,
        "expires_at": expires_at.isoformat(),
        "lineage_hash": lineage_hash,
        "object_epoch": object_epoch,
        "object_ref": object_ref,
        "plaintext_hash": plaintext_hash,
        "recipient_encryption_key": recipient_key_ref.model_dump(mode="json"),
        "schema_version": "showra.growth.encrypted-object-envelope.v1",
        "sender_signing_key": sender_key_ref.model_dump(mode="json"),
    }
    aad = _envelope_aad(aad_document)
    data_encryption_key = AESGCM.generate_key(bit_length=256)
    payload_nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(data_encryption_key).encrypt(payload_nonce, plaintext, aad)

    ephemeral_private = X25519PrivateKey.generate()
    ephemeral_public = ephemeral_private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    shared_secret = ephemeral_private.exchange(recipient_public_key)
    wrap_info = (
        _REQUEST_WRAP_INFO
        if direction is TransferDirection.EXECUTION_REQUEST
        else _RESULT_WRAP_INFO
    )
    wrapping_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(lineage_hash.removeprefix("sha256:")),
        info=wrap_info,
    ).derive(shared_secret)
    wrap_nonce = secrets.token_bytes(12)
    wrapped_dek = AESGCM(wrapping_key).encrypt(wrap_nonce, data_encryption_key, aad)
    unsigned = _EncryptedObjectEnvelopeV1(
        direction=direction,
        object_ref=object_ref,
        lineage_hash=lineage_hash,
        plaintext_hash=plaintext_hash,
        sender_signing_key=sender_key_ref,
        recipient_encryption_key=recipient_key_ref,
        created_at=created_at,
        expires_at=expires_at,
        object_epoch=object_epoch,
        ephemeral_public_key_b64=_b64(ephemeral_public),
        wrap_nonce_b64=_b64(wrap_nonce),
        wrapped_dek_b64=_b64(wrapped_dek),
        payload_nonce_b64=_b64(payload_nonce),
        ciphertext_b64=_b64(ciphertext),
        signature_b64="",
    )
    signature_domain = (
        _REQUEST_SIGNATURE_DOMAIN
        if direction is TransferDirection.EXECUTION_REQUEST
        else _RESULT_SIGNATURE_DOMAIN
    )
    signature = signing_private_key.sign(
        signature_domain + _envelope_signature_projection(unsigned)
    )
    envelope = unsigned.model_copy(update={"signature_b64": _b64(signature)})
    blob = _canonical_bytes(envelope)
    if len(blob) > _MAX_OBJECT_BYTES:
        raise EncryptedTransferError("TRANSFER_OBJECT_SIZE_INVALID")
    return blob


def _open_payload(
    *,
    transfer_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    blob: bytes,
    expected_direction: TransferDirection,
    trusted_signing_key_ref: TransferKeyRefV1,
    trusted_signing_public_key: Ed25519PublicKey,
    recipient_key_ref: TransferKeyRefV1,
    recipient_private_key: X25519PrivateKey,
    now: datetime,
    current_execution_revocation_epoch: int,
) -> bytes:
    envelope = _verify_envelope_metadata_and_signature(
        transfer_ref=transfer_ref,
        blob=blob,
        expected_direction=expected_direction,
        trusted_signing_key_ref=trusted_signing_key_ref,
        trusted_signing_public_key=trusted_signing_public_key,
        recipient_key_ref=recipient_key_ref,
        now=now,
        current_execution_revocation_epoch=current_execution_revocation_epoch,
    )

    aad_document: dict[str, object] = {
        "created_at": envelope.created_at.isoformat(),
        "direction": envelope.direction.value,
        "expires_at": envelope.expires_at.isoformat(),
        "lineage_hash": envelope.lineage_hash,
        "object_epoch": envelope.object_epoch,
        "object_ref": envelope.object_ref,
        "plaintext_hash": envelope.plaintext_hash,
        "recipient_encryption_key": envelope.recipient_encryption_key.model_dump(mode="json"),
        "schema_version": envelope.schema_version,
        "sender_signing_key": envelope.sender_signing_key.model_dump(mode="json"),
    }
    aad = _envelope_aad(aad_document)
    try:
        ephemeral_public = X25519PublicKey.from_public_bytes(
            _unb64(envelope.ephemeral_public_key_b64)
        )
        shared_secret = recipient_private_key.exchange(ephemeral_public)
        wrap_info = (
            _REQUEST_WRAP_INFO
            if expected_direction is TransferDirection.EXECUTION_REQUEST
            else _RESULT_WRAP_INFO
        )
        wrapping_key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=bytes.fromhex(envelope.lineage_hash.removeprefix("sha256:")),
            info=wrap_info,
        ).derive(shared_secret)
        dek = AESGCM(wrapping_key).decrypt(
            _unb64(envelope.wrap_nonce_b64),
            _unb64(envelope.wrapped_dek_b64),
            aad,
        )
        plaintext = AESGCM(dek).decrypt(
            _unb64(envelope.payload_nonce_b64),
            _unb64(envelope.ciphertext_b64),
            aad,
        )
    except (InvalidTag, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_AEAD_AUTHENTICATION_FAILED") from error
    if _sha256_bytes(plaintext) != envelope.plaintext_hash:
        raise EncryptedTransferError("TRANSFER_PLAINTEXT_HASH_MISMATCH")
    return plaintext


def _verify_envelope_metadata_and_signature(
    *,
    transfer_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    blob: bytes,
    expected_direction: TransferDirection,
    trusted_signing_key_ref: TransferKeyRefV1,
    trusted_signing_public_key: Ed25519PublicKey,
    recipient_key_ref: TransferKeyRefV1,
    now: datetime,
    current_execution_revocation_epoch: int,
) -> _EncryptedObjectEnvelopeV1:
    if transfer_ref.direction is not expected_direction:
        raise EncryptedTransferError("TRANSFER_DIRECTION_MISMATCH")
    if transfer_ref.lineage.revocation_epoch != current_execution_revocation_epoch:
        raise EncryptedTransferError("TRANSFER_EXECUTION_EPOCH_REVOKED")
    if transfer_ref.expires_at <= now or transfer_ref.lineage.expires_at <= now:
        raise EncryptedTransferError("TRANSFER_EXPIRED")
    if transfer_ref.created_at > now:
        raise EncryptedTransferError("TRANSFER_CREATED_IN_FUTURE")
    if len(blob) != transfer_ref.byte_size or _sha256_bytes(blob) != transfer_ref.object_hash:
        raise EncryptedTransferError("TRANSFER_OBJECT_HASH_MISMATCH")
    try:
        envelope = _EncryptedObjectEnvelopeV1.model_validate_json(blob)
    except (TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_ENVELOPE_INVALID") from error
    if (
        envelope.direction is not transfer_ref.direction
        or envelope.object_ref != transfer_ref.object_ref
        or envelope.lineage_hash != transfer_ref.lineage_hash
        or envelope.plaintext_hash != transfer_ref.plaintext_hash
        or envelope.sender_signing_key != transfer_ref.sender_signing_key
        or envelope.recipient_encryption_key != transfer_ref.recipient_encryption_key
        or envelope.created_at != transfer_ref.created_at
        or envelope.expires_at != transfer_ref.expires_at
        or envelope.object_epoch != transfer_ref.object_epoch
        or envelope.sender_signing_key != trusted_signing_key_ref
        or envelope.recipient_encryption_key != recipient_key_ref
        or envelope.sender_signing_key.revocation_epoch != trusted_signing_key_ref.revocation_epoch
        or envelope.recipient_encryption_key.revocation_epoch != recipient_key_ref.revocation_epoch
    ):
        raise EncryptedTransferError("TRANSFER_ENVELOPE_LINEAGE_MISMATCH")
    signature_domain = (
        _REQUEST_SIGNATURE_DOMAIN
        if expected_direction is TransferDirection.EXECUTION_REQUEST
        else _RESULT_SIGNATURE_DOMAIN
    )
    try:
        trusted_signing_public_key.verify(
            _unb64(envelope.signature_b64),
            signature_domain + _envelope_signature_projection(envelope),
        )
    except InvalidSignature as error:
        raise EncryptedTransferError("TRANSFER_SIGNATURE_INVALID") from error
    return envelope


class ImmutableEncryptedTransferStoreV1:
    """Filesystem-backed immutable object store with openat/no-follow writes."""

    _DIRECTORIES = (
        "claims",
        "staged",
        "committed",
        "tombstones",
        "receipts",
        "consumption_owners",
        "network_execution_claims",
        "sink_intents",
        "sink_acks",
    )

    def __init__(self, *, root: Path | str) -> None:
        candidate = Path(root)
        if (
            not candidate.is_absolute()
            or candidate == Path(candidate.anchor)
            or len(candidate.parts) < 3
        ):
            raise EncryptedTransferError("TRANSFER_STORE_ROOT_TOO_BROAD")
        candidate.mkdir(mode=0o700, parents=True, exist_ok=True)
        if candidate.is_symlink() or not candidate.is_dir():
            raise EncryptedTransferError("TRANSFER_STORE_ROOT_UNSAFE")
        if stat.S_IMODE(candidate.stat().st_mode) & 0o077:
            raise EncryptedTransferError("TRANSFER_STORE_ROOT_PERMISSIONS_UNSAFE")
        self._root = candidate
        root_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            self._root_fd = os.open(candidate, root_flags)
        except OSError as error:
            raise EncryptedTransferError("TRANSFER_STORE_ROOT_OPEN_FAILED") from error
        for name in self._DIRECTORIES:
            directory = candidate / name
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.is_symlink() or not directory.is_dir():
                raise EncryptedTransferError("TRANSFER_STORE_DIRECTORY_UNSAFE")
            if stat.S_IMODE(directory.stat().st_mode) & 0o077:
                raise EncryptedTransferError("TRANSFER_STORE_DIRECTORY_PERMISSIONS_UNSAFE")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(root=<redacted>)"

    def close(self) -> None:
        root_fd = getattr(self, "_root_fd", -1)
        if root_fd >= 0:
            os.close(root_fd)
            self._root_fd = -1

    def __del__(self) -> None:
        with suppress(OSError):
            self.close()

    @staticmethod
    def _object_filename(object_ref: str) -> str:
        if not object_ref.startswith(_OBJECT_REF_PATTERN_PREFIX):
            raise EncryptedTransferError("TRANSFER_OBJECT_REF_INVALID")
        suffix = object_ref.removeprefix(_OBJECT_REF_PATTERN_PREFIX)
        if len(suffix) != 64 or any(character not in "0123456789abcdef" for character in suffix):
            raise EncryptedTransferError("TRANSFER_OBJECT_REF_INVALID")
        return suffix

    @staticmethod
    def _claim_filename(claim_hash: str) -> str:
        if not claim_hash.startswith("sha256:"):
            raise EncryptedTransferError("TRANSFER_CLAIM_HASH_INVALID")
        suffix = claim_hash.removeprefix("sha256:")
        if len(suffix) != 64 or any(character not in "0123456789abcdef" for character in suffix):
            raise EncryptedTransferError("TRANSFER_CLAIM_HASH_INVALID")
        return suffix

    def _open_directory(self, name: str) -> int:
        if name not in self._DIRECTORIES:
            raise EncryptedTransferError("TRANSFER_STORE_DIRECTORY_INVALID")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            return os.open(name, flags, dir_fd=self._root_fd)
        except OSError as error:
            raise EncryptedTransferError("TRANSFER_STORE_DIRECTORY_OPEN_FAILED") from error

    @staticmethod
    def _fsync_directory(directory_fd: int) -> None:
        try:
            os.fsync(directory_fd)
        except OSError as error:
            raise EncryptedTransferError("TRANSFER_STORE_FSYNC_FAILED") from error

    @staticmethod
    def _read_at(directory_fd: int, filename: str, *, max_bytes: int) -> bytes | None:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(filename, flags, dir_fd=directory_fd)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise EncryptedTransferError("TRANSFER_OBJECT_OPEN_FAILED") from error
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
                raise EncryptedTransferError("TRANSFER_OBJECT_PERMISSIONS_UNSAFE")
            if metadata.st_size < 1 or metadata.st_size > max_bytes:
                raise EncryptedTransferError("TRANSFER_OBJECT_SIZE_INVALID")
            chunks: list[bytes] = []
            remaining = metadata.st_size
            while remaining:
                chunk = os.read(fd, min(remaining, 65_536))
                if not chunk:
                    raise EncryptedTransferError("TRANSFER_OBJECT_TRUNCATED")
                chunks.append(chunk)
                remaining -= len(chunk)
            if os.read(fd, 1):
                raise EncryptedTransferError("TRANSFER_OBJECT_SIZE_CHANGED")
            return b"".join(chunks)
        finally:
            os.close(fd)

    @classmethod
    def _write_once_at(cls, directory_fd: int, filename: str, payload: bytes) -> bool:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(filename, flags, 0o600, dir_fd=directory_fd)
        except FileExistsError:
            return False
        except OSError as error:
            raise EncryptedTransferError("TRANSFER_OBJECT_CREATE_FAILED") from error
        try:
            offset = 0
            while offset < len(payload):
                written = os.write(fd, payload[offset:])
                if written <= 0:
                    raise EncryptedTransferError("TRANSFER_OBJECT_WRITE_FAILED")
                offset += written
            os.fsync(fd)
        except Exception:
            with suppress(OSError):
                os.unlink(filename, dir_fd=directory_fd)
            raise
        finally:
            os.close(fd)
        cls._fsync_directory(directory_fd)
        return True

    def state(self, object_ref: str) -> TransferObjectState:
        filename = self._object_filename(object_ref)
        for directory_name, state in (
            ("tombstones", TransferObjectState.TOMBSTONED),
            ("committed", TransferObjectState.COMMITTED),
            ("staged", TransferObjectState.STAGED),
        ):
            directory_fd = self._open_directory(directory_name)
            try:
                if self._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES) is not None:
                    return state
            finally:
                os.close(directory_fd)
        return TransferObjectState.ABSENT

    @contextmanager
    def claimed_object(
        self,
        *,
        claim_hash: str,
    ):
        claim_filename = self._claim_filename(claim_hash)
        claims_fd = self._open_directory("claims")
        no_follow = getattr(os, "O_NOFOLLOW", 0)
        try:
            try:
                claim_fd = os.open(
                    claim_filename,
                    os.O_RDWR | os.O_CREAT | os.O_EXCL | no_follow,
                    0o600,
                    dir_fd=claims_fd,
                )
            except FileExistsError:
                claim_fd = os.open(
                    claim_filename,
                    os.O_RDWR | no_follow,
                    dir_fd=claims_fd,
                )
        except OSError as error:
            os.close(claims_fd)
            raise EncryptedTransferError("TRANSFER_CLAIM_OPEN_FAILED") from error
        try:
            fcntl.flock(claim_fd, fcntl.LOCK_EX)
            metadata = os.fstat(claim_fd)
            if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
                raise EncryptedTransferError("TRANSFER_CLAIM_PERMISSIONS_UNSAFE")
            raw = os.read(claim_fd, 512)
            if raw:
                try:
                    document = json.loads(raw)
                    object_ref = str(document["object_ref"])
                except (KeyError, TypeError, ValueError) as error:
                    raise EncryptedTransferError("TRANSFER_CLAIM_CORRUPT") from error
                self._object_filename(object_ref)
            else:
                object_ref = f"{_OBJECT_REF_PATTERN_PREFIX}{secrets.token_hex(32)}"
                document = {"object_ref": object_ref, "schema_version": "transfer-claim-v1"}
                payload = _canonical_bytes(document)
                os.lseek(claim_fd, 0, os.SEEK_SET)
                if os.write(claim_fd, payload) != len(payload):
                    raise EncryptedTransferError("TRANSFER_CLAIM_WRITE_FAILED")
                os.fsync(claim_fd)
                self._fsync_directory(claims_fd)
            yield object_ref
        finally:
            try:
                fcntl.flock(claim_fd, fcntl.LOCK_UN)
            finally:
                os.close(claim_fd)
                os.close(claims_fd)

    @contextmanager
    def exclusive_claim_lock(self, *, claim_hash: str):
        """Serialize one receipt/operation without placing data in the lock file."""

        claim_filename = self._claim_filename(claim_hash)
        claims_fd = self._open_directory("claims")
        no_follow = getattr(os, "O_NOFOLLOW", 0)
        try:
            try:
                claim_fd = os.open(
                    claim_filename,
                    os.O_RDWR | os.O_CREAT | os.O_EXCL | no_follow,
                    0o600,
                    dir_fd=claims_fd,
                )
            except FileExistsError:
                claim_fd = os.open(
                    claim_filename,
                    os.O_RDWR | no_follow,
                    dir_fd=claims_fd,
                )
        except OSError as error:
            os.close(claims_fd)
            raise EncryptedTransferError("TRANSFER_CLAIM_OPEN_FAILED") from error
        try:
            fcntl.flock(claim_fd, fcntl.LOCK_EX)
            metadata = os.fstat(claim_fd)
            if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
                raise EncryptedTransferError("TRANSFER_CLAIM_PERMISSIONS_UNSAFE")
            yield
        finally:
            try:
                fcntl.flock(claim_fd, fcntl.LOCK_UN)
            finally:
                os.close(claim_fd)
                os.close(claims_fd)

    @contextmanager
    def exclusive_object_lock(self, *, object_ref: str):
        """Serialize bridge/GC state transitions for one encrypted object."""

        self._object_filename(object_ref)
        object_lock_hash = canonical_sha256(
            {
                "object_ref": object_ref,
                "schema_version": "showra.growth.transfer-object-lock.v1",
            }
        )
        with self.exclusive_claim_lock(claim_hash=object_lock_hash):
            yield

    def stage_once(self, *, object_ref: str, blob: bytes) -> None:
        if not 0 < len(blob) <= _MAX_OBJECT_BYTES:
            raise EncryptedTransferError("TRANSFER_OBJECT_SIZE_INVALID")
        filename = self._object_filename(object_ref)
        if self.state(object_ref) is TransferObjectState.TOMBSTONED:
            raise EncryptedTransferError("TRANSFER_OBJECT_ALREADY_CONSUMED")
        staged_fd = self._open_directory("staged")
        try:
            created = self._write_once_at(staged_fd, filename, blob)
            if not created:
                existing = self._read_at(staged_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
                if existing != blob:
                    raise EncryptedTransferError("TRANSFER_IMMUTABLE_PUT_CONFLICT")
        finally:
            os.close(staged_fd)

    def claim_network_execution_once(
        self,
        *,
        claim: NetworkDispatchExecutionClaimV2,
    ) -> tuple[bool, NetworkDispatchExecutionClaimV2]:
        """Atomically admit one signed START permit before any request read/I/O."""

        lock_hash = canonical_sha256(
            {
                "binding_hash": claim.binding_hash,
                "schema_version": "showra.growth.network-execution-claim-lock.v2",
            }
        )
        with self.exclusive_claim_lock(claim_hash=lock_hash):
            return self._claim_network_execution_once_locked(claim=claim)

    def _claim_network_execution_once_locked(
        self,
        *,
        claim: NetworkDispatchExecutionClaimV2,
    ) -> tuple[bool, NetworkDispatchExecutionClaimV2]:
        filename = self._claim_filename(claim.binding_hash)
        payload = _canonical_bytes(claim)
        claims_fd = self._open_directory("network_execution_claims")
        try:
            created = self._write_once_at(claims_fd, filename, payload)
            if created:
                return True, claim
            existing_payload = self._read_at(claims_fd, filename, max_bytes=64_000)
        finally:
            os.close(claims_fd)
        if existing_payload is None:
            raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_CLAIM_MISSING")
        try:
            existing = NetworkDispatchExecutionClaimV2.model_validate_json(existing_payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_CLAIM_CORRUPT") from error
        return False, existing

    def read_network_execution_claim(
        self,
        *,
        binding_hash: str,
    ) -> NetworkDispatchExecutionClaimV2 | None:
        filename = self._claim_filename(binding_hash)
        claims_fd = self._open_directory("network_execution_claims")
        try:
            payload = self._read_at(claims_fd, filename, max_bytes=64_000)
        finally:
            os.close(claims_fd)
        if payload is None:
            return None
        try:
            return NetworkDispatchExecutionClaimV2.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_CLAIM_CORRUPT") from error

    def read_claimed_object_ref(self, *, claim_hash: str) -> str | None:
        """Resolve an existing immutable object claim without creating one."""

        filename = self._claim_filename(claim_hash)
        claims_fd = self._open_directory("claims")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            try:
                claim_fd = os.open(filename, flags, dir_fd=claims_fd)
            except FileNotFoundError:
                return None
            except OSError as error:
                raise EncryptedTransferError("TRANSFER_CLAIM_OPEN_FAILED") from error
            try:
                metadata = os.fstat(claim_fd)
                if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
                    raise EncryptedTransferError("TRANSFER_CLAIM_PERMISSIONS_UNSAFE")
                if metadata.st_size == 0:
                    return None
                if metadata.st_size > 512:
                    raise EncryptedTransferError("TRANSFER_CLAIM_SIZE_INVALID")
                payload = os.read(claim_fd, 513)
                if not payload or len(payload) > 512:
                    raise EncryptedTransferError("TRANSFER_CLAIM_SIZE_INVALID")
            finally:
                os.close(claim_fd)
        finally:
            os.close(claims_fd)
        try:
            document = json.loads(payload)
            object_ref = str(document["object_ref"])
        except (KeyError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_CLAIM_CORRUPT") from error
        self._object_filename(object_ref)
        return object_ref

    def read_verified(
        self,
        transfer_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    ) -> bytes:
        filename = self._object_filename(transfer_ref.object_ref)
        state = self.state(transfer_ref.object_ref)
        if state is TransferObjectState.TOMBSTONED:
            raise EncryptedTransferError("TRANSFER_OBJECT_ALREADY_CONSUMED")
        if state is TransferObjectState.ABSENT:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
        directory_fd = self._open_directory(
            "staged" if state is TransferObjectState.STAGED else "committed"
        )
        try:
            blob = self._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
        finally:
            os.close(directory_fd)
        if (
            blob is None
            or len(blob) != transfer_ref.byte_size
            or _sha256_bytes(blob) != transfer_ref.object_hash
        ):
            raise EncryptedTransferError("TRANSFER_OBJECT_HASH_MISMATCH")
        return blob

    def read_verified_blob(
        self,
        *,
        object_ref: str,
        byte_size: int,
        object_hash: str,
    ) -> bytes:
        """Read one staged-or-committed blob back with size and hash proof.

        General primitive for object refs that are not the full
        ``EncryptedSearchTransferRefV1/V2`` (the source-fetch transfer objects
        stage raw snapshot documents and only carry the three-tuple here); it
        reuses the same immutable, hash-verified read path as
        ``read_verified``.
        """

        filename = self._object_filename(object_ref)
        state = self.state(object_ref)
        if state is TransferObjectState.TOMBSTONED:
            raise EncryptedTransferError("TRANSFER_OBJECT_ALREADY_CONSUMED")
        if state is TransferObjectState.ABSENT:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
        directory_fd = self._open_directory(
            "staged" if state is TransferObjectState.STAGED else "committed"
        )
        try:
            blob = self._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
        finally:
            os.close(directory_fd)
        if blob is None or len(blob) != byte_size or _sha256_bytes(blob) != object_hash:
            raise EncryptedTransferError("TRANSFER_OBJECT_HASH_MISMATCH")
        return blob

    def commit_once(
        self,
        transfer_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
    ) -> None:
        filename = self._object_filename(transfer_ref.object_ref)
        state = self.state(transfer_ref.object_ref)
        if state is TransferObjectState.TOMBSTONED:
            raise EncryptedTransferError("TRANSFER_OBJECT_ALREADY_CONSUMED")
        if state is TransferObjectState.COMMITTED:
            self.read_verified(transfer_ref)
            return
        if state is not TransferObjectState.STAGED:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
        self.read_verified(transfer_ref)
        staged_fd = self._open_directory("staged")
        committed_fd = self._open_directory("committed")
        try:
            try:
                os.link(
                    filename,
                    filename,
                    src_dir_fd=staged_fd,
                    dst_dir_fd=committed_fd,
                    follow_symlinks=False,
                )
                self._fsync_directory(committed_fd)
            except FileExistsError:
                existing = self._read_at(
                    committed_fd,
                    filename,
                    max_bytes=_MAX_OBJECT_BYTES,
                )
                if (
                    existing is None
                    or len(existing) != transfer_ref.byte_size
                    or _sha256_bytes(existing) != transfer_ref.object_hash
                ):
                    raise EncryptedTransferError("TRANSFER_COMMIT_CONFLICT") from None
            try:
                os.unlink(filename, dir_fd=staged_fd)
                self._fsync_directory(staged_fd)
            except FileNotFoundError:
                pass
        finally:
            os.close(committed_fd)
            os.close(staged_fd)

    def tombstone_once(
        self,
        *,
        transfer_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        acknowledged_hash: str,
        consumed_at: datetime,
        reason: TransferTombstoneReason,
    ) -> None:
        self._write_tombstone_and_cleanup(
            object_ref=transfer_ref.object_ref,
            object_hash=transfer_ref.object_hash,
            acknowledged_hash=acknowledged_hash,
            consumed_at=consumed_at,
            reason=reason,
        )

    def _write_tombstone_and_cleanup(
        self,
        *,
        object_ref: str,
        object_hash: str,
        acknowledged_hash: str,
        consumed_at: datetime,
        reason: TransferTombstoneReason,
    ) -> None:
        filename = self._object_filename(object_ref)
        marker = _canonical_bytes(
            {
                "acknowledged_hash": acknowledged_hash,
                "consumed_at": consumed_at.isoformat(),
                "object_hash": object_hash,
                "object_ref": object_ref,
                "reason": reason,
                "schema_version": "showra.growth.transfer-tombstone.v1",
            }
        )
        tombstones_fd = self._open_directory("tombstones")
        try:
            created = self._write_once_at(tombstones_fd, filename, marker)
            if not created:
                existing = self._read_at(tombstones_fd, filename, max_bytes=8_192)
                if existing != marker:
                    raise EncryptedTransferError("TRANSFER_TOMBSTONE_CONFLICT")
        finally:
            os.close(tombstones_fd)
        self._cleanup_payload_copies(object_ref)

    def _cleanup_payload_copies(self, object_ref: str) -> None:
        filename = self._object_filename(object_ref)
        for directory_name in ("staged", "committed"):
            directory_fd = self._open_directory(directory_name)
            try:
                try:
                    os.unlink(filename, dir_fd=directory_fd)
                    self._fsync_directory(directory_fd)
                except FileNotFoundError:
                    pass
            finally:
                os.close(directory_fd)

    def read_tombstone(self, object_ref: str) -> TransferTombstoneV1 | None:
        filename = self._object_filename(object_ref)
        tombstones_fd = self._open_directory("tombstones")
        try:
            payload = self._read_at(tombstones_fd, filename, max_bytes=8_192)
        finally:
            os.close(tombstones_fd)
        if payload is None:
            return None
        try:
            return TransferTombstoneV1.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_TOMBSTONE_CORRUPT") from error

    def read_receipt(self, receipt_claim_hash: str) -> NoSocketSearchReceiptV1 | None:
        filename = self._claim_filename(receipt_claim_hash)
        receipts_fd = self._open_directory("receipts")
        try:
            payload = self._read_at(receipts_fd, filename, max_bytes=64_000)
        finally:
            os.close(receipts_fd)
        if payload is None:
            return None
        try:
            return NoSocketSearchReceiptV1.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_RECEIPT_JOURNAL_CORRUPT") from error

    def write_receipt_once(
        self,
        *,
        receipt_claim_hash: str,
        receipt: NoSocketSearchReceiptV1,
    ) -> NoSocketSearchReceiptV1:
        filename = self._claim_filename(receipt_claim_hash)
        payload = _canonical_bytes(receipt)
        receipts_fd = self._open_directory("receipts")
        try:
            created = self._write_once_at(receipts_fd, filename, payload)
            if created:
                return receipt
            existing = self._read_at(receipts_fd, filename, max_bytes=64_000)
        finally:
            os.close(receipts_fd)
        if existing != payload:
            raise EncryptedTransferError("TRANSFER_RECEIPT_COMMIT_CONFLICT")
        return receipt

    def read_consumption_owner(
        self,
        object_ref: str,
    ) -> SearchResultConsumptionOwnerV1 | None:
        filename = self._object_filename(object_ref)
        owners_fd = self._open_directory("consumption_owners")
        try:
            payload = self._read_at(owners_fd, filename, max_bytes=32_000)
        finally:
            os.close(owners_fd)
        if payload is None:
            return None
        try:
            owner = SearchResultConsumptionOwnerV1.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_OWNER_CORRUPT") from error
        if owner.result_transfer_ref != object_ref:
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_OWNER_OBJECT_MISMATCH")
        return owner

    def write_consumption_owner_once(
        self,
        *,
        owner: SearchResultConsumptionOwnerV1,
    ) -> SearchResultConsumptionOwnerV1:
        filename = self._object_filename(owner.result_transfer_ref)
        payload = _canonical_bytes(owner)
        owners_fd = self._open_directory("consumption_owners")
        try:
            created = self._write_once_at(owners_fd, filename, payload)
            if created:
                return owner
            existing = self._read_at(owners_fd, filename, max_bytes=32_000)
        finally:
            os.close(owners_fd)
        if existing != payload:
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_OWNER_COMMIT_CONFLICT")
        return owner

    def has_matching_consumption_owner(
        self,
        *,
        object_ref: str,
        object_hash: str,
        result_lineage_hash: str,
        result_plaintext_hash: str,
    ) -> bool:
        owner = self.read_consumption_owner(object_ref)
        if owner is None:
            return False
        if (
            owner.result_transfer_hash != object_hash
            or owner.result_lineage_hash != result_lineage_hash
            or owner.result_plaintext_hash != result_plaintext_hash
        ):
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_OWNER_OBJECT_MISMATCH")
        return True

    def read_sink_intent(
        self,
        object_ref: str,
    ) -> VerifiedSearchResultSinkIntentV1 | None:
        filename = self._object_filename(object_ref)
        sink_intents_fd = self._open_directory("sink_intents")
        try:
            payload = self._read_at(sink_intents_fd, filename, max_bytes=64_000)
        finally:
            os.close(sink_intents_fd)
        if payload is None:
            return None
        try:
            intent = VerifiedSearchResultSinkIntentV1.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_SINK_INTENT_JOURNAL_CORRUPT") from error
        if intent.result_transfer_ref != object_ref:
            raise EncryptedTransferError("TRANSFER_SINK_INTENT_OBJECT_MISMATCH")
        return intent

    def write_sink_intent_once(
        self,
        *,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> VerifiedSearchResultSinkIntentV1:
        filename = self._object_filename(intent.result_transfer_ref)
        payload = _canonical_bytes(intent)
        sink_intents_fd = self._open_directory("sink_intents")
        try:
            created = self._write_once_at(sink_intents_fd, filename, payload)
            if created:
                return intent
            existing = self._read_at(sink_intents_fd, filename, max_bytes=64_000)
        finally:
            os.close(sink_intents_fd)
        if existing != payload:
            raise EncryptedTransferError("TRANSFER_SINK_INTENT_COMMIT_CONFLICT")
        return intent

    def has_matching_sink_intent(
        self,
        *,
        object_ref: str,
        object_hash: str,
        result_lineage_hash: str,
        result_plaintext_hash: str,
    ) -> bool:
        """Fail closed if an immutable pending outbox owns this exact object."""

        intent = self.read_sink_intent(object_ref)
        if intent is None:
            return False
        if (
            intent.result_transfer_hash != object_hash
            or intent.result_lineage_hash != result_lineage_hash
            or intent.result_plaintext_hash != result_plaintext_hash
        ):
            raise EncryptedTransferError("TRANSFER_SINK_INTENT_OBJECT_MISMATCH")
        return True

    def read_sink_ack(
        self,
        sink_ack_claim_hash: str,
    ) -> VerifiedSearchResultDurableAckV1 | None:
        filename = self._claim_filename(sink_ack_claim_hash)
        sink_acks_fd = self._open_directory("sink_acks")
        try:
            payload = self._read_at(sink_acks_fd, filename, max_bytes=64_000)
        finally:
            os.close(sink_acks_fd)
        if payload is None:
            return None
        try:
            ack = VerifiedSearchResultDurableAckV1.model_validate_json(payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_SINK_ACK_JOURNAL_CORRUPT") from error
        if verified_search_result_sink_ack_claim_hash_from_ack(ack) != sink_ack_claim_hash:
            raise EncryptedTransferError("TRANSFER_SINK_ACK_CLAIM_MISMATCH")
        return ack

    def write_sink_ack_once(
        self,
        *,
        sink_ack_claim_hash: str,
        ack: VerifiedSearchResultDurableAckV1,
    ) -> VerifiedSearchResultDurableAckV1:
        if verified_search_result_sink_ack_claim_hash_from_ack(ack) != sink_ack_claim_hash:
            raise EncryptedTransferError("TRANSFER_SINK_ACK_CLAIM_MISMATCH")
        filename = self._claim_filename(sink_ack_claim_hash)
        payload = _canonical_bytes(ack)
        sink_acks_fd = self._open_directory("sink_acks")
        try:
            created = self._write_once_at(sink_acks_fd, filename, payload)
            if created:
                return ack
            existing = self._read_at(sink_acks_fd, filename, max_bytes=64_000)
        finally:
            os.close(sink_acks_fd)
        if existing != payload:
            raise EncryptedTransferError("TRANSFER_SINK_ACK_COMMIT_CONFLICT")
        return ack

    def has_matching_sink_ack(
        self,
        *,
        object_ref: str,
        object_hash: str,
        result_lineage_hash: str,
        result_plaintext_hash: str,
    ) -> bool:
        """Return whether a validated immutable ack protects this result from GC."""

        sink_acks_fd = self._open_directory("sink_acks")
        try:
            entry_names = tuple(sorted(os.listdir(sink_acks_fd)))
            for entry_name in entry_names:
                if len(entry_name) != 64 or any(
                    character not in "0123456789abcdef" for character in entry_name
                ):
                    raise EncryptedTransferError("TRANSFER_SINK_ACK_JOURNAL_UNSAFE_ENTRY")
                payload = self._read_at(
                    sink_acks_fd,
                    entry_name,
                    max_bytes=64_000,
                )
                if payload is None:
                    continue
                try:
                    ack = VerifiedSearchResultDurableAckV1.model_validate_json(payload)
                except (TypeError, ValueError) as error:
                    raise EncryptedTransferError("TRANSFER_SINK_ACK_JOURNAL_CORRUPT") from error
                expected_entry_name = self._claim_filename(
                    verified_search_result_sink_ack_claim_hash_from_ack(ack)
                )
                if expected_entry_name != entry_name:
                    raise EncryptedTransferError("TRANSFER_SINK_ACK_CLAIM_MISMATCH")
                if (
                    ack.result_transfer_ref == object_ref
                    and ack.result_transfer_hash == object_hash
                ):
                    if (
                        ack.result_lineage_hash != result_lineage_hash
                        or ack.result_plaintext_hash != result_plaintext_hash
                    ):
                        raise EncryptedTransferError("TRANSFER_SINK_ACK_OBJECT_MISMATCH")
                    return True
            return False
        finally:
            os.close(sink_acks_fd)

    def gc_expired(self, *, now: datetime) -> tuple[TransferGcAuditV1, ...]:
        now = _validate_now(now)
        audit: list[TransferGcAuditV1] = []
        entry_names: set[str] = set()
        for directory_name in ("staged", "committed"):
            listing_fd = self._open_directory(directory_name)
            try:
                entry_names.update(os.listdir(listing_fd))
            finally:
                os.close(listing_fd)
        for entry_name in sorted(entry_names):
            if len(entry_name) != 64 or any(
                character not in "0123456789abcdef" for character in entry_name
            ):
                raise EncryptedTransferError("TRANSFER_GC_UNSAFE_ENTRY")
            object_ref = f"{_OBJECT_REF_PATTERN_PREFIX}{entry_name}"
            with self.exclusive_object_lock(object_ref=object_ref):
                state = self.state(object_ref)
                if state is TransferObjectState.TOMBSTONED:
                    # A marker is authoritative even if a prior process died
                    # before unlinking staged/committed crash residue.
                    self._cleanup_payload_copies(object_ref)
                    continue
                if state not in {
                    TransferObjectState.STAGED,
                    TransferObjectState.COMMITTED,
                }:
                    continue
                directory_fd = self._open_directory(
                    "staged" if state is TransferObjectState.STAGED else "committed"
                )
                try:
                    blob = self._read_at(
                        directory_fd,
                        entry_name,
                        max_bytes=_MAX_OBJECT_BYTES,
                    )
                finally:
                    os.close(directory_fd)
                if blob is None:
                    continue
                try:
                    envelope = _EncryptedObjectEnvelopeV1.model_validate_json(blob)
                except (TypeError, ValueError) as error:
                    raise EncryptedTransferError("TRANSFER_GC_ENVELOPE_INVALID") from error
                if envelope.object_ref != object_ref:
                    raise EncryptedTransferError("TRANSFER_GC_OBJECT_REF_MISMATCH")
                if envelope.expires_at > now:
                    continue
                object_hash = _sha256_bytes(blob)
                if (
                    self.has_matching_consumption_owner(
                        object_ref=object_ref,
                        object_hash=object_hash,
                        result_lineage_hash=envelope.lineage_hash,
                        result_plaintext_hash=envelope.plaintext_hash,
                    )
                    or self.has_matching_sink_intent(
                        object_ref=object_ref,
                        object_hash=object_hash,
                        result_lineage_hash=envelope.lineage_hash,
                        result_plaintext_hash=envelope.plaintext_hash,
                    )
                    or self.has_matching_sink_ack(
                        object_ref=object_ref,
                        object_hash=object_hash,
                        result_lineage_hash=envelope.lineage_hash,
                        result_plaintext_hash=envelope.plaintext_hash,
                    )
                ):
                    # Consumption owners, pending intents and exact durable
                    # ACKs are persistent route/outbox ownership records. The
                    # owning reconciler, not TTL GC, must tombstone them.
                    continue
                self._write_tombstone_and_cleanup(
                    object_ref=object_ref,
                    object_hash=object_hash,
                    acknowledged_hash=object_hash,
                    consumed_at=now,
                    reason="TRANSFER_TTL_EXPIRED",
                )
                audit.append(
                    TransferGcAuditV1(
                        object_ref=object_ref,
                        previous_state=state,
                        object_hash=object_hash,
                        expired_at=envelope.expires_at,
                        collected_at=now,
                    )
                )
        return tuple(audit)


def _ref_from_blob(
    blob: bytes,
    *,
    lineage: SearchExecutionLineageV1 | None,
) -> EncryptedSearchTransferRefV1:
    try:
        envelope = _EncryptedObjectEnvelopeV1.model_validate_json(blob)
    except (TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_ENVELOPE_INVALID") from error
    if lineage is None:
        raise EncryptedTransferError("TRANSFER_LINEAGE_REQUIRED")
    return EncryptedSearchTransferRefV1(
        direction=envelope.direction,
        object_ref=envelope.object_ref,
        object_hash=_sha256_bytes(blob),
        plaintext_hash=envelope.plaintext_hash,
        lineage=lineage,
        lineage_hash=envelope.lineage_hash,
        sender_signing_key=envelope.sender_signing_key,
        recipient_encryption_key=envelope.recipient_encryption_key,
        created_at=envelope.created_at,
        expires_at=envelope.expires_at,
        byte_size=len(blob),
        object_epoch=envelope.object_epoch,
    )


def _ref_v2_from_blob(
    blob: bytes,
    *,
    lineage: SearchExecutionLineageV2,
) -> EncryptedSearchTransferRefV2:
    try:
        envelope = _EncryptedObjectEnvelopeV1.model_validate_json(blob)
    except (TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_ENVELOPE_INVALID") from error
    return EncryptedSearchTransferRefV2(
        direction=envelope.direction,
        object_ref=envelope.object_ref,
        object_hash=_sha256_bytes(blob),
        plaintext_hash=envelope.plaintext_hash,
        lineage=lineage,
        lineage_hash=envelope.lineage_hash,
        sender_signing_key=envelope.sender_signing_key,
        recipient_encryption_key=envelope.recipient_encryption_key,
        created_at=envelope.created_at,
        expires_at=envelope.expires_at,
        byte_size=len(blob),
        object_epoch=envelope.object_epoch,
    )


class DeterministicNoSocketSearchProviderV1:
    """Side-effect-free zero-hit Provider used only for encrypted conformance.

    V2 execution writes a binding-keyed durable claim before invoking this
    provider; a retry without a staged result is ambiguous and never re-invokes it.
    """

    no_socket = True
    customer_side_effects = False
    source_fetch_count = 0

    def __init__(
        self,
        *,
        provider_id: str,
        response_receipt_key_id: str,
        response_receipt_key_version: str,
        response_receipt_hmac_key: bytes,
        provider_descriptor_v2: NetworkDispatchSearchProviderDescriptorV2 | None = None,
    ) -> None:
        if not provider_id or not response_receipt_key_id or not response_receipt_key_version:
            raise ValueError("no-socket provider identifiers are required")
        if type(response_receipt_hmac_key) is not bytes or len(response_receipt_hmac_key) < 32:
            raise ValueError("no-socket provider receipt key must be at least 32 bytes")
        self.provider_id = provider_id
        self.response_receipt_key_id = response_receipt_key_id
        self.response_receipt_key_version = response_receipt_key_version
        self.__receipt_key = bytes(response_receipt_hmac_key)
        self.provider_descriptor_v2 = provider_descriptor_v2
        if provider_descriptor_v2 is not None:
            try:
                validated_descriptor = (
                    NetworkDispatchSearchProviderDescriptorV2.model_validate_json(
                        provider_descriptor_v2.model_dump_json()
                    )
                )
            except (AttributeError, TypeError, ValueError) as error:
                raise ValueError("no-socket V2 Provider descriptor is invalid") from error
            if (
                validated_descriptor.provider_id != provider_id
                or validated_descriptor.response_receipt_key_id != response_receipt_key_id
                or validated_descriptor.response_receipt_key_version != response_receipt_key_version
                or not hmac.compare_digest(
                    validated_descriptor.response_receipt_key_sha256,
                    _sha256_bytes(self.__receipt_key),
                )
            ):
                raise ValueError("no-socket V2 Provider runtime crossed its descriptor")
            self.provider_descriptor_v2 = validated_descriptor
        self.search_call_count = 0
        self.account_discovery_v2_call_count = 0

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(provider_id={self.provider_id!r}, "
            f"provider_descriptor_v2={self.provider_descriptor_v2!r}, "
            "response_receipt_hmac_key=<redacted>)"
        )

    def _v2_descriptor_integrity(self) -> bool:
        descriptor = self.provider_descriptor_v2
        return (
            isinstance(descriptor, NetworkDispatchSearchProviderDescriptorV2)
            and descriptor.provider_id == self.provider_id
            and descriptor.response_receipt_key_id == self.response_receipt_key_id
            and descriptor.response_receipt_key_version == self.response_receipt_key_version
            and hmac.compare_digest(
                descriptor.response_receipt_key_sha256,
                _sha256_bytes(self.__receipt_key),
            )
            and descriptor.provider_descriptor_hash
            == network_dispatch_search_provider_descriptor_hash_v2(descriptor)
        )

    def search(
        self,
        *,
        request: LiveSearchExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveSearchResultPageV1:
        self.search_call_count += 1
        captured_at = _validate_now(captured_at)
        provider_response_hash = canonical_sha256(
            {
                "execution_request_hash": canonical_sha256(request),
                "no_socket": True,
                "provider_id": self.provider_id,
                "raw_results": [],
            }
        )
        result_projection = {
            "contract_version": "live-search-contract-v1",
            "query_id": request.query.query_id,
            "provider_id": self.provider_id,
            "execution_mode": "LIVE",
            "scenario_id": None,
            "observations": [],
            "next_cursor": None,
            "raw_hit_count": 0,
            "accepted_hit_count": 0,
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": provider_response_hash,
        }
        result_set_hash = canonical_sha256(result_projection)
        unsigned = {
            "contract_version": "live-search-contract-v1",
            "query_id": request.query.query_id,
            "provider_id": self.provider_id,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
            "response_receipt_key_id": self.response_receipt_key_id,
            "response_receipt_key_version": self.response_receipt_key_version,
            "execution_mode": "LIVE",
            "scenario_id": None,
            "observations": [],
            "next_cursor": None,
            "raw_hit_count": 0,
            "accepted_hit_count": 0,
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": provider_response_hash,
            "result_set_hash": result_set_hash,
        }
        payload_hash = canonical_sha256(unsigned)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_RECEIPT_DOMAIN + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        strict_unsigned = {
            **unsigned,
            "captured_at": captured_at,
            "execution_mode": ExecutionMode.LIVE,
            "observations": (),
            "rejection_reason_counts": (),
        }
        return LiveSearchResultPageV1.model_validate(
            {
                **strict_unsigned,
                "provider_receipt_payload_hash": payload_hash,
                "provider_receipt_hmac": receipt_hmac,
            }
        )

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        if (
            page.provider_id != self.provider_id
            or page.response_receipt_key_id != self.response_receipt_key_id
            or page.response_receipt_key_version != self.response_receipt_key_version
        ):
            return False
        unsigned = page.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        expected_payload_hash = canonical_sha256(unsigned)
        expected_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_RECEIPT_DOMAIN + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(
            page.provider_receipt_payload_hash,
            expected_payload_hash,
        ) and hmac.compare_digest(
            page.provider_receipt_hmac,
            expected_hmac,
        )

    def discover_accounts(
        self,
        *,
        request: LiveAccountDiscoveryExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryResultPageV1:
        """Side-effect-free zero-candidate discovery page.

        The no-socket provider can never produce a candidate: it exists to
        prove the encrypted discovery call gate and receipt shape without any
        network I/O.  The result stays pinned to the exact attempt/nonce.
        """

        self.search_call_count += 1
        captured_at = _validate_now(captured_at)
        provider_response_hash = canonical_sha256(
            {
                "execution_request_hash": canonical_sha256(request),
                "no_socket": True,
                "provider_id": self.provider_id,
                "raw_results": [],
            }
        )
        result_projection = {
            "contract_version": "live-account-discovery-contract-v1",
            "query_id": request.query.query_id,
            "provider_id": self.provider_id,
            "execution_mode": "LIVE",
            "scenario_id": None,
            "observations": [],
            "next_cursor": None,
            "raw_hit_count": 0,
            "accepted_hit_count": 0,
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": provider_response_hash,
        }
        result_set_hash = canonical_sha256(result_projection)
        unsigned = {
            "contract_version": "live-account-discovery-contract-v1",
            "query_id": request.query.query_id,
            "provider_id": self.provider_id,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
            "response_receipt_key_id": self.response_receipt_key_id,
            "response_receipt_key_version": self.response_receipt_key_version,
            "execution_mode": "LIVE",
            "scenario_id": None,
            "observations": [],
            "next_cursor": None,
            "raw_hit_count": 0,
            "accepted_hit_count": 0,
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": provider_response_hash,
            "result_set_hash": result_set_hash,
        }
        payload_hash = canonical_sha256(unsigned)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_RECEIPT_DOMAIN + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        strict_unsigned = {
            **unsigned,
            "captured_at": captured_at,
            "execution_mode": ExecutionMode.LIVE,
            "observations": (),
            "rejection_reason_counts": (),
        }
        return LiveAccountDiscoveryResultPageV1.model_validate(
            {
                **strict_unsigned,
                "provider_receipt_payload_hash": payload_hash,
                "provider_receipt_hmac": receipt_hmac,
            }
        )

    def verify_account_discovery_receipt(
        self,
        page: LiveAccountDiscoveryResultPageV1,
    ) -> bool:
        if (
            page.provider_id != self.provider_id
            or page.response_receipt_key_id != self.response_receipt_key_id
            or page.response_receipt_key_version != self.response_receipt_key_version
        ):
            return False
        unsigned = page.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        expected_payload_hash = canonical_sha256(unsigned)
        expected_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_RECEIPT_DOMAIN + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(
            page.provider_receipt_payload_hash,
            expected_payload_hash,
        ) and hmac.compare_digest(
            page.provider_receipt_hmac,
            expected_hmac,
        )

    def discover_accounts_v2(
        self,
        *,
        request: LiveAccountDiscoveryExecutionRequestV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryResultPageV2:
        """Return a signed zero-candidate V2 page without any socket access."""

        self.search_call_count += 1
        self.account_discovery_v2_call_count += 1
        captured_at = _validate_now(captured_at)
        query = request.query
        provider_response_hash = canonical_sha256(
            {
                "execution_request_hash": canonical_sha256(request),
                "no_socket": True,
                "operation_kind": "ACCOUNT_DISCOVERY",
                "provider_id": self.provider_id,
                "raw_results": [],
                "schema_version": "no-socket-account-discovery-response.v2",
            }
        )
        result_projection = {
            "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
            "query_id": query.query_id,
            "query_plan_ref": query.query_plan_ref,
            "query_plan_hash": query.query_plan_hash,
            "query_plan_artifact_ref": query.query_plan_artifact_ref,
            "query_plan_artifact_hash": query.query_plan_artifact_hash,
            "variant_id": query.variant_id,
            "provider_id": self.provider_id,
            "execution_mode": "LIVE",
            "scenario_id": None,
            "buyer_signal_type": "UNKNOWN",
            "qualification_status": "UNVERIFIED",
            "observations": [],
            "next_cursor": None,
            "raw_hit_count": 0,
            "accepted_hit_count": 0,
            "rejected_hit_count": 0,
            "rejection_reason_counts": [],
            "provider_response_hash": provider_response_hash,
        }
        result_set_hash = canonical_sha256(result_projection)
        unsigned = {
            **result_projection,
            "search_attempt_ref": request.search_attempt_ref,
            "provider_binding_ref": request.provider_binding_ref,
            "request_nonce": request.request_nonce,
            "provider_capabilities_hash": request.provider_capabilities_hash,
            "query_hash": request.query_hash,
            "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
            "response_receipt_key_id": self.response_receipt_key_id,
            "response_receipt_key_version": self.response_receipt_key_version,
            "result_set_hash": result_set_hash,
        }
        payload_hash = canonical_sha256(unsigned)
        receipt_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_ACCOUNT_DISCOVERY_RECEIPT_DOMAIN_V2 + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        return LiveAccountDiscoveryResultPageV2.model_validate(
            {
                **unsigned,
                "captured_at": captured_at,
                "execution_mode": ExecutionMode.LIVE,
                "buyer_signal_type": "UNKNOWN",
                "observations": (),
                "rejection_reason_counts": (),
                "provider_receipt_payload_hash": payload_hash,
                "provider_receipt_hmac": receipt_hmac,
            }
        )

    def verify_account_discovery_receipt_v2(
        self,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> bool:
        if (
            page.provider_id != self.provider_id
            or page.response_receipt_key_id != self.response_receipt_key_id
            or page.response_receipt_key_version != self.response_receipt_key_version
        ):
            return False
        unsigned = page.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        expected_payload_hash = canonical_sha256(unsigned)
        expected_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.__receipt_key,
                _PROVIDER_ACCOUNT_DISCOVERY_RECEIPT_DOMAIN_V2 + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(
            page.provider_receipt_payload_hash,
            expected_payload_hash,
        ) and hmac.compare_digest(page.provider_receipt_hmac, expected_hmac)


def _provider_callable_artifact_hash_v2(value: object) -> str:
    if type(value) is not FunctionType:
        raise ValueError("V2 Provider callable must be one exact Python function")
    return _sha256_bytes(marshal.dumps(value.__code__))


_PINNED_NO_SOCKET_SEARCH_PROVIDER_CLASS_V2 = DeterministicNoSocketSearchProviderV1
_PINNED_NO_SOCKET_SEARCH_CALLABLE_V2 = DeterministicNoSocketSearchProviderV1.search
_PINNED_NO_SOCKET_SEARCH_CALLABLE_HASH_V2 = _provider_callable_artifact_hash_v2(
    _PINNED_NO_SOCKET_SEARCH_CALLABLE_V2
)
_PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V2 = (
    DeterministicNoSocketSearchProviderV1.discover_accounts
)
_PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_HASH_V2 = _provider_callable_artifact_hash_v2(
    _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V2
)
_PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V3 = (
    DeterministicNoSocketSearchProviderV1.discover_accounts_v2
)
_PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_HASH_V3 = _provider_callable_artifact_hash_v2(
    _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V3
)
_PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2 = (
    DeterministicNoSocketSearchProviderV1._v2_descriptor_integrity
)
_PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_HASH_V2 = _provider_callable_artifact_hash_v2(
    _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2
)


def _network_dispatch_search_provider_executable_integrity_v2(
    runtime: NetworkDispatchSearchProviderRuntimeV2,
) -> bool:
    provider = runtime.provider
    current_search_callable = type(provider).__dict__.get("search")
    current_descriptor_integrity_callable = type(provider).__dict__.get("_v2_descriptor_integrity")
    if not (
        type(runtime) is NetworkDispatchSearchProviderRuntimeV2
        and type(runtime.binding_manifest) is NetworkDispatchSearchProviderBindingManifestV2
        and type(provider) is _PINNED_NO_SOCKET_SEARCH_PROVIDER_CLASS_V2
        and "search" not in vars(provider)
        and "_v2_descriptor_integrity" not in vars(provider)
        and current_search_callable is _PINNED_NO_SOCKET_SEARCH_CALLABLE_V2
        and current_descriptor_integrity_callable
        is _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2
    ):
        return False
    try:
        return hmac.compare_digest(
            _provider_callable_artifact_hash_v2(current_search_callable),
            _PINNED_NO_SOCKET_SEARCH_CALLABLE_HASH_V2,
        ) and hmac.compare_digest(
            _provider_callable_artifact_hash_v2(current_descriptor_integrity_callable),
            _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_HASH_V2,
        )
    except (TypeError, ValueError):
        return False


def _network_dispatch_search_provider_runtime_integrity_v2(
    runtime: NetworkDispatchSearchProviderRuntimeV2,
) -> bool:
    if not _network_dispatch_search_provider_executable_integrity_v2(runtime):
        return False
    provider = runtime.provider
    try:
        return (
            _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2(provider)
            and provider.provider_descriptor_v2 is not None
            and _provider_descriptor_v2_matches_manifest(
                runtime.binding_manifest,
                provider.provider_descriptor_v2,
            )
        )
    except (AttributeError, TypeError, ValueError):
        return False


class SearchReceiptVerifierV1(Protocol):
    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool: ...


@dataclass(frozen=True, slots=True)
class NetworkDispatchSearchReceiptVerificationKeyV2:
    """Ledger-zone receipt authority pinned to one immutable Provider descriptor."""

    binding_manifest: NetworkDispatchSearchProviderBindingManifestV2
    provider_descriptor: NetworkDispatchSearchProviderDescriptorV2
    response_receipt_hmac_key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.binding_manifest) is not NetworkDispatchSearchProviderBindingManifestV2
            or type(self.provider_descriptor) is not NetworkDispatchSearchProviderDescriptorV2
            or not _provider_descriptor_v2_matches_manifest(
                self.binding_manifest,
                self.provider_descriptor,
            )
        ):
            raise TypeError("V2 receipt verification Provider descriptor is invalid")
        if (
            type(self.response_receipt_hmac_key) is not bytes
            or len(self.response_receipt_hmac_key) < 32
        ):
            raise ValueError("V2 receipt verification key must be at least 32 bytes")
        object.__setattr__(
            self,
            "response_receipt_hmac_key",
            bytes(self.response_receipt_hmac_key),
        )
        if not hmac.compare_digest(
            self.provider_descriptor.response_receipt_key_sha256,
            _sha256_bytes(self.response_receipt_hmac_key),
        ):
            raise ValueError("V2 receipt verification key does not match its descriptor pin")

    def _integrity(self) -> bool:
        return (
            type(self.binding_manifest) is NetworkDispatchSearchProviderBindingManifestV2
            and type(self.provider_descriptor) is NetworkDispatchSearchProviderDescriptorV2
            and type(self.response_receipt_hmac_key) is bytes
            and len(self.response_receipt_hmac_key) >= 32
            and _provider_descriptor_v2_matches_manifest(
                self.binding_manifest,
                self.provider_descriptor,
            )
            and hmac.compare_digest(
                self.provider_descriptor.response_receipt_key_sha256,
                _sha256_bytes(self.response_receipt_hmac_key),
            )
        )

    def verify(self, page: LiveSearchResultPageV1) -> bool:
        if not self._integrity():
            return False
        descriptor = self.provider_descriptor
        if (
            page.provider_id != descriptor.provider_id
            or page.provider_capabilities_hash != descriptor.provider_capabilities_hash
            or page.response_receipt_key_id != descriptor.response_receipt_key_id
            or page.response_receipt_key_version != descriptor.response_receipt_key_version
        ):
            return False
        unsigned = page.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        expected_payload_hash = canonical_sha256(unsigned)
        expected_hmac = (
            "hmac-sha256:"
            + hmac.new(
                self.response_receipt_hmac_key,
                _PROVIDER_RECEIPT_DOMAIN + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(
            page.provider_receipt_payload_hash,
            expected_payload_hash,
        ) and hmac.compare_digest(page.provider_receipt_hmac, expected_hmac)


@dataclass(frozen=True, slots=True)
class NetworkDispatchSearchReceiptVerifierKeyringV2:
    """Immutable Ledger trust root; result callers cannot inject a verifier."""

    keys: tuple[NetworkDispatchSearchReceiptVerificationKeyV2, ...] = field(repr=False)
    registry_snapshot: ProviderRegistrySnapshot = field(repr=False)
    _descriptor_set_hash: str = field(init=False, repr=False)
    _key_instance_ids: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.keys) is not tuple or not self.keys:
            raise ValueError("V2 receipt verifier keyring must be non-empty")
        fingerprints = {
            network_dispatch_search_provider_binding_fingerprint_v2(key.binding_manifest)
            for key in self.keys
            if type(key) is NetworkDispatchSearchReceiptVerificationKeyV2
        }
        if len(fingerprints) != len(self.keys) or any(not key._integrity() for key in self.keys):
            raise ValueError("V2 receipt verifier keyring has invalid or duplicate bindings")
        validated_snapshot = _validated_live_shadow_provider_registry_snapshot_v2(
            self.registry_snapshot
        )
        if any(
            not _provider_manifest_v2_matches_registry_snapshot(
                key.binding_manifest,
                validated_snapshot,
            )
            for key in self.keys
        ):
            raise ValueError("V2 receipt verifier manifest crossed its registry snapshot")
        object.__setattr__(self, "registry_snapshot", validated_snapshot)
        object.__setattr__(
            self,
            "_descriptor_set_hash",
            network_dispatch_search_provider_descriptor_set_hash_v2(
                tuple((key.binding_manifest, key.provider_descriptor) for key in self.keys)
            ),
        )
        object.__setattr__(self, "_key_instance_ids", tuple(id(key) for key in self.keys))

    def __repr__(self) -> str:
        return f"{type(self).__name__}(keys=<redacted:{len(self.keys)}>)"

    @property
    def registry_snapshot_hash(self) -> str:
        return self.registry_snapshot.content_hash

    @property
    def descriptor_set_hash(self) -> str:
        return self._descriptor_set_hash

    def verify(
        self,
        *,
        lineage: SearchExecutionLineageV2,
        page: LiveSearchResultPageV1,
    ) -> None:
        if self._key_instance_ids != tuple(id(key) for key in self.keys):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_RECEIPT_KEYRING_MISMATCH")
        if any(not key._integrity() for key in self.keys):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_RECEIPT_KEY_MISMATCH")
        if not hmac.compare_digest(
            self.descriptor_set_hash,
            network_dispatch_search_provider_descriptor_set_hash_v2(
                tuple((key.binding_manifest, key.provider_descriptor) for key in self.keys)
            ),
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_DESCRIPTOR_SET_MISMATCH")
        try:
            validated_snapshot = _validated_live_shadow_provider_registry_snapshot_v2(
                self.registry_snapshot
            )
        except ValueError:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH") from None
        if validated_snapshot.content_hash != lineage.provider_registry_hash:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH")
        key = next(
            (
                candidate
                for candidate in self.keys
                if network_dispatch_search_provider_binding_fingerprint_v2(
                    candidate.binding_manifest
                )
                == lineage.provider_binding_fingerprint
            ),
            None,
        )
        if key is None or not _provider_registration_v2_matches_lineage(
            key.binding_manifest,
            key.provider_descriptor,
            validated_snapshot,
            lineage,
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_DESCRIPTOR_MISMATCH")
        if key.verify(page) is not True:
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID")


@dataclass(frozen=True, slots=True)
class NetworkDispatchSearchProviderRuntimeV2:
    binding_manifest: NetworkDispatchSearchProviderBindingManifestV2
    provider: DeterministicNoSocketSearchProviderV1 = field(repr=False)

    def __post_init__(self) -> None:
        if not _network_dispatch_search_provider_runtime_integrity_v2(self):
            raise ValueError("V2 Network Provider runtime is not pinned to its manifest")


@dataclass(frozen=True, slots=True)
class NetworkDispatchSearchProviderRegistryV2:
    """Immutable Network registry which alone may invoke the pinned Provider."""

    registrations: tuple[NetworkDispatchSearchProviderRuntimeV2, ...] = field(repr=False)
    registry_snapshot: ProviderRegistrySnapshot = field(repr=False)
    _descriptor_set_hash: str = field(init=False, repr=False)
    _runtime_instance_ids: tuple[tuple[int, int], ...] = field(init=False, repr=False)
    _runtime_callable_pins: tuple[tuple[int, int, int, str, int, str], ...] = field(
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if type(self.registrations) is not tuple or not self.registrations:
            raise ValueError("V2 Network Provider registry must be non-empty")
        for registration in self.registrations:
            if not _network_dispatch_search_provider_runtime_integrity_v2(registration):
                raise ValueError("V2 Network Provider registry contains an unpinned Provider")
        fingerprints = {
            network_dispatch_search_provider_binding_fingerprint_v2(registration.binding_manifest)
            for registration in self.registrations
        }
        if len(fingerprints) != len(self.registrations):
            raise ValueError("V2 Network Provider registry has duplicate bindings")
        validated_snapshot = _validated_live_shadow_provider_registry_snapshot_v2(
            self.registry_snapshot
        )
        if any(
            not _provider_manifest_v2_matches_registry_snapshot(
                registration.binding_manifest,
                validated_snapshot,
            )
            for registration in self.registrations
        ):
            raise ValueError("V2 Network Provider manifest crossed its registry snapshot")
        object.__setattr__(self, "registry_snapshot", validated_snapshot)
        object.__setattr__(
            self,
            "_descriptor_set_hash",
            network_dispatch_search_provider_descriptor_set_hash_v2(
                tuple(
                    (
                        registration.binding_manifest,
                        registration.provider.provider_descriptor_v2,
                    )
                    for registration in self.registrations
                    if registration.provider.provider_descriptor_v2 is not None
                )
            ),
        )
        object.__setattr__(
            self,
            "_runtime_instance_ids",
            tuple(
                (id(registration), id(registration.provider)) for registration in self.registrations
            ),
        )
        object.__setattr__(
            self,
            "_runtime_callable_pins",
            tuple(
                (
                    id(registration),
                    id(registration.provider),
                    id(_PINNED_NO_SOCKET_SEARCH_CALLABLE_V2),
                    _PINNED_NO_SOCKET_SEARCH_CALLABLE_HASH_V2,
                    id(_PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2),
                    _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_HASH_V2,
                )
                for registration in self.registrations
            ),
        )

    def __repr__(self) -> str:
        return f"{type(self).__name__}(registrations=<redacted:{len(self.registrations)}>)"

    @property
    def registry_snapshot_hash(self) -> str:
        return self.registry_snapshot.content_hash

    @property
    def descriptor_set_hash(self) -> str:
        return self._descriptor_set_hash

    def _resolve_runtime(
        self,
        *,
        lineage: SearchExecutionLineageV2,
    ) -> NetworkDispatchSearchProviderRuntimeV2:
        if self._runtime_instance_ids != tuple(
            (id(registration), id(registration.provider)) for registration in self.registrations
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_INSTANCE_MISMATCH")
        if self._runtime_callable_pins != tuple(
            (
                id(registration),
                id(registration.provider),
                id(_PINNED_NO_SOCKET_SEARCH_CALLABLE_V2),
                _PINNED_NO_SOCKET_SEARCH_CALLABLE_HASH_V2,
                id(_PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_V2),
                _PINNED_NO_SOCKET_DESCRIPTOR_INTEGRITY_CALLABLE_HASH_V2,
            )
            for registration in self.registrations
        ) or any(
            not _network_dispatch_search_provider_executable_integrity_v2(registration)
            for registration in self.registrations
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_EXECUTABLE_MISMATCH")
        entries = tuple(
            (
                registration.binding_manifest,
                registration.provider.provider_descriptor_v2,
            )
            for registration in self.registrations
            if registration.provider.provider_descriptor_v2 is not None
        )
        if len(entries) != len(self.registrations) or not hmac.compare_digest(
            self.descriptor_set_hash,
            network_dispatch_search_provider_descriptor_set_hash_v2(entries),
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_DESCRIPTOR_SET_MISMATCH")
        try:
            validated_snapshot = _validated_live_shadow_provider_registry_snapshot_v2(
                self.registry_snapshot
            )
        except ValueError:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH") from None
        if validated_snapshot.content_hash != lineage.provider_registry_hash:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_REGISTRY_MISMATCH")
        registration = next(
            (
                candidate
                for candidate in self.registrations
                if network_dispatch_search_provider_binding_fingerprint_v2(
                    candidate.binding_manifest
                )
                == lineage.provider_binding_fingerprint
            ),
            None,
        )
        if (
            registration is None
            or not _network_dispatch_search_provider_runtime_integrity_v2(registration)
            or not _provider_registration_v2_matches_lineage(
                registration.binding_manifest,
                registration.provider.provider_descriptor_v2,
                validated_snapshot,
                lineage,
            )
        ):
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_DESCRIPTOR_MISMATCH")
        return registration

    def assert_runtime(self, *, lineage: SearchExecutionLineageV2) -> None:
        self._resolve_runtime(lineage=lineage)

    def invoke_search(
        self,
        *,
        lineage: SearchExecutionLineageV2,
        request: LiveSearchExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveSearchResultPageV1:
        runtime = self._resolve_runtime(lineage=lineage)
        provider = runtime.provider
        page = _PINNED_NO_SOCKET_SEARCH_CALLABLE_V2(
            provider,
            request=request,
            captured_at=captured_at,
        )
        verified_runtime = self._resolve_runtime(lineage=lineage)
        if verified_runtime is not runtime or verified_runtime.provider is not provider:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_INSTANCE_MISMATCH")
        return page

    def invoke_account_discovery(
        self,
        *,
        lineage: SearchExecutionLineageV2,
        request: LiveAccountDiscoveryExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryResultPageV1:
        """Closed account-discovery consumption route through the same registry.

        The operation kind is frozen by the ledger lineage and the pinned
        discovery callable; the Worker/Provider cannot choose it.
        """

        runtime = self._resolve_runtime(lineage=lineage)
        provider = runtime.provider
        if not isinstance(provider, LiveAccountDiscoveryProviderV1):
            raise EncryptedTransferError("TRANSFER_V2_ACCOUNT_DISCOVERY_UNSUPPORTED")
        page = _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V2(
            provider,
            request=request,
            captured_at=captured_at,
        )
        verified_runtime = self._resolve_runtime(lineage=lineage)
        if verified_runtime is not runtime or verified_runtime.provider is not provider:
            raise EncryptedTransferError("TRANSFER_V2_PROVIDER_INSTANCE_MISMATCH")
        return page


def _read_existing_transfer_blob(
    *,
    store: ImmutableEncryptedTransferStoreV1,
    object_ref: str,
    state: TransferObjectState,
) -> bytes:
    if state not in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
        raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
    filename = store._object_filename(object_ref)
    directory_fd = store._open_directory(
        "staged" if state is TransferObjectState.STAGED else "committed"
    )
    try:
        blob = store._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
    finally:
        os.close(directory_fd)
    if blob is None:
        raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
    return blob


def _network_dispatch_result_claim_hash_v2(
    *,
    request_ref: EncryptedSearchTransferRefV2,
    binding: NetworkDispatchEnvelopeBindingRefV2,
) -> str:
    return canonical_sha256(
        {
            "binding_hash": binding.binding_hash,
            "direction": TransferDirection.SEARCH_RESULT.value,
            "request_object_hash": request_ref.object_hash,
            "request_object_ref": request_ref.object_ref,
            "request_plaintext_hash": request_ref.plaintext_hash,
            "schema_version": "showra.growth.network-dispatch-result-claim.v2",
        }
    )


def _network_dispatch_execution_claim_v2(
    *,
    request_ref: EncryptedSearchTransferRefV2,
    started_binding: StartedNetworkDispatchBindingEvidenceV2,
    claimed_at: datetime,
) -> NetworkDispatchExecutionClaimV2:
    binding = started_binding.binding
    document: dict[str, object] = {
        "authorization_hash": binding.authorization_hash,
        "binding_hash": binding.binding_hash,
        "claimed_at": claimed_at.isoformat(),
        "expires_at": started_binding.expires_at.isoformat(),
        "network_worker_identity": started_binding.started_by_workload,
        "operation_key": started_binding.operation_key,
        "organization_id": str(started_binding.organization_id),
        "request_lineage_hash": request_ref.lineage_hash,
        "request_object_hash": request_ref.object_hash,
        "request_object_ref": request_ref.object_ref,
        "request_plaintext_hash": request_ref.plaintext_hash,
        "schema_version": "showra.growth.network-dispatch-execution-claim.v2",
        "search_attempt_id": str(started_binding.search_attempt_id),
        "start_permit_hash": started_binding.start_permit_hash,
        "status": "CLAIMED",
    }
    return NetworkDispatchExecutionClaimV2(
        start_permit_hash=started_binding.start_permit_hash,
        binding_hash=binding.binding_hash,
        authorization_hash=binding.authorization_hash,
        organization_id=started_binding.organization_id,
        search_attempt_id=started_binding.search_attempt_id,
        operation_key=started_binding.operation_key,
        network_worker_identity=started_binding.started_by_workload,
        request_object_ref=request_ref.object_ref,
        request_object_hash=request_ref.object_hash,
        request_plaintext_hash=request_ref.plaintext_hash,
        request_lineage_hash=request_ref.lineage_hash,
        claimed_at=claimed_at,
        expires_at=started_binding.expires_at,
        claim_hash=network_dispatch_execution_claim_hash_v2(document),
    )


def _network_dispatch_execution_claim_core_matches(
    *,
    actual: NetworkDispatchExecutionClaimV2,
    expected: NetworkDispatchExecutionClaimV2,
) -> bool:
    return actual.model_dump(
        mode="json",
        exclude={"claimed_at", "claim_hash"},
    ) == expected.model_dump(
        mode="json",
        exclude={"claimed_at", "claim_hash"},
    )


def _seal_frozen_search_execution_request_v2(
    *,
    authority_registry: NetworkDispatchBrokerAuthorityRegistryV2,
    authorization: NetworkDispatchAuthorizationV2,
    lineage: SearchExecutionLineageV2,
    execution_request: LiveSearchExecutionRequestV1,
    object_ref: str,
    keys: LedgerTransferKeyringV1,
    created_at: datetime,
    seal: bool,
) -> tuple[bytes | None, str | None, str | None]:
    """Contain raw capability/plaintext and return only ciphertext, hash or a safe code."""

    capability: str | None = None
    payload: FrozenSearchExecutionPayloadV2 | None = None
    plaintext: bytes | None = None
    blob: bytes | None = None
    plaintext_hash: str | None = None
    error_code: str | None = None
    try:
        capability = authority_registry._derive_capability(authorization)
        payload = FrozenSearchExecutionPayloadV2(
            lineage=lineage,
            dispatch_authorization=authorization,
            dispatch_capability_token=capability,
            execution_request=execution_request,
        )
        plaintext = _frozen_search_execution_payload_plaintext_v2(payload)
        plaintext_hash = _sha256_bytes(plaintext)
        if seal:
            blob = _seal_payload(
                direction=TransferDirection.EXECUTION_REQUEST,
                object_ref=object_ref,
                lineage_hash=canonical_sha256(lineage),
                plaintext=plaintext,
                sender_key_ref=keys.request_signing_key_ref,
                signing_private_key=keys.request_signing_private_key,
                recipient_key_ref=keys.network_request_encryption_key_ref,
                recipient_public_key=keys.network_request_encryption_public_key,
                created_at=created_at,
                expires_at=lineage.expires_at,
                object_epoch=1,
            )
    except EncryptedTransferError as error:
        error_code = error.code
    except Exception:
        error_code = "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    capability = None
    payload = None
    plaintext = None
    if error_code is not None or plaintext_hash is None or (seal and blob is None):
        blob = None
        plaintext_hash = None
        return None, None, error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    return blob, plaintext_hash, None


def _open_authorized_execution_request_v2(
    *,
    request_ref: EncryptedSearchTransferRefV2,
    binding: NetworkDispatchEnvelopeBindingRefV2,
    blob: bytes,
    keys: NetworkTransferKeyringV1,
    now: datetime,
) -> tuple[LiveSearchExecutionRequestV1 | None, str | None]:
    """Contain decrypted capability/plaintext and return only a capability-free request."""

    plaintext: bytes | None = None
    payload: FrozenSearchExecutionPayloadV2 | None = None
    verified_payload: FrozenSearchExecutionPayloadV2 | None = None
    execution_request: LiveSearchExecutionRequestV1 | None = None
    error_code: str | None = None
    try:
        plaintext = _open_payload(
            transfer_ref=request_ref,
            blob=blob,
            expected_direction=TransferDirection.EXECUTION_REQUEST,
            trusted_signing_key_ref=keys.ledger_request_signing_key_ref,
            trusted_signing_public_key=keys.ledger_request_signing_public_key,
            recipient_key_ref=keys.request_decryption_key_ref,
            recipient_private_key=keys.request_decryption_private_key,
            now=now,
            current_execution_revocation_epoch=keys.current_execution_revocation_epoch,
        )
        payload = _parse_frozen_search_execution_payload_plaintext_v2(plaintext)
        verified_payload = verify_frozen_search_execution_payload_v2(
            payload=payload,
            binding=binding,
        )
        if verified_payload.lineage != request_ref.lineage:
            error_code = "TRANSFER_V2_EXECUTION_AUTHORITY_MISMATCH"
        else:
            execution_request = verified_payload.execution_request
    except EncryptedTransferError as error:
        error_code = error.code
    except Exception:
        error_code = "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    plaintext = None
    payload = None
    verified_payload = None
    if error_code is not None or execution_request is None:
        return None, error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
    return execution_request, None


def _open_verified_search_result_payload_v2(
    *,
    result_ref: EncryptedSearchTransferRefV2,
    blob: bytes,
    expected_lineage: SearchExecutionLineageV2,
    expected_binding: StartedNetworkDispatchBindingEvidenceV2,
    keys: LedgerTransferKeyringV1,
    provider_receipt_keyring: NetworkDispatchSearchReceiptVerifierKeyringV2,
    now: datetime,
) -> tuple[FrozenSearchResultPayloadV2 | None, str | None]:
    """Contain decrypted result plaintext and return only a verified payload or safe code."""

    plaintext: bytes | None = None
    payload: FrozenSearchResultPayloadV2 | None = None
    error_code: str | None = None
    try:
        plaintext = _open_payload(
            transfer_ref=result_ref,
            blob=blob,
            expected_direction=TransferDirection.SEARCH_RESULT,
            trusted_signing_key_ref=keys.network_result_signing_key_ref,
            trusted_signing_public_key=keys.network_result_signing_public_key,
            recipient_key_ref=keys.result_decryption_key_ref,
            recipient_private_key=keys.result_decryption_private_key,
            now=now,
            current_execution_revocation_epoch=keys.current_execution_revocation_epoch,
        )
        payload = FrozenSearchResultPayloadV2.model_validate_json(plaintext)
        if (
            payload.lineage != expected_lineage
            or payload.dispatch_binding != expected_binding
            or payload.execution_request_hash != expected_lineage.execution_request_hash
        ):
            error_code = "TRANSFER_V2_RESULT_LINEAGE_MISMATCH"
        else:
            provider_receipt_keyring.verify(
                lineage=expected_lineage,
                page=payload.result_page,
            )
    except EncryptedTransferError as error:
        error_code = error.code
    except Exception:
        error_code = "TRANSFER_V2_RESULT_PAYLOAD_INVALID"
    plaintext = None
    if error_code is not None or payload is None:
        payload = None
        return None, error_code or "TRANSFER_V2_RESULT_PAYLOAD_INVALID"
    return payload, None


class LedgerAuthorizedEncryptedSearchTransferV2:
    """Broker-side V2 seal/stage and Ledger-side verified result open boundary."""

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: LedgerTransferKeyringV1,
        authority_registry: NetworkDispatchBrokerAuthorityRegistryV2,
        verifier_keyring: NetworkDispatchBindingVerifierKeyringV2,
        provider_receipt_keyring: NetworkDispatchSearchReceiptVerifierKeyringV2,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(authority_registry, NetworkDispatchBrokerAuthorityRegistryV2):
            raise TypeError("dispatch broker authority registry is required")
        if not isinstance(verifier_keyring, NetworkDispatchBindingVerifierKeyringV2):
            raise TypeError("dispatch verifier keyring is required")
        if type(provider_receipt_keyring) is not NetworkDispatchSearchReceiptVerifierKeyringV2:
            raise TypeError("pinned V2 Provider receipt keyring is required")
        self._store = store
        self._keys = keys
        self._authority_registry = authority_registry
        self._verifier_keyring = verifier_keyring
        self._provider_receipt_keyring = provider_receipt_keyring
        self._clock = clock or _utc_now

    def _stage_execution_request_core(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV2,
        execution_request: LiveSearchExecutionRequestV1,
        binding_id: UUID,
    ) -> StagedNetworkDispatchRequestV2:
        now = _validate_now(self._clock())
        invalid_authorization = False
        try:
            validated_authorization = NetworkDispatchAuthorizationV2.model_validate_json(
                authorization.model_dump_json()
            )
            lineage = search_execution_lineage_v2_from_authorization(validated_authorization)
        except (AttributeError, TypeError, ValueError):
            invalid_authorization = True
        if invalid_authorization:
            _raise_safe_transfer_error("TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
        if lineage.revocation_epoch != self._keys.current_execution_revocation_epoch:
            raise EncryptedTransferError("TRANSFER_EXECUTION_EPOCH_REVOKED")
        if now < lineage.issued_at or now >= lineage.expires_at:
            raise EncryptedTransferError("TRANSFER_EXECUTION_WINDOW_CLOSED")
        lineage_hash = canonical_sha256(lineage)
        claim_hash = canonical_sha256(
            {
                "authorization_hash": validated_authorization.authorization_hash,
                "authorization_ref": validated_authorization.authorization_ref,
                "direction": TransferDirection.EXECUTION_REQUEST.value,
                "dispatch_nonce": lineage.dispatch_nonce,
                "lineage_hash": lineage_hash,
                "operation_key": lineage.operation_key,
                "schema_version": "showra.growth.network-dispatch-request-claim.v2",
            }
        )
        with self._store.claimed_object(claim_hash=claim_hash) as object_ref:
            state = self._store.state(object_ref)
            if state is TransferObjectState.TOMBSTONED:
                raise EncryptedTransferError("TRANSFER_REQUEST_ALREADY_CONSUMED")
            candidate_blob, plaintext_hash, error_code = _seal_frozen_search_execution_request_v2(
                authority_registry=self._authority_registry,
                authorization=validated_authorization,
                lineage=lineage,
                execution_request=execution_request,
                object_ref=object_ref,
                keys=self._keys,
                created_at=now,
                seal=state not in {TransferObjectState.STAGED, TransferObjectState.COMMITTED},
            )
            if error_code is not None or plaintext_hash is None:
                _raise_safe_transfer_error(error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
            if state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                blob = _read_existing_transfer_blob(
                    store=self._store,
                    object_ref=object_ref,
                    state=state,
                )
            else:
                if candidate_blob is None:
                    _raise_safe_transfer_error("TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
                blob = candidate_blob
                self._store.stage_once(object_ref=object_ref, blob=blob)
            request_ref = _ref_v2_from_blob(blob, lineage=lineage)
            envelope = _verify_envelope_metadata_and_signature(
                transfer_ref=request_ref,
                blob=blob,
                expected_direction=TransferDirection.EXECUTION_REQUEST,
                trusted_signing_key_ref=self._keys.request_signing_key_ref,
                trusted_signing_public_key=self._keys.request_signing_private_key.public_key(),
                recipient_key_ref=self._keys.network_request_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=(self._keys.current_execution_revocation_epoch),
            )
            if not hmac.compare_digest(envelope.plaintext_hash, plaintext_hash):
                raise EncryptedTransferError("TRANSFER_REQUEST_IDEMPOTENCY_CONFLICT")
            binding = self._authority_registry.build_binding(
                authorization=validated_authorization,
                request_ref=request_ref,
                binding_id=binding_id,
            )
            return StagedNetworkDispatchRequestV2(
                request_ref=request_ref,
                binding=binding,
            )

    def _try_stage_execution_request(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV2,
        execution_request: LiveSearchExecutionRequestV1,
        binding_id: UUID,
    ) -> tuple[StagedNetworkDispatchRequestV2 | None, str | None]:
        staged_request: StagedNetworkDispatchRequestV2 | None = None
        error_code: str | None = None
        try:
            staged_request = self._stage_execution_request_core(
                authorization=authorization,
                execution_request=execution_request,
                binding_id=binding_id,
            )
        except EncryptedTransferError as error:
            error_code = error.code
        except Exception:
            error_code = "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
        authorization = None
        execution_request = None
        if error_code is not None or staged_request is None:
            staged_request = None
            return None, error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID"
        return staged_request, None

    def stage_execution_request(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV2,
        execution_request: LiveSearchExecutionRequestV1,
        binding_id: UUID,
    ) -> StagedNetworkDispatchRequestV2:
        staged_request, error_code = self._try_stage_execution_request(
            authorization=authorization,
            execution_request=execution_request,
            binding_id=binding_id,
        )
        authorization = None
        execution_request = None
        if error_code is not None or staged_request is None:
            staged_request = None
            _raise_safe_transfer_error(error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
        return staged_request

    def open_search_result(
        self,
        *,
        staged_request: StagedNetworkDispatchRequestV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
        result_ref: EncryptedSearchTransferRefV2,
    ) -> FrozenSearchResultPayloadV2:
        now = _validate_now(self._clock())
        verified_start = verify_started_network_dispatch_for_request_v2(
            request_ref=staged_request.request_ref,
            started_binding=started_binding,
            verifier_keyring=self._verifier_keyring,
            now=now,
        )
        expected_lineage = staged_request.request_ref.lineage
        try:
            validated_result_ref = EncryptedSearchTransferRefV2.model_validate_json(
                result_ref.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_RESULT_REF_INVALID") from error
        if (
            verified_start.binding != staged_request.binding
            or validated_result_ref.direction is not TransferDirection.SEARCH_RESULT
            or validated_result_ref.lineage != expected_lineage
            or validated_result_ref.lineage_hash != canonical_sha256(expected_lineage)
        ):
            raise EncryptedTransferError("TRANSFER_V2_RESULT_LINEAGE_MISMATCH")
        blob = self._store.read_verified(validated_result_ref)
        payload, error_code = _open_verified_search_result_payload_v2(
            result_ref=validated_result_ref,
            blob=blob,
            expected_lineage=expected_lineage,
            expected_binding=verified_start,
            keys=self._keys,
            provider_receipt_keyring=self._provider_receipt_keyring,
            now=now,
        )
        if error_code is not None or payload is None:
            payload = None
            _raise_safe_transfer_error(error_code or "TRANSFER_V2_RESULT_PAYLOAD_INVALID")
        return payload


class AuthorizedEncryptedSearchNetworkV2:
    """Network-zone V2 boundary that verifies the durable B START latch before store I/O."""

    customer_side_effects = False
    database_access = False

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: NetworkTransferKeyringV1,
        verifier_keyring: NetworkDispatchBindingVerifierKeyringV2,
        provider_registry: NetworkDispatchSearchProviderRegistryV2,
        organization_id: UUID,
        workload_identity: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if type(organization_id) is not UUID:
            raise TypeError("network dispatch organization id must be a UUID")
        _NetworkDispatchSigningKeyMetadataV2(
            key_id=workload_identity,
            key_version="workload-v1",
            signing_epoch=1,
        )
        if not isinstance(verifier_keyring, NetworkDispatchBindingVerifierKeyringV2):
            raise TypeError("dispatch verifier keyring is required")
        if type(provider_registry) is not NetworkDispatchSearchProviderRegistryV2:
            raise TypeError("pinned V2 Network Provider registry is required")
        self._store = store
        self._keys = keys
        self._verifier_keyring = verifier_keyring
        self._provider_registry = provider_registry
        self._organization_id = organization_id
        self._workload_identity = workload_identity
        self._clock = clock or _utc_now

    def _verify_before_io(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
        now: datetime,
    ) -> tuple[EncryptedSearchTransferRefV2, StartedNetworkDispatchBindingEvidenceV2]:
        verified_start = verify_started_network_dispatch_for_request_v2(
            request_ref=request_ref,
            started_binding=started_binding,
            verifier_keyring=self._verifier_keyring,
            now=now,
        )
        if not isinstance(request_ref, EncryptedSearchTransferRefV2):
            raise EncryptedTransferError("TRANSFER_V1_PRODUCTION_HARD_BLOCKED")
        try:
            validated_ref = EncryptedSearchTransferRefV2.model_validate_json(
                request_ref.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V2_REQUEST_REF_INVALID") from error
        if (
            validated_ref.lineage.organization_id != str(self._organization_id)
            or validated_ref.lineage.network_workload_identity != self._workload_identity
            or verified_start.started_by_workload != self._workload_identity
        ):
            raise EncryptedTransferError("TRANSFER_V2_NETWORK_TENANT_OR_WORKLOAD_MISMATCH")
        return validated_ref, verified_start

    def _admit_execution(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
    ) -> NetworkDispatchExecutionAdmissionV2:
        now = _validate_now(self._clock())
        validated_ref, verified_start = self._verify_before_io(
            request_ref=request_ref,
            started_binding=started_binding,
            now=now,
        )
        self._provider_registry.assert_runtime(lineage=validated_ref.lineage)
        expected_claim = _network_dispatch_execution_claim_v2(
            request_ref=validated_ref,
            started_binding=verified_start,
            claimed_at=now,
        )
        created, execution_claim = self._store.claim_network_execution_once(claim=expected_claim)
        if not _network_dispatch_execution_claim_core_matches(
            actual=execution_claim,
            expected=expected_claim,
        ):
            raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_CLAIM_CONFLICT")
        if not created:
            recovered_result_ref = self._recover_staged_result(
                request_ref=validated_ref,
                binding=verified_start.binding,
                now=now,
            )
            if recovered_result_ref is None:
                raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_AMBIGUOUS")
            return NetworkDispatchExecutionAdmissionV2(
                status=NetworkDispatchExecutionAdmissionStatus.RECOVERED_RESULT,
                execution_claim=execution_claim,
                recovered_result_ref=recovered_result_ref,
            )
        blob = self._store.read_verified(validated_ref)
        execution_request, error_code = _open_authorized_execution_request_v2(
            request_ref=validated_ref,
            binding=verified_start.binding,
            blob=blob,
            keys=self._keys,
            now=now,
        )
        if error_code is not None or execution_request is None:
            _raise_safe_transfer_error(error_code or "TRANSFER_V2_EXECUTION_PAYLOAD_INVALID")
        return NetworkDispatchExecutionAdmissionV2(
            status=NetworkDispatchExecutionAdmissionStatus.AUTHORIZED,
            execution_claim=execution_claim,
            execution_request=execution_request,
        )

    def admit_execution(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
    ) -> NetworkDispatchExecutionAdmissionV2:
        del request_ref, started_binding
        raise EncryptedTransferError("TRANSFER_V2_DIRECT_EXECUTION_PAYLOAD_ACCESS_BLOCKED")

    def open_execution_request(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
    ) -> FrozenSearchExecutionPayloadV2:
        del request_ref, started_binding
        raise EncryptedTransferError("TRANSFER_V2_DIRECT_EXECUTION_PAYLOAD_ACCESS_BLOCKED")

    def _recover_staged_result(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV2,
        binding: NetworkDispatchEnvelopeBindingRefV2,
        now: datetime,
    ) -> EncryptedSearchTransferRefV2 | None:
        result_claim_hash = _network_dispatch_result_claim_hash_v2(
            request_ref=request_ref,
            binding=binding,
        )
        with self._store.exclusive_claim_lock(claim_hash=result_claim_hash):
            object_ref = self._store.read_claimed_object_ref(claim_hash=result_claim_hash)
            if object_ref is None:
                return None
            state = self._store.state(object_ref)
            if state not in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                return None
            blob = _read_existing_transfer_blob(
                store=self._store,
                object_ref=object_ref,
                state=state,
            )
            result_ref = _ref_v2_from_blob(blob, lineage=request_ref.lineage)
            _verify_envelope_metadata_and_signature(
                transfer_ref=result_ref,
                blob=blob,
                expected_direction=TransferDirection.SEARCH_RESULT,
                trusted_signing_key_ref=self._keys.result_signing_key_ref,
                trusted_signing_public_key=self._keys.result_signing_private_key.public_key(),
                recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=(self._keys.current_execution_revocation_epoch),
            )
            return result_ref

    def _stage_search_result(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
        execution_request: LiveSearchExecutionRequestV1,
        result_page: LiveSearchResultPageV1,
    ) -> tuple[EncryptedSearchTransferRefV2 | None, str | None]:
        """Contain result DTO/plaintext across seal, store, verify and tombstone I/O."""

        result_payload: FrozenSearchResultPayloadV2 | None = None
        plaintext: bytes | None = None
        result_ref: EncryptedSearchTransferRefV2 | None = None
        error_code: str | None = None
        try:
            now = _validate_now(self._clock())
            validated_ref, verified_start = self._verify_before_io(
                request_ref=request_ref,
                started_binding=started_binding,
                now=now,
            )
            expected_claim = _network_dispatch_execution_claim_v2(
                request_ref=validated_ref,
                started_binding=verified_start,
                claimed_at=now,
            )
            execution_claim = self._store.read_network_execution_claim(
                binding_hash=verified_start.binding.binding_hash
            )
            if execution_claim is None or not _network_dispatch_execution_claim_core_matches(
                actual=execution_claim,
                expected=expected_claim,
            ):
                raise EncryptedTransferError("TRANSFER_V2_NETWORK_EXECUTION_NOT_ADMITTED")
            lineage = validated_ref.lineage
            if (
                execution_request.search_attempt_ref != lineage.search_attempt_ref
                or execution_request.provider_binding_ref != lineage.provider_binding_ref
                or execution_request.request_nonce != lineage.request_nonce
                or execution_request.provider_capabilities_hash
                != lineage.provider_capabilities_hash
                or execution_request.query_hash != lineage.query_hash
                or canonical_sha256(execution_request) != lineage.execution_request_hash
            ):
                raise EncryptedTransferError("TRANSFER_V2_EXECUTION_AUTHORITY_MISMATCH")
            result_payload = FrozenSearchResultPayloadV2(
                lineage=validated_ref.lineage,
                execution_request_hash=validated_ref.lineage.execution_request_hash,
                dispatch_binding=verified_start,
                result_page=result_page,
            )
            plaintext = _canonical_bytes(result_payload)
            claim_hash = _network_dispatch_result_claim_hash_v2(
                request_ref=validated_ref,
                binding=verified_start.binding,
            )
            with self._store.claimed_object(claim_hash=claim_hash) as object_ref:
                state = self._store.state(object_ref)
                if state is TransferObjectState.TOMBSTONED:
                    raise EncryptedTransferError("TRANSFER_RESULT_ALREADY_CONSUMED")
                if state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                    blob = _read_existing_transfer_blob(
                        store=self._store,
                        object_ref=object_ref,
                        state=state,
                    )
                else:
                    blob = _seal_payload(
                        direction=TransferDirection.SEARCH_RESULT,
                        object_ref=object_ref,
                        lineage_hash=validated_ref.lineage_hash,
                        plaintext=plaintext,
                        sender_key_ref=self._keys.result_signing_key_ref,
                        signing_private_key=self._keys.result_signing_private_key,
                        recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                        recipient_public_key=(self._keys.ledger_result_encryption_public_key),
                        created_at=now,
                        expires_at=validated_ref.lineage.expires_at,
                        object_epoch=1,
                    )
                    self._store.stage_once(object_ref=object_ref, blob=blob)
                result_ref = _ref_v2_from_blob(blob, lineage=validated_ref.lineage)
                envelope = _verify_envelope_metadata_and_signature(
                    transfer_ref=result_ref,
                    blob=blob,
                    expected_direction=TransferDirection.SEARCH_RESULT,
                    trusted_signing_key_ref=self._keys.result_signing_key_ref,
                    trusted_signing_public_key=(self._keys.result_signing_private_key.public_key()),
                    recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                    now=now,
                    current_execution_revocation_epoch=(
                        self._keys.current_execution_revocation_epoch
                    ),
                )
                if not hmac.compare_digest(
                    envelope.plaintext_hash,
                    _sha256_bytes(plaintext),
                ):
                    raise EncryptedTransferError("TRANSFER_RESULT_IDEMPOTENCY_CONFLICT")
                self._store.tombstone_once(
                    transfer_ref=validated_ref,
                    acknowledged_hash=result_ref.object_hash,
                    consumed_at=now,
                    reason="NETWORK_RESULT_STAGED",
                )
        except EncryptedTransferError as error:
            error_code = error.code
        except Exception:
            error_code = "TRANSFER_V2_RESULT_STAGE_FAILED"
        execution_request = None
        result_page = None
        result_payload = None
        plaintext = None
        if error_code is not None or result_ref is None:
            result_ref = None
            return None, error_code or "TRANSFER_V2_RESULT_STAGE_FAILED"
        return result_ref, None

    def stage_search_result(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
        execution_request: LiveSearchExecutionRequestV1,
        result_page: LiveSearchResultPageV1,
    ) -> EncryptedSearchTransferRefV2:
        del request_ref, started_binding, execution_request, result_page
        raise EncryptedTransferError("TRANSFER_V2_DIRECT_RESULT_STAGE_BLOCKED")

    def _execute_authorized_search_and_stage(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
        execution_request: LiveSearchExecutionRequestV1,
    ) -> tuple[EncryptedSearchTransferRefV2 | None, str | None]:
        """Contain Provider request/result objects and expose only a ref or safe code."""

        page: LiveSearchResultPageV1 | None = None
        result_ref: EncryptedSearchTransferRefV2 | None = None
        error_code: str | None = None
        try:
            page = self._provider_registry.invoke_search(
                lineage=request_ref.lineage,
                request=execution_request,
                captured_at=request_ref.created_at,
            )
            result_ref, error_code = self._stage_search_result(
                request_ref=request_ref,
                started_binding=started_binding,
                execution_request=execution_request,
                result_page=page,
            )
        except EncryptedTransferError as error:
            error_code = error.code
        except Exception:
            error_code = "TRANSFER_V2_PROVIDER_EXECUTION_FAILED"
        execution_request = None
        page = None
        if error_code is not None or result_ref is None:
            result_ref = None
            return None, error_code or "TRANSFER_V2_PROVIDER_EXECUTION_FAILED"
        return result_ref, None

    def execute_search_once(
        self,
        *,
        request_ref: EncryptedSearchTransferRefV1 | EncryptedSearchTransferRefV2,
        started_binding: StartedNetworkDispatchBindingEvidenceV2,
    ) -> NetworkDispatchSearchOutcomeV2:
        """The sole provider owner; LIVE/socket providers remain hard-blocked."""

        admission = self._admit_execution(
            request_ref=request_ref,
            started_binding=started_binding,
        )
        if admission.status is NetworkDispatchExecutionAdmissionStatus.RECOVERED_RESULT:
            if admission.recovered_result_ref is None:
                admission = None
                _raise_safe_transfer_error("TRANSFER_V2_NETWORK_RESULT_RECOVERY_INVALID")
            return NetworkDispatchSearchOutcomeV2(
                status=NetworkDispatchSearchOutcomeStatus.RESULT_RECOVERED,
                result_ref=admission.recovered_result_ref,
            )
        execution_request = admission.execution_request
        admission = None
        if execution_request is None or not isinstance(request_ref, EncryptedSearchTransferRefV2):
            execution_request = None
            _raise_safe_transfer_error("TRANSFER_V2_NETWORK_EXECUTION_ADMISSION_INVALID")
        result_ref, error_code = self._execute_authorized_search_and_stage(
            request_ref=request_ref,
            started_binding=started_binding,
            execution_request=execution_request,
        )
        execution_request = None
        if error_code is not None or result_ref is None:
            _raise_safe_transfer_error(error_code or "TRANSFER_V2_PROVIDER_EXECUTION_FAILED")
        return NetworkDispatchSearchOutcomeV2(
            status=NetworkDispatchSearchOutcomeStatus.RESULT_STAGED,
            result_ref=result_ref,
        )


class NetworkDispatchAuthorizationV3(_StrictTransferDTO):
    """V3 dispatch authority with an explicit, hash-bound operation route."""

    schema_version: Literal["showra.growth.network-dispatch-authorization.v3"] = (
        "showra.growth.network-dispatch-authorization.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    authorization_id: UUID
    authorization_ref: DispatchAuthorizationRef
    dispatch_intent_audit_id: UUID
    dispatch_intent_consumed_at: AwareDatetime
    dispatch_lease_id: UUID
    dispatch_nonce: Sha256
    execution_grant_hash: Sha256
    execution_grant_id: UUID
    execution_request_hash: Sha256
    expires_at: AwareDatetime
    initial_status: Literal["CLAIMED"] = "CLAIMED"
    issued_at: AwareDatetime
    jti: UUID
    lease_revocation_epoch: StrictInt = Field(ge=1)
    network_policy_hash: Sha256
    network_worker_identity: LedgerIdentifier
    operation_key: LedgerIdentifier
    organization_id: UUID
    provider_admission_hash: Sha256
    provider_admission_id: UUID
    provider_binding_fingerprint: Sha256
    provider_binding_id: UUID
    provider_capability_hash: Sha256
    provider_id: LedgerIdentifier
    provider_registry_hash: Sha256
    provider_version: LedgerIdentifier
    query_hash: Sha256
    request_nonce: Sha256
    round_ordinal: StrictInt = Field(ge=1, le=3)
    search_attempt_id: UUID
    search_run_id: UUID
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)
    source_policy_hash: Sha256
    source_policy_set_hash: Sha256
    study_id: UUID
    temporal_activity_attempt: StrictInt = Field(ge=1)
    temporal_activity_id: LedgerIdentifier
    temporal_namespace: LedgerIdentifier
    temporal_scheduled_at: AwareDatetime
    temporal_workflow_id: LedgerIdentifier
    temporal_workflow_run_id: LedgerIdentifier
    authorization_hash: Sha256

    @model_validator(mode="after")
    def exact_v3_authority(self) -> NetworkDispatchAuthorizationV3:
        expected_ref = f"network-dispatch-auth:{self.authorization_id}:epoch:{self.signing_epoch}"
        if self.authorization_ref != expected_ref:
            raise ValueError("V3 dispatch authorization ref is not canonical")
        if any(
            value.utcoffset() != timedelta(0)
            for value in (
                self.dispatch_intent_consumed_at,
                self.temporal_scheduled_at,
                self.issued_at,
                self.expires_at,
            )
        ):
            raise ValueError("V3 dispatch authorization timestamps must use UTC")
        if (
            self.dispatch_intent_consumed_at > self.issued_at
            or self.temporal_scheduled_at > self.issued_at
            or self.expires_at <= self.issued_at
            or self.expires_at - self.issued_at > timedelta(seconds=60)
        ):
            raise ValueError("V3 dispatch authorization time window is invalid")
        if self.authorization_hash != network_dispatch_authorization_hash_v3(self):
            raise ValueError("V3 dispatch authorization hash mismatch")
        return self


def network_dispatch_authorization_document_v3(
    authorization: NetworkDispatchAuthorizationV3,
) -> dict[str, object]:
    return authorization.model_dump(mode="json", exclude={"authorization_hash"})


def network_dispatch_authorization_hash_v3(
    value: NetworkDispatchAuthorizationV3 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_authorization_document_v3(value)
        if isinstance(value, NetworkDispatchAuthorizationV3)
        else dict(value)
    )
    document.pop("authorization_hash", None)
    document.setdefault(
        "schema_version",
        "showra.growth.network-dispatch-authorization.v3",
    )
    return canonical_sha256(document)


class SearchExecutionLineageV3(_StrictTransferDTO):
    """Operation-discriminated lineage for both V3 read-only provider calls."""

    schema_version: Literal["showra.growth.search-execution-lineage.v3"] = (
        "showra.growth.search-execution-lineage.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    organization_id: SafeReference
    study_ref: SafeReference
    search_run_ref: SafeReference
    round_ordinal: StrictInt = Field(ge=1, le=3)
    search_attempt_ref: SafeReference
    operation_key: SafeReference
    provider_admission_ref: SafeReference
    provider_admission_hash: Sha256
    provider_binding_ref: SafeReference
    provider_binding_fingerprint: Sha256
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
    temporal_activity_attempt: StrictInt = Field(ge=1)
    temporal_scheduled_at: AwareDatetime
    dispatch_nonce: Sha256
    network_workload_identity: SafeReference
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    revocation_epoch: StrictInt = Field(ge=1)
    dispatch_authorization_ref: DispatchAuthorizationRef
    dispatch_authorization_hash: Sha256
    dispatch_authorization_jti: UUID
    dispatch_authorization_signing_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0
    channel_send_count: Literal[0] = 0
    page_publish_count: Literal[0] = 0
    source_fetch_count: Literal[0] = 0

    @model_validator(mode="after")
    def bounded_v3_authorized_execution(self) -> SearchExecutionLineageV3:
        if self.expires_at <= self.issued_at:
            raise ValueError("V3 execution lineage must expire after issuance")
        if self.expires_at - self.issued_at > timedelta(seconds=60):
            raise ValueError("V3 execution lineage lifetime exceeds dispatch authority")
        if self.temporal_scheduled_at > self.issued_at:
            raise ValueError("V3 execution lineage predates its Temporal schedule")
        expected_suffix = f":epoch:{self.dispatch_authorization_signing_epoch}"
        if not self.dispatch_authorization_ref.endswith(expected_suffix):
            raise ValueError("V3 execution lineage crossed dispatch authorization epoch")
        return self


def search_execution_lineage_v3_from_authorization(
    authorization: NetworkDispatchAuthorizationV3,
) -> SearchExecutionLineageV3:
    return SearchExecutionLineageV3(
        operation_kind=authorization.operation_kind,
        organization_id=str(authorization.organization_id),
        study_ref=str(authorization.study_id),
        search_run_ref=str(authorization.search_run_id),
        round_ordinal=authorization.round_ordinal,
        search_attempt_ref=str(authorization.search_attempt_id),
        operation_key=authorization.operation_key,
        provider_admission_ref=str(authorization.provider_admission_id),
        provider_admission_hash=authorization.provider_admission_hash,
        provider_binding_ref=str(authorization.provider_binding_id),
        provider_binding_fingerprint=authorization.provider_binding_fingerprint,
        provider_id=authorization.provider_id,
        provider_version=authorization.provider_version,
        provider_capabilities_hash=authorization.provider_capability_hash,
        provider_registry_hash=authorization.provider_registry_hash,
        source_policy_set_hash=authorization.source_policy_set_hash,
        source_policy_hash=authorization.source_policy_hash,
        network_policy_hash=authorization.network_policy_hash,
        query_hash=authorization.query_hash,
        execution_request_hash=authorization.execution_request_hash,
        request_nonce=authorization.request_nonce,
        temporal_namespace=authorization.temporal_namespace,
        temporal_workflow_id=authorization.temporal_workflow_id,
        temporal_workflow_run_id=authorization.temporal_workflow_run_id,
        temporal_activity_id=authorization.temporal_activity_id,
        temporal_activity_attempt=authorization.temporal_activity_attempt,
        temporal_scheduled_at=authorization.temporal_scheduled_at,
        dispatch_nonce=authorization.dispatch_nonce,
        network_workload_identity=authorization.network_worker_identity,
        issued_at=authorization.issued_at,
        expires_at=authorization.expires_at,
        revocation_epoch=authorization.lease_revocation_epoch,
        dispatch_authorization_ref=authorization.authorization_ref,
        dispatch_authorization_hash=authorization.authorization_hash,
        dispatch_authorization_jti=authorization.jti,
        dispatch_authorization_signing_epoch=authorization.signing_epoch,
    )


def _lineage_v3_matches_authorization(
    lineage: SearchExecutionLineageV3,
    authorization: NetworkDispatchAuthorizationV3,
) -> bool:
    return lineage == search_execution_lineage_v3_from_authorization(authorization)


def _lineage_v2_projection_from_v3(
    lineage: SearchExecutionLineageV3,
) -> SearchExecutionLineageV2:
    values = lineage.model_dump(exclude={"operation_kind", "schema_version"})
    return SearchExecutionLineageV2.model_validate(values)


NetworkDispatchExecutionRequestV3 = (
    LiveSearchExecutionRequestV1
    | LiveAccountDiscoveryExecutionRequestV1
    | LiveAccountDiscoveryExecutionRequestV2
)
NetworkDispatchResultPageV3 = (
    LiveSearchResultPageV1 | LiveAccountDiscoveryResultPageV1 | LiveAccountDiscoveryResultPageV2
)


def _request_matches_operation_v3(
    operation_kind: NetworkDispatchOperationKindV3,
    request: object,
) -> bool:
    return (
        operation_kind is NetworkDispatchOperationKindV3.SEARCH
        and type(request) is LiveSearchExecutionRequestV1
    ) or (
        operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
        and type(request)
        in (LiveAccountDiscoveryExecutionRequestV1, LiveAccountDiscoveryExecutionRequestV2)
    )


def _active_request_matches_operation_v3(
    operation_kind: NetworkDispatchOperationKindV3,
    request: object,
) -> bool:
    """New dispatches require V2 discovery; V1 remains decode-only history."""

    return (
        operation_kind is NetworkDispatchOperationKindV3.SEARCH
        and type(request) is LiveSearchExecutionRequestV1
    ) or (
        operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
        and type(request) is LiveAccountDiscoveryExecutionRequestV2
    )


def _result_matches_operation_v3(
    operation_kind: NetworkDispatchOperationKindV3,
    result: object,
) -> bool:
    return (
        operation_kind is NetworkDispatchOperationKindV3.SEARCH
        and type(result) is LiveSearchResultPageV1
    ) or (
        operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY
        and type(result) in (LiveAccountDiscoveryResultPageV1, LiveAccountDiscoveryResultPageV2)
    )


class EncryptedNetworkDispatchTransferRefV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.encrypted-network-dispatch-transfer-ref.v3"] = (
        "showra.growth.encrypted-network-dispatch-transfer-ref.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    direction: TransferDirection
    object_ref: ObjectRef
    object_hash: Sha256
    plaintext_hash: Sha256
    lineage: SearchExecutionLineageV3
    lineage_hash: Sha256
    sender_signing_key: TransferKeyRefV1
    recipient_encryption_key: TransferKeyRefV1
    created_at: AwareDatetime
    expires_at: AwareDatetime
    byte_size: StrictInt = Field(ge=1, le=_MAX_OBJECT_BYTES)
    object_epoch: StrictInt = Field(ge=1)
    customer_write_operation_count: Literal[0] = 0

    @model_validator(mode="after")
    def exact_v3_ref(self) -> EncryptedNetworkDispatchTransferRefV3:
        if self.operation_kind is not self.lineage.operation_kind:
            raise ValueError("V3 transfer operation crossed its lineage")
        if self.lineage_hash != canonical_sha256(self.lineage):
            raise ValueError("V3 transfer lineage hash mismatch")
        if (
            self.expires_at <= self.created_at
            or self.expires_at > self.lineage.expires_at
            or self.created_at < self.lineage.issued_at
        ):
            raise ValueError("V3 transfer object exceeded dispatch authority")
        return self


class NetworkDispatchEnvelopeBindingRefV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.network-dispatch-envelope-binding.v3"] = (
        "showra.growth.network-dispatch-envelope-binding.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    authorization_hash: Sha256
    authorization_id: UUID
    authorization_ref: DispatchAuthorizationRef
    binding_id: UUID
    binding_ref: DispatchEnvelopeBindingRef
    capability_token_sha256: Sha256
    expires_at: AwareDatetime
    initial_status: Literal["ISSUED"] = "ISSUED"
    issued_at: AwareDatetime
    jti: UUID
    network_worker_identity: LedgerIdentifier
    request_lineage_hash: Sha256
    request_object_hash: Sha256
    request_object_ref: ObjectRef
    request_plaintext_hash: Sha256
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)
    binding_hash: Sha256
    signature_b64: Ed25519SignatureB64

    @model_validator(mode="after")
    def exact_v3_signed_binding(self) -> NetworkDispatchEnvelopeBindingRefV3:
        expected_authorization_ref = (
            f"network-dispatch-auth:{self.authorization_id}:epoch:{self.signing_epoch}"
        )
        expected_ref = (
            f"network-dispatch-envelope:{self.authorization_id}:epoch:{self.signing_epoch}"
        )
        if self.authorization_ref != expected_authorization_ref:
            raise ValueError("V3 dispatch envelope authorization ref is not canonical")
        if self.binding_ref != expected_ref:
            raise ValueError("V3 dispatch envelope binding ref is not canonical")
        if any(value.utcoffset() != timedelta(0) for value in (self.issued_at, self.expires_at)):
            raise ValueError("V3 dispatch envelope timestamps must use UTC")
        if self.expires_at <= self.issued_at or self.expires_at - self.issued_at > timedelta(
            seconds=60
        ):
            raise ValueError("V3 dispatch envelope time window is invalid")
        if self.binding_hash != network_dispatch_envelope_binding_hash_v3(self):
            raise ValueError("V3 dispatch envelope binding hash mismatch")
        return self


def network_dispatch_envelope_binding_document_v3(
    binding: NetworkDispatchEnvelopeBindingRefV3,
) -> dict[str, object]:
    return {
        "authorization_hash": binding.authorization_hash,
        "authorization_id": str(binding.authorization_id),
        "authorization_ref": binding.authorization_ref,
        "binding_id": str(binding.binding_id),
        "binding_ref": binding.binding_ref,
        "capability_token_sha256": binding.capability_token_sha256,
        "expires_at": binding.expires_at.isoformat(),
        "initial_status": binding.initial_status,
        "issued_at": binding.issued_at.isoformat(),
        "jti": str(binding.jti),
        "network_worker_identity": binding.network_worker_identity,
        "operation_kind": binding.operation_kind.value,
        "request_lineage_hash": binding.request_lineage_hash,
        "request_object_hash": binding.request_object_hash,
        "request_object_ref": binding.request_object_ref,
        "request_plaintext_hash": binding.request_plaintext_hash,
        "schema_version": binding.schema_version,
        "signer_key_id": binding.signer_key_id,
        "signer_key_version": binding.signer_key_version,
        "signing_epoch": binding.signing_epoch,
    }


def network_dispatch_envelope_binding_hash_v3(
    value: NetworkDispatchEnvelopeBindingRefV3 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_envelope_binding_document_v3(value)
        if isinstance(value, NetworkDispatchEnvelopeBindingRefV3)
        else dict(value)
    )
    document.pop("binding_hash", None)
    document.pop("signature_b64", None)
    document.setdefault(
        "schema_version",
        "showra.growth.network-dispatch-envelope-binding.v3",
    )
    return canonical_sha256(document)


class CommittedNetworkDispatchStartV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.committed-network-dispatch-start.v3"] = (
        "showra.growth.committed-network-dispatch-start.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    state: Literal["STARTED"] = "STARTED"
    organization_id: UUID
    authorization_id: UUID
    authorization_hash: Sha256
    binding_id: UUID
    binding_hash: Sha256
    jti: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    network_worker_identity: LedgerIdentifier
    started_at: AwareDatetime
    expires_at: AwareDatetime
    signer_key_id: LedgerIdentifier
    signer_key_version: LedgerIdentifier
    signing_epoch: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def exact_v3_committed_start(self) -> CommittedNetworkDispatchStartV3:
        if (
            self.started_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.started_at >= self.expires_at
        ):
            raise ValueError("V3 committed dispatch START window is invalid")
        return self


class StartedNetworkDispatchBindingEvidenceV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.started-network-dispatch-binding-evidence.v3"] = (
        "showra.growth.started-network-dispatch-binding-evidence.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    binding: NetworkDispatchEnvelopeBindingRefV3
    organization_id: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    status: Literal["STARTED"] = "STARTED"
    started_at: AwareDatetime
    started_by_workload: LedgerIdentifier
    expires_at: AwareDatetime
    start_permit_hash: Sha256
    signature_b64: Ed25519SignatureB64

    @model_validator(mode="after")
    def exact_v3_start_evidence(self) -> StartedNetworkDispatchBindingEvidenceV3:
        binding = self.binding
        if (
            self.operation_kind is not binding.operation_kind
            or self.started_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.started_at < binding.issued_at
            or self.started_at >= binding.expires_at
            or self.started_by_workload != binding.network_worker_identity
            or self.expires_at != binding.expires_at
        ):
            raise ValueError("V3 dispatch START evidence crossed signed binding")
        if self.start_permit_hash != network_dispatch_start_permit_hash_v3(self):
            raise ValueError("V3 dispatch START permit hash mismatch")
        return self


def network_dispatch_start_permit_document_v3(
    permit: StartedNetworkDispatchBindingEvidenceV3,
) -> dict[str, object]:
    binding = permit.binding
    return {
        "authorization_hash": binding.authorization_hash,
        "authorization_id": str(binding.authorization_id),
        "authorization_ref": binding.authorization_ref,
        "binding_hash": binding.binding_hash,
        "binding_id": str(binding.binding_id),
        "binding_ref": binding.binding_ref,
        "expires_at": permit.expires_at.isoformat(),
        "jti": str(binding.jti),
        "operation_key": permit.operation_key,
        "operation_kind": permit.operation_kind.value,
        "organization_id": str(permit.organization_id),
        "schema_version": permit.schema_version,
        "search_attempt_id": str(permit.search_attempt_id),
        "started_at": permit.started_at.isoformat(),
        "started_by_workload": permit.started_by_workload,
        "status": permit.status,
    }


def network_dispatch_start_permit_hash_v3(
    value: StartedNetworkDispatchBindingEvidenceV3 | Mapping[str, object],
) -> str:
    document = (
        network_dispatch_start_permit_document_v3(value)
        if isinstance(value, StartedNetworkDispatchBindingEvidenceV3)
        else dict(value)
    )
    document.pop("start_permit_hash", None)
    document.pop("signature_b64", None)
    document.setdefault(
        "schema_version",
        "showra.growth.started-network-dispatch-binding-evidence.v3",
    )
    return canonical_sha256(document)


@dataclass(frozen=True, slots=True)
class NetworkDispatchBindingVerifierKeyringV3:
    """V3 signature verifier using the same rotated public-key identities as V2."""

    keys: tuple[NetworkDispatchBindingVerificationKeyV2, ...] = field(repr=False)

    def __post_init__(self) -> None:
        NetworkDispatchBindingVerifierKeyringV2(keys=self.keys)

    def _key_for(
        self,
        binding: NetworkDispatchEnvelopeBindingRefV3,
    ) -> NetworkDispatchBindingVerificationKeyV2:
        key = next(
            (
                candidate
                for candidate in self.keys
                if (
                    candidate.key_id,
                    candidate.key_version,
                    candidate.signing_epoch,
                )
                == (
                    binding.signer_key_id,
                    binding.signer_key_version,
                    binding.signing_epoch,
                )
            ),
            None,
        )
        if key is None:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_SIGNING_KEY_UNTRUSTED")
        return key

    def verify(
        self,
        binding: NetworkDispatchEnvelopeBindingRefV3,
    ) -> NetworkDispatchEnvelopeBindingRefV3:
        try:
            validated = NetworkDispatchEnvelopeBindingRefV3.model_validate_json(
                binding.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_BINDING_INVALID") from error
        key = self._key_for(validated)
        try:
            key.public_key.verify(
                base64.b64decode(validated.signature_b64, validate=True),
                _NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V3
                + validated.binding_hash.encode("ascii"),
            )
        except (InvalidSignature, ValueError) as error:
            raise EncryptedTransferError(
                "TRANSFER_V3_DISPATCH_BINDING_SIGNATURE_INVALID"
            ) from error
        return validated

    def verify_start_permit(
        self,
        permit: StartedNetworkDispatchBindingEvidenceV3,
    ) -> StartedNetworkDispatchBindingEvidenceV3:
        try:
            validated = StartedNetworkDispatchBindingEvidenceV3.model_validate_json(
                permit.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_START_EVIDENCE_INVALID") from error
        binding = self.verify(validated.binding)
        key = self._key_for(binding)
        try:
            key.public_key.verify(
                base64.b64decode(validated.signature_b64, validate=True),
                _NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V3
                + validated.start_permit_hash.encode("ascii"),
            )
        except (InvalidSignature, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_START_SIGNATURE_INVALID") from error
        return validated


@dataclass(frozen=True, slots=True)
class NetworkDispatchBrokerAuthorityRegistryV3:
    """V3 signer/KDF registry; it does not register or load any Provider."""

    authorities: tuple[NetworkDispatchBrokerAuthorityBundleV2, ...] = field(repr=False)
    active_identity: tuple[str, str, int]

    def __post_init__(self) -> None:
        NetworkDispatchBrokerAuthorityRegistryV2(
            authorities=self.authorities,
            active_identity=self.active_identity,
        )

    def _authority_for(
        self,
        authorization: NetworkDispatchAuthorizationV3,
    ) -> NetworkDispatchBrokerAuthorityBundleV2:
        try:
            validated = NetworkDispatchAuthorizationV3.model_validate_json(
                authorization.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_AUTHORIZATION_INVALID") from error
        identity = (
            validated.signer_key_id,
            validated.signer_key_version,
            validated.signing_epoch,
        )
        authority = next(
            (candidate for candidate in self.authorities if candidate.identity == identity),
            None,
        )
        if authority is None:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_AUTHORITY_UNTRUSTED")
        return authority

    def _derive_capability(self, authorization: NetworkDispatchAuthorizationV3) -> str:
        authority = self._authority_for(authorization)
        projection = {
            "authorization_hash": authorization.authorization_hash,
            "authorization_ref": authorization.authorization_ref,
            "jti": str(authorization.jti),
            "key_id": authority.capability_deriver.key_id,
            "key_version": authority.capability_deriver.key_version,
            "operation_key": authorization.operation_key,
            "operation_kind": authorization.operation_kind.value,
            "organization_id": str(authorization.organization_id),
            "schema_version": "showra.growth.network-dispatch-capability-kdf.v3",
            "search_attempt_id": str(authorization.search_attempt_id),
            "signing_epoch": authority.capability_deriver.derivation_epoch,
        }
        digest = hmac.new(
            authority.capability_deriver.secret,
            _NETWORK_DISPATCH_CAPABILITY_DOMAIN_V3 + _canonical_bytes(projection),
            hashlib.sha256,
        ).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

    def build_binding(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV3,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        binding_id: UUID,
    ) -> NetworkDispatchEnvelopeBindingRefV3:
        authority = self._authority_for(authorization)
        if (
            type(binding_id) is not UUID
            or request_ref.direction is not TransferDirection.EXECUTION_REQUEST
            or request_ref.operation_kind is not authorization.operation_kind
            or not _lineage_v3_matches_authorization(request_ref.lineage, authorization)
            or request_ref.lineage_hash != canonical_sha256(request_ref.lineage)
        ):
            raise EncryptedTransferError("TRANSFER_V3_BINDING_REQUEST_MISMATCH")
        capability = self._derive_capability(authorization)
        document: dict[str, object] = {
            "authorization_hash": authorization.authorization_hash,
            "authorization_id": str(authorization.authorization_id),
            "authorization_ref": authorization.authorization_ref,
            "binding_id": str(binding_id),
            "binding_ref": (
                f"network-dispatch-envelope:{authorization.authorization_id}:"
                f"epoch:{authorization.signing_epoch}"
            ),
            "capability_token_sha256": dispatch_capability_token_sha256_v2(capability),
            "expires_at": authorization.expires_at.isoformat(),
            "initial_status": "ISSUED",
            "issued_at": authorization.issued_at.isoformat(),
            "jti": str(authorization.jti),
            "network_worker_identity": authorization.network_worker_identity,
            "operation_kind": authorization.operation_kind.value,
            "request_lineage_hash": request_ref.lineage_hash,
            "request_object_hash": request_ref.object_hash,
            "request_object_ref": request_ref.object_ref,
            "request_plaintext_hash": request_ref.plaintext_hash,
            "schema_version": "showra.growth.network-dispatch-envelope-binding.v3",
            "signer_key_id": authorization.signer_key_id,
            "signer_key_version": authorization.signer_key_version,
            "signing_epoch": authorization.signing_epoch,
        }
        binding_hash = network_dispatch_envelope_binding_hash_v3(document)
        signature = authority.signing_key.private_key.sign(
            _NETWORK_DISPATCH_BINDING_SIGNATURE_DOMAIN_V3 + binding_hash.encode("ascii")
        )
        return NetworkDispatchEnvelopeBindingRefV3(
            operation_kind=authorization.operation_kind,
            authorization_hash=authorization.authorization_hash,
            authorization_id=authorization.authorization_id,
            authorization_ref=authorization.authorization_ref,
            binding_id=binding_id,
            binding_ref=str(document["binding_ref"]),
            capability_token_sha256=str(document["capability_token_sha256"]),
            expires_at=authorization.expires_at,
            issued_at=authorization.issued_at,
            jti=authorization.jti,
            network_worker_identity=authorization.network_worker_identity,
            request_lineage_hash=request_ref.lineage_hash,
            request_object_hash=request_ref.object_hash,
            request_object_ref=request_ref.object_ref,
            request_plaintext_hash=request_ref.plaintext_hash,
            signer_key_id=authorization.signer_key_id,
            signer_key_version=authorization.signer_key_version,
            signing_epoch=authorization.signing_epoch,
            binding_hash=binding_hash,
            signature_b64=base64.b64encode(signature).decode("ascii"),
        )

    def sign_committed_start(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV3,
        binding: NetworkDispatchEnvelopeBindingRefV3,
        committed_start: CommittedNetworkDispatchStartV3,
    ) -> StartedNetworkDispatchBindingEvidenceV3:
        authority = self._authority_for(authorization)
        validated_binding = self.verifier_keyring().verify(binding)
        start = CommittedNetworkDispatchStartV3.model_validate_json(
            committed_start.model_dump_json()
        )
        if (
            validated_binding.operation_kind is not authorization.operation_kind
            or start.operation_kind is not authorization.operation_kind
            or validated_binding.authorization_id != authorization.authorization_id
            or validated_binding.authorization_hash != authorization.authorization_hash
            or validated_binding.jti != authorization.jti
            or start.organization_id != authorization.organization_id
            or start.authorization_id != authorization.authorization_id
            or start.authorization_hash != authorization.authorization_hash
            or start.binding_id != validated_binding.binding_id
            or start.binding_hash != validated_binding.binding_hash
            or start.jti != authorization.jti
            or start.search_attempt_id != authorization.search_attempt_id
            or start.operation_key != authorization.operation_key
            or start.network_worker_identity != authorization.network_worker_identity
            or start.started_at < validated_binding.issued_at
            or start.started_at >= validated_binding.expires_at
            or start.expires_at != validated_binding.expires_at
            or start.signer_key_id != authorization.signer_key_id
            or start.signer_key_version != authorization.signer_key_version
            or start.signing_epoch != authorization.signing_epoch
        ):
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_START_AUTHORITY_MISMATCH")
        document: dict[str, object] = {
            "authorization_hash": validated_binding.authorization_hash,
            "authorization_id": str(validated_binding.authorization_id),
            "authorization_ref": validated_binding.authorization_ref,
            "binding_hash": validated_binding.binding_hash,
            "binding_id": str(validated_binding.binding_id),
            "binding_ref": validated_binding.binding_ref,
            "expires_at": start.expires_at.isoformat(),
            "jti": str(validated_binding.jti),
            "operation_key": start.operation_key,
            "operation_kind": start.operation_kind.value,
            "organization_id": str(start.organization_id),
            "schema_version": "showra.growth.started-network-dispatch-binding-evidence.v3",
            "search_attempt_id": str(start.search_attempt_id),
            "started_at": start.started_at.isoformat(),
            "started_by_workload": start.network_worker_identity,
            "status": "STARTED",
        }
        start_hash = network_dispatch_start_permit_hash_v3(document)
        signature = authority.signing_key.private_key.sign(
            _NETWORK_DISPATCH_START_SIGNATURE_DOMAIN_V3 + start_hash.encode("ascii")
        )
        return StartedNetworkDispatchBindingEvidenceV3(
            operation_kind=start.operation_kind,
            binding=validated_binding,
            organization_id=start.organization_id,
            search_attempt_id=start.search_attempt_id,
            operation_key=start.operation_key,
            started_at=start.started_at,
            started_by_workload=start.network_worker_identity,
            expires_at=start.expires_at,
            start_permit_hash=start_hash,
            signature_b64=base64.b64encode(signature).decode("ascii"),
        )

    def verifier_keyring(self) -> NetworkDispatchBindingVerifierKeyringV3:
        return NetworkDispatchBindingVerifierKeyringV3(
            keys=tuple(authority.signing_key.verification_key() for authority in self.authorities)
        )


class FrozenNetworkDispatchExecutionPayloadV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.frozen-network-dispatch-execution-payload.v3"] = (
        "showra.growth.frozen-network-dispatch-execution-payload.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    lineage: SearchExecutionLineageV3
    dispatch_authorization: NetworkDispatchAuthorizationV3 = Field(repr=False)
    dispatch_capability_token: DispatchCapabilityToken = Field(repr=False, exclude=True)
    execution_request: NetworkDispatchExecutionRequestV3 = Field(repr=False)

    @model_validator(mode="after")
    def request_matches_v3_authority(self) -> FrozenNetworkDispatchExecutionPayloadV3:
        request = self.execution_request
        lineage = self.lineage
        if (
            self.operation_kind is not lineage.operation_kind
            or self.operation_kind is not self.dispatch_authorization.operation_kind
            or not _request_matches_operation_v3(self.operation_kind, request)
            or not _lineage_v3_matches_authorization(lineage, self.dispatch_authorization)
            or request.search_attempt_ref != lineage.search_attempt_ref
            or request.provider_binding_ref != lineage.provider_binding_ref
            or request.request_nonce != lineage.request_nonce
            or request.provider_capabilities_hash != lineage.provider_capabilities_hash
            or request.query_hash != lineage.query_hash
            or canonical_sha256(request) != lineage.execution_request_hash
        ):
            raise ValueError("V3 execution request crossed operation authority")
        return self

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(operation_kind={self.operation_kind!r}, "
            f"lineage={self.lineage!r}, dispatch_authorization=<redacted>, "
            "dispatch_capability_token=<redacted>, execution_request=<redacted>)"
        )


def _frozen_network_dispatch_execution_payload_plaintext_v3(
    payload: FrozenNetworkDispatchExecutionPayloadV3,
) -> bytes:
    try:
        return _canonical_bytes(
            {
                "dispatch_authorization": payload.dispatch_authorization.model_dump(mode="json"),
                "dispatch_capability_token": payload.dispatch_capability_token,
                "execution_request": payload.execution_request.model_dump(mode="json"),
                "lineage": payload.lineage.model_dump(mode="json"),
                "operation_kind": payload.operation_kind.value,
                "schema_version": payload.schema_version,
            }
        )
    except Exception:
        _raise_safe_transfer_error("TRANSFER_V3_EXECUTION_PAYLOAD_INVALID")


def _parse_frozen_network_dispatch_execution_payload_v3(
    plaintext: bytes,
) -> FrozenNetworkDispatchExecutionPayloadV3:
    document: dict[str, object] | None = None
    parsed: FrozenNetworkDispatchExecutionPayloadV3 | None = None
    try:
        decoded = json.loads(plaintext)
        if type(decoded) is not dict:
            raise TypeError("V3 execution payload must be an object")
        document = decoded
        operation_kind = NetworkDispatchOperationKindV3(document.pop("operation_kind"))
        lineage = SearchExecutionLineageV3.model_validate_json(
            json.dumps(document.pop("lineage"), separators=(",", ":"))
        )
        authorization = NetworkDispatchAuthorizationV3.model_validate_json(
            json.dumps(document.pop("dispatch_authorization"), separators=(",", ":"))
        )
        request_document = document.pop("execution_request")
        request_contract_version = (
            request_document.get("contract_version") if isinstance(request_document, dict) else None
        )
        if operation_kind is NetworkDispatchOperationKindV3.SEARCH:
            request_type = LiveSearchExecutionRequestV1
        elif request_contract_version == "live-account-discovery-execution-v2":
            request_type = LiveAccountDiscoveryExecutionRequestV2
        else:
            request_type = LiveAccountDiscoveryExecutionRequestV1
        request = request_type.model_validate_json(
            json.dumps(request_document, separators=(",", ":"))
        )
        capability = document.pop("dispatch_capability_token")
        schema_version = document.pop("schema_version")
        if document:
            raise ValueError("V3 execution payload contains extra fields")
        parsed = FrozenNetworkDispatchExecutionPayloadV3(
            schema_version=schema_version,
            operation_kind=operation_kind,
            lineage=lineage,
            dispatch_authorization=authorization,
            dispatch_capability_token=capability,
            execution_request=request,
        )
    except Exception:
        parsed = None
    plaintext = b""
    if document is not None:
        document.clear()
    if parsed is None:
        _raise_safe_transfer_error("TRANSFER_V3_EXECUTION_PAYLOAD_INVALID")
    return parsed


class FrozenNetworkDispatchResultPayloadV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.frozen-network-dispatch-result-payload.v3"] = (
        "showra.growth.frozen-network-dispatch-result-payload.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    lineage: SearchExecutionLineageV3
    execution_request_hash: Sha256
    dispatch_binding: StartedNetworkDispatchBindingEvidenceV3
    result_page: NetworkDispatchResultPageV3

    @model_validator(mode="after")
    def result_matches_v3_started_dispatch(self) -> FrozenNetworkDispatchResultPayloadV3:
        page = self.result_page
        lineage = self.lineage
        start = self.dispatch_binding
        binding = start.binding
        if (
            self.operation_kind is not lineage.operation_kind
            or self.operation_kind is not start.operation_kind
            or self.operation_kind is not binding.operation_kind
            or not _result_matches_operation_v3(self.operation_kind, page)
            or self.execution_request_hash != lineage.execution_request_hash
            or page.search_attempt_ref != lineage.search_attempt_ref
            or page.provider_binding_ref != lineage.provider_binding_ref
            or page.provider_id != lineage.provider_id
            or page.request_nonce != lineage.request_nonce
            or page.provider_capabilities_hash != lineage.provider_capabilities_hash
            or page.query_hash != lineage.query_hash
            or binding.authorization_ref != lineage.dispatch_authorization_ref
            or binding.authorization_hash != lineage.dispatch_authorization_hash
            or binding.jti != lineage.dispatch_authorization_jti
            or binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
            or binding.request_lineage_hash != canonical_sha256(lineage)
            or binding.network_worker_identity != lineage.network_workload_identity
        ):
            raise ValueError("V3 result crossed operation or dispatch binding")
        return self


def _parse_frozen_network_dispatch_result_payload_v3(
    plaintext: bytes,
) -> FrozenNetworkDispatchResultPayloadV3:
    try:
        document = json.loads(plaintext)
        if type(document) is not dict:
            raise TypeError("V3 result payload must be an object")
        operation_kind = NetworkDispatchOperationKindV3(document.pop("operation_kind"))
        lineage = SearchExecutionLineageV3.model_validate_json(
            json.dumps(document.pop("lineage"), separators=(",", ":"))
        )
        start = StartedNetworkDispatchBindingEvidenceV3.model_validate_json(
            json.dumps(document.pop("dispatch_binding"), separators=(",", ":"))
        )
        result_document = document.pop("result_page")
        result_contract_version = (
            result_document.get("contract_version") if isinstance(result_document, dict) else None
        )
        if operation_kind is NetworkDispatchOperationKindV3.SEARCH:
            result_type = LiveSearchResultPageV1
        elif result_contract_version == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2:
            result_type = LiveAccountDiscoveryResultPageV2
        else:
            result_type = LiveAccountDiscoveryResultPageV1
        result_page = result_type.model_validate_json(
            json.dumps(result_document, separators=(",", ":"))
        )
        execution_request_hash = document.pop("execution_request_hash")
        schema_version = document.pop("schema_version")
        if document:
            raise ValueError("V3 result payload contains extra fields")
        return FrozenNetworkDispatchResultPayloadV3(
            schema_version=schema_version,
            operation_kind=operation_kind,
            lineage=lineage,
            execution_request_hash=execution_request_hash,
            dispatch_binding=start,
            result_page=result_page,
        )
    except EncryptedTransferError:
        raise
    except Exception:
        _raise_safe_transfer_error("TRANSFER_V3_RESULT_PAYLOAD_INVALID")


class StagedNetworkDispatchRequestV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.staged-network-dispatch-request.v3"] = (
        "showra.growth.staged-network-dispatch-request.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    request_ref: EncryptedNetworkDispatchTransferRefV3
    binding: NetworkDispatchEnvelopeBindingRefV3

    @model_validator(mode="after")
    def exact_v3_staged_request(self) -> StagedNetworkDispatchRequestV3:
        lineage = self.request_ref.lineage
        binding = self.binding
        if (
            self.operation_kind is not self.request_ref.operation_kind
            or self.operation_kind is not lineage.operation_kind
            or self.operation_kind is not binding.operation_kind
            or self.request_ref.direction is not TransferDirection.EXECUTION_REQUEST
            or binding.authorization_ref != lineage.dispatch_authorization_ref
            or binding.authorization_hash != lineage.dispatch_authorization_hash
            or binding.jti != lineage.dispatch_authorization_jti
            or binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
            or binding.network_worker_identity != lineage.network_workload_identity
            or binding.request_object_ref != self.request_ref.object_ref
            or binding.request_object_hash != self.request_ref.object_hash
            or binding.request_plaintext_hash != self.request_ref.plaintext_hash
            or binding.request_lineage_hash != self.request_ref.lineage_hash
        ):
            raise ValueError("staged V3 request crossed operation binding")
        return self


class NetworkDispatchExecutionClaimV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.network-dispatch-execution-claim.v3"] = (
        "showra.growth.network-dispatch-execution-claim.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    start_permit_hash: Sha256
    binding_hash: Sha256
    authorization_hash: Sha256
    organization_id: UUID
    search_attempt_id: UUID
    operation_key: LedgerIdentifier
    network_worker_identity: LedgerIdentifier
    request_object_ref: ObjectRef
    request_object_hash: Sha256
    request_plaintext_hash: Sha256
    request_lineage_hash: Sha256
    claimed_at: AwareDatetime
    expires_at: AwareDatetime
    status: Literal["CLAIMED"] = "CLAIMED"
    claim_hash: Sha256

    @model_validator(mode="after")
    def exact_v3_execution_claim(self) -> NetworkDispatchExecutionClaimV3:
        if (
            self.claimed_at.utcoffset() != timedelta(0)
            or self.expires_at.utcoffset() != timedelta(0)
            or self.claimed_at >= self.expires_at
        ):
            raise ValueError("V3 network execution claim window is invalid")
        if self.claim_hash != network_dispatch_execution_claim_hash_v3(self):
            raise ValueError("V3 network execution claim hash mismatch")
        return self


def network_dispatch_execution_claim_hash_v3(
    value: NetworkDispatchExecutionClaimV3 | Mapping[str, object],
) -> str:
    if isinstance(value, NetworkDispatchExecutionClaimV3):
        document: dict[str, object] = {
            "authorization_hash": value.authorization_hash,
            "binding_hash": value.binding_hash,
            "claimed_at": value.claimed_at.isoformat(),
            "expires_at": value.expires_at.isoformat(),
            "network_worker_identity": value.network_worker_identity,
            "operation_key": value.operation_key,
            "operation_kind": value.operation_kind.value,
            "organization_id": str(value.organization_id),
            "request_lineage_hash": value.request_lineage_hash,
            "request_object_hash": value.request_object_hash,
            "request_object_ref": value.request_object_ref,
            "request_plaintext_hash": value.request_plaintext_hash,
            "schema_version": value.schema_version,
            "search_attempt_id": str(value.search_attempt_id),
            "start_permit_hash": value.start_permit_hash,
            "status": value.status,
        }
    else:
        document = dict(value)
    document.pop("claim_hash", None)
    document.setdefault(
        "schema_version",
        "showra.growth.network-dispatch-execution-claim.v3",
    )
    document.setdefault("status", "CLAIMED")
    return canonical_sha256(document)


@dataclass(frozen=True, slots=True)
class NetworkDispatchExecutionAdmissionV3:
    status: NetworkDispatchExecutionAdmissionStatus
    operation_kind: NetworkDispatchOperationKindV3
    execution_claim: NetworkDispatchExecutionClaimV3
    execution_request: NetworkDispatchExecutionRequestV3 | None = field(
        default=None,
        repr=False,
    )
    recovered_result_ref: EncryptedNetworkDispatchTransferRefV3 | None = None

    def __post_init__(self) -> None:
        authorized = self.status is NetworkDispatchExecutionAdmissionStatus.AUTHORIZED
        if authorized != (self.execution_request is not None):
            raise ValueError("authorized V3 admission requires one execution request")
        if authorized == (self.recovered_result_ref is not None):
            raise ValueError("V3 admission must choose payload or recovered result")
        if self.operation_kind is not self.execution_claim.operation_kind:
            raise ValueError("V3 admission crossed its execution claim operation")
        if self.execution_request is not None and not _active_request_matches_operation_v3(
            self.operation_kind,
            self.execution_request,
        ):
            raise ValueError("V3 admission request has the wrong operation contract")
        if (
            self.recovered_result_ref is not None
            and self.recovered_result_ref.operation_kind is not self.operation_kind
        ):
            raise ValueError("V3 recovered result has the wrong operation")


class NetworkDispatchOutcomeV3(_StrictTransferDTO):
    schema_version: Literal["showra.growth.network-dispatch-outcome.v3"] = (
        "showra.growth.network-dispatch-outcome.v3"
    )
    operation_kind: NetworkDispatchOperationKindV3
    status: NetworkDispatchSearchOutcomeStatus
    result_ref: EncryptedNetworkDispatchTransferRefV3

    @model_validator(mode="after")
    def result_route_is_explicit(self) -> NetworkDispatchOutcomeV3:
        if self.operation_kind is not self.result_ref.operation_kind:
            raise ValueError("V3 outcome crossed its explicit operation route")
        return self


class NetworkDispatchWorkflowPolicyV3(_StrictTransferDTO):
    """Workflow-owned retry setting; no Network Worker is enabled by this DTO."""

    schema_version: Literal["showra.growth.network-dispatch-workflow-policy.v3"] = (
        "showra.growth.network-dispatch-workflow-policy.v3"
    )
    maximum_attempts: StrictInt = Field(default=1, ge=1, le=1)
    production_network_hard_blocked: Literal[True] = True


class NetworkDispatchProviderV3(Protocol):
    """Read-only union Provider shape; this slice supplies no production registration."""

    def search(
        self,
        *,
        request: LiveSearchExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveSearchResultPageV1: ...

    def discover_accounts_v2(
        self,
        *,
        request: LiveAccountDiscoveryExecutionRequestV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryResultPageV2: ...


def account_discovery_source_policy_set_hash_v3(
    capabilities: LiveAccountDiscoveryCapabilitiesV2,
) -> str:
    return canonical_sha256(
        {
            "account_discovery_contract_version": capabilities.contract_version,
            "source_policies": [
                policy.model_dump(mode="json") for policy in capabilities.source_policies
            ],
            "schema_version": "showra.growth.account-discovery-source-policy-set.v3",
        }
    )


@dataclass(frozen=True, slots=True)
class NetworkDispatchProviderRuntimeV3:
    """V3 union runtime; only the pinned no-socket implementation is admitted here."""

    binding_manifest: NetworkDispatchSearchProviderBindingManifestV2
    provider: NetworkDispatchProviderV3 = field(repr=False)
    account_discovery_capabilities_v2: LiveAccountDiscoveryCapabilitiesV2 | None = field(
        default=None,
        repr=False,
    )
    production_network_enabled: Literal[False] = False

    def __post_init__(self) -> None:
        if type(self.provider) is not DeterministicNoSocketSearchProviderV1:
            raise ValueError("V3 production Provider registration remains hard-blocked")
        v2_runtime = NetworkDispatchSearchProviderRuntimeV2(
            binding_manifest=self.binding_manifest,
            provider=self.provider,
        )
        if not _network_dispatch_search_provider_runtime_integrity_v2(v2_runtime):
            raise ValueError("V3 no-socket Provider runtime is not pinned")
        capabilities = self.account_discovery_capabilities_v2
        if capabilities is not None:
            try:
                capabilities = LiveAccountDiscoveryCapabilitiesV2.model_validate_json(
                    capabilities.model_dump_json()
                )
            except (AttributeError, TypeError, ValueError) as error:
                raise ValueError("V3 account discovery capabilities are invalid") from error
            descriptor = capabilities.descriptor
            manifest = self.binding_manifest
            if (
                descriptor.provider_id != manifest.provider_id
                or descriptor.provider_version != manifest.provider_version
                or capabilities.response_receipt_key_id != manifest.response_receipt_key_id
                or capabilities.response_receipt_key_version
                != manifest.response_receipt_key_version
                or len(capabilities.source_policies) != 1
                or capabilities.source_policies[0].source_id != manifest.source_id
            ):
                raise ValueError("V3 account discovery capability crossed Provider binding")
            object.__setattr__(self, "account_discovery_capabilities_v2", capabilities)


def _network_dispatch_account_discovery_runtime_integrity_v3(
    runtime: NetworkDispatchProviderRuntimeV3,
) -> bool:
    provider = runtime.provider
    capabilities = runtime.account_discovery_capabilities_v2
    current_callable = type(provider).__dict__.get("discover_accounts_v2")
    if (
        type(runtime) is not NetworkDispatchProviderRuntimeV3
        or type(provider) is not DeterministicNoSocketSearchProviderV1
        or not isinstance(capabilities, LiveAccountDiscoveryCapabilitiesV2)
        or "discover_accounts_v2" in vars(provider)
        or current_callable is not _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V3
    ):
        return False
    try:
        return hmac.compare_digest(
            _provider_callable_artifact_hash_v2(current_callable),
            _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_HASH_V3,
        )
    except (TypeError, ValueError):
        return False


def _network_dispatch_account_discovery_runtime_pin_v3(
    runtime: NetworkDispatchProviderRuntimeV3,
) -> tuple[int, int, str | None, int, str]:
    capabilities_hash: str | None
    try:
        capabilities_hash = (
            canonical_sha256(runtime.account_discovery_capabilities_v2)
            if runtime.account_discovery_capabilities_v2 is not None
            else None
        )
    except (AttributeError, TypeError, ValueError):
        capabilities_hash = "invalid"
    current_callable = type(runtime.provider).__dict__.get("discover_accounts_v2")
    try:
        callable_hash = _provider_callable_artifact_hash_v2(current_callable)
    except (TypeError, ValueError):
        callable_hash = "invalid"
    return (
        id(runtime),
        id(runtime.provider),
        capabilities_hash,
        id(current_callable),
        callable_hash,
    )


@dataclass(frozen=True, slots=True)
class NetworkDispatchProviderRegistryV3:
    """Explicit V3 routes over the already pinned no-socket V2 registry only."""

    registrations: tuple[NetworkDispatchProviderRuntimeV3, ...] = field(repr=False)
    no_socket_registry: NetworkDispatchSearchProviderRegistryV2 = field(repr=False)
    production_provider_registration_enabled: Literal[False] = False
    _account_discovery_pins: tuple[tuple[int, int, str | None, int, str], ...] = field(
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if (
            type(self.registrations) is not tuple
            or not self.registrations
            or type(self.no_socket_registry) is not NetworkDispatchSearchProviderRegistryV2
            or len(self.registrations) != len(self.no_socket_registry.registrations)
        ):
            raise TypeError("V3 registry requires the pinned no-socket registry")
        for v3_runtime, v2_runtime in zip(
            self.registrations,
            self.no_socket_registry.registrations,
            strict=True,
        ):
            if (
                type(v3_runtime) is not NetworkDispatchProviderRuntimeV3
                or v3_runtime.binding_manifest != v2_runtime.binding_manifest
                or v3_runtime.provider is not v2_runtime.provider
            ):
                raise ValueError("V3 runtime crossed its pinned no-socket registry")
        object.__setattr__(
            self,
            "_account_discovery_pins",
            tuple(
                _network_dispatch_account_discovery_runtime_pin_v3(runtime)
                for runtime in self.registrations
            ),
        )

    def _resolve_account_discovery_v2(
        self,
        *,
        lineage: SearchExecutionLineageV3,
    ) -> NetworkDispatchProviderRuntimeV3:
        if lineage.operation_kind is not NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY:
            raise EncryptedTransferError("TRANSFER_V3_WRONG_OPERATION_ROUTE")
        current_pins = tuple(
            _network_dispatch_account_discovery_runtime_pin_v3(runtime)
            for runtime in self.registrations
        )
        if current_pins != self._account_discovery_pins:
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_EXECUTABLE_MISMATCH")
        runtime = next(
            (
                candidate
                for candidate in self.registrations
                if network_dispatch_search_provider_binding_fingerprint_v2(
                    candidate.binding_manifest
                )
                == lineage.provider_binding_fingerprint
            ),
            None,
        )
        if runtime is None or not _network_dispatch_account_discovery_runtime_integrity_v3(runtime):
            raise EncryptedTransferError("TRANSFER_V3_ACCOUNT_DISCOVERY_PROVIDER_UNSUPPORTED")
        manifest = runtime.binding_manifest
        capabilities = runtime.account_discovery_capabilities_v2
        assert capabilities is not None
        source_policy = capabilities.source_policies[0]
        if (
            lineage.provider_binding_ref != str(manifest.binding_id)
            or lineage.provider_id != manifest.provider_id
            or lineage.provider_version != manifest.provider_version
            or lineage.provider_registry_hash != manifest.registry_snapshot_hash
            or lineage.network_policy_hash != manifest.network_policy_hash
            or lineage.provider_capabilities_hash != canonical_sha256(capabilities)
            or lineage.source_policy_hash != canonical_sha256(source_policy)
            or lineage.source_policy_set_hash
            != account_discovery_source_policy_set_hash_v3(capabilities)
            or source_policy.source_id != manifest.source_id
        ):
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_DESCRIPTOR_MISMATCH")
        return runtime

    def assert_runtime(self, *, lineage: SearchExecutionLineageV3) -> None:
        if lineage.operation_kind is NetworkDispatchOperationKindV3.SEARCH:
            self.no_socket_registry.assert_runtime(lineage=_lineage_v2_projection_from_v3(lineage))
            return
        self._resolve_account_discovery_v2(lineage=lineage)

    def invoke_search(
        self,
        *,
        lineage: SearchExecutionLineageV3,
        request: LiveSearchExecutionRequestV1,
        captured_at: datetime,
    ) -> LiveSearchResultPageV1:
        if lineage.operation_kind is not NetworkDispatchOperationKindV3.SEARCH:
            raise EncryptedTransferError("TRANSFER_V3_WRONG_OPERATION_ROUTE")
        return self.no_socket_registry.invoke_search(
            lineage=_lineage_v2_projection_from_v3(lineage),
            request=request,
            captured_at=captured_at,
        )

    def invoke_account_discovery_v2(
        self,
        *,
        lineage: SearchExecutionLineageV3,
        request: LiveAccountDiscoveryExecutionRequestV2,
        captured_at: datetime,
    ) -> LiveAccountDiscoveryResultPageV2:
        if lineage.operation_kind is not NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY:
            raise EncryptedTransferError("TRANSFER_V3_WRONG_OPERATION_ROUTE")
        runtime = self._resolve_account_discovery_v2(lineage=lineage)
        provider = runtime.provider
        page = _PINNED_NO_SOCKET_ACCOUNT_DISCOVERY_CALLABLE_V3(
            provider,
            request=request,
            captured_at=captured_at,
        )
        verified_runtime = self._resolve_account_discovery_v2(lineage=lineage)
        if verified_runtime is not runtime or verified_runtime.provider is not provider:
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_INSTANCE_MISMATCH")
        return page


@dataclass(frozen=True, slots=True)
class NetworkDispatchProviderReceiptVerifierKeyringV3:
    no_socket_keyring: NetworkDispatchSearchReceiptVerifierKeyringV2 = field(repr=False)
    account_discovery_capabilities_v2: tuple[LiveAccountDiscoveryCapabilitiesV2, ...] = field(
        default=(),
        repr=False,
    )
    _account_discovery_capability_pins: tuple[tuple[str, str], ...] = field(
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if type(self.no_socket_keyring) is not NetworkDispatchSearchReceiptVerifierKeyringV2:
            raise TypeError("V3 receipt verifier requires the pinned no-socket keyring")
        validated: list[LiveAccountDiscoveryCapabilitiesV2] = []
        for capabilities in self.account_discovery_capabilities_v2:
            try:
                item = LiveAccountDiscoveryCapabilitiesV2.model_validate_json(
                    capabilities.model_dump_json()
                )
            except (AttributeError, TypeError, ValueError) as error:
                raise ValueError("V3 receipt verifier has invalid V2 capabilities") from error
            if not any(
                key.provider_descriptor.provider_id == item.descriptor.provider_id
                and key.provider_descriptor.provider_version == item.descriptor.provider_version
                and key.provider_descriptor.response_receipt_key_id == item.response_receipt_key_id
                and key.provider_descriptor.response_receipt_key_version
                == item.response_receipt_key_version
                for key in self.no_socket_keyring.keys
            ):
                raise ValueError("V3 V2 capability has no pinned receipt key")
            validated.append(item)
        provider_ids = tuple(item.descriptor.provider_id for item in validated)
        if len(provider_ids) != len(set(provider_ids)):
            raise ValueError("V3 V2 receipt capabilities must be unique by Provider")
        object.__setattr__(self, "account_discovery_capabilities_v2", tuple(validated))
        object.__setattr__(
            self,
            "_account_discovery_capability_pins",
            tuple((item.descriptor.provider_id, canonical_sha256(item)) for item in validated),
        )

    def _verify_account_discovery_v2(
        self,
        *,
        lineage: SearchExecutionLineageV3,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> None:
        current_pins = tuple(
            (item.descriptor.provider_id, canonical_sha256(item))
            for item in self.account_discovery_capabilities_v2
        )
        if current_pins != self._account_discovery_capability_pins:
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_CAPABILITY_MISMATCH")
        keyring = self.no_socket_keyring
        if (
            keyring._key_instance_ids != tuple(id(item) for item in keyring.keys)
            or any(not item._integrity() for item in keyring.keys)
            or not hmac.compare_digest(
                keyring.descriptor_set_hash,
                network_dispatch_search_provider_descriptor_set_hash_v2(
                    tuple(
                        (item.binding_manifest, item.provider_descriptor) for item in keyring.keys
                    )
                ),
            )
        ):
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_RECEIPT_KEYRING_MISMATCH")
        capabilities = next(
            (
                item
                for item in self.account_discovery_capabilities_v2
                if item.descriptor.provider_id == lineage.provider_id
            ),
            None,
        )
        key = next(
            (
                item
                for item in self.no_socket_keyring.keys
                if network_dispatch_search_provider_binding_fingerprint_v2(item.binding_manifest)
                == lineage.provider_binding_fingerprint
            ),
            None,
        )
        if capabilities is None or key is None or not key._integrity():
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_RECEIPT_KEY_MISMATCH")
        source_policy = capabilities.source_policies[0]
        if (
            canonical_sha256(capabilities) != lineage.provider_capabilities_hash
            or canonical_sha256(source_policy) != lineage.source_policy_hash
            or account_discovery_source_policy_set_hash_v3(capabilities)
            != lineage.source_policy_set_hash
            or key.binding_manifest.registry_snapshot_hash != lineage.provider_registry_hash
            or keyring.registry_snapshot.content_hash != lineage.provider_registry_hash
            or source_policy.source_id != key.binding_manifest.source_id
            or capabilities.descriptor.provider_version != key.provider_descriptor.provider_version
            or page.provider_id != capabilities.descriptor.provider_id
            or page.provider_capabilities_hash != canonical_sha256(capabilities)
            or page.response_receipt_key_id != capabilities.response_receipt_key_id
            or page.response_receipt_key_version != capabilities.response_receipt_key_version
        ):
            raise EncryptedTransferError("TRANSFER_V3_PROVIDER_DESCRIPTOR_MISMATCH")
        unsigned = page.model_dump(
            mode="json",
            exclude={"provider_receipt_payload_hash", "provider_receipt_hmac"},
        )
        expected_payload_hash = canonical_sha256(unsigned)
        expected_hmac = (
            "hmac-sha256:"
            + hmac.new(
                key.response_receipt_hmac_key,
                _PROVIDER_ACCOUNT_DISCOVERY_RECEIPT_DOMAIN_V2 + _canonical_bytes(unsigned),
                hashlib.sha256,
            ).hexdigest()
        )
        if not (
            hmac.compare_digest(page.provider_receipt_payload_hash, expected_payload_hash)
            and hmac.compare_digest(page.provider_receipt_hmac, expected_hmac)
        ):
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID")

    def verify(
        self,
        *,
        operation_kind: NetworkDispatchOperationKindV3,
        lineage: SearchExecutionLineageV3,
        page: NetworkDispatchResultPageV3,
    ) -> None:
        if operation_kind is not lineage.operation_kind or not _result_matches_operation_v3(
            operation_kind,
            page,
        ):
            raise EncryptedTransferError("TRANSFER_V3_RESULT_OPERATION_MISMATCH")
        if type(page) is LiveAccountDiscoveryResultPageV2:
            self._verify_account_discovery_v2(lineage=lineage, page=page)
            return
        self.no_socket_keyring.verify(
            lineage=_lineage_v2_projection_from_v3(lineage),
            page=page,
        )


def _ref_v3_from_blob(
    blob: bytes,
    *,
    lineage: SearchExecutionLineageV3,
) -> EncryptedNetworkDispatchTransferRefV3:
    try:
        envelope = _EncryptedObjectEnvelopeV1.model_validate_json(blob)
    except (TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_ENVELOPE_INVALID") from error
    return EncryptedNetworkDispatchTransferRefV3(
        operation_kind=lineage.operation_kind,
        direction=envelope.direction,
        object_ref=envelope.object_ref,
        object_hash=_sha256_bytes(blob),
        plaintext_hash=envelope.plaintext_hash,
        lineage=lineage,
        lineage_hash=envelope.lineage_hash,
        sender_signing_key=envelope.sender_signing_key,
        recipient_encryption_key=envelope.recipient_encryption_key,
        created_at=envelope.created_at,
        expires_at=envelope.expires_at,
        byte_size=len(blob),
        object_epoch=envelope.object_epoch,
    )


def verify_network_dispatch_binding_for_request_v3(
    *,
    request_ref: EncryptedNetworkDispatchTransferRefV3,
    binding: NetworkDispatchEnvelopeBindingRefV3,
    verifier_keyring: NetworkDispatchBindingVerifierKeyringV3,
    now: datetime,
) -> NetworkDispatchEnvelopeBindingRefV3:
    validated_now = _validate_now(now)
    try:
        validated_ref = EncryptedNetworkDispatchTransferRefV3.model_validate_json(
            request_ref.model_dump_json()
        )
    except (AttributeError, TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_V3_REQUEST_REF_INVALID") from error
    validated_binding = verifier_keyring.verify(binding)
    lineage = validated_ref.lineage
    if (
        validated_ref.direction is not TransferDirection.EXECUTION_REQUEST
        or validated_ref.operation_kind is not lineage.operation_kind
        or validated_binding.operation_kind is not lineage.operation_kind
        or not validated_binding.issued_at <= validated_now < validated_binding.expires_at
        or validated_binding.authorization_ref != lineage.dispatch_authorization_ref
        or validated_binding.authorization_hash != lineage.dispatch_authorization_hash
        or validated_binding.jti != lineage.dispatch_authorization_jti
        or validated_binding.signing_epoch != lineage.dispatch_authorization_signing_epoch
        or validated_binding.network_worker_identity != lineage.network_workload_identity
        or validated_binding.request_object_ref != validated_ref.object_ref
        or validated_binding.request_object_hash != validated_ref.object_hash
        or validated_binding.request_plaintext_hash != validated_ref.plaintext_hash
        or validated_binding.request_lineage_hash != validated_ref.lineage_hash
    ):
        raise EncryptedTransferError("TRANSFER_V3_DISPATCH_BINDING_MISMATCH")
    return validated_binding


def verify_started_network_dispatch_for_request_v3(
    *,
    request_ref: EncryptedNetworkDispatchTransferRefV3,
    started_binding: StartedNetworkDispatchBindingEvidenceV3,
    verifier_keyring: NetworkDispatchBindingVerifierKeyringV3,
    now: datetime,
) -> StartedNetworkDispatchBindingEvidenceV3:
    validated_now = _validate_now(now)
    validated_start = verifier_keyring.verify_start_permit(started_binding)
    verify_network_dispatch_binding_for_request_v3(
        request_ref=request_ref,
        binding=validated_start.binding,
        verifier_keyring=verifier_keyring,
        now=validated_now,
    )
    lineage = request_ref.lineage
    if (
        validated_start.operation_kind is not lineage.operation_kind
        or validated_start.started_at > validated_now
        or str(validated_start.organization_id) != lineage.organization_id
        or str(validated_start.search_attempt_id) != lineage.search_attempt_ref
        or validated_start.operation_key != lineage.operation_key
        or validated_start.started_by_workload != lineage.network_workload_identity
    ):
        raise EncryptedTransferError("TRANSFER_V3_DISPATCH_START_EVIDENCE_INVALID")
    return validated_start


def _network_dispatch_result_claim_hash_v3(
    *,
    request_ref: EncryptedNetworkDispatchTransferRefV3,
    binding: NetworkDispatchEnvelopeBindingRefV3,
) -> str:
    return canonical_sha256(
        {
            "binding_hash": binding.binding_hash,
            "direction": TransferDirection.SEARCH_RESULT.value,
            "operation_kind": request_ref.operation_kind.value,
            "request_object_hash": request_ref.object_hash,
            "request_object_ref": request_ref.object_ref,
            "request_plaintext_hash": request_ref.plaintext_hash,
            "schema_version": "showra.growth.network-dispatch-result-claim.v3",
        }
    )


def _network_dispatch_execution_claim_v3(
    *,
    request_ref: EncryptedNetworkDispatchTransferRefV3,
    started_binding: StartedNetworkDispatchBindingEvidenceV3,
    claimed_at: datetime,
) -> NetworkDispatchExecutionClaimV3:
    binding = started_binding.binding
    values: dict[str, object] = {
        "operation_kind": started_binding.operation_kind,
        "start_permit_hash": started_binding.start_permit_hash,
        "binding_hash": binding.binding_hash,
        "authorization_hash": binding.authorization_hash,
        "organization_id": started_binding.organization_id,
        "search_attempt_id": started_binding.search_attempt_id,
        "operation_key": started_binding.operation_key,
        "network_worker_identity": started_binding.started_by_workload,
        "request_object_ref": request_ref.object_ref,
        "request_object_hash": request_ref.object_hash,
        "request_plaintext_hash": request_ref.plaintext_hash,
        "request_lineage_hash": request_ref.lineage_hash,
        "claimed_at": claimed_at,
        "expires_at": started_binding.expires_at,
    }
    hash_document = {
        key: value.value
        if isinstance(value, StrEnum)
        else str(value)
        if isinstance(value, UUID)
        else value.isoformat()
        if isinstance(value, datetime)
        else value
        for key, value in values.items()
    }
    hash_document.update(
        {
            "schema_version": "showra.growth.network-dispatch-execution-claim.v3",
            "status": "CLAIMED",
        }
    )
    return NetworkDispatchExecutionClaimV3(
        **values,
        claim_hash=network_dispatch_execution_claim_hash_v3(hash_document),
    )


def _network_dispatch_execution_claim_core_matches_v3(
    *,
    actual: NetworkDispatchExecutionClaimV3,
    expected: NetworkDispatchExecutionClaimV3,
) -> bool:
    return actual.model_dump(mode="json", exclude={"claimed_at", "claim_hash"}) == (
        expected.model_dump(mode="json", exclude={"claimed_at", "claim_hash"})
    )


def _claim_network_execution_once_v3(
    *,
    store: ImmutableEncryptedTransferStoreV1,
    claim: NetworkDispatchExecutionClaimV3,
) -> tuple[bool, NetworkDispatchExecutionClaimV3]:
    lock_hash = canonical_sha256(
        {
            "binding_hash": claim.binding_hash,
            "operation_kind": claim.operation_kind.value,
            "schema_version": "showra.growth.network-execution-claim-lock.v3",
        }
    )
    with store.exclusive_claim_lock(claim_hash=lock_hash):
        filename = store._claim_filename(claim.binding_hash)
        payload = _canonical_bytes(claim)
        claims_fd = store._open_directory("network_execution_claims")
        try:
            created = store._write_once_at(claims_fd, filename, payload)
            if created:
                return True, claim
            existing_payload = store._read_at(claims_fd, filename, max_bytes=64_000)
        finally:
            os.close(claims_fd)
        if existing_payload is None:
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_CLAIM_MISSING")
        try:
            existing = NetworkDispatchExecutionClaimV3.model_validate_json(existing_payload)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_CLAIM_CORRUPT") from error
        return False, existing


def _read_network_execution_claim_v3(
    *,
    store: ImmutableEncryptedTransferStoreV1,
    binding_hash: str,
) -> NetworkDispatchExecutionClaimV3 | None:
    filename = store._claim_filename(binding_hash)
    claims_fd = store._open_directory("network_execution_claims")
    try:
        payload = store._read_at(claims_fd, filename, max_bytes=64_000)
    finally:
        os.close(claims_fd)
    if payload is None:
        return None
    try:
        return NetworkDispatchExecutionClaimV3.model_validate_json(payload)
    except (TypeError, ValueError) as error:
        raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_CLAIM_CORRUPT") from error


def _seal_network_dispatch_execution_request_v3(
    *,
    authority_registry: NetworkDispatchBrokerAuthorityRegistryV3,
    authorization: NetworkDispatchAuthorizationV3,
    lineage: SearchExecutionLineageV3,
    execution_request: NetworkDispatchExecutionRequestV3,
    object_ref: str,
    keys: LedgerTransferKeyringV1,
    created_at: datetime,
    seal: bool,
) -> tuple[bytes | None, str | None, str | None]:
    try:
        payload = FrozenNetworkDispatchExecutionPayloadV3(
            operation_kind=authorization.operation_kind,
            lineage=lineage,
            dispatch_authorization=authorization,
            dispatch_capability_token=authority_registry._derive_capability(authorization),
            execution_request=execution_request,
        )
        plaintext = _frozen_network_dispatch_execution_payload_plaintext_v3(payload)
        plaintext_hash = _sha256_bytes(plaintext)
        blob = None
        if seal:
            blob = _seal_payload(
                direction=TransferDirection.EXECUTION_REQUEST,
                object_ref=object_ref,
                lineage_hash=canonical_sha256(lineage),
                plaintext=plaintext,
                sender_key_ref=keys.request_signing_key_ref,
                signing_private_key=keys.request_signing_private_key,
                recipient_key_ref=keys.network_request_encryption_key_ref,
                recipient_public_key=keys.network_request_encryption_public_key,
                created_at=created_at,
                expires_at=lineage.expires_at,
                object_epoch=1,
            )
        plaintext = b""
        return blob, plaintext_hash, None
    except EncryptedTransferError as error:
        return None, None, error.code
    except Exception:
        return None, None, "TRANSFER_V3_EXECUTION_PAYLOAD_INVALID"


def _open_authorized_execution_request_v3(
    *,
    request_ref: EncryptedNetworkDispatchTransferRefV3,
    binding: NetworkDispatchEnvelopeBindingRefV3,
    blob: bytes,
    keys: NetworkTransferKeyringV1,
    now: datetime,
) -> NetworkDispatchExecutionRequestV3:
    plaintext = _open_payload(
        transfer_ref=request_ref,
        blob=blob,
        expected_direction=TransferDirection.EXECUTION_REQUEST,
        trusted_signing_key_ref=keys.ledger_request_signing_key_ref,
        trusted_signing_public_key=keys.ledger_request_signing_public_key,
        recipient_key_ref=keys.request_decryption_key_ref,
        recipient_private_key=keys.request_decryption_private_key,
        now=now,
        current_execution_revocation_epoch=keys.current_execution_revocation_epoch,
    )
    payload = _parse_frozen_network_dispatch_execution_payload_v3(plaintext)
    plaintext = b""
    capability_hash = dispatch_capability_token_sha256_v2(payload.dispatch_capability_token)
    if (
        payload.operation_kind is not request_ref.operation_kind
        or payload.operation_kind is not binding.operation_kind
        or payload.lineage != request_ref.lineage
        or binding.request_lineage_hash != request_ref.lineage_hash
        or not hmac.compare_digest(capability_hash, binding.capability_token_sha256)
    ):
        raise EncryptedTransferError("TRANSFER_V3_EXECUTION_AUTHORITY_MISMATCH")
    return payload.execution_request


class LedgerAuthorizedEncryptedNetworkTransferV3:
    """V3 broker/ledger boundary for explicit SEARCH or ACCOUNT_DISCOVERY routes."""

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: LedgerTransferKeyringV1,
        authority_registry: NetworkDispatchBrokerAuthorityRegistryV3,
        verifier_keyring: NetworkDispatchBindingVerifierKeyringV3,
        provider_receipt_keyring: NetworkDispatchProviderReceiptVerifierKeyringV3,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if type(authority_registry) is not NetworkDispatchBrokerAuthorityRegistryV3:
            raise TypeError("V3 dispatch broker authority registry is required")
        if type(verifier_keyring) is not NetworkDispatchBindingVerifierKeyringV3:
            raise TypeError("V3 dispatch verifier keyring is required")
        if type(provider_receipt_keyring) is not NetworkDispatchProviderReceiptVerifierKeyringV3:
            raise TypeError("V3 Provider receipt keyring is required")
        self._store = store
        self._keys = keys
        self._authority_registry = authority_registry
        self._verifier_keyring = verifier_keyring
        self._provider_receipt_keyring = provider_receipt_keyring
        self._clock = clock or _utc_now

    def stage_execution_request(
        self,
        *,
        authorization: NetworkDispatchAuthorizationV3,
        execution_request: NetworkDispatchExecutionRequestV3,
        binding_id: UUID,
    ) -> StagedNetworkDispatchRequestV3:
        now = _validate_now(self._clock())
        try:
            authorization = NetworkDispatchAuthorizationV3.model_validate_json(
                authorization.model_dump_json()
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_V3_DISPATCH_AUTHORIZATION_INVALID") from error
        lineage = search_execution_lineage_v3_from_authorization(authorization)
        if not _active_request_matches_operation_v3(
            authorization.operation_kind,
            execution_request,
        ):
            raise EncryptedTransferError("TRANSFER_V3_REQUEST_OPERATION_MISMATCH")
        if canonical_sha256(execution_request) != authorization.execution_request_hash:
            raise EncryptedTransferError("TRANSFER_V3_EXECUTION_AUTHORITY_MISMATCH")
        if lineage.revocation_epoch != self._keys.current_execution_revocation_epoch:
            raise EncryptedTransferError("TRANSFER_EXECUTION_EPOCH_REVOKED")
        if now < lineage.issued_at or now >= lineage.expires_at:
            raise EncryptedTransferError("TRANSFER_EXECUTION_WINDOW_CLOSED")
        lineage_hash = canonical_sha256(lineage)
        claim_hash = canonical_sha256(
            {
                "authorization_hash": authorization.authorization_hash,
                "authorization_ref": authorization.authorization_ref,
                "direction": TransferDirection.EXECUTION_REQUEST.value,
                "dispatch_nonce": lineage.dispatch_nonce,
                "lineage_hash": lineage_hash,
                "operation_key": lineage.operation_key,
                "operation_kind": lineage.operation_kind.value,
                "schema_version": "showra.growth.network-dispatch-request-claim.v3",
            }
        )
        with self._store.claimed_object(claim_hash=claim_hash) as object_ref:
            state = self._store.state(object_ref)
            if state is TransferObjectState.TOMBSTONED:
                raise EncryptedTransferError("TRANSFER_REQUEST_ALREADY_CONSUMED")
            candidate_blob, plaintext_hash, error_code = (
                _seal_network_dispatch_execution_request_v3(
                    authority_registry=self._authority_registry,
                    authorization=authorization,
                    lineage=lineage,
                    execution_request=execution_request,
                    object_ref=object_ref,
                    keys=self._keys,
                    created_at=now,
                    seal=state not in {TransferObjectState.STAGED, TransferObjectState.COMMITTED},
                )
            )
            if error_code is not None or plaintext_hash is None:
                _raise_safe_transfer_error(error_code or "TRANSFER_V3_EXECUTION_PAYLOAD_INVALID")
            if state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                blob = _read_existing_transfer_blob(
                    store=self._store,
                    object_ref=object_ref,
                    state=state,
                )
            else:
                if candidate_blob is None:
                    raise EncryptedTransferError("TRANSFER_V3_EXECUTION_PAYLOAD_INVALID")
                blob = candidate_blob
                self._store.stage_once(object_ref=object_ref, blob=blob)
            request_ref = _ref_v3_from_blob(blob, lineage=lineage)
            envelope = _verify_envelope_metadata_and_signature(
                transfer_ref=request_ref,
                blob=blob,
                expected_direction=TransferDirection.EXECUTION_REQUEST,
                trusted_signing_key_ref=self._keys.request_signing_key_ref,
                trusted_signing_public_key=self._keys.request_signing_private_key.public_key(),
                recipient_key_ref=self._keys.network_request_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
            )
            if not hmac.compare_digest(envelope.plaintext_hash, plaintext_hash):
                raise EncryptedTransferError("TRANSFER_REQUEST_IDEMPOTENCY_CONFLICT")
            binding = self._authority_registry.build_binding(
                authorization=authorization,
                request_ref=request_ref,
                binding_id=binding_id,
            )
            return StagedNetworkDispatchRequestV3(
                operation_kind=authorization.operation_kind,
                request_ref=request_ref,
                binding=binding,
            )

    def open_result(
        self,
        *,
        staged_request: StagedNetworkDispatchRequestV3,
        started_binding: StartedNetworkDispatchBindingEvidenceV3,
        result_ref: EncryptedNetworkDispatchTransferRefV3,
    ) -> FrozenNetworkDispatchResultPayloadV3:
        now = _validate_now(self._clock())
        verified_start = verify_started_network_dispatch_for_request_v3(
            request_ref=staged_request.request_ref,
            started_binding=started_binding,
            verifier_keyring=self._verifier_keyring,
            now=now,
        )
        if (
            staged_request.operation_kind is not result_ref.operation_kind
            or verified_start.operation_kind is not result_ref.operation_kind
            or result_ref.direction is not TransferDirection.SEARCH_RESULT
            or result_ref.lineage != staged_request.request_ref.lineage
        ):
            raise EncryptedTransferError("TRANSFER_V3_RESULT_OPERATION_MISMATCH")
        blob = self._store.read_verified(result_ref)
        plaintext = _open_payload(
            transfer_ref=result_ref,
            blob=blob,
            expected_direction=TransferDirection.SEARCH_RESULT,
            trusted_signing_key_ref=self._keys.network_result_signing_key_ref,
            trusted_signing_public_key=self._keys.network_result_signing_public_key,
            recipient_key_ref=self._keys.result_decryption_key_ref,
            recipient_private_key=self._keys.result_decryption_private_key,
            now=now,
            current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
        )
        payload = _parse_frozen_network_dispatch_result_payload_v3(plaintext)
        plaintext = b""
        if (
            payload.operation_kind is not staged_request.operation_kind
            or payload.lineage != staged_request.request_ref.lineage
            or payload.dispatch_binding != verified_start
        ):
            raise EncryptedTransferError("TRANSFER_V3_RESULT_LINEAGE_MISMATCH")
        self._provider_receipt_keyring.verify(
            operation_kind=payload.operation_kind,
            lineage=payload.lineage,
            page=payload.result_page,
        )
        return payload

    def commit_result(
        self,
        *,
        operation_kind: NetworkDispatchOperationKindV3,
        result_ref: EncryptedNetworkDispatchTransferRefV3,
    ) -> None:
        """Commit only through the explicit enum carried by the result contract."""

        if (
            type(operation_kind) is not NetworkDispatchOperationKindV3
            or operation_kind is not result_ref.operation_kind
            or result_ref.direction is not TransferDirection.SEARCH_RESULT
        ):
            raise EncryptedTransferError("TRANSFER_V3_RESULT_OPERATION_MISMATCH")
        self._store.commit_once(result_ref)


class AuthorizedEncryptedNetworkV3:
    """No-socket V3 dispatcher with an enum route and one durable execution claim."""

    customer_side_effects = False
    database_access = False
    production_network_hard_blocked = True

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: NetworkTransferKeyringV1,
        verifier_keyring: NetworkDispatchBindingVerifierKeyringV3,
        provider_registry: NetworkDispatchProviderRegistryV3,
        organization_id: UUID,
        workload_identity: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if type(organization_id) is not UUID:
            raise TypeError("V3 network dispatch organization id must be a UUID")
        _NetworkDispatchSigningKeyMetadataV2(
            key_id=workload_identity,
            key_version="workload-v1",
            signing_epoch=1,
        )
        if type(verifier_keyring) is not NetworkDispatchBindingVerifierKeyringV3:
            raise TypeError("V3 dispatch verifier keyring is required")
        if type(provider_registry) is not NetworkDispatchProviderRegistryV3:
            raise TypeError("V3 no-socket Provider registry is required")
        self._store = store
        self._keys = keys
        self._verifier_keyring = verifier_keyring
        self._provider_registry = provider_registry
        self._organization_id = organization_id
        self._workload_identity = workload_identity
        self._clock = clock or _utc_now

    def _verify_before_io(
        self,
        *,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        started_binding: StartedNetworkDispatchBindingEvidenceV3,
        now: datetime,
    ) -> tuple[
        EncryptedNetworkDispatchTransferRefV3,
        StartedNetworkDispatchBindingEvidenceV3,
    ]:
        verified_start = verify_started_network_dispatch_for_request_v3(
            request_ref=request_ref,
            started_binding=started_binding,
            verifier_keyring=self._verifier_keyring,
            now=now,
        )
        validated_ref = EncryptedNetworkDispatchTransferRefV3.model_validate_json(
            request_ref.model_dump_json()
        )
        if (
            validated_ref.operation_kind is not verified_start.operation_kind
            or validated_ref.lineage.organization_id != str(self._organization_id)
            or validated_ref.lineage.network_workload_identity != self._workload_identity
            or verified_start.started_by_workload != self._workload_identity
        ):
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_TENANT_OR_WORKLOAD_MISMATCH")
        return validated_ref, verified_start

    def _recover_staged_result(
        self,
        *,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        binding: NetworkDispatchEnvelopeBindingRefV3,
        now: datetime,
    ) -> EncryptedNetworkDispatchTransferRefV3 | None:
        claim_hash = _network_dispatch_result_claim_hash_v3(
            request_ref=request_ref,
            binding=binding,
        )
        with self._store.exclusive_claim_lock(claim_hash=claim_hash):
            object_ref = self._store.read_claimed_object_ref(claim_hash=claim_hash)
            if object_ref is None:
                return None
            state = self._store.state(object_ref)
            if state not in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                return None
            blob = _read_existing_transfer_blob(
                store=self._store,
                object_ref=object_ref,
                state=state,
            )
            result_ref = _ref_v3_from_blob(blob, lineage=request_ref.lineage)
            if result_ref.operation_kind is not request_ref.operation_kind:
                raise EncryptedTransferError("TRANSFER_V3_RESULT_OPERATION_MISMATCH")
            _verify_envelope_metadata_and_signature(
                transfer_ref=result_ref,
                blob=blob,
                expected_direction=TransferDirection.SEARCH_RESULT,
                trusted_signing_key_ref=self._keys.result_signing_key_ref,
                trusted_signing_public_key=self._keys.result_signing_private_key.public_key(),
                recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
            )
            return result_ref

    def _admit_execution(
        self,
        *,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        started_binding: StartedNetworkDispatchBindingEvidenceV3,
    ) -> NetworkDispatchExecutionAdmissionV3:
        now = _validate_now(self._clock())
        validated_ref, verified_start = self._verify_before_io(
            request_ref=request_ref,
            started_binding=started_binding,
            now=now,
        )
        self._provider_registry.assert_runtime(lineage=validated_ref.lineage)
        expected_claim = _network_dispatch_execution_claim_v3(
            request_ref=validated_ref,
            started_binding=verified_start,
            claimed_at=now,
        )
        created, claim = _claim_network_execution_once_v3(
            store=self._store,
            claim=expected_claim,
        )
        if not _network_dispatch_execution_claim_core_matches_v3(
            actual=claim,
            expected=expected_claim,
        ):
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_CLAIM_CONFLICT")
        if not created:
            recovered = self._recover_staged_result(
                request_ref=validated_ref,
                binding=verified_start.binding,
                now=now,
            )
            if recovered is None:
                raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_AMBIGUOUS")
            return NetworkDispatchExecutionAdmissionV3(
                status=NetworkDispatchExecutionAdmissionStatus.RECOVERED_RESULT,
                operation_kind=validated_ref.operation_kind,
                execution_claim=claim,
                recovered_result_ref=recovered,
            )
        blob = self._store.read_verified(validated_ref)
        request = _open_authorized_execution_request_v3(
            request_ref=validated_ref,
            binding=verified_start.binding,
            blob=blob,
            keys=self._keys,
            now=now,
        )
        if not _active_request_matches_operation_v3(validated_ref.operation_kind, request):
            raise EncryptedTransferError("TRANSFER_V3_REQUEST_OPERATION_MISMATCH")
        return NetworkDispatchExecutionAdmissionV3(
            status=NetworkDispatchExecutionAdmissionStatus.AUTHORIZED,
            operation_kind=validated_ref.operation_kind,
            execution_claim=claim,
            execution_request=request,
        )

    def _stage_result(
        self,
        *,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        started_binding: StartedNetworkDispatchBindingEvidenceV3,
        execution_request: NetworkDispatchExecutionRequestV3,
        result_page: NetworkDispatchResultPageV3,
    ) -> EncryptedNetworkDispatchTransferRefV3:
        now = _validate_now(self._clock())
        validated_ref, verified_start = self._verify_before_io(
            request_ref=request_ref,
            started_binding=started_binding,
            now=now,
        )
        operation_kind = validated_ref.operation_kind
        if not _active_request_matches_operation_v3(
            operation_kind,
            execution_request,
        ) or not (_result_matches_operation_v3(operation_kind, result_page)):
            raise EncryptedTransferError("TRANSFER_V3_RESULT_OPERATION_MISMATCH")
        expected_claim = _network_dispatch_execution_claim_v3(
            request_ref=validated_ref,
            started_binding=verified_start,
            claimed_at=now,
        )
        claim = _read_network_execution_claim_v3(
            store=self._store,
            binding_hash=verified_start.binding.binding_hash,
        )
        if claim is None or not _network_dispatch_execution_claim_core_matches_v3(
            actual=claim,
            expected=expected_claim,
        ):
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_NOT_ADMITTED")
        lineage = validated_ref.lineage
        if (
            execution_request.search_attempt_ref != lineage.search_attempt_ref
            or execution_request.provider_binding_ref != lineage.provider_binding_ref
            or execution_request.request_nonce != lineage.request_nonce
            or execution_request.provider_capabilities_hash != lineage.provider_capabilities_hash
            or execution_request.query_hash != lineage.query_hash
            or canonical_sha256(execution_request) != lineage.execution_request_hash
        ):
            raise EncryptedTransferError("TRANSFER_V3_EXECUTION_AUTHORITY_MISMATCH")
        result_payload = FrozenNetworkDispatchResultPayloadV3(
            operation_kind=operation_kind,
            lineage=lineage,
            execution_request_hash=lineage.execution_request_hash,
            dispatch_binding=verified_start,
            result_page=result_page,
        )
        plaintext = _canonical_bytes(result_payload)
        result_claim_hash = _network_dispatch_result_claim_hash_v3(
            request_ref=validated_ref,
            binding=verified_start.binding,
        )
        with self._store.claimed_object(claim_hash=result_claim_hash) as object_ref:
            state = self._store.state(object_ref)
            if state is TransferObjectState.TOMBSTONED:
                raise EncryptedTransferError("TRANSFER_RESULT_ALREADY_CONSUMED")
            if state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                blob = _read_existing_transfer_blob(
                    store=self._store,
                    object_ref=object_ref,
                    state=state,
                )
            else:
                blob = _seal_payload(
                    direction=TransferDirection.SEARCH_RESULT,
                    object_ref=object_ref,
                    lineage_hash=validated_ref.lineage_hash,
                    plaintext=plaintext,
                    sender_key_ref=self._keys.result_signing_key_ref,
                    signing_private_key=self._keys.result_signing_private_key,
                    recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                    recipient_public_key=self._keys.ledger_result_encryption_public_key,
                    created_at=now,
                    expires_at=lineage.expires_at,
                    object_epoch=1,
                )
                self._store.stage_once(object_ref=object_ref, blob=blob)
            result_ref = _ref_v3_from_blob(blob, lineage=lineage)
            envelope = _verify_envelope_metadata_and_signature(
                transfer_ref=result_ref,
                blob=blob,
                expected_direction=TransferDirection.SEARCH_RESULT,
                trusted_signing_key_ref=self._keys.result_signing_key_ref,
                trusted_signing_public_key=self._keys.result_signing_private_key.public_key(),
                recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
            )
            if not hmac.compare_digest(envelope.plaintext_hash, _sha256_bytes(plaintext)):
                raise EncryptedTransferError("TRANSFER_RESULT_IDEMPOTENCY_CONFLICT")
            self._store.tombstone_once(
                transfer_ref=validated_ref,
                acknowledged_hash=result_ref.object_hash,
                consumed_at=now,
                reason="NETWORK_RESULT_STAGED",
            )
            return result_ref

    def execute_once(
        self,
        *,
        request_ref: EncryptedNetworkDispatchTransferRefV3,
        started_binding: StartedNetworkDispatchBindingEvidenceV3,
    ) -> NetworkDispatchOutcomeV3:
        """Dispatch exclusively by the signed operation enum, never by an ID prefix."""

        admission = self._admit_execution(
            request_ref=request_ref,
            started_binding=started_binding,
        )
        if admission.status is NetworkDispatchExecutionAdmissionStatus.RECOVERED_RESULT:
            if admission.recovered_result_ref is None:
                raise EncryptedTransferError("TRANSFER_V3_NETWORK_RESULT_RECOVERY_INVALID")
            return NetworkDispatchOutcomeV3(
                operation_kind=admission.operation_kind,
                status=NetworkDispatchSearchOutcomeStatus.RESULT_RECOVERED,
                result_ref=admission.recovered_result_ref,
            )
        request = admission.execution_request
        operation_kind = admission.operation_kind
        if request is None or not _active_request_matches_operation_v3(
            operation_kind,
            request,
        ):
            raise EncryptedTransferError("TRANSFER_V3_NETWORK_EXECUTION_ADMISSION_INVALID")
        if operation_kind is NetworkDispatchOperationKindV3.SEARCH:
            if type(request) is not LiveSearchExecutionRequestV1:
                raise EncryptedTransferError("TRANSFER_V3_REQUEST_OPERATION_MISMATCH")
            page: NetworkDispatchResultPageV3 = self._provider_registry.invoke_search(
                lineage=request_ref.lineage,
                request=request,
                captured_at=request_ref.created_at,
            )
        elif operation_kind is NetworkDispatchOperationKindV3.ACCOUNT_DISCOVERY:
            if type(request) is not LiveAccountDiscoveryExecutionRequestV2:
                raise EncryptedTransferError("TRANSFER_V3_REQUEST_OPERATION_MISMATCH")
            page = self._provider_registry.invoke_account_discovery_v2(
                lineage=request_ref.lineage,
                request=request,
                captured_at=request_ref.created_at,
            )
        else:
            raise EncryptedTransferError("TRANSFER_V3_OPERATION_UNSUPPORTED")
        result_ref = self._stage_result(
            request_ref=request_ref,
            started_binding=started_binding,
            execution_request=request,
            result_page=page,
        )
        return NetworkDispatchOutcomeV3(
            operation_kind=operation_kind,
            status=NetworkDispatchSearchOutcomeStatus.RESULT_STAGED,
            result_ref=result_ref,
        )


def _claim_search_result_consumption_route(
    *,
    store: ImmutableEncryptedTransferStoreV1,
    route: SearchResultConsumptionRoute,
    expected_lineage: SearchExecutionLineageV1,
    result_ref: EncryptedSearchTransferRefV1,
    now: datetime,
) -> SearchResultConsumptionOwnerV1:
    existing = store.read_consumption_owner(result_ref.object_ref)
    if existing is not None:
        _assert_search_result_consumption_owner(
            owner=existing,
            route=route,
            expected_lineage=expected_lineage,
            result_ref=result_ref,
            now=now,
        )
        return existing
    if now < result_ref.created_at or now >= result_ref.expires_at:
        raise EncryptedTransferError("TRANSFER_CONSUMPTION_ROUTE_WINDOW_CLOSED")
    # Validate the exact immutable object before making route ownership
    # persistent; replay after tombstone is handled only through an existing
    # owner claim above.
    store.read_verified(result_ref)
    owner_data: dict[str, object] = {
        "route": route,
        "organization_id": expected_lineage.organization_id,
        "study_ref": expected_lineage.study_ref,
        "search_run_ref": expected_lineage.search_run_ref,
        "search_attempt_ref": expected_lineage.search_attempt_ref,
        "operation_key": expected_lineage.operation_key,
        "provider_id": expected_lineage.provider_id,
        "result_transfer_ref": result_ref.object_ref,
        "result_transfer_hash": result_ref.object_hash,
        "result_plaintext_hash": result_ref.plaintext_hash,
        "result_lineage_hash": result_ref.lineage_hash,
        "claimed_at": now,
    }
    owner = SearchResultConsumptionOwnerV1(
        **owner_data,
        owner_hash=search_result_consumption_owner_hash(owner_data),
    )
    committed = store.write_consumption_owner_once(owner=owner)
    _assert_search_result_consumption_owner(
        owner=committed,
        route=route,
        expected_lineage=expected_lineage,
        result_ref=result_ref,
        now=now,
    )
    return committed


def _assert_search_result_consumption_owner(
    *,
    owner: SearchResultConsumptionOwnerV1,
    route: SearchResultConsumptionRoute,
    expected_lineage: SearchExecutionLineageV1,
    result_ref: EncryptedSearchTransferRefV1,
    now: datetime,
) -> None:
    if owner.route is not route:
        raise EncryptedTransferError("TRANSFER_CONSUMPTION_ROUTE_CONFLICT")
    if (
        owner.organization_id != expected_lineage.organization_id
        or owner.study_ref != expected_lineage.study_ref
        or owner.search_run_ref != expected_lineage.search_run_ref
        or owner.search_attempt_ref != expected_lineage.search_attempt_ref
        or owner.operation_key != expected_lineage.operation_key
        or owner.provider_id != expected_lineage.provider_id
        or owner.result_transfer_ref != result_ref.object_ref
        or owner.result_transfer_hash != result_ref.object_hash
        or owner.result_plaintext_hash != result_ref.plaintext_hash
        or owner.result_lineage_hash != result_ref.lineage_hash
        or owner.claimed_at < result_ref.created_at
        or owner.claimed_at >= result_ref.expires_at
        or owner.claimed_at > now
    ):
        raise EncryptedTransferError("TRANSFER_CONSUMPTION_OWNER_MISMATCH")


class LedgerEncryptedSearchTransferV1:
    """Ledger/control side: issue encrypted requests and commit encrypted results."""

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: LedgerTransferKeyringV1,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._keys = keys
        self._clock = clock or _utc_now

    def issue_execution_request(
        self,
        *,
        lineage: SearchExecutionLineageV1,
        execution_request: LiveSearchExecutionRequestV1,
    ) -> EncryptedSearchTransferRefV1:
        now = _validate_now(self._clock())
        if lineage.revocation_epoch != self._keys.current_execution_revocation_epoch:
            raise EncryptedTransferError("TRANSFER_EXECUTION_EPOCH_REVOKED")
        if now < lineage.issued_at or now >= lineage.expires_at:
            raise EncryptedTransferError("TRANSFER_EXECUTION_WINDOW_CLOSED")
        payload = FrozenSearchExecutionPayloadV1(
            lineage=lineage,
            execution_request=execution_request,
        )
        plaintext = _canonical_bytes(payload)
        lineage_hash = canonical_sha256(lineage)
        claim_hash = canonical_sha256(
            {
                "direction": TransferDirection.EXECUTION_REQUEST.value,
                "dispatch_nonce": lineage.dispatch_nonce,
                "lineage_hash": lineage_hash,
                "operation_key": lineage.operation_key,
            }
        )
        with self._store.claimed_object(claim_hash=claim_hash) as object_ref:
            state = self._store.state(object_ref)
            if state is TransferObjectState.TOMBSTONED:
                raise EncryptedTransferError("TRANSFER_REQUEST_ALREADY_CONSUMED")
            if state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                blob = self._read_unchecked_existing(object_ref, state)
            else:
                blob = _seal_payload(
                    direction=TransferDirection.EXECUTION_REQUEST,
                    object_ref=object_ref,
                    lineage_hash=lineage_hash,
                    plaintext=plaintext,
                    sender_key_ref=self._keys.request_signing_key_ref,
                    signing_private_key=self._keys.request_signing_private_key,
                    recipient_key_ref=self._keys.network_request_encryption_key_ref,
                    recipient_public_key=self._keys.network_request_encryption_public_key,
                    created_at=now,
                    expires_at=lineage.expires_at,
                    object_epoch=1,
                )
                self._store.stage_once(object_ref=object_ref, blob=blob)
            transfer_ref = _ref_from_blob(blob, lineage=lineage)
            envelope = _verify_envelope_metadata_and_signature(
                transfer_ref=transfer_ref,
                blob=blob,
                expected_direction=TransferDirection.EXECUTION_REQUEST,
                trusted_signing_key_ref=self._keys.request_signing_key_ref,
                trusted_signing_public_key=self._keys.request_signing_private_key.public_key(),
                recipient_key_ref=self._keys.network_request_encryption_key_ref,
                now=now,
                current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
            )
            if envelope.plaintext_hash != _sha256_bytes(plaintext):
                raise EncryptedTransferError("TRANSFER_REQUEST_IDEMPOTENCY_CONFLICT")
            return transfer_ref

    def _read_unchecked_existing(
        self,
        object_ref: str,
        state: TransferObjectState,
    ) -> bytes:
        filename = self._store._object_filename(object_ref)
        directory_fd = self._store._open_directory(
            "staged" if state is TransferObjectState.STAGED else "committed"
        )
        try:
            blob = self._store._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
        finally:
            os.close(directory_fd)
        if blob is None:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
        return blob

    def commit_search_result(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        receipt_verifier: SearchReceiptVerifierV1,
        consumption_route: SearchResultConsumptionRoute,
    ) -> NoSocketSearchReceiptV1:
        if consumption_route is not SearchResultConsumptionRoute.LEGACY_CONFORMANCE:
            raise EncryptedTransferError("TRANSFER_LEGACY_ROUTE_NOT_ALLOWED")
        if (
            getattr(receipt_verifier, "no_socket", None) is not True
            or getattr(receipt_verifier, "customer_side_effects", None) is not False
        ):
            raise EncryptedTransferError("TRANSFER_LEGACY_VERIFIER_NOT_CONFORMANCE_ONLY")
        self._assert_result_ref_lineage(result_ref, expected_lineage)
        receipt_claim_hash = _receipt_claim_hash(expected_lineage)
        receipt_lock_hash = canonical_sha256(
            {
                "receipt_claim_hash": receipt_claim_hash,
                "schema_version": "showra.growth.no-socket-receipt-lock.v1",
            }
        )
        with (
            self._store.exclusive_claim_lock(claim_hash=receipt_lock_hash),
            self._store.exclusive_object_lock(object_ref=result_ref.object_ref),
        ):
            now = _validate_now(self._clock())
            owner = _claim_search_result_consumption_route(
                store=self._store,
                route=consumption_route,
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                now=now,
            )
            return self._commit_search_result_locked(
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                receipt_verifier=receipt_verifier,
                receipt_claim_hash=receipt_claim_hash,
                owner=owner,
                now=now,
            )

    def _commit_search_result_locked(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        receipt_verifier: SearchReceiptVerifierV1,
        receipt_claim_hash: str,
        owner: SearchResultConsumptionOwnerV1,
        now: datetime,
    ) -> NoSocketSearchReceiptV1:
        existing = self._store.read_receipt(receipt_claim_hash)
        if existing is not None:
            self._assert_receipt_replay(existing, result_ref, expected_lineage)
            self._reconcile_result_tombstone(
                result_ref=result_ref,
                receipt=existing,
                owner=owner,
                now=existing.committed_at,
            )
            return existing
        blob = self._store.read_verified(result_ref)
        plaintext = _open_payload(
            transfer_ref=result_ref,
            blob=blob,
            expected_direction=TransferDirection.SEARCH_RESULT,
            trusted_signing_key_ref=self._keys.network_result_signing_key_ref,
            trusted_signing_public_key=self._keys.network_result_signing_public_key,
            recipient_key_ref=self._keys.result_decryption_key_ref,
            recipient_private_key=self._keys.result_decryption_private_key,
            now=now,
            current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
        )
        try:
            payload = FrozenSearchResultPayloadV1.model_validate_json(plaintext)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_RESULT_PAYLOAD_INVALID") from error
        if payload.lineage != expected_lineage:
            raise EncryptedTransferError("TRANSFER_RESULT_LINEAGE_MISMATCH")
        try:
            verified = receipt_verifier.verify_search_receipt(payload.result_page)
        except Exception as error:
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID") from error
        if verified is not True:
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID")
        receipt = NoSocketSearchReceiptV1(
            search_receipt_ref=(
                "search-receipt:"
                + hashlib.sha256(expected_lineage.operation_key.encode()).hexdigest()
            ),
            successful_attempt_ref=expected_lineage.search_attempt_ref,
            operation_key=expected_lineage.operation_key,
            result_transfer_ref=result_ref.object_ref,
            result_transfer_hash=result_ref.object_hash,
            execution_request_hash=expected_lineage.execution_request_hash,
            provider_response_hash=payload.result_page.provider_response_hash,
            result_set_hash=payload.result_page.result_set_hash,
            raw_hit_count=payload.result_page.raw_hit_count,
            accepted_hit_count=payload.result_page.accepted_hit_count,
            rejected_hit_count=payload.result_page.rejected_hit_count,
            committed_at=now,
        )
        self._store.commit_once(result_ref)
        committed = self._store.write_receipt_once(
            receipt_claim_hash=receipt_claim_hash,
            receipt=receipt,
        )
        self._reconcile_result_tombstone(
            result_ref=result_ref,
            receipt=committed,
            owner=owner,
            now=now,
        )
        return committed

    @staticmethod
    def _assert_result_ref_lineage(
        result_ref: EncryptedSearchTransferRefV1,
        expected: SearchExecutionLineageV1,
    ) -> None:
        if (
            result_ref.direction is not TransferDirection.SEARCH_RESULT
            or result_ref.lineage != expected
            or result_ref.lineage_hash != canonical_sha256(expected)
        ):
            raise EncryptedTransferError("TRANSFER_RESULT_LINEAGE_MISMATCH")

    @staticmethod
    def _assert_receipt_replay(
        receipt: NoSocketSearchReceiptV1,
        result_ref: EncryptedSearchTransferRefV1,
        expected: SearchExecutionLineageV1,
    ) -> None:
        if (
            receipt.successful_attempt_ref != expected.search_attempt_ref
            or receipt.operation_key != expected.operation_key
            or receipt.result_transfer_ref != result_ref.object_ref
            or receipt.result_transfer_hash != result_ref.object_hash
            or receipt.execution_request_hash != expected.execution_request_hash
        ):
            raise EncryptedTransferError("TRANSFER_RECEIPT_COMMIT_CONFLICT")

    def _reconcile_result_tombstone(
        self,
        *,
        result_ref: EncryptedSearchTransferRefV1,
        receipt: NoSocketSearchReceiptV1,
        owner: SearchResultConsumptionOwnerV1,
        now: datetime,
    ) -> None:
        if (
            owner.route is not SearchResultConsumptionRoute.LEGACY_CONFORMANCE
            or owner.result_transfer_ref != result_ref.object_ref
            or owner.result_transfer_hash != result_ref.object_hash
        ):
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_ROUTE_CONFLICT")
        self._store.tombstone_once(
            transfer_ref=result_ref,
            acknowledged_hash=canonical_sha256(receipt),
            consumed_at=now,
            reason="LEDGER_COMMITTED",
        )


def verified_search_result_sink_ack_claim_hash(
    *,
    lineage: SearchExecutionLineageV1,
    result_ref: EncryptedSearchTransferRefV1,
) -> str:
    return _verified_search_result_sink_ack_claim_hash_fields(
        organization_id=lineage.organization_id,
        study_ref=lineage.study_ref,
        search_run_ref=lineage.search_run_ref,
        search_attempt_ref=lineage.search_attempt_ref,
        operation_key=lineage.operation_key,
        result_transfer_ref=result_ref.object_ref,
        result_transfer_hash=result_ref.object_hash,
        result_lineage_hash=result_ref.lineage_hash,
    )


def verified_search_result_sink_ack_claim_hash_from_ack(
    ack: VerifiedSearchResultDurableAckV1,
) -> str:
    """Derive the journal claim using only immutable fields carried by ACK."""

    return _verified_search_result_sink_ack_claim_hash_fields(
        organization_id=ack.organization_id,
        study_ref=ack.study_ref,
        search_run_ref=ack.search_run_ref,
        search_attempt_ref=ack.search_attempt_ref,
        operation_key=ack.operation_key,
        result_transfer_ref=ack.result_transfer_ref,
        result_transfer_hash=ack.result_transfer_hash,
        result_lineage_hash=ack.result_lineage_hash,
    )


def _verified_search_result_sink_ack_claim_hash_fields(
    *,
    organization_id: str,
    study_ref: str,
    search_run_ref: str,
    search_attempt_ref: str,
    operation_key: str,
    result_transfer_ref: str,
    result_transfer_hash: str,
    result_lineage_hash: str,
) -> str:
    return canonical_sha256(
        {
            "operation_key": operation_key,
            "organization_id": organization_id,
            "result_lineage_hash": result_lineage_hash,
            "result_transfer_hash": result_transfer_hash,
            "result_transfer_ref": result_transfer_ref,
            "schema_version": "showra.growth.verified-result-sink-ack-claim.v1",
            "search_attempt_ref": search_attempt_ref,
            "search_run_ref": search_run_ref,
            "study_ref": study_ref,
        }
    )


class LedgerVerifiedSearchResultSinkBridgeV1:
    """Activity-local verify -> durable sink -> ack -> tombstone bridge.

    The filesystem transfer store and a future database sink do not share an
    atomic transaction. Recovery therefore follows outbox/reconciliation
    semantics: a fsynced immutable pending intent protects the encrypted object
    before commit, both the sink commit and local ack journal are idempotent,
    and only an exact durable ack permits the final tombstone.
    """

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: LedgerTransferKeyringV1,
        receipt_verifier: SearchReceiptVerifierV1,
        sink: VerifiedSearchResultSink,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        sink_id = getattr(sink, "sink_id", None)
        sink_version = getattr(sink, "sink_version", None)
        if not isinstance(sink_id, str) or not sink_id:
            raise ValueError("verified result sink id is required")
        if not isinstance(sink_version, str) or not sink_version:
            raise ValueError("verified result sink version is required")
        persist = getattr(sink, "persist_verified_result", None)
        if not callable(persist):
            raise TypeError("verified result sink must expose a durable persist method")
        lookup = getattr(sink, "lookup_durable_ack", None)
        if not callable(lookup):
            raise TypeError("verified result sink must expose a ref-only ack lookup")
        self._store = store
        self._keys = keys
        self._receipt_verifier = receipt_verifier
        self._sink = sink
        self._sink_id = sink_id
        self._sink_version = sink_version
        self._clock = clock or _utc_now

    def ingest_verified_search_result(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
    ) -> VerifiedSearchResultDurableAckV1:
        LedgerEncryptedSearchTransferV1._assert_result_ref_lineage(
            result_ref,
            expected_lineage,
        )
        sink_ack_claim_hash = verified_search_result_sink_ack_claim_hash(
            lineage=expected_lineage,
            result_ref=result_ref,
        )
        lock_hash = canonical_sha256(
            {
                "sink_ack_claim_hash": sink_ack_claim_hash,
                "schema_version": "showra.growth.verified-result-sink-lock.v1",
            }
        )
        with (
            self._store.exclusive_claim_lock(claim_hash=lock_hash),
            self._store.exclusive_object_lock(object_ref=result_ref.object_ref),
        ):
            return self._ingest_locked(
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                sink_ack_claim_hash=sink_ack_claim_hash,
            )

    def _ingest_locked(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        sink_ack_claim_hash: str,
    ) -> VerifiedSearchResultDurableAckV1:
        owner_now = _validate_now(self._clock())
        owner = _claim_search_result_consumption_route(
            store=self._store,
            route=SearchResultConsumptionRoute.VERIFIED_SINK,
            expected_lineage=expected_lineage,
            result_ref=result_ref,
            now=owner_now,
        )
        intent = self._store.read_sink_intent(result_ref.object_ref)
        existing_ack = self._store.read_sink_ack(sink_ack_claim_hash)
        state = self._store.state(result_ref.object_ref)
        validation_now = _validate_now(self._clock())
        if intent is not None:
            self._assert_intent_core(
                intent=intent,
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                now=validation_now,
            )
        if existing_ack is not None:
            if intent is None:
                raise EncryptedTransferError("TRANSFER_SINK_ACK_WITHOUT_INTENT")
            self._assert_ack_core(
                ack=existing_ack,
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                now=validation_now,
            )
            self._assert_ack_intent(ack=existing_ack, intent=intent)
            if state is TransferObjectState.TOMBSTONED:
                self._assert_tombstone_ack(result_ref=result_ref, ack=existing_ack)
                # Re-run idempotent cleanup in case the previous process wrote
                # the marker and died before unlinking encrypted payload files.
                self._tombstone_ack(
                    result_ref=result_ref,
                    ack=existing_ack,
                    owner=owner,
                )
                return existing_ack
            if state is not TransferObjectState.COMMITTED:
                raise EncryptedTransferError("TRANSFER_SINK_ACK_WITHOUT_COMMITTED_RESULT")
            self._tombstone_ack(
                result_ref=result_ref,
                ack=existing_ack,
                owner=owner,
            )
            return existing_ack

        if state is TransferObjectState.TOMBSTONED:
            raise EncryptedTransferError("TRANSFER_TOMBSTONED_WITHOUT_SINK_ACK")
        if state not in {
            TransferObjectState.STAGED,
            TransferObjectState.COMMITTED,
        }:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")

        payload: FrozenSearchResultPayloadV1
        if intent is not None:
            recovered_ack = self._lookup_durable_ack(intent)
            if recovered_ack is not None:
                ack_validation_now = _validate_now(self._clock())
                self._assert_ack_core(
                    ack=recovered_ack,
                    expected_lineage=expected_lineage,
                    result_ref=result_ref,
                    now=ack_validation_now,
                )
                self._assert_ack_intent(ack=recovered_ack, intent=intent)
                if state is not TransferObjectState.COMMITTED:
                    raise EncryptedTransferError("TRANSFER_SINK_ACK_WITHOUT_COMMITTED_RESULT")
                journaled = self._store.write_sink_ack_once(
                    sink_ack_claim_hash=sink_ack_claim_hash,
                    ack=recovered_ack,
                )
                self._tombstone_ack(
                    result_ref=result_ref,
                    ack=journaled,
                    owner=owner,
                )
                return journaled
            retry_now = _validate_now(self._clock())
            if result_ref.expires_at <= retry_now or expected_lineage.expires_at <= retry_now:
                # An expired payload is never decrypted merely to guess whether
                # a sink commit happened. A later reconciler must resolve or
                # retire this durable pending intent under an explicit policy.
                raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_RECONCILIATION_PENDING")
            payload = self._open_verified_result(
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                now=retry_now,
            )
            self._assert_payload_intent(payload=payload, intent=intent)
        else:
            verification_now = _validate_now(self._clock())
            payload = self._open_verified_result(
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                now=verification_now,
            )
            intent = self._build_intent(
                expected_lineage=expected_lineage,
                result_ref=result_ref,
                payload=payload,
                prepared_at=verification_now,
            )
            intent = self._store.write_sink_intent_once(intent=intent)

        self._store.commit_once(result_ref)
        write = VerifiedSearchResultSinkWriteV1(
            transfer_ref=result_ref,
            verified_result=payload,
            sink_intent=intent,
            sink_id=intent.sink_id,
            sink_version=intent.sink_version,
            sink_idempotency_key=intent.sink_idempotency_key,
        )
        try:
            ack = self._sink.persist_verified_result(write)
        except Exception as error:
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_FAILED") from error
        if not isinstance(ack, VerifiedSearchResultDurableAckV1):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_ACK_INVALID")
        ack_validation_now = _validate_now(self._clock())
        self._assert_ack_core(
            ack=ack,
            expected_lineage=expected_lineage,
            result_ref=result_ref,
            now=ack_validation_now,
        )
        self._assert_ack_payload(ack=ack, payload=payload, result_ref=result_ref)
        self._assert_ack_intent(ack=ack, intent=intent)
        journaled = self._store.write_sink_ack_once(
            sink_ack_claim_hash=sink_ack_claim_hash,
            ack=ack,
        )
        self._tombstone_ack(
            result_ref=result_ref,
            ack=journaled,
            owner=owner,
        )
        return journaled

    def _lookup_durable_ack(
        self,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> VerifiedSearchResultDurableAckV1 | None:
        try:
            ack = self._sink.lookup_durable_ack(intent)
        except Exception as error:
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_LOOKUP_FAILED") from error
        if ack is not None and not isinstance(ack, VerifiedSearchResultDurableAckV1):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_LOOKUP_ACK_INVALID")
        return ack

    def _build_intent(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        payload: FrozenSearchResultPayloadV1,
        prepared_at: datetime,
    ) -> VerifiedSearchResultSinkIntentV1:
        page = payload.result_page
        sink_idempotency_key = verified_search_result_sink_idempotency_key(
            lineage=expected_lineage,
            result_ref=result_ref,
            sink_id=self._sink_id,
            sink_version=self._sink_version,
        )
        intent_data: dict[str, object] = {
            "organization_id": expected_lineage.organization_id,
            "study_ref": expected_lineage.study_ref,
            "search_run_ref": expected_lineage.search_run_ref,
            "search_attempt_ref": expected_lineage.search_attempt_ref,
            "operation_key": expected_lineage.operation_key,
            "provider_id": expected_lineage.provider_id,
            "result_transfer_ref": result_ref.object_ref,
            "result_transfer_hash": result_ref.object_hash,
            "result_plaintext_hash": result_ref.plaintext_hash,
            "result_lineage_hash": result_ref.lineage_hash,
            "execution_request_hash": expected_lineage.execution_request_hash,
            "provider_response_hash": page.provider_response_hash,
            "result_set_hash": page.result_set_hash,
            "raw_hit_count": page.raw_hit_count,
            "accepted_hit_count": page.accepted_hit_count,
            "rejected_hit_count": page.rejected_hit_count,
            "sink_id": self._sink_id,
            "sink_version": self._sink_version,
            "sink_idempotency_key": sink_idempotency_key,
            "prepared_at": prepared_at,
        }
        return VerifiedSearchResultSinkIntentV1(
            **intent_data,
            intent_hash=verified_search_result_sink_intent_hash(intent_data),
        )

    def _open_verified_result(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        now: datetime,
    ) -> FrozenSearchResultPayloadV1:
        blob = self._store.read_verified(result_ref)
        plaintext = _open_payload(
            transfer_ref=result_ref,
            blob=blob,
            expected_direction=TransferDirection.SEARCH_RESULT,
            trusted_signing_key_ref=self._keys.network_result_signing_key_ref,
            trusted_signing_public_key=self._keys.network_result_signing_public_key,
            recipient_key_ref=self._keys.result_decryption_key_ref,
            recipient_private_key=self._keys.result_decryption_private_key,
            now=now,
            current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
        )
        try:
            payload = FrozenSearchResultPayloadV1.model_validate_json(plaintext)
        except (TypeError, ValueError) as error:
            raise EncryptedTransferError("TRANSFER_RESULT_PAYLOAD_INVALID") from error
        if payload.lineage != expected_lineage:
            raise EncryptedTransferError("TRANSFER_RESULT_LINEAGE_MISMATCH")
        try:
            verified = self._receipt_verifier.verify_search_receipt(payload.result_page)
        except Exception as error:
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID") from error
        if verified is not True:
            raise EncryptedTransferError("TRANSFER_PROVIDER_RECEIPT_INVALID")
        return payload

    def _assert_intent_core(
        self,
        *,
        intent: VerifiedSearchResultSinkIntentV1,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        now: datetime,
    ) -> None:
        if (
            intent.organization_id != expected_lineage.organization_id
            or intent.study_ref != expected_lineage.study_ref
            or intent.search_run_ref != expected_lineage.search_run_ref
            or intent.search_attempt_ref != expected_lineage.search_attempt_ref
            or intent.operation_key != expected_lineage.operation_key
            or intent.provider_id != expected_lineage.provider_id
            or intent.result_transfer_ref != result_ref.object_ref
            or intent.result_transfer_hash != result_ref.object_hash
            or intent.result_plaintext_hash != result_ref.plaintext_hash
            or intent.result_lineage_hash != result_ref.lineage_hash
            or intent.execution_request_hash != expected_lineage.execution_request_hash
            or intent.sink_id != self._sink_id
            or intent.sink_version != self._sink_version
            or intent.prepared_at < result_ref.created_at
            or intent.prepared_at >= result_ref.expires_at
            or intent.prepared_at > now
            or intent.sink_idempotency_key
            != verified_search_result_sink_idempotency_key(
                lineage=expected_lineage,
                result_ref=result_ref,
                sink_id=self._sink_id,
                sink_version=self._sink_version,
            )
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_INTENT_MISMATCH")

    @staticmethod
    def _assert_payload_intent(
        *,
        payload: FrozenSearchResultPayloadV1,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> None:
        page = payload.result_page
        if (
            payload.execution_request_hash != intent.execution_request_hash
            or page.provider_response_hash != intent.provider_response_hash
            or page.result_set_hash != intent.result_set_hash
            or page.raw_hit_count != intent.raw_hit_count
            or page.accepted_hit_count != intent.accepted_hit_count
            or page.rejected_hit_count != intent.rejected_hit_count
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_INTENT_CONTENT_MISMATCH")

    @staticmethod
    def _assert_ack_intent(
        *,
        ack: VerifiedSearchResultDurableAckV1,
        intent: VerifiedSearchResultSinkIntentV1,
    ) -> None:
        if (
            ack.organization_id != intent.organization_id
            or ack.study_ref != intent.study_ref
            or ack.search_run_ref != intent.search_run_ref
            or ack.search_attempt_ref != intent.search_attempt_ref
            or ack.operation_key != intent.operation_key
            or ack.provider_id != intent.provider_id
            or ack.result_transfer_ref != intent.result_transfer_ref
            or ack.result_transfer_hash != intent.result_transfer_hash
            or ack.result_plaintext_hash != intent.result_plaintext_hash
            or ack.result_lineage_hash != intent.result_lineage_hash
            or ack.execution_request_hash != intent.execution_request_hash
            or ack.provider_response_hash != intent.provider_response_hash
            or ack.result_set_hash != intent.result_set_hash
            or ack.raw_hit_count != intent.raw_hit_count
            or ack.accepted_hit_count != intent.accepted_hit_count
            or ack.rejected_hit_count != intent.rejected_hit_count
            or ack.sink_id != intent.sink_id
            or ack.sink_version != intent.sink_version
            or ack.sink_idempotency_key != intent.sink_idempotency_key
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_ACK_INTENT_MISMATCH")

    def _assert_ack_core(
        self,
        *,
        ack: VerifiedSearchResultDurableAckV1,
        expected_lineage: SearchExecutionLineageV1,
        result_ref: EncryptedSearchTransferRefV1,
        now: datetime,
    ) -> None:
        if (
            ack.organization_id != expected_lineage.organization_id
            or ack.study_ref != expected_lineage.study_ref
            or ack.search_run_ref != expected_lineage.search_run_ref
            or ack.search_attempt_ref != expected_lineage.search_attempt_ref
            or ack.operation_key != expected_lineage.operation_key
            or ack.provider_id != expected_lineage.provider_id
            or ack.result_transfer_ref != result_ref.object_ref
            or ack.result_transfer_hash != result_ref.object_hash
            or ack.result_plaintext_hash != result_ref.plaintext_hash
            or ack.result_lineage_hash != result_ref.lineage_hash
            or ack.execution_request_hash != expected_lineage.execution_request_hash
            or ack.sink_id != self._sink_id
            or ack.sink_version != self._sink_version
            or ack.sink_committed_at < result_ref.created_at
            or ack.sink_committed_at > result_ref.expires_at
            or ack.sink_committed_at > now
            or ack.sink_idempotency_key
            != verified_search_result_sink_idempotency_key(
                lineage=expected_lineage,
                result_ref=result_ref,
                sink_id=self._sink_id,
                sink_version=self._sink_version,
            )
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_ACK_LINEAGE_MISMATCH")

    @staticmethod
    def _assert_ack_payload(
        *,
        ack: VerifiedSearchResultDurableAckV1,
        payload: FrozenSearchResultPayloadV1,
        result_ref: EncryptedSearchTransferRefV1,
    ) -> None:
        page = payload.result_page
        if (
            ack.provider_response_hash != page.provider_response_hash
            or ack.result_set_hash != page.result_set_hash
            or ack.raw_hit_count != page.raw_hit_count
            or ack.accepted_hit_count != page.accepted_hit_count
            or ack.rejected_hit_count != page.rejected_hit_count
            or ack.result_transfer_ref != result_ref.object_ref
            or ack.result_transfer_hash != result_ref.object_hash
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_ACK_CONTENT_MISMATCH")

    def _assert_tombstone_ack(
        self,
        *,
        result_ref: EncryptedSearchTransferRefV1,
        ack: VerifiedSearchResultDurableAckV1,
    ) -> None:
        marker = self._store.read_tombstone(result_ref.object_ref)
        if (
            marker is None
            or marker.object_ref != result_ref.object_ref
            or marker.object_hash != result_ref.object_hash
            or marker.acknowledged_hash != ack.ack_hash
            or marker.reason != "VERIFIED_SINK_DURABLE_ACK"
            or marker.consumed_at != ack.sink_committed_at
        ):
            raise EncryptedTransferError("TRANSFER_VERIFIED_SINK_TOMBSTONE_MISMATCH")

    def _tombstone_ack(
        self,
        *,
        result_ref: EncryptedSearchTransferRefV1,
        ack: VerifiedSearchResultDurableAckV1,
        owner: SearchResultConsumptionOwnerV1,
    ) -> None:
        if (
            owner.route is not SearchResultConsumptionRoute.VERIFIED_SINK
            or owner.result_transfer_ref != result_ref.object_ref
            or owner.result_transfer_hash != result_ref.object_hash
        ):
            raise EncryptedTransferError("TRANSFER_CONSUMPTION_ROUTE_CONFLICT")
        self._store.tombstone_once(
            transfer_ref=result_ref,
            acknowledged_hash=ack.ack_hash,
            consumed_at=ack.sink_committed_at,
            reason="VERIFIED_SINK_DURABLE_ACK",
        )


class NoSocketEncryptedSearchNetworkV1:
    """Network-zone adapter that has transfer-store access but no DB or socket API."""

    no_socket = True
    database_access = False
    customer_side_effects = False

    def __init__(
        self,
        *,
        store: ImmutableEncryptedTransferStoreV1,
        keys: NetworkTransferKeyringV1,
        workload_identity: str,
        provider: DeterministicNoSocketSearchProviderV1,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not workload_identity:
            raise ValueError("network workload identity is required")
        if provider.no_socket is not True or provider.customer_side_effects is not False:
            raise ValueError("Slice 7B requires the deterministic no-socket provider")
        self._store = store
        self._keys = keys
        self._workload_identity = workload_identity
        self._provider = provider
        self._clock = clock or _utc_now

    def execute(
        self,
        *,
        expected_lineage: SearchExecutionLineageV1,
        request_ref: EncryptedSearchTransferRefV1,
    ) -> EncryptedSearchTransferRefV1:
        now = _validate_now(self._clock())
        if (
            expected_lineage.network_workload_identity != self._workload_identity
            or request_ref.lineage != expected_lineage
            or request_ref.lineage_hash != canonical_sha256(expected_lineage)
            or request_ref.direction is not TransferDirection.EXECUTION_REQUEST
            or request_ref.sender_signing_key != self._keys.ledger_request_signing_key_ref
            or request_ref.recipient_encryption_key != self._keys.request_decryption_key_ref
        ):
            raise EncryptedTransferError("TRANSFER_NETWORK_LINEAGE_MISMATCH")
        result_claim_hash = canonical_sha256(
            {
                "direction": TransferDirection.SEARCH_RESULT.value,
                "lineage_hash": request_ref.lineage_hash,
                "request_object_hash": request_ref.object_hash,
                "request_object_ref": request_ref.object_ref,
                "request_plaintext_hash": request_ref.plaintext_hash,
            }
        )
        with self._store.claimed_object(claim_hash=result_claim_hash) as result_object_ref:
            result_state = self._store.state(result_object_ref)
            if result_state is TransferObjectState.TOMBSTONED:
                raise EncryptedTransferError("TRANSFER_RESULT_ALREADY_CONSUMED")
            if result_state in {TransferObjectState.STAGED, TransferObjectState.COMMITTED}:
                blob = self._read_existing(result_object_ref, result_state)
                result_ref = _ref_from_blob(blob, lineage=expected_lineage)
                _verify_envelope_metadata_and_signature(
                    transfer_ref=result_ref,
                    blob=blob,
                    expected_direction=TransferDirection.SEARCH_RESULT,
                    trusted_signing_key_ref=self._keys.result_signing_key_ref,
                    trusted_signing_public_key=self._keys.result_signing_private_key.public_key(),
                    recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                    now=now,
                    current_execution_revocation_epoch=(
                        self._keys.current_execution_revocation_epoch
                    ),
                )
                self._store.tombstone_once(
                    transfer_ref=request_ref,
                    acknowledged_hash=result_ref.object_hash,
                    consumed_at=result_ref.created_at,
                    reason="NETWORK_RESULT_STAGED",
                )
                return result_ref

            request_blob = self._store.read_verified(request_ref)
            plaintext = _open_payload(
                transfer_ref=request_ref,
                blob=request_blob,
                expected_direction=TransferDirection.EXECUTION_REQUEST,
                trusted_signing_key_ref=self._keys.ledger_request_signing_key_ref,
                trusted_signing_public_key=self._keys.ledger_request_signing_public_key,
                recipient_key_ref=self._keys.request_decryption_key_ref,
                recipient_private_key=self._keys.request_decryption_private_key,
                now=now,
                current_execution_revocation_epoch=self._keys.current_execution_revocation_epoch,
            )
            try:
                request_payload = FrozenSearchExecutionPayloadV1.model_validate_json(plaintext)
            except (TypeError, ValueError) as error:
                raise EncryptedTransferError("TRANSFER_EXECUTION_PAYLOAD_INVALID") from error
            if request_payload.lineage != expected_lineage:
                raise EncryptedTransferError("TRANSFER_NETWORK_LINEAGE_MISMATCH")
            page = self._provider.search(
                request=request_payload.execution_request,
                captured_at=request_ref.created_at,
            )
            result_payload = FrozenSearchResultPayloadV1(
                lineage=expected_lineage,
                execution_request_hash=expected_lineage.execution_request_hash,
                result_page=page,
            )
            result_plaintext = _canonical_bytes(result_payload)
            blob = _seal_payload(
                direction=TransferDirection.SEARCH_RESULT,
                object_ref=result_object_ref,
                lineage_hash=request_ref.lineage_hash,
                plaintext=result_plaintext,
                sender_key_ref=self._keys.result_signing_key_ref,
                signing_private_key=self._keys.result_signing_private_key,
                recipient_key_ref=self._keys.ledger_result_encryption_key_ref,
                recipient_public_key=self._keys.ledger_result_encryption_public_key,
                created_at=now,
                expires_at=expected_lineage.expires_at,
                object_epoch=1,
            )
            self._store.stage_once(object_ref=result_object_ref, blob=blob)
            result_ref = _ref_from_blob(blob, lineage=expected_lineage)
            self._store.tombstone_once(
                transfer_ref=request_ref,
                acknowledged_hash=result_ref.object_hash,
                consumed_at=now,
                reason="NETWORK_RESULT_STAGED",
            )
            return result_ref

    def _read_existing(self, object_ref: str, state: TransferObjectState) -> bytes:
        filename = self._store._object_filename(object_ref)
        directory_fd = self._store._open_directory(
            "staged" if state is TransferObjectState.STAGED else "committed"
        )
        try:
            blob = self._store._read_at(directory_fd, filename, max_bytes=_MAX_OBJECT_BYTES)
        finally:
            os.close(directory_fd)
        if blob is None:
            raise EncryptedTransferError("TRANSFER_OBJECT_NOT_FOUND")
        return blob


def _receipt_claim_hash(lineage: SearchExecutionLineageV1) -> str:
    return canonical_sha256(
        {
            "operation_key": lineage.operation_key,
            "search_attempt_ref": lineage.search_attempt_ref,
            "schema_version": "showra.growth.no-socket-search-receipt-claim.v1",
        }
    )
