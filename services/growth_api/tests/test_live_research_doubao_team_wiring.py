"""Doubao whole-web 分支接入 Search stage 的 port 级集成测试（MockTransport）。

证明 Agent QueryPlan（WHOLE_WEB_BUYER_DISCOVERY variant）→ exact-search preparation →
Doubao 检索 → receipt 校验 → _commit_doubao_search_stage → LiveResearchSearchStageReceiptV2
（candidate_observation_refs = doubaoaccount:<hash>）整条链在九岗位 TeamRun 端口内闭环。
候选永久 UNVERIFIED、零外发、不写 canonical market-research 表。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from growth_runtime.live_research_doubao_search import DoubaoWholeWebSearchExecutorV1
from growth_runtime.live_research_hypothesis_application import (
    apply_live_research_exact_preparation_to_hypothesis_v1,
)
from market_research.doubao_production_pilot import build_doubao_binding_from_provider
from market_research.models import LiveShadowStudy, SearchCandidateObservation, SearchRun
from market_research.services import issue_search_provider_admission
from portfolio.models import ProductMarketHypothesisStatus
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID
from team_runtime.models import TeamRun
from team_runtime.pilot_checkpoint import resolve_pilot_checkpoint_portfolio
from team_runtime.pilot_checkpoint_materialization import (
    _close_completed_research_selection,
    materialize_agent_canonical_discovery,
)
from teams.models import GrowthMandate, MandateStatus
from tests.test_live_research_exact_search_django_persistence import (
    _ready_exact_search_graph,
    _search_request,
)

pytestmark = pytest.mark.django_db(transaction=True)

TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-wholeweb-source-32!"
RECEIPT_HMAC_KEY = b"separate-doubao-wholeweb-receipt-32!"


def test_account_discovery_v2_search_run_scope_migration_is_exact_and_bounded() -> None:
    migration = import_module(
        "market_research.migrations.0053_account_discovery_v2_search_run_scope"
    )
    sql = migration.FORWARD_SQL

    assert "live-account-discovery-query-v2" in sql
    assert "growth_jsonb_object_length(NEW.query_document) <> 29" in sql
    assert "NEW.query_document -> 'regions'" in sql
    assert "NEW.query_document -> 'geographic_regions'" in sql
    assert "NEW.query_document ->> 'operation_kind'" in sql
    assert "'ACCOUNT_DISCOVERY'" in sql
    assert "NEW.query_document ->> 'cursor_strategy'" in sql
    assert "'FIRST_PAGE_ONLY'" in sql
    assert "Account-discovery V2 SearchRun query semantics are invalid" in sql


def test_account_discovery_v2_attempt_lineage_migration_preserves_exact_envelope() -> None:
    migration = import_module(
        "market_research.migrations.0054_account_discovery_v2_attempt_lineage"
    )
    sql = migration.FORWARD_SQL

    assert "live-account-discovery-query-v2" in sql
    assert "live-account-discovery-execution-v2" in sql
    assert "live-account-discovery-execution-v1" in sql
    assert "live-search-execution-v1" in sql
    assert "provider_capabilities_hash" in sql
    assert "^sha256:[a-f0-9]{64}$" in sql
    assert "SourceFetchAttempt reservation canonical lineage mismatch" in sql


def test_account_discovery_v2_operation_fence_keeps_contracts_separate() -> None:
    migration = import_module(
        "market_research.migrations.0055_account_discovery_v2_operation_contract"
    )
    sql = migration.FORWARD_SQL

    assert "live-account-discovery-execution-v1" in sql
    assert "live-account-discovery-execution-v2" in sql
    assert "live-search-execution-v1" in sql
    assert "request_contract_version NOT IN" in sql
    assert "buyer-evidence attempt crossed the account-discovery contract" in sql


def _provider(handler) -> DoubaoAccountDiscoveryProvider:
    return DoubaoAccountDiscoveryProvider(
        access_key_id="AKLTtest",
        secret_access_key="test-secret",
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN",),
        transport=httpx.MockTransport(handler),
        now=lambda: timezone.now(),
    )


def _corporate_web_results() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 1,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": "常州精研粉末冶金有限公司官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": "常州精研粉末冶金有限公司生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def test_doubao_whole_web_search_stage_commits_unverified_candidates(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")

    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-whole-web-stage"
    )

    # AccountResearcher 投影在 Doubao AK/SK 就位时应发出 whole-web variant。
    assert len(query_plan.variants) == 1
    variant = query_plan.variants[0]
    assert variant.intent_code == "WHOLE_WEB_BUYER_DISCOVERY"
    assert variant.max_cost_micros == 2_000_000

    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    assert binding.source_id == DOUBAO_WEB_SEARCH_SOURCE_ID
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-whole-web:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )

    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )

    request = _search_request(run_input, query_plan, risk_review, artifacts)
    receipt = async_to_sync(port.execute_search_stage)(request)

    assert receipt.admitted is True
    assert receipt.research_provider_call_count == 1
    assert receipt.discovery_provider_call_count == 1
    assert receipt.source_fetch_attempt_count == 0
    assert receipt.candidate_identity_status == "UNVERIFIED"
    assert receipt.candidate_region_scope_status == "UNKNOWN"
    assert len(receipt.candidate_observation_refs) == 1
    assert receipt.candidate_observation_refs[0].startswith("doubaoaccount:")
    assert len(receipt.search_run_refs) == 1
    assert receipt.official_execution_admission_ref is None

    # 不写 canonical market-research 表：SearchRun / SearchCandidateObservation 均为 0。
    assert not SearchRun.objects.filter(organization=organization).exists()
    assert not SearchCandidateObservation.objects.filter(organization=organization).exists()

    # Post-commit 重放返回同一 immutable receipt，不发起第二次 Provider 调用。
    assert async_to_sync(port.execute_search_stage)(request) == receipt

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert len(run.usage["live_research_doubao_search_results_v1"]) == 1
    assert len(run.usage["live_research_doubao_execution_attempts_v1"]) == 1


def test_checkpoint_projects_agent_result_into_canonical_study(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-checkpoint-canonical"
    )
    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-checkpoint:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    team_run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))

    @contextmanager
    def mock_loader(*, transport=None, now=None):
        yield _provider(lambda _req: _corporate_web_results())

    monkeypatch.setattr(
        "market_research.doubao_production_pilot.load_doubao_account_discovery_provider",
        mock_loader,
    )

    result = materialize_agent_canonical_discovery(team_run=team_run)

    study = LiveShadowStudy.objects.get(id=result["study_id"])
    assert study.portfolio_snapshot_id == resolve_pilot_checkpoint_portfolio(team_run=team_run).id
    assert study.search_provider_binding_id == binding.id
    assert next(
        gate
        for gate in study.product_market_hypothesis.product_market_gates
        if gate["gate_code"] == "DIRECT_ACCOUNT_TYPE"
    ) == {
        "gate_code": "DIRECT_ACCOUNT_TYPE",
        "outcome": "REVIEW",
        "reason_codes": ["DIRECT_ACCOUNT_RELATION_REQUIRES_INDEPENDENT_RESEARCH"],
    }
    assert result["candidate_count"] == 1
    canonical_run = SearchRun.objects.get(id=result["search_run_id"])
    assert canonical_run.query_document["page_size"] == 5
    study.product_market_hypothesis.refresh_from_db()
    assert study.product_market_hypothesis.status == ProductMarketHypothesisStatus.INCONCLUSIVE
    assert study.product_market_hypothesis.selection_rationale["checkpoint_status"] == (
        "COMPLETED_ZERO_SEND"
    )


def test_checkpoint_closes_superseded_zero_send_selection_before_reselection(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-checkpoint-superseded-selection"
    )
    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-checkpoint-superseded:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    team_run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    preparation_hash = team_run.usage["live_research_exact_search_preparations_v1"][0]["receipt"][
        "preparation_receipt_hash"
    ]
    selected = apply_live_research_exact_preparation_to_hypothesis_v1(
        organization=organization,
        actor=team_run.mandate.activated_by,
        research_team_run_id=team_run.id,
        preparation_receipt_hash=preparation_hash,
        request_id="checkpoint-superseded-selection",
    ).hypothesis
    GrowthMandate.objects.filter(id=team_run.mandate_id).update(status=MandateStatus.SUPERSEDED)

    replacement_run = SimpleNamespace(
        id=uuid4(),
        organization_id=organization.id,
        team_id=team_run.team_id,
        mandate_id=uuid4(),
    )
    assert _close_completed_research_selection(
        team_run=replacement_run,
        actor=team_run.mandate.activated_by,
    )

    selected.refresh_from_db()
    assert selected.status == ProductMarketHypothesisStatus.INCONCLUSIVE
    assert selected.selection_rationale["checkpoint_status"] == (
        "SUPERSEDED_BEFORE_CANONICAL_CHECKPOINT"
    )


def test_checkpoint_reuses_exact_study_after_interrupted_network_stage(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-checkpoint-study-retry"
    )
    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-checkpoint-study-retry:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    team_run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))

    @contextmanager
    def mock_loader(*, transport=None, now=None):
        yield _provider(lambda _req: _corporate_web_results())

    monkeypatch.setattr(
        "market_research.doubao_production_pilot.load_doubao_account_discovery_provider",
        mock_loader,
    )
    from team_runtime import pilot_checkpoint_materialization as checkpoint_module

    execute = checkpoint_module.execute_doubao_account_discovery_round
    calls = 0

    def interrupt_once(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("interrupted after Study creation")
        return execute(**kwargs)

    monkeypatch.setattr(
        checkpoint_module,
        "execute_doubao_account_discovery_round",
        interrupt_once,
    )

    with pytest.raises(RuntimeError, match="interrupted after Study creation"):
        materialize_agent_canonical_discovery(team_run=team_run)
    assert LiveShadowStudy.objects.filter(organization=organization).count() == 1

    result = materialize_agent_canonical_discovery(team_run=team_run)

    assert result["candidate_count"] == 1
    assert LiveShadowStudy.objects.filter(organization=organization).count() == 1
    study = LiveShadowStudy.objects.get(organization=organization)
    assert study.study_key.startswith("sha256:")
    assert len(study.study_key) == 71
    assert study.research_scope_document["schema_version"] == "live-shadow-research-scope-v1"
    assert study.research_scope_document["product_terms"] == [study.product_snapshot.product_name]
    search_run = SearchRun.objects.get(organization=organization)
    assert search_run.query_document["product_terms"] == [study.product_snapshot.product_name]


def test_checkpoint_replaces_expired_study_after_interrupted_network_stage(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-checkpoint-expired-study-retry"
    )
    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-checkpoint-expired-study-retry:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    team_run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))

    @contextmanager
    def mock_loader(*, transport=None, now=None):
        yield _provider(lambda _req: _corporate_web_results())

    monkeypatch.setattr(
        "market_research.doubao_production_pilot.load_doubao_account_discovery_provider",
        mock_loader,
    )
    from team_runtime import pilot_checkpoint_materialization as checkpoint_module

    execute = checkpoint_module.execute_doubao_account_discovery_round

    def interrupt(**kwargs):
        raise RuntimeError("interrupted after Study creation")

    monkeypatch.setattr(
        checkpoint_module,
        "execute_doubao_account_discovery_round",
        interrupt,
    )
    with pytest.raises(RuntimeError, match="interrupted after Study creation"):
        materialize_agent_canonical_discovery(team_run=team_run)

    expired = LiveShadowStudy.objects.get(organization=organization)
    LiveShadowStudy.objects.filter(id=expired.id).update(expires_at=timezone.now())
    monkeypatch.setattr(
        checkpoint_module,
        "execute_doubao_account_discovery_round",
        execute,
    )

    result = materialize_agent_canonical_discovery(team_run=team_run)

    assert result["candidate_count"] == 1
    studies = list(LiveShadowStudy.objects.filter(organization=organization).order_by("created_at"))
    assert len(studies) == 2
    assert studies[0].study_key != studies[1].study_key
    assert studies[1].study_key.startswith("sha256:")
    retry_run = SearchRun.objects.get(study=studies[1])
    assert str(studies[1].id) in retry_run.run_key


def test_checkpoint_replaces_budget_exhausted_study_after_interruption(monkeypatch) -> None:
    monkeypatch.setenv("DOUBAO_SEARCH_ACCESS_KEY_ID", "AKLTtest")
    monkeypatch.setenv("DOUBAO_SEARCH_SECRET_ACCESS_KEY", "test-secret")
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "doubao-checkpoint-budget-retry"
    )
    binding = build_doubao_binding_from_provider(
        organization,
        _provider(lambda _req: _corporate_web_results()),
    )
    issue_search_provider_admission(
        organization_id=organization.id,
        provider_binding_id=binding.id,
        admission_key=f"doubao-checkpoint-budget-retry:{organization.id}",
        issuer_id="focused-test-policy",
        expires_at=timezone.now() + timedelta(days=1),
        request_limit_per_minute=10,
        cost_limit_micros_per_minute=2_000_000,
        max_cost_micros_per_request=2_000_000,
    )
    port._doubao_search_executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    async_to_sync(port.execute_search_stage)(
        _search_request(run_input, query_plan, risk_review, artifacts)
    )
    team_run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))

    @contextmanager
    def mock_loader(*, transport=None, now=None):
        yield _provider(lambda _req: _corporate_web_results())

    monkeypatch.setattr(
        "market_research.doubao_production_pilot.load_doubao_account_discovery_provider",
        mock_loader,
    )
    from team_runtime import pilot_checkpoint_materialization as checkpoint_module

    execute = checkpoint_module.execute_doubao_account_discovery_round

    def interrupt(**kwargs):
        raise RuntimeError("interrupted after Study creation")

    monkeypatch.setattr(
        checkpoint_module,
        "execute_doubao_account_discovery_round",
        interrupt,
    )
    with pytest.raises(RuntimeError, match="interrupted after Study creation"):
        materialize_agent_canonical_discovery(team_run=team_run)

    exhausted = LiveShadowStudy.objects.get(organization=organization)
    LiveShadowStudy.objects.filter(id=exhausted.id).update(
        charged_cost_micros=exhausted.budget_limit_micros
    )
    monkeypatch.setattr(
        checkpoint_module,
        "execute_doubao_account_discovery_round",
        execute,
    )

    result = materialize_agent_canonical_discovery(team_run=team_run)

    assert result["candidate_count"] == 1
    studies = list(LiveShadowStudy.objects.filter(organization=organization).order_by("created_at"))
    assert len(studies) == 2
    assert studies[0].study_key != studies[1].study_key
    assert studies[1].charged_cost_micros == studies[1].budget_limit_micros
