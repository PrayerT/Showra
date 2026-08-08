from __future__ import annotations

from importlib import import_module

import pytest


class _Cursor:
    def __init__(self, roles: dict[str, tuple[bool, ...]]) -> None:
        self.roles = roles
        self.executed: list[tuple[str, object | None]] = []
        self._rows: list[tuple[object, ...]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql: str, params=None) -> None:
        self.executed.append((sql, params))
        if "FROM pg_roles" in sql:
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


def _safe_roles(migration):
    safe = (False, False, False, False, False, False, True)
    return {role: safe for role in migration.MODE_ROLES}


def test_live_shadow_migration_installs_live_only_rls_scope_and_minimal_grants() -> None:
    migration = import_module("market_research.migrations.0002_live_rls_scope_guards")
    cursor = _Cursor(_safe_roles(migration))

    migration.install_live_rls_scope_guards(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    for table in migration.TABLES:
        assert f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY' in sql
        assert f'REVOKE ALL PRIVILEGES ON TABLE "{table}"' in sql
        assert f'CREATE POLICY "growth_market_research_live" ON "{table}"' in sql
        assert "execution_mode = 'LIVE' AND NOT simulation" in sql
    assert 'TO "showra_growth_live"' in sql
    assert 'TO "showra_growth_dry_run"' not in "\n".join(
        line for line in sql.splitlines() if line.startswith("GRANT")
    )
    assert 'TO "showra_growth_sandbox"' not in "\n".join(
        line for line in sql.splitlines() if line.startswith("GRANT")
    )
    assert "growth_enforce_market_research_live_context" in sql
    assert "growth_enforce_market_research_candidate_scope" in sql
    assert "growth_enforce_market_research_decision_scope" in sql
    assert "ALLOW_CANARY requires every qualification predicate to PASS" in sql
    assert set(migration.UPDATE_COLUMNS) == {
        "market_research_searchrun",
        "market_research_searchcandidateobservation",
    }
    assert "execution_mode" not in set().union(*map(set, migration.UPDATE_COLUMNS.values()))


def test_live_shadow_migration_rejects_missing_or_privileged_mode_roles() -> None:
    migration = import_module("market_research.migrations.0002_live_rls_scope_guards")
    with pytest.raises(RuntimeError, match="mode roles are missing"):
        migration.install_live_rls_scope_guards(None, _SchemaEditor(_Cursor({})))

    roles = _safe_roles(migration)
    roles[migration.LIVE_ROLE] = (False, False, False, True, False, False, True)
    with pytest.raises(RuntimeError, match="not fail-closed"):
        migration.install_live_rls_scope_guards(None, _SchemaEditor(_Cursor(roles)))


def test_live_shadow_guard_hardening_rejects_unsafe_bindings_and_deletes() -> None:
    migration = import_module("market_research.migrations.0004_database_guard_hardening")
    cursor = _Cursor({})

    migration.install_database_guard_hardening(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    assert "growth_enforce_market_research_binding_admission" in sql
    assert "official_or_authorized_interface" in sql
    assert "requires_login" in sql
    assert "requires_captcha" in sql
    assert "returns_personal_data" in sql
    assert "customer_side_effects" in sql
    assert "customer_write_operations" in sql
    assert "growth_reject_market_research_delete" in sql
    assert "BEFORE DELETE" in sql
    for table in migration.TABLES:
        assert f'ON "{table}"' in sql


def test_live_lineage_migration_replaces_guards_without_adding_trigger_names() -> None:
    migration = import_module(
        "market_research.migrations."
        "0005_remove_shadowqualificationdecision_market_research_recommendation_valid_and_more"
    )
    cursor = _Cursor({})

    migration.install_fail_closed_lineage_guards(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    assert "upstream_may_return_personal_data" in sql
    assert "persisted_personal_data" in sql
    assert "source_policy_set_hash" in sql
    assert "registry_snapshot_hash" in sql
    assert "SEARCH_METADATA_HINT" in sql
    assert "FETCHED_ORIGIN_SNAPSHOT" in sql
    assert "OFFICIAL_REGISTRY_RECORD" in sql
    assert "CANARY_CANDIDATE requires every predicate to PASS" in sql
    assert "QualificationEvidenceLink evidence level or entity mismatch" in sql
    assert "CREATE TRIGGER" not in sql


def test_live_shadow_runtime_ledger_installs_signed_receipt_and_trusted_writer_boundary() -> None:
    migration = import_module(
        "market_research.migrations.0007_searchattempt_reservation_document_and_more"
    )
    cursor = _Cursor(_safe_roles(migration))

    migration.install_live_shadow_runtime_ledger_guards(None, _SchemaEditor(cursor))

    sql = "\n".join(statement for statement, _ in cursor.executed)
    assert "current_setting('showra.organization_id', true)" in sql
    assert "growth_enforce_market_research_live_context" in sql
    assert "growth_validate_market_research_quota_accounting" in sql
    assert "growth_validate_market_research_study_accounting" in sql
    assert "growth_validate_canary_candidate_evidence" in sql
    assert "growth_jsonb_object_length(NEW.result_page_document) <> 23" in sql
    assert "search_attempt_ref" in sql
    assert "provider_binding_ref" in sql
    assert "request_nonce" in sql
    assert "provider_capabilities_hash" in sql
    assert "response_receipt_key_id" in sql
    assert "provider_receipt_payload_hash" in sql
    assert "provider_receipt_hmac" in sql
    assert "growth_is_valid_cn_uscc" in sql
    assert "official_domain_hint' IS DISTINCT FROM 'null'::jsonb" in sql
    assert "runtime_binding.desired_state = 'RUNNING'" in sql
    assert "runtime_binding.observed_state = 'RUNNING'" in sql
    assert set(migration.UPDATE_COLUMNS) == {
        "market_research_liveshadowstudy",
        "market_research_searchrun",
        "market_research_searchattempt",
        "market_research_searchcandidateobservation",
        migration.PLATFORM_TABLE,
    }
    for table in migration.TRUSTED_WRITER_TABLES:
        assert f'GRANT INSERT ON TABLE "{table}" TO "{migration.LIVE_ROLE}"' not in sql
    assert (
        f'GRANT SELECT, INSERT ON TABLE "{migration.PLATFORM_TABLE}" TO "{migration.LIVE_ROLE}"'
    ) in sql
    assert "CANARY_CANDIDATE requires 8 fetch-receipted predicate evidence links" in sql
