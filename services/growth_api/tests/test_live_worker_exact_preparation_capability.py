from importlib import import_module
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from asgiref.sync import async_to_sync
from django.core.management.base import CommandError
from django.db import connection, transaction

from growth_runtime.live_research_team_django_port import (
    DjangoPostgresLiveResearchTeamRuntimePortV1,
)
from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ROLE,
    LIVE_SHADOW_BROKER_ROLE,
    LIVE_SHADOW_LEDGER_ROLE,
    LIVE_SHADOW_NETWORK_ROLE,
    ROLE_BY_MODE,
)
from team_runtime.models import TeamRun, TeamRunStatus
from tests.test_cninfo_canonical_exact_operation import _graph as _search_graph
from tests.test_live_research_team_django_port import (
    _AdmissionPolicy,
    _AgentInputProjection,
    _graph,
    _SubjectResolver,
)

MIGRATION = import_module(
    "market_research.migrations.0040_live_worker_exact_preparation_absence_capability"
)
CALL_SQL = "SELECT public.growth_live_exact_preparation_provider_rows_absent_v1(%s, %s, %s)"


def test_exact_preparation_capability_migration_is_narrow() -> None:
    source = Path(MIGRATION.__file__).read_text(encoding="utf-8")

    assert MIGRATION.CAPABILITY_FUNCTION == (
        "public.growth_live_exact_preparation_provider_rows_absent_v1(uuid, uuid, uuid)"
    )
    assert "SECURITY DEFINER" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "SET search_path = pg_catalog" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "SET row_security = off" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "SESSION_USER::text <> 'showra_growth_live'" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "invoker_role <> 'showra_growth_live'" in MIGRATION.CREATE_CAPABILITY_SQL
    assert MIGRATION.CREATE_CAPABILITY_SQL.count("FOR UPDATE") == 2
    assert "team_runtime_teamrun" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "market_research_searchrun" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "market_research_sourcefetchattempt" in MIGRATION.CREATE_CAPABILITY_SQL
    assert "FROM PUBLIC, {grantees}" in source
    assert "TO {_quote(schema_editor, LIVE_WORKER_ROLE)}" in source


@pytest.mark.django_db(transaction=True)
def test_live_worker_can_only_call_exact_preparation_absence_capability() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL SECURITY DEFINER capability is required")

    organization, mandate, _, subject, run_input = _graph(
        slug="live-worker-exact-preparation-capability"
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(first_role_runs=True),
        agent_input_projection_service=_AgentInputProjection(),
    )
    async_to_sync(port.admit_run)(run_input)
    team_run_id = run_input.team_run_id.removeprefix("team-run:")
    team_run = TeamRun.objects.get(id=team_run_id)
    team_run.status = TeamRunStatus.RUNNING
    team_run.save(update_fields=["status", "updated_at"])
    denied_roles = (
        ROLE_BY_MODE["DRY_RUN"],
        ROLE_BY_MODE["SANDBOX"],
        LIVE_SHADOW_NETWORK_ROLE,
        LIVE_SHADOW_LEDGER_ROLE,
        LIVE_SHADOW_BROKER_ROLE,
    )
    params = [organization.id, mandate.id, team_run_id]
    settings = connection.settings_dict

    def direct_connection(role: str):
        return psycopg.connect(
            dbname=settings["NAME"],
            user=role,
            password=role,
            host=settings.get("HOST") or "127.0.0.1",
            port=settings.get("PORT") or 5432,
        )

    live = direct_connection(LIVE_ROLE)
    owner = psycopg.connect(
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings.get("PASSWORD") or "",
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )
    try:
        with live.cursor() as cursor:
            cursor.execute(CALL_SQL, params)
            assert cursor.fetchone() == (True,)
            cursor.execute(
                "SELECT has_table_privilege(current_user, 'market_research_searchrun', 'SELECT')"
            )
            assert cursor.fetchone() == (False,)
            cursor.execute(
                "SELECT has_table_privilege(current_user, "
                "'market_research_sourcefetchattempt', 'SELECT')"
            )
            assert cursor.fetchone() == (False,)

        with owner.cursor() as cursor:
            cursor.execute("SET lock_timeout = '250ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                cursor.execute(
                    "SELECT 1 FROM team_runtime_teamruntimebinding "
                    "WHERE id = %s FOR KEY SHARE NOWAIT",
                    [run_input.runtime_binding_id.removeprefix("runtime-binding:")],
                )
            owner.rollback()
        live.rollback()

        with live.cursor() as cursor:
            for wrong_params in (
                [uuid4(), mandate.id, team_run_id],
                [organization.id, uuid4(), team_run_id],
                [organization.id, mandate.id, uuid4()],
                [organization.id, mandate.id, None],
            ):
                cursor.execute(CALL_SQL, wrong_params)
                assert cursor.fetchone() == (False,)
        live.rollback()

        with owner.cursor() as cursor, pytest.raises(psycopg.errors.InsufficientPrivilege):
            cursor.execute(CALL_SQL, params)
        owner.rollback()
        with owner.cursor() as cursor:
            cursor.execute(f"SET ROLE {LIVE_ROLE}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(CALL_SQL, params)
        owner.rollback()
    finally:
        owner.close()
        live.close()

    for denied_role in denied_roles:
        denied = direct_connection(denied_role)
        try:
            with denied.cursor() as cursor, pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(CALL_SQL, params)
            denied.rollback()
        finally:
            denied.close()


@pytest.mark.django_db(transaction=True)
def test_exact_preparation_capability_rejects_existing_mandate_search_run() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL SECURITY DEFINER capability is required")

    organization, attempt, _provider, _page, _handoffs = _search_graph(
        "live-worker-exact-preparation-existing-search"
    )
    mandate = attempt.search_run.mandate
    team_run = TeamRun.objects.get(mandate=mandate)
    team_run.status = TeamRunStatus.RUNNING
    team_run.save(update_fields=["status", "updated_at"])

    settings = connection.settings_dict
    live = psycopg.connect(
        dbname=settings["NAME"],
        user=LIVE_ROLE,
        password=LIVE_ROLE,
        host=settings.get("HOST") or "127.0.0.1",
        port=settings.get("PORT") or 5432,
    )
    try:
        with live.cursor() as cursor:
            cursor.execute(CALL_SQL, [organization.id, mandate.id, team_run.id])
            assert cursor.fetchone() == (False,)
        live.rollback()
    finally:
        live.close()


@pytest.mark.django_db(transaction=True)
def test_exact_preparation_capability_health_rejects_security_drift() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL routine security attributes are required")

    command_module = import_module("team_runtime.management.commands.check_growth_mode_isolation")
    command = command_module.Command()
    tamper_statements = (
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} SECURITY INVOKER",
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} SET row_security = on",
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} SET search_path = public",
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} STABLE",
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} PARALLEL SAFE",
        f"ALTER FUNCTION {MIGRATION.CAPABILITY_FUNCTION} OWNER TO {LIVE_ROLE}",
        f"GRANT EXECUTE ON FUNCTION {MIGRATION.CAPABILITY_FUNCTION} TO {LIVE_SHADOW_LEDGER_ROLE}",
    )
    for statement in tamper_statements:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
            with pytest.raises(
                CommandError,
                match="LIVE exact-preparation absence capability contract mismatch",
            ):
                command._assert_live_worker_exact_preparation_capability(cursor)
            transaction.set_rollback(True)


@pytest.mark.django_db(transaction=True)
def test_exact_preparation_capability_reverse_drops_and_forward_restores() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL routine lifecycle is required")

    with connection.schema_editor() as schema_editor:
        MIGRATION.drop_exact_preparation_absence_capability(None, schema_editor)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regprocedure(%s)", [MIGRATION.CAPABILITY_FUNCTION])
            assert cursor.fetchone() == (None,)
    finally:
        with connection.schema_editor() as schema_editor:
            MIGRATION.create_exact_preparation_absence_capability(None, schema_editor)

    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regprocedure(%s)", [MIGRATION.CAPABILITY_FUNCTION])
        assert cursor.fetchone()[0] is not None
