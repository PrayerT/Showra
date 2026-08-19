"""Unique production-facing facade for post-intent LIVE Shadow dispatch.

The facade is deliberately the only public composition path between the
PostgreSQL broker RPCs and the V2 encrypted-transfer authority.  Callers cannot
choose signing/KDF identity, binding UUID, capability token/hash, B signature,
or committed START timestamps.

This module does not own a Provider and does not perform network I/O.  Its
output is ref-only input for ``AuthorizedEncryptedSearchNetworkV2.execute_search_once``.
This conformance broker does not decide which public-web Provider is enabled in a deployment.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, model_validator

from market_research import live_shadow_dispatch_rpc as _rpc
from providers.live_search_contracts import LiveSearchExecutionRequestV1

from .live_shadow_encrypted_transfer import (
    CommittedNetworkDispatchStartV2,
    EncryptedTransferError,
    LedgerAuthorizedEncryptedSearchTransferV2,
    NetworkDispatchAuthorizationV2,
    NetworkDispatchBrokerAuthorityRegistryV2,
    NetworkDispatchEnvelopeBindingRefV2,
    StagedNetworkDispatchRequestV2,
    StartedNetworkDispatchBindingEvidenceV2,
)

_BINDING_ID_NAMESPACE = UUID("e61f1d88-dc62-5a04-97d3-58a24bc5c6bf")
_TOTAL_PRE_START_DEADLINE_SECONDS = 20.0


class LiveShadowDispatchBrokerError(RuntimeError):
    """Sanitized fail-closed facade error."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class LiveShadowDispatchBrokerAmbiguous(LiveShadowDispatchBrokerError):
    """START may have committed; callers must not infer permission for I/O."""


class StartedNetworkDispatchRequestV2(BaseModel):
    """Ref-only facade output accepted by the sole Network execute-once path."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        hide_input_in_errors=True,
    )

    schema_version: Literal["showra.growth.started-network-dispatch-request.v2"] = (
        "showra.growth.started-network-dispatch-request.v2"
    )
    staged_request: StagedNetworkDispatchRequestV2
    started_binding: StartedNetworkDispatchBindingEvidenceV2

    @model_validator(mode="after")
    def exact_staged_start(self) -> StartedNetworkDispatchRequestV2:
        if self.started_binding.binding != self.staged_request.binding:
            raise ValueError("started dispatch crossed staged binding B")
        return self


def _exact_dto_from_rpc(
    model_type,
    document: Mapping[str, Any],
    *,
    error_code: str,
):
    try:
        payload = json.dumps(
            dict(document),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return model_type.model_validate_json(payload)
    except (TypeError, ValueError):
        raise LiveShadowDispatchBrokerError(error_code) from None


def _binding_id(authorization: NetworkDispatchAuthorizationV2) -> UUID:
    return uuid5(
        _BINDING_ID_NAMESPACE,
        (
            "showra.growth.network-dispatch-envelope-binding.v2:"
            f"{authorization.authorization_id}:epoch:{authorization.signing_epoch}"
        ),
    )


class _LiveShadowDispatchBrokerFacadeV2:
    def __init__(
        self,
        *,
        authority_registry: NetworkDispatchBrokerAuthorityRegistryV2,
        transfer: LedgerAuthorizedEncryptedSearchTransferV2,
        monotonic_clock: Callable[[], float],
    ) -> None:
        if not isinstance(
            authority_registry,
            NetworkDispatchBrokerAuthorityRegistryV2,
        ) or not isinstance(transfer, LedgerAuthorizedEncryptedSearchTransferV2):
            raise TypeError("pinned dispatch registry and V2 transfer are required")
        if transfer._authority_registry is not authority_registry:
            raise ValueError("dispatch facade and transfer authority registries differ")
        if not callable(monotonic_clock):
            raise TypeError("dispatch facade monotonic clock is invalid")
        self._authority_registry = authority_registry
        self._transfer = transfer
        self._monotonic_clock = monotonic_clock

    def _before_deadline(self, deadline: float) -> None:
        if self._monotonic_clock() >= deadline:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_PRE_START_DEADLINE_EXCEEDED"
            )

    def start_network_dispatch(
        self,
        *,
        organization_id: UUID,
        operation_key: str,
        ledger_worker_identity: str,
        network_worker_identity: str,
        temporal_namespace: str,
        temporal_workflow_id: str,
        temporal_workflow_run_id: str,
        temporal_activity_id: str,
        temporal_activity_attempt: int,
        temporal_scheduled_at: datetime,
        execution_request: LiveSearchExecutionRequestV1,
        ttl_seconds: int = 30,
    ) -> StartedNetworkDispatchRequestV2:
        """Seal A, issue exact B, commit START, then and only then sign a permit."""

        deadline = self._monotonic_clock() + _TOTAL_PRE_START_DEADLINE_SECONDS
        signer_key_id, signer_key_version, signing_epoch = self._authority_registry.active_identity
        self._before_deadline(deadline)
        try:
            claimed = _rpc._claim_network_dispatch_authorization_v2(
                organization_id=organization_id,
                operation_key=operation_key,
                ledger_worker_identity=ledger_worker_identity,
                signer_key_id=signer_key_id,
                signer_key_version=signer_key_version,
                signing_epoch=signing_epoch,
                network_worker_identity=network_worker_identity,
                temporal_namespace=temporal_namespace,
                temporal_workflow_id=temporal_workflow_id,
                temporal_workflow_run_id=temporal_workflow_run_id,
                temporal_activity_id=temporal_activity_id,
                temporal_activity_attempt=temporal_activity_attempt,
                temporal_scheduled_at=temporal_scheduled_at,
                ttl_seconds=ttl_seconds,
            )
        except _rpc.NetworkDispatchBrokerRpcError:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_CLAIM_FAILED"
            ) from None
        authorization = _exact_dto_from_rpc(
            NetworkDispatchAuthorizationV2,
            claimed.authorization,
            error_code="LIVE_SHADOW_NETWORK_DISPATCH_AUTHORIZATION_INVALID",
        )
        if (
            claimed.state not in {"CLAIMED", "ALREADY_CLAIMED"}
            or authorization.organization_id != organization_id
            or authorization.operation_key != operation_key
            or authorization.network_worker_identity != network_worker_identity
            or authorization.temporal_namespace != temporal_namespace
            or authorization.temporal_workflow_id != temporal_workflow_id
            or authorization.temporal_workflow_run_id != temporal_workflow_run_id
            or authorization.temporal_activity_id != temporal_activity_id
            or authorization.temporal_scheduled_at != temporal_scheduled_at
            or (
                claimed.state == "CLAIMED"
                and authorization.temporal_activity_attempt != temporal_activity_attempt
            )
            or (
                claimed.state == "ALREADY_CLAIMED"
                and authorization.temporal_activity_attempt > temporal_activity_attempt
            )
            or (
                authorization.signer_key_id,
                authorization.signer_key_version,
                authorization.signing_epoch,
            )
            != self._authority_registry.active_identity
        ):
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_AUTHORIZATION_MISMATCH"
            )

        self._before_deadline(deadline)
        try:
            staged = self._transfer.stage_execution_request(
                authorization=authorization,
                execution_request=execution_request,
                binding_id=_binding_id(authorization),
            )
        except EncryptedTransferError:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_REQUEST_STAGE_FAILED"
            ) from None

        self._before_deadline(deadline)
        binding = staged.binding
        try:
            issued = _rpc._issue_network_dispatch_envelope_v2(
                organization_id=authorization.organization_id,
                authorization_id=authorization.authorization_id,
                binding_id=binding.binding_id,
                request_object_ref=binding.request_object_ref,
                request_object_hash=binding.request_object_hash,
                request_plaintext_hash=binding.request_plaintext_hash,
                request_lineage_hash=binding.request_lineage_hash,
                capability_token_sha256=binding.capability_token_sha256,
                binding_hash=binding.binding_hash,
                signature_b64=binding.signature_b64,
            )
        except _rpc.NetworkDispatchBrokerRpcError:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_ISSUE_FAILED"
            ) from None
        issued_binding = _exact_dto_from_rpc(
            NetworkDispatchEnvelopeBindingRefV2,
            issued.binding,
            error_code="LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_INVALID",
        )
        if issued_binding != binding:
            raise LiveShadowDispatchBrokerError("LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_MISMATCH")

        self._before_deadline(deadline)
        try:
            capability_hash = self._authority_registry.capability_token_sha256_for_bound_request(
                lineage=staged.request_ref.lineage,
                binding=issued_binding,
            )
        except EncryptedTransferError:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_CAPABILITY_DERIVATION_FAILED"
            ) from None
        if capability_hash != binding.capability_token_sha256:
            raise LiveShadowDispatchBrokerError("LIVE_SHADOW_NETWORK_DISPATCH_CAPABILITY_MISMATCH")

        # There is intentionally no deadline check after this call: once the
        # durable START may have committed, parsing and signing its exact result
        # must finish or the outcome is classified AMBIGUOUS.
        try:
            started = _rpc._start_network_dispatch_v2(
                organization_id=authorization.organization_id,
                jti=authorization.jti,
                authorization_hash=authorization.authorization_hash,
                binding_hash=binding.binding_hash,
                capability_token_sha256=capability_hash,
            )
        except _rpc.NetworkDispatchBrokerStartAmbiguous:
            raise LiveShadowDispatchBrokerAmbiguous(
                "LIVE_SHADOW_NETWORK_DISPATCH_START_AMBIGUOUS"
            ) from None
        except _rpc.NetworkDispatchBrokerRpcError:
            raise LiveShadowDispatchBrokerError(
                "LIVE_SHADOW_NETWORK_DISPATCH_START_REJECTED"
            ) from None

        try:
            committed_start = _exact_dto_from_rpc(
                CommittedNetworkDispatchStartV2,
                started.evidence,
                error_code="LIVE_SHADOW_NETWORK_DISPATCH_COMMITTED_START_INVALID",
            )
            started_binding = self._authority_registry.sign_committed_start(
                authorization=authorization,
                binding=binding,
                committed_start=committed_start,
            )
            return StartedNetworkDispatchRequestV2(
                staged_request=staged,
                started_binding=started_binding,
            )
        except LiveShadowDispatchBrokerError:
            raise LiveShadowDispatchBrokerAmbiguous(
                "LIVE_SHADOW_NETWORK_DISPATCH_POST_COMMIT_EVIDENCE_AMBIGUOUS"
            ) from None
        except (EncryptedTransferError, TypeError, ValueError):
            raise LiveShadowDispatchBrokerAmbiguous(
                "LIVE_SHADOW_NETWORK_DISPATCH_POST_COMMIT_EVIDENCE_AMBIGUOUS"
            ) from None


def build_live_shadow_dispatch_broker_v2(
    *,
    authority_registry: NetworkDispatchBrokerAuthorityRegistryV2,
    transfer: LedgerAuthorizedEncryptedSearchTransferV2,
    _monotonic_clock: Callable[[], float] = time.monotonic,
) -> _LiveShadowDispatchBrokerFacadeV2:
    """Build the one fixed facade; the private clock hook exists only for tests."""

    return _LiveShadowDispatchBrokerFacadeV2(
        authority_registry=authority_registry,
        transfer=transfer,
        monotonic_clock=_monotonic_clock,
    )


__all__ = [
    "LiveShadowDispatchBrokerAmbiguous",
    "LiveShadowDispatchBrokerError",
    "StartedNetworkDispatchRequestV2",
    "build_live_shadow_dispatch_broker_v2",
]
