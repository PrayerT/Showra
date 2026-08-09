from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from market_research.models import (
    LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
    LiveShadowOperationPhase,
    SearchAttempt,
    SearchExecutionGrant,
)
from market_research.services import (
    _reserve_production_search_attempt,
    begin_live_shadow_tenant_scope,
    finalize_production_search_round,
    issue_live_shadow_tenant_access_lease,
)
from tests.test_live_shadow_exact_operation_fence_postgres import (
    _dispatch,
    _settle_failure,
)
from tests.test_live_shadow_exact_operation_fence_postgres import _graph as _exact_graph
from tests.test_live_shadow_production_ledger import _production_graph
from tests.test_market_research_ledger import _organization

pytestmark = pytest.mark.django_db(transaction=True)

LEGACY_LIVE_ROLE = "showra_growth_live"
NETWORK_ROLE = "showra_growth_live_shadow_network"
LEDGER_ROLE = "showra_growth_live_shadow_ledger"
SPLIT_ROLES = (NETWORK_ROLE, LEDGER_ROLE)
GLOBAL_QUOTA_TABLE = "market_research_liveproviderquotawindow"
CAPABILITY_TABLES = {
    "market_research_liveshadowtenantaccesslease",
    "market_research_liveshadowtenantaccessrevocation",
    "market_research_liveshadowtenantscopeaudit",
}
# 0012 创建的纯函数访问面：无 RLS、无 policy、无任何角色授权。读写只
# 通过 SECURITY DEFINER broker RPC（growth_broker_*）与触发器进行。
FUNCTION_ONLY_TABLES = {
    "market_research_searchnetworkdispatchauthorization",
    "market_research_searchnetworkdispatchenvelopebinding",
}
# Ledger 列级 UPDATE 的完整表集合（真值来自 information_schema.
# role_column_grants：27 行授权 = quota 5 列 + study 3 列 + attempt 8 列 +
# fetch 11 列）。0012 的 UPDATE_CONDITIONS 只覆盖 study/attempt/quota，
# 0020 只覆盖 fetch；searchexecutiongrant 等其余 TENANT_TABLES 只有
# SELECT——0012 install 的 REVOKE ALL PRIVILEGES 会同时撤销列级授权。
LEDGER_UPDATE_TABLES = {
    "market_research_liveshadowstudy",
    "market_research_searchattempt",
    "market_research_sourcefetchattempt",
    GLOBAL_QUOTA_TABLE,
}
JOURNEY_FORBIDDEN_TABLES = {
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_deliveryattempt",
}


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE Shadow split-role guards are PostgreSQL-only")


def _market_tables() -> tuple[str, ...]:
    return tuple(
        sorted(
            model._meta.db_table for model in apps.get_app_config("market_research").get_models()
        )
    )


def _set_role(cursor, *, role: str, organization_id: UUID | None) -> None:
    cursor.execute(f'SET LOCAL ROLE "{role}"')
    if organization_id is not None:
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(organization_id)],
        )


def _tenant_capability(
    organization,
    *,
    operation_ref: str,
    operation_phase: str = LiveShadowOperationPhase.ATTEMPT_RECONCILE,
    worker_identity: str = "live-shadow-ledger-worker-v1",
):
    try:
        attempt = SearchAttempt.objects.get(
            organization=organization,
            operation_key=operation_ref,
        )
    except SearchAttempt.DoesNotExist:
        attempt = SearchAttempt.objects.filter(organization=organization).latest("created_at")
    return issue_live_shadow_tenant_access_lease(
        organization_id=organization.id,
        worker_identity=worker_identity,
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=attempt.operation_key,
        operation_phase=operation_phase,
        search_attempt_id=attempt.id,
    )


def _begin_tenant_capability(issued) -> None:
    begin_live_shadow_tenant_scope(
        raw_token=issued.raw_token,
        worker_identity=issued.worker_identity,
        purpose=issued.purpose,
        operation_ref=issued.operation_ref,
        operation_phase=issued.operation_phase,
    )


def _reserved_attempt(slug: str):
    organization, _binding_row, _study_row, run, _admission, attempt, _grant = _exact_graph(slug)
    now = timezone.now()
    return organization, run, attempt, now


def _visible_attempt_ids(*, role: str, organization_id: UUID | None) -> list[UUID]:
    issued = None
    if role == LEDGER_ROLE and organization_id is not None:
        organization_model = apps.get_model("organizations", "Organization")
        issued = _tenant_capability(
            organization_model.objects.get(id=organization_id),
            operation_ref=SearchAttempt.objects.filter(organization_id=organization_id)
            .latest("created_at")
            .operation_key,
        )
    with transaction.atomic(), connection.cursor() as cursor:
        _set_role(cursor, role=role, organization_id=organization_id)
        if issued is not None:
            _begin_tenant_capability(issued)
        cursor.execute("SELECT id FROM market_research_searchattempt ORDER BY id")
        return [row[0] for row in cursor.fetchall()]


def test_postgres_split_roles_have_strict_attributes_and_exact_table_matrix() -> None:
    _require_postgresql()
    with connection.cursor() as cursor:
        for role in SPLIT_ROLES:
            cursor.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, "
                "rolreplication, rolbypassrls, rolcanlogin "
                "FROM pg_roles WHERE rolname = %s",
                [role],
            )
            assert cursor.fetchone() == (False, False, False, False, False, False, True)
            cursor.execute(
                "SELECT count(*) FROM pg_auth_members AS membership "
                "JOIN pg_roles AS member ON member.oid = membership.member "
                "WHERE member.rolname = %s",
                [role],
            )
            assert cursor.fetchone() == (0,)

        for table in _market_tables():
            for role in (LEGACY_LIVE_ROLE, *SPLIT_ROLES):
                cursor.execute(
                    "SELECT "
                    "has_table_privilege(%s, %s, 'SELECT'), "
                    "has_table_privilege(%s, %s, 'INSERT'), "
                    "has_any_column_privilege(%s, %s, 'UPDATE'), "
                    "has_table_privilege(%s, %s, 'DELETE')",
                    [role, table, role, table, role, table, role, table],
                )
                actual = cursor.fetchone()
                if table in CAPABILITY_TABLES | FUNCTION_ONLY_TABLES:
                    # 0012 创建的纯函数访问面（authorization/envelope）与
                    # capability 表一样无 RLS、无 policy、无任何角色授权，
                    # 读写只通过 SECURITY DEFINER broker RPC。
                    assert actual == (False, False, False, False)
                elif role == LEDGER_ROLE:
                    assert actual == (
                        True,
                        False,
                        table in LEDGER_UPDATE_TABLES,
                        False,
                    )
                elif role == NETWORK_ROLE:
                    assert actual == (False, False, False, False)
                else:
                    assert actual == (False, False, False, False)

                cursor.execute(
                    "SELECT attname FROM pg_attribute "
                    "WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped "
                    "ORDER BY attnum",
                    [table],
                )
                for (column,) in cursor.fetchall():
                    cursor.execute(
                        "SELECT has_column_privilege(%s, %s, %s, 'SELECT')",
                        [role, table, column],
                    )
                    assert cursor.fetchone() == (
                        role == LEDGER_ROLE
                        and table not in CAPABILITY_TABLES | FUNCTION_ONLY_TABLES,
                    )

        for role in SPLIT_ROLES:
            for table in JOURNEY_FORBIDDEN_TABLES:
                cursor.execute(
                    "SELECT "
                    "has_table_privilege(%s, %s, 'SELECT'), "
                    "has_table_privilege(%s, %s, 'INSERT'), "
                    "has_any_column_privilege(%s, %s, 'UPDATE'), "
                    "has_table_privilege(%s, %s, 'DELETE')",
                    [role, table, role, table, role, table, role, table],
                )
                assert cursor.fetchone() == (False, False, False, False)


def test_postgres_ledger_rls_requires_consumed_exact_tenant_capability() -> None:
    _require_postgresql()
    own_organization, _own_run, own_attempt, _now = _reserved_attempt("split-role-scope-own-ledger")
    other_organization, _other_run, other_attempt, _other_now = _reserved_attempt(
        "split-role-scope-other-ledger"
    )

    assert _visible_attempt_ids(role=LEDGER_ROLE, organization_id=own_organization.id) == [
        own_attempt.id
    ]
    assert other_attempt.id not in _visible_attempt_ids(
        role=LEDGER_ROLE,
        organization_id=own_organization.id,
    )
    assert _visible_attempt_ids(role=LEDGER_ROLE, organization_id=None) == []
    assert _visible_attempt_ids(role=LEDGER_ROLE, organization_id=other_organization.id) == [
        other_attempt.id
    ]


def test_postgres_network_role_has_no_tenant_table_read_path() -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt("split-role-network-no-read")
    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_role(cursor, role=NETWORK_ROLE, organization_id=organization.id)
        cursor.execute("SELECT id FROM market_research_searchattempt")


@pytest.mark.parametrize("column", ("reserved_cost_micros", "reservation_document"))
def test_postgres_network_role_cannot_read_search_reservation_internals(column: str) -> None:
    _require_postgresql()
    organization, _run, _attempt, _now = _reserved_attempt(
        f"split-role-network-column-denied-{column}"
    )

    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_role(cursor, role=NETWORK_ROLE, organization_id=organization.id)
        cursor.execute(f'SELECT "{column}" FROM market_research_searchattempt')


def test_postgres_ledger_role_cannot_forge_cross_tenant_search_execution_grant() -> None:
    _require_postgresql()
    own_organization, _binding, _study_row, own_run, _own_admission = _production_graph(
        "split-role-search-grant-own"
    )
    _other_organization, _other_binding, _other_study, other_run, other_admission = (
        _production_graph("split-role-search-grant-other")
    )
    own_attempt, own_grant = _reserve_production_search_attempt(
        organization_id=own_organization.id,
        search_run_id=own_run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )
    _reserve_production_search_attempt(
        organization_id=other_run.organization_id,
        search_run_id=other_run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )
    assert own_grant.search_attempt_id == own_attempt.id

    columns = [field.column for field in SearchExecutionGrant._meta.concrete_fields]
    quoted_columns = ", ".join(connection.ops.quote_name(column) for column in columns)
    select_items: list[str] = []
    parameters = []
    for column in columns:
        if column == "id":
            select_items.append("%s")
            parameters.append(uuid4())
        elif column == "provider_admission_id":
            select_items.append("%s")
            parameters.append(other_admission.id)
        else:
            select_items.append(connection.ops.quote_name(column))
    parameters.append(own_grant.id)
    issued = _tenant_capability(
        own_organization,
        operation_ref=own_attempt.operation_key,
    )

    with (
        transaction.atomic(),
        pytest.raises(
            DatabaseError,
            match="permission denied|row-level security",
        ),
        connection.cursor() as cursor,
    ):
        _set_role(cursor, role=LEDGER_ROLE, organization_id=own_organization.id)
        _begin_tenant_capability(issued)
        cursor.execute(
            f"INSERT INTO market_research_searchexecutiongrant ({quoted_columns}) "
            f"SELECT {', '.join(select_items)} "
            "FROM market_research_searchexecutiongrant WHERE id = %s",
            parameters,
        )


def test_postgres_ledger_role_can_execute_search_only_production_service_path() -> None:
    _require_postgresql()
    organization, _binding, _study_row, run, _admission = _production_graph(
        "split-role-production-ledger-path"
    )
    attempt, grant = _reserve_production_search_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
    )
    dispatch = _tenant_capability(
        organization,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_DISPATCH,
        worker_identity="no-socket-network-worker-v1",
    )

    _dispatch(dispatch)
    attempt.refresh_from_db()
    grant.refresh_from_db()

    failure = _tenant_capability(
        organization,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_FAILURE_SETTLE,
    )
    _settle_failure(failure, error_code="NO_SOCKET_CONFORMANCE_PROVIDER")
    attempt.refresh_from_db()

    terminal_run, decision = finalize_production_search_round(
        organization_id=organization.id,
        search_run_id=run.id,
        error_code="SEARCH_ONLY_CONFORMANCE_FAILURE",
    )

    assert attempt.status == "FAILED_TERMINAL"
    assert grant.status == "CONSUMED"
    assert attempt.ledger_completed_at is not None
    assert terminal_run.status == "FAILED"
    assert decision.action == "STOP"


def test_postgres_ledger_role_can_commit_the_signed_service_path() -> None:
    _require_postgresql()
    organization, _binding_row, _study_row, _run, _admission, attempt, _grant = _exact_graph(
        "split-role-ledger-service-path"
    )
    issued = _tenant_capability(
        organization,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_RECONCILE,
    )

    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_role(cursor, role=LEDGER_ROLE, organization_id=organization.id)
        _begin_tenant_capability(issued)
        cursor.execute(
            "INSERT INTO market_research_searchpagereceipt "
            "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
            "correlation_id) VALUES (%s, clock_timestamp(), clock_timestamp(), %s, "
            "'LIVE', false, %s)",
            [uuid4(), organization.id, uuid4()],
        )


ATTACKS = (
    (
        "fake-page-hmac",
        "INSERT INTO market_research_searchpagereceipt "
        "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
        "correlation_id, provider_receipt_hmac) "
        "VALUES (%s, %s, %s, %s, 'LIVE', false, %s, %s)",
        lambda organization_id, now: [
            uuid4(),
            now,
            now,
            organization_id,
            uuid4(),
            f"hmac-sha256:{'0' * 64}",
        ],
    ),
    (
        "pii-candidate",
        "INSERT INTO market_research_searchcandidateobservation "
        "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
        "correlation_id, legal_name_hint, sanitized_snippet) "
        "VALUES (%s, %s, %s, %s, 'LIVE', false, %s, %s, %s)",
        lambda organization_id, now: [
            uuid4(),
            now,
            now,
            organization_id,
            uuid4(),
            "张三",
            "联系电话 13800138000",
        ],
    ),
    (
        "canary-qualification",
        "INSERT INTO market_research_shadowqualificationdecision "
        "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
        "correlation_id, recommendation) "
        "VALUES (%s, %s, %s, %s, 'LIVE', false, %s, 'CANARY_CANDIDATE')",
        lambda organization_id, now: [
            uuid4(),
            now,
            now,
            organization_id,
            uuid4(),
        ],
    ),
    (
        "terminal-strategy-append",
        "INSERT INTO market_research_liveshadowstrategydecision "
        "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
        "correlation_id, action, reason_codes) "
        "VALUES (%s, %s, %s, %s, 'LIVE', false, %s, 'STOP', '[]'::jsonb)",
        lambda organization_id, now: [
            uuid4(),
            now,
            now,
            organization_id,
            uuid4(),
        ],
    ),
    (
        "terminal-attempt-append",
        "INSERT INTO market_research_searchattempt "
        "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
        "correlation_id, status) "
        "VALUES (%s, %s, %s, %s, 'LIVE', false, %s, 'FAILED_TERMINAL')",
        lambda organization_id, now: [
            uuid4(),
            now,
            now,
            organization_id,
            uuid4(),
        ],
    ),
)


@pytest.mark.parametrize("role", (NETWORK_ROLE, LEGACY_LIVE_ROLE))
@pytest.mark.parametrize(("_case", "sql", "params_factory"), ATTACKS)
def test_postgres_network_and_legacy_live_cannot_forge_derived_or_terminal_rows(
    role: str,
    _case: str,
    sql: str,
    params_factory,
) -> None:
    _require_postgresql()
    organization = _organization(f"split-role-denied-{role}-{_case}")
    now: datetime = timezone.now()

    with (
        pytest.raises(DatabaseError, match="permission denied|row-level security"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        _set_role(cursor, role=role, organization_id=organization.id)
        cursor.execute(sql, params_factory(organization.id, now))
