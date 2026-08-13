from __future__ import annotations

import base64
import io
import json
from datetime import timedelta

import httpx
import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.utils import timezone

import market_research.cninfo_issuer_profile_exact_operation as profile_exact_operation
from market_research.cninfo_canonical_orchestration import (
    execute_cninfo_canonical_search_exact_operation_v1,
    preflight_cninfo_canonical_search_exact_operation_v1,
)
from market_research.cninfo_canonical_preparation import (
    prepare_cninfo_canonical_search_study_v1,
)
from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchExecutionGrant,
    SearchPageReceipt,
    SearchRun,
    SearchRunStatus,
)
from market_research.services import _database_now
from team_runtime.models import RuntimeObservedState, TeamRuntimeBinding
from tests.test_cninfo_canonical_exact_operation import _response
from tests.test_cninfo_canonical_search_provider import (
    LOCATOR_KEY,
    LOOKUP_KEY,
    SEARCH_RECEIPT_KEY,
)
from tests.test_cninfo_canonical_search_provider import _provider as _preparation_provider
from tests.test_live_hypothesis_services import _graph, _select
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)

LOCATOR_ENCRYPTION_KEY = bytes(range(32))


def _environment() -> dict[str, str]:
    return {
        "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY": LOOKUP_KEY.decode(),
        "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY": LOCATOR_KEY.decode(),
        "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY": SEARCH_RECEIPT_KEY.decode(),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64": base64.b64encode(
            LOCATOR_ENCRYPTION_KEY
        ).decode(),
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_ID": "cninfo-locator-aes-key",
        "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_VERSION": "v1",
        "GROWTH_LIVE_SOURCE_LOCATOR_ROTATION_EPOCH": "1",
    }


def _prepared_study(slug: str, *, regions: tuple[str, ...] = ("CN",)):
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph = _graph(slug=slug)
    now = timezone.now()
    TeamRuntimeBinding.objects.filter(id=graph["binding"].id).update(
        observed_state=RuntimeObservedState.RUNNING,
        started_at=now,
    )
    graph["binding"].refresh_from_db()
    selected = _select(graph, key=f"select-{slug}:v1").hypothesis
    handoffs = []
    lookup, provider = _preparation_provider(
        issuer_name="江苏雷利电机股份有限公司",
        handoffs=handoffs,
        regions=regions,
    )
    refs = prepare_cninfo_canonical_search_study_v1(
        organization_id=graph["organization"].id,
        provider=provider,
        binding_version=f"{slug}-binding-v1",
        binding_admitted_at=now - timedelta(minutes=5),
        binding_expires_at=now + timedelta(days=2),
        admission_key=f"{slug}-admission-v1",
        admission_issuer_id="showra-live-research-policy-v1",
        admission_expires_at=now + timedelta(days=1),
        study_key=f"{slug}-study-v1",
        study_admitted_at=now,
        study_expires_at=now + timedelta(hours=1),
        scheduled_for=now,
        initial_query_strategy_hash="sha256:" + "7" * 64,
        product_snapshot_id=graph["product"].id,
        product_snapshot_hash=graph["product"].content_hash,
        product_promotion_assessment_id=graph["assessment"].id,
        product_promotion_assessment_hash=graph["assessment"].content_hash,
        product_market_hypothesis_id=selected.id,
        product_market_hypothesis_hash=selected.content_hash,
        mandate_id=graph["mandate"].id,
        mandate_version=graph["mandate"].version,
        runtime_binding_id=graph["binding"].id,
        runtime_activation_epoch=graph["binding"].activation_epoch,
        runtime_generation=graph["binding"].generation,
    )
    lookup.close()
    return graph, refs


def test_preflight_is_read_only_and_does_not_open_network() -> None:
    graph, refs = _prepared_study("cninfo-canonical-preflight")

    def forbidden_network(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("preflight must not open the Provider transport")

    result = preflight_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(forbidden_network),
    )

    assert result.state == "READY"
    assert result.study_id == refs.study_id
    assert result.locator_key_id == "cninfo-locator-aes-key"
    assert result.locator_key_version == "v1"
    assert result.locator_rotation_epoch == 1
    assert result.network_request_count == result.database_write_count == 0
    assert not SearchRun.objects.exists()
    assert not SearchAttempt.objects.exists()


def test_preflight_reloads_the_frozen_cn_js_provider_regions() -> None:
    graph, refs = _prepared_study(
        "cninfo-canonical-preflight-cn-js",
        regions=("CN-JS",),
    )

    def forbidden_network(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("preflight must not open the Provider transport")

    result = preflight_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(forbidden_network),
    )

    assert result.state == "READY"
    assert result.network_request_count == result.database_write_count == 0
    assert not SearchRun.objects.exists()
    assert not SearchAttempt.objects.exists()


def test_check_only_command_validates_without_secret_output_or_writes(monkeypatch) -> None:
    _graph_data, refs = _prepared_study("cninfo-canonical-check-command")
    environment = _environment()
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    output = io.StringIO()

    call_command(
        "run_cninfo_canonical_exact_search",
        "--study-id",
        str(refs.study_id),
        "--check-only",
        stdout=output,
    )

    rendered = output.getvalue()
    assert '"state": "READY"' in rendered
    assert environment["GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"] not in rendered
    assert environment["GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY"] not in rendered
    assert not SearchRun.objects.exists()
    assert not SearchAttempt.objects.exists()


def test_orchestration_preclaims_before_mock_http_and_commits_atomically() -> None:
    graph, refs = _prepared_study(
        "cninfo-canonical-orchestration",
        regions=("CN-JS",),
    )
    provider_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempt = SearchAttempt.objects.get(search_run__study_id=refs.study_id)
        grant = SearchExecutionGrant.objects.get(search_attempt=attempt)
        assert attempt.status == SearchAttemptStatus.RUNNING
        assert attempt.network_started_at is not None
        assert grant.status == "CONSUMED"
        assert request.method == "GET"
        assert request.url.host == "www.cninfo.com.cn"
        provider_calls.append(str(request.url))
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=_response(_database_now()),
        )

    first = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )
    repeated = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )

    assert first.state == "COMMITTED"
    assert repeated.state == "ALREADY_COMMITTED"
    assert first.provider_call_count == 1
    assert repeated.provider_call_count == 0
    assert len(provider_calls) == 1
    assert len(first.candidate_observation_ids) == 1
    assert len(first.source_locator_refs) == 1
    attempt = SearchAttempt.objects.get(id=first.search_attempt_id)
    assert attempt.operation_key is not None
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert attempt.search_run.status == SearchRunStatus.RUNNING
    assert SearchPageReceipt.objects.filter(id=first.search_page_receipt_id).count() == 1
    assert SearchCandidateObservation.objects.count() == 1
    assert first.customer_side_effect_count == first.external_write_count == 0


def test_terminal_zero_candidate_page_completes_run_and_replays_without_network() -> None:
    graph, refs = _prepared_study("cninfo-canonical-empty-terminal-page")
    provider_calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal provider_calls
        provider_calls += 1
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            json={"totalRecordNum": 0, "announcements": []},
        )

    first = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )
    replay = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )

    assert first.state == "COMMITTED"
    assert replay.state == "ALREADY_COMMITTED"
    assert first.candidate_observation_ids == replay.candidate_observation_ids == ()
    assert first.source_locator_refs == replay.source_locator_refs == ()
    assert provider_calls == 1
    assert SearchRun.objects.get(id=first.search_run_id).status == (SearchRunStatus.COMPLETED)


def test_terminal_profile_rejection_counts_durable_http_start_and_completes_run() -> None:
    graph, refs = _prepared_study("cninfo-canonical-profile-terminal")
    provider_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        provider_calls.append(request.url.path)
        if request.url.path == "/data20/companyOverview/getCompanyIntroduction":
            return httpx.Response(
                200,
                headers={"content-type": "application/json;charset=UTF-8"},
                json={"code": 200, "data": {"total": 0, "records": []}},
            )
        discovery = _response(_database_now())
        discovery = (
            discovery.replace(
                "江苏雷利电机股份有限公司".encode(),
                "恒立液压".encode(),
            )
            .replace(b"300660", b"601100")
            .replace(b"9900000001", b"9900021530")
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=discovery,
        )

    result = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )

    assert result.state == "COMMITTED"
    assert result.provider_call_count == 2
    assert result.candidate_observation_ids == ()
    assert provider_calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]
    profile = CninfoIssuerProfileAttempt.objects.get()
    assert profile.status == SearchAttemptStatus.FAILED_TERMINAL
    assert profile.error_code == "CNINFO_ISSUER_PROFILE_TOTAL_CARDINALITY_INVALID"
    assert SearchRun.objects.get(id=result.search_run_id).status == (SearchRunStatus.COMPLETED)


def test_short_issuer_name_uses_preclaimed_profile_before_candidate_commit() -> None:
    graph, refs = _prepared_study("cninfo-profile-orchestration")
    provider_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        parent = SearchAttempt.objects.get(search_run__study_id=refs.study_id)
        assert parent.status == SearchAttemptStatus.RUNNING
        provider_calls.append(request.url.path)
        if request.url.path == "/data20/companyOverview/getCompanyIntroduction":
            profile_attempt = CninfoIssuerProfileAttempt.objects.get(parent_search_attempt=parent)
            assert profile_attempt.status == SearchAttemptStatus.RUNNING
            assert profile_attempt.network_started_at is not None
            assert profile_attempt.request_hash.startswith("sha256:")
            assert "Cookie" not in request.headers
            return httpx.Response(
                200,
                headers={
                    "content-type": "application/json;charset=UTF-8",
                    "set-cookie": "JSESSIONID=discard-me; Path=/; HttpOnly",
                },
                json={
                    "code": 200,
                    "data": {
                        "total": 1,
                        "count": 1,
                        "records": [
                            {
                                "basicInformation": {
                                    "ORGNAME": "江苏恒立液压股份有限公司",
                                    "ASECNAME": "恒立液压",
                                    "ASECCODE": "601100",
                                    "MARKET": "上交所",
                                    "F004V": "江苏省常州市武进区公开注册地址",
                                    "F011V": "www.henglihydraulic.com",
                                    "F032V": "通用设备制造业",
                                    "F006V": "不得持久化的联系人",
                                }
                            }
                        ],
                    },
                },
            )
        assert not CninfoIssuerProfileAttempt.objects.exists()
        discovery = _response(_database_now())
        discovery = discovery.replace(
            "江苏雷利电机股份有限公司".encode(),
            "恒立液压".encode(),
        )
        discovery = discovery.replace(b"300660", b"601100")
        discovery = discovery.replace(b"9900000001", b"9900021530")
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=discovery,
        )

    first = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )
    repeated = execute_cninfo_canonical_search_exact_operation_v1(
        organization_id=graph["organization"].id,
        study_id=refs.study_id,
        environment=_environment(),
        transport=httpx.MockTransport(handler),
    )

    assert first.state == "COMMITTED"
    assert first.provider_call_count == 2
    assert repeated.state == "ALREADY_COMMITTED"
    assert repeated.provider_call_count == 0
    assert provider_calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]
    profile_attempt = CninfoIssuerProfileAttempt.objects.get()
    assert profile_attempt.status == SearchAttemptStatus.SUCCEEDED
    assert profile_attempt.provider_receipt_verified is True
    result_json = json.dumps(profile_attempt.result_document, ensure_ascii=False)
    assert "不得持久化的联系人" not in result_json
    assert "F004V" not in result_json
    assert "response_payload_hash" not in result_json
    request_json = json.dumps(profile_attempt.request_document, ensure_ascii=False)
    assert "finalpage" not in request_json
    assert ".PDF" not in request_json
    candidate = SearchCandidateObservation.objects.get()
    assert profile_attempt.canonical_candidate_ref == candidate.provider_candidate_ref
    assert (
        profile_attempt.result_document["canonical_candidate_ref"]
        == candidate.provider_candidate_ref
    )
    assert candidate.legal_name_hint == "江苏恒立液压股份有限公司"
    assert candidate.jurisdiction_hint == "CN-JS"
    assert candidate.registration_identifier_hint == ""
    assert candidate.official_domain_hint == ""
    committed_profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=graph["organization"].id,
        profile_attempt_id=profile_attempt.id,
        candidate_observation_id=candidate.id,
    )
    assert committed_profile.profile_result_hash == profile_attempt.result_hash
    assert committed_profile.parent_search_attempt_id == first.search_attempt_id
    assert committed_profile.candidate_observation_hash == candidate.observation_hash
    assert committed_profile.resolved_identity_id is None
    assert committed_profile.result.legal_name == candidate.legal_name_hint
    with pytest.raises(DatabaseError), transaction.atomic():
        CninfoIssuerProfileAttempt.objects.filter(id=profile_attempt.id).update(
            result_document={
                **profile_attempt.result_document,
                "F006V": "tampered-contact-field",
            }
        )


def test_orchestration_missing_durable_key_fails_before_run_or_attempt() -> None:
    graph, refs = _prepared_study("cninfo-canonical-orchestration-fail-closed")
    environment = _environment()
    del environment["GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"]

    with pytest.raises(Exception) as caught:
        execute_cninfo_canonical_search_exact_operation_v1(
            organization_id=graph["organization"].id,
            study_id=refs.study_id,
            environment=environment,
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    headers={"content-type": "application/json"},
                    content=json.dumps({"announcements": []}).encode(),
                )
            ),
        )

    assert getattr(caught.value, "code", "") == ("LIVE_SOURCE_LOCATOR_KEY_CONFIGURATION_MISSING")
    assert not SearchAttempt.objects.exists()
    assert not SearchPageReceipt.objects.exists()


def test_profile_response_loss_marks_ambiguous_and_never_reissues_network(
    monkeypatch,
) -> None:
    graph, refs = _prepared_study("cninfo-profile-response-loss")
    provider_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        provider_calls.append(request.url.path)
        if request.url.path == "/data20/companyOverview/getCompanyIntroduction":
            assert CninfoIssuerProfileAttempt.objects.get().status == (SearchAttemptStatus.RUNNING)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "code": 200,
                    "data": {
                        "total": 1,
                        "count": 1,
                        "records": [
                            {
                                "basicInformation": {
                                    "ORGNAME": "江苏恒立液压股份有限公司",
                                    "ASECNAME": "恒立液压",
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
        discovery = _response(_database_now())
        discovery = (
            discovery.replace(
                "江苏雷利电机股份有限公司".encode(),
                "恒立液压".encode(),
            )
            .replace(b"300660", b"601100")
            .replace(b"9900000001", b"9900021530")
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=discovery,
        )

    def lose_response(**_kwargs):
        raise RuntimeError("simulated commit response loss")

    monkeypatch.setattr(
        profile_exact_operation,
        "commit_cninfo_issuer_profile_result_v1",
        lose_response,
    )
    with pytest.raises(RuntimeError, match="simulated commit response loss"):
        execute_cninfo_canonical_search_exact_operation_v1(
            organization_id=graph["organization"].id,
            study_id=refs.study_id,
            environment=_environment(),
            transport=httpx.MockTransport(handler),
        )

    assert provider_calls == [
        "/new/fulltextSearch/full",
        "/data20/companyOverview/getCompanyIntroduction",
    ]
    assert CninfoIssuerProfileAttempt.objects.get().status == (SearchAttemptStatus.AMBIGUOUS)
    assert SearchAttempt.objects.get().status == SearchAttemptStatus.AMBIGUOUS
    assert not SearchPageReceipt.objects.exists()
    assert not SearchCandidateObservation.objects.exists()

    with pytest.raises(Exception) as repeated:
        execute_cninfo_canonical_search_exact_operation_v1(
            organization_id=graph["organization"].id,
            study_id=refs.study_id,
            environment=_environment(),
            transport=httpx.MockTransport(handler),
        )
    assert getattr(repeated.value, "args", ()) == (
        "CNINFO_CANONICAL_RESPONSE_RECONCILIATION_REQUIRED",
    )
    assert len(provider_calls) == 2
