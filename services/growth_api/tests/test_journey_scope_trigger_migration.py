from __future__ import annotations

from importlib import import_module


class _FakeCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        assert params is None
        self.executed.append(sql)


class _FakeConnection:
    vendor = "postgresql"

    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _FakeSchemaEditor:
    def __init__(self, cursor: _FakeCursor) -> None:
        self.connection = _FakeConnection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


EXPECTED_SCENARIO_TABLES = {
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
}

EXPECTED_CHILD_TABLES = EXPECTED_SCENARIO_TABLES - {
    "journeys_prospectjourney",
    "journeys_suppressionentry",
}


def test_migration_installs_fail_closed_scope_trigger_on_every_journey_table() -> None:
    migration = import_module("journeys.migrations.0003_scope_triggers")
    cursor = _FakeCursor()

    migration.install_scope_triggers(None, _FakeSchemaEditor(cursor))

    assert set(migration.SCENARIO_SCOPE_TABLES) == EXPECTED_SCENARIO_TABLES
    assert set(migration.JOURNEY_SCOPE_TABLES) == EXPECTED_CHILD_TABLES
    sql = "\n".join(cursor.executed)
    for table in EXPECTED_SCENARIO_TABLES:
        assert (
            'CREATE TRIGGER "growth_journey_00_scenario_scope" '
            f'BEFORE INSERT OR UPDATE ON "{table}"'
        ) in sql
    for table in EXPECTED_CHILD_TABLES:
        assert (
            f'CREATE TRIGGER "growth_journey_10_child_scope" BEFORE INSERT OR UPDATE ON "{table}"'
        ) in sql

    assert sql.count("CREATE TRIGGER") == (
        len(EXPECTED_SCENARIO_TABLES)
        + len(EXPECTED_CHILD_TABLES)
        + len(migration.SPECIALIZED_SCOPE_TRIGGERS)
    )
    assert "SECURITY INVOKER" in sql
    assert "SET search_path = pg_catalog, public" in sql
    assert "SECURITY DEFINER" not in sql
    assert "scenario.organization_id = NEW.organization_id" in sql
    assert "scenario.execution_mode = NEW.execution_mode" in sql
    assert "journey.scenario_id IS NOT DISTINCT FROM NEW.scenario_id" in sql


def test_migration_covers_every_required_lineage_and_latest_pointer() -> None:
    migration = import_module("journeys.migrations.0003_scope_triggers")
    cursor = _FakeCursor()

    migration.install_scope_triggers(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(cursor.executed)
    required_functions = {
        "growth_enforce_journey_scenario_scope",
        "growth_enforce_journey_child_scope",
        "growth_enforce_prospect_journey_lineage",
        "growth_enforce_journey_page_lineage",
        "growth_enforce_journey_message_lineage",
        "growth_enforce_journey_delivery_lineage",
        "growth_enforce_journey_budget_lineage",
        "growth_enforce_journey_frequency_lineage",
        "growth_enforce_journey_handoff_subject",
    }
    for function in required_functions:
        assert f"CREATE OR REPLACE FUNCTION public.{function}()" in sql

    for relation in (
        "experiments_autopilotcampaign",
        "teams_growthmandate",
        "portfolio_productmarkethypothesis",
        "portfolio_productsnapshot",
        "team_runtime_teamruntimebinding",
    ):
        assert f"public.{relation}" in sql
    for pointer in (
        "personalized_page_version_id",
        "latest_policy_decision_id",
        "latest_delivery_attempt_id",
        "latest_engagement_event_id",
        "followup_schedule_id",
        "handoff_id",
    ):
        assert pointer in sql
    for fence in (
        "mandate_version",
        "activation_epoch",
        "binding_generation",
        "normalized_account_key",
    ):
        assert fence in sql

    assert "endpoint.journey_id = journey.id" in sql
    assert "message.journey_id = journey.id" in sql
    assert "decision.journey_id = journey.id" in sql
    assert "campaign.id = journey.campaign_id" in sql
    assert "mandate.id = journey.mandate_id" in sql
    assert "NEW.subject_type = 'PROSPECT_JOURNEY'" in sql
    assert "NEW.subject_id IS DISTINCT FROM NEW.journey_id" in sql


def test_reverse_migration_removes_every_trigger_before_functions() -> None:
    migration = import_module("journeys.migrations.0003_scope_triggers")
    cursor = _FakeCursor()

    migration.remove_scope_triggers(None, _FakeSchemaEditor(cursor))

    sql = "\n".join(cursor.executed)
    for table in EXPECTED_SCENARIO_TABLES:
        assert (f'DROP TRIGGER IF EXISTS "growth_journey_00_scenario_scope" ON "{table}"') in sql
    for table in EXPECTED_CHILD_TABLES:
        assert (f'DROP TRIGGER IF EXISTS "growth_journey_10_child_scope" ON "{table}"') in sql
    for table, trigger, function in migration.SPECIALIZED_SCOPE_TRIGGERS:
        assert f'DROP TRIGGER IF EXISTS "{trigger}" ON "{table}"' in sql
        assert f"DROP FUNCTION IF EXISTS public.{function}();" in sql
    assert sql.rfind("DROP TRIGGER") < sql.find("DROP FUNCTION")
