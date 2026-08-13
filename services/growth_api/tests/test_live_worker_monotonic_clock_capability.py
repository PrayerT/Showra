from importlib import import_module
from pathlib import Path

import pytest
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction

from team_runtime.management.commands.check_growth_mode_isolation import (
    LIVE_ROLE,
    LIVE_SHADOW_BROKER_ROLE,
    LIVE_SHADOW_LEDGER_ROLE,
    LIVE_SHADOW_NETWORK_ROLE,
    ROLE_BY_MODE,
)

MIGRATION = import_module("market_research.migrations.0039_live_worker_monotonic_clock_capability")


def test_live_worker_clock_migration_is_narrow_and_reversible() -> None:
    source = Path(MIGRATION.__file__).read_text(encoding="utf-8")

    assert MIGRATION.MONOTONIC_CLOCK_FUNCTION == ("public.growth_live_shadow_monotonic_now()")
    assert MIGRATION.LIVE_WORKER_ROLE == "showra_growth_live"
    assert "FROM PUBLIC, {grantees}" in source
    assert "GRANT EXECUTE ON FUNCTION {MONOTONIC_CLOCK_FUNCTION}" in source
    assert "TO {_quote(schema_editor, LIVE_WORKER_ROLE)}" in source
    assert "REVOKE ALL ON FUNCTION {MONOTONIC_CLOCK_FUNCTION}" in source


@pytest.mark.django_db(transaction=True)
def test_live_worker_alone_can_execute_monotonic_clock() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL routine ACLs are required")

    denied_roles = (
        ROLE_BY_MODE["DRY_RUN"],
        ROLE_BY_MODE["SANDBOX"],
        LIVE_SHADOW_NETWORK_ROLE,
        LIVE_SHADOW_LEDGER_ROLE,
        LIVE_SHADOW_BROKER_ROLE,
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT proc.prosecdef, proc.proconfig, "
            "EXISTS (SELECT 1 FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'), "
            "has_function_privilege(%s, proc.oid, 'EXECUTE'), "
            "ARRAY(SELECT has_function_privilege(role_name, proc.oid, 'EXECUTE') "
            "FROM unnest(%s::text[]) AS role_name ORDER BY role_name) "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.oid = %s::regprocedure",
            [
                LIVE_ROLE,
                list(denied_roles),
                MIGRATION.MONOTONIC_CLOCK_FUNCTION,
            ],
        )
        (
            security_definer,
            settings,
            public_execute,
            live_execute,
            denied_execute,
        ) = cursor.fetchone()

    assert security_definer is True
    assert set(settings or ()) == {
        "search_path=pg_catalog, public",
        "row_security=off",
    }
    assert public_execute is False
    assert live_execute is True
    assert denied_execute == [False] * len(denied_roles)

    quote = connection.ops.quote_name
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {quote(LIVE_ROLE)}")
        cursor.execute(f"SELECT {MIGRATION.MONOTONIC_CLOCK_FUNCTION}")
        assert cursor.fetchone()[0] is not None

    for denied_role in denied_roles:
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL ROLE {quote(denied_role)}")
            cursor.execute(f"SELECT {MIGRATION.MONOTONIC_CLOCK_FUNCTION}")


@pytest.mark.django_db(transaction=True)
def test_live_worker_clock_health_rejects_function_security_drift() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL routine security attributes are required")

    command_module = import_module("team_runtime.management.commands.check_growth_mode_isolation")
    command = command_module.Command()
    tamper_statements = (
        f"ALTER FUNCTION {MIGRATION.MONOTONIC_CLOCK_FUNCTION} SECURITY INVOKER",
        f"ALTER FUNCTION {MIGRATION.MONOTONIC_CLOCK_FUNCTION} SET row_security = on",
        f"ALTER FUNCTION {MIGRATION.MONOTONIC_CLOCK_FUNCTION} SET search_path = public",
    )
    for statement in tamper_statements:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement)
            with pytest.raises(
                CommandError,
                match="LIVE monotonic clock capability privilege mismatch",
            ):
                command._assert_live_worker_monotonic_clock_capability(cursor)
            transaction.set_rollback(True)


@pytest.mark.django_db(transaction=True)
def test_live_worker_clock_reverse_revokes_and_forward_restores_capability() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL routine ACLs are required")

    quote = connection.ops.quote_name
    with connection.schema_editor() as schema_editor:
        MIGRATION.revoke_live_worker_clock_capability(None, schema_editor)
    try:
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL ROLE {quote(LIVE_ROLE)}")
            cursor.execute(f"SELECT {MIGRATION.MONOTONIC_CLOCK_FUNCTION}")
    finally:
        with connection.schema_editor() as schema_editor:
            MIGRATION.grant_live_worker_clock_capability(None, schema_editor)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL ROLE {quote(LIVE_ROLE)}")
        cursor.execute(f"SELECT {MIGRATION.MONOTONIC_CLOCK_FUNCTION}")
        assert cursor.fetchone()[0] is not None
