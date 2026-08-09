"""Fixed PostgreSQL RPC adapter for the LIVE Shadow network-dispatch broker.

This module deliberately knows nothing about encrypted-transfer DTOs or key
material.  The Growth runtime owns the immutable authority registry and passes
only canonical scalar fields/hashes to these three RPCs.  The dedicated broker
database alias never falls back to the owner-backed default connection.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connections, transaction

_BROKER_DATABASE_ALIAS = "live_shadow_broker"
_BROKER_DATABASE_ROLE = "showra_growth_live_shadow_broker"
_BROKER_DATABASE_SCHEMA = "growth_live_shadow_broker_v2"
_BROKER_ATTESTATION_KEY_TABLE = "public.growth_live_shadow_broker_attestation_key_v1"
_BROKER_ATTESTATION_MANIFEST = "showra.growth.live-shadow-broker-attestation.v1"
_BROKER_ATTESTATION_MIGRATION = "market_research.0012_live_shadow_exact_operation_fence"
_BROKER_RPC_CLAIM = "growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2"
_BROKER_RPC_ISSUE = "growth_live_shadow_broker_v2.growth_broker_issue_network_dispatch_envelope_v2"
_BROKER_RPC_START = "growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2"
_ATTESTED_RESPONSE_KEYS = frozenset(
    {
        "schema_version",
        "migration_id",
        "migration_owner",
        "authority_manifest_hash",
        "rpc_fqn",
        "installation_id",
        "key_id",
        "key_epoch",
        "key_version",
        "challenge",
        "request_hash",
        "response_hash",
        "payload_json",
        "attestation_hmac",
    }
)
_MAX_ATTESTATION_FIELD_BYTES = 512
_MAX_ATTESTED_PAYLOAD_BYTES = 1_048_576
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HMAC_SHA256_RE = re.compile(r"^hmac-sha256:[0-9a-f]{64}$")
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_KEY_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class NetworkDispatchBrokerRpcError(RuntimeError):
    """Fail-closed broker-RPC configuration or result error."""


class NetworkDispatchBrokerStartAmbiguous(NetworkDispatchBrokerRpcError):
    """The durable START may already have committed; Provider I/O must not retry."""


_START_DEFINITELY_REJECTED_SQLSTATES = frozenset(
    {
        "22023",  # invalid_parameter_value
        "23514",  # check_violation / explicit frozen-lineage rejection
        "28000",  # invalid_authorization_specification
        "42501",  # insufficient_privilege
        "57014",  # query_canceled before transaction commit
        "P0002",  # no_data_found from SELECT INTO STRICT
        "P0003",  # too_many_rows from SELECT INTO STRICT
    }
)


@dataclass(frozen=True, slots=True)
class _BrokerAttestationAuthority:
    installation_id: UUID
    key_id: str
    key_epoch: int
    key_version: str
    authority_manifest_hash: str
    migration_owner: str
    database_name: str
    server_address: str
    server_port: int
    hmac_secret: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class _ContainedAttestedRpcResult:
    payload: Mapping[str, Any] | None = None
    failure_kind: str | None = None
    sqlstate: str | None = None


@dataclass(frozen=True, slots=True)
class ClaimedNetworkDispatchAuthorizationRpcV2:
    state: str
    authorization: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class IssuedNetworkDispatchEnvelopeRpcV2:
    state: str
    binding: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class StartedNetworkDispatchRpcV2:
    disposition: str
    evidence: Mapping[str, Any]


def _configured_database_endpoint(config: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(config.get("NAME") or ""),
        str(config.get("HOST") or "").strip().lower(),
        str(config.get("PORT") or "5432"),
    )


def _try_trusted_broker_attestation_authority() -> tuple[
    _BrokerAttestationAuthority | None, str | None
]:
    default = None
    rows: list[tuple[object, ...]] = []
    raw_secret: object = None
    secret = b""
    authority: _BrokerAttestationAuthority | None = None
    error_code: str | None = None
    try:
        default = connections["default"]
        if default.vendor != "postgresql":
            error_code = "LIVE_SHADOW_BROKER_TRUSTED_DATABASE_REQUIRED"
        else:
            with default.cursor() as cursor:
                cursor.execute(
                    "SELECT SESSION_USER::text, CURRENT_USER::text, "
                    "current_database()::text, "
                    "coalesce(inet_server_addr()::text, 'unix'), "
                    "coalesce(inet_server_port(), 0), installation_id, key_id, key_epoch, "
                    "key_version, authority_manifest_hash, hmac_secret "
                    f"FROM {_BROKER_ATTESTATION_KEY_TABLE} "
                    "WHERE signing_not_before <= clock_timestamp() "
                    "AND signing_not_after > clock_timestamp() "
                    "AND verification_not_after > clock_timestamp() "
                    "ORDER BY key_epoch DESC"
                )
                rows = cursor.fetchall()
            if len(rows) != 1 or len(rows[0]) != 11:
                error_code = "LIVE_SHADOW_BROKER_ATTESTATION_AUTHORITY_INVALID"
            else:
                (
                    session_user,
                    current_user,
                    database_name,
                    server_address,
                    server_port,
                    installation_id,
                    key_id,
                    key_epoch,
                    key_version,
                    authority_manifest_hash,
                    raw_secret,
                ) = rows[0]
                secret = bytes(raw_secret)
                authority = _BrokerAttestationAuthority(
                    installation_id=UUID(str(installation_id)),
                    key_id=str(key_id),
                    key_epoch=int(key_epoch),
                    key_version=str(key_version),
                    authority_manifest_hash=str(authority_manifest_hash),
                    migration_owner=str(current_user),
                    database_name=str(database_name),
                    server_address=str(server_address),
                    server_port=int(server_port),
                    hmac_secret=secret,
                )
                if (
                    str(session_user) != authority.migration_owner
                    or authority.key_epoch < 1
                    or len(authority.hmac_secret) != 32
                    or _SHA256_RE.fullmatch(authority.authority_manifest_hash) is None
                    or _KEY_ID_RE.fullmatch(authority.key_id) is None
                    or _KEY_VERSION_RE.fullmatch(authority.key_version) is None
                    or not 1 <= len(authority.migration_owner.encode("utf-8")) <= 63
                    or not 1 <= len(authority.database_name.encode("utf-8")) <= 63
                    or not 1 <= len(authority.server_address.encode("utf-8")) <= 128
                    or not 0 <= authority.server_port <= 65_535
                ):
                    authority = None
                    error_code = "LIVE_SHADOW_BROKER_ATTESTATION_AUTHORITY_INVALID"
    except DatabaseError:
        authority = None
        error_code = "LIVE_SHADOW_BROKER_ATTESTATION_AUTHORITY_UNAVAILABLE"
    except Exception:
        authority = None
        error_code = "LIVE_SHADOW_BROKER_ATTESTATION_AUTHORITY_INVALID"
    rows.clear()
    raw_secret = None
    secret = b""
    default = None
    if authority is None:
        return None, error_code or "LIVE_SHADOW_BROKER_ATTESTATION_AUTHORITY_INVALID"
    return authority, None


def _broker_connection():
    if _BROKER_DATABASE_ALIAS not in settings.DATABASES:
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_DATABASE_URL_REQUIRED")
    if _configured_database_endpoint(settings.DATABASES["default"]) != (
        _configured_database_endpoint(settings.DATABASES[_BROKER_DATABASE_ALIAS])
    ):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_DATABASE_ENDPOINT_MISMATCH")
    broker = connections[_BROKER_DATABASE_ALIAS]
    if broker.vendor != "postgresql":
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_REQUIRES_POSTGRESQL")
    return broker


def _assert_direct_broker_login(cursor, authority: _BrokerAttestationAuthority) -> None:
    cursor.execute(
        "SELECT SESSION_USER::text, CURRENT_USER::text, current_database()::text, "
        "coalesce(inet_server_addr()::text, 'unix'), coalesce(inet_server_port(), 0)"
    )
    row = cursor.fetchone()
    if row != (
        _BROKER_DATABASE_ROLE,
        _BROKER_DATABASE_ROLE,
        authority.database_name,
        authority.server_address,
        authority.server_port,
    ):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_DIRECT_LOGIN_REQUIRED")


def _canonical_request_value(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_REQUEST_INVALID")
        return value.astimezone(UTC).isoformat()
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_REQUEST_INVALID")


def _canonical_rpc_request_hash(*, rpc_fqn: str, arguments: Mapping[str, object]) -> str:
    document = {
        "arguments": {key: _canonical_request_value(value) for key, value in arguments.items()},
        "rpc_fqn": rpc_fqn,
        "schema_version": "showra.growth.live-shadow-broker-request.v1",
    }
    try:
        payload = json.dumps(
            document,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_REQUEST_INVALID") from None
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _attestation_transcript(fields: tuple[str, ...]) -> bytes:
    return "".join(f"{len(value.encode('utf-8'))}:{value}" for value in fields).encode("utf-8")


def _try_verify_attested_rpc_response(
    value: object,
    *,
    authority: _BrokerAttestationAuthority,
    rpc_fqn: str,
    challenge: str,
    request_hash: str,
) -> tuple[dict[str, Any] | None, str | None]:
    document: dict[str, Any] = {}
    expected_identity: dict[str, object] = {}
    payload_document: dict[str, Any] | None = None
    payload_bytes = b""
    transcript = b""
    calculated_hmac = ""
    error_code: str | None = None
    try:
        # broker RPC 返回 jsonb；psycopg3 未注册 jsonb loader 时 raw cursor
        # 拿到的是 JSON 文本（str），解析为 Mapping 后再做键集/哈希校验。
        if isinstance(value, str):
            parsed = json.loads(value)
            if not isinstance(parsed, Mapping):
                raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
            value = parsed
        document = _rpc_document(value, expected_keys=_ATTESTED_RESPONSE_KEYS)
        string_fields = tuple(key for key in _ATTESTED_RESPONSE_KEYS if key != "key_epoch")
        if (
            any(
                not isinstance(document.get(key), str)
                or len(document[key]) > _MAX_ATTESTED_PAYLOAD_BYTES
                for key in string_fields
            )
            or type(document.get("key_epoch")) is not int
        ):
            error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
        else:
            payload_json = document["payload_json"]
            for key in string_fields:
                if key == "payload_json":
                    continue
                encoded = document[key].encode("utf-8")
                if len(encoded) > _MAX_ATTESTATION_FIELD_BYTES:
                    error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
                    break
            if error_code is None:
                payload_bytes = payload_json.encode("utf-8")
                if len(payload_bytes) > _MAX_ATTESTED_PAYLOAD_BYTES:
                    error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
            response_hash = document["response_hash"]
            attestation_hmac = document["attestation_hmac"]
            if error_code is None and (
                _SHA256_RE.fullmatch(response_hash) is None
                or _HMAC_SHA256_RE.fullmatch(attestation_hmac) is None
            ):
                error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
            expected_identity = {
                "schema_version": _BROKER_ATTESTATION_MANIFEST,
                "migration_id": _BROKER_ATTESTATION_MIGRATION,
                "migration_owner": authority.migration_owner,
                "authority_manifest_hash": authority.authority_manifest_hash,
                "rpc_fqn": rpc_fqn,
                "installation_id": str(authority.installation_id),
                "key_id": authority.key_id,
                "key_epoch": authority.key_epoch,
                "key_version": authority.key_version,
                "challenge": challenge,
                "request_hash": request_hash,
            }
            if error_code is None and any(
                document.get(key) != expected for key, expected in expected_identity.items()
            ):
                error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
            if error_code is None:
                calculated_response_hash = "sha256:" + hashlib.sha256(payload_bytes).hexdigest()
                transcript = _attestation_transcript(
                    (
                        _BROKER_ATTESTATION_MANIFEST,
                        _BROKER_ATTESTATION_MIGRATION,
                        authority.migration_owner,
                        authority.authority_manifest_hash,
                        rpc_fqn,
                        challenge,
                        str(authority.installation_id),
                        authority.key_id,
                        str(authority.key_epoch),
                        authority.key_version,
                        request_hash,
                        calculated_response_hash,
                    )
                )
                calculated_hmac = (
                    "hmac-sha256:"
                    + hmac.new(
                        authority.hmac_secret,
                        transcript,
                        hashlib.sha256,
                    ).hexdigest()
                )
                if not hmac.compare_digest(
                    response_hash, calculated_response_hash
                ) or not hmac.compare_digest(attestation_hmac, calculated_hmac):
                    error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
            if error_code is None:
                payload = json.loads(payload_json)
                if isinstance(payload, Mapping):
                    payload_document = dict(payload)
                else:
                    error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
    except Exception:
        payload_document = None
        error_code = "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
    document.clear()
    expected_identity.clear()
    payload_bytes = b""
    transcript = b""
    calculated_hmac = ""
    authority = None  # type: ignore[assignment]
    value = None
    if error_code is not None or payload_document is None:
        payload_document = None
        return None, error_code or "LIVE_SHADOW_BROKER_RPC_ATTESTATION_INVALID"
    return payload_document, None


def _rpc_document(value: object, *, expected_keys: frozenset[str]) -> dict[str, Any]:
    if (
        not isinstance(value, Mapping)
        or len(value) != len(expected_keys)
        or frozenset(value) != expected_keys
    ):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
    return dict(value)


def _database_error_sqlstate(error: DatabaseError) -> str | None:
    for candidate in (error, error.__cause__):
        for attribute in ("sqlstate", "pgcode"):
            value = getattr(candidate, attribute, None)
            if isinstance(value, str) and value:
                return value
    return None


def _try_execute_attested_rpc(
    *,
    rpc_fqn: str,
    request_arguments: Mapping[str, object],
    execute: Callable[[_BrokerAttestationAuthority, str, str, object], object],
) -> _ContainedAttestedRpcResult:
    authority: _BrokerAttestationAuthority | None = None
    broker = None
    row: object = None
    payload: dict[str, Any] | None = None
    sqlstate: str | None = None
    failure_kind: str | None = None
    committed_response = False
    challenge = ""
    request_hash = ""
    try:
        request_hash = _canonical_rpc_request_hash(
            rpc_fqn=rpc_fqn,
            arguments=request_arguments,
        )
        challenge = secrets.token_hex(32)
        authority, authority_error = _try_trusted_broker_attestation_authority()
        if authority is None or authority_error is not None:
            failure_kind = "PRECOMMIT_INVALID"
        else:
            broker = _broker_connection()
            with (
                transaction.atomic(using=_BROKER_DATABASE_ALIAS, durable=True),
                broker.cursor() as cursor,
            ):
                _assert_direct_broker_login(cursor, authority)
                row = execute(authority, challenge, request_hash, cursor)
            committed_response = True
            payload, verification_error = _try_verify_attested_rpc_response(
                row,
                authority=authority,
                rpc_fqn=rpc_fqn,
                challenge=challenge,
                request_hash=request_hash,
            )
            if verification_error is not None or payload is None:
                failure_kind = "POSTCOMMIT_INVALID"
    except DatabaseError as caught:
        sqlstate = _database_error_sqlstate(caught)
        failure_kind = "DATABASE_ERROR"
    except Exception:
        failure_kind = "POSTCOMMIT_INVALID" if committed_response else "PRECOMMIT_INVALID"
    authority = None
    broker = None
    row = None
    execute = None  # type: ignore[assignment]
    challenge = ""
    request_hash = ""
    if failure_kind is not None or payload is None:
        payload = None
        return _ContainedAttestedRpcResult(
            failure_kind=failure_kind or "PRECOMMIT_INVALID",
            sqlstate=sqlstate,
        )
    return _ContainedAttestedRpcResult(payload=payload)


def _claim_network_dispatch_authorization_v2(
    *,
    organization_id: UUID,
    operation_key: str,
    ledger_worker_identity: str,
    signer_key_id: str,
    signer_key_version: str,
    signing_epoch: int,
    network_worker_identity: str,
    temporal_namespace: str,
    temporal_workflow_id: str,
    temporal_workflow_run_id: str,
    temporal_activity_id: str,
    temporal_activity_attempt: int,
    temporal_scheduled_at: datetime,
    ttl_seconds: int,
) -> ClaimedNetworkDispatchAuthorizationRpcV2:
    request_arguments = {
        "organization_id": organization_id,
        "operation_key": operation_key,
        "ledger_worker_identity": ledger_worker_identity,
        "signer_key_id": signer_key_id,
        "signer_key_version": signer_key_version,
        "signing_epoch": signing_epoch,
        "network_worker_identity": network_worker_identity,
        "temporal_namespace": temporal_namespace,
        "temporal_workflow_id": temporal_workflow_id,
        "temporal_workflow_run_id": temporal_workflow_run_id,
        "temporal_activity_id": temporal_activity_id,
        "temporal_activity_attempt": temporal_activity_attempt,
        "temporal_scheduled_at": temporal_scheduled_at,
        "ttl_seconds": ttl_seconds,
    }

    def execute(authority, challenge, request_hash, cursor):
        cursor.execute(
            "SELECT growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2("
            "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s, %s)",
            [
                organization_id,
                operation_key,
                ledger_worker_identity,
                signer_key_id,
                signer_key_version,
                signing_epoch,
                network_worker_identity,
                temporal_namespace,
                temporal_workflow_id,
                temporal_workflow_run_id,
                temporal_activity_id,
                temporal_activity_attempt,
                temporal_scheduled_at,
                ttl_seconds,
                authority.installation_id,
                authority.key_id,
                authority.key_epoch,
                authority.key_version,
                challenge,
                request_hash,
            ],
        )
        row = cursor.fetchone()
        return row[0] if row and len(row) == 1 else None

    contained = _try_execute_attested_rpc(
        rpc_fqn=_BROKER_RPC_CLAIM,
        request_arguments=request_arguments,
        execute=execute,
    )
    if contained.failure_kind is not None or contained.payload is None:
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_NETWORK_DISPATCH_CLAIM_REJECTED") from None
    document = _rpc_document(
        contained.payload,
        expected_keys=frozenset({"state", "authorization"}),
    )
    if document["state"] not in {"CLAIMED", "ALREADY_CLAIMED"} or not isinstance(
        document["authorization"], Mapping
    ):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
    return ClaimedNetworkDispatchAuthorizationRpcV2(
        state=document["state"],
        authorization=dict(document["authorization"]),
    )


def _issue_network_dispatch_envelope_v2(
    *,
    organization_id: UUID,
    authorization_id: UUID,
    binding_id: UUID,
    request_object_ref: str,
    request_object_hash: str,
    request_plaintext_hash: str,
    request_lineage_hash: str,
    capability_token_sha256: str,
    binding_hash: str,
    signature_b64: str,
) -> IssuedNetworkDispatchEnvelopeRpcV2:
    request_arguments = {
        "organization_id": organization_id,
        "authorization_id": authorization_id,
        "binding_id": binding_id,
        "request_object_ref": request_object_ref,
        "request_object_hash": request_object_hash,
        "request_plaintext_hash": request_plaintext_hash,
        "request_lineage_hash": request_lineage_hash,
        "capability_token_sha256": capability_token_sha256,
        "binding_hash": binding_hash,
        "signature_b64": signature_b64,
    }

    def execute(authority, challenge, request_hash, cursor):
        cursor.execute(
            "SELECT growth_live_shadow_broker_v2."
            "growth_broker_issue_network_dispatch_envelope_v2("
            "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s, %s)",
            [
                organization_id,
                authorization_id,
                binding_id,
                request_object_ref,
                request_object_hash,
                request_plaintext_hash,
                request_lineage_hash,
                capability_token_sha256,
                binding_hash,
                signature_b64,
                authority.installation_id,
                authority.key_id,
                authority.key_epoch,
                authority.key_version,
                challenge,
                request_hash,
            ],
        )
        row = cursor.fetchone()
        return row[0] if row and len(row) == 1 else None

    contained = _try_execute_attested_rpc(
        rpc_fqn=_BROKER_RPC_ISSUE,
        request_arguments=request_arguments,
        execute=execute,
    )
    if contained.failure_kind is not None or contained.payload is None:
        raise NetworkDispatchBrokerRpcError(
            "LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_REJECTED"
        ) from None
    document = _rpc_document(
        contained.payload,
        expected_keys=frozenset({"state", "binding"}),
    )
    if document["state"] not in {"ISSUED", "ALREADY_ISSUED"} or not isinstance(
        document["binding"], Mapping
    ):
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
    return IssuedNetworkDispatchEnvelopeRpcV2(
        state=document["state"],
        binding=dict(document["binding"]),
    )


def _start_network_dispatch_v2(
    *,
    organization_id: UUID,
    jti: UUID,
    authorization_hash: str,
    binding_hash: str,
    capability_token_sha256: str,
) -> StartedNetworkDispatchRpcV2:
    """Commit START using hashes only; raw capability bytes never enter PostgreSQL."""

    request_arguments = {
        "organization_id": organization_id,
        "jti": jti,
        "authorization_hash": authorization_hash,
        "binding_hash": binding_hash,
        "capability_token_sha256": capability_token_sha256,
    }

    def execute(authority, challenge, request_hash, cursor):
        cursor.execute(
            "SELECT growth_live_shadow_broker_v2."
            "growth_broker_start_network_dispatch_v2("
            "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [
                organization_id,
                jti,
                authorization_hash,
                binding_hash,
                capability_token_sha256,
                authority.installation_id,
                authority.key_id,
                authority.key_epoch,
                authority.key_version,
                challenge,
                request_hash,
            ],
        )
        row = cursor.fetchone()
        return row[0] if row and len(row) == 1 else None

    contained = _try_execute_attested_rpc(
        rpc_fqn=_BROKER_RPC_START,
        request_arguments=request_arguments,
        execute=execute,
    )
    if contained.failure_kind == "DATABASE_ERROR":
        if contained.sqlstate in _START_DEFINITELY_REJECTED_SQLSTATES:
            # 消息只保留 reason code（sanitize 契约：不向外泄露 DB 内部
            # sqlstate 细节）；sqlstate 仅用于判定 DEFINITELY-REJECTED。
            raise NetworkDispatchBrokerRpcError(
                "LIVE_SHADOW_NETWORK_DISPATCH_START_REJECTED"
            ) from None
        # Includes SQLSTATE 40001/40003, connection loss, and any failure while
        # leaving the durable transaction.  The commit outcome is not safely
        # knowable, so no caller may issue Provider I/O or retry START.
        raise NetworkDispatchBrokerStartAmbiguous(
            "LIVE_SHADOW_NETWORK_DISPATCH_START_AMBIGUOUS"
        ) from None
    if contained.failure_kind == "POSTCOMMIT_INVALID":
        raise NetworkDispatchBrokerStartAmbiguous(
            "LIVE_SHADOW_NETWORK_DISPATCH_START_RESULT_AMBIGUOUS"
        ) from None
    if contained.failure_kind is not None or contained.payload is None:
        raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_NETWORK_DISPATCH_START_REJECTED") from None
    result_invalid = False
    try:
        document = _rpc_document(
            contained.payload,
            expected_keys=frozenset({"disposition", "committed_start"}),
        )
        if document["disposition"] not in {"STARTED", "ALREADY_STARTED"}:
            raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
        evidence = _rpc_document(
            document["committed_start"],
            expected_keys=frozenset(
                {
                    "schema_version",
                    "state",
                    "organization_id",
                    "authorization_id",
                    "authorization_hash",
                    "binding_id",
                    "binding_hash",
                    "jti",
                    "search_attempt_id",
                    "operation_key",
                    "network_worker_identity",
                    "started_at",
                    "expires_at",
                    "signer_key_id",
                    "signer_key_version",
                    "signing_epoch",
                }
            ),
        )
        if evidence["state"] != "STARTED":
            raise NetworkDispatchBrokerRpcError("LIVE_SHADOW_BROKER_RPC_RESULT_INVALID")
    except Exception:
        result_invalid = True
    if result_invalid:
        # The transaction context exited successfully.  START may therefore be
        # durable even if the returned document is malformed; callers must not
        # treat this as a safe rejection or retry Provider I/O.
        raise NetworkDispatchBrokerStartAmbiguous(
            "LIVE_SHADOW_NETWORK_DISPATCH_START_RESULT_AMBIGUOUS"
        ) from None
    return StartedNetworkDispatchRpcV2(
        disposition=document["disposition"],
        evidence=evidence,
    )


__all__ = [
    "ClaimedNetworkDispatchAuthorizationRpcV2",
    "IssuedNetworkDispatchEnvelopeRpcV2",
    "NetworkDispatchBrokerRpcError",
    "NetworkDispatchBrokerStartAmbiguous",
    "StartedNetworkDispatchRpcV2",
]
