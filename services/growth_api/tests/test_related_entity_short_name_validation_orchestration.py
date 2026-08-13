from __future__ import annotations

import inspect
from uuid import uuid4

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction

import market_research.related_entity_short_name_validation_orchestration as short_name_module
from market_research.models import (
    RelatedEntityObservationAttempt,
    RelatedEntityShortNameValidationAttempt,
    RelatedTargetDiscoveryAttempt,
    SearchRun,
    SearchRunStatus,
)
from market_research.related_entity_observation_exact_operation import (
    begin_related_entity_observation_v1,
    commit_related_entity_observation_v1,
    reserve_profile_validated_related_entity_observation_v2,
)
from market_research.related_entity_short_name_validation_orchestration import (
    RelatedEntityShortNameValidationConflict,
    _preflight_related_entity_short_name_validation_with_dependencies_v1,
    _prepare_short_name_validation,
    _run_related_entity_short_name_validation_with_dependencies_v1,
    _terminalize,
    preflight_related_entity_short_name_validation_v1,
    run_related_entity_short_name_validation_v1,
)
from market_research.related_target_discovery_exact_operation import (
    materialize_profile_validated_related_target_discovery_v2,
)
from market_research.services import _database_now
from tests.test_canonical_source_fetch_v2 import _commit, _execute, _v2_graph
from tests.test_cninfo_canonical_exact_operation import _response
from tests.test_cninfo_canonical_orchestration import _environment
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)


def _short_source(tmp_path, slug: str, text: str = "主要客户 恒立液压，并向其供应粉末冶金零件"):
    graph = _v2_graph(
        slug,
        tmp_path,
        pdf_text=text,
        exact_two_rounds=True,
        controlled_private_page=True,
    )
    evidence = _commit(graph, _execute(graph))
    return graph, evidence


def _target_transport(
    calls: list[str],
    *,
    profile_short_name: str = "恒立液压",
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/data20/companyOverview/getCompanyIntroduction":
            return httpx.Response(
                200,
                headers={"content-type": "application/json;charset=UTF-8"},
                json={
                    "code": 200,
                    "data": {
                        "total": 1,
                        "count": 1,
                        "records": [
                            {
                                "basicInformation": {
                                    "ORGNAME": "江苏恒立液压股份有限公司",
                                    "ASECNAME": profile_short_name,
                                    "ASECCODE": "601100",
                                    "MARKET": "上交所",
                                    "F004V": "江苏省常州市公开注册地址",
                                    "F011V": "www.henglihydraulic.com",
                                    "F032V": "通用设备制造业",
                                }
                            }
                        ],
                    },
                },
            )
        payload = _response(_database_now())
        payload = (
            payload.replace(
                "江苏雷利电机股份有限公司".encode(),
                "恒立液压".encode(),
            )
            .replace(b"300660", b"601100")
            .replace(b"9900000001", b"9900021530")
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=payload,
        )

    return httpx.MockTransport(handler)


def test_short_name_preflight_is_ref_only_zero_write_and_prepare_is_no_fact(
    tmp_path,
) -> None:
    graph, evidence = _short_source(tmp_path, "short-name-preflight")
    before = (
        RelatedEntityShortNameValidationAttempt.objects.count(),
        RelatedEntityObservationAttempt.objects.count(),
        SearchRun.objects.count(),
    )

    preview = _preflight_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment=_environment(),
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("short-name preflight opened network")
        ),
    )

    assert preview.state == "READY"
    assert preview.network_request_count == preview.database_write_count == 0
    assert before == (
        RelatedEntityShortNameValidationAttempt.objects.count(),
        RelatedEntityObservationAttempt.objects.count(),
        SearchRun.objects.count(),
    )

    prepared = _prepare_short_name_validation(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    assert prepared.status == "RUNNING"
    assert prepared.proposed_target_mention == "恒立液压"
    assert prepared.target_search_run.round_number == 2
    assert RelatedEntityObservationAttempt.objects.count() == before[1]


@pytest.mark.parametrize(
    "text",
    [
        "客户需求持续增长",
        "主要客户 恒立液压、三花智控",
        "主要客户 恒立液压。另一页主要客户 恒立液压",
    ],
)
def test_short_name_proposal_rejects_missing_or_ambiguous_slots(tmp_path, text) -> None:
    graph, evidence = _short_source(tmp_path, f"short-name-reject-{abs(hash(text))}", text)

    with pytest.raises(RelatedEntityShortNameValidationConflict):
        _preflight_related_entity_short_name_validation_with_dependencies_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
            environment=_environment(),
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("invalid proposal opened network")
            ),
        )
    assert not RelatedEntityShortNameValidationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_short_name_profile_validation_materializes_one_observation_and_discovery(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-full-graph")
    calls: list[str] = []
    first = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment=_environment(),
        transport=_target_transport(calls),
    )
    repeated = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment={},
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("committed short-name replay opened network")
        ),
    )

    assert first.state == "COMMITTED"
    assert repeated.state == "ALREADY_COMMITTED"
    assert first.provider_call_count == first.network_request_count == 2
    assert repeated.provider_call_count == repeated.network_request_count == 0
    assert calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]
    validation = RelatedEntityShortNameValidationAttempt.objects.get(id=first.validation_attempt_id)
    assert validation.status == "SUCCEEDED"
    assert validation.proposed_target_mention == "恒立液压"
    assert validation.resolved_legal_name == "江苏恒立液压股份有限公司"
    assert validation.target_profile_attempt.result_document["security_short_name"] == ("恒立液压")
    assert (
        RelatedEntityObservationAttempt.objects.filter(
            id=first.observation_attempt_id,
            status="SUCCEEDED",
            target_mention="恒立液压",
            target_name_kind="DISCLOSED_NAME",
        ).count()
        == 1
    )
    assert (
        RelatedTargetDiscoveryAttempt.objects.filter(
            id=first.related_target_discovery_attempt_id,
            status="SUCCEEDED",
            short_name_validation_attempt=validation,
        ).count()
        == 1
    )


def test_short_name_public_boundary_and_command_hide_dependencies_and_raw_errors(
    tmp_path,
    monkeypatch,
) -> None:
    graph, evidence = _short_source(tmp_path, "short-name-public-boundary")
    expected = {"organization_id", "source_evidence_snapshot_id"}
    assert (
        set(inspect.signature(preflight_related_entity_short_name_validation_v1).parameters)
        == expected
    )
    assert (
        set(inspect.signature(run_related_entity_short_name_validation_v1).parameters) == expected
    )

    def fail_without_leaking(**_kwargs):
        raise RuntimeError("https://secret.invalid/path?token=do-not-print")

    monkeypatch.setattr(
        "market_research.management.commands.run_related_entity_short_name_validation."
        "preflight_related_entity_short_name_validation_v1",
        fail_without_leaking,
    )
    with pytest.raises(CommandError) as captured:
        call_command(
            "run_related_entity_short_name_validation",
            organization_id=str(graph["organization"].id),
            source_evidence_snapshot_id=str(evidence.id),
            check_only=True,
        )
    assert str(captured.value) == "RELATED_SHORT_NAME_VALIDATION_FAILED"
    assert "secret.invalid" not in str(captured.value)
    with pytest.raises(TypeError, match="Unknown option"):
        call_command(
            "run_related_entity_short_name_validation",
            organization_id=str(graph["organization"].id),
            source_evidence_snapshot_id=str(evidence.id),
            target_mention="恒立液压",
            check_only=True,
        )


def test_short_name_profile_mismatch_terminal_replay_is_zero_network(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-profile-mismatch")
    calls: list[str] = []
    first = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment=_environment(),
        transport=_target_transport(calls, profile_short_name="错误短名"),
    )
    repeated = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment={},
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("terminal replay opened network")
        ),
    )

    assert first.state == repeated.state == "FAILED_TERMINAL"
    assert first.provider_call_count == first.network_request_count == 2
    assert repeated.provider_call_count == repeated.network_request_count == 0
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
    assert not RelatedTargetDiscoveryAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_short_name_profile_verified_application_retry_uses_zero_network(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-application-retry")
    original = short_name_module._apply_verified_proposal

    def fail_local_application(**_kwargs):
        raise RuntimeError("local application unavailable")

    monkeypatch.setattr(
        short_name_module,
        "_apply_verified_proposal",
        fail_local_application,
    )
    with pytest.raises(
        RelatedEntityShortNameValidationConflict,
        match="RELATED_SHORT_NAME_APPLICATION_RECONCILIATION_REQUIRED",
    ):
        _run_related_entity_short_name_validation_with_dependencies_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
            environment=_environment(),
            transport=_target_transport([]),
        )
    pending = RelatedEntityShortNameValidationAttempt.objects.get(
        organization=graph["organization"]
    )
    assert pending.status == "PROFILE_VERIFIED"
    assert pending.committed_observation_id is None
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()

    with pytest.raises(
        RelatedEntityShortNameValidationConflict,
        match="RELATED_SHORT_NAME_APPLICATION_RECONCILIATION_REQUIRED",
    ):
        _run_related_entity_short_name_validation_with_dependencies_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
            environment={},
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("repeated local failure opened network")
            ),
        )
    pending.refresh_from_db()
    assert pending.status == "PROFILE_VERIFIED"
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
    assert not RelatedTargetDiscoveryAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()

    monkeypatch.setattr(short_name_module, "_apply_verified_proposal", original)
    retried = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment={},
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("application reconciliation opened network")
        ),
    )
    assert retried.state == "COMMITTED_FROM_PROFILE_VERIFIED_REPLAY"
    assert retried.provider_call_count == retried.network_request_count == 0


def test_short_name_response_loss_reconciles_then_replays_without_network(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-response-loss")
    original = short_name_module._apply_verified_proposal

    def apply_then_lose_response(**kwargs):
        original(**kwargs)
        raise RuntimeError("response lost after commit")

    monkeypatch.setattr(
        short_name_module,
        "_apply_verified_proposal",
        apply_then_lose_response,
    )
    reconciled = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment=_environment(),
        transport=_target_transport([]),
    )
    monkeypatch.setattr(short_name_module, "_apply_verified_proposal", original)
    replay = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment={},
        transport=httpx.MockTransport(
            lambda _request: pytest.fail("response-loss replay opened network")
        ),
    )

    assert reconciled.state == "COMMITTED_AFTER_RESPONSE_LOSS"
    assert reconciled.provider_call_count == reconciled.network_request_count == 2
    assert replay.state == "ALREADY_COMMITTED"
    assert replay.provider_call_count == replay.network_request_count == 0


def test_short_name_running_target_cannot_be_falsely_terminalized(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL state-machine guard coverage")
    graph, evidence = _short_source(tmp_path, "short-name-running-terminal")
    attempt = _prepare_short_name_validation(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
    )
    assert attempt.status == "RUNNING"
    assert attempt.target_search_run.status == SearchRunStatus.RUNNING

    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityShortNameValidationAttempt.objects.filter(id=attempt.id).update(
            status="AMBIGUOUS",
            error_code="FAKE_TERMINAL",
            completed_at=_database_now(),
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityShortNameValidationAttempt.objects.filter(id=attempt.id).update(
            target_search_run=None,
            started_at=None,
            status="AMBIGUOUS",
            error_code="ERASED_NETWORK_AUDIT",
            completed_at=_database_now(),
        )

    monkeypatch.setattr(
        short_name_module,
        "complete_search_run",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("settlement failed")),
    )
    with pytest.raises(
        RelatedEntityShortNameValidationConflict,
        match="RELATED_SHORT_NAME_TARGET_RECONCILIATION_REQUIRED",
    ):
        _terminalize(
            organization_id=graph["organization"].id,
            attempt_id=attempt.id,
            status="AMBIGUOUS",
            error_code="TARGET_RECONCILIATION_REQUIRED",
        )
    attempt.refresh_from_db()
    assert attempt.status == "RUNNING"
    assert attempt.target_search_run_id is not None
    assert attempt.started_at is not None


def test_short_name_postgres_guards_deferred_triad_rls_and_worker_acl(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL exact guards and RLS coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-pg-guards")
    result = _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        environment=_environment(),
        transport=_target_transport([]),
    )
    attempt = RelatedEntityShortNameValidationAttempt.objects.get(id=result.validation_attempt_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityShortNameValidationAttempt.objects.filter(id=attempt.id).update(
            target_query_hash="sha256:" + "f" * 64
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityShortNameValidationAttempt.objects.filter(id=attempt.id).update(
            result_hash="sha256:" + "e" * 64
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedEntityShortNameValidationAttempt.objects.filter(id=attempt.id).delete()

    table = f"public.{RelatedEntityShortNameValidationAttempt._meta.db_table}"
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
        cursor.execute(
            "SELECT permissive FROM pg_policies WHERE schemaname = 'public' "
            "AND tablename = %s AND policyname = %s",
            [
                RelatedEntityShortNameValidationAttempt._meta.db_table,
                "growth_related_short_name_validation_control_plane",
            ],
        )
        assert cursor.fetchone() == ("PERMISSIVE",)
        for role in roles:
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [role, table, role, table, role, table, role, table],
            )
            assert cursor.fetchone() == (False, False, False, False)
        cursor.execute(
            "SELECT tgname, tgdeferrable, tginitdeferred FROM pg_trigger "
            "WHERE tgrelid = %s::regclass AND tgname = %s",
            [table, "market_related_short_name_validation_triad"],
        )
        assert cursor.fetchone() == (
            "market_related_short_name_validation_triad",
            True,
            True,
        )

    tenant_role = "showra_growth_live"
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"GRANT SELECT ON TABLE {table} TO {tenant_role}")
        try:
            cursor.execute(f"SET LOCAL ROLE {tenant_role}")
            cursor.execute("SELECT set_config('showra.organization_id', '', true)")
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, true)",
                [str(uuid4())],
            )
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 0
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, true)",
                [str(graph["organization"].id)],
            )
            cursor.execute(f"SELECT count(*) FROM {table}")
            assert cursor.fetchone()[0] == 1
        finally:
            cursor.execute("RESET ROLE")
        transaction.set_rollback(True)


def test_short_name_deferred_triad_rejects_partial_fact_commits(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL deferred triad coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, evidence = _short_source(tmp_path, "short-name-deferred-triad")

    def fail_local_application(**_kwargs):
        raise RuntimeError("hold profile-verified proposal")

    monkeypatch.setattr(
        short_name_module,
        "_apply_verified_proposal",
        fail_local_application,
    )
    with pytest.raises(RelatedEntityShortNameValidationConflict):
        _run_related_entity_short_name_validation_with_dependencies_v1(
            organization_id=graph["organization"].id,
            source_evidence_snapshot_id=evidence.id,
            environment=_environment(),
            transport=_target_transport([]),
        )
    validation = RelatedEntityShortNameValidationAttempt.objects.get(
        organization=graph["organization"]
    )
    assert validation.status == "PROFILE_VERIFIED"

    with pytest.raises(DatabaseError), transaction.atomic():
        reserved = reserve_profile_validated_related_entity_observation_v2(
            organization_id=graph["organization"].id,
            short_name_validation_attempt_id=validation.id,
        )
        begin_related_entity_observation_v1(
            organization_id=graph["organization"].id,
            observation_attempt_id=reserved.id,
        )
        commit_related_entity_observation_v1(
            organization_id=graph["organization"].id,
            observation_attempt_id=reserved.id,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SET CONSTRAINTS "
                "market_related_short_name_validation_triad, "
                "market_related_short_name_observation_triad, "
                "market_related_short_name_discovery_triad IMMEDIATE"
            )
    validation.refresh_from_db()
    assert validation.status == "PROFILE_VERIFIED"
    assert validation.committed_observation_id is None
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()

    with pytest.raises(DatabaseError), transaction.atomic():
        reserved = reserve_profile_validated_related_entity_observation_v2(
            organization_id=graph["organization"].id,
            short_name_validation_attempt_id=validation.id,
        )
        begin_related_entity_observation_v1(
            organization_id=graph["organization"].id,
            observation_attempt_id=reserved.id,
        )
        commit_related_entity_observation_v1(
            organization_id=graph["organization"].id,
            observation_attempt_id=reserved.id,
        )
        materialize_profile_validated_related_target_discovery_v2(
            organization_id=graph["organization"].id,
            short_name_validation_attempt_id=validation.id,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SET CONSTRAINTS "
                "market_related_short_name_validation_triad, "
                "market_related_short_name_observation_triad, "
                "market_related_short_name_discovery_triad IMMEDIATE"
            )
    validation.refresh_from_db()
    assert validation.status == "PROFILE_VERIFIED"
    assert validation.committed_observation_id is None
    assert not RelatedEntityObservationAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
    assert not RelatedTargetDiscoveryAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()
