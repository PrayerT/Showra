from __future__ import annotations

import io
import json

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

import market_research.jiangsu_registry_identifier_exact_operation as identifier_exact
from market_research.jiangsu_official_registry_exact_operation import (
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.jiangsu_official_registry_orchestration import (
    run_jiangsu_official_registry_exact_operation_v1,
    run_jiangsu_official_registry_from_identifier_receipt_v1,
)
from market_research.jiangsu_registry_identifier_exact_operation import (
    JiangsuRegistryIdentifierExactOperationConflict,
)
from market_research.jiangsu_registry_identifier_orchestration import (
    preflight_jiangsu_registry_identifier_discovery_v1,
    run_jiangsu_registry_identifier_discovery_v1,
)
from market_research.jiangsu_registry_identity_orchestration import (
    apply_jiangsu_registry_identity_from_receipt_v1,
)
from market_research.management.commands.run_jiangsu_official_registry_exact_operation import (
    Command as RegistryCommand,
)
from market_research.management.commands.run_jiangsu_registry_identifier_discovery import (
    Command as IdentifierCommand,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    JiangsuOfficialRegistryAttempt,
    JiangsuRegistryIdentifierDiscoveryAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
)
from market_research.related_target_discovery_orchestration import (
    execute_related_target_discovery_v1,
)
from providers.jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
)
from tests.test_cninfo_canonical_orchestration import _environment
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)
from tests.test_related_target_discovery_exact_operation import (
    _committed_observation,
    _target_transport,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)

LEGAL_NAME = "示例液压股份有限公司"
USCC = "91320400773797680R"


def _exact_environment() -> dict[str, str]:
    return {
        **_environment(),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY": (
            "identifier-discovery-receipt-key-material-v1"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_ID": (
            "identifier-discovery-receipt"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_VERSION": "v1",
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": (
            "exact-pair-registry-receipt-key-material-v1"
        ),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": ("exact-pair-registry-receipt"),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION": "v1",
    }


def _registry_transport(*, name_only: bool) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html;charset=UTF-8",
                    "set-cookie": "JSESSIONID=process-only; Path=/; HttpOnly",
                },
                content=b"<html><body>public registry</body></html>",
            )
        assert str(request.url.copy_with(query=None)) == (JIANGSU_OFFICIAL_REGISTRY_QUERY_URL)
        assert request.url.params["webQueryCondition[0].fieldQueryValue"] == LEGAL_NAME
        if name_only:
            assert "QYZCH" not in str(request.url)
            assert "webQueryCondition[1].fieldQueryValue" not in request.url.params
        else:
            assert request.url.params["webQueryCondition[1].fieldQueryValue"] == USCC
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=(
                "<table><tbody><tr>"
                f"<td>{LEGAL_NAME}</td><td>{USCC}</td><td></td><td>在业</td>"
                "</tr></tbody></table>"
            ).encode(),
        )

    return httpx.MockTransport(handler)


def _committed_target(tmp_path, slug: str):
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, observation = _committed_observation(tmp_path, slug)
    target_calls: list[str] = []
    target = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport(target_calls),
    )
    assert target.committed is not None
    return graph, target.committed


def _committed_identifier_registry(tmp_path, slug: str):
    graph, target = _committed_target(tmp_path, slug)
    environment = _exact_environment()
    identifier_calls: list[str] = []

    def identifier_handler(request: httpx.Request) -> httpx.Response:
        identifier_calls.append(request.url.path)
        return _registry_transport(name_only=True).handle_request(request)

    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=httpx.MockTransport(identifier_handler),
    )
    registry_calls: list[str] = []

    def registry_handler(request: httpx.Request) -> httpx.Response:
        registry_calls.append(request.url.path)
        return _registry_transport(name_only=False).handle_request(request)

    execution = run_jiangsu_official_registry_from_identifier_receipt_v1(
        organization_id=graph["organization"].id,
        identifier_lookup_attempt_id=identifier.attempt_id,
        environment=environment,
        transport=httpx.MockTransport(registry_handler),
    )
    attempt = JiangsuOfficialRegistryAttempt.objects.get(id=execution.attempt_id)
    with transaction.atomic():
        committed = load_committed_jiangsu_official_registry_evidence_v1(
            organization_id=graph["organization"].id,
            registry_attempt_id=attempt.id,
        )
    profile = CninfoIssuerProfileAttempt.objects.get(id=target.target_profile_attempt_id)
    candidate = SearchCandidateObservation.objects.get(id=target.target_candidate_observation_id)
    return (
        graph,
        target,
        profile,
        candidate,
        identifier,
        attempt,
        committed,
        identifier_calls,
        registry_calls,
    )


def test_ref_only_identifier_to_registry_to_identity_graph(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL exact identifier graph")
    graph, target = _committed_target(tmp_path, "identifier-full-graph")
    environment = _exact_environment()
    before = JiangsuRegistryIdentifierDiscoveryAttempt.objects.count()
    preflight = preflight_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=httpx.MockTransport(
            lambda _request: (_ for _ in ()).throw(
                AssertionError("identifier preflight cannot open network")
            )
        ),
    )
    assert preflight.network_request_count == preflight.database_write_count == 0
    assert JiangsuRegistryIdentifierDiscoveryAttempt.objects.count() == before

    identifier_calls: list[str] = []

    def counting_handler(request: httpx.Request) -> httpx.Response:
        identifier_calls.append(request.url.path)
        return _registry_transport(name_only=True).handle_request(request)

    transport = httpx.MockTransport(counting_handler)
    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=transport,
    )
    replay = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=transport,
    )
    assert identifier.state == "COMMITTED"
    assert replay.state == "ALREADY_COMMITTED"
    assert identifier_calls == [
        "/credit/credit/p/common/ucc/webIndex.do",
        "/credit/credit/p/common/ucc/webPageList.do",
    ]
    assert identifier.result.registration_identifier == USCC

    registry = run_jiangsu_official_registry_from_identifier_receipt_v1(
        organization_id=graph["organization"].id,
        identifier_lookup_attempt_id=identifier.attempt_id,
        environment=environment,
        transport=_registry_transport(name_only=False),
    )
    row = JiangsuOfficialRegistryAttempt.objects.get(id=registry.attempt_id)
    assert row.identifier_lookup_attempt_id == identifier.attempt_id
    identity = apply_jiangsu_registry_identity_from_receipt_v1(
        organization_id=graph["organization"].id,
        registry_attempt_id=registry.attempt_id,
    )
    assert identity.applied.candidate_observation_id == target.target_candidate_observation_id
    assert identity.applied.receipt_lineage_kind == "JIANGSU_OFFICIAL_REGISTRY"

    with pytest.raises(Exception, match="JIANGSU_REGISTRY_IDENTIFIER_RECEIPT_REQUIRED"):
        run_jiangsu_official_registry_exact_operation_v1(
            organization_id=graph["organization"].id,
            profile_attempt_id=target.target_profile_attempt_id,
            candidate_observation_id=target.target_candidate_observation_id,
            registration_identifier_hint="913204007876980429",
            environment=environment,
            transport=_registry_transport(name_only=False),
        )


def test_commands_are_ref_only_and_identifier_failure_reconciles(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL exact identifier graph")
    graph, target = _committed_target(tmp_path, "identifier-command-and-reconcile")
    environment = _exact_environment()
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    output = io.StringIO()
    call_command(
        "run_jiangsu_registry_identifier_discovery",
        organization_id=str(graph["organization"].id),
        related_target_discovery_attempt_id=str(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=str(target.target_candidate_observation_id),
        check_only=True,
        stdout=output,
    )
    command_result = json.loads(output.getvalue())
    assert command_result["state"] == "READY"
    assert command_result["network_request_count"] == 0
    for command in (IdentifierCommand(), RegistryCommand()):
        parser = command.create_parser("manage.py", "exact-operation")
        destinations = {action.dest for action in parser._actions}  # noqa: SLF001
        assert "registration_identifier_hint" not in destinations
        assert "legal_name" not in destinations

    settlement = identifier_exact._settle_failed_attempt

    def fail_settlement(**_kwargs):
        raise DatabaseError("simulated terminalization loss")

    monkeypatch.setattr(identifier_exact, "_settle_failed_attempt", fail_settlement)

    def challenge(request: httpx.Request) -> httpx.Response:
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"<html>public</html>",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content="<html>需要验证码</html>".encode(),
        )

    with pytest.raises(
        JiangsuRegistryIdentifierExactOperationConflict,
        match="JIANGSU_IDENTIFIER_FAILURE_SETTLEMENT_REQUIRED",
    ):
        run_jiangsu_registry_identifier_discovery_v1(
            organization_id=graph["organization"].id,
            related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
            target_candidate_observation_id=target.target_candidate_observation_id,
            environment=environment,
            transport=httpx.MockTransport(challenge),
        )
    attempt = JiangsuRegistryIdentifierDiscoveryAttempt.objects.get(
        related_target_discovery_id=target.related_target_discovery_attempt_id
    )
    assert attempt.status == SearchAttemptStatus.RUNNING
    monkeypatch.setattr(identifier_exact, "_settle_failed_attempt", settlement)
    with pytest.raises(
        JiangsuRegistryIdentifierExactOperationConflict,
        match="JIANGSU_IDENTIFIER_PRIOR_RESPONSE_RECONCILED",
    ):
        run_jiangsu_registry_identifier_discovery_v1(
            organization_id=graph["organization"].id,
            related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
            target_candidate_observation_id=target.target_candidate_observation_id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: (_ for _ in ()).throw(
                    AssertionError("reconciliation cannot repeat network")
                )
            ),
        )
    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.AMBIGUOUS


def test_identifier_postgres_guards_and_worker_acl(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL identifier guards")
    graph, target = _committed_target(tmp_path, "identifier-postgres-guards")
    result = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=_exact_environment(),
        transport=_registry_transport(name_only=True),
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        JiangsuRegistryIdentifierDiscoveryAttempt.objects.filter(id=result.attempt_id).update(
            result_hash="sha256:" + "f" * 64
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        JiangsuRegistryIdentifierDiscoveryAttempt.objects.filter(id=result.attempt_id).delete()
    table = "public.market_research_jiangsuregistryidentifierdiscoveryattempt"
    roles = (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_broker",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_network",
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass",
            [table],
        )
        assert cursor.fetchone() == (True, True)
        for role in roles:
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [role, table, role, table, role, table, role, table],
            )
            assert cursor.fetchone() == (False, False, False, False)
        tenant_role = "showra_growth_live"
        cursor.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s",
            [tenant_role],
        )
        assert cursor.fetchone() == (False, False)
        cursor.execute(f"GRANT SELECT ON {table} TO {tenant_role}")
        try:
            cursor.execute(f"SET ROLE {tenant_role}")
            cursor.execute("SELECT set_config('showra.organization_id', '', false)")
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, false)",
                ["00000000-0000-4000-8000-000000000001"],
            )
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, false)",
                [str(graph["organization"].id)],
            )
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            assert cursor.fetchone()[0] == 1
        finally:
            cursor.execute("RESET ROLE")
            cursor.execute(f"REVOKE SELECT ON {table} FROM {tenant_role}")


def test_legacy_receipt_null_nonterminal_attempt_cannot_resume_or_commit(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL legacy-cutover guard")
    (
        graph,
        _target,
        profile,
        candidate,
        _identifier,
        attempt,
        _committed,
        _identifier_calls,
        _registry_calls,
    ) = _committed_identifier_registry(tmp_path, "identifier-legacy-cutover")
    table = "public.market_research_jiangsuofficialregistryattempt"
    with connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER market_jiangsu_registry_guard")
        cursor.execute(
            f"ALTER TABLE {table} DISABLE TRIGGER market_jiangsu_registry_identifier_lineage"
        )
        try:
            cursor.execute(
                f"UPDATE {table} SET identifier_lookup_attempt_id = NULL, "
                "status = 'RESERVED', network_started_at = NULL, "
                "completed_at = NULL, result_document = '{}'::jsonb, "
                "result_hash = '', registry_document_hash = '', "
                "provider_receipt_payload_hash = '', "
                "provider_receipt_verified = FALSE, error_code = '' "
                "WHERE id = %s",
                [attempt.id],
            )
        finally:
            cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER market_jiangsu_registry_guard")
            cursor.execute(
                f"ALTER TABLE {table} ENABLE TRIGGER market_jiangsu_registry_identifier_lineage"
            )

    network_calls: list[str] = []

    def forbidden_network(request: httpx.Request) -> httpx.Response:
        network_calls.append(request.url.path)
        raise AssertionError("legacy receipt-null row must never resume network")

    with pytest.raises(
        Exception,
        match="JIANGSU_REGISTRY_LEGACY_NONTERMINAL_RECONCILIATION_REQUIRED",
    ):
        run_jiangsu_official_registry_exact_operation_v1(
            organization_id=graph["organization"].id,
            profile_attempt_id=profile.id,
            candidate_observation_id=candidate.id,
            registration_identifier_hint=USCC,
            environment=_exact_environment(),
            transport=httpx.MockTransport(forbidden_network),
        )
    assert network_calls == []
    with (
        pytest.raises(
            DatabaseError,
            match="Legacy Jiangsu registry attempt cannot continue without receipt",
        ),
        transaction.atomic(),
    ):
        JiangsuOfficialRegistryAttempt.objects.filter(id=attempt.id).update(
            status=SearchAttemptStatus.RUNNING,
            network_started_at=attempt.reserved_at,
        )
