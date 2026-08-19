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
    LIVE_PRODUCT_TRUTH_INSERT_TABLES as HEALTH_CHECK_PRODUCT_TRUTH_INSERT_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_PRODUCT_TRUTH_READ_TABLES as HEALTH_CHECK_PRODUCT_TRUTH_READ_TABLES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_PRODUCT_TRUTH_UPDATE_COLUMNS as HEALTH_CHECK_PRODUCT_TRUTH_UPDATE_COLUMNS,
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
    LIVE_SHADOW_LOCATOR_PRIVATE_EXTRA_TRIGGERS as HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LOCATOR_PRIVATE_POLICIES as HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_SHADOW_LOCATOR_PRIVATE_TABLES as HEALTH_CHECK_LOCATOR_PRIVATE_TABLES,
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
    private_page_migration = import_module("journeys.migrations.0020_controlled_private_page_case")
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
    migration_columns[private_page_migration.PREVIEW_TABLE] = set(
        private_page_migration.PREVIEW_UPDATE_COLUMNS
    )
    migration_columns[private_page_migration.OUTBOX_TABLE] = set(
        private_page_migration.OUTBOX_UPDATE_COLUMNS
    )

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


def test_live_product_truth_worker_grants_are_live_only_and_exact() -> None:
    migration = import_module("team_runtime.migrations.0014_live_product_truth_worker_permissions")

    assert migration.LIVE_ROLE == "showra_growth_live"
    assert set(migration.READ_TABLES) == HEALTH_CHECK_PRODUCT_TRUTH_READ_TABLES
    assert set(migration.INSERT_TABLES) == HEALTH_CHECK_PRODUCT_TRUTH_INSERT_TABLES
    assert {
        table: set(columns) for table, columns in migration.UPDATE_COLUMNS.items()
    } == HEALTH_CHECK_PRODUCT_TRUTH_UPDATE_COLUMNS

    for table in ("organizations_membership", "portfolio_catalogportfoliosyncstate"):
        assert expected_column_privileges(
            table=table,
            column="id",
            expected_role="showra_growth_live",
        ) == {
            "SELECT": True,
            "INSERT": False,
            "UPDATE": False,
            "REFERENCES": False,
        }
        for role in ("showra_growth_dry_run", "showra_growth_sandbox"):
            assert expected_column_privileges(
                table=table,
                column="id",
                expected_role=role,
            ) == {
                "SELECT": False,
                "INSERT": False,
                "UPDATE": False,
                "REFERENCES": False,
            }

    assert expected_column_privileges(
        table="team_runtime_idempotencyrecord",
        column="status",
        expected_role="showra_growth_live",
    ) == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": True,
        "REFERENCES": False,
    }
    assert (
        expected_column_privileges(
            table="team_runtime_teamrun",
            column="portfolio_snapshot_id",
            expected_role="showra_growth_live",
        )["UPDATE"]
        is True
    )
    assert expected_column_privileges(
        table="team_runtime_agentartifact",
        column="status",
        expected_role="showra_growth_live",
    ) == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": True,
        "REFERENCES": False,
    }
    assert (
        expected_column_privileges(
            table="team_runtime_agentartifact",
            column="structured_payload",
            expected_role="showra_growth_live",
        )["UPDATE"]
        is False
    )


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
    supplement_migration = import_module(
        "journeys.migrations.0019_canonical_account_qualification_supplement"
    )
    private_page_migration = import_module("journeys.migrations.0020_controlled_private_page_case")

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
        supplement_migration.TABLE,
        *private_page_migration.TABLES,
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
        supplement_migration.TABLE,
        *private_page_migration.TABLES,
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
        supplement_migration.TABLE,
        *private_page_migration.TABLES,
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


def test_canonical_account_supplement_rls_and_health_contract_is_append_only():
    migration = import_module("journeys.migrations.0019_canonical_account_qualification_supplement")

    assert migration.TABLE == "journeys_canonicalaccountqualificationsupplement"
    assert migration.TABLE in HEALTH_CHECK_MODE_TABLES
    assert migration.TABLE in HEALTH_CHECK_READ_TABLES
    assert migration.TABLE in HEALTH_CHECK_INSERT_TABLES
    assert migration.TABLE not in HEALTH_CHECK_UPDATE_COLUMNS
    assert migration.IMMUTABLE_TRIGGER == "growth_canonical_account_supplement_immutable"
    assert "BEFORE UPDATE OR DELETE" in migration.INSTALL_IMMUTABILITY_SQL
    assert "CanonicalAccountQualificationSupplement is immutable" in (
        migration.INSTALL_IMMUTABILITY_SQL
    )
    assert set(migration.MODE_ROLES) == {
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
    }
    for role, mode in migration.MODE_ROLES.items():
        assert mode_policy_name(table=migration.TABLE, mode=mode) == (
            f"growth_journey_mode_{mode.lower()}"
        )
        assert expected_column_privileges(
            table=migration.TABLE,
            column="status",
            expected_role=role,
        ) == {
            "SELECT": True,
            "INSERT": True,
            "UPDATE": False,
            "REFERENCES": False,
        }


def test_controlled_private_page_tables_have_exact_rls_and_mutation_surface():
    migration = import_module("journeys.migrations.0020_controlled_private_page_case")

    assert set(migration.TABLES) <= set(HEALTH_CHECK_MODE_TABLES)
    assert set(migration.TABLES) <= HEALTH_CHECK_READ_TABLES
    assert set(migration.TABLES) <= HEALTH_CHECK_INSERT_TABLES
    assert migration.CASE_TABLE not in HEALTH_CHECK_UPDATE_COLUMNS
    assert (
        set(migration.PREVIEW_UPDATE_COLUMNS)
        == HEALTH_CHECK_UPDATE_COLUMNS[migration.PREVIEW_TABLE]
    )
    assert (
        set(migration.OUTBOX_UPDATE_COLUMNS) == HEALTH_CHECK_UPDATE_COLUMNS[migration.OUTBOX_TABLE]
    )
    assert "BEFORE UPDATE OR DELETE" in migration.INSTALL_GUARDS_SQL
    assert "lineage is immutable" in migration.INSTALL_GUARDS_SQL
    assert "cannot be deleted" in migration.INSTALL_GUARDS_SQL
    for table in migration.TABLES:
        for role, mode in migration.MODE_ROLES.items():
            assert mode_policy_name(table=table, mode=mode) == (
                f"growth_journey_mode_{mode.lower()}"
            )
            assert expected_column_privileges(
                table=table,
                column="id",
                expected_role=role,
            ) == {
                "SELECT": True,
                "INSERT": True,
                "UPDATE": False,
                "REFERENCES": False,
            }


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
        *HEALTH_CHECK_LOCATOR_PRIVATE_TABLES,
    }

    assert set(HEALTH_CHECK_CONTROL_PLANE_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_CONTROL_PLANE_TABLES).isdisjoint(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert set(HEALTH_CHECK_LOCATOR_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_MODE_TABLES)
    assert set(HEALTH_CHECK_LOCATOR_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_LIVE_ONLY_TABLES)
    assert set(HEALTH_CHECK_LOCATOR_PRIVATE_TABLES).isdisjoint(HEALTH_CHECK_BROKER_PRIVATE_TABLES)
    assert set(HEALTH_CHECK_BROKER_PRIVATE_TABLES) <= set(HEALTH_CHECK_ALL_TABLES)
    assert set(HEALTH_CHECK_LOCATOR_PRIVATE_TABLES) <= set(HEALTH_CHECK_ALL_TABLES)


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
    locator_migration = import_module(
        "market_research.migrations.0026_persistent_source_locator_capability"
    )
    fetch_v2_pin_migration = import_module(
        "market_research.migrations.0027_canonical_source_fetch_v2_authority_pin"
    )
    issuer_profile_migration = import_module(
        "market_research.migrations.0028_cninfoissuerprofileattempt"
    )
    jiangsu_registry_migration = import_module(
        "market_research.migrations.0029_jiangsuofficialregistryattempt"
    )
    source_span_migration = import_module(
        "market_research.migrations.0030_source_evidence_text_spans_v1"
    )
    related_entity_migration = import_module(
        "market_research.migrations.0031_related_entity_observation_v1"
    )
    identity_application_migration = import_module(
        "market_research.migrations.0032_jiangsu_registry_identity_application_v1"
    )
    related_target_migration = import_module(
        "market_research.migrations.0033_related_target_discovery_v1"
    )
    qualification_related_migration = import_module(
        "market_research.migrations.0034_qualification_related_entity_evidence_link_v1"
    )
    identifier_discovery_migration = import_module(
        "market_research.migrations.0037_jiangsu_registry_identifier_discovery_v1"
    )
    short_name_validation_migration = import_module(
        "market_research.migrations.0038_related_entity_short_name_validation_v1"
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
    assert tuple(HEALTH_CHECK_LOCATOR_PRIVATE_TABLES) == (
        *locator_migration.LOCATOR_PRIVATE_TABLES,
        fetch_v2_pin_migration.TABLE,
        issuer_profile_migration.TABLE,
        jiangsu_registry_migration.TABLE,
        related_entity_migration.TABLE,
        identity_application_migration.BUNDLE_TABLE,
        related_target_migration.TABLE,
        qualification_related_migration.TABLE,
        identifier_discovery_migration.IDENTIFIER_TABLE,
        short_name_validation_migration.VALIDATION_TABLE,
        "market_research_downstreammatchreceipt",
        "market_research_b2bdirectoryevidence",
        "market_research_websiteattributionevidence",
        "market_research_downstreamtargetdispatchintent",
        "market_research_researchsourceadmission",
    )
    assert set(locator_migration.DENIED_WORKER_ROLES) == {
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        HEALTH_CHECK_BROKER_ROLE,
        HEALTH_CHECK_LEDGER_ROLE,
        HEALTH_CHECK_NETWORK_ROLE,
    }
    assert set(issuer_profile_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(jiangsu_registry_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(related_entity_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(identity_application_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(related_target_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(qualification_related_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(identifier_discovery_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert set(short_name_validation_migration.DENIED_WORKER_ROLES) == set(
        locator_migration.DENIED_WORKER_ROLES
    )
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[jiangsu_registry_migration.TABLE] == {
        "market_jiangsu_registry_guard": (
            "growth_guard_jiangsu_registry_attempt_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_registry_identifier_lineage": (
            "growth_guard_jiangsu_registry_identifier_lineage_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_registry_reject_delete": (
            "growth_reject_jiangsu_registry_delete_v1",
            "BEFORE DELETE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[
        identifier_discovery_migration.IDENTIFIER_TABLE
    ] == {
        "market_jiangsu_identifier_guard": (
            "growth_guard_jiangsu_identifier_attempt_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_identifier_reject_delete": (
            "growth_reject_jiangsu_identifier_delete_v1",
            "BEFORE DELETE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[
        identifier_discovery_migration.IDENTIFIER_TABLE
    ] == {
        "name": identifier_discovery_migration.TENANT_POLICY,
        "expression": HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[qualification_related_migration.TABLE][
            "expression"
        ],
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[
        short_name_validation_migration.VALIDATION_TABLE
    ] == {
        "market_related_short_name_validation_guard": (
            "growth_guard_related_short_name_validation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_validation_reject_delete": (
            "growth_reject_related_short_name_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_validation_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[
        short_name_validation_migration.VALIDATION_TABLE
    ] == {
        "name": short_name_validation_migration.TENANT_POLICY,
        "expression": HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[qualification_related_migration.TABLE][
            "expression"
        ],
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[related_entity_migration.TABLE] == {
        "market_related_entity_guard": (
            "growth_guard_related_entity_observation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_entity_reject_delete": (
            "growth_reject_related_entity_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_observation_guard": (
            "growth_guard_related_short_name_observation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_observation_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[related_target_migration.TABLE] == {
        "market_related_target_discovery_guard": (
            "growth_guard_related_target_discovery_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_target_discovery_reject_delete": (
            "growth_reject_related_target_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_discovery_guard": (
            "growth_guard_related_short_name_discovery_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_discovery_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[related_target_migration.TABLE] == {
        "name": related_target_migration.TENANT_POLICY,
        "expression": related_target_migration.TENANT_POLICY_EXPRESSION,
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_TRIGGERS[qualification_related_migration.TABLE] == {
        "market_qualification_related_evidence_guard": (
            "growth_guard_qualification_related_evidence_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_qualification_related_evidence_reject_delete": (
            "growth_reject_qualification_related_evidence_delete_v1",
            "BEFORE DELETE",
        ),
    }
    assert HEALTH_CHECK_LOCATOR_PRIVATE_POLICIES[qualification_related_migration.TABLE] == {
        "name": qualification_related_migration.TENANT_POLICY,
        "expression": qualification_related_migration.TENANT_POLICY_EXPRESSION,
    }
    evidence_triggers = live_only_expected_triggers(source_span_migration.TABLE)
    assert evidence_triggers["market_source_evidence_text_span_guard"] == (
        "growth_guard_source_evidence_text_spans_v1",
        "BEFORE INSERT OR UPDATE",
    )
    assert identity_application_migration.EVIDENCE_TABLE == source_span_migration.TABLE
    assert evidence_triggers["market_registry_evidence_lineage_guard"] == (
        "growth_guard_registry_evidence_lineage_v1",
        "BEFORE INSERT OR UPDATE",
    )
    study_triggers = live_only_expected_triggers("market_research_liveshadowstudy")
    assert study_triggers["market_study_multiround_authority_guard"] == (
        "growth_guard_study_multiround_authority_v3",
        "BEFORE INSERT OR UPDATE",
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

    for table in HEALTH_CHECK_LOCATOR_PRIVATE_TABLES:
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
