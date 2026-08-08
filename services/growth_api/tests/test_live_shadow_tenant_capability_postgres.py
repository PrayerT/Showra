from __future__ import annotations

import base64
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.utils import timezone

from market_research.models import (
    LIVE_SHADOW_LEDGER_DB_ROLE,
    LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
    LiveShadowOperationPhase,
    LiveShadowTenantAccessLease,
    LiveShadowTenantScopeAudit,
    SearchAttempt,
)
from market_research.services import (
    MarketResearchScopeError,
    begin_live_shadow_tenant_scope,
    issue_live_shadow_tenant_access_lease,
    revoke_live_shadow_tenant_access_lease,
)
from tests.test_live_shadow_exact_operation_fence_postgres import _graph as _exact_graph

pytestmark = pytest.mark.django_db(transaction=True)

NETWORK_ROLE = "showra_growth_live_shadow_network"
WORKER_IDENTITY = "live-shadow-ledger-worker-v1"
CAPABILITY_TABLES = (
    "market_research_liveshadowtenantaccesslease",
    "market_research_liveshadowtenantaccessrevocation",
    "market_research_liveshadowtenantscopeaudit",
)


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE Shadow tenant capabilities are PostgreSQL-only")


def _issue(organization, *, suffix: str, ttl_seconds: int = 30):
    del suffix
    attempt = SearchAttempt.objects.filter(organization=organization).latest("created_at")
    return issue_live_shadow_tenant_access_lease(
        organization_id=organization.id,
        worker_identity=WORKER_IDENTITY,
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_RECONCILE,
        search_attempt_id=attempt.id,
        ttl_seconds=ttl_seconds,
    )


def _reserved_attempt(slug: str):
    organization, _binding, _study, run, _admission, attempt, _grant = _exact_graph(slug)
    return organization, run, attempt, timezone.now()


def _set_ledger_role(cursor) -> None:
    cursor.execute(f'SET LOCAL ROLE "{LIVE_SHADOW_LEDGER_DB_ROLE}"')


def _begin(issued) -> None:
    begin_live_shadow_tenant_scope(
        raw_token=issued.raw_token,
        worker_identity=issued.worker_identity,
        purpose=issued.purpose,
        operation_ref=issued.operation_ref,
        operation_phase=issued.operation_phase,
    )


def test_token_is_256_bit_random_and_only_its_sha256_is_persisted() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("tenant-capability-token-storage")

    issued = _issue(organization, suffix="token-storage")
    lease = LiveShadowTenantAccessLease.objects.get(id=issued.lease_id)

    assert len(base64.urlsafe_b64decode(issued.raw_token + "=")) == 32
    assert lease.token_sha256 == (
        f"sha256:{hashlib.sha256(issued.raw_token.encode('ascii')).hexdigest()}"
    )
    serialized = repr(issued) + repr(lease.__dict__)
    assert issued.raw_token not in serialized
    assert not LiveShadowTenantAccessLease.objects.filter(
        token_sha256__contains=issued.raw_token
    ).exists()


def test_guc_set_reset_and_cross_tenant_values_cannot_forge_scope() -> None:
    _require_postgresql()
    own, _own_run, own_attempt, _now = _reserved_attempt("tenant-capability-guc-own")
    other, _other_run, other_attempt, _other_now = _reserved_attempt("tenant-capability-guc-other")
    issued = _issue(own, suffix="guc-attack")

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(other.id)],
        )
        cursor.execute("SELECT public.growth_live_shadow_organization_id()")
        assert cursor.fetchone() == (None,)
        cursor.execute("SELECT id FROM market_research_searchattempt ORDER BY id")
        assert cursor.fetchall() == []

        _begin(issued)
        for statement, parameters in (
            ("RESET showra.organization_id", None),
            ("SELECT set_config('showra.organization_id', %s, true)", [str(other.id)]),
            ("SELECT set_config('showra.organization_id', %s, true)", [str(own.id)]),
        ):
            cursor.execute(statement, parameters)
            cursor.execute("SELECT public.growth_live_shadow_organization_id()")
            assert cursor.fetchone() == (own.id,)
            cursor.execute("SELECT id FROM market_research_searchattempt ORDER BY id")
            assert cursor.fetchall() == [(own_attempt.id,)]
            assert other_attempt.id != own_attempt.id


@pytest.mark.parametrize(
    ("worker_identity", "purpose", "use_exact_operation"),
    (
        ("wrong-ledger-worker", LIVE_SHADOW_TENANT_SCOPE_PURPOSE, True),
        (WORKER_IDENTITY, "LIVE_SHADOW_OTHER_PURPOSE", True),
        (WORKER_IDENTITY, LIVE_SHADOW_TENANT_SCOPE_PURPOSE, False),
    ),
)
def test_exact_identity_purpose_and_operation_are_required(
    worker_identity: str,
    purpose: str,
    use_exact_operation: bool,
) -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt(
        f"tenant-capability-exact-{worker_identity.lower()}"
    )
    issued = _issue(organization, suffix="exact")
    operation_ref = (
        issued.operation_ref
        if use_exact_operation
        else issued.operation_ref.replace(":attempt:1", ":attempt:9")
    )

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        begin_live_shadow_tenant_scope(
            raw_token=issued.raw_token,
            worker_identity=worker_identity,
            purpose=purpose,
            operation_ref=operation_ref,
            operation_phase=issued.operation_phase,
        )


def test_wrong_database_role_and_direct_table_access_are_denied() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("tenant-capability-role-denied")
    issued = _issue(organization, suffix="role-denied")

    with (
        pytest.raises((DatabaseError, MarketResearchScopeError)),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(f'SET LOCAL ROLE "{NETWORK_ROLE}"')
        _begin(issued)

    for role in (LIVE_SHADOW_LEDGER_DB_ROLE, NETWORK_ROLE):
        for table in CAPABILITY_TABLES:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                    "has_table_privilege(%s, %s, 'INSERT'), "
                    "has_any_column_privilege(%s, %s, 'UPDATE'), "
                    "has_table_privilege(%s, %s, 'DELETE')",
                    [role, table, role, table, role, table, role, table],
                )
                assert cursor.fetchone() == (False, False, False, False)

    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        cursor.execute("SELECT count(*) FROM market_research_liveshadowtenantaccesslease")


def test_revoked_and_expired_capabilities_fail_closed() -> None:
    _require_postgresql()
    revoked_org, _run, _attempt, _now = _reserved_attempt("tenant-capability-revoked")
    revoked = _issue(revoked_org, suffix="revoked")
    revoke_live_shadow_tenant_access_lease(
        lease_id=revoked.lease_id,
        reason_code="CONTROL_PLANE_REVOKED",
    )

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(revoked)

    expired_org, _run, _attempt, _now = _reserved_attempt("tenant-capability-expired")
    expired = _issue(expired_org, suffix="expired", ttl_seconds=5)
    time.sleep(5.1)
    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        begin_live_shadow_tenant_scope(
            raw_token=expired.raw_token,
            worker_identity=WORKER_IDENTITY,
            purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
            operation_ref=expired.operation_ref,
            operation_phase=expired.operation_phase,
        )


def test_rollback_allows_retry_but_commit_prevents_replay() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("tenant-capability-transaction")
    issued = _issue(organization, suffix="transaction")

    with (
        pytest.raises(RuntimeError, match="force rollback"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(issued)
        raise RuntimeError("force rollback")
    assert not LiveShadowTenantScopeAudit.objects.filter(lease_id=issued.lease_id).exists()

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(issued)
        cursor.execute("SELECT public.growth_live_shadow_organization_id()")
        assert cursor.fetchone() == (organization.id,)

    audit = LiveShadowTenantScopeAudit.objects.get(lease_id=issued.lease_id)
    assert audit.invoker_current_user == LIVE_SHADOW_LEDGER_DB_ROLE
    assert audit.invoker_session_user
    assert audit.backend_pid > 0
    assert audit.transaction_id > 0

    with (
        pytest.raises(MarketResearchScopeError, match="TENANT_CAPABILITY_REJECTED"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_ledger_role(cursor)
        _begin(issued)


def test_concurrent_consumers_have_one_commit_winner() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("tenant-capability-concurrent")
    issued = _issue(organization, suffix="concurrent")
    barrier = threading.Barrier(2)

    def consume() -> str:
        close_old_connections()
        try:
            with transaction.atomic(), connections["default"].cursor() as cursor:
                _set_ledger_role(cursor)
                barrier.wait(timeout=10)
                begin_live_shadow_tenant_scope(
                    raw_token=issued.raw_token,
                    worker_identity=issued.worker_identity,
                    purpose=issued.purpose,
                    operation_ref=issued.operation_ref,
                    operation_phase=issued.operation_phase,
                )
            return "committed"
        except MarketResearchScopeError:
            return "rejected"
        finally:
            connections["default"].close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(lambda _index: consume(), range(2)))

    assert outcomes == ["committed", "rejected"]
    assert LiveShadowTenantScopeAudit.objects.filter(lease_id=issued.lease_id).count() == 1


def test_connection_reuse_and_new_transaction_have_no_scope_residue() -> None:
    _require_postgresql()
    first_org, _run, _attempt, _now = _reserved_attempt("tenant-capability-reuse-first")
    second_org, _run, second_attempt, _now = _reserved_attempt("tenant-capability-reuse-second")
    first = _issue(first_org, suffix="reuse-first")
    second = _issue(second_org, suffix="reuse-second")

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        _begin(first)
        cursor.execute("SELECT public.growth_live_shadow_organization_id()")
        assert cursor.fetchone() == (first_org.id,)

    with transaction.atomic(), connection.cursor() as cursor:
        _set_ledger_role(cursor)
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(second_org.id)],
        )
        cursor.execute("SELECT public.growth_live_shadow_organization_id()")
        assert cursor.fetchone() == (None,)
        cursor.execute("SELECT id FROM market_research_searchattempt")
        assert cursor.fetchall() == []
        _begin(second)
        cursor.execute("SELECT id FROM market_research_searchattempt")
        assert cursor.fetchall() == [(second_attempt.id,)]


def test_capability_records_are_database_append_only() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("tenant-capability-append-only")
    issued = _issue(organization, suffix="append-only")

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        LiveShadowTenantAccessLease.objects.filter(id=issued.lease_id).update(
            operation_ref="tenant-scope:mutated"
        )
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        LiveShadowTenantAccessLease.objects.filter(id=issued.lease_id).delete()
