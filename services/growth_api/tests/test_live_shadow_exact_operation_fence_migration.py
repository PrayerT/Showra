from __future__ import annotations

import inspect
import json
from importlib import import_module
from pathlib import Path

import pytest


class _Cursor:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self._rows: list[tuple[str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, sql, params=None) -> None:
        normalized = " ".join(str(sql).split())
        self.statements.append(normalized)
        if normalized.startswith("SELECT count(*), coalesce(bool_and(schema_name = 'public')"):
            migration = _migration()
            self._rows = [
                (
                    len(migration.BASELINE_AFFECTED_ROUTINES),
                    True,
                    True,
                    True,
                    True,
                    sorted(migration.BASELINE_AFFECTED_ROUTINES),
                )
            ]
        elif normalized.startswith("WITH owner_role AS"):
            self._rows = [
                (
                    "showra",
                    True,
                    json.dumps(
                        [
                            {
                                "grantor": "showra",
                                "grantee": "showra",
                                "privilege_type": "EXECUTE",
                                "is_grantable": True,
                            }
                        ]
                    ),
                )
            ]
        elif normalized.startswith(
            "SELECT namespace.nspname, procedure.proname, procedure.prokind"
        ):
            self._rows = [
                ("growth_live_shadow_broker_v2", "growth_broker_claim_network_dispatch_v2", "f"),
                (
                    "growth_live_shadow_broker_v2",
                    "growth_broker_issue_network_dispatch_envelope_v2",
                    "f",
                ),
                ("growth_live_shadow_broker_v2", "growth_broker_start_network_dispatch_v2", "f"),
            ]
        elif normalized.startswith(
            "SELECT procedure.proname, procedure.prokind, procedure.prosecdef"
        ):
            self._rows = [
                ("growth_broker_claim_network_dispatch_v2", "f", True, True, True, True, False),
                (
                    "growth_broker_issue_network_dispatch_envelope_v2",
                    "f",
                    True,
                    True,
                    True,
                    True,
                    False,
                ),
                ("growth_broker_start_network_dispatch_v2", "f", True, True, True, True, False),
            ]
        elif normalized.startswith("SELECT pg_catalog.has_schema_privilege(%s, 'public', 'USAGE')"):
            self._rows = [(False, True, False, False, False, False, False)]
        elif normalized.startswith("SELECT role.rolname, EXISTS"):
            self._rows = [
                ("showra_growth_dry_run", True),
                ("showra_growth_live", True),
                ("showra_growth_live_shadow_ledger", True),
                ("showra_growth_live_shadow_network", True),
                ("showra_growth_sandbox", True),
            ]
        elif normalized.startswith("SELECT role.rolname, pg_catalog.has_database_privilege"):
            self._rows = [
                ("showra_growth_dry_run", True, False, False),
                ("showra_growth_live", True, False, False),
                ("showra_growth_live_shadow_broker", True, False, False),
                ("showra_growth_live_shadow_ledger", True, False, False),
                ("showra_growth_live_shadow_network", True, False, False),
                ("showra_growth_sandbox", True, False, False),
            ]
        elif normalized.startswith("SELECT role.rolname, pg_catalog.has_function_privilege"):
            self._rows = [
                ("showra_growth_dry_run", True, False),
                ("showra_growth_live", True, False),
                ("showra_growth_live_shadow_broker", False, False),
                ("showra_growth_live_shadow_ledger", False, False),
                ("showra_growth_live_shadow_network", False, False),
                ("showra_growth_sandbox", True, False),
            ]
        elif normalized.startswith("SELECT procedure.oid, procedure.prokind"):
            self._rows = [
                (1, "f", True, True, True, True),
                (2, "f", True, True, True, True),
            ]
        elif normalized.startswith("SELECT relation.relowner ="):
            self._rows = [(True, True, True, True)]
        elif normalized.startswith("WITH target(signature) AS ( VALUES"):
            self._rows = [("sha256:" + "a" * 64,)]
        elif normalized.startswith(
            "SELECT count(*), count(DISTINCT installation_id), min(key_epoch)"
        ):
            self._rows = [(1, 1, 1, 1, 1, True, True, True)]
        elif "FROM pg_roles" in normalized:
            self._rows = [
                ("showra_growth_live_shadow_ledger",),
                ("showra_growth_live_shadow_network",),
            ]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Connection:
    vendor = "postgresql"

    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor

    def cursor(self) -> _Cursor:
        return self._cursor


class _SchemaEditor:
    def __init__(self, cursor: _Cursor) -> None:
        self.connection = _Connection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


def _migration():
    return import_module("market_research.migrations.0012_live_shadow_exact_operation_fence")


def test_acl_json_decoder_accepts_psycopg_text_and_decoded_lists() -> None:
    migration = _migration()
    document = [
        {
            "grantor": "showra",
            "grantee": "showra",
            "privilege_type": "EXECUTE",
            "is_grantable": False,
        }
    ]

    assert migration._decode_routine_acl_document(document, label="0012 test ACL") == document
    assert (
        migration._decode_routine_acl_document(
            json.dumps(document),
            label="0012 test ACL",
        )
        == document
    )


@pytest.mark.parametrize(
    "document",
    (
        "not-json",
        "{}",
        "[]",
        '[{"grantor":"showra","grantor":"other","grantee":"showra",'
        '"privilege_type":"EXECUTE","is_grantable":false}]',
        [{"grantor": "showra"}],
        [
            {
                "grantor": "showra",
                "grantee": "showra",
                "privilege_type": "EXECUTE",
                "is_grantable": 1,
            }
        ],
        [
            {
                "grantor": "showra",
                "grantee": "showra",
                "privilege_type": "SELECT",
                "is_grantable": False,
            }
        ],
        [
            {
                "grantor": "showra",
                "grantee": "showra",
                "privilege_type": "EXECUTE",
                "is_grantable": False,
            },
            {
                "grantor": "showra",
                "grantee": "showra",
                "privilege_type": "EXECUTE",
                "is_grantable": False,
            },
        ],
    ),
)
def test_acl_json_decoder_fails_closed_on_invalid_json_or_shape(document) -> None:
    migration = _migration()

    with pytest.raises(RuntimeError, match="0012 test ACL"):
        migration._decode_routine_acl_document(document, label="0012 test ACL")


def test_exact_operation_migration_freezes_attempt_run_study_and_phase() -> None:
    migration = _migration()

    assert migration.Migration.dependencies == [
        ("market_research", "0011_live_shadow_tenant_capability_scope")
    ]
    sql = "\n".join(
        (
            migration.EXACT_CAPABILITY_GUARDS_SQL,
            migration.BEGIN_EXACT_SCOPE_SQL,
            migration.EXACT_OPERATION_CONTEXT_SQL,
        )
    )
    for binding in (
        "study_id",
        "search_run_id",
        "search_attempt_id",
        "operation_ref",
        "operation_phase",
    ):
        assert binding in sql
    assert "FOR UPDATE" in migration.BEGIN_EXACT_SCOPE_SQL
    assert "pg_backend_pid()" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert "txid_current()" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert "scope.consumed_at" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert migration.MONOTONIC_CLOCK_FUNCTION not in migration.EXACT_OPERATION_CONTEXT_SQL
    assert "market_research_liveshadowtenantaccessrevocation" in (
        migration.EXACT_OPERATION_CONTEXT_SQL
    )
    assert "SET row_security = off" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert "VOLATILE" in migration.EXACT_OPERATION_CONTEXT_SQL


def test_exact_operation_migration_installs_one_private_strict_monotonic_clock() -> None:
    migration = _migration()
    sql = migration.MONOTONIC_CLOCK_SQL

    assert "CREATE SEQUENCE public.growth_live_shadow_clock_v1" in sql
    assert "IF NOT EXISTS" not in sql
    assert "CACHE 1" in sql
    assert "NO CYCLE" in sql
    assert "PARALLEL UNSAFE" in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = pg_catalog, public" in sql
    assert "SET row_security = off" in sql
    assert "growth_live_shadow_clock_guard_v1" in sql
    assert "pg_try_advisory_lock(guard_key)" in sql
    assert sql.count("pg_advisory_unlock(guard_key)") == 3
    assert "greatest(wall_micros, previous_micros)" in sql
    assert "previous_micros + 1" not in sql
    assert "effective_micros::text || ' microseconds'" in sql

    authorization_sql = "\n".join(
        (
            migration.EXACT_CAPABILITY_GUARDS_SQL,
            migration.BEGIN_EXACT_SCOPE_SQL,
            migration.EXACT_OPERATION_CONTEXT_SQL,
            migration.EXACT_PHASE_TRANSITION_SQL,
            migration.SCOPE_COMPLETION_SQL,
        )
    )
    assert "clock_timestamp()" not in authorization_sql
    assert "logical_now_value" in authorization_sql


def test_monotonic_clock_seed_uses_committed_event_times_without_pumping() -> None:
    migration = _migration()
    sql = migration.INITIALIZE_MONOTONIC_CLOCK_SQL
    event_sql = sql.split("), clock_floor AS (", 1)[0]

    assert ") + 1 AS micros" not in sql
    assert ") AS micros" in sql
    for event_column in (
        "admitted_at",
        "issued_at",
        "started_at",
        "completed_at",
        "reserved_at",
        "network_started_at",
        "quota_released_at",
        "ledger_completed_at",
        "consumed_at",
        "revoked_at",
    ):
        assert event_column in event_sql
    for non_event_boundary in (
        "expires_at",
        "scheduled_at",
        "reservation_expires_at",
        "source_policy_expires_at",
    ):
        assert non_event_boundary not in event_sql


def test_begin_scope_uses_one_association_quota_attempt_lease_lock_order() -> None:
    migration = _migration()
    sql = migration.BEGIN_EXACT_SCOPE_SQL
    ordered_fragments = (
        "FROM public.portfolio_portfoliosnapshot\n         WHERE id = portfolio_id_value",
        "FROM public.portfolio_productsnapshot\n         WHERE id = product_id_value",
        "FROM public.teams_growthmandate\n         WHERE id = mandate_id_value",
        "FROM public.market_research_searchprovideradmission\n"
        "         WHERE id = provider_admission_id_value",
        "FROM public.market_research_liveshadowstudy\n         WHERE id = study_id_value",
        "FROM public.market_research_searchrun\n         WHERE id = run_id_value",
        "FROM public.market_research_liveproviderquotawindow\n"
        "             WHERE id = quota_window_id_value",
        "FROM public.market_research_searchattempt\n"
        "         WHERE id = lease_row.search_attempt_id",
        "FROM public.market_research_liveshadowtenantaccesslease\n         WHERE id = lease_row.id",
    )
    positions = [sql.index(fragment) for fragment in ordered_fragments]
    assert positions == sorted(positions)
    assert "Attempt first is the global lock order" not in sql


def test_direct_result_ingest_and_strategy_writes_are_disabled() -> None:
    migration = _migration()

    assert migration.ATTEMPT_RESULT_INGEST in migration.OPERATION_PHASES
    assert migration.ATTEMPT_RESULT_INGEST not in migration.READ_PHASES_SQL
    assert migration.INSERT_CONDITIONS == {}
    for table in (
        "market_research_searchpagereceipt",
        "market_research_searchcandidateobservation",
        "market_research_sourceevidencesnapshot",
        "market_research_legalentityidentity",
        "market_research_shadowqualificationdecision",
        "market_research_liveshadowstrategydecision",
    ):
        assert table not in migration.INSERT_CONDITIONS


def test_reconcile_is_exact_read_only_and_reissuable_after_consumption() -> None:
    migration = _migration()

    assert migration.ATTEMPT_RECONCILE in migration.OPERATION_PHASES
    assert migration.ATTEMPT_RECONCILE in migration.READ_PHASES_SQL
    assert migration.ATTEMPT_RECONCILE not in "\n".join(migration.UPDATE_CONDITIONS.values())
    assert f"NEW.operation_phase = '{migration.ATTEMPT_RECONCILE}'" in (
        migration.EXACT_CAPABILITY_GUARDS_SQL
    )
    assert f"NEW.operation_phase = '{migration.ATTEMPT_RECONCILE}'" in (
        migration.SCOPE_COMPLETION_SQL
    )


def test_failure_settlement_has_no_cross_attempt_or_result_write_surface() -> None:
    migration = _migration()

    assert "search_attempt_id = scope.scoped_search_attempt_id" in (
        migration.EXACT_OPERATION_CONTEXT_SQL
    )
    assert "provider_admission_id" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert "provider_binding_id" in migration.EXACT_OPERATION_CONTEXT_SQL
    assert set(migration.UPDATE_CONDITIONS) == {
        "market_research_liveshadowstudy",
        "market_research_searchattempt",
        migration.GLOBAL_QUOTA_TABLE,
    }
    assert (
        migration.ATTEMPT_FAILURE_SETTLE
        in migration.UPDATE_CONDITIONS["market_research_searchattempt"]
    )
    assert "market_research_searchcandidateobservation" not in migration.UPDATE_CONDITIONS
    assert "market_research_searchrun" not in migration.UPDATE_CONDITIONS


def test_deferred_accounting_uses_owner_visibility_not_worker_rls_projection() -> None:
    migration = _migration()
    sql = migration.ACCOUNTING_DEFINER_SQL

    assert sql.count("SECURITY DEFINER") == 2
    assert sql.count("SET search_path = pg_catalog, public") == 2
    assert sql.count("SET row_security = off") == 2
    assert "WHERE quota_window_id = quota_id" in sql
    assert "WHERE run.study_id = target_study_id" in sql


def test_install_replaces_org_wide_rls_with_exact_resource_policies() -> None:
    migration = _migration()
    cursor = _Cursor()

    migration.install_exact_operation_fence(None, _SchemaEditor(cursor))

    sql = "\n".join(cursor.statements)
    assert "growth_live_shadow_operation_resource_allowed" in sql
    assert "growth_live_shadow_begin_scope(text, text, text, text, text)" in sql
    assert "growth_exact_scope_completion_v1" in sql
    assert "DEFERRABLE INITIALLY DEFERRED" in sql
    assert "DROP FUNCTION public.growth_live_shadow_begin_scope(text, text, text, text)" in sql
    assert (
        'REVOKE ALL PRIVILEGES ON TABLE "organizations_organization" '
        'FROM "showra_growth_live_shadow_ledger"'
    ) in sql
    assert (
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM "
        '"showra_growth_live_shadow_network"'
    ) in sql
    for table in migration.TENANT_TABLES:
        select_statements = [
            statement
            for statement in cursor.statements
            if table in statement and "CREATE POLICY" in statement and "FOR SELECT" in statement
        ]
        assert len(select_statements) == 1
        assert "growth_live_shadow_operation_resource_allowed" in select_statements[0]
    for table in (
        "market_research_searchpagereceipt",
        "market_research_legalentityidentity",
        "market_research_liveshadowstrategydecision",
    ):
        assert not any(
            table in statement and "GRANT INSERT" in statement for statement in cursor.statements
        )


def test_operation_phase_unique_constraint_serializes_server_derived_epoch() -> None:
    migration = _migration()
    constraint = next(
        operation.constraint
        for operation in migration.Migration.operations
        if getattr(operation, "constraint", None) is not None
        and operation.constraint.name == "market_research_exact_lease_operation_uniq"
    )

    assert "operation_phase" in constraint.fields
    assert "revocation_epoch" in constraint.fields
    assert "worker_identity" not in constraint.fields
    assert "replacement_valid" in migration.EXACT_CAPABILITY_GUARDS_SQL
    assert "newer.revocation_epoch > lease_row.revocation_epoch" in (
        migration.BEGIN_EXACT_SCOPE_SQL
    )


def test_scope_completion_requires_atomic_dispatch_and_failure_settlement() -> None:
    migration = _migration()
    sql = migration.SCOPE_COMPLETION_SQL

    assert "attempt_row.status <> 'RESERVED'" in sql
    assert "grant_row.status <> 'ISSUED'" in sql
    assert "market_research_searchnetworkdispatchauthorization" in sql
    assert "grant_row.status <> 'CONSUMED'" in sql
    assert "ATTEMPT_FAILURE_SETTLE scope did not commit exact terminal state" in sql
    assert "attempt_row.charged_cost_micros <> attempt_row.reserved_cost_micros" in sql
    assert "Exact operation scope expired or was revoked before commit" in sql


def test_network_dispatch_models_and_guards_are_frozen_in_0012() -> None:
    migration = _migration()
    created_models = {
        operation.name
        for operation in migration.Migration.operations
        if operation.__class__.__name__ == "CreateModel"
    }

    assert "SearchNetworkDispatchAuthorization" in created_models
    assert "SearchNetworkDispatchEnvelopeBinding" in created_models
    sql = migration.NETWORK_DISPATCH_GUARDS_SQL
    assert "jsonb_object_length(NEW.authorization_document) <> 44" in sql
    assert "jsonb_object_length(NEW.binding_document) <> 19" in sql
    assert "showra.growth.network-dispatch-authorization.v2" in sql
    assert "showra.growth.network-dispatch-envelope-binding.v2" in sql
    assert "NEW.status <> 'ISSUED'" in sql
    assert "OLD.status <> 'ISSUED'" in sql
    assert "NEW.status <> 'STARTED'" in sql
    assert "growth_validate_network_dispatch_start_commit_v2" in sql
    assert "DEFERRABLE INITIALLY DEFERRED" not in sql


def test_network_dispatch_guards_lock_graph_before_sampling_fresh_time() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_GUARDS_SQL

    for function_name in (
        "growth_enforce_network_dispatch_authorization_v2",
        "growth_enforce_network_dispatch_envelope_v2",
        "growth_validate_network_dispatch_start_commit_v2",
    ):
        function_sql = sql.split(f"CREATE OR REPLACE FUNCTION public.{function_name}", 1)[1]
        function_sql = function_sql.split("CREATE OR REPLACE FUNCTION public.", 1)[0]
        assert function_sql.index("growth_lock_network_dispatch_authority_graph_v2") < (
            function_sql.index("growth_live_shadow_monotonic_now")
        )


def test_dispatch_tables_have_no_worker_acl_and_reverse_restores_advisory_defaults() -> None:
    migration = _migration()
    cursor = _Cursor()

    migration.install_exact_operation_fence(None, _SchemaEditor(cursor))

    sql = "\n".join(cursor.statements)
    for table in (
        "market_research_searchnetworkdispatchauthorization",
        "market_research_searchnetworkdispatchenvelopebinding",
    ):
        matching = [
            statement
            for statement in cursor.statements
            if table in statement and "REVOKE ALL PRIVILEGES ON TABLE" in statement
        ]
        assert len(matching) == 1
        assert "showra_growth_live_shadow_ledger" in matching[0]
        assert "showra_growth_live_shadow_network" in matching[0]
        assert "showra_growth_live_shadow_broker" in matching[0]
        assert not any(
            table in statement and "GRANT" in statement for statement in cursor.statements
        )
    assert "growth_network_dispatch_start_commit_v2" in sql

    reverse_source = inspect.getsource(migration.remove_exact_operation_fence)
    assert "GRANT EXECUTE ON FUNCTION {signature} TO PUBLIC" in reverse_source
    assert "DROP TABLE public.growth_live_shadow_clock_guard_v1" in reverse_source


def test_security_definer_worker_detection_cannot_use_definer_current_user_bypass() -> None:
    migration = _migration()
    lock_sql, assessment_sql = migration._exact_legacy_functions()
    sql = "\n".join(
        (
            migration.EXACT_PHASE_TRANSITION_SQL,
            lock_sql,
            assessment_sql,
        )
    )

    assert "SESSION_USER = CURRENT_USER" not in sql
    assert "SESSION_USER <> CURRENT_USER" not in sql
    assert sql.count("current_setting('role', true)") >= 4
    assert f"invoker_role <> '{migration.LEDGER_ROLE}'" in migration.EXACT_PHASE_TRANSITION_SQL


def test_broker_rpc_creation_order_is_explicit_and_clock_sql_is_isolated() -> None:
    migration = _migration()

    assert "growth_broker_issue_network_dispatch_envelope_v2" not in (migration.MONOTONIC_CLOCK_SQL)
    assert migration.MONOTONIC_CLOCK_SQL.count("CREATE OR REPLACE FUNCTION") == 1
    helper_sql = migration.NETWORK_DISPATCH_BROKER_RPC_SQL
    assert helper_sql.index("growth_assert_network_dispatch_broker_session_v2") < (
        helper_sql.index("growth_broker_claim_network_dispatch_v2")
    )
    execution_sql = migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL
    assert execution_sql.index("growth_broker_issue_network_dispatch_envelope_v2") < (
        execution_sql.index("growth_broker_start_network_dispatch_v2")
    )
    install_source = inspect.getsource(migration.install_exact_operation_fence)
    positions = [
        install_source.index(name)
        for name in (
            "MONOTONIC_CLOCK_SQL",
            "NETWORK_DISPATCH_GUARDS_SQL",
            "NETWORK_DISPATCH_BROKER_RPC_SQL",
            "NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL",
        )
    ]
    assert positions == sorted(positions)


def test_broker_role_has_dedicated_three_rpc_schema_and_no_public_visibility() -> None:
    migration = _migration()
    cursor = _Cursor()

    migration.install_exact_operation_fence(None, _SchemaEditor(cursor))
    sql = "\n".join(cursor.statements)
    assert migration.PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE in cursor.statements[0]
    assert migration.ROUTINE_ACL_SNAPSHOT_TABLE in cursor.statements[0]
    assert "CREATE TABLE" in cursor.statements[0]
    grants = [
        statement
        for statement in cursor.statements
        if "GRANT EXECUTE" in statement and migration.BROKER_ROLE in statement
    ]
    assert len(grants) == 3
    assert all("growth_broker_" in statement for statement in grants)
    assert (
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM "
        '"showra_growth_live_shadow_broker"'
    ) in sql
    assert (
        "REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM "
        '"showra_growth_live_shadow_broker"'
    ) in sql
    assert "growth_live_shadow_monotonic_now()" in sql
    assert "showra_growth_live_shadow_broker" in sql
    assert not any(
        "GRANT SELECT" in statement and migration.BROKER_ROLE in statement
        for statement in cursor.statements
    )
    assert "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public" not in sql
    assert "ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM" in sql
    assert migration.DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE in cursor.statements[0]
    assert migration.PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE in sql
    assert "REVOKE ALL PRIVILEGES ON SCHEMA public FROM PUBLIC" in sql
    assert 'REVOKE ALL PRIVILEGES ON SCHEMA public FROM "showra_growth_live_shadow_broker"' in sql
    assert (
        'GRANT USAGE ON SCHEMA "growth_live_shadow_broker_v2" TO "showra_growth_live_shadow_broker"'
    ) in sql
    assert 'GRANT USAGE ON SCHEMA public TO "showra_growth_live_shadow_broker"' not in sql
    assert 'CREATE SCHEMA "growth_live_shadow_broker_v2" AUTHORIZATION CURRENT_USER' in sql
    reverse_source = inspect.getsource(migration.remove_exact_operation_fence)
    assert "_restore_public_schema_acl(cursor, quote)" in reverse_source
    assert "DROP SCHEMA {quote(BROKER_SCHEMA)} RESTRICT" in reverse_source
    restore_source = inspect.getsource(migration._restore_public_schema_acl)
    assert "public_usage_grantable" in restore_source
    assert "public_create_grantable" in restore_source
    assert "ALTER DEFAULT PRIVILEGES" not in restore_source
    assert "DROP TABLE {PUBLIC_SCHEMA_ACL_SNAPSHOT_TABLE}" in restore_source
    default_restore_source = inspect.getsource(migration._restore_default_routine_acl)
    assert "ALTER DEFAULT PRIVILEGES FOR ROLE" in default_restore_source
    assert "did not reverse to its exact baseline" in default_restore_source

    install_source = inspect.getsource(migration.install_exact_operation_fence)
    assert install_source.index("PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL") < install_source.index(
        "ADVISORY_ACQUISITION_FUNCTIONS"
    )
    assert "_assert_broker_callable_surface(cursor)" in install_source


def test_all_replaced_preexisting_routine_acls_are_snapshotted_and_exactly_restored() -> None:
    migration = _migration()
    snapshot_sql = migration.PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL
    install_source = inspect.getsource(migration.install_exact_operation_fence)
    reverse_source = inspect.getsource(migration.remove_exact_operation_fence)
    restore_source = inspect.getsource(migration._restore_baseline_routine_acls)

    expected = {
        "public.growth_reject_live_shadow_tenant_capability_mutation()",
        "public.growth_enforce_live_shadow_tenant_lease_v1()",
        "public.growth_enforce_live_shadow_tenant_revocation_v1()",
        "public.growth_enforce_live_shadow_tenant_scope_audit_v1()",
        "public.growth_live_shadow_begin_scope(text,text,text,text)",
        "public.growth_live_shadow_organization_id()",
        "public.growth_live_shadow_lock_search_associations(uuid,uuid,uuid)",
        "public.growth_live_shadow_assessment_gates_pass(uuid,uuid)",
        "public.growth_enforce_search_provider_admission_v1()",
        "public.growth_enforce_search_attempt_production_v1()",
        "public.growth_enforce_search_execution_grant_v1()",
        "public.growth_validate_market_research_quota_accounting()",
        "public.growth_validate_market_research_study_accounting()",
    }
    assert set(migration.BASELINE_AFFECTED_ROUTINES) == expected
    assert "pg_get_function_identity_arguments" in snapshot_sql
    assert "procedure.prokind::text" in snapshot_sql
    assert "'grantor'" in snapshot_sql
    assert "'grantee'" in snapshot_sql
    assert "'is_grantable'" in snapshot_sql
    assert install_source.index("PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL") < install_source.index(
        "ADVISORY_ACQUISITION_FUNCTIONS"
    )
    assert "_assert_baseline_routine_snapshot(cursor)" in install_source
    assert install_source.index("ALTER DEFAULT PRIVILEGES REVOKE EXECUTE") < (
        install_source.index("CREATE SCHEMA")
    )
    assert "REVOKE ALL PRIVILEGES ON FUNCTION" in restore_source
    assert "WITH GRANT OPTION" in restore_source
    assert "_routine_contract(cursor, target_signature)" in restore_source
    assert "did not reverse to its exact baseline" in restore_source
    assert reverse_source.index("_restore_baseline_routine_acls(cursor, quote)") < (
        reverse_source.index("_restore_public_schema_acl(cursor, quote)")
    )
    assert "_restore_default_routine_acl(cursor, quote)" in reverse_source


def test_routine_acl_snapshot_avoids_grouping_postgres_aclitem_arrays() -> None:
    migration = _migration()
    routine_snapshot_sql = migration.PUBLIC_SCHEMA_ACL_SNAPSHOT_SQL.split(
        f"CREATE TABLE {migration.ROUTINE_ACL_SNAPSHOT_TABLE}",
        1,
    )[1].split(
        f"CREATE TABLE {migration.DEFAULT_ROUTINE_ACL_SNAPSHOT_TABLE}",
        1,
    )[0]

    assert "resolved.proacl" in routine_snapshot_sql
    assert "FROM pg_catalog.aclexplode(" in routine_snapshot_sql
    assert "GROUP BY resolved." not in routine_snapshot_sql


def test_broker_preflight_requires_direct_application_usage_and_no_old_connection() -> None:
    migration = _migration()
    source = inspect.getsource(migration.preflight_exact_operation_fence)

    assert "APPLICATION_DATABASE_ROLES" in source
    assert migration.APPLICATION_DATABASE_ROLES == (
        migration.DRY_RUN_ROLE,
        migration.SANDBOX_ROLE,
        migration.LEGACY_LIVE_ROLE,
        migration.NETWORK_ROLE,
        migration.LEDGER_ROLE,
    )
    assert "pg_catalog.aclexplode" in source
    assert "acl.privilege_type = 'USAGE'" in source
    assert "pg_catalog.pg_stat_activity" in source
    assert "activity.pid <> pg_catalog.pg_backend_pid()" in source
    assert "broker_connected" in source
    assert "broker_has_direct_public_acl" in source
    assert "_unknown_connected_login_roles(cursor)" in source
    unknown_source = inspect.getsource(migration._unknown_connected_login_roles)
    assert "role.rolcanlogin" in unknown_source
    assert "has_database_privilege" in unknown_source
    assert "APPROVED_DATABASE_LOGIN_ROLES" in unknown_source
    postflight_source = inspect.getsource(migration._assert_broker_callable_surface)
    assert "_unknown_connected_login_roles(cursor)" in postflight_source
    assert "_assert_hardened_default_routine_acl(cursor)" in postflight_source
    assert "_assert_preexisting_routine_restore_authority(cursor)" in source
    assert "_assert_default_routine_acl_restore_authority(cursor)" in source


def test_preflight_and_postflight_require_runtime_connect_without_sensitive_db_authority() -> None:
    migration = _migration()
    privilege_source = inspect.getsource(migration._assert_runtime_database_privileges)
    preflight_source = inspect.getsource(migration.preflight_exact_operation_fence)
    postflight_source = inspect.getsource(migration._assert_broker_callable_surface)

    assert migration.SENSITIVE_DATABASE_ROLES == (
        migration.NETWORK_ROLE,
        migration.LEDGER_ROLE,
        migration.BROKER_ROLE,
    )
    assert "'CONNECT'" in privilege_source
    assert "'CREATE'" in privilege_source
    assert "'TEMPORARY'" in privilege_source
    assert "if disconnected:" in privilege_source
    assert "if elevated:" in privilege_source
    assert "_assert_runtime_database_privileges(cursor)" in preflight_source
    assert "_assert_runtime_database_privileges(cursor)" in postflight_source


def test_downgrade_recreates_legacy_scope_with_ledger_only_execute_acl() -> None:
    migration = _migration()
    reverse_source = inspect.getsource(migration.remove_exact_operation_fence)
    scope_restore = reverse_source.split("cursor.execute(legacy.BEGIN_SCOPE_SQL)", 1)[1].split(
        "public.growth_live_shadow_organization_id()", 1
    )[0]

    assert "growth_live_shadow_begin_scope(text, text, text, text)" in scope_restore
    assert scope_restore.rindex("REVOKE ALL ON FUNCTION") < scope_restore.rindex(
        "GRANT EXECUTE ON FUNCTION"
    )
    for role_name in (
        "DRY_RUN_ROLE",
        "SANDBOX_ROLE",
        "LEGACY_LIVE_ROLE",
        "NETWORK_ROLE",
        "LEDGER_ROLE",
        "BROKER_ROLE",
    ):
        assert role_name in scope_restore


def test_postgres_dispatch_fixture_commits_intent_then_uses_exact_three_broker_rpcs() -> None:
    source = (
        Path(__file__).with_name("test_live_shadow_exact_operation_fence_postgres.py")
    ).read_text(encoding="utf-8")
    broker_helper = source.split("def _broker_start_dispatch(", 1)[1].split(
        "\ndef _dispatch(issued", 1
    )[0]
    dispatch_helper = source.split("def _dispatch(issued", 1)[1].split("\ndef _settle_failure", 1)[
        0
    ]
    rejection_test = source.split(
        "def test_dispatch_scope_commits_only_intent_and_direct_ledger_start_is_rejected", 1
    )[1].split("\ndef test_phase_transition_attacks", 1)[0]

    broker_calls = (
        "growth_broker_claim_network_dispatch_v2",
        "growth_broker_issue_network_dispatch_envelope_v2",
        "growth_broker_start_network_dispatch_v2",
    )
    assert [broker_helper.index(call) for call in broker_calls] == sorted(
        broker_helper.index(call) for call in broker_calls
    )
    assert "_begin(issued)" in dispatch_helper
    assert "_broker_start_dispatch(issued)" in dispatch_helper
    assert "UPDATE market_research_searchattempt" not in dispatch_helper
    assert "UPDATE market_research_searchexecutiongrant" not in dispatch_helper
    # Direct ledger start attacks are covered by three distinct guards, in
    # dependency order: RLS phase filtering (zero rows, no trigger runs),
    # the attempt-scope state machine (forged START inside FAILURE_SETTLE),
    # and the permission layer (grant table has no ledger UPDATE grants).
    assert "assert cursor.rowcount == 0" in rejection_test
    assert 'match="state transition is invalid"' in rejection_test
    assert 'match="permission denied"' in rejection_test
    assert "SET status = 'RUNNING'" in rejection_test
    assert "SET status = 'CONSUMED'" in rejection_test


def test_native_advisory_locks_are_replaced_by_two_narrow_wrappers() -> None:
    migration = _migration()
    sql = migration.NARROW_ADVISORY_LOCK_WRAPPERS_SQL
    install_source = inspect.getsource(migration.install_exact_operation_fence)
    reverse_source = inspect.getsource(migration.remove_exact_operation_fence)
    postflight_source = inspect.getsource(migration._assert_broker_callable_surface)
    repository_root = Path(__file__).parents[3]
    account_source = (
        repository_root / "services/growth_api/journeys/account_locking.py"
    ).read_text(encoding="utf-8")
    research_source = (
        repository_root / "services/growth_api/market_research/services.py"
    ).read_text(encoding="utf-8")

    assert "SECURITY DEFINER" in sql
    assert sql.count("SET row_security = off") == 2
    assert "showra-growth-account-lock-v1|" in sql
    assert "pg_catalog.sha256" in sql
    assert "get_byte(lock_digest, 7)" in sql
    assert "pg_catalog.pg_advisory_xact_lock(first_key, second_key)" in sql
    assert "journeys_prospectjourney" in sql
    assert "journey.organization_id = expected_organization_id" in sql
    assert "journey.scenario_id IS NOT DISTINCT FROM expected_scenario_id" in sql
    assert "portfolio_simulationscenario" in sql
    assert "scenario.execution_mode = expected_execution_mode" in sql
    assert "pg_catalog.hashtextextended(expected_operation_key, 0)" in sql
    assert "showra-growth-search-reservation-lock-v2" not in sql
    assert "expected_operation_key IS DISTINCT FROM canonical_operation_key" in sql
    assert "market_research_searchrun" in sql
    assert "invoker_role <> CURRENT_USER::text" in sql
    assert "GRANT EXECUTE ON FUNCTION {ACCOUNT_LOCK_WRAPPER}" in install_source
    assert "GRANT EXECUTE ON FUNCTION {RESERVATION_LOCK_WRAPPER}" not in install_source
    assert "_assert_narrow_advisory_lock_authority(cursor)" in postflight_source
    assert "NARROW_ADVISORY_LOCK_WRAPPERS" in reverse_source
    assert "growth_acquire_account_transaction_lock_v2" in account_source
    assert "growth_acquire_search_reservation_lock_v2" in research_source
    assert "SELECT pg_advisory_xact_lock" not in account_source
    assert "SELECT pg_advisory_xact_lock" not in research_source


def test_mode_isolation_startup_gate_checks_the_exact_broker_callable_surface() -> None:
    script = (Path(__file__).parents[3] / "scripts/growth/check-mode-isolation.sh").read_text(
        encoding="utf-8"
    )

    for role in (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_network",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_broker",
    ):
        assert role in script
    assert "broker_callable_surface IS DISTINCT FROM ARRAY[" in script
    assert "has_schema_privilege" in script
    assert "has_function_privilege" in script
    assert "growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2:f" in script
    assert (
        "growth_live_shadow_broker_v2.growth_broker_issue_network_dispatch_envelope_v2:f" in script
    )
    assert "growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2:f" in script

    management_source = (
        Path(__file__).parents[1]
        / "team_runtime/management/commands/check_growth_mode_isolation.py"
    ).read_text(encoding="utf-8")
    assert 'LIVE_SHADOW_BROKER_ROLE = "showra_growth_live_shadow_broker"' in management_source
    assert "LIVE_SHADOW_HARDENED_ROLES" in management_source
    assert (
        "self._assert_role_hardening(cursor, expected_role=LIVE_SHADOW_BROKER_ROLE)"
        in management_source
    )


def test_start_rpc_accepts_only_capability_hash_and_returns_signable_evidence() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL
    start_sql = sql.split(
        "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."
        "growth_broker_start_network_dispatch_v2",
        1,
    )[1].split(
        "CREATE OR REPLACE FUNCTION public.growth_enforce_network_dispatch_phase_writer_v2",
        1,
    )[0]

    assert "expected_capability_token_sha256 text" in start_sql
    assert "raw_capability_token" not in start_sql
    assert "convert_to(" not in start_sql
    assert "digest(" not in start_sql
    assert "binding_row.capability_token_sha256 <> expected_capability_token_sha256" in start_sql
    assert "'disposition', 'ALREADY_STARTED'" in start_sql
    assert "'disposition', 'STARTED'" in start_sql
    assert start_sql.index("binding_row.status = 'STARTED'") < start_sql.index(
        "checked_at := public.growth_live_shadow_monotonic_now()"
    )
    assert "binding_row.started_at" in start_sql
    assert "attempt_row.network_started_at IS DISTINCT FROM binding_row.started_at" in start_sql
    for field in (
        "schema_version",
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
    ):
        assert f"'{field}'" in start_sql


def test_three_broker_rpcs_are_schema_isolated_owner_tcb() -> None:
    migration = _migration()
    combined_sql = "\n".join(
        (
            migration.NETWORK_DISPATCH_BROKER_RPC_SQL,
            migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL,
        )
    )
    marker = "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."
    assert combined_sql.count(marker) == 3
    assert combined_sql.count("SECURITY DEFINER") >= 3
    assert combined_sql.count("SET search_path = pg_catalog\nSET row_security = off") >= 3
    for rpc_name in (
        "growth_broker_claim_network_dispatch_v2",
        "growth_broker_issue_network_dispatch_envelope_v2",
        "growth_broker_start_network_dispatch_v2",
    ):
        rpc_sql = combined_sql.split(marker + rpc_name, 1)[1]
        rpc_sql = rpc_sql.split("CREATE OR REPLACE FUNCTION", 1)[0]
        assert "SECURITY DEFINER" in rpc_sql
        assert "SET search_path = pg_catalog" in rpc_sql
        assert "SET row_security = off" in rpc_sql
        for unqualified_application_reference in (
            " FROM market_research_",
            " JOIN market_research_",
            " UPDATE market_research_",
            " INSERT INTO market_research_",
            " PERFORM growth_",
        ):
            assert unqualified_application_reference not in rpc_sql


def test_broker_hmac_authority_is_append_only_and_actual_definition_bound() -> None:
    migration = _migration()
    authority_sql = migration.BROKER_ATTESTATION_AUTHORITY_SQL
    manifest_sql = migration.BROKER_AUTHORITY_MANIFEST_HASH_SQL
    install_source = inspect.getsource(migration.install_exact_operation_fence)
    postflight_source = inspect.getsource(migration._assert_broker_attestation_authority)

    assert len(migration.BROKER_RPC_FUNCTIONS) == 3
    assert "hmac_secret bytea NOT NULL CHECK (octet_length(hmac_secret) = 32)" in authority_sql
    assert "BEFORE INSERT OR UPDATE OR DELETE" in authority_sql
    assert "TG_OP <> 'INSERT'" in authority_sql
    assert "SESSION_USER::text <> CURRENT_USER::text" in authority_sql
    assert "signing epochs must be contiguous and non-overlapping" in authority_sql
    assert "verification_not_after - signing_not_after <= interval '30 days'" in authority_sql
    assert "public.gen_random_bytes(32)" in migration.INITIALIZE_BROKER_ATTESTATION_AUTHORITY_SQL
    assert "public.hmac(" in authority_sql
    transcript_sql = authority_sql.split("transcript_fields := ARRAY[", 1)[1].split("];", 1)[0]
    assert transcript_sql.count("expected_rpc_fqn") == 1
    transcript_fields = (
        migration.BROKER_ATTESTATION_MANIFEST,
        migration.BROKER_ATTESTATION_MIGRATION,
        "CURRENT_USER::text",
        "current_manifest_hash",
        "expected_rpc_fqn",
        "expected_challenge",
        "authority_key.installation_id::text",
        "authority_key.key_id",
        "authority_key.key_epoch::text",
        "authority_key.key_version",
        "expected_request_hash",
        "response_hash",
    )
    assert [transcript_sql.index(field) for field in transcript_fields] == sorted(
        transcript_sql.index(field) for field in transcript_fields
    )
    assert "pg_get_functiondef(procedure.oid)" in manifest_sql
    for fragment in (
        "procedure.proowner",
        "procedure.proconfig",
        "procedure.prosecdef",
        "procedure.prokind",
        "procedure.proacl",
        "definition_sha256",
        "attestation_key_table_columns",
        "attestation_key_table_constraints",
        "attestation_key_table_triggers",
        "trigger_row.tgenabled",
        "attribute.attacl",
        "pg_catalog.aclexplode(attribute.attacl)",
    ):
        assert fragment in manifest_sql
    assert "'{}'::aclitem[]" not in manifest_sql
    for column_acl_field in (
        "'grantor'",
        "'grantee'",
        "'privilege_type'",
        "'is_grantable'",
    ):
        assert column_acl_field in manifest_sql.split("'acl', (", 1)[1]
    assert "coalesce(pg_catalog.cardinality(attribute.attacl), 0) <> 0" in postflight_source
    assert "attribute.attnum > 0 AND NOT attribute.attisdropped" in postflight_source
    assert "row != (True, True, True, True)" in postflight_source
    assert "REVOKE ALL PRIVILEGES ON TABLE {BROKER_ATTESTATION_KEY_TABLE}" in install_source
    assert "INITIALIZE_BROKER_ATTESTATION_AUTHORITY_SQL" in install_source


def test_each_broker_rpc_recomputes_its_canonical_request_before_business_work() -> None:
    migration = _migration()
    combined_sql = "\n".join(
        (
            migration.NETWORK_DISPATCH_BROKER_RPC_SQL,
            migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL,
        )
    )
    helper_call = "PERFORM public.growth_assert_live_shadow_broker_request_hash_v1("
    assert combined_sql.count(helper_call) == 3
    assert "calculated_request_hash := public.growth_canonical_sha256" in combined_sql
    assert "showra.growth.live-shadow-broker-request.v1" in combined_sql
    assert "request proof does not match arguments" in combined_sql

    expected_fields = {
        "growth_broker_claim_network_dispatch_v2": {
            "organization_id",
            "operation_key",
            "ledger_worker_identity",
            "signer_key_id",
            "signer_key_version",
            "signing_epoch",
            "network_worker_identity",
            "temporal_namespace",
            "temporal_workflow_id",
            "temporal_workflow_run_id",
            "temporal_activity_id",
            "temporal_activity_attempt",
            "temporal_scheduled_at",
            "ttl_seconds",
        },
        "growth_broker_issue_network_dispatch_envelope_v2": {
            "organization_id",
            "authorization_id",
            "binding_id",
            "request_object_ref",
            "request_object_hash",
            "request_plaintext_hash",
            "request_lineage_hash",
            "capability_token_sha256",
            "binding_hash",
            "signature_b64",
        },
        "growth_broker_start_network_dispatch_v2": {
            "organization_id",
            "jti",
            "authorization_hash",
            "binding_hash",
            "capability_token_sha256",
        },
    }
    for rpc_name, fields in expected_fields.items():
        rpc_sql = combined_sql.split(
            "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2." + rpc_name,
            1,
        )[1].split("CREATE OR REPLACE FUNCTION", 1)[0]
        assertion_sql = rpc_sql.split(helper_call, 1)[1].split("    );", 1)[0]
        for field in fields:
            assert f"'{field}'" in assertion_sql


def test_postgres_dispatch_success_helper_uses_intent_then_exact_three_broker_steps() -> None:
    postgres_test_source = (
        Path(__file__).with_name("test_live_shadow_exact_operation_fence_postgres.py")
    ).read_text(encoding="utf-8")
    broker_helper = postgres_test_source.split("def _broker_start_dispatch(", 1)[1].split(
        "def _dispatch(", 1
    )[0]
    dispatch_helper = postgres_test_source.split("def _dispatch(", 1)[1].split(
        "def _settle_failure(", 1
    )[0]

    markers = (
        "growth_broker_claim_network_dispatch_v2",
        "growth_broker_issue_network_dispatch_envelope_v2",
        "growth_broker_start_network_dispatch_v2",
    )
    assert [broker_helper.index(marker) for marker in markers] == sorted(
        broker_helper.index(marker) for marker in markers
    )
    assert "_direct_broker_connection()" in broker_helper
    assert "_begin(issued)" in dispatch_helper
    assert "_broker_start_dispatch(issued)" in dispatch_helper
    assert "UPDATE market_research_searchattempt" not in dispatch_helper
    assert "UPDATE market_research_searchexecutiongrant" not in dispatch_helper

    direct_rejection = postgres_test_source.split(
        "def test_dispatch_scope_commits_only_intent_and_direct_ledger_start_is_rejected", 1
    )[1].split("def test_phase_transition_attacks", 1)[0]
    assert (
        direct_rejection.count('pytest.raises(DatabaseError, match="dedicated direct login")') == 0
    )
    assert (
        direct_rejection.count('match="state transition is invalid"') == 1
        and direct_rejection.count('match="permission denied"') == 1
    )


def test_claim_replays_existing_authority_before_freshness_and_allows_temporal_retry() -> None:
    migration = _migration()
    claim_sql = migration.NETWORK_DISPATCH_BROKER_RPC_SQL.split(
        "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."
        "growth_broker_claim_network_dispatch_v2",
        1,
    )[1]

    assert claim_sql.index("SELECT * INTO existing_row") < claim_sql.index(
        "issued_at := public.growth_live_shadow_monotonic_now()"
    )
    assert (
        "expected_temporal_activity_attempt < existing_row.temporal_activity_attempt" in claim_sql
    )
    assert "existing_row.temporal_activity_attempt <>" not in claim_sql
    assert "existing_row.temporal_scheduled_at IS DISTINCT FROM" in claim_sql


def test_one_authorization_has_one_database_envelope_binding() -> None:
    from market_research.models import SearchNetworkDispatchEnvelopeBinding

    migration = _migration()
    issue_sql = migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL.split(
        "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."
        "growth_broker_issue_network_dispatch_envelope_v2",
        1,
    )[1].split(
        "CREATE OR REPLACE FUNCTION growth_live_shadow_broker_v2."
        "growth_broker_start_network_dispatch_v2",
        1,
    )[0]

    assert SearchNetworkDispatchEnvelopeBinding._meta.get_field("authorization").unique
    assert SearchNetworkDispatchEnvelopeBinding._meta.get_field("search_attempt").unique
    assert "WHERE authorization_id = auth_row.id\n     FOR UPDATE" in issue_sql
    assert "existing_row.id <> expected_binding_id" in issue_sql
    assert "Network dispatch envelope idempotency conflict" in issue_sql


def test_phase_reverse_guards_are_production_only_and_cover_both_sides() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL

    assert "NEW.execution_mode <> 'LIVE' OR NEW.simulation" in sql
    assert "attempt.operation_key IS NOT NULL" in sql
    assert "attempt.provider_admission_id IS NOT NULL" in sql
    assert "attempt_row.operation_key IS NULL" in sql
    assert "Attempt/Grant START lacks its exact durable B binding" in sql
    install_source = inspect.getsource(migration.install_exact_operation_fence)
    assert "growth_network_dispatch_attempt_reverse_v2" in install_source
    assert "growth_network_dispatch_grant_reverse_v2" in install_source


def test_production_attempt_and_grant_inserts_are_forced_to_reserved_issued() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_BROKER_EXECUTION_RPC_SQL
    install_source = inspect.getsource(migration.install_exact_operation_fence)

    assert "TG_OP = 'INSERT'" in sql
    assert "Production SearchAttempt initial state must be RESERVED" in sql
    assert "Production SearchExecutionGrant initial state must be ISSUED" in sql
    assert "BEFORE INSERT OR UPDATE ON {table}" in install_source


def test_broker_fresh_gate_rechecks_dynamic_policy_and_frozen_scope() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_BROKER_RPC_SQL

    assert "searchexecutiongrant AS execution_grant" in sql
    assert "searchexecutiongrant AS grant" not in sql
    assert "AND grant.execution_mode" not in sql
    for fragment in (
        "hypothesis.product_market_gates",
        "mandate.allowed_product_ids",
        "mandate.excluded_product_ids",
        "mandate.allowed_regions",
        "mandate.blocked_regions",
        "mandate.blocked_industries",
        "mandate.allowed_account_types",
        "mandate.allowed_channels",
        "assessment.team_run_id = portfolio.team_run_id",
        "hypothesis.team_id = runtime.team_id",
        "study.research_scope_document = jsonb_build_object",
        "buyer-evidence-research",
        "product.capacity_snapshot ->> 'valid_until'",
        "interval '90 days'",
    ):
        assert fragment in sql


def test_broker_fresh_gate_recomputes_all_provider_binding_identity_fields() -> None:
    migration = _migration()
    sql = migration.NETWORK_DISPATCH_BROKER_RPC_SQL
    fingerprint_sql = sql.split(
        "study.search_provider_binding_hash = public.growth_canonical_sha256(", 1
    )[1].split("AND portfolio.execution_mode", 1)[0]

    expected_fields = {
        "access_method": "access_method",
        "authorization_basis": "authorization_basis",
        "binding_id": "id",
        "binding_version": "binding_version",
        "capability_hash": "capability_hash",
        "customer_side_effects": "customer_side_effects",
        "customer_write_operations": "customer_write_operations",
        "execution_mode": "execution_mode",
        "network_policy_hash": "network_policy_hash",
        "organization_id": "organization_id",
        "persisted_personal_data": "persisted_personal_data",
        "provider_contract_version": "provider_contract_version",
        "provider_id": "provider_id",
        "provider_version": "provider_version",
        "redaction_policy_version": "redaction_policy_version",
        "registry_snapshot_hash": "registry_snapshot_hash",
        "response_receipt_key_id": "response_receipt_key_id",
        "response_receipt_key_version": "response_receipt_key_version",
        "simulation": "simulation",
        "source_id": "source_id",
        "source_policy_hash": "source_policy_hash",
        "source_policy_id": "source_policy_id",
        "source_policy_set_hash": "source_policy_set_hash",
        "source_policy_version": "source_policy_version",
        "supports_fetch": "supports_fetch",
    }
    assert fingerprint_sql.count("binding.") == len(expected_fields)
    for key, column in expected_fields.items():
        assert f"'{key}', binding.{column}" in fingerprint_sql
