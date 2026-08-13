from __future__ import annotations

import io
import json
from uuid import uuid4

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

import market_research.cninfo_issuer_profile_exact_operation as profile_exact_operation
from market_research.models import (
    RelatedTargetDiscoveryAttempt,
    SearchAttemptStatus,
    SearchRun,
)
from market_research.related_entity_observation_exact_operation import (
    begin_related_entity_observation_v1,
    commit_related_entity_observation_v1,
    reserve_related_entity_observation_v1,
)
from market_research.related_target_discovery_orchestration import (
    RelatedTargetDiscoveryOrchestrationConflict,
    execute_related_target_discovery_v1,
    preflight_related_target_discovery_v1,
)
from market_research.services import _database_now
from tests.test_cninfo_canonical_exact_operation import _response
from tests.test_cninfo_canonical_orchestration import _environment
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)
from tests.test_related_entity_observation_exact_operation import _committed_source

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)


def _committed_observation(
    tmp_path,
    slug: str,
    *,
    exact_two_rounds: bool = True,
    controlled_private_page: bool = False,
):
    graph, evidence, _name, target_start, target_end, span = _committed_source(
        tmp_path,
        slug,
        exact_two_rounds=exact_two_rounds,
        controlled_private_page=controlled_private_page,
    )
    reserved = reserve_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        source_evidence_snapshot_id=evidence.id,
        span_ref=span["span_ref"],
        target_mention_start_char_offset=target_start,
        target_mention_end_char_offset=target_end,
        relation_context_start_char_offset=span["start_char_offset"],
        relation_context_end_char_offset=span["end_char_offset"],
    )
    begin_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    committed = commit_related_entity_observation_v1(
        organization_id=graph["organization"].id,
        observation_attempt_id=reserved.id,
    )
    return graph, committed


def _target_transport(calls: list[str]) -> httpx.MockTransport:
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
                                    "ORGNAME": "示例液压股份有限公司",
                                    "ASECNAME": "示例液压",
                                    "ASECCODE": "601100",
                                    "MARKET": "上交所",
                                    "F004V": "江苏省常州市公开注册地址",
                                    "F011V": "www.example-hydraulic.test",
                                    "F032V": "通用设备制造业",
                                    "F006V": "不得进入持久化投影的联系人",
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
                "示例液压".encode(),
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


def test_related_target_preflight_is_zero_write_and_zero_network(tmp_path) -> None:
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-preflight",
    )
    before_attempts = RelatedTargetDiscoveryAttempt.objects.count()
    before_runs = SearchRun.objects.count()

    result = preflight_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=httpx.MockTransport(
            lambda _request: (_ for _ in ()).throw(
                AssertionError("preflight must not open network")
            )
        ),
    )

    assert result.state == "READY"
    assert result.target_round_number == 2
    assert result.target_query_contract_version == ("live-related-target-search-query-v1")
    assert result.network_request_count == result.database_write_count == 0
    assert RelatedTargetDiscoveryAttempt.objects.count() == before_attempts
    assert SearchRun.objects.count() == before_runs


def test_related_target_execute_commits_exact_two_rounds_and_replays(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-success",
    )
    calls: list[str] = []
    transport = _target_transport(calls)

    first = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=transport,
    )
    repeated = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=transport,
    )

    assert first.state == "COMMITTED"
    assert repeated.state == "ALREADY_COMMITTED"
    assert first.provider_call_count == repeated.provider_call_count == 2
    assert calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]
    assert first.committed is not None
    assert first.committed.receipt_lineage_kind == "RELATED_TARGET_DISCOVERY"
    assert first.committed.legal_name == "示例液压股份有限公司"
    assert first.committed.geographic_region == "CN-JS"
    assert first.committed.official_domain_hint == "www.example-hydraulic.test"
    attempt = RelatedTargetDiscoveryAttempt.objects.get(
        id=first.related_target_discovery_attempt_id
    )
    attempt.full_clean()
    assert attempt.source_search_run.round_number == 1
    assert attempt.target_search_run.round_number == 2
    assert attempt.study.planned_round_count == 2


def test_related_target_profile_response_loss_terminalizes_and_preserves_total(
    tmp_path,
    monkeypatch,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("production broker and PostgreSQL exact-operation coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-profile-loss",
    )
    calls: list[str] = []

    def lose_profile_commit(**_kwargs):
        raise RuntimeError("simulated issuer-profile response loss")

    monkeypatch.setattr(
        profile_exact_operation,
        "commit_cninfo_issuer_profile_result_v1",
        lose_profile_commit,
    )
    with pytest.raises(
        RelatedTargetDiscoveryOrchestrationConflict,
        match="target Search/profile execution failed closed",
    ):
        execute_related_target_discovery_v1(
            organization_id=graph["organization"].id,
            related_entity_observation_id=observation.observation_attempt_id,
            environment=_environment(),
            transport=_target_transport(calls),
        )

    replay = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport(calls),
    )
    assert replay.state == SearchAttemptStatus.AMBIGUOUS
    assert replay.provider_call_count == 2
    assert calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]


def test_related_target_rejects_non_v2_three_round_study(tmp_path) -> None:
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-reject-round-three",
        exact_two_rounds=False,
    )
    with pytest.raises(
        RelatedTargetDiscoveryOrchestrationConflict,
        match="RELATED_TARGET_SOURCE_ROUND_NOT_ITERABLE",
    ):
        preflight_related_target_discovery_v1(
            organization_id=graph["organization"].id,
            related_entity_observation_id=observation.observation_attempt_id,
            environment=_environment(),
            transport=httpx.MockTransport(
                lambda _request: (_ for _ in ()).throw(
                    AssertionError("invalid authority must fail before network")
                )
            ),
        )
    assert not RelatedTargetDiscoveryAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_related_target_check_only_command_is_zero_write(tmp_path, monkeypatch) -> None:
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-command-check",
    )
    for name, value in _environment().items():
        monkeypatch.setenv(name, value)
    output = io.StringIO()

    call_command(
        "run_related_target_discovery",
        "--organization-id",
        str(graph["organization"].id),
        "--related-entity-observation-id",
        str(observation.observation_attempt_id),
        "--check-only",
        stdout=output,
    )

    document = json.loads(output.getvalue())
    assert document["state"] == "READY"
    assert document["network_request_count"] == 0
    assert document["database_write_count"] == 0
    assert not RelatedTargetDiscoveryAttempt.objects.filter(
        organization=graph["organization"]
    ).exists()


def test_related_target_postgres_guards_immutable_receipt_delete_and_worker_acl(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger and ACL coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-pg-guard",
    )
    outcome = execute_related_target_discovery_v1(
        organization_id=graph["organization"].id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport([]),
    )
    attempt = RelatedTargetDiscoveryAttempt.objects.get(
        id=outcome.related_target_discovery_attempt_id
    )

    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedTargetDiscoveryAttempt.objects.filter(id=attempt.id).update(
            result_hash="sha256:" + "0" * 64
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        RelatedTargetDiscoveryAttempt.objects.filter(id=attempt.id).delete()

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
            [RelatedTargetDiscoveryAttempt._meta.db_table],
        )
        assert cursor.fetchone() == (True, True)
        for role in roles:
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [
                    role,
                    RelatedTargetDiscoveryAttempt._meta.db_table,
                    role,
                    RelatedTargetDiscoveryAttempt._meta.db_table,
                    role,
                    RelatedTargetDiscoveryAttempt._meta.db_table,
                    role,
                    RelatedTargetDiscoveryAttempt._meta.db_table,
                ],
            )
            assert cursor.fetchone() == (False, False, False, False)

    table = RelatedTargetDiscoveryAttempt._meta.db_table
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f'GRANT SELECT, UPDATE ON TABLE public.{table} TO "showra_growth_live"')
        try:
            cursor.execute('SET LOCAL ROLE "showra_growth_live"')
            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, true)",
                [str(graph["organization"].id)],
            )
            cursor.execute(
                f"SELECT count(*) FROM public.{table} WHERE id = %s",
                [str(attempt.id)],
            )
            assert cursor.fetchone() == (1,)

            cursor.execute(
                "SELECT set_config('showra.organization_id', %s, true)",
                [str(uuid4())],
            )
            cursor.execute(
                f"SELECT count(*) FROM public.{table} WHERE id = %s",
                [str(attempt.id)],
            )
            assert cursor.fetchone() == (0,)
            cursor.execute(
                f"UPDATE public.{table} SET error_code = error_code WHERE id = %s",
                [str(attempt.id)],
            )
            assert cursor.rowcount == 0

            cursor.execute("SELECT set_config('showra.organization_id', '', true)")
            cursor.execute(
                f"SELECT count(*) FROM public.{table} WHERE id = %s",
                [str(attempt.id)],
            )
            assert cursor.fetchone() == (0,)
        finally:
            cursor.execute("RESET ROLE")
        transaction.set_rollback(True)
