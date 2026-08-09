from __future__ import annotations

import copy
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from django.apps import apps
from django.db import (
    DatabaseError,
    IntegrityError,
    close_old_connections,
    connection,
    connections,
    transaction,
)
from django.utils import timezone

from market_research.models import (
    LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
    LiveProviderQuotaWindow,
    LiveShadowOperationPhase,
    SearchAttempt,
    SearchProviderBinding,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    begin_live_shadow_tenant_scope,
    begin_search_attempt_network,
    issue_live_shadow_tenant_access_lease,
    load_frozen_search_execution_request,
)
from tests.test_live_shadow_exact_operation_fence_postgres import _graph as _exact_graph
from tests.test_market_research_ledger import (
    _binding,
    _organization,
    _reserve_attempt,
    _start_search,
    _study,
)

pytestmark = pytest.mark.django_db(transaction=True)

MODE_ROLES = (
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live",
)
LIVE_ROLE = "showra_growth_live"
LEDGER_ROLE = "showra_growth_live_shadow_ledger"
NETWORK_ROLE = "showra_growth_live_shadow_network"
PLATFORM_TABLE = "market_research_liveproviderquotawindow"
TRUSTED_WRITER_TABLES = {
    "market_research_searchproviderbinding",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_shadowqualificationdecision",
    "market_research_qualificationevidencelink",
}
MUTABLE_TABLES = {
    "market_research_liveshadowstudy",
    "market_research_searchrun",
    "market_research_searchattempt",
    "market_research_searchcandidateobservation",
    PLATFORM_TABLE,
}
CAPABILITY_TABLES = {
    "market_research_liveshadowtenantaccesslease",
    "market_research_liveshadowtenantaccessrevocation",
    "market_research_liveshadowtenantscopeaudit",
}
# 0012 创建的纯函数访问面：无 RLS、无 policy、无任何角色授权。读写只
# 通过 SECURITY DEFINER broker RPC（growth_broker_*）与触发器进行；
# 0012 install 的 RLS/GRANT 循环只覆盖 TENANT_TABLES，不含这两张表。
FUNCTION_ONLY_TABLES = {
    "market_research_searchnetworkdispatchauthorization",
    "market_research_searchnetworkdispatchenvelopebinding",
}


def _require_postgresql() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("LIVE Shadow database guards are PostgreSQL-only")


def _tables() -> tuple[str, ...]:
    return tuple(
        sorted(
            model._meta.db_table for model in apps.get_app_config("market_research").get_models()
        )
    )


def _set_live_role(cursor, *, organization_id) -> None:
    cursor.execute(f'SET LOCAL ROLE "{LIVE_ROLE}"')
    cursor.execute(
        "SELECT set_config('showra.organization_id', %s, true)",
        [str(organization_id)],
    )


def _tenant_capability(organization, *, operation_ref: str):
    try:
        attempt = SearchAttempt.objects.get(
            organization=organization,
            operation_key=operation_ref,
        )
    except SearchAttempt.DoesNotExist:
        attempt = SearchAttempt.objects.filter(organization=organization).latest("created_at")
    return issue_live_shadow_tenant_access_lease(
        organization_id=organization.id,
        worker_identity="live-shadow-ledger-worker-v1",
        purpose=LIVE_SHADOW_TENANT_SCOPE_PURPOSE,
        operation_ref=attempt.operation_key,
        operation_phase=LiveShadowOperationPhase.ATTEMPT_RECONCILE,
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


def test_postgres_live_shadow_tables_have_exact_rls_and_privilege_matrix() -> None:
    _require_postgresql()
    own_organization, own_binding, _study, _run, _admission, own_attempt, _grant = _exact_graph(
        "market-postgres-role-isolation"
    )
    other_organization, other_binding, _study, _run, _admission, other_attempt, _grant = (
        _exact_graph("market-postgres-role-isolation-other")
    )
    # Ledger 列级 UPDATE 授权的完整表集合（真值来自
    # information_schema.role_column_grants：27 行授权 = quota 5 列 + study
    # 3 列 + attempt 8 列 + fetch 11 列）。0012 的 UPDATE_CONDITIONS 只覆盖
    # study/attempt/quota，0020 只覆盖 fetch；searchexecutiongrant 等其余
    # TENANT_TABLES 只有 SELECT——0012 install 的 REVOKE ALL PRIVILEGES
    # 会同时撤销列级授权，因此纯净安装状态下 ledger 只对这 4 张表有 UPDATE。
    exact_update_tables = {
        "market_research_liveshadowstudy",
        "market_research_searchattempt",
        "market_research_sourcefetchattempt",
        PLATFORM_TABLE,
    }

    with connection.cursor() as cursor:
        for table in _tables():
            cursor.execute(
                "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass",
                [f"public.{table}"],
            )
            if table in FUNCTION_ONLY_TABLES:
                assert cursor.fetchone() == (False,)
            else:
                assert cursor.fetchone() == (True,)
            cursor.execute(
                "SELECT policyname, cmd, roles, qual, with_check "
                "FROM pg_policies WHERE schemaname = 'public' AND tablename = %s",
                [table],
            )
            policies = cursor.fetchall()
            if table in CAPABILITY_TABLES | FUNCTION_ONLY_TABLES:
                assert policies == []
            else:
                assert policies
                ledger_policy_sql = " ".join(
                    f"{item[3]} {item[4]}" for item in policies if LEDGER_ROLE in item[2]
                )
                assert "growth_live_shadow_operation_resource_allowed" in ledger_policy_sql

            for role in (*MODE_ROLES, LEDGER_ROLE, NETWORK_ROLE):
                cursor.execute(
                    "SELECT "
                    "has_table_privilege(%s, %s, 'SELECT'), "
                    "has_table_privilege(%s, %s, 'INSERT'), "
                    "has_table_privilege(%s, %s, 'DELETE'), "
                    "has_any_column_privilege(%s, %s, 'UPDATE')",
                    [role, table, role, table, role, table, role, table],
                )
                actual = cursor.fetchone()
                if role == LEDGER_ROLE and table not in (CAPABILITY_TABLES | FUNCTION_ONLY_TABLES):
                    assert actual == (True, False, False, table in exact_update_tables)
                else:
                    assert actual == (False, False, False, False)

    with transaction.atomic(), connection.cursor() as cursor:
        issued = _tenant_capability(
            own_organization,
            operation_ref=own_attempt.operation_key,
        )
        cursor.execute(f'SET LOCAL ROLE "{LEDGER_ROLE}"')
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(own_organization.id)],
        )
        _begin_tenant_capability(issued)
        cursor.execute("SELECT id FROM public.market_research_searchproviderbinding ORDER BY id")
        assert cursor.fetchall() == [(own_binding.id,)]
        cursor.execute("SELECT id FROM public.market_research_searchattempt ORDER BY id")
        assert cursor.fetchall() == [(own_attempt.id,)]
        cursor.execute(
            "SELECT "
            "has_table_privilege(current_user, 'journeys_deliveryattempt', 'SELECT'), "
            "has_table_privilege(current_user, 'journeys_deliveryattempt', 'INSERT'), "
            "has_table_privilege(current_user, 'journeys_personalizedpageversion', 'INSERT')"
        )
        assert cursor.fetchone() == (False, False, False)

    assert other_binding.organization_id == other_organization.id
    assert other_attempt.organization_id == other_organization.id
    with (
        transaction.atomic(),
        pytest.raises(DatabaseError, match="permission denied"),
        connection.cursor() as cursor,
    ):
        cursor.execute('SET LOCAL ROLE "showra_growth_dry_run"')
        cursor.execute("SELECT count(*) FROM market_research_searchproviderbinding")


def test_postgres_result_rows_are_hard_blocked_without_verifiable_transfer_receipt() -> None:
    _require_postgresql()
    organization, _binding, _study, _run, _admission, attempt, _grant = _exact_graph(
        "market-postgres-result-hard-block"
    )
    issued = _tenant_capability(organization, operation_ref=attempt.operation_key)
    with (
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(f'SET LOCAL ROLE "{LEDGER_ROLE}"')
        _begin_tenant_capability(issued)
        cursor.execute(
            "INSERT INTO market_research_searchpagereceipt "
            "(id, created_at, updated_at, organization_id, execution_mode, simulation, "
            "correlation_id) VALUES (%s, clock_timestamp(), clock_timestamp(), %s, "
            "'LIVE', false, %s)",
            [uuid4(), organization.id, uuid4()],
        )


def test_postgres_global_provider_quota_is_atomic_across_organizations() -> None:
    _require_postgresql()
    now = timezone.now()
    runs = []
    for suffix in ("a", "b"):
        organization = _organization(f"market-postgres-global-quota-{suffix}")
        binding = _binding(organization)
        study, scheduled_for = _study(organization, now=now)
        runs.append(
            _start_search(
                organization=organization,
                binding=binding,
                study=study,
                scheduled_for=scheduled_for,
                now=now,
            )
        )

    barrier = threading.Barrier(2)

    def reserve(run):
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            attempt = _reserve_attempt(
                run=run,
                now=now,
                reservation_key=f"{run.run_key}:global-quota",
                request_limit=1,
            )
        except MarketResearchConflict as error:
            return "blocked", str(error)
        finally:
            connections["default"].close()
        return "reserved", str(attempt.id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve, runs))

    assert sorted(item[0] for item in results) == ["blocked", "reserved"]
    assert any("SEARCH_GLOBAL_REQUEST_QUOTA_EXHAUSTED" in item[1] for item in results)
    quota = LiveProviderQuotaWindow.objects.get()
    assert quota.reserved_request_count == 1
    assert quota.consumed_request_count == 0


def test_postgres_network_role_has_no_database_read_path() -> None:
    _require_postgresql()
    organization = _organization("market-postgres-network-request")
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
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="network-frozen-request",
    )
    begin_search_attempt_network(
        organization_id=organization.id,
        search_attempt_id=attempt.id,
        network_started_at=now,
    )

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET LOCAL ROLE "{NETWORK_ROLE}"')
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(organization.id)],
        )
        with pytest.raises(
            MarketResearchScopeError,
            match="LIVE_SHADOW_TENANT_CAPABILITY_REQUIRED",
        ):
            load_frozen_search_execution_request(
                organization_id=organization.id,
                search_attempt_id=attempt.id,
            )
        cursor.execute(
            "SELECT "
            "has_table_privilege(current_user, 'market_research_searchattempt', 'SELECT'), "
            "has_table_privilege(current_user, 'market_research_searchattempt', 'UPDATE'), "
            "has_table_privilege(current_user, 'market_research_searchpagereceipt', 'SELECT'), "
            "has_table_privilege(current_user, 'journeys_deliveryattempt', 'SELECT'), "
            "has_table_privilege(current_user, 'journeys_deliveryattempt', 'INSERT')"
        )
        assert cursor.fetchone() == (False, False, False, False, False)
        cursor.execute(
            "SELECT "
            "has_column_privilege(current_user, 'market_research_searchattempt', "
            "'execution_request_document', 'SELECT'), "
            "has_column_privilege(current_user, 'market_research_searchattempt', "
            "'execution_request_hash', 'SELECT'), "
            "has_column_privilege(current_user, 'market_research_searchattempt', "
            "'reserved_cost_micros', 'SELECT'), "
            "has_column_privilege(current_user, 'market_research_searchattempt', "
            "'reservation_document', 'SELECT')"
        )
        assert cursor.fetchone() == (False, False, False, False)

    wrong_organization = _organization("market-postgres-network-request-other")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'SET LOCAL ROLE "{NETWORK_ROLE}"')
        cursor.execute(
            "SELECT set_config('showra.organization_id', %s, true)",
            [str(wrong_organization.id)],
        )
        with pytest.raises(
            MarketResearchScopeError,
            match="LIVE_SHADOW_TENANT_CAPABILITY_REQUIRED",
        ):
            load_frozen_search_execution_request(
                organization_id=wrong_organization.id,
                search_attempt_id=attempt.id,
            )


@pytest.mark.parametrize(
    "table",
    [
        "market_research_searchpagereceipt",
        "market_research_searchcandidateobservation",
        "market_research_sourceevidencesnapshot",
        "market_research_shadowqualificationdecision",
        "market_research_qualificationevidencelink",
    ],
)
def test_postgres_live_role_cannot_forge_trusted_ledger_rows(table: str) -> None:
    _require_postgresql()
    organization = _organization(f"market-postgres-forge-{table.rsplit('_', 1)[-1]}")

    with (
        transaction.atomic(),
        pytest.raises(DatabaseError, match="permission denied"),
        connection.cursor() as cursor,
    ):
        _set_live_role(cursor, organization_id=organization.id)
        cursor.execute(f"INSERT INTO public.{table} DEFAULT VALUES")


def test_postgres_rejects_unsafe_binding_bulk_insert_and_owner_delete() -> None:
    _require_postgresql()
    organization = _organization("market-postgres-binding-guard")
    binding = _binding(organization)

    unsafe = copy.copy(binding)
    unsafe.id = uuid4()
    unsafe._state.adding = True
    unsafe.binding_version = "binding-unsafe-v2"
    unsafe.source_policy_document = {
        **binding.source_policy_document,
        "requires_captcha": True,
    }
    with (
        pytest.raises(
            IntegrityError,
            match="SearchProviderBinding sealed admission lineage is unsafe",
        ),
        transaction.atomic(),
    ):
        SearchProviderBinding.objects.bulk_create([unsafe])

    with (
        pytest.raises(DatabaseError, match="LIVE Shadow ledger records cannot be deleted"),
        transaction.atomic(),
    ):
        SearchProviderBinding.objects.filter(id=binding.id).delete()

    assert SearchProviderBinding.objects.filter(id=binding.id).exists()
