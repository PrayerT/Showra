from importlib import import_module

from django.apps import apps

from team_runtime.management.commands.check_growth_mode_isolation import (
    ALL_TABLES as HEALTH_CHECK_ALL_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    CONTROL_PLANE_ONLY_POLICY_EXPRESSION as HEALTH_CHECK_CONTROL_PLANE_POLICY_EXPRESSION,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    CONTROL_PLANE_ONLY_POLICY_NAME as HEALTH_CHECK_CONTROL_PLANE_POLICY_NAME,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    CONTROL_PLANE_ONLY_TABLES as HEALTH_CHECK_CONTROL_PLANE_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    INSERT_TABLES as HEALTH_CHECK_INSERT_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_APPEND_ONLY_TABLES as HEALTH_CHECK_LIVE_ONLY_APPEND_ONLY_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_LEDGER_INSERT_TABLES as HEALTH_CHECK_LIVE_ONLY_INSERT_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_NETWORK_READ_COLUMNS as HEALTH_CHECK_NETWORK_READ_COLUMNS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_POLICY_NAME as HEALTH_CHECK_LIVE_ONLY_POLICY_NAME,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_SCOPE_TRIGGERS as HEALTH_CHECK_LIVE_ONLY_SCOPE_TRIGGERS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_TABLES as HEALTH_CHECK_LIVE_ONLY_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ONLY_UPDATE_COLUMNS as HEALTH_CHECK_LIVE_ONLY_UPDATE_COLUMNS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_BROKER_PRIVATE_TABLES as HEALTH_CHECK_BROKER_PRIVATE_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_BROKER_ROLE as HEALTH_CHECK_BROKER_ROLE,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_EXACT_SCOPE_COMPLETION_TRIGGER as HEALTH_CHECK_SCOPE_COMPLETION_TRIGGER,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LEDGER_LINEAGE_KINDS as HEALTH_CHECK_LEDGER_LINEAGE_KINDS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LEDGER_LINEAGE_TABLES as HEALTH_CHECK_LEDGER_LINEAGE_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LEDGER_ROLE as HEALTH_CHECK_LEDGER_ROLE,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_NETWORK_ROLE as HEALTH_CHECK_NETWORK_ROLE,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_TENANT_CAPABILITY_TABLES as HEALTH_CHECK_TENANT_CAPABILITY_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    MODE_TABLES as HEALTH_CHECK_MODE_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    READ_TABLES as HEALTH_CHECK_READ_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    SANDBOX_ONLY_TABLES as HEALTH_CHECK_SANDBOX_ONLY_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    UPDATE_COLUMNS as HEALTH_CHECK_UPDATE_COLUMNS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    canonical_live_only_policy_expression,
    control_plane_only_expected_policy,
    expected_column_privileges,
    live_only_expected_policies,
    live_only_expected_triggers,
    mode_policy_name,
)


def test_live_shadow_policy_expression_canonicalizes_postgres_schema_elision() -> None:
    qualified = (
        "organization_id = public.growth_live_shadow_organization_id() AND execution_mode = 'LIVE'"
    )
    unqualified = (
        "organization_id = growth_live_shadow_organization_id() AND execution_mode = 'LIVE'"
    )

    assert canonical_live_only_policy_expression(
        qualified
    ) == canonical_live_only_policy_expression(unqualified)


def test_worker_grants_and_boot_health_check_use_the_same_update_columns():
    runtime_migration = import_module("team_runtime.migrations.0004_mode_role_least_privilege")
    portfolio_migration = import_module("portfolio.migrations.0002_mode_rls_least_privilege")
    experiment_migration = import_module("experiments.migrations.0001_initial")
    journey_migration = import_module("journeys.migrations.0002_mode_rls_least_privilege")
    provider_ref_migration = import_module(
        "journeys.migrations.0006_delivery_provider_ref_permission"
    )
    receipt_hash_migration = import_module(
        "journeys.migrations.0011_delivery_provider_receipt_hash_permission"
    )
    authorization_fence_migration = import_module(
        "journeys.migrations.0013_delivery_authorization_fence_v2"
    )
    smtp_migration = import_module("journeys.migrations.0014_smtp_sandbox_durable_ledger")
    authorization_model_migration = import_module(
        "journeys.migrations.0016_campaigndeliveryauthorization_mode_isolation"
    )
    handoff_evidence_migration = import_module(
        "journeys.migrations.0017_handoff_evidence_and_recommendation"
    )
    recommendation_migration = import_module("journeys.migrations.0018_airecommendation")
    supervisor_ledger_migration = import_module(
        "team_runtime.migrations.0012_program_supervisor_child_ledger_access"
    )
    migration_columns = {
        table: set(columns) for table, columns in runtime_migration.UPDATE_COLUMNS.items()
    }
    migration_columns.update(
        {table: set(columns) for table, columns in portfolio_migration.UPDATE_COLUMNS.items()}
    )
    migration_columns.update(
        {table: set(columns) for table, columns in experiment_migration.UPDATE_COLUMNS.items()}
    )
    migration_columns.update(
        {table: set(columns) for table, columns in journey_migration.UPDATE_COLUMNS.items()}
    )
    delivery_columns_before_provider_ref = set(migration_columns["journeys_deliveryattempt"])
    assert provider_ref_migration.MODE_ROLES
    migration_columns["journeys_deliveryattempt"].add("provider_delivery_ref")
    assert receipt_hash_migration.MODE_ROLES
    migration_columns[receipt_hash_migration.TABLE].add(receipt_hash_migration.COLUMN)
    assert authorization_fence_migration.MODE_ROLES
    migration_columns["journeys_deliveryattempt"].update(
        {"authorization_fence_version", "authorization_fence_document"}
    )
    for table, columns in supervisor_ledger_migration.UPDATE_COLUMNS.items():
        migration_columns.setdefault(table, set()).update(columns)
    for table, columns in smtp_migration.UPDATE_COLUMNS.items():
        migration_columns.setdefault(table, set()).update(columns)
    migration_columns[authorization_model_migration.TABLE] = set(
        authorization_model_migration.UPDATE_COLUMNS
    )
    migration_columns[handoff_evidence_migration.TABLE].update(
        handoff_evidence_migration.UPDATE_COLUMNS
    )
    migration_columns[recommendation_migration.TABLE] = set(recommendation_migration.UPDATE_COLUMNS)

    assert migration_columns == HEALTH_CHECK_UPDATE_COLUMNS
    assert "recovery_count" in migration_columns["team_runtime_teamrun"]
    assert "last_domain_revision" not in migration_columns["team_runtime_teamruntimebinding"]
    assert migration_columns["journeys_deliveryattempt"] - delivery_columns_before_provider_ref == {
        "authorization_fence_document",
        "authorization_fence_version",
        "provider_delivery_ref",
        "provider_receipt_hash",
    }

    market_research_migration = import_module(
        "market_research.migrations.0012_live_shadow_exact_operation_fence"
    )
    fetch_fence_migration = import_module(
        "market_research.migrations.0020_sourcefetchattempt_live_shadow_fence"
    )
    market_research_update_columns = {
        table: set(columns)
        for table, columns in market_research_migration.LEDGER_UPDATE_COLUMNS.items()
        if table in market_research_migration.UPDATE_CONDITIONS
    }
    market_research_update_columns[fetch_fence_migration.FETCH_TABLE] = set(
        fetch_fence_migration.FETCH_LEDGER_UPDATE_COLUMNS
    )
    assert market_research_update_columns == HEALTH_CHECK_LIVE_ONLY_UPDATE_COLUMNS


def test_worker_boot_health_check_covers_portfolio_rls_and_grants():
    audit_migration = import_module("audit.migrations.0002_mode_scoped_worker_insert")
    audit_read_migration = import_module("audit.migrations.0003_mode_scoped_worker_read")
    runtime_migration = import_module("team_runtime.migrations.0004_mode_role_least_privilege")
    portfolio_migration = import_module("portfolio.migrations.0002_mode_rls_least_privilege")
    experiment_migration = import_module("experiments.migrations.0001_initial")
    graduation_migration = import_module("experiments.migrations.0002_graduationdecision")
    clock_migration = import_module("experiments.migrations.0004_simulation_clock_checkpoint")
    journey_migration = import_module("journeys.migrations.0002_mode_rls_least_privilege")
    smtp_migration = import_module("journeys.migrations.0014_smtp_sandbox_durable_ledger")
    authorization_model_migration = import_module(
        "journeys.migrations.0016_campaigndeliveryauthorization_mode_isolation"
    )
    application_migration = import_module(
        "team_runtime.migrations.0010_journey_artifact_application_grants"
    )
    supervisor_team_run_migration = import_module(
        "team_runtime.migrations.0011_program_supervisor_team_run_insert"
    )
    supervisor_ledger_migration = import_module(
        "team_runtime.migrations.0012_program_supervisor_child_ledger_access"
    )
    recommendation_migration = import_module("journeys.migrations.0018_airecommendation")

    assert set(HEALTH_CHECK_MODE_TABLES) == {
        "audit_auditevent",
        *runtime_migration.MODE_TABLES,
        *portfolio_migration.MODE_TABLES,
        *experiment_migration.MODE_TABLES,
        graduation_migration.MODE_TABLE,
        clock_migration.TABLE,
        *journey_migration.TABLES,
        *smtp_migration.TABLES,
        authorization_model_migration.TABLE,
        recommendation_migration.TABLE,
    }
    assert {
        *audit_read_migration.READ_TABLES,
        *runtime_migration.READ_TABLES,
        *supervisor_ledger_migration.READ_TABLES,
        *portfolio_migration.READ_TABLES,
        *experiment_migration.MODE_TABLES,
        graduation_migration.MODE_TABLE,
        clock_migration.TABLE,
        *journey_migration.TABLES,
        *smtp_migration.TABLES,
        authorization_model_migration.TABLE,
        recommendation_migration.TABLE,
        *application_migration.READ_TABLES,
    } == HEALTH_CHECK_READ_TABLES
    assert {
        "audit_auditevent",
        "team_runtime_agentartifact",
        supervisor_team_run_migration.TABLE,
        *supervisor_ledger_migration.INSERT_TABLES,
        *portfolio_migration.INSERT_TABLES,
        *experiment_migration.MODE_TABLES,
        graduation_migration.MODE_TABLE,
        clock_migration.TABLE,
        *journey_migration.INSERT_TABLES,
        *smtp_migration.TABLES,
        authorization_model_migration.TABLE,
        recommendation_migration.TABLE,
        *application_migration.INSERT_TABLES,
    } == HEALTH_CHECK_INSERT_TABLES
    assert set(audit_migration.MODE_ROLES) == {
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
    }
    assert set(audit_read_migration.MODE_ROLES) == set(audit_migration.MODE_ROLES)
    assert set(supervisor_team_run_migration.MODE_ROLES) == set(audit_migration.MODE_ROLES)
    assert set(supervisor_ledger_migration.MODE_ROLES) == set(audit_migration.MODE_ROLES)
    assert set(smtp_migration.MODE_ROLES) == set(audit_migration.MODE_ROLES)
    assert set(smtp_migration.TABLES) == HEALTH_CHECK_SANDBOX_ONLY_TABLES


def test_worker_boot_health_check_covers_every_execution_mode_model_table():
    model_tables = {
        model._meta.db_table
        for model in apps.get_models()
        if not model._meta.abstract
        and not model._meta.proxy
        and any(field.name == "execution_mode" for field in model._meta.fields)
    }

    assert model_tables == {
        *HEALTH_CHECK_MODE_TABLES,
        *HEALTH_CHECK_LIVE_ONLY_TABLES,
        *HEALTH_CHECK_CONTROL_PLANE_TABLES,
        *HEALTH_CHECK_BROKER_PRIVATE_TABLES,
    }

    assert set(HEALTH_CHECK_CONTROL_PLANE_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_CONTROL_PLANE_TABLES).isdisjoint(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES) <= set(HEALTH_CHECK_ALL_TABLES)


def test_smtp_tables_are_read_write_only_for_the_sandbox_worker_role():
    model_by_table = {
        model._meta.db_table: model
        for model in apps.get_models()
        if not model._meta.abstract and not model._meta.proxy
    }
    for table in HEALTH_CHECK_SANDBOX_ONLY_TABLES:
        for column in {field.column for field in model_by_table[table]._meta.fields}:
            sandbox = expected_column_privileges(
                table=table,
                column=column,
                expected_role="showra_growth_sandbox",
            )
            assert sandbox == {
                "SELECT": True,
                "INSERT": True,
                "UPDATE": column in HEALTH_CHECK_UPDATE_COLUMNS.get(table, set()),
                "REFERENCES": False,
            }
            for role in (
                "showra_growth_dry_run",
                "showra_growth_live",
                HEALTH_CHECK_LEDGER_ROLE,
                HEALTH_CHECK_NETWORK_ROLE,
            ):
                assert expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=role,
                ) == {
                    "SELECT": False,
                    "INSERT": False,
                    "UPDATE": False,
                    "REFERENCES": False,
                }


def test_worker_boot_health_check_uses_each_migration_policy_name():
    graduation_migration = import_module("experiments.migrations.0002_graduationdecision")
    clock_migration = import_module("experiments.migrations.0004_simulation_clock_checkpoint")

    assert mode_policy_name(table=graduation_migration.MODE_TABLE, mode="DRY_RUN") == (
        "growth_mode_dry_run"
    )
    assert mode_policy_name(table=clock_migration.TABLE, mode="DRY_RUN") == (
        "growth_clock_mode_dry_run"
    )
    assert mode_policy_name(table="journeys_deliveryattempt", mode="DRY_RUN") == (
        "growth_journey_mode_dry_run"
    )


def test_live_only_health_check_matches_exact_market_research_migration_contract():
    split_migration = import_module(
        "market_research.migrations.0008_live_shadow_split_role_least_privilege"
    )
    production_ledger_migration = import_module(
        "market_research.migrations.0010_searchattempt_ledger_completed_at_and_more"
    )
    tenant_capability_migration = import_module(
        "market_research.migrations.0011_live_shadow_tenant_capability_scope"
    )
    exact_fence_migration = import_module(
        "market_research.migrations.0012_live_shadow_exact_operation_fence"
    )
    fetch_fence_migration = import_module(
        "market_research.migrations.0020_sourcefetchattempt_live_shadow_fence"
    )

    assert tuple(HEALTH_CHECK_LIVE_ONLY_TABLES) == (
        *split_migration.TENANT_TABLES,
        *production_ledger_migration.NEW_TENANT_TABLES,
        *fetch_fence_migration.FETCH_TENANT_TABLES,
        split_migration.GLOBAL_QUOTA_TABLE,
    )
    assert HEALTH_CHECK_LIVE_ONLY_POLICY_NAME == "growth_live_shadow_ledger_select"
    assert {
        "market_research_liveshadowstudy",
        "market_research_searchattempt",
        "market_research_liveproviderquotawindow",
        "market_research_liveshadowstrategydecision",
    } <= set(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert {
        "market_research_liveshadowstudy",
        "market_research_searchattempt",
        "market_research_liveproviderquotawindow",
        "market_research_liveshadowstrategydecision",
    } <= set(HEALTH_CHECK_LIVE_ONLY_SCOPE_TRIGGERS)
    assert "market_research_liveshadowstrategydecision" in set(
        HEALTH_CHECK_LIVE_ONLY_APPEND_ONLY_TABLES
    )
    expected_update_columns = {
        table: set(columns)
        for table, columns in exact_fence_migration.LEDGER_UPDATE_COLUMNS.items()
        if table in exact_fence_migration.UPDATE_CONDITIONS
    }
    expected_update_columns[fetch_fence_migration.FETCH_TABLE] = set(
        fetch_fence_migration.FETCH_LEDGER_UPDATE_COLUMNS
    )
    assert expected_update_columns == HEALTH_CHECK_LIVE_ONLY_UPDATE_COLUMNS
    assert set(exact_fence_migration.INSERT_CONDITIONS) == HEALTH_CHECK_LIVE_ONLY_INSERT_TABLES
    assert set() == HEALTH_CHECK_LIVE_ONLY_INSERT_TABLES
    assert set(exact_fence_migration.LINEAGE_TABLE_KINDS) == HEALTH_CHECK_LEDGER_LINEAGE_TABLES
    assert HEALTH_CHECK_LEDGER_LINEAGE_KINDS == exact_fence_migration.LINEAGE_TABLE_KINDS
    assert HEALTH_CHECK_NETWORK_READ_COLUMNS == {}
    assert tuple(HEALTH_CHECK_TENANT_CAPABILITY_TABLES) == tuple(
        tenant_capability_migration.CAPABILITY_TABLES
    )
    completion_trigger, completion_function = HEALTH_CHECK_SCOPE_COMPLETION_TRIGGER
    assert completion_trigger == "growth_exact_scope_completion_v1"
    assert completion_function == "growth_validate_exact_scope_completion_v1"
    assert completion_function in exact_fence_migration.SCOPE_COMPLETION_SQL
    assert set(HEALTH_CHECK_LIVE_ONLY_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_LIVE_ONLY_TABLES).isdisjoint(HEALTH_CHECK_READ_TABLES)
    assert set(HEALTH_CHECK_LIVE_ONLY_TABLES).isdisjoint(HEALTH_CHECK_INSERT_TABLES)
    assert set(HEALTH_CHECK_LIVE_ONLY_TABLES).isdisjoint(HEALTH_CHECK_UPDATE_COLUMNS)

    policies = live_only_expected_policies()
    exact_live_only_tables = (
        *exact_fence_migration.TENANT_TABLES,
        exact_fence_migration.GLOBAL_QUOTA_TABLE,
        *fetch_fence_migration.FETCH_TENANT_TABLES,
    )
    exact_select_conditions = {
        **exact_fence_migration.SELECT_CONDITIONS,
        fetch_fence_migration.FETCH_TABLE: fetch_fence_migration.FETCH_SELECT_CONDITION,
    }
    exact_update_conditions = {
        **exact_fence_migration.UPDATE_CONDITIONS,
        fetch_fence_migration.FETCH_TABLE: fetch_fence_migration.FETCH_UPDATE_CONDITION,
    }
    expected_policy_keys = {
        (table, "growth_live_shadow_ledger_select") for table in exact_live_only_tables
    } | {(table, "growth_live_shadow_ledger_update") for table in exact_update_conditions}
    assert set(policies) == expected_policy_keys
    assert all(policy["command"] != "INSERT" for policy in policies.values())
    for table in exact_live_only_tables:
        select_policy = policies[(table, "growth_live_shadow_ledger_select")]
        assert select_policy == {
            "permissive": "PERMISSIVE",
            "roles": (HEALTH_CHECK_LEDGER_ROLE,),
            "command": "SELECT",
            "using": canonical_live_only_policy_expression(exact_select_conditions[table]),
            "with_check": "",
        }
    for table, condition in exact_update_conditions.items():
        canonical_condition = canonical_live_only_policy_expression(condition)
        assert policies[(table, "growth_live_shadow_ledger_update")] == {
            "permissive": "PERMISSIVE",
            "roles": (HEALTH_CHECK_LEDGER_ROLE,),
            "command": "UPDATE",
            "using": canonical_condition,
            "with_check": canonical_condition,
        }

    created_models = {
        operation.name
        for operation in exact_fence_migration.Migration.operations
        if operation.__class__.__name__ == "CreateModel"
    }
    assert {
        "SearchNetworkDispatchAuthorization",
        "SearchNetworkDispatchEnvelopeBinding",
    } <= created_models
    assert tuple(HEALTH_CHECK_BROKER_PRIVATE_TABLES) == (
        apps.get_model("market_research", "SearchNetworkDispatchAuthorization")._meta.db_table,
        apps.get_model("market_research", "SearchNetworkDispatchEnvelopeBinding")._meta.db_table,
    )

    for table in HEALTH_CHECK_LIVE_ONLY_TABLES:
        expected_triggers = live_only_expected_triggers(table)
        if table in {
            "market_research_liveproviderquotawindow",
            "market_research_searchprovideradmission",
            "market_research_searchexecutiongrant",
        }:
            assert "growth_market_research_live_context" not in expected_triggers
        else:
            assert expected_triggers["growth_market_research_live_context"] == (
                "growth_enforce_market_research_live_context",
                "BEFORE INSERT OR UPDATE",
            )
        assert expected_triggers["growth_market_research_reject_delete"] == (
            "growth_reject_market_research_delete",
            "BEFORE DELETE",
        )
        if table == "market_research_searchproviderbinding":
            assert expected_triggers["growth_market_research_binding_admission"] == (
                "growth_enforce_market_research_binding_admission",
                "BEFORE INSERT OR UPDATE",
            )
        else:
            assert "growth_market_research_binding_admission" not in expected_triggers
        if table in HEALTH_CHECK_LIVE_ONLY_APPEND_ONLY_TABLES:
            assert expected_triggers["growth_market_research_append_only"] == (
                "growth_reject_market_research_update",
                "BEFORE UPDATE",
            )
        else:
            assert "growth_market_research_append_only" not in expected_triggers
        if table in HEALTH_CHECK_LIVE_ONLY_SCOPE_TRIGGERS:
            trigger, function = HEALTH_CHECK_LIVE_ONLY_SCOPE_TRIGGERS[table]
            assert expected_triggers[trigger] == (function, "BEFORE INSERT OR UPDATE")


def test_live_only_health_check_enforces_role_specific_effective_grants():
    model_by_table = {
        model._meta.db_table: model
        for model in apps.get_models()
        if not model._meta.abstract and not model._meta.proxy
    }
    update_columns = HEALTH_CHECK_LIVE_ONLY_UPDATE_COLUMNS

    for table in HEALTH_CHECK_LIVE_ONLY_TABLES:
        columns = {field.column for field in model_by_table[table]._meta.fields}
        assert update_columns.get(table, set()) <= columns
        for column in columns:
            for role in (
                "showra_growth_dry_run",
                "showra_growth_sandbox",
                "showra_growth_live",
            ):
                assert expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=role,
                ) == {
                    "SELECT": False,
                    "INSERT": False,
                    "UPDATE": False,
                    "REFERENCES": False,
                }
            assert expected_column_privileges(
                table=table,
                column=column,
                expected_role=HEALTH_CHECK_NETWORK_ROLE,
            ) == {
                "SELECT": column in HEALTH_CHECK_NETWORK_READ_COLUMNS.get(table, set()),
                "INSERT": False,
                "UPDATE": False,
                "REFERENCES": False,
            }
            assert expected_column_privileges(
                table=table,
                column=column,
                expected_role=HEALTH_CHECK_LEDGER_ROLE,
            ) == {
                "SELECT": True,
                "INSERT": False,
                "UPDATE": column in update_columns.get(table, set()),
                "REFERENCES": False,
            }

    for table in HEALTH_CHECK_TENANT_CAPABILITY_TABLES:
        columns = {field.column for field in model_by_table[table]._meta.fields}
        for column in columns:
            for role in (
                "showra_growth_dry_run",
                "showra_growth_sandbox",
                "showra_growth_live",
                HEALTH_CHECK_LEDGER_ROLE,
                HEALTH_CHECK_NETWORK_ROLE,
            ):
                assert expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=role,
                ) == {
                    "SELECT": False,
                    "INSERT": False,
                    "UPDATE": False,
                    "REFERENCES": False,
                }

    for table in HEALTH_CHECK_BROKER_PRIVATE_TABLES:
        columns = {field.column for field in model_by_table[table]._meta.fields}
        for column in columns:
            for role in (
                "showra_growth_dry_run",
                "showra_growth_sandbox",
                "showra_growth_live",
                HEALTH_CHECK_LEDGER_ROLE,
                HEALTH_CHECK_NETWORK_ROLE,
                HEALTH_CHECK_BROKER_ROLE,
            ):
                assert expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=role,
                ) == {
                    "SELECT": False,
                    "INSERT": False,
                    "UPDATE": False,
                    "REFERENCES": False,
                }


def test_live_readiness_tables_are_worker_blocked_control_plane_truth() -> None:
    readiness_migration = import_module(
        "portfolio.migrations.0006_live_readiness_pre_mandate_ledger"
    )

    assert tuple(HEALTH_CHECK_CONTROL_PLANE_TABLES) == tuple(readiness_migration.READINESS_TABLES)
    assert HEALTH_CHECK_CONTROL_PLANE_POLICY_NAME == readiness_migration.TENANT_POLICY
    expected_expression = canonical_live_only_policy_expression(
        HEALTH_CHECK_CONTROL_PLANE_POLICY_EXPRESSION
    )
    expected_policy = control_plane_only_expected_policy()
    assert expected_policy == {
        "permissive": "PERMISSIVE",
        "roles": ("public",),
        "command": "ALL",
        "using": expected_expression,
        "with_check": expected_expression,
    }

    model_by_table = {
        model._meta.db_table: model
        for model in apps.get_models()
        if not model._meta.abstract and not model._meta.proxy
    }
    for table in HEALTH_CHECK_CONTROL_PLANE_TABLES:
        assert table in model_by_table
        for column in {field.column for field in model_by_table[table]._meta.fields}:
            for role in (
                "showra_growth_dry_run",
                "showra_growth_sandbox",
                "showra_growth_live",
                HEALTH_CHECK_LEDGER_ROLE,
                HEALTH_CHECK_NETWORK_ROLE,
            ):
                assert expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=role,
                ) == {
                    "SELECT": False,
                    "INSERT": False,
                    "UPDATE": False,
                    "REFERENCES": False,
                }


def test_live_shadow_health_check_has_exact_split_policy_and_lineage_contract() -> None:
    policies = live_only_expected_policies()

    assert not any("growth_market_research_live" in name for _table, name in policies)
    assert not any(name == "growth_live_shadow_network_select" for _table, name in policies)
    for (table, _name), policy in policies.items():
        assert "showra_growth_live" not in policy["roles"]
        expression = f"{policy['using']}{policy['with_check']}"
        assert "growth_live_shadow_operation_resource_allowed" in expression
        if table == "market_research_liveproviderquotawindow":
            assert "growth_live_shadow_organization_id" in expression

    for table in HEALTH_CHECK_LEDGER_LINEAGE_TABLES:
        assert (
            expected_column_privileges(
                table=table,
                column="id",
                expected_role=HEALTH_CHECK_LEDGER_ROLE,
            )["SELECT"]
            is True
        )
        assert (
            expected_column_privileges(
                table=table,
                column="id",
                expected_role=HEALTH_CHECK_NETWORK_ROLE,
            )["SELECT"]
            is False
        )
