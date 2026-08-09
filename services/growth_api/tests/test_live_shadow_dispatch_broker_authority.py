from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import traceback
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError

from market_research import live_shadow_dispatch_rpc as broker_rpc
from market_research import services
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
)

_ATTESTATION_AUTHORITY = broker_rpc._BrokerAttestationAuthority(
    installation_id=uuid4(),
    key_id="broker-attestation:test-key",
    key_epoch=1,
    key_version="v1",
    authority_manifest_hash="sha256:" + "9" * 64,
    migration_owner="showra",
    database_name="showra_growth",
    server_address="127.0.0.1",
    server_port=5432,
    hmac_secret=b"k" * 32,
)
_REAL_TRUSTED_AUTHORITY_LOADER = broker_rpc._try_trusted_broker_attestation_authority


@pytest.fixture(autouse=True)
def _fixed_attestation_authority(monkeypatch):
    monkeypatch.setattr(
        broker_rpc,
        "_try_trusted_broker_attestation_authority",
        lambda: (_ATTESTATION_AUTHORITY, None),
    )
    monkeypatch.setattr(broker_rpc.secrets, "token_hex", lambda _size: "ab" * 32)


def _attested_response(*, payload: dict, rpc_fqn: str, params) -> dict:
    challenge = params[-2]
    request_hash = params[-1]
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(", ", ": "), sort_keys=True)
    response_hash = "sha256:" + hashlib.sha256(payload_json.encode()).hexdigest()
    transcript = broker_rpc._attestation_transcript(
        (
            broker_rpc._BROKER_ATTESTATION_MANIFEST,
            broker_rpc._BROKER_ATTESTATION_MIGRATION,
            _ATTESTATION_AUTHORITY.migration_owner,
            _ATTESTATION_AUTHORITY.authority_manifest_hash,
            rpc_fqn,
            challenge,
            str(_ATTESTATION_AUTHORITY.installation_id),
            _ATTESTATION_AUTHORITY.key_id,
            str(_ATTESTATION_AUTHORITY.key_epoch),
            _ATTESTATION_AUTHORITY.key_version,
            request_hash,
            response_hash,
        )
    )
    return {
        "schema_version": broker_rpc._BROKER_ATTESTATION_MANIFEST,
        "migration_id": broker_rpc._BROKER_ATTESTATION_MIGRATION,
        "migration_owner": _ATTESTATION_AUTHORITY.migration_owner,
        "authority_manifest_hash": _ATTESTATION_AUTHORITY.authority_manifest_hash,
        "rpc_fqn": rpc_fqn,
        "installation_id": str(_ATTESTATION_AUTHORITY.installation_id),
        "key_id": _ATTESTATION_AUTHORITY.key_id,
        "key_epoch": _ATTESTATION_AUTHORITY.key_epoch,
        "key_version": _ATTESTATION_AUTHORITY.key_version,
        "challenge": challenge,
        "request_hash": request_hash,
        "response_hash": response_hash,
        "payload_json": payload_json,
        "attestation_hmac": "hmac-sha256:"
        + hmac.new(
            _ATTESTATION_AUTHORITY.hmac_secret,
            transcript,
            hashlib.sha256,
        ).hexdigest(),
    }


def test_domain_services_have_no_parallel_dispatch_authority_or_kdf() -> None:
    source = inspect.getsource(services)

    assert "ProductionSearchDispatchBrokerAuthorityV2" not in source
    assert "derive_capability" not in source
    assert not hasattr(services, "_claim_production_search_dispatch_authorization")
    assert not hasattr(services, "_issue_production_search_dispatch_envelope")
    assert not hasattr(services, "_start_production_search_network_dispatch")


def test_fixed_rpc_adapter_never_accepts_raw_capability_or_owner_fallback() -> None:
    claim = inspect.signature(broker_rpc._claim_network_dispatch_authorization_v2).parameters
    issue = inspect.signature(broker_rpc._issue_network_dispatch_envelope_v2).parameters
    start = inspect.signature(broker_rpc._start_network_dispatch_v2).parameters

    assert tuple(start) == (
        "organization_id",
        "jti",
        "authorization_hash",
        "binding_hash",
        "capability_token_sha256",
    )
    assert "raw_capability_token" not in start
    assert "capability_token_sha256" in issue
    assert {"signer_key_id", "signer_key_version", "signing_epoch"} <= set(claim)
    assert broker_rpc._BROKER_DATABASE_ALIAS == "live_shadow_broker"
    assert broker_rpc._BROKER_DATABASE_ROLE == "showra_growth_live_shadow_broker"
    assert broker_rpc._BROKER_DATABASE_SCHEMA == "growth_live_shadow_broker_v2"
    source = inspect.getsource(broker_rpc)
    assert source.count("SELECT growth_live_shadow_broker_v2.") == 3
    assert "SELECT public.growth_broker_" not in source
    assert not {
        "_claim_network_dispatch_authorization_v2",
        "_issue_network_dispatch_envelope_v2",
        "_start_network_dispatch_v2",
    }.intersection(broker_rpc.__all__)


def test_production_code_has_one_fixed_rpc_and_start_signing_facade() -> None:
    source_root = Path(__file__).parents[1]
    adapter_path = source_root / "market_research" / "live_shadow_dispatch_rpc.py"
    facade_path = source_root / "growth_runtime" / "live_shadow_dispatch_broker.py"
    transfer_path = source_root / "growth_runtime" / "live_shadow_encrypted_transfer.py"
    # production_pilot 是 demo 单机执行器形态：不走 Temporal facade，直接
    # 执行 broker 3 RPC（CLAIM→ISSUE→START），与 facade 是同一 RPC 面的
    # 两个执行形态（Temporal 形态经 facade 走同一 RPC）。
    pilot_path = source_root / "market_research" / "production_pilot.py"
    rpc_callers: set[Path] = set()
    signing_callers: set[Path] = set()
    for path in source_root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if "_claim_network_dispatch_authorization_v2(" in source:
            rpc_callers.add(path)
        if ".sign_committed_start(" in source:
            signing_callers.add(path)

    assert rpc_callers == {adapter_path, facade_path, pilot_path}
    assert signing_callers == {facade_path}
    assert "def sign_committed_start(" in transfer_path.read_text(encoding="utf-8")


def test_broker_connection_has_bounded_availability_timeouts() -> None:
    settings_source = (Path(__file__).parents[1] / "config" / "settings.py").read_text(
        encoding="utf-8"
    )

    for fragment in (
        '"CONN_MAX_AGE"] = 0',
        '"connect_timeout": 3',
        "statement_timeout=5000",
        "lock_timeout=2000",
        "transaction_timeout=8000",
        "idle_in_transaction_session_timeout=8000",
    ):
        assert fragment in settings_source


def test_fresh_growth_database_has_closed_connect_acl() -> None:
    repository_root = Path(__file__).parents[3]
    role_sql = (
        repository_root / "infra" / "docker" / "init" / "03-create-growth-mode-roles.sql"
    ).read_text(encoding="utf-8")

    assert (
        'REVOKE CONNECT, CREATE, TEMPORARY ON DATABASE :"growth_database_name" FROM PUBLIC;'
        in role_sql
    )
    assert 'GRANT CONNECT, TEMPORARY ON DATABASE :"growth_database_name" TO showra;' in role_sql
    for role in (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_network",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_broker",
    ):
        assert role in role_sql


class _DriverFailure(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("sensitive-driver-detail")
        self.sqlstate = sqlstate


class _FailingBrokerCursor:
    def __init__(self, *, sqlstate: str | None) -> None:
        self.sqlstate = sqlstate
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, sql, params=None) -> None:
        del params
        normalized = " ".join(str(sql).split())
        if normalized.startswith(
            "SELECT SESSION_USER::text, CURRENT_USER::text, current_database()::text"
        ):
            self._row = (
                "showra_growth_live_shadow_broker",
                "showra_growth_live_shadow_broker",
                _ATTESTATION_AUTHORITY.database_name,
                _ATTESTATION_AUTHORITY.server_address,
                _ATTESTATION_AUTHORITY.server_port,
            )
            return
        try:
            raise _DriverFailure(self.sqlstate)
        except _DriverFailure as error:
            raise DatabaseError("sensitive-database-detail") from error

    def fetchone(self):
        return self._row


class _FailingBrokerConnection:
    vendor = "postgresql"

    def __init__(self, *, sqlstate: str | None) -> None:
        self.sqlstate = sqlstate

    def cursor(self):
        return _FailingBrokerCursor(sqlstate=self.sqlstate)


class _SuccessfulStartCursor(_FailingBrokerCursor):
    def __init__(self, *, disposition: str) -> None:
        super().__init__(sqlstate=None)
        self.disposition = disposition

    def execute(self, sql, params=None) -> None:
        normalized = " ".join(str(sql).split())
        if normalized.startswith(
            "SELECT SESSION_USER::text, CURRENT_USER::text, current_database()::text"
        ):
            self._row = (
                "showra_growth_live_shadow_broker",
                "showra_growth_live_shadow_broker",
                _ATTESTATION_AUTHORITY.database_name,
                _ATTESTATION_AUTHORITY.server_address,
                _ATTESTATION_AUTHORITY.server_port,
            )
            return
        payload = {
            "disposition": self.disposition,
            "committed_start": {
                "schema_version": ("showra.growth.committed-network-dispatch-start.v2"),
                "state": "STARTED",
                "organization_id": str(uuid4()),
                "authorization_id": str(uuid4()),
                "authorization_hash": "sha256:" + "a" * 64,
                "binding_id": str(uuid4()),
                "binding_hash": "sha256:" + "b" * 64,
                "jti": str(uuid4()),
                "search_attempt_id": str(uuid4()),
                "operation_key": "live-search:operation",
                "network_worker_identity": "network-worker",
                "started_at": "2026-08-07T08:00:00+00:00",
                "expires_at": "2026-08-07T08:00:30+00:00",
                "signer_key_id": "broker-key",
                "signer_key_version": "v1",
                "signing_epoch": 1,
            },
        }
        self._row = (
            _attested_response(
                payload=payload,
                rpc_fqn=broker_rpc._BROKER_RPC_START,
                params=params,
            ),
        )


class _SuccessfulStartConnection:
    vendor = "postgresql"

    def __init__(self, *, disposition: str) -> None:
        self._cursor = _SuccessfulStartCursor(disposition=disposition)

    def cursor(self):
        return self._cursor


class _MalformedStartCursor(_SuccessfulStartCursor):
    def execute(self, sql, params=None) -> None:
        super().execute(sql, params)
        normalized = " ".join(str(sql).split())
        if not normalized.startswith(
            "SELECT SESSION_USER::text, CURRENT_USER::text, current_database()::text"
        ):
            self._row = (
                _attested_response(
                    payload={"disposition": "STARTED", "committed_start": {}},
                    rpc_fqn=broker_rpc._BROKER_RPC_START,
                    params=params,
                ),
            )


class _MalformedStartConnection:
    vendor = "postgresql"

    def cursor(self):
        return _MalformedStartCursor(disposition="STARTED")


class _TamperedStartCursor(_SuccessfulStartCursor):
    def __init__(self, *, mutation: str) -> None:
        super().__init__(disposition="STARTED")
        self.mutation = mutation

    def execute(self, sql, params=None) -> None:
        super().execute(sql, params)
        normalized = " ".join(str(sql).split())
        if normalized.startswith(
            "SELECT SESSION_USER::text, CURRENT_USER::text, current_database()::text"
        ):
            return
        document = dict(self._row[0])
        if self.mutation == "wrong_hmac":
            document["attestation_hmac"] = "hmac-sha256:" + "0" * 64
        elif self.mutation == "non_ascii_hmac":
            document["attestation_hmac"] = "hmac-sha256:" + "密" * 64
        elif self.mutation == "oversized_payload":
            document["payload_json"] = "x" * (broker_rpc._MAX_ATTESTED_PAYLOAD_BYTES + 1)
        else:  # pragma: no cover - the test owns the finite mutation set
            raise AssertionError(self.mutation)
        self._row = (document,)


class _TamperedStartConnection:
    vendor = "postgresql"

    def __init__(self, *, mutation: str) -> None:
        self._cursor = _TamperedStartCursor(mutation=mutation)

    def cursor(self):
        return self._cursor


class _MalformedTrustedAuthorityCursor:
    def __init__(self, secret: bytes) -> None:
        self.secret = secret

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, _sql) -> None:
        return None

    def fetchall(self):
        return [
            (
                "showra",
                "showra",
                "showra_growth",
                "127.0.0.1",
                5432,
                "not-a-uuid",
                "broker-attestation:bad-key",
                1,
                "v1",
                "sha256:" + "a" * 64,
                self.secret,
            )
        ]


class _MalformedTrustedAuthorityConnection:
    vendor = "postgresql"

    def __init__(self, secret: bytes) -> None:
        self._cursor = _MalformedTrustedAuthorityCursor(secret)

    def cursor(self):
        return self._cursor


def _assert_secret_absent_from_broker_exception_graph(
    error: BaseException,
    secret: bytes,
) -> None:
    canary = secret.decode("ascii")
    adapter_source = str(Path(broker_rpc.__file__).resolve())
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        assert canary not in str(current)
        assert canary not in repr(current)
        snapshot = traceback.TracebackException.from_exception(
            current,
            capture_locals=True,
        )
        for frame in snapshot.stack:
            if str(Path(frame.filename).resolve()) != adapter_source:
                continue
            assert canary not in str(frame.locals)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
        nested = getattr(current, "exceptions", ())
        pending.extend(item for item in nested if isinstance(item, BaseException))


@contextmanager
def _atomic_passthrough(**_kwargs):
    yield


@pytest.mark.parametrize("disposition", ["STARTED", "ALREADY_STARTED"])
def test_start_rpc_parses_exact_committed_evidence_wrapper(
    monkeypatch,
    disposition: str,
) -> None:
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        lambda: _SuccessfulStartConnection(disposition=disposition),
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)

    result = broker_rpc._start_network_dispatch_v2(
        organization_id=uuid4(),
        jti=uuid4(),
        authorization_hash="sha256:" + "a" * 64,
        binding_hash="sha256:" + "b" * 64,
        capability_token_sha256="sha256:" + "c" * 64,
    )

    assert result.disposition == disposition
    assert result.evidence["state"] == "STARTED"
    assert len(result.evidence) == 16


@pytest.mark.parametrize("sqlstate", [None, "40001", "40003"])
def test_start_commit_response_loss_and_transaction_ambiguity_fail_closed(
    monkeypatch,
    sqlstate: str | None,
) -> None:
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        lambda: _FailingBrokerConnection(sqlstate=sqlstate),
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)

    with pytest.raises(
        broker_rpc.NetworkDispatchBrokerStartAmbiguous,
        match="LIVE_SHADOW_NETWORK_DISPATCH_START_AMBIGUOUS",
    ) as raised:
        broker_rpc._start_network_dispatch_v2(
            organization_id=uuid4(),
            jti=uuid4(),
            authorization_hash="sha256:" + "a" * 64,
            binding_hash="sha256:" + "b" * 64,
            capability_token_sha256="sha256:" + "c" * 64,
        )
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert "sensitive" not in str(raised.value)


def test_start_committed_but_malformed_result_is_ambiguous(monkeypatch) -> None:
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        _MalformedStartConnection,
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)

    with pytest.raises(
        broker_rpc.NetworkDispatchBrokerStartAmbiguous,
        match="LIVE_SHADOW_NETWORK_DISPATCH_START_RESULT_AMBIGUOUS",
    ) as raised:
        broker_rpc._start_network_dispatch_v2(
            organization_id=uuid4(),
            jti=uuid4(),
            authorization_hash="sha256:" + "a" * 64,
            binding_hash="sha256:" + "b" * 64,
            capability_token_sha256="sha256:" + "c" * 64,
        )
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize(
    "mutation",
    ["wrong_hmac", "non_ascii_hmac", "oversized_payload"],
)
def test_start_attestation_tampering_is_ambiguous_bounded_and_secret_safe(
    monkeypatch,
    mutation: str,
) -> None:
    secret = b"broker-hmac-secret-canary-000001"
    authority = broker_rpc._BrokerAttestationAuthority(
        installation_id=_ATTESTATION_AUTHORITY.installation_id,
        key_id=_ATTESTATION_AUTHORITY.key_id,
        key_epoch=_ATTESTATION_AUTHORITY.key_epoch,
        key_version=_ATTESTATION_AUTHORITY.key_version,
        authority_manifest_hash=_ATTESTATION_AUTHORITY.authority_manifest_hash,
        migration_owner=_ATTESTATION_AUTHORITY.migration_owner,
        database_name=_ATTESTATION_AUTHORITY.database_name,
        server_address=_ATTESTATION_AUTHORITY.server_address,
        server_port=_ATTESTATION_AUTHORITY.server_port,
        hmac_secret=secret,
    )
    monkeypatch.setitem(globals(), "_ATTESTATION_AUTHORITY", authority)
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        lambda: _TamperedStartConnection(mutation=mutation),
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)

    with pytest.raises(
        broker_rpc.NetworkDispatchBrokerStartAmbiguous,
        match="LIVE_SHADOW_NETWORK_DISPATCH_START_RESULT_AMBIGUOUS",
    ) as raised:
        broker_rpc._start_network_dispatch_v2(
            organization_id=uuid4(),
            jti=uuid4(),
            authorization_hash="sha256:" + "a" * 64,
            binding_hash="sha256:" + "b" * 64,
            capability_token_sha256="sha256:" + "c" * 64,
        )

    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    _assert_secret_absent_from_broker_exception_graph(raised.value, secret)


def test_malformed_trusted_key_row_is_rejected_without_traceback_secret(
    monkeypatch,
) -> None:
    secret = b"broker-hmac-secret-canary-000001"
    monkeypatch.setattr(
        broker_rpc,
        "_try_trusted_broker_attestation_authority",
        _REAL_TRUSTED_AUTHORITY_LOADER,
    )
    monkeypatch.setattr(
        broker_rpc,
        "connections",
        {"default": _MalformedTrustedAuthorityConnection(secret)},
    )

    with pytest.raises(
        broker_rpc.NetworkDispatchBrokerRpcError,
        match="LIVE_SHADOW_NETWORK_DISPATCH_START_REJECTED",
    ) as raised:
        broker_rpc._start_network_dispatch_v2(
            organization_id=uuid4(),
            jti=uuid4(),
            authorization_hash="sha256:" + "a" * 64,
            binding_hash="sha256:" + "b" * 64,
            capability_token_sha256="sha256:" + "c" * 64,
        )

    assert type(raised.value) is broker_rpc.NetworkDispatchBrokerRpcError
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    _assert_secret_absent_from_broker_exception_graph(raised.value, secret)


def test_start_explicit_server_rejection_is_sanitized(monkeypatch) -> None:
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        lambda: _FailingBrokerConnection(sqlstate="23514"),
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)

    with pytest.raises(broker_rpc.NetworkDispatchBrokerRpcError) as raised:
        broker_rpc._start_network_dispatch_v2(
            organization_id=uuid4(),
            jti=uuid4(),
            authorization_hash="sha256:" + "a" * 64,
            binding_hash="sha256:" + "b" * 64,
            capability_token_sha256="sha256:" + "c" * 64,
        )
    assert type(raised.value) is broker_rpc.NetworkDispatchBrokerRpcError
    assert str(raised.value) == "LIVE_SHADOW_NETWORK_DISPATCH_START_REJECTED"
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_claim_and_issue_database_failures_are_sanitized(monkeypatch) -> None:
    monkeypatch.setattr(
        broker_rpc,
        "_broker_connection",
        lambda: _FailingBrokerConnection(sqlstate=None),
    )
    monkeypatch.setattr(broker_rpc.transaction, "atomic", _atomic_passthrough)
    now = datetime.now(UTC)
    cases = (
        (
            broker_rpc._claim_network_dispatch_authorization_v2,
            {
                "organization_id": uuid4(),
                "operation_key": "live-search:operation",
                "ledger_worker_identity": "ledger-worker",
                "signer_key_id": "broker-key",
                "signer_key_version": "v1",
                "signing_epoch": 1,
                "network_worker_identity": "network-worker",
                "temporal_namespace": "live-shadow",
                "temporal_workflow_id": "workflow",
                "temporal_workflow_run_id": "run",
                "temporal_activity_id": "activity",
                "temporal_activity_attempt": 1,
                "temporal_scheduled_at": now,
                "ttl_seconds": 30,
            },
            "LIVE_SHADOW_NETWORK_DISPATCH_CLAIM_REJECTED",
        ),
        (
            broker_rpc._issue_network_dispatch_envelope_v2,
            {
                "organization_id": uuid4(),
                "authorization_id": uuid4(),
                "binding_id": uuid4(),
                "request_object_ref": "transfer-object:" + "a" * 64,
                "request_object_hash": "sha256:" + "b" * 64,
                "request_plaintext_hash": "sha256:" + "c" * 64,
                "request_lineage_hash": "sha256:" + "d" * 64,
                "capability_token_sha256": "sha256:" + "e" * 64,
                "binding_hash": "sha256:" + "f" * 64,
                "signature_b64": "A" * 86 + "==",
            },
            "LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_REJECTED",
        ),
    )
    for call, kwargs, error_code in cases:
        with pytest.raises(broker_rpc.NetworkDispatchBrokerRpcError) as raised:
            call(**kwargs)
        assert type(raised.value) is broker_rpc.NetworkDispatchBrokerRpcError
        assert str(raised.value) == error_code
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None


def test_legacy_production_begin_is_unconditionally_hard_blocked() -> None:
    with pytest.raises(
        MarketResearchConflict,
        match="LEGACY_PRODUCTION_SEARCH_START_HARD_BLOCKED_USE_V2",
    ):
        services.begin_production_search_attempt(
            organization_id=uuid4(),
            operation_key="ignored",
            network_worker_identity="ignored",
        )


class _ClockCursor:
    def __init__(self, *, role: str, now: datetime) -> None:
        self.role = role
        self.now = now
        self.statements: list[str] = []
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, sql, params=None) -> None:
        del params
        normalized = " ".join(str(sql).split())
        self.statements.append(normalized)
        if normalized == "SELECT current_user":
            self._row = (self.role,)
        elif (
            "growth_live_shadow_operation_context" in normalized
            or "growth_live_shadow_monotonic_now" in normalized
        ):
            self._row = (self.now,)
        elif normalized == "SELECT current_user, session_user":
            self._row = (self.role, self.role)
        else:  # pragma: no cover - a new authority query must be reviewed
            raise AssertionError(normalized)

    def fetchone(self):
        return self._row


class _ClockConnection:
    vendor = "postgresql"

    def __init__(self, cursor: _ClockCursor) -> None:
        self._cursor = cursor

    def cursor(self) -> _ClockCursor:
        return self._cursor


def test_ledger_database_now_reuses_frozen_scope_clock(monkeypatch) -> None:
    frozen = datetime(2026, 8, 7, 8, 0, tzinfo=UTC)
    cursor = _ClockCursor(role=services.LIVE_SHADOW_LEDGER_DB_ROLE, now=frozen)
    monkeypatch.setattr(services, "connection", _ClockConnection(cursor))

    assert services._database_now() == frozen
    assert any("growth_live_shadow_operation_context" in sql for sql in cursor.statements)
    assert not any("growth_live_shadow_monotonic_now" in sql for sql in cursor.statements)


@pytest.mark.parametrize(
    ("current_user", "session_user", "allowed"),
    [
        ("showra_growth_live_shadow_broker", "showra_growth_live_shadow_broker", True),
        ("showra_growth_live_shadow_ledger", "showra_growth_live_shadow_ledger", False),
        ("showra_growth_live_shadow_broker", "showra", False),
    ],
)
def test_control_plane_identity_is_an_exact_direct_login_allowlist(
    monkeypatch,
    current_user: str,
    session_user: str,
    allowed: bool,
) -> None:
    class _IdentityCursor(_ClockCursor):
        def execute(self, sql, params=None) -> None:
            del params
            normalized = " ".join(str(sql).split())
            self.statements.append(normalized)
            if normalized != "SELECT current_user, session_user":
                raise AssertionError(normalized)
            self._row = (current_user, session_user)

    cursor = _IdentityCursor(role=current_user, now=datetime.now(UTC))
    monkeypatch.setattr(services, "connection", _ClockConnection(cursor))
    monkeypatch.setattr(
        services.settings,
        "GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE",
        "showra_growth_live_shadow_broker",
    )

    if allowed:
        services._assert_tenant_capability_control_plane_identity()
    else:
        with pytest.raises(MarketResearchScopeError):
            services._assert_tenant_capability_control_plane_identity()
