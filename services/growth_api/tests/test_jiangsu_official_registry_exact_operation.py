from __future__ import annotations

import io
import json

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

import market_research.jiangsu_official_registry_exact_operation as registry_exact
from market_research.cninfo_canonical_orchestration import (
    execute_cninfo_canonical_search_exact_operation_v1,
)
from market_research.jiangsu_official_registry_orchestration import (
    preflight_jiangsu_official_registry_exact_operation_v1,
    run_jiangsu_official_registry_from_identifier_receipt_v1,
)
from market_research.jiangsu_registry_identifier_orchestration import (
    run_jiangsu_registry_identifier_discovery_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    JiangsuOfficialRegistryAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
)
from market_research.services import _database_now
from tests.test_cninfo_canonical_exact_operation import _response
from tests.test_cninfo_canonical_orchestration import (
    _environment as _cninfo_environment,
)
from tests.test_cninfo_canonical_orchestration import _prepared_study
from tests.test_jiangsu_registry_identifier_exact_operation import (
    LEGAL_NAME as TARGET_LEGAL_NAME,
)
from tests.test_jiangsu_registry_identifier_exact_operation import (
    USCC as TARGET_USCC,
)
from tests.test_jiangsu_registry_identifier_exact_operation import (
    _committed_identifier_registry,
    _committed_target,
    _exact_environment,
    _registry_transport,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)

LEGAL_NAME = "江苏恒立液压股份有限公司"
USCC = "91320400773797680R"
REGISTRY_KEY = "jiangsu-public-registry-receipt-key-v1"


def _environment() -> dict[str, str]:
    return {
        **_cninfo_environment(),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": REGISTRY_KEY,
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": ("jiangsu-registry-receipt-key"),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION": "v1",
    }


def _profile_fixture(slug: str):
    graph, refs = _prepared_study(slug)

    def handler(request: httpx.Request) -> httpx.Response:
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
                                    "ORGNAME": LEGAL_NAME,
                                    "ASECNAME": "恒立液压",
                                    "ASECCODE": "601100",
                                    "MARKET": "上交所",
                                    "F004V": "江苏省常州市武进区公开注册地址",
                                    "F011V": "www.henglihydraulic.com",
                                    "F032V": "通用设备制造业",
                                }
                            }
                        ],
                    },
                },
            )
        discovery = (
            _response(_database_now())
            .replace("江苏雷利电机股份有限公司".encode(), "恒立液压".encode())
            .replace(b"300660", b"601100")
            .replace(b"9900000001", b"9900021530")
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=discovery,
        )

    execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )
    return (
        graph,
        CninfoIssuerProfileAttempt.objects.get(),
        SearchCandidateObservation.objects.get(),
    )


def test_preflight_validates_durable_key_and_lineage_without_writes_or_network() -> None:
    graph, profile, candidate = _profile_fixture("jiangsu-registry-preflight")

    def forbidden_network(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("registry preflight must not open network")

    outcome = preflight_jiangsu_official_registry_exact_operation_v1(
        organization_id=graph["organization"].id,
        profile_attempt_id=profile.id,
        candidate_observation_id=candidate.id,
        registration_identifier_hint=USCC,
        environment=_environment(),
        transport=httpx.MockTransport(forbidden_network),
    )

    assert outcome.state == "READY"
    assert outcome.profile_result_hash == profile.result_hash
    assert outcome.candidate_observation_hash == candidate.observation_hash
    assert outcome.jurisdiction == "CN-JS"
    assert outcome.network_request_count == outcome.database_write_count == 0
    assert not JiangsuOfficialRegistryAttempt.objects.exists()


def test_exact_operation_preclaims_two_gets_commits_and_replays_zero_io(
    tmp_path,
) -> None:
    (
        graph,
        _target,
        profile,
        candidate,
        identifier,
        attempt,
        committed,
        _identifier_calls,
        registry_calls,
    ) = _committed_identifier_registry(tmp_path, "jiangsu-registry-commit")
    repeated = run_jiangsu_official_registry_from_identifier_receipt_v1(
        organization_id=graph["organization"].id,
        identifier_lookup_attempt_id=identifier.attempt_id,
        environment=_exact_environment(),
        transport=_registry_transport(name_only=False),
    )

    assert repeated.state == "ALREADY_COMMITTED"
    assert repeated.provider_call_count == repeated.upstream_request_count == 0
    assert len(registry_calls) == 2
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert attempt.provider_receipt_verified is True
    assert committed.candidate_observation_id == candidate.id
    assert committed.profile_attempt_id == profile.id
    assert committed.result.legal_name == TARGET_LEGAL_NAME
    assert committed.result.registration_identifier == TARGET_USCC
    assert committed.result.operating_status == "ACTIVE"
    assert committed.result.official_domain is None
    assert committed.result.semantic_grants == ()
    persisted = json.dumps(
        {
            "authority": attempt.authority_document,
            "request": attempt.request_document,
            "result": attempt.result_document,
        },
        ensure_ascii=False,
    )
    for forbidden in ("JSESSIONID", "process-only", "<table", "webPageList.do"):
        assert forbidden not in persisted


def test_check_only_command_never_echoes_key_or_writes(tmp_path, monkeypatch) -> None:
    graph, target = _committed_target(tmp_path, "jiangsu-registry-command")
    environment = _exact_environment()
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=_registry_transport(name_only=True),
    )
    output = io.StringIO()

    call_command(
        "run_jiangsu_official_registry_exact_operation",
        "--identifier-lookup-attempt-id",
        str(identifier.attempt_id),
        "--check-only",
        stdout=output,
    )

    rendered = output.getvalue()
    assert '"state": "READY"' in rendered
    assert REGISTRY_KEY not in rendered
    assert not JiangsuOfficialRegistryAttempt.objects.exists()


def test_missing_or_reused_key_fails_before_preclaim_and_network(tmp_path) -> None:
    graph, target = _committed_target(tmp_path, "jiangsu-registry-key-fail")
    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=_exact_environment(),
        transport=_registry_transport(name_only=True),
    )
    calls: list[httpx.Request] = []
    missing = _exact_environment()
    del missing["GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY"]

    with pytest.raises(Exception) as missing_error:
        run_jiangsu_official_registry_from_identifier_receipt_v1(
            organization_id=graph["organization"].id,
            identifier_lookup_attempt_id=identifier.attempt_id,
            environment=missing,
            transport=httpx.MockTransport(lambda request: calls.append(request)),
        )
    assert getattr(missing_error.value, "code", "") == ("JIANGSU_REGISTRY_RECEIPT_KEY_MISSING")
    reused = _exact_environment()
    reused["GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY"] = reused[
        "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY"
    ]
    with pytest.raises(Exception) as reused_error:
        run_jiangsu_official_registry_from_identifier_receipt_v1(
            organization_id=graph["organization"].id,
            identifier_lookup_attempt_id=identifier.attempt_id,
            environment=reused,
            transport=httpx.MockTransport(lambda request: calls.append(request)),
        )
    assert getattr(reused_error.value, "code", "") == (
        "JIANGSU_REGISTRY_RECEIPT_KEY_REUSE_FORBIDDEN"
    )
    assert calls == []
    assert not JiangsuOfficialRegistryAttempt.objects.exists()


def test_response_loss_is_ambiguous_and_never_reissues_registry_requests(
    tmp_path,
    monkeypatch,
) -> None:
    graph, target = _committed_target(tmp_path, "jiangsu-registry-response-loss")
    environment = _exact_environment()
    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=graph["organization"].id,
        related_target_discovery_attempt_id=(target.related_target_discovery_attempt_id),
        target_candidate_observation_id=target.target_candidate_observation_id,
        environment=environment,
        transport=_registry_transport(name_only=True),
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return _registry_transport(name_only=False).handle_request(request)

    monkeypatch.setattr(
        registry_exact,
        "commit_jiangsu_official_registry_result_v1",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("commit response lost")),
    )

    with pytest.raises(RuntimeError, match="commit response lost"):
        run_jiangsu_official_registry_from_identifier_receipt_v1(
            organization_id=graph["organization"].id,
            identifier_lookup_attempt_id=identifier.attempt_id,
            environment=environment,
            transport=httpx.MockTransport(handler),
        )
    assert len(calls) == 2
    assert JiangsuOfficialRegistryAttempt.objects.get().status == (SearchAttemptStatus.AMBIGUOUS)
    with pytest.raises(Exception) as repeated:
        run_jiangsu_official_registry_from_identifier_receipt_v1(
            organization_id=graph["organization"].id,
            identifier_lookup_attempt_id=identifier.attempt_id,
            environment=environment,
            transport=httpx.MockTransport(handler),
        )
    assert getattr(repeated.value, "args", ()) == ("JIANGSU_REGISTRY_RECONCILIATION_REQUIRED",)
    assert len(calls) == 2


def test_postgresql_rejects_result_tampering_and_delete(tmp_path) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger coverage")
    (
        _graph,
        _target,
        _profile,
        _candidate,
        _identifier,
        attempt,
        _committed,
        _identifier_calls,
        _registry_calls,
    ) = _committed_identifier_registry(tmp_path, "jiangsu-registry-pg-guard")

    with pytest.raises(DatabaseError), transaction.atomic():
        JiangsuOfficialRegistryAttempt.objects.filter(id=attempt.id).update(
            result_document={
                **attempt.result_document,
                "official_domain": "henglihydraulic.com",
            }
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        JiangsuOfficialRegistryAttempt.objects.filter(id=attempt.id).delete()
