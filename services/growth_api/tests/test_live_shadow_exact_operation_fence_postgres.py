from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from importlib import import_module
from uuid import UUID, uuid4, uuid5

import psycopg
import pytest
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.utils import timezone

from journeys.account_locking import account_lock_keys
from journeys.models import ProspectJourney
from market_research import live_shadow_dispatch_rpc as broker_rpc
from market_research import services as market_research_services
from market_research.models import (
    LIVE_SHADOW_LEDGER_DB_ROLE,
    LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
    LiveProviderQuotaWindow,
    LiveShadowOperationPhase,
    LiveShadowTenantAccessLease,
    LiveShadowTenantAccessRevocation,
    LiveShadowTenantScopeAudit,
    SearchAttempt,
    SearchAttemptStatus,
    SearchExecutionGrant,
    SearchProviderAdmission,
    SearchProviderBinding,
    SearchRun,
    canonical_sha256,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    _reserve_production_search_attempt,
    begin_live_shadow_tenant_scope,
    fail_production_search_attempt,
    issue_live_shadow_tenant_access_lease,
    issue_search_provider_admission,
    reserve_production_search_dispatch,
    revoke_live_shadow_tenant_access_lease,
)
from portfolio.models import ScenarioExecutionProfile, SimulationScenario
from teams.models import ExecutionMode, GrowthMandate, MandateStatus
from tests.test_journey_scope_triggers_postgres import _journey
from tests.test_live_shadow_production_ledger import _wait_for_dispatch_headroom
from tests.test_market_research_ledger import _binding, _organization, _start_search, _study

pytestmark = pytest.mark.django_db(transaction=True)

NETWORK_ROLE = "showra_growth_live_shadow_network"
BROKER_ROLE = "showra_growth_live_shadow_broker"
BROKER_SCHEMA = "growth_live_shadow_broker_v2"
APPLICATION_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
    NETWORK_ROLE,
    LIVE_SHADOW_LEDGER_DB_ROLE,
)
RUNTIME_ROLES = (*APPLICATION_ROLES, BROKER_ROLE)
BROKER_ATTESTATION_KEY_TABLE = "public.growth_live_shadow_broker_attestation_key_v1"
WORKER_IDENTITY = "live-shadow-ledger-worker-v1"
NETWORK_WORKER_IDENTITY = "live-shadow-network-worker-v2"
_TEST_BINDING_NAMESPACE = UUID("c163cc4e-647b-5a0d-8681-87aa96291fdc")


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE Shadow exact-operation fences are PostgreSQL-only")


def _unreserved_graph(slug: str):
    organization = _organization(slug)
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:exact-fence:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=10_000,
        max_cost_micros_per_request=1_000,
        reservation_ttl_seconds=60,
    )
    _wait_for_dispatch_headroom()
    return organization, binding, study, run, admission


def _graph(slug: str):
    organization, binding, study, run, admission = _unreserved_graph(slug)
    attempt, grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )
    return organization, binding, study, run, admission, attempt, grant


def _issue(attempt: SearchAttempt, phase: str, *, worker: str = WORKER_IDENTITY):
    return issue_live_shadow_tenant_access_lease(
        organization_id=attempt.organization_id,
        worker_identity=worker,
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=attempt.operation_key,
        operation_phase=phase,
        search_attempt_id=attempt.id,
        ttl_seconds=60,
    )


def _set_ledger_role(cursor) -> None:
    cursor.execute(f'SET LOCAL ROLE "{LIVE_SHADOW_LEDGER_DB_ROLE}"')


def _assert_zero_reservation_allocation(*, run: SearchRun, study) -> None:
    study.refresh_from_db()
    assert not SearchAttempt.objects.filter(search_run=run).exists()
    assert not SearchExecutionGrant.objects.filter(search_attempt__search_run=run).exists()
    assert not LiveShadowTenantAccessLease.objects.filter(search_run=run).exists()
    assert not LiveProviderQuotaWindow.objects.exclude(
        reserved_request_count=0,
        consumed_request_count=0,
        reserved_cost_micros=0,
        charged_cost_micros=0,
    ).exists()
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == 0


def test_atomic_control_plane_reservation_commits_exact_dispatch_lease() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-reserve"
    )

    reserved = reserve_production_search_dispatch(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        ledger_worker_identity=WORKER_IDENTITY,
        dispatch_lease_ttl_seconds=30,
    )

    assert not connection.in_atomic_block
    assert reserved.state == "LEASE_ISSUED"
    assert reserved.dispatch_lease is not None
    assert reserved.attempt.status == SearchAttemptStatus.RESERVED
    assert reserved.execution_grant.search_attempt_id == reserved.attempt.id
    assert reserved.dispatch_lease.search_attempt_id == reserved.attempt.id
    assert reserved.dispatch_lease.operation_phase == LiveShadowOperationPhase.ATTEMPT_DISPATCH
    lease = LiveShadowTenantAccessLease.objects.get(id=reserved.dispatch_lease.lease_id)
    assert lease.search_attempt_id == reserved.attempt.id
    assert lease.operation_ref == reserved.attempt.operation_key
    assert reserved.dispatch_lease.raw_token not in repr(lease.__dict__)
    study.refresh_from_db()
    assert study.reserved_cost_micros == reserved.attempt.reserved_cost_micros


def test_atomic_reservation_rolls_back_when_dispatch_lease_signing_fails(monkeypatch) -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-sign-failure"
    )

    def signing_failed(_size: int) -> bytes:
        raise RuntimeError("injected dispatch lease signing failure")

    monkeypatch.setattr("market_research.services.secrets.token_bytes", signing_failed)
    with pytest.raises(RuntimeError, match="injected dispatch lease signing failure"):
        reserve_production_search_dispatch(
            organization_id=organization.id,
            search_run_id=run.id,
            page_ordinal=1,
            attempt_ordinal=1,
            request_cursor=None,
            ledger_worker_identity=WORKER_IDENTITY,
        )

    _assert_zero_reservation_allocation(run=run, study=study)


def test_atomic_reservation_rejects_outer_transaction_and_ledger_self_issuance() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-issuer-boundary"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }

    with pytest.raises(RuntimeError, match="durable atomic block"), transaction.atomic():
        reserve_production_search_dispatch(**arguments)
    _assert_zero_reservation_allocation(run=run, study=study)

    with connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{LIVE_SHADOW_LEDGER_DB_ROLE}"')
    try:
        with pytest.raises(
            MarketResearchScopeError,
            match="TENANT_CAPABILITY_ISSUER_FORBIDDEN",
        ):
            reserve_production_search_dispatch(**arguments)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET ROLE")
    _assert_zero_reservation_allocation(run=run, study=study)


def test_concurrent_atomic_duplicate_reservation_rotates_lease_without_double_allocation() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-concurrent"
    )
    barrier = threading.Barrier(2)

    def reserve() -> tuple[str, int]:
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            reserved = reserve_production_search_dispatch(
                organization_id=organization.id,
                search_run_id=run.id,
                page_ordinal=1,
                attempt_ordinal=1,
                request_cursor=None,
                ledger_worker_identity=WORKER_IDENTITY,
            )
        finally:
            connections["default"].close()
        assert reserved.dispatch_lease is not None
        return reserved.state, reserved.dispatch_lease.revocation_epoch

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _index: reserve(), range(2)))

    assert [item[0] for item in outcomes] == ["LEASE_ISSUED", "LEASE_ISSUED"]
    assert sorted(item[1] for item in outcomes) == [1, 2]
    attempt = SearchAttempt.objects.get(search_run=run)
    assert SearchExecutionGrant.objects.filter(search_attempt=attempt).count() == 1
    leases = LiveShadowTenantAccessLease.objects.filter(search_attempt=attempt)
    assert leases.count() == 2
    assert LiveShadowTenantAccessRevocation.objects.filter(lease__in=leases).count() == 1
    study.refresh_from_db()
    assert study.reserved_cost_micros == attempt.reserved_cost_micros


def test_response_loss_retry_rotates_unconsumed_lease_and_old_token_loses() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-response-loss-rotate"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }
    original = reserve_production_search_dispatch(**arguments)
    replacement = reserve_production_search_dispatch(**arguments)
    assert original.dispatch_lease is not None
    assert replacement.dispatch_lease is not None
    assert original.dispatch_lease.revocation_epoch == 1
    assert replacement.dispatch_lease.revocation_epoch == 2

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(original.dispatch_lease)

    _dispatch(replacement.dispatch_lease)
    reconciled = reserve_production_search_dispatch(**arguments)
    assert reconciled.state == "ALREADY_DISPATCHED"
    assert reconciled.dispatch_lease is None
    assert LiveShadowTenantAccessLease.objects.filter(search_run=run).count() == 2
    assert SearchAttempt.objects.filter(search_run=run).count() == 1
    study.refresh_from_db()
    assert study.reserved_cost_micros == original.attempt.reserved_cost_micros


def test_response_loss_retry_after_consumption_returns_reconciled_state() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-atomic-response-loss-consumed"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }
    original = reserve_production_search_dispatch(**arguments)
    assert original.dispatch_lease is not None
    _dispatch(original.dispatch_lease)

    reconciled = reserve_production_search_dispatch(**arguments)
    assert reconciled.state == "ALREADY_DISPATCHED"
    assert reconciled.dispatch_lease is None
    assert reconciled.attempt.status == SearchAttemptStatus.RUNNING
    assert LiveShadowTenantAccessLease.objects.filter(search_run=run).count() == 1
    assert not LiveShadowTenantAccessRevocation.objects.filter(lease__search_run=run).exists()
    study.refresh_from_db()
    assert study.reserved_cost_micros == original.attempt.reserved_cost_micros


def test_consume_first_blocks_rotation_then_returns_reconciled_state() -> None:
    _require_postgresql()
    organization, _binding_row, _study, run, _admission = _unreserved_graph(
        "exact-fence-controlled-consume-first"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }
    original = reserve_production_search_dispatch(**arguments)
    assert original.dispatch_lease is not None
    consume_holds_scope = threading.Event()
    release_consume = threading.Event()

    def after_begin() -> None:
        consume_holds_scope.set()
        assert release_consume.wait(timeout=10)

    def consume() -> None:
        close_old_connections()
        try:
            _dispatch(original.dispatch_lease, after_begin=after_begin)
        finally:
            connections["default"].close()

    def rotate():
        close_old_connections()
        try:
            return _rotate_with_in_flight_retry(arguments=arguments)
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        consume_future = executor.submit(consume)
        assert consume_holds_scope.wait(timeout=10)
        rotate_future = executor.submit(rotate)
        threading.Event().wait(0.1)
        assert not rotate_future.done()
        release_consume.set()
        consume_future.result(timeout=20)
        rotated = rotate_future.result(timeout=20)

    assert rotated.state == "ALREADY_DISPATCHED"
    assert rotated.dispatch_lease is None
    assert LiveShadowTenantScopeAudit.objects.filter(search_run=run).count() == 1


def test_rotate_first_blocks_old_token_consumption_and_new_token_wins(monkeypatch) -> None:
    _require_postgresql()
    organization, _binding_row, _study, run, _admission = _unreserved_graph(
        "exact-fence-controlled-rotate-first"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }
    original = reserve_production_search_dispatch(**arguments)
    assert original.dispatch_lease is not None
    rotate_holds_associations = threading.Event()
    release_rotate = threading.Event()
    original_issue = market_research_services.issue_live_shadow_tenant_access_lease

    def controlled_issue(**kwargs):
        if kwargs.get("_rotate_active_unconsumed"):
            rotate_holds_associations.set()
            assert release_rotate.wait(timeout=10)
        return original_issue(**kwargs)

    monkeypatch.setattr(
        market_research_services,
        "issue_live_shadow_tenant_access_lease",
        controlled_issue,
    )

    def rotate():
        close_old_connections()
        try:
            return reserve_production_search_dispatch(**arguments)
        finally:
            connections["default"].close()

    def consume() -> str:
        close_old_connections()
        try:
            _dispatch(original.dispatch_lease)
        except MarketResearchScopeError:
            return "old-token-rejected"
        finally:
            connections["default"].close()
        return "unexpected-consume"

    with ThreadPoolExecutor(max_workers=2) as executor:
        rotate_future = executor.submit(rotate)
        assert rotate_holds_associations.wait(timeout=10)
        consume_future = executor.submit(consume)
        threading.Event().wait(0.1)
        assert not consume_future.done()
        release_rotate.set()
        rotated = rotate_future.result(timeout=20)
        consume_outcome = consume_future.result(timeout=20)

    assert rotated.state == "LEASE_ISSUED"
    assert rotated.dispatch_lease is not None
    assert consume_outcome == "old-token-rejected"
    _dispatch(rotated.dispatch_lease)
    assert LiveShadowTenantScopeAudit.objects.filter(search_run=run).count() == 1


_IN_FLIGHT_RETRYABLE_CONFLICTS = (
    "LIVE_SHADOW_DISPATCH_IN_FLIGHT",
    "LIVE_SHADOW_TENANT_OPERATION_PHASE_ALREADY_CONSUMED",
    "LIVE_SHADOW_TENANT_OPERATION_PHASE_STATE_INVALID",
)


def _rotate_with_in_flight_retry(*, arguments, deadline_seconds: float = 20.0):
    """幂等重试旋转。

    在途 dispatch 窗口（BEGIN scope 已提交、broker START 尚未落账）内，
    reserve 无法裁决也拒绝旋转（lease 正被在途 START 使用），抛
    LIVE_SHADOW_DISPATCH_IN_FLIGHT；重试者等待 START 收敛后重新裁决
    （ALREADY_DISPATCHED）或完成旋转（LEASE_ISSUED）。
    """
    deadline = time.monotonic() + deadline_seconds
    while True:
        try:
            return reserve_production_search_dispatch(**arguments)
        except MarketResearchConflict as error:
            if str(error) not in _IN_FLIGHT_RETRYABLE_CONFLICTS:
                raise
            if time.monotonic() >= deadline:
                raise
            threading.Event().wait(0.05)


def _race_dispatch_consumption_and_rotation(*, original, arguments):
    barrier = threading.Barrier(2)

    def consume() -> str:
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            _dispatch(original.dispatch_lease)
        except MarketResearchScopeError:
            return "old-token-rejected"
        finally:
            connections["default"].close()
        return "consumed"

    def rotate():
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return _rotate_with_in_flight_retry(arguments=arguments)
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        consume_future = executor.submit(consume)
        rotate_future = executor.submit(rotate)
        consume_outcome = consume_future.result(timeout=20)
        rotate_outcome = rotate_future.result(timeout=20)
    return consume_outcome, rotate_outcome


def test_dispatch_consumption_and_response_loss_rotation_serialize_without_double_quota() -> None:
    _require_postgresql()
    organization, _binding_row, study, run, _admission = _unreserved_graph(
        "exact-fence-consume-rotate-race"
    )
    arguments = {
        "organization_id": organization.id,
        "search_run_id": run.id,
        "page_ordinal": 1,
        "attempt_ordinal": 1,
        "request_cursor": None,
        "ledger_worker_identity": WORKER_IDENTITY,
    }
    original = reserve_production_search_dispatch(**arguments)
    assert original.dispatch_lease is not None
    consume_outcome, rotate_outcome = _race_dispatch_consumption_and_rotation(
        original=original,
        arguments=arguments,
    )

    if consume_outcome == "consumed":
        assert rotate_outcome.state == "ALREADY_DISPATCHED"
        assert rotate_outcome.dispatch_lease is None
    else:
        assert consume_outcome == "old-token-rejected"
        assert rotate_outcome.state == "LEASE_ISSUED"
        assert rotate_outcome.dispatch_lease is not None
        assert rotate_outcome.dispatch_lease.revocation_epoch == 2
        _dispatch(rotate_outcome.dispatch_lease)

    attempt = SearchAttempt.objects.get(search_run=run)
    assert attempt.status == SearchAttemptStatus.RUNNING
    assert SearchAttempt.objects.filter(search_run=run).count() == 1
    study.refresh_from_db()
    assert study.reserved_cost_micros == attempt.reserved_cost_micros


def test_dispatch_consumption_rotation_race_is_deadlock_free_under_repetition() -> None:
    _require_postgresql()
    for iteration in range(8):
        organization, _binding_row, study, run, _admission = _unreserved_graph(
            f"exact-fence-consume-rotate-loop-{iteration}"
        )
        arguments = {
            "organization_id": organization.id,
            "search_run_id": run.id,
            "page_ordinal": 1,
            "attempt_ordinal": 1,
            "request_cursor": None,
            "ledger_worker_identity": WORKER_IDENTITY,
        }
        original = reserve_production_search_dispatch(**arguments)
        assert original.dispatch_lease is not None
        consume_outcome, rotate_outcome = _race_dispatch_consumption_and_rotation(
            original=original,
            arguments=arguments,
        )
        if consume_outcome == "old-token-rejected":
            assert rotate_outcome.state == "LEASE_ISSUED"
            assert rotate_outcome.dispatch_lease is not None
            _dispatch(rotate_outcome.dispatch_lease)
        else:
            assert consume_outcome == "consumed"
            assert rotate_outcome.state == "ALREADY_DISPATCHED"
            assert rotate_outcome.dispatch_lease is None

        attempt = SearchAttempt.objects.get(search_run=run)
        assert attempt.status == SearchAttemptStatus.RUNNING
        assert SearchAttempt.objects.filter(search_run=run).count() == 1
        assert (
            LiveShadowTenantScopeAudit.objects.filter(
                search_attempt=attempt,
                operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
            ).count()
            == 1
        )
        leases = LiveShadowTenantAccessLease.objects.filter(search_attempt=attempt)
        assert leases.count() in {1, 2}
        if leases.count() == 2:
            assert LiveShadowTenantAccessRevocation.objects.filter(lease__in=leases).count() == 1
        study.refresh_from_db()
        assert study.reserved_cost_micros == attempt.reserved_cost_micros


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("mandate_pause", "LIVE_MANDATE_NOT_ACTIVE"),
        ("admission_expiry", "SEARCH_PROVIDER_ADMISSION_MISSING_ACTIVE"),
        ("study_expiry", "LIVE_SHADOW_STUDY_NOT_ADMITTED"),
    ],
)
def test_atomic_reservation_revalidates_after_lock_wait(
    monkeypatch,
    mutation: str,
    expected_error: str,
) -> None:
    _require_postgresql()
    organization, _binding_row, study, run, admission = _unreserved_graph(
        f"exact-fence-post-lock-{mutation}"
    )
    entered_lock = threading.Event()
    advisory_acquired = threading.Event()
    prelock_admission_entered = threading.Event()
    prelock_admission_exited = threading.Event()
    backend_pid: list[int] = []
    stages: list[str] = []
    original_lock = market_research_services._lock_production_search_associations
    original_existing = market_research_services._lock_existing_dispatch_reservation
    original_active = market_research_services._active_production_admission

    def instrumented_lock(**kwargs) -> None:
        stages.append("association-entry")
        entered_lock.set()
        original_lock(**kwargs)

    def instrumented_existing(**kwargs):
        stages.append("advisory-acquired")
        advisory_acquired.set()
        return original_existing(**kwargs)

    def instrumented_active(**kwargs):
        stages.append("prelock-admission-entry")
        prelock_admission_entered.set()
        try:
            result = original_active(**kwargs)
        except MarketResearchConflict as error:
            stages.append(f"prelock-admission-error:{error}")
            raise
        stages.append("prelock-admission-exit")
        prelock_admission_exited.set()
        return result

    monkeypatch.setattr(
        market_research_services,
        "_lock_production_search_associations",
        instrumented_lock,
    )
    monkeypatch.setattr(
        market_research_services,
        "_lock_existing_dispatch_reservation",
        instrumented_existing,
    )
    monkeypatch.setattr(
        market_research_services,
        "_active_production_admission",
        instrumented_active,
    )

    def reserve() -> str:
        close_old_connections()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend_pid.append(cursor.fetchone()[0])
            stages.append("worker-started")
            reserve_production_search_dispatch(
                organization_id=organization.id,
                search_run_id=run.id,
                page_ordinal=1,
                attempt_ordinal=1,
                request_cursor=None,
                ledger_worker_identity=WORKER_IDENTITY,
            )
        except MarketResearchConflict as error:
            return str(error)
        finally:
            connections["default"].close()
        return "unexpected-success"

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with transaction.atomic():
            if mutation == "mandate_pause":
                GrowthMandate.objects.select_for_update().get(id=study.mandate_id)
            elif mutation == "admission_expiry":
                SearchProviderAdmission.objects.select_for_update().get(id=admission.id)
            else:
                study.__class__.objects.select_for_update().get(id=study.id)
            future = executor.submit(reserve)
            if not entered_lock.wait(timeout=10):
                if future.done():
                    pytest.fail(
                        "reservation ended before association lock: "
                        f"result={future.result()!r}, stages={stages!r}"
                    )
                diagnostic = None
                if backend_pid:
                    parameters = connection.get_connection_params()
                    connect_parameters = {
                        key: parameters[key]
                        for key in ("dbname", "user", "password", "host", "port")
                        if parameters.get(key) not in (None, "")
                    }
                    with (
                        psycopg.connect(**connect_parameters) as diagnostic_connection,
                        diagnostic_connection.cursor() as cursor,
                    ):
                        cursor.execute(
                            "SELECT state, wait_event_type, wait_event, "
                            "pg_blocking_pids(pid), left(query, 200) "
                            "FROM pg_stat_activity WHERE pid = %s",
                            [backend_pid[0]],
                        )
                        diagnostic = cursor.fetchone()
                pytest.fail(
                    "reservation stalled before association lock: "
                    f"pid={backend_pid!r}, stages={stages!r}, diagnostic={diagnostic!r}, "
                    f"advisory={advisory_acquired.is_set()}, "
                    f"active_enter={prelock_admission_entered.is_set()}, "
                    f"active_exit={prelock_admission_exited.is_set()}"
                )
            if mutation == "mandate_pause":
                GrowthMandate.objects.filter(id=study.mandate_id).update(
                    status=MandateStatus.PAUSED
                )
            else:
                expired_at = market_research_services._database_now() - timedelta(microseconds=1)
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL session_replication_role = replica")
                    if mutation == "admission_expiry":
                        assert expired_at > admission.issued_at
                        SearchProviderAdmission.objects.filter(id=admission.id).update(
                            expires_at=expired_at
                        )
                    else:
                        assert expired_at > study.admitted_at
                        study.__class__.objects.filter(id=study.id).update(expires_at=expired_at)
                    cursor.execute("SET LOCAL session_replication_role = origin")
        assert future.result(timeout=15) == expected_error
    finally:
        executor.shutdown(wait=True)

    _assert_zero_reservation_allocation(run=run, study=study)


def test_atomic_reservation_rechecks_active_admission_uniqueness_after_lock_wait(
    monkeypatch,
) -> None:
    _require_postgresql()
    organization, binding, study, run, _admission = _unreserved_graph(
        "exact-fence-post-lock-admission-phantom"
    )
    entered_lock = threading.Event()
    original_lock = market_research_services._lock_production_search_associations

    def instrumented_lock(**kwargs) -> None:
        entered_lock.set()
        original_lock(**kwargs)

    monkeypatch.setattr(
        market_research_services,
        "_lock_production_search_associations",
        instrumented_lock,
    )

    def reserve() -> str:
        close_old_connections()
        try:
            reserve_production_search_dispatch(
                organization_id=organization.id,
                search_run_id=run.id,
                page_ordinal=1,
                attempt_ordinal=1,
                request_cursor=None,
                ledger_worker_identity=WORKER_IDENTITY,
            )
        except MarketResearchConflict as error:
            return str(error)
        finally:
            connections["default"].close()
        return "unexpected-success"

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with transaction.atomic():
            SearchProviderBinding.objects.select_for_update().get(id=binding.id)
            issue_search_provider_admission(
                organization_id=organization.id,
                provider_binding_id=binding.id,
                admission_key=f"admission:{organization.slug}:phantom:v2",
                issuer_id="platform-policy-authority-v1",
                expires_at=timezone.now() + timedelta(days=1),
                request_limit_per_minute=10,
                cost_limit_micros_per_minute=10_000,
                max_cost_micros_per_request=1_000,
                reservation_ttl_seconds=60,
            )
            future = executor.submit(reserve)
            assert entered_lock.wait(timeout=10)
        assert future.result(timeout=15) == "SEARCH_PROVIDER_ADMISSION_NOT_UNIQUE_ACTIVE"
    finally:
        executor.shutdown(wait=True)

    assert SearchProviderAdmission.objects.filter(organization=organization).count() == 2
    _assert_zero_reservation_allocation(run=run, study=study)


def test_admission_issuer_uses_post_lock_database_clock() -> None:
    _require_postgresql()
    organization, binding, _study_row, _run, _admission = _unreserved_graph(
        "exact-fence-admission-post-lock-clock"
    )
    started = threading.Event()
    expires_at = timezone.now() + timedelta(seconds=0.5)

    def issue() -> str:
        close_old_connections()
        started.set()
        try:
            issue_search_provider_admission(
                organization_id=organization.id,
                provider_binding_id=binding.id,
                admission_key=f"admission:{organization.slug}:wait-expired:v2",
                issuer_id="platform-policy-authority-v1",
                expires_at=expires_at,
                request_limit_per_minute=10,
                cost_limit_micros_per_minute=10_000,
                max_cost_micros_per_request=1_000,
                reservation_ttl_seconds=60,
            )
        except MarketResearchConflict as error:
            return str(error)
        finally:
            connections["default"].close()
        return "unexpected-success"

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with transaction.atomic():
            SearchProviderBinding.objects.select_for_update().get(id=binding.id)
            future = executor.submit(issue)
            assert started.wait(timeout=10)
            threading.Event().wait(0.7)
        assert future.result(timeout=15) == "SEARCH_PROVIDER_ADMISSION_ALREADY_EXPIRED"
    finally:
        executor.shutdown(wait=True)

    assert not SearchProviderAdmission.objects.filter(
        admission_key=f"admission:{organization.slug}:wait-expired:v2"
    ).exists()


def test_begin_attempt_uses_post_lock_database_clock() -> None:
    """broker START 在拿到授权锁之后才采样数据库时钟。

    LIVE Shadow v2 中 begin 的等价物是 ``growth_broker_start_network_dispatch_v2``：
    它先对授权 binding 行 ``FOR UPDATE``，再采样 ``checked_at`` 并重验授权新鲜度。
    若授权在锁等待期间过期，START 必须拒绝（57014），且 attempt/grant 保持
    RESERVED/ISSUED——绝不允许用锁前读到的旧时钟放行。
    """
    _require_postgresql()
    organization, _binding_row, _study_row, _run, _admission, attempt, grant = _graph(
        "exact-fence-begin-post-lock-clock"
    )
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(dispatch)
    start_context = _broker_start_dispatch(
        dispatch, start=False
    )  # CLAIM+ISSUE：binding 落库，attempt 仍 RESERVED
    attempt.refresh_from_db()
    grant.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RESERVED
    assert grant.status == "ISSUED"

    entering_start = threading.Event()

    def start() -> str:
        close_old_connections()
        direct = _direct_broker_connection()
        direct.autocommit = True
        try:
            with direct.cursor() as cursor:
                cursor.execute("SELECT current_user, session_user")
                assert cursor.fetchone() == (BROKER_ROLE, BROKER_ROLE)
                entering_start.set()
                cursor.execute(
                    "SELECT growth_live_shadow_broker_v2."
                    "growth_broker_start_network_dispatch_v2("
                    "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        *start_context["start_arguments"].values(),
                        *start_context["start_attestation"],
                    ),
                )
                cursor.fetchone()
        except psycopg.Error as error:
            return str(error)
        finally:
            direct.close()
            connections["default"].close()
        return "unexpected-success"

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT binding.id "
                "FROM market_research_searchnetworkdispatchenvelopebinding AS binding "
                "JOIN market_research_searchnetworkdispatchauthorization AS auth "
                "  ON auth.id = binding.authorization_id "
                "WHERE auth.operation_key = %s FOR UPDATE",
                [attempt.operation_key],
            )
            assert cursor.fetchone() is not None
            future = executor.submit(start)
            assert entering_start.wait(timeout=10)
            # START 正阻塞在 binding 行锁上：让授权在锁等待期间过期。replica
            # 模式绕过 canonical-hash 触发器，与 admission 过期夹具同构；
            # CHECK 约束要求 expires_at > issued_at，因此取 issued_at + 1us，
            # 它必然早于 START 锁内采样的 checked_at。
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                "UPDATE market_research_searchnetworkdispatchenvelopebinding "
                "SET expires_at = issued_at + interval '1 microsecond', "
                "updated_at = clock_timestamp() "
                "WHERE id = (SELECT binding.id "
                "            FROM market_research_searchnetworkdispatchenvelopebinding AS binding "
                "            JOIN market_research_searchnetworkdispatchauthorization AS auth "
                "              ON auth.id = binding.authorization_id "
                "            WHERE auth.operation_key = %s)",
                [attempt.operation_key],
            )
            cursor.execute("SET LOCAL session_replication_role = origin")
        result = future.result(timeout=15)
    finally:
        executor.shutdown(wait=True)

    assert "Network dispatch START authority expired" in result
    attempt.refresh_from_db()
    grant.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RESERVED
    assert grant.status == "ISSUED"


def test_failure_settlement_completion_clock_is_sampled_after_lock_wait(monkeypatch) -> None:
    _require_postgresql()
    organization, _binding_row, _study_row, _run, admission, attempt, _grant = _graph(
        "exact-fence-failure-post-lock-clock"
    )
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    _dispatch(dispatch)
    entered_lock = threading.Event()
    original_lock = market_research_services._lock_production_search_associations

    def instrumented_lock(**kwargs) -> None:
        entered_lock.set()
        original_lock(**kwargs)

    monkeypatch.setattr(
        market_research_services,
        "_lock_production_search_associations",
        instrumented_lock,
    )

    def settle():
        close_old_connections()
        try:
            return fail_production_search_attempt(
                organization_id=organization.id,
                operation_key=attempt.operation_key,
                status=SearchAttemptStatus.FAILED_TERMINAL,
                error_code="POST_LOCK_CLOCK_FAILURE",
            )
        finally:
            connections["default"].close()

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with transaction.atomic():
            SearchProviderAdmission.objects.select_for_update().get(id=admission.id)
            future = executor.submit(settle)
            assert entered_lock.wait(timeout=10)
            threading.Event().wait(0.2)
            release_lower_bound = market_research_services._database_now()
        settled = future.result(timeout=15)
    finally:
        executor.shutdown(wait=True)

    assert settled.completed_at >= release_lower_bound
    assert settled.ledger_completed_at == settled.completed_at


def _direct_ledger_connection():
    settings = connection.settings_dict
    return psycopg.connect(
        dbname=settings["NAME"],
        user=LIVE_SHADOW_LEDGER_DB_ROLE,
        password=LIVE_SHADOW_LEDGER_DB_ROLE,
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )


def _direct_broker_connection():
    settings = connection.settings_dict
    return psycopg.connect(
        dbname=settings["NAME"],
        user=BROKER_ROLE,
        password=BROKER_ROLE,
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )


def _direct_runtime_role_connection(role: str):
    settings = connection.settings_dict
    return psycopg.connect(
        dbname=settings["NAME"],
        user=role,
        password=role,
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )


def _direct_owner_connection():
    settings = connection.settings_dict
    return psycopg.connect(
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings.get("PASSWORD") or "",
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )


def _attestation_secret_column_privileges() -> dict[str, bool]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT role.rolname, pg_catalog.has_column_privilege("
            "  role.oid, %s::regclass, 'hmac_secret', 'SELECT'"
            ") FROM pg_catalog.pg_roles AS role "
            "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
            [BROKER_ATTESTATION_KEY_TABLE, list(RUNTIME_ROLES)],
        )
        return {role: can_select for role, can_select in cursor.fetchall()}


def _clone_account_lock_scope_for_mode(
    source: ProspectJourney,
    *,
    execution_mode: str,
) -> ProspectJourney:
    """Create a narrow SQL-wrapper fixture without claiming a LIVE business path.

    Slice 7 intentionally cannot materialize a LIVE Journey yet.  This test-only
    clone disables lineage triggers while preserving table CHECK constraints so
    the migration's role/scope wrapper can be exercised through direct logins in
    all three modes.  It is not an acceptance fixture for any LIVE workflow.
    """

    scenario = None
    if execution_mode == ExecutionMode.SANDBOX:
        scenario = SimulationScenario.objects.get(id=source.scenario_id)
        scenario.id = uuid4()
        scenario.name = f"{scenario.name}-sandbox-lock-{scenario.id}"
        scenario.execution_mode = ExecutionMode.SANDBOX
        scenario.execution_profile = ScenarioExecutionProfile.SANDBOX_CONTROLLED
        scenario.correlation_id = uuid4()
        scenario._state.adding = True

    clone = ProspectJourney.objects.get(id=source.id)
    clone.id = uuid4()
    clone.execution_mode = execution_mode
    clone.correlation_id = uuid4()
    clone.simulation = execution_mode != ExecutionMode.LIVE
    clone.scenario_id = scenario.id if scenario is not None else None
    clone.normalized_account_key = (
        f"{execution_mode.lower()}-{source.normalized_account_key}-{clone.id}"
    )
    clone.legal_entity_key = f"lock-scope:{clone.id}"
    clone._state.adding = True

    with transaction.atomic(), connection.cursor() as cursor:
        # Foreign-key/lineage triggers intentionally describe the business
        # aggregate, not this isolated SQL authority contract. CHECK constraints
        # remain active under replica mode.
        cursor.execute("SET LOCAL session_replication_role = replica")
        if scenario is not None:
            SimulationScenario.objects.bulk_create([scenario])
        ProspectJourney.objects.bulk_create([clone])
    return ProspectJourney.objects.get(id=clone.id)


def _call_account_lock_wrapper(direct, journey: ProspectJourney) -> None:
    with direct.cursor() as cursor:
        cursor.execute(
            "SELECT public.growth_acquire_account_transaction_lock_v2(%s, %s, %s, %s, %s)",
            [
                journey.organization_id,
                journey.execution_mode,
                journey.simulation,
                journey.scenario_id,
                journey.normalized_account_key,
            ],
        )
        # psycopg3 对 void 函数调用返回 ('',)（文本空值），非 (None,)。
        assert cursor.fetchone() == ("",)


def test_account_lock_wrapper_accepts_exact_direct_role_scope_in_all_modes() -> None:
    _require_postgresql()
    dry_run = _journey("exact-fence-account-lock-all-modes")
    sandbox = _clone_account_lock_scope_for_mode(
        dry_run,
        execution_mode=ExecutionMode.SANDBOX,
    )
    live = _clone_account_lock_scope_for_mode(
        dry_run,
        execution_mode=ExecutionMode.LIVE,
    )
    cases = (
        ("showra_growth_dry_run", dry_run),
        ("showra_growth_sandbox", sandbox),
        ("showra_growth_live", live),
    )

    for role, journey in cases:
        direct = _direct_runtime_role_connection(role)
        try:
            _call_account_lock_wrapper(direct, journey)
            direct.commit()
        finally:
            direct.close()


def test_account_lock_wrapper_rejects_cross_scope_and_all_native_lock_paths() -> None:
    _require_postgresql()
    dry_run = _journey("exact-fence-account-lock-cross-scope")
    wrong_scope_cases = (
        (
            "showra_growth_dry_run",
            [
                uuid4(),
                dry_run.execution_mode,
                dry_run.simulation,
                dry_run.scenario_id,
                dry_run.normalized_account_key,
            ],
        ),
        (
            "showra_growth_sandbox",
            [
                dry_run.organization_id,
                ExecutionMode.SANDBOX,
                True,
                dry_run.scenario_id,
                dry_run.normalized_account_key,
            ],
        ),
        (
            "showra_growth_live",
            [
                dry_run.organization_id,
                ExecutionMode.LIVE,
                False,
                None,
                dry_run.normalized_account_key,
            ],
        ),
    )
    for role, params in wrong_scope_cases:
        direct = _direct_runtime_role_connection(role)
        try:
            with direct.cursor() as cursor, pytest.raises(psycopg.Error) as rejected:
                cursor.execute(
                    "SELECT public.growth_acquire_account_transaction_lock_v2(%s, %s, %s, %s, %s)",
                    params,
                )
            assert rejected.value.sqlstate == "42501"
            direct.rollback()
        finally:
            direct.close()

    for role in (*APPLICATION_ROLES, BROKER_ROLE):
        direct = _direct_runtime_role_connection(role)
        try:
            with direct.cursor() as cursor, pytest.raises(psycopg.Error) as rejected:
                cursor.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(%s::bigint)",
                    [8_410_021_337],
                )
            assert rejected.value.sqlstate == "42501"
            direct.rollback()
        finally:
            direct.close()


def test_account_wrapper_is_lock_key_compatible_with_v1_python_worker() -> None:
    _require_postgresql()
    journey = _journey("exact-fence-account-lock-v1-compatibility")
    keys = account_lock_keys(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        normalized_account_key=journey.normalized_account_key,
    )
    old_worker = _direct_owner_connection()
    new_worker = _direct_runtime_role_connection("showra_growth_dry_run")
    try:
        with old_worker.cursor() as cursor:
            cursor.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(%s::integer, %s::integer)",
                list(keys),
            )
        with new_worker.cursor() as cursor:
            cursor.execute("SET lock_timeout = '250ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable) as blocked:
                cursor.execute(
                    "SELECT public.growth_acquire_account_transaction_lock_v2(%s, %s, %s, %s, %s)",
                    [
                        journey.organization_id,
                        journey.execution_mode,
                        journey.simulation,
                        journey.scenario_id,
                        journey.normalized_account_key,
                    ],
                )
            assert blocked.value.sqlstate == "55P03"
    finally:
        old_worker.rollback()
        new_worker.rollback()
        old_worker.close()
        new_worker.close()


def test_reservation_wrapper_is_owner_only_exact_and_v1_lock_compatible() -> None:
    _require_postgresql()
    organization, _binding_row, _study_row, run, _admission = _unreserved_graph(
        "exact-fence-reservation-lock-v1-compatibility"
    )
    operation_key = market_research_services.canonical_search_operation_key(
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
    )
    old_worker = _direct_owner_connection()
    new_worker = _direct_owner_connection()
    try:
        with old_worker.cursor() as cursor:
            cursor.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0))",
                [operation_key],
            )
        with new_worker.cursor() as cursor:
            cursor.execute("SET lock_timeout = '250ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable) as blocked:
                cursor.execute(
                    "SELECT public.growth_acquire_search_reservation_lock_v2(%s, %s, %s, %s, %s)",
                    [organization.id, run.id, operation_key, 1, 1],
                )
            assert blocked.value.sqlstate == "55P03"
            new_worker.rollback()
        with new_worker.cursor() as cursor, pytest.raises(psycopg.Error) as rejected:
            cursor.execute(
                "SELECT public.growth_acquire_search_reservation_lock_v2(%s, %s, %s, %s, %s)",
                [organization.id, run.id, f"{operation_key}:wrong", 1, 1],
            )
        assert rejected.value.sqlstate == "42501"
        new_worker.rollback()

        runtime = _direct_runtime_role_connection("showra_growth_live")
        try:
            with runtime.cursor() as cursor, pytest.raises(psycopg.Error) as denied:
                cursor.execute(
                    "SELECT public.growth_acquire_search_reservation_lock_v2(%s, %s, %s, %s, %s)",
                    [organization.id, run.id, operation_key, 1, 1],
                )
            assert denied.value.sqlstate == "42501"
            runtime.rollback()
        finally:
            runtime.close()
    finally:
        old_worker.rollback()
        new_worker.rollback()
        old_worker.close()
        new_worker.close()


def _direct_begin(cursor, issued) -> None:
    cursor.execute(
        "SELECT public.growth_live_shadow_begin_scope(%s, %s, %s, %s, %s)",
        (
            issued.raw_token,
            issued.worker_identity,
            issued.purpose,
            issued.operation_ref,
            issued.operation_phase,
        ),
    )


def _begin(issued) -> None:
    begin_live_shadow_tenant_scope(
        raw_token=issued.raw_token,
        worker_identity=issued.worker_identity,
        purpose=issued.purpose,
        operation_ref=issued.operation_ref,
        operation_phase=issued.operation_phase,
    )


def _broker_start_dispatch(
    issued,
    *,
    before_rpc: Callable[[str], None] | None = None,
    start: bool = True,
) -> dict:
    attempt = SearchAttempt.objects.get(id=issued.search_attempt_id)
    binding_id: UUID | None = None
    authority, authority_error = broker_rpc._try_trusted_broker_attestation_authority()
    assert authority_error is None
    assert authority is not None

    def attestation_parameters(*, rpc_fqn: str, request_arguments: dict) -> tuple:
        challenge = secrets.token_hex(32)
        request_hash = broker_rpc._canonical_rpc_request_hash(
            rpc_fqn=rpc_fqn,
            arguments=request_arguments,
        )
        return (
            authority.installation_id,
            authority.key_id,
            authority.key_epoch,
            authority.key_version,
            challenge,
            request_hash,
        )

    def verified_payload(*, value: object, rpc_fqn: str, params: tuple) -> dict:
        payload, error = broker_rpc._try_verify_attested_rpc_response(
            value,
            authority=authority,
            rpc_fqn=rpc_fqn,
            challenge=params[-2],
            request_hash=params[-1],
        )
        assert error is None
        assert payload is not None
        return payload

    direct = _direct_broker_connection()
    direct.autocommit = True
    try:
        with direct.cursor() as cursor:
            cursor.execute("SELECT current_user, session_user")
            assert cursor.fetchone() == (BROKER_ROLE, BROKER_ROLE)
            claim_arguments = {
                "organization_id": attempt.organization_id,
                "operation_key": attempt.operation_key,
                "ledger_worker_identity": issued.worker_identity,
                "signer_key_id": "test-broker-signing-key",
                "signer_key_version": "v1",
                "signing_epoch": 1,
                "network_worker_identity": NETWORK_WORKER_IDENTITY,
                "temporal_namespace": "showra-live-shadow",
                "temporal_workflow_id": f"workflow:{attempt.id}",
                "temporal_workflow_run_id": f"run:{attempt.search_run_id}",
                "temporal_activity_id": "dispatch-network-request",
                "temporal_activity_attempt": 1,
                "temporal_scheduled_at": attempt.reserved_at,
                "ttl_seconds": 60,
            }
            claim_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_CLAIM,
                request_arguments=claim_arguments,
            )
            claim_params = (*claim_arguments.values(), *claim_attestation)
            if before_rpc is not None:
                before_rpc("CLAIM")
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_claim_network_dispatch_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s, %s)",
                claim_params,
            )
            claimed = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_CLAIM,
                params=claim_attestation,
            )
            assert claimed["state"] in {"CLAIMED", "ALREADY_CLAIMED"}
            authorization = claimed["authorization"]
            authorization_id = UUID(authorization["authorization_id"])
            binding_id = uuid5(
                _TEST_BINDING_NAMESPACE,
                f"{authorization_id}:epoch:{authorization['signing_epoch']}",
            )
            request_object_hash = canonical_sha256(
                {"authorization_id": str(authorization_id), "kind": "encrypted-object"}
            )
            request_plaintext_hash = canonical_sha256(
                {"authorization_id": str(authorization_id), "kind": "plaintext"}
            )
            request_lineage_hash = canonical_sha256(
                {"authorization_hash": authorization["authorization_hash"], "kind": "lineage"}
            )
            capability_token_sha256 = canonical_sha256(
                {
                    "authorization_hash": authorization["authorization_hash"],
                    "request_lineage_hash": request_lineage_hash,
                    "kind": "bound-capability",
                }
            )
            request_object_ref = "transfer-object:" + request_object_hash.removeprefix("sha256:")
            binding_document = {
                "authorization_hash": authorization["authorization_hash"],
                "authorization_id": authorization["authorization_id"],
                "authorization_ref": authorization["authorization_ref"],
                "binding_id": str(binding_id),
                "binding_ref": (
                    f"network-dispatch-envelope:{authorization_id}:"
                    f"epoch:{authorization['signing_epoch']}"
                ),
                "capability_token_sha256": capability_token_sha256,
                "expires_at": authorization["expires_at"],
                "initial_status": "ISSUED",
                "issued_at": authorization["issued_at"],
                "jti": authorization["jti"],
                "network_worker_identity": authorization["network_worker_identity"],
                "request_lineage_hash": request_lineage_hash,
                "request_object_hash": request_object_hash,
                "request_object_ref": request_object_ref,
                "request_plaintext_hash": request_plaintext_hash,
                "schema_version": "showra.growth.network-dispatch-envelope-binding.v2",
                "signer_key_id": authorization["signer_key_id"],
                "signer_key_version": authorization["signer_key_version"],
                "signing_epoch": authorization["signing_epoch"],
            }
            binding_hash = canonical_sha256(binding_document)
            issue_arguments = {
                "organization_id": attempt.organization_id,
                "authorization_id": authorization_id,
                "binding_id": binding_id,
                "request_object_ref": request_object_ref,
                "request_object_hash": request_object_hash,
                "request_plaintext_hash": request_plaintext_hash,
                "request_lineage_hash": request_lineage_hash,
                "capability_token_sha256": capability_token_sha256,
                "binding_hash": binding_hash,
                "signature_b64": "A" * 86 + "==",
            }
            issue_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_ISSUE,
                request_arguments=issue_arguments,
            )
            issue_params = (*issue_arguments.values(), *issue_attestation)
            if before_rpc is not None:
                before_rpc("ISSUE")
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_issue_network_dispatch_envelope_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s, %s)",
                issue_params,
            )
            issued_binding = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_ISSUE,
                params=issue_attestation,
            )
            assert issued_binding["state"] in {"ISSUED", "ALREADY_ISSUED"}
            assert issued_binding["binding"]["binding_hash"] == binding_hash
            start_arguments = {
                "organization_id": attempt.organization_id,
                "jti": UUID(authorization["jti"]),
                "authorization_hash": authorization["authorization_hash"],
                "binding_hash": binding_hash,
                "capability_token_sha256": capability_token_sha256,
            }
            start_attestation = attestation_parameters(
                rpc_fqn=broker_rpc._BROKER_RPC_START,
                request_arguments=start_arguments,
            )
            start_params = (*start_arguments.values(), *start_attestation)
            if not start:
                # 只到 ISSUE：调用方自行执行 START 段（并发夹具需要绕过
                # ISSUE 幂等重放对 binding 行的加锁，见
                # test_begin_attempt_uses_post_lock_database_clock）。
                return {
                    "binding_id": binding_id,
                    "start_arguments": start_arguments,
                    "start_attestation": start_attestation,
                }
            if before_rpc is not None:
                before_rpc("START")
            cursor.execute(
                "SELECT growth_live_shadow_broker_v2."
                "growth_broker_start_network_dispatch_v2("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                start_params,
            )
            started = verified_payload(
                value=cursor.fetchone()[0],
                rpc_fqn=broker_rpc._BROKER_RPC_START,
                params=start_attestation,
            )
            assert started["disposition"] in {"STARTED", "ALREADY_STARTED"}
            assert started["committed_start"]["binding_id"] == str(binding_id)
            return started
    finally:
        direct.close()


def _dispatch(issued, *, after_begin=None) -> None:
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(issued)
        if after_begin is not None:
            after_begin()
        cursor.execute(
            "SELECT scoped_search_attempt_id, scoped_operation_phase "
            "FROM public.growth_live_shadow_operation_context()"
        )
        assert cursor.fetchone() == (issued.search_attempt_id, issued.operation_phase)
    _broker_start_dispatch(issued)


def _settle_failure(
    issued,
    *,
    error_code: str = "NETWORK_PROVIDER_FAILED",
    status: str = SearchAttemptStatus.FAILED_TERMINAL,
) -> None:
    attempt = SearchAttempt.objects.get(id=issued.search_attempt_id)
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(issued)
        cursor.execute(
            "WITH exact_clock AS (SELECT clock_timestamp() AS value) "
            "UPDATE market_research_searchattempt AS attempt "
            "SET status = %s, completed_at = exact_clock.value, "
            "ledger_completed_at = exact_clock.value, "
            "charged_cost_micros = attempt.reserved_cost_micros, error_code = %s, "
            "updated_at = exact_clock.value FROM exact_clock WHERE attempt.id = %s",
            [status, error_code, attempt.id],
        )
        assert cursor.rowcount == 1
        cursor.execute(
            "UPDATE market_research_liveshadowstudy "
            "SET reserved_cost_micros = reserved_cost_micros - %s, "
            "charged_cost_micros = charged_cost_micros + %s, "
            "updated_at = clock_timestamp() WHERE id = %s",
            [
                attempt.reserved_cost_micros,
                attempt.reserved_cost_micros,
                attempt.search_run.study_id,
            ],
        )
        assert cursor.rowcount == 1
        cursor.execute(
            "UPDATE market_research_liveproviderquotawindow "
            "SET reserved_request_count = reserved_request_count - 1, "
            "consumed_request_count = consumed_request_count + 1, "
            "reserved_cost_micros = reserved_cost_micros - %s, "
            "charged_cost_micros = charged_cost_micros + %s, "
            "updated_at = clock_timestamp() WHERE id = %s",
            [attempt.reserved_cost_micros, attempt.reserved_cost_micros, attempt.quota_window_id],
        )
        assert cursor.rowcount == 1


def _clone_second_run(run: SearchRun) -> SearchRun:
    values = {
        field.attname: getattr(run, field.attname)
        for field in run._meta.concrete_fields
        if field.name not in {"id", "created_at", "updated_at"}
    }
    second_schedule = run.study.schedule_document["rounds"][1]["scheduled_for"]
    scheduled_for = datetime.fromisoformat(second_schedule)
    values.update(
        run_key=f"{run.organization.slug}-exact-fence-round-2",
        round_number=2,
        scheduled_for=scheduled_for,
        started_at=scheduled_for,
    )
    return SearchRun.objects.create(**values)


def test_reconcile_scope_is_exact_and_guc_or_connection_reuse_cannot_expand_it() -> None:
    _require_postgresql()
    own, _binding_row, _study_row, own_run, _admission, exact, _grant = _graph(
        "exact-fence-scope-own"
    )
    # Legacy begin/fail services are disabled
    # (LEGACY_PRODUCTION_SEARCH_START_DISABLED_USE_V2); drive the exact
    # broker dispatch + ledger failure settle instead, mirroring the demo
    # execution chain.
    dispatch = _issue(exact, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    _dispatch(dispatch)
    failure = _issue(exact, LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE)
    _settle_failure(
        failure,
        error_code="SCOPE_FIXTURE_RETRY",
        status=SearchAttemptStatus.FAILED_RETRYABLE,
    )
    same_run_other, _ = _reserve_production_search_attempt(
        organization_id=own.id,
        search_run_id=own_run.id,
        page_ordinal=1,
        attempt_ordinal=2,
        request_cursor=None,
    )
    same_tenant_other_run = _clone_second_run(own_run)
    other, _binding_row, _study_row, other_run, _admission, other_attempt, _grant = _graph(
        "exact-fence-scope-other"
    )
    issued = _issue(exact, LiveShadowOperationPhase.ATTEMPT_RECONCILE)

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        cursor.execute("SELECT set_config('showra.organization_id', %s, true)", [str(other.id)])
        _begin(issued)
        cursor.execute("SELECT id FROM market_research_searchattempt ORDER BY id")
        assert cursor.fetchall() == [(exact.id,)]
        cursor.execute("SELECT id FROM market_research_searchrun ORDER BY id")
        assert cursor.fetchall() == [(own_run.id,)]

    assert exact.id != same_run_other.id
    assert own_run.id != same_tenant_other_run.id
    assert own_run.id != other_run.id
    assert exact.id != other_attempt.id

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        cursor.execute("SELECT set_config('showra.organization_id', %s, true)", [str(own.id)])
        cursor.execute("SELECT public.growth_live_shadow_organization_id()")
        assert cursor.fetchone() == (None,)
        cursor.execute("SELECT id FROM market_research_searchattempt")
        assert cursor.fetchall() == []


def test_dispatch_scope_commits_only_intent_and_direct_ledger_start_is_rejected() -> None:
    _require_postgresql()
    _org, _binding, _study, _run, _admission, intent_attempt, intent_grant = _graph(
        "exact-fence-dispatch-intent-only"
    )
    intent_lease = _issue(intent_attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(intent_lease)
        # A direct ledger UPDATE in the dispatch phase is RLS-filtered to
        # zero rows before any BEFORE trigger runs: the intent stays
        # immutable and the attempt remains RESERVED.
        cursor.execute(
            "UPDATE market_research_searchattempt SET status = 'RUNNING', "
            "network_started_at = clock_timestamp(), updated_at = clock_timestamp() "
            "WHERE id = %s",
            [intent_attempt.id],
        )
        assert cursor.rowcount == 0
    intent_attempt.refresh_from_db()
    intent_grant.refresh_from_db()
    assert intent_attempt.status == SearchAttemptStatus.RESERVED
    assert intent_attempt.network_started_at is None
    assert intent_grant.status == "ISSUED"
    assert intent_grant.consumed_at is None
    assert intent_grant.consumed_by_worker == ""
    assert LiveShadowTenantScopeAudit.objects.filter(lease_id=intent_lease.lease_id).count() == 1

    _org, _binding, _study, _run, _admission, attempt, _grant = _graph(
        "exact-fence-ledger-attempt-start-rejected"
    )
    # Even inside ATTEMPT_FAILURE_SETTLE — the only phase whose UPDATE policy
    # lets the ledger role touch the attempt — forging a START (rewriting
    # network_started_at or status=RUNNING) is rejected with an explicit
    # DatabaseError: the attempt-scope state machine (RUNNING may only move to
    # SUCCEEDED/FAILED_*/AMBIGUOUS, never back to RUNNING) fires before the
    # reverse/writer guards can even evaluate the write.
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    _dispatch(dispatch)
    failure = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE)
    with (
        pytest.raises(DatabaseError, match="state transition is invalid"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(failure)
        cursor.execute(
            "UPDATE market_research_searchattempt SET status = 'RUNNING', "
            "network_started_at = clock_timestamp(), updated_at = clock_timestamp() "
            "WHERE id = %s",
            [attempt.id],
        )

    _org, _binding, _study, _run, _admission, attempt, _grant = _graph(
        "exact-fence-ledger-grant-consume-rejected"
    )
    # SearchExecutionGrant has no UPDATE policy and no ledger column grants
    # (0012's UPDATE_CONDITIONS covers study/attempt/quota only): direct
    # ledger consumption is denied at the permission layer — an explicit
    # DatabaseError before RLS even evaluates, in every phase, in any role.
    issued = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(issued)
        cursor.execute(
            "UPDATE market_research_searchexecutiongrant "
            "SET status = 'CONSUMED', consumed_at = clock_timestamp(), "
            "consumed_by_worker = %s, updated_at = clock_timestamp() "
            "WHERE search_attempt_id = %s",
            [WORKER_IDENTITY, attempt.id],
        )
    _grant.refresh_from_db()
    assert _grant.status == "ISSUED"
    assert _grant.consumed_at is None
    assert _grant.consumed_by_worker == ""

    _org, _binding, _study, _run, _admission, attempt, grant = _graph(
        "exact-fence-broker-start-completion"
    )
    issued = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    _dispatch(issued)
    attempt.refresh_from_db()
    grant.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.RUNNING
    assert attempt.network_started_at is not None
    assert grant.status == "CONSUMED"
    assert grant.consumed_at == attempt.network_started_at
    assert grant.consumed_by_worker == NETWORK_WORKER_IDENTITY
    assert LiveShadowTenantScopeAudit.objects.filter(lease_id=issued.lease_id).count() == 1


def test_phase_transition_attacks_and_direct_result_ingest_remain_disabled() -> None:
    _require_postgresql()
    _org, _binding, _study, _run, _admission, attempt, _grant = _graph("exact-fence-phase-attacks")
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)

    with _direct_ledger_connection() as direct:
        with direct.cursor() as cursor:
            cursor.execute("SELECT current_user, session_user")
            assert cursor.fetchone() == (
                LIVE_SHADOW_LEDGER_DB_ROLE,
                LIVE_SHADOW_LEDGER_DB_ROLE,
            )
            _direct_begin(cursor, dispatch)
            # Forging a terminal settle while the attempt is still in the
            # dispatch phase is RLS-filtered to zero rows before any BEFORE
            # trigger runs: the attack is silently impossible and the attempt
            # stays RESERVED with no ledger side effects.
            cursor.execute(
                "UPDATE market_research_searchattempt SET status = 'FAILED_TERMINAL', "
                "completed_at = clock_timestamp(), "
                "ledger_completed_at = clock_timestamp(), "
                "charged_cost_micros = reserved_cost_micros, "
                "error_code = 'FORGED_FAILURE', updated_at = clock_timestamp() "
                "WHERE id = %s",
                [attempt.id],
            )
            assert cursor.rowcount == 0
            cursor.execute(
                "SELECT status, network_started_at IS NULL "
                "FROM market_research_searchattempt WHERE id = %s",
                [attempt.id],
            )
            assert cursor.fetchone() == (SearchAttemptStatus.RESERVED, True)
        direct.rollback()

    _dispatch(dispatch)
    failure = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE)
    with (
        pytest.raises(DatabaseError, match="cannot create success or result data"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(failure)
        # 只伪造 status/completed_at，不碰 ledger_completed_at：该列是合法
        # settle 用 exact_clock CTE 锚定的数据库时间（growth_enforce_search_
        # attempt_production_v1 有 5 秒窗口），伪造 clock_timestamp() 在慢
        # 环境下会被 production_v1 先拦（"database time once"）而非本测试
        # 意图的阶段状态机（exact_phase "cannot create success"）。0024 的
        # CheckConstraint 要求 SUCCEEDED 带 ledger_completed_at，作为伪造
        # 被拒的第二道兜底。
        cursor.execute(
            "UPDATE market_research_searchattempt SET status = 'SUCCEEDED', "
            "completed_at = clock_timestamp(), "
            "charged_cost_micros = reserved_cost_micros, updated_at = clock_timestamp() "
            "WHERE id = %s",
            [attempt.id],
        )

    with pytest.raises(MarketResearchConflict, match="RESULT_INGEST_DISABLED_USE_EXACT_COMMIT"):
        _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RESULT_INGEST)

    _settle_failure(failure)


def test_post_commit_response_loss_uses_reissuable_read_only_reconcile() -> None:
    _require_postgresql()
    _org, _binding, _study, _run, _admission, attempt, _grant = _graph(
        "exact-fence-post-commit-reconcile"
    )
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    _dispatch(dispatch)

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(dispatch)

    first = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RECONCILE)
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(first)
        cursor.execute(
            "SELECT status, network_started_at IS NOT NULL "
            "FROM market_research_searchattempt WHERE id = %s",
            [attempt.id],
        )
        assert cursor.fetchone() == (SearchAttemptStatus.RUNNING, True)
        cursor.execute(
            "UPDATE market_research_searchattempt SET error_code = 'FORGED' WHERE id = %s",
            [attempt.id],
        )
        assert cursor.rowcount == 0

    second = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RECONCILE)
    assert second.revocation_epoch == first.revocation_epoch + 1
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(second)
        cursor.execute("SELECT id FROM market_research_searchattempt")
        assert cursor.fetchall() == [(attempt.id,)]


def test_revocation_epoch_replacement_is_single_winner_and_stale_token_fails() -> None:
    _require_postgresql()
    _org, _binding, _study, _run, _admission, attempt, _grant = _graph("exact-fence-epoch-race")
    original = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RECONCILE)
    revoke_live_shadow_tenant_access_lease(
        lease_id=original.lease_id,
        reason_code="CONTROL_PLANE_REISSUE",
    )
    barrier = threading.Barrier(2)

    def replace() -> tuple[str, int | str]:
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            issued = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RECONCILE)
            return "issued", issued.revocation_epoch
        except MarketResearchConflict as error:
            return "blocked", str(error)
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _index: replace(), range(2)))

    assert sorted(item[0] for item in outcomes) == ["blocked", "issued"]
    assert next(item[1] for item in outcomes if item[0] == "issued") == 2
    assert (
        LiveShadowTenantAccessLease.objects.filter(
            organization_id=attempt.organization_id,
            operation_ref=attempt.operation_key,
            operation_phase=LiveShadowOperationPhase.ATTEMPT_RECONCILE,
        ).count()
        == 2
    )

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(original)


def test_failure_settlement_survives_expired_reservation_and_paused_mandate() -> None:
    _require_postgresql()
    organization = _organization("exact-fence-post-expiry-settle")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    admission = issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"admission:{organization.slug}:short-search:v1",
        issuer_id="platform-policy-authority-v1",
        expires_at=timezone.now() + timedelta(minutes=5),
        request_limit_per_minute=2,
        cost_limit_micros_per_minute=2_000,
        max_cost_micros_per_request=1_000,
        reservation_ttl_seconds=60,
    )
    _wait_for_dispatch_headroom()
    attempt, _grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )
    dispatch = issue_live_shadow_tenant_access_lease(
        organization_id=organization.id,
        worker_identity=WORKER_IDENTITY,
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
        search_attempt_id=attempt.id,
        ttl_seconds=60,
    )
    _dispatch(dispatch)
    pending_run = _clone_second_run(run)
    pending_attempt, _pending_grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=pending_run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=pending_run.initial_cursor,
    )
    pending_dispatch = issue_live_shadow_tenant_access_lease(
        organization_id=organization.id,
        worker_identity=WORKER_IDENTITY,
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=pending_attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
        search_attempt_id=pending_attempt.id,
        ttl_seconds=60,
    )

    # Simulate the database clock crossing every frozen authorization boundary.
    # Production expiry fields are immutable, so test setup temporarily suppresses
    # user triggers while preserving PostgreSQL CHECK constraints, then restores
    # normal trigger enforcement before exercising either worker path.
    expired_at = market_research_services._database_now() - timedelta(microseconds=1)
    assert expired_at > attempt.reserved_at
    assert expired_at > pending_attempt.reserved_at
    assert expired_at > admission.issued_at
    assert expired_at > study.admitted_at
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        SearchAttempt.objects.filter(id__in=[attempt.id, pending_attempt.id]).update(
            reservation_expires_at=expired_at
        )
        admission.__class__.objects.filter(id=admission.id).update(expires_at=expired_at)
        study.__class__.objects.filter(id=study.id).update(expires_at=expired_at)
        cursor.execute("SET LOCAL session_replication_role = origin")
        GrowthMandate.objects.filter(id=study.mandate_id).update(status=MandateStatus.PAUSED)

    attempt.refresh_from_db()
    pending_attempt.refresh_from_db()
    admission.refresh_from_db()
    study.refresh_from_db()
    checked_at = market_research_services._database_now()
    assert attempt.reserved_at < attempt.reservation_expires_at < checked_at
    assert pending_attempt.reserved_at < pending_attempt.reservation_expires_at < checked_at
    assert admission.issued_at < admission.expires_at < checked_at
    assert study.admitted_at < study.expires_at < checked_at

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(pending_dispatch)

    failure = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE)
    _settle_failure(failure, error_code="POST_EXPIRY_NETWORK_FAILURE")
    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.FAILED_TERMINAL
    assert attempt.ledger_completed_at is not None


def test_network_role_has_zero_database_surface_and_reconcile_has_no_write_grants() -> None:
    _require_postgresql()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
        for (table,) in cursor.fetchall():
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_any_column_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [
                    NETWORK_ROLE,
                    table,
                    NETWORK_ROLE,
                    table,
                    NETWORK_ROLE,
                    table,
                    NETWORK_ROLE,
                    table,
                ],
            )
            assert cursor.fetchone() == (False, False, False, False)
        cursor.execute(
            "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
            [
                NETWORK_ROLE,
                "public.growth_live_shadow_begin_scope(text,text,text,text,text)",
            ],
        )
        assert cursor.fetchone() == (False,)
        cursor.execute(
            "SELECT has_table_privilege(%s, %s, 'INSERT'), "
            "has_any_column_privilege(%s, %s, 'UPDATE')",
            [
                LIVE_SHADOW_LEDGER_DB_ROLE,
                "market_research_searchpagereceipt",
                LIVE_SHADOW_LEDGER_DB_ROLE,
                "market_research_searchrun",
            ],
        )
        assert cursor.fetchone() == (False, False)


def test_broker_can_execute_only_three_security_definer_rpcs_via_all_acl_paths() -> None:
    _require_postgresql()
    expected = {
        "growth_broker_claim_network_dispatch_v2",
        "growth_broker_issue_network_dispatch_envelope_v2",
        "growth_broker_start_network_dispatch_v2",
    }
    secret_column_privileges = _attestation_secret_column_privileges()
    assert set(secret_column_privileges) == set(RUNTIME_ROLES)
    assert all(not can_select for can_select in secret_column_privileges.values())
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT role.rolname FROM pg_catalog.pg_roles AS role "
            "JOIN pg_catalog.pg_database AS database "
            "  ON database.datname = current_database() "
            "WHERE role.rolcanlogin AND NOT role.rolsuper "
            "AND role.oid <> database.datdba "
            "AND pg_catalog.has_database_privilege(role.oid, database.oid, 'CONNECT') "
            "AND NOT (role.rolname = ANY(%s)) ORDER BY role.rolname",
            [[*APPLICATION_ROLES, BROKER_ROLE]],
        )
        assert cursor.fetchall() == []
        cursor.execute(
            "SELECT role.rolname, "
            "pg_catalog.has_database_privilege(role.oid, database.oid, 'CONNECT'), "
            "pg_catalog.has_database_privilege(role.oid, database.oid, 'CREATE'), "
            "pg_catalog.has_database_privilege(role.oid, database.oid, 'TEMPORARY') "
            "FROM pg_catalog.pg_roles AS role "
            "JOIN pg_catalog.pg_database AS database "
            "  ON database.datname = current_database() "
            "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
            [[*APPLICATION_ROLES, BROKER_ROLE]],
        )
        runtime_database_acl = {
            role: (can_connect, can_create, can_use_temporary)
            for role, can_connect, can_create, can_use_temporary in cursor.fetchall()
        }
        assert set(runtime_database_acl) == {*APPLICATION_ROLES, BROKER_ROLE}
        assert all(privileges[0] for privileges in runtime_database_acl.values())
        for sensitive_role in (NETWORK_ROLE, LIVE_SHADOW_LEDGER_DB_ROLE, BROKER_ROLE):
            assert runtime_database_acl[sensitive_role] == (True, False, False)
        migration = import_module(
            "market_research.migrations.0012_live_shadow_exact_operation_fence"
        )
        cursor.execute(
            "SELECT role.rolname, signature.value "
            "FROM pg_catalog.pg_roles AS role "
            "CROSS JOIN unnest(%s::text[]) AS signature(value) "
            "WHERE role.rolname = ANY(%s) "
            "AND pg_catalog.has_function_privilege("
            "  role.oid, pg_catalog.to_regprocedure(signature.value), 'EXECUTE'"
            ") ORDER BY role.rolname, signature.value",
            [
                list(migration.ADVISORY_ACQUISITION_FUNCTIONS),
                [*APPLICATION_ROLES, BROKER_ROLE],
            ],
        )
        assert cursor.fetchall() == []
        cursor.execute(
            "SELECT role.rolname, "
            "pg_catalog.has_function_privilege(role.oid, "
            "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
            "pg_catalog.has_function_privilege(role.oid, "
            "  pg_catalog.to_regprocedure(%s), 'EXECUTE') "
            "FROM pg_catalog.pg_roles AS role "
            "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
            [
                migration.ACCOUNT_LOCK_WRAPPER,
                migration.RESERVATION_LOCK_WRAPPER,
                [*APPLICATION_ROLES, BROKER_ROLE],
            ],
        )
        wrapper_acl = {
            role: (account_allowed, reservation_allowed)
            for role, account_allowed, reservation_allowed in cursor.fetchall()
        }
        assert wrapper_acl == {
            role: (
                role
                in {
                    "showra_growth_dry_run",
                    "showra_growth_sandbox",
                    "showra_growth_live",
                },
                False,
            )
            for role in (*APPLICATION_ROLES, BROKER_ROLE)
        }
        cursor.execute(
            "SELECT pg_catalog.has_schema_privilege(%s, 'public', 'USAGE'), "
            "pg_catalog.has_schema_privilege(%s, 'public', 'CREATE'), "
            "pg_catalog.has_schema_privilege(%s, %s, 'USAGE'), "
            "pg_catalog.has_schema_privilege(%s, %s, 'CREATE'), "
            "EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_auth_members AS membership "
            " JOIN pg_catalog.pg_roles AS member_role "
            "   ON member_role.oid = membership.member "
            " WHERE member_role.rolname = %s"
            "), EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
            " WHERE namespace.nspowner = ("
            "   SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            " ) UNION ALL "
            " SELECT 1 FROM pg_catalog.pg_class AS relation "
            " WHERE relation.relowner = ("
            "   SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            " ) UNION ALL "
            " SELECT 1 FROM pg_catalog.pg_proc AS procedure "
            " WHERE procedure.proowner = ("
            "   SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            " ) UNION ALL "
            " SELECT 1 FROM pg_catalog.pg_type AS owned_type "
            " WHERE owned_type.typowner = ("
            "   SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            " )"
            ")",
            [
                BROKER_ROLE,
                BROKER_ROLE,
                BROKER_ROLE,
                BROKER_SCHEMA,
                BROKER_ROLE,
                BROKER_SCHEMA,
                *([BROKER_ROLE] * 5),
            ],
        )
        assert cursor.fetchone() == (False, False, True, False, False, False)

        cursor.execute(
            "SELECT role.rolname, EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_namespace AS namespace "
            " CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
            "   namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
            " )) AS acl "
            " WHERE namespace.nspname = 'public' "
            "   AND acl.grantee = role.oid AND acl.privilege_type = 'USAGE'"
            ") FROM pg_catalog.pg_roles AS role "
            "WHERE role.rolname = ANY(%s) ORDER BY role.rolname",
            [list(APPLICATION_ROLES)],
        )
        direct_application_usage = cursor.fetchall()
        assert {name for name, _allowed in direct_application_usage} == set(APPLICATION_ROLES)
        assert all(allowed for _name, allowed in direct_application_usage)

        cursor.execute(
            "SELECT database.datdba = ("
            "  SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
            "), pg_catalog.pg_has_role(current_user, namespace.nspowner, 'USAGE'), "
            "ARRAY("
            " SELECT role.rolname FROM pg_catalog.pg_roles AS role "
            " WHERE NOT role.rolsuper AND role.rolname <> current_user "
            " AND role.oid <> namespace.nspowner "
            " AND pg_catalog.has_schema_privilege(role.rolname, 'public', 'CREATE') "
            " ORDER BY role.rolname"
            ") FROM pg_catalog.pg_database AS database "
            "JOIN pg_catalog.pg_namespace AS namespace ON namespace.nspname = 'public' "
            "WHERE database.datname = current_database()"
        )
        assert cursor.fetchone() == (True, True, [])
        cursor.execute(
            "SELECT count(*) FROM pg_catalog.pg_proc AS procedure "
            "JOIN pg_catalog.pg_namespace AS namespace "
            "  ON namespace.oid = procedure.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND procedure.proname LIKE 'growth_%' "
            "AND procedure.proowner <> ("
            "  SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
            ")"
        )
        assert cursor.fetchone() == (0,)

        cursor.execute(
            "SELECT pg_catalog.has_database_privilege("
            "%s, current_database(), 'CONNECT'), "
            "pg_catalog.has_database_privilege(%s, current_database(), 'CREATE'), "
            "pg_catalog.has_database_privilege(%s, current_database(), 'TEMPORARY'), "
            "EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_database AS database "
            " WHERE database.datname = current_database() "
            " AND database.datdba = ("
            "   SELECT oid FROM pg_catalog.pg_roles WHERE rolname = %s"
            " )"
            ")",
            [BROKER_ROLE] * 4,
        )
        assert cursor.fetchone() == (True, False, False, False)

        cursor.execute(
            "SELECT c.relname, c.relkind, "
            "pg_catalog.has_table_privilege(%s, c.oid, 'SELECT'), "
            "pg_catalog.has_table_privilege(%s, c.oid, 'INSERT'), "
            "pg_catalog.has_any_column_privilege(%s, c.oid, 'UPDATE'), "
            "pg_catalog.has_table_privilege(%s, c.oid, 'DELETE') "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S') "
            "ORDER BY c.oid",
            [BROKER_ROLE] * 4,
        )
        for _name, _kind, can_select, can_insert, can_update, can_delete in cursor.fetchall():
            assert (can_select, can_insert, can_update, can_delete) == (
                False,
                False,
                False,
                False,
            )

        cursor.execute(
            "SELECT n.nspname, p.proname, p.prokind "
            "FROM pg_catalog.pg_proc AS p "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
            "WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_' "
            "AND pg_catalog.has_schema_privilege(%s, n.oid, 'USAGE') "
            "AND pg_catalog.has_function_privilege(%s, p.oid, 'EXECUTE') "
            "ORDER BY n.nspname, p.proname, p.oid",
            [BROKER_ROLE, BROKER_ROLE],
        )
        assert cursor.fetchall() == [(BROKER_SCHEMA, name, "f") for name in sorted(expected)]

        cursor.execute(
            "SELECT p.proname, p.prokind, p.prosecdef, "
            "coalesce(p.proconfig @> ARRAY['search_path=pg_catalog'], false), "
            "coalesce(p.proconfig @> ARRAY['row_security=off'], false), "
            "p.proowner = ("
            " SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user"
            "), "
            "pg_catalog.has_function_privilege(%s, p.oid, 'EXECUTE'), "
            "EXISTS ("
            " SELECT 1 FROM pg_catalog.aclexplode(coalesce("
            "   p.proacl, pg_catalog.acldefault('f', p.proowner)"
            " )) AS acl WHERE acl.grantee = 0 "
            " AND acl.privilege_type = 'EXECUTE'"
            ") FROM pg_catalog.pg_proc AS p "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
            "WHERE n.nspname = %s ORDER BY p.proname, p.oid",
            [BROKER_ROLE, BROKER_SCHEMA],
        )
        rpc_rows = cursor.fetchall()
        assert len(rpc_rows) == 3
        assert {row[0] for row in rpc_rows} == expected
        assert all(
            prokind == "f"
            and security_definer
            and pinned_path
            and row_security_off
            and owned_by_migration_authority
            and broker_execute
            and not public_execute
            for (
                _name,
                prokind,
                security_definer,
                pinned_path,
                row_security_off,
                owned_by_migration_authority,
                broker_execute,
                public_execute,
            ) in rpc_rows
        )

        cursor.execute(
            "SELECT EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_class AS relation "
            " JOIN pg_catalog.pg_namespace AS namespace "
            "   ON namespace.oid = relation.relnamespace "
            " WHERE namespace.nspname = %s"
            "), EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_type AS owned_type "
            " JOIN pg_catalog.pg_namespace AS namespace "
            "   ON namespace.oid = owned_type.typnamespace "
            " WHERE namespace.nspname = %s"
            ")",
            [BROKER_SCHEMA, BROKER_SCHEMA],
        )
        assert cursor.fetchone() == (False, False)

        cursor.execute(
            "SELECT count(*) FROM pg_catalog.pg_proc AS p "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' "
            "AND pg_catalog.has_schema_privilege(%s, n.oid, 'USAGE') "
            "AND pg_catalog.has_function_privilege(%s, p.oid, 'EXECUTE')",
            [BROKER_ROLE, BROKER_ROLE],
        )
        assert cursor.fetchone() == (0,)


@pytest.mark.parametrize(
    ("grantee_role", "target_rpc"),
    (
        ("showra_growth_dry_run", "CLAIM"),
        (NETWORK_ROLE, "ISSUE"),
        (LIVE_SHADOW_LEDGER_DB_ROLE, "START"),
    ),
)
def test_attestation_secret_column_grant_drifts_manifest_and_blocks_each_rpc(
    grantee_role: str,
    target_rpc: str,
) -> None:
    _require_postgresql()
    _organization_row, _binding, _study_row, _run, _admission, attempt, _grant = _graph(
        f"exact-fence-column-acl-{target_rpc.lower()}"
    )
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(dispatch)

    migration = import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")
    quoted_role = connection.ops.quote_name(grantee_role)
    tampered = False

    def grant_before_target(rpc_name: str) -> None:
        nonlocal tampered
        if rpc_name != target_rpc or tampered:
            return
        with connection.cursor() as cursor:
            cursor.execute(
                f"GRANT SELECT (hmac_secret) ON TABLE {BROKER_ATTESTATION_KEY_TABLE} "
                f"TO {quoted_role}"
            )
        tampered = True
        privileges = _attestation_secret_column_privileges()
        assert privileges == {role: role == grantee_role for role in sorted(RUNTIME_ROLES)}
        with (
            connection.cursor() as cursor,
            pytest.raises(
                RuntimeError,
                match="attestation-key authority drifted",
            ),
        ):
            migration._assert_broker_attestation_authority(cursor)

    try:
        with pytest.raises(psycopg.Error, match="authority manifest drifted"):
            _broker_start_dispatch(dispatch, before_rpc=grant_before_target)
        assert tampered
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                f"REVOKE SELECT (hmac_secret) ON TABLE {BROKER_ATTESTATION_KEY_TABLE} "
                f"FROM {quoted_role}"
            )

    restored_privileges = _attestation_secret_column_privileges()
    assert restored_privileges == {role: False for role in sorted(RUNTIME_ROLES)}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(pg_catalog.cardinality(attribute.attacl), 0) = 0 "
            "FROM pg_catalog.pg_attribute AS attribute "
            "WHERE attribute.attrelid = %s::regclass "
            "AND attribute.attname = 'hmac_secret'",
            [BROKER_ATTESTATION_KEY_TABLE],
        )
        assert cursor.fetchone() == (True,)
        migration._assert_broker_attestation_authority(cursor)

    recovered = _broker_start_dispatch(dispatch)
    assert recovered["disposition"] in {"STARTED", "ALREADY_STARTED"}


def test_provider_binding_single_field_raw_drift_blocks_fresh_authority() -> None:
    _require_postgresql()
    organization, binding, _study_row, _run, _admission, attempt, _grant = _graph(
        "exact-fence-provider-drift"
    )
    dispatch = _issue(attempt, LiveShadowOperationPhase.ATTEMPT_DISPATCH)
    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(dispatch)

    alternate_hash = "sha256:" + "f" * 64
    cases = {
        "access_method": "RAW_DRIFT_ACCESS",
        "authorization_basis": "RAW_DRIFT_AUTHORITY",
        "id": uuid4(),
        "binding_version": "raw-drift-binding-v2",
        "capability_hash": alternate_hash,
        "customer_side_effects": True,
        "customer_write_operations": True,
        "execution_mode": "DRY_RUN",
        "network_policy_hash": alternate_hash,
        "organization_id": uuid4(),
        "persisted_personal_data": True,
        "provider_contract_version": "raw-drift-contract-v2",
        "provider_id": "raw-drift-provider",
        "provider_version": "raw-drift-provider-v2",
        "redaction_policy_version": "raw-drift-redaction-v2",
        "registry_snapshot_hash": alternate_hash,
        "response_receipt_key_id": "raw-drift-receipt-key",
        "response_receipt_key_version": "raw-drift-receipt-v2",
        "simulation": True,
        "source_id": "raw-drift-source",
        "source_policy_hash": alternate_hash,
        "source_policy_id": "raw-drift-policy",
        "source_policy_set_hash": alternate_hash,
        "source_policy_version": "raw-drift-policy-v2",
        "supports_fetch": not binding.supports_fetch,
    }
    for field, value in cases.items():
        # A database constraint may reject an unsafe drift even earlier.  If
        # the raw owner UPDATE is legal, the fresh-authority fingerprint must
        # reject it before A can be signed.
        with pytest.raises(DatabaseError), transaction.atomic():
            SearchProviderBinding.objects.filter(id=binding.id).update(**{field: value})
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT public.growth_assert_network_dispatch_authority_fresh_v2("
                    "%s, %s, public.growth_live_shadow_monotonic_now())",
                    [organization.id, attempt.operation_key],
                )


def test_future_public_function_procedure_and_aggregate_are_invisible_to_broker() -> None:
    _require_postgresql()
    function_signature = "public.growth_exact_fence_future_function_v1()"
    procedure_signature = "public.growth_exact_fence_future_procedure_v1()"
    aggregate_signature = "public.growth_exact_fence_future_aggregate_v1(integer)"
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE FUNCTION public.growth_exact_fence_future_function_v1() "
            "RETURNS integer LANGUAGE sql IMMUTABLE AS 'SELECT 1'"
        )
        cursor.execute(
            "CREATE PROCEDURE public.growth_exact_fence_future_procedure_v1() "
            "LANGUAGE sql AS 'SELECT 1'"
        )
        cursor.execute(
            "CREATE AGGREGATE public.growth_exact_fence_future_aggregate_v1(integer) "
            "(SFUNC = pg_catalog.int4pl, STYPE = integer, INITCOND = '0')"
        )
        try:
            cursor.execute(
                "SELECT procedure.prokind, "
                "pg_catalog.has_function_privilege(%s, procedure.oid, 'EXECUTE') "
                "FROM pg_catalog.pg_proc AS procedure "
                "WHERE procedure.oid = ANY(ARRAY["
                " pg_catalog.to_regprocedure(%s), pg_catalog.to_regprocedure(%s), "
                " pg_catalog.to_regprocedure(%s)"
                "]::oid[]) ORDER BY procedure.prokind",
                [
                    BROKER_ROLE,
                    function_signature,
                    procedure_signature,
                    aggregate_signature,
                ],
            )
            rows = cursor.fetchall()
            assert {prokind for prokind, _execute in rows} == {"f", "p", "a"}
            # 0012 seals the schema owner's routine defaults globally, so a
            # future function/procedure/aggregate has neither schema visibility
            # nor an inherited PUBLIC EXECUTE path for the broker.
            assert all(not execute for _prokind, execute in rows)
            cursor.execute(
                "SELECT pg_catalog.has_schema_privilege(%s, 'public', 'USAGE')",
                [BROKER_ROLE],
            )
            assert cursor.fetchone() == (False,)

            broker_connection = _direct_broker_connection()
            broker_connection.autocommit = True
            try:
                for statement in (
                    "SELECT public.growth_exact_fence_future_function_v1()",
                    "CALL public.growth_exact_fence_future_procedure_v1()",
                    "SELECT public.growth_exact_fence_future_aggregate_v1(value) "
                    "FROM (VALUES (1)) AS input(value)",
                ):
                    with (
                        broker_connection.cursor() as broker_cursor,
                        pytest.raises(psycopg.Error, match="permission denied for schema"),
                    ):
                        broker_cursor.execute(statement)
            finally:
                broker_connection.close()
        finally:
            cursor.execute(f"DROP AGGREGATE {aggregate_signature}")
            cursor.execute(f"DROP PROCEDURE {procedure_signature}")
            cursor.execute(f"DROP FUNCTION {function_signature}")


def test_future_broker_schema_routines_do_not_inherit_execute_authority() -> None:
    _require_postgresql()
    function_signature = "growth_live_shadow_broker_v2.growth_exact_fence_future_function_v1()"
    procedure_signature = "growth_live_shadow_broker_v2.growth_exact_fence_future_procedure_v1()"
    aggregate_signature = (
        "growth_live_shadow_broker_v2.growth_exact_fence_future_aggregate_v1(integer)"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE FUNCTION growth_live_shadow_broker_v2."
            "growth_exact_fence_future_function_v1() "
            "RETURNS integer LANGUAGE sql IMMUTABLE AS 'SELECT 1'"
        )
        cursor.execute(
            "CREATE PROCEDURE growth_live_shadow_broker_v2."
            "growth_exact_fence_future_procedure_v1() LANGUAGE sql AS 'SELECT 1'"
        )
        cursor.execute(
            "CREATE AGGREGATE growth_live_shadow_broker_v2."
            "growth_exact_fence_future_aggregate_v1(integer) "
            "(SFUNC = pg_catalog.int4pl, STYPE = integer, INITCOND = '0')"
        )
        try:
            cursor.execute(
                "SELECT procedure.prokind, "
                "pg_catalog.has_function_privilege(%s, procedure.oid, 'EXECUTE') "
                "FROM pg_catalog.pg_proc AS procedure "
                "WHERE procedure.oid = ANY(ARRAY["
                " pg_catalog.to_regprocedure(%s), pg_catalog.to_regprocedure(%s), "
                " pg_catalog.to_regprocedure(%s)"
                "]::oid[]) ORDER BY procedure.prokind",
                [
                    BROKER_ROLE,
                    function_signature,
                    procedure_signature,
                    aggregate_signature,
                ],
            )
            rows = cursor.fetchall()
            assert {prokind for prokind, _execute in rows} == {"f", "p", "a"}
            assert all(not execute for _prokind, execute in rows)

            migration = import_module(
                "market_research.migrations.0012_live_shadow_exact_operation_fence"
            )
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {function_signature} TO {BROKER_ROLE}")
            with pytest.raises(
                RuntimeError,
                match="callable routine surface is not exactly three RPCs",
            ):
                migration._assert_broker_callable_surface(cursor)
            cursor.execute(f"REVOKE EXECUTE ON FUNCTION {function_signature} FROM {BROKER_ROLE}")

            broker_connection = _direct_broker_connection()
            broker_connection.autocommit = True
            try:
                for statement in (
                    "SELECT growth_live_shadow_broker_v2.growth_exact_fence_future_function_v1()",
                    "CALL growth_live_shadow_broker_v2.growth_exact_fence_future_procedure_v1()",
                    "SELECT growth_live_shadow_broker_v2."
                    "growth_exact_fence_future_aggregate_v1(value) "
                    "FROM (VALUES (1)) AS input(value)",
                ):
                    with (
                        broker_connection.cursor() as broker_cursor,
                        pytest.raises(psycopg.Error, match="permission denied"),
                    ):
                        broker_cursor.execute(statement)
            finally:
                broker_connection.close()
        finally:
            cursor.execute(f"DROP AGGREGATE {aggregate_signature}")
            cursor.execute(f"DROP PROCEDURE {procedure_signature}")
            cursor.execute(f"DROP FUNCTION {function_signature}")


def test_raw_owner_cannot_insert_production_attempt_or_grant_as_already_started() -> None:
    _require_postgresql()
    _organization_row, _binding, _study_row, _run, _admission, attempt, grant = _graph(
        "exact-fence-insert-started"
    )

    with (
        pytest.raises(DatabaseError, match="initial state must be RESERVED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO public.market_research_searchattempt "
            "SELECT (pg_catalog.jsonb_populate_record("
            "  NULL::public.market_research_searchattempt, "
            "  to_jsonb(original) || jsonb_build_object("
            "    'status', 'RUNNING', 'network_started_at', clock_timestamp()"
            "  )"
            ")).* FROM public.market_research_searchattempt AS original "
            "WHERE original.id = %s",
            [attempt.id],
        )

    with (
        pytest.raises(DatabaseError, match="initial state must be ISSUED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO public.market_research_searchexecutiongrant "
            "SELECT (pg_catalog.jsonb_populate_record("
            "  NULL::public.market_research_searchexecutiongrant, "
            "  to_jsonb(original) || jsonb_build_object("
            "    'status', 'CONSUMED', 'consumed_at', clock_timestamp(), "
            "    'consumed_by_worker', 'raw-owner-bypass'"
            "  )"
            ")).* FROM public.market_research_searchexecutiongrant AS original "
            "WHERE original.id = %s",
            [grant.id],
        )


def test_exact_operation_migration_downgrade_and_reupgrade_restore_contracts() -> None:
    _require_postgresql()

    def public_acl_snapshot():
        migration = import_module(
            "market_research.migrations.0012_live_shadow_exact_operation_fence"
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT format('%I.%I(%s)', n.nspname, p.proname, "
                "pg_catalog.pg_get_function_identity_arguments(p.oid)), "
                "p.prokind, owner_role.rolname, "
                "(SELECT coalesce(jsonb_agg(jsonb_build_object("
                "  'grantor', grantor_role.rolname::text, "
                "  'grantee', coalesce(grantee_role.rolname::text, 'PUBLIC'), "
                "  'privilege_type', acl.privilege_type, "
                "  'is_grantable', acl.is_grantable"
                ") ORDER BY grantor_role.rolname, "
                "coalesce(grantee_role.rolname::text, 'PUBLIC'), "
                "acl.privilege_type, acl.is_grantable), '[]'::jsonb) "
                "FROM pg_catalog.aclexplode(coalesce("
                "  p.proacl, pg_catalog.acldefault('f', p.proowner)"
                ")) AS acl "
                "JOIN pg_catalog.pg_roles AS grantor_role "
                "  ON grantor_role.oid = acl.grantor "
                "LEFT JOIN pg_catalog.pg_roles AS grantee_role "
                "  ON grantee_role.oid = acl.grantee) "
                "FROM pg_catalog.pg_proc AS p "
                "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace "
                "JOIN pg_catalog.pg_roles AS owner_role ON owner_role.oid = p.proowner "
                "WHERE n.nspname = 'public' ORDER BY 1"
            )
            routines = tuple(
                (
                    *row[:-1],
                    migration._decode_routine_acl_document(
                        row[-1],
                        label="0012 PostgreSQL test routine ACL",
                    ),
                )
                for row in cursor.fetchall()
            )
            cursor.execute(
                "SELECT defaults.defaclacl::text "
                "FROM pg_catalog.pg_roles AS roles "
                "LEFT JOIN pg_catalog.pg_default_acl AS defaults "
                "  ON defaults.defaclrole = roles.oid "
                " AND defaults.defaclnamespace = 0 "
                " AND defaults.defaclobjtype = 'f' "
                "WHERE roles.rolname = current_user"
            )
            default_routine_acl = cursor.fetchone()[0]
            cursor.execute(
                "SELECT owner_role.rolname "
                "FROM pg_catalog.pg_namespace AS namespace "
                "JOIN pg_catalog.pg_roles AS owner_role "
                "  ON owner_role.oid = namespace.nspowner "
                "WHERE namespace.nspname = 'public'"
            )
            schema_owner = cursor.fetchone()[0]
            cursor.execute(
                "SELECT coalesce(grantee_role.rolname::text, 'PUBLIC'), "
                "acl.privilege_type, acl.is_grantable "
                "FROM pg_catalog.pg_namespace AS namespace "
                "CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
                " namespace.nspacl, pg_catalog.acldefault('n', namespace.nspowner)"
                ")) AS acl "
                "LEFT JOIN pg_catalog.pg_roles AS grantee_role "
                " ON grantee_role.oid = acl.grantee "
                "WHERE namespace.nspname = 'public' "
                "ORDER BY 1, 2, 3"
            )
            schema_acl = (schema_owner, tuple(cursor.fetchall()))
            cursor.execute(
                "SELECT pg_catalog.to_regnamespace(%s) IS NOT NULL",
                [BROKER_SCHEMA],
            )
            broker_schema_exists = cursor.fetchone()[0]
        return routines, default_routine_acl, schema_acl, broker_schema_exists

    existing_procedure = "public.growth_exact_fence_existing_procedure_v1()"
    existing_aggregate = "public.growth_exact_fence_existing_aggregate_v1(integer)"
    try:
        call_command(
            "migrate",
            "market_research",
            "0011_live_shadow_tenant_capability_scope",
            interactive=False,
            verbosity=0,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE PROCEDURE public.growth_exact_fence_existing_procedure_v1() "
                "LANGUAGE sql AS 'SELECT 1'"
            )
            cursor.execute(
                "CREATE AGGREGATE public.growth_exact_fence_existing_aggregate_v1(integer) "
                "(SFUNC = pg_catalog.int4pl, STYPE = integer, INITCOND = '0')"
            )
            cursor.execute(
                "SELECT to_regprocedure(%s), to_regprocedure(%s)",
                [
                    "public.growth_live_shadow_begin_scope(text,text,text,text)",
                    "public.growth_live_shadow_begin_scope(text,text,text,text,text)",
                ],
            )
            legacy_function, exact_function = cursor.fetchone()
            assert legacy_function is not None
            assert exact_function is None
            cursor.execute(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' "
                "AND table_name = 'market_research_liveshadowtenantaccesslease' "
                "AND column_name = 'operation_phase'"
            )
            assert cursor.fetchone() == (0,)
        baseline_acl = public_acl_snapshot()
        assert baseline_acl[-1] is False
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT target.signature, "
                "format('%%I.%%I(%%s)', namespace.nspname, procedure.proname, "
                "pg_catalog.pg_get_function_identity_arguments(procedure.oid)) "
                "FROM unnest(%s::text[]) AS target(signature) "
                "JOIN pg_catalog.pg_proc AS procedure "
                "  ON procedure.oid = pg_catalog.to_regprocedure(target.signature) "
                "JOIN pg_catalog.pg_namespace AS namespace "
                "  ON namespace.oid = procedure.pronamespace "
                "ORDER BY 1",
                [
                    list(
                        import_module(
                            "market_research.migrations.0012_live_shadow_exact_operation_fence"
                        ).BASELINE_AFFECTED_ROUTINES
                    )
                ],
            )
            affected_routine_keys = dict(cursor.fetchall())
        assert len(affected_routine_keys) == 13
        hardened_routine_grantees = {
            affected_routine_keys[
                "public.growth_validate_market_research_quota_accounting()"
            ]: "OWNER_ONLY",
            affected_routine_keys[
                "public.growth_validate_market_research_study_accounting()"
            ]: "OWNER_ONLY",
            affected_routine_keys[
                "public.growth_live_shadow_organization_id()"
            ]: "OWNER_AND_LEDGER",
            affected_routine_keys[
                "public.growth_live_shadow_lock_search_associations(uuid,uuid,uuid)"
            ]: "OWNER_AND_LEDGER",
            affected_routine_keys[
                "public.growth_live_shadow_assessment_gates_pass(uuid,uuid)"
            ]: "OWNER_AND_LEDGER",
        }
        call_command(
            "migrate",
            "market_research",
            "0012_live_shadow_exact_operation_fence",
            interactive=False,
            verbosity=0,
        )
        installed_acl = public_acl_snapshot()
        assert installed_acl[1] != baseline_acl[1]
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS ("
                "  SELECT 1 FROM pg_catalog.pg_roles AS owner_role "
                "  LEFT JOIN pg_catalog.pg_default_acl AS defaults "
                "    ON defaults.defaclrole = owner_role.oid "
                "   AND defaults.defaclnamespace = 0 "
                "   AND defaults.defaclobjtype = 'f' "
                "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
                "    defaults.defaclacl, pg_catalog.acldefault('f', owner_role.oid)"
                "  )) AS acl "
                "  WHERE owner_role.rolname = current_user "
                "    AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'"
                ")"
            )
            assert cursor.fetchone() == (False,)
        baseline_routines = {row[0]: row[1:] for row in baseline_acl[0]}
        installed_routines = {row[0]: row[1:] for row in installed_acl[0]}
        dropped_legacy = affected_routine_keys[
            "public.growth_live_shadow_begin_scope(text,text,text,text)"
        ]
        for preserved_routine, baseline_routine_acl in baseline_routines.items():
            if preserved_routine == dropped_legacy:
                assert preserved_routine not in installed_routines
                continue
            if preserved_routine in hardened_routine_grantees:
                continue
            assert installed_routines[preserved_routine] == baseline_routine_acl
        for hardened_routine, expected_grantees in hardened_routine_grantees.items():
            prokind, owner_name, acl_document = installed_routines[hardened_routine]
            assert prokind == "f"
            grantees = {acl["grantee"] for acl in acl_document}
            if expected_grantees == "OWNER_ONLY":
                assert grantees == {owner_name}
            else:
                assert grantees == {owner_name, LIVE_SHADOW_LEDGER_DB_ROLE}
            assert all(acl["grantor"] == owner_name for acl in acl_document)
            assert all(acl["privilege_type"] == "EXECUTE" for acl in acl_document)
        assert installed_acl[-1] is True
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_catalog.to_regnamespace(%s) IS NOT NULL, "
                "pg_catalog.has_schema_privilege(%s, 'public', 'USAGE'), "
                "pg_catalog.has_function_privilege(%s, "
                "pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "pg_catalog.to_regprocedure(%s), 'EXECUTE')",
                [
                    BROKER_SCHEMA,
                    BROKER_ROLE,
                    BROKER_ROLE,
                    existing_procedure,
                    BROKER_ROLE,
                    existing_aggregate,
                ],
            )
            assert cursor.fetchone() == (True, False, True, True)
        call_command(
            "migrate",
            "market_research",
            "0011_live_shadow_tenant_capability_scope",
            interactive=False,
            verbosity=0,
        )
        with connection.cursor() as cursor:
            legacy_signature = "public.growth_live_shadow_begin_scope(text,text,text,text)"
            cursor.execute(
                "SELECT EXISTS ("
                "  SELECT 1 FROM pg_catalog.pg_proc AS procedure "
                "  CROSS JOIN LATERAL pg_catalog.aclexplode(coalesce("
                "    procedure.proacl, pg_catalog.acldefault('f', procedure.proowner)"
                "  )) AS acl "
                "  WHERE procedure.oid = pg_catalog.to_regprocedure(%s) "
                "    AND acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'"
                "), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE'), "
                "pg_catalog.has_function_privilege(%s, "
                "  pg_catalog.to_regprocedure(%s), 'EXECUTE')",
                [
                    legacy_signature,
                    "showra_growth_dry_run",
                    legacy_signature,
                    "showra_growth_sandbox",
                    legacy_signature,
                    "showra_growth_live",
                    legacy_signature,
                    NETWORK_ROLE,
                    legacy_signature,
                    LIVE_SHADOW_LEDGER_DB_ROLE,
                    legacy_signature,
                    BROKER_ROLE,
                    legacy_signature,
                ],
            )
            assert cursor.fetchone() == (False, False, False, False, False, True, False)
        assert public_acl_snapshot() == baseline_acl
    finally:
        # 恢复到最新迁移，而不是 0012：0013～0024（operation_kind、fetch
        # fence、study scope region containment 等）在 migrate 回 0011 时
        # 也被 reverse 了，必须全部重放，否则后续测试会撞上 0021 的
        # fail-closed reverse 触发器（"migration was reversed"）。
        call_command(
            "migrate",
            "market_research",
            interactive=False,
            verbosity=0,
        )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT to_regprocedure(%s), to_regprocedure(%s)",
            [
                "public.growth_live_shadow_begin_scope(text,text,text,text)",
                "public.growth_live_shadow_begin_scope(text,text,text,text,text)",
            ],
        )
        legacy_function, exact_function = cursor.fetchone()
        assert legacy_function is None
        assert exact_function is not None
        cursor.execute(
            "SELECT pg_catalog.to_regnamespace(%s) IS NOT NULL",
            [BROKER_SCHEMA],
        )
        assert cursor.fetchone() == (True,)
        cursor.execute(f"DROP AGGREGATE IF EXISTS {existing_aggregate}")
        cursor.execute(f"DROP PROCEDURE IF EXISTS {existing_procedure}")


def test_exact_operation_downgrade_refuses_to_rewrite_capability_evidence() -> None:
    _require_postgresql()
    _org, _binding, _study, _run, _admission, attempt, _grant = _graph(
        "exact-fence-downgrade-evidence"
    )
    _issue(attempt, LiveShadowOperationPhase.ATTEMPT_RECONCILE)

    try:
        with pytest.raises(
            RuntimeError,
            match="downgrade blocked: exact-operation lease/audit evidence exists",
        ):
            call_command(
                "migrate",
                "market_research",
                "0011_live_shadow_tenant_capability_scope",
                interactive=False,
                verbosity=0,
            )
        # Django 反向迁移逐迁移提交：0013～0024 的 reverse 已在 0012 的
        # evidence 检查抛错前提交（记录删除、对象拆除、0021 fail-closed
        # 触发器残留），只有 0012 自身因异常回滚。这是迁移链 fail-closed
        # 的有意语义（污染库必须人工 migrate 恢复）——断言该语义真实
        # 生效，并记录污染已发生。
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM django_migrations "
                "WHERE app = 'market_research' "
                "AND name = '0021_study_scope_region_containment')"
            )
            assert cursor.fetchone() == (False,)
            cursor.execute("SELECT to_regclass('public.market_research_sourcefetchattempt')")
            assert cursor.fetchone() == (None,)
    finally:
        # 还原迁移链，否则后续测试会撞上 0021 的 fail-closed reverse
        # 触发器（"migration was reversed"）与缺失的 0018+ 对象。
        call_command(
            "migrate",
            "market_research",
            interactive=False,
            verbosity=0,
        )

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM django_migrations "
            "WHERE app = 'market_research' "
            "AND name = '0012_live_shadow_exact_operation_fence'), "
            "to_regprocedure(%s)",
            ["public.growth_live_shadow_begin_scope(text,text,text,text,text)"],
        )
        migration_applied, exact_function = cursor.fetchone()
        assert migration_applied is True
        assert exact_function is not None
