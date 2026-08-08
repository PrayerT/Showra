from __future__ import annotations

from importlib import import_module

import pytest


class _Cursor:
    def __init__(
        self,
        roles: dict[str, tuple[bool, ...]],
        *,
        memberships: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self.roles = roles
        self.memberships = memberships
        self.executed: list[tuple[str, object | None]] = []
        self._rows: list[tuple[object, ...]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        self.executed.append((sql, params))
        if "FROM pg_auth_members" in sql:
            self._rows = list(self.memberships)
        elif "FROM pg_roles" in sql:
            self._rows = [(role, *attributes) for role, attributes in self.roles.items()]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows


class _Connection:
    vendor = "postgresql"

    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _SchemaEditor:
    def __init__(self, cursor: _Cursor) -> None:
        self.connection = _Connection(cursor)

    @staticmethod
    def quote_name(value: str) -> str:
        return f'"{value}"'


def _migration():
    return import_module("market_research.migrations.0008_live_shadow_split_role_least_privilege")


def _safe_roles(migration):
    safe = (False, False, False, False, False, False, True)
    return {role: safe for role in migration.VALIDATED_ROLES}


def test_split_role_migration_depends_only_on_ledger_0007() -> None:
    migration = _migration()

    assert migration.Migration.dependencies == [
        ("market_research", "0007_searchattempt_reservation_document_and_more")
    ]


def test_split_role_migration_installs_exact_network_and_ledger_matrix() -> None:
    migration = _migration()
    cursor = _Cursor(_safe_roles(migration))

    migration.install_live_shadow_split_role_least_privilege(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _params in cursor.executed)
    all_roles = ", ".join(f'"{role}"' for role in migration.VALIDATED_ROLES)
    for table in migration.TENANT_TABLES:
        assert f'REVOKE ALL PRIVILEGES ON TABLE "{table}" FROM {all_roles}' in sql
        assert f'CREATE POLICY "growth_live_shadow_ledger_select" ON "{table}"' in sql
        assert f'CREATE POLICY "growth_live_shadow_ledger_insert" ON "{table}"' in sql
        assert "execution_mode = 'LIVE' AND NOT simulation" in sql
        assert "organization_id = public.growth_live_shadow_organization_id()" in sql
    assert sql.count('CREATE POLICY "growth_live_shadow_network_select"') == len(
        migration.NETWORK_READ_TABLES
    )
    assert migration.NETWORK_READ_TABLES == ("market_research_searchattempt",)
    network_columns = ", ".join(
        f'"{column}"' for column in migration.NETWORK_READ_COLUMNS["market_research_searchattempt"]
    )
    assert (
        f'GRANT SELECT ({network_columns}) ON TABLE "market_research_searchattempt" '
        'TO "showra_growth_live_shadow_network"'
    ) in sql
    assert 'GRANT SELECT ON TABLE "market_research_searchattempt"' not in sql
    assert (
        "reserved_cost_micros"
        not in migration.NETWORK_READ_COLUMNS["market_research_searchattempt"]
    )
    assert (
        "reservation_document"
        not in migration.NETWORK_READ_COLUMNS["market_research_searchattempt"]
    )
    assert "GRANT INSERT ON TABLE" not in "\n".join(
        line for line in sql.splitlines() if migration.NETWORK_ROLE in line
    )
    assert "GRANT UPDATE (" not in "\n".join(
        line for line in sql.splitlines() if migration.NETWORK_ROLE in line
    )
    assert f'TO "{migration.LEGACY_LIVE_ROLE}"' not in "\n".join(
        line for line in sql.splitlines() if line.startswith("GRANT")
    )


def test_split_role_migration_has_separate_minimal_global_quota_policies() -> None:
    migration = _migration()
    cursor = _Cursor(_safe_roles(migration))

    migration.install_live_shadow_split_role_least_privilege(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _params in cursor.executed)
    quota = migration.GLOBAL_QUOTA_TABLE
    for command in ("select", "insert", "update"):
        assert f'CREATE POLICY "growth_live_shadow_quota_{command}" ON "{quota}"' in sql
    quota_statements = "\n".join(line for line in sql.splitlines() if quota in line)
    assert "execution_mode = 'LIVE' AND NOT simulation" in quota_statements
    assert "growth_live_shadow_organization_id" not in quota_statements
    assert migration.NETWORK_ROLE not in "\n".join(
        line for line in quota_statements.splitlines() if line.startswith("GRANT")
    )


def test_split_role_migration_limits_lineage_reads_and_denies_journey_surfaces() -> None:
    migration = _migration()
    cursor = _Cursor(_safe_roles(migration))

    migration.install_live_shadow_split_role_least_privilege(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _params in cursor.executed)
    for table, condition in migration.LINEAGE_POLICY_CONDITIONS.items():
        assert (
            'CREATE POLICY "growth_live_shadow_ledger_lineage_select" '
            f'ON "{table}" FOR SELECT TO "{migration.LEDGER_ROLE}" USING ({condition})'
        ) in sql
    split_roles = ", ".join(f'"{role}"' for role in migration.SPLIT_ROLES)
    for table in migration.JOURNEY_FORBIDDEN_TABLES:
        assert f'REVOKE ALL PRIVILEGES ON TABLE "{table}" FROM {split_roles}' in sql


def test_split_role_migration_rejects_missing_privileged_or_inheriting_roles() -> None:
    migration = _migration()
    with pytest.raises(RuntimeError, match="split roles are missing"):
        migration.install_live_shadow_split_role_least_privilege(
            None,
            _SchemaEditor(_Cursor({})),
        )

    roles = _safe_roles(migration)
    roles[migration.NETWORK_ROLE] = (False, False, False, False, False, True, True)
    with pytest.raises(RuntimeError, match="not fail-closed"):
        migration.install_live_shadow_split_role_least_privilege(
            None,
            _SchemaEditor(_Cursor(roles)),
        )

    with pytest.raises(RuntimeError, match="must not inherit"):
        migration.install_live_shadow_split_role_least_privilege(
            None,
            _SchemaEditor(
                _Cursor(
                    _safe_roles(migration),
                    memberships=((migration.NETWORK_ROLE, migration.LEGACY_LIVE_ROLE),),
                )
            ),
        )
