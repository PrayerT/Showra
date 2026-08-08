from __future__ import annotations

import inspect
from dataclasses import dataclass

import pytest

from growth_runtime import live_shadow_dispatch_broker as facade_module
from growth_runtime.live_shadow_dispatch_broker import (
    LiveShadowDispatchBrokerAmbiguous,
    LiveShadowDispatchBrokerError,
    build_live_shadow_dispatch_broker_v2,
)
from growth_runtime.live_shadow_encrypted_transfer import (
    CommittedNetworkDispatchStartV2,
    NetworkDispatchBrokerAuthorityRegistryV2,
    NetworkDispatchEnvelopeBindingRefV2,
    NetworkDispatchSearchOutcomeStatus,
)
from market_research import live_shadow_dispatch_rpc as broker_rpc
from tests.test_live_shadow_encrypted_transfer_v2 import _fixture, _V2Fixture


@dataclass
class _MonotonicClock:
    value: float = 0.0

    def __call__(self) -> float:
        return self.value


def _start_kwargs(fixture: _V2Fixture) -> dict[str, object]:
    authorization = fixture.authorization
    return {
        "organization_id": authorization.organization_id,
        "operation_key": authorization.operation_key,
        "ledger_worker_identity": "ledger-worker-v2",
        "network_worker_identity": authorization.network_worker_identity,
        "temporal_namespace": authorization.temporal_namespace,
        "temporal_workflow_id": authorization.temporal_workflow_id,
        "temporal_workflow_run_id": authorization.temporal_workflow_run_id,
        "temporal_activity_id": authorization.temporal_activity_id,
        "temporal_activity_attempt": authorization.temporal_activity_attempt,
        "temporal_scheduled_at": authorization.temporal_scheduled_at,
        "execution_request": fixture.execution_request,
        "ttl_seconds": 30,
    }


def _install_exact_rpc_double(
    monkeypatch: pytest.MonkeyPatch,
    fixture: _V2Fixture,
    *,
    events: list[str],
    fail_first_issue_after_commit: bool = False,
    ambiguous_start: bool = False,
    tamper_committed_start: bool = False,
) -> list[dict[str, object]]:
    issued_calls: list[dict[str, object]] = []
    latest_binding: NetworkDispatchEnvelopeBindingRefV2 | None = None
    claim_count = 0
    start_count = 0

    def claim(**kwargs):
        nonlocal claim_count
        claim_count += 1
        events.append("claim")
        assert (
            kwargs["signer_key_id"],
            kwargs["signer_key_version"],
            kwargs["signing_epoch"],
        ) == fixture.registry.active_identity
        return broker_rpc.ClaimedNetworkDispatchAuthorizationRpcV2(
            state="CLAIMED" if claim_count == 1 else "ALREADY_CLAIMED",
            authorization=fixture.authorization.model_dump(mode="json"),
        )

    def issue(**kwargs):
        nonlocal latest_binding
        events.append("issue")
        issued_calls.append(dict(kwargs))
        authorization = fixture.authorization
        latest_binding = NetworkDispatchEnvelopeBindingRefV2(
            authorization_hash=authorization.authorization_hash,
            authorization_id=authorization.authorization_id,
            authorization_ref=authorization.authorization_ref,
            binding_id=kwargs["binding_id"],
            binding_ref=(
                f"network-dispatch-envelope:{authorization.authorization_id}:"
                f"epoch:{authorization.signing_epoch}"
            ),
            capability_token_sha256=kwargs["capability_token_sha256"],
            expires_at=authorization.expires_at,
            issued_at=authorization.issued_at,
            jti=authorization.jti,
            network_worker_identity=authorization.network_worker_identity,
            request_lineage_hash=kwargs["request_lineage_hash"],
            request_object_hash=kwargs["request_object_hash"],
            request_object_ref=kwargs["request_object_ref"],
            request_plaintext_hash=kwargs["request_plaintext_hash"],
            signer_key_id=authorization.signer_key_id,
            signer_key_version=authorization.signer_key_version,
            signing_epoch=authorization.signing_epoch,
            binding_hash=kwargs["binding_hash"],
            signature_b64=kwargs["signature_b64"],
        )
        if fail_first_issue_after_commit and len(issued_calls) == 1:
            raise broker_rpc.NetworkDispatchBrokerRpcError("SIMULATED_ISSUE_COMMIT_RESPONSE_LOSS")
        return broker_rpc.IssuedNetworkDispatchEnvelopeRpcV2(
            state="ISSUED" if len(issued_calls) == 1 else "ALREADY_ISSUED",
            binding=latest_binding.model_dump(mode="json"),
        )

    def start(**kwargs):
        nonlocal start_count
        start_count += 1
        events.append("start")
        if ambiguous_start:
            raise broker_rpc.NetworkDispatchBrokerStartAmbiguous(
                "SIMULATED_START_COMMIT_RESPONSE_LOSS"
            )
        assert latest_binding is not None
        authorization = fixture.authorization
        assert kwargs["capability_token_sha256"] == latest_binding.capability_token_sha256
        committed = CommittedNetworkDispatchStartV2(
            organization_id=authorization.organization_id,
            authorization_id=authorization.authorization_id,
            authorization_hash=authorization.authorization_hash,
            binding_id=latest_binding.binding_id,
            binding_hash=(
                "sha256:" + "f" * 64 if tamper_committed_start else latest_binding.binding_hash
            ),
            jti=authorization.jti,
            search_attempt_id=authorization.search_attempt_id,
            operation_key=authorization.operation_key,
            network_worker_identity=authorization.network_worker_identity,
            started_at=fixture.now,
            expires_at=authorization.expires_at,
            signer_key_id=authorization.signer_key_id,
            signer_key_version=authorization.signer_key_version,
            signing_epoch=authorization.signing_epoch,
        )
        return broker_rpc.StartedNetworkDispatchRpcV2(
            disposition="STARTED" if start_count == 1 else "ALREADY_STARTED",
            evidence=committed.model_dump(mode="json"),
        )

    monkeypatch.setattr(broker_rpc, "_claim_network_dispatch_authorization_v2", claim)
    monkeypatch.setattr(broker_rpc, "_issue_network_dispatch_envelope_v2", issue)
    monkeypatch.setattr(broker_rpc, "_start_network_dispatch_v2", start)
    return issued_calls


def test_unique_facade_runs_a_b_start_then_execute_once_without_raw_authority_inputs(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    issued_calls = _install_exact_rpc_double(monkeypatch, fixture, events=events)
    original_sign = NetworkDispatchBrokerAuthorityRegistryV2.sign_committed_start

    def tracked_sign(self, **kwargs):
        events.append("sign")
        return original_sign(self, **kwargs)

    monkeypatch.setattr(
        NetworkDispatchBrokerAuthorityRegistryV2,
        "sign_committed_start",
        tracked_sign,
    )
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )
    started = facade.start_network_dispatch(**_start_kwargs(fixture))

    assert events == ["claim", "issue", "start", "sign"]
    assert len(issued_calls) == 1
    assert issued_calls[0]["binding_id"] == facade_module._binding_id(fixture.authorization)
    raw_capability = fixture.deriver.derive(fixture.authorization)
    assert raw_capability not in repr(started)
    assert raw_capability not in started.model_dump_json()

    first = fixture.network.execute_search_once(
        request_ref=started.staged_request.request_ref,
        started_binding=started.started_binding,
    )
    replay = fixture.network.execute_search_once(
        request_ref=started.staged_request.request_ref,
        started_binding=started.started_binding,
    )
    assert first.status is NetworkDispatchSearchOutcomeStatus.RESULT_STAGED
    assert replay.status is NetworkDispatchSearchOutcomeStatus.RESULT_RECOVERED
    assert fixture.provider.search_call_count == 1

    public_parameters = inspect.signature(facade.start_network_dispatch).parameters
    for forbidden in (
        "signer_key_id",
        "signer_key_version",
        "signing_epoch",
        "binding_id",
        "binding_hash",
        "capability_token_sha256",
        "signature_b64",
        "started_at",
    ):
        assert forbidden not in public_parameters


def test_issue_commit_response_loss_reuses_same_request_and_deterministic_binding(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    issued_calls = _install_exact_rpc_double(
        monkeypatch,
        fixture,
        events=events,
        fail_first_issue_after_commit=True,
    )
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )

    with pytest.raises(
        LiveShadowDispatchBrokerError,
        match="LIVE_SHADOW_NETWORK_DISPATCH_ENVELOPE_ISSUE_FAILED",
    ):
        facade.start_network_dispatch(**_start_kwargs(fixture))
    retry_kwargs = _start_kwargs(fixture)
    retry_kwargs["temporal_activity_attempt"] = 2
    started = facade.start_network_dispatch(**retry_kwargs)

    assert issued_calls[0] == issued_calls[1]
    assert issued_calls[0]["binding_id"] == facade_module._binding_id(fixture.authorization)
    assert started.staged_request.binding.binding_id == issued_calls[0]["binding_id"]
    assert events.count("start") == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("temporal_namespace", "wrong-namespace"),
        ("temporal_workflow_id", "wrong-workflow"),
        ("temporal_workflow_run_id", "wrong-run"),
        ("temporal_activity_id", "wrong-activity"),
        ("temporal_activity_attempt", 0),
        ("temporal_scheduled_at", None),
    ],
)
def test_facade_rejects_wrong_or_rolled_back_temporal_lineage_before_stage(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    _install_exact_rpc_double(monkeypatch, fixture, events=events)
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )
    kwargs = _start_kwargs(fixture)
    kwargs[field] = fixture.now if value is None else value

    with pytest.raises(
        LiveShadowDispatchBrokerError,
        match="LIVE_SHADOW_NETWORK_DISPATCH_AUTHORIZATION_MISMATCH",
    ):
        facade.start_network_dispatch(**kwargs)
    assert events == ["claim"]


def test_exact_a_b_start_replay_returns_byte_equivalent_ref_only_permit(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    issued_calls = _install_exact_rpc_double(monkeypatch, fixture, events=events)
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )

    first = facade.start_network_dispatch(**_start_kwargs(fixture))
    replay = facade.start_network_dispatch(**_start_kwargs(fixture))

    assert first.model_dump_json() == replay.model_dump_json()
    assert issued_calls[0] == issued_calls[1]
    assert events == [
        "claim",
        "issue",
        "start",
        "claim",
        "issue",
        "start",
    ]


def test_start_commit_response_loss_is_ambiguous_and_never_signs(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    _install_exact_rpc_double(
        monkeypatch,
        fixture,
        events=events,
        ambiguous_start=True,
    )
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )

    with pytest.raises(
        LiveShadowDispatchBrokerAmbiguous,
        match="LIVE_SHADOW_NETWORK_DISPATCH_START_AMBIGUOUS",
    ):
        facade.start_network_dispatch(**_start_kwargs(fixture))
    assert events == ["claim", "issue", "start"]
    assert fixture.provider.search_call_count == 0


def test_tampered_committed_start_is_post_commit_ambiguous(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    _install_exact_rpc_double(
        monkeypatch,
        fixture,
        events=events,
        tamper_committed_start=True,
    )
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
    )

    with pytest.raises(
        LiveShadowDispatchBrokerAmbiguous,
        match="LIVE_SHADOW_NETWORK_DISPATCH_POST_COMMIT_EVIDENCE_AMBIGUOUS",
    ):
        facade.start_network_dispatch(**_start_kwargs(fixture))
    assert events == ["claim", "issue", "start"]
    assert fixture.provider.search_call_count == 0


def test_facade_pre_start_deadline_stops_before_staging_or_issue(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _fixture(tmp_path)
    events: list[str] = []
    clock = _MonotonicClock()

    def claim_then_expire(**_kwargs):
        events.append("claim")
        clock.value = 21.0
        return broker_rpc.ClaimedNetworkDispatchAuthorizationRpcV2(
            state="CLAIMED",
            authorization=fixture.authorization.model_dump(mode="json"),
        )

    monkeypatch.setattr(
        broker_rpc,
        "_claim_network_dispatch_authorization_v2",
        claim_then_expire,
    )
    facade = build_live_shadow_dispatch_broker_v2(
        authority_registry=fixture.registry,
        transfer=fixture.ledger,
        _monotonic_clock=clock,
    )

    with pytest.raises(
        LiveShadowDispatchBrokerError,
        match="LIVE_SHADOW_NETWORK_DISPATCH_PRE_START_DEADLINE_EXCEEDED",
    ):
        facade.start_network_dispatch(**_start_kwargs(fixture))
    assert events == ["claim"]
    assert fixture.provider.search_call_count == 0
