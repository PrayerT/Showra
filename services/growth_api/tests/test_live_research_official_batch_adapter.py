from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime

import httpx
import pytest
from asgiref.sync import async_to_sync

import growth_runtime.live_research_official_batch_adapter as adapter_module
from growth_runtime.live_research_agent_contracts import (
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_official_batch_adapter import (
    CninfoOfficialBatchSearchAdapterV2,
)
from growth_runtime.live_research_official_document_authority import (
    build_official_public_document_fetch_authority_v1,
)
from growth_runtime.live_research_official_search import (
    CninfoOfficialSearchExecutorV1,
    LiveResearchOfficialSearchExecutionRequestV1,
    _derived_receipt_key,
    build_live_research_official_source_fetch_authority_v1,
)
from growth_runtime.live_research_team_agents import LiveResearchSearchStageRequestV2
from growth_runtime.live_research_team_contracts import LiveResearchTeamRoleV1
from growth_runtime.live_research_team_django_port import (
    LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2,
    LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1,
    DjangoPostgresLiveResearchTeamRuntimePortV1,
)
from growth_runtime.pilot_official_evidence import PilotOfficialEvidenceError
from growth_runtime.source_verifier_contracts import SourceVerifierQualificationPredicateV3
from journeys.models import DeliveryAttempt, ProspectJourney
from market_research.models import SearchRun, ShadowQualificationDecision
from providers.errors import safety_error
from providers.official_disclosure_lookup import OfficialDisclosureLookup
from team_runtime.models import ArtifactApplication, TeamRun
from tests.test_live_research_exact_search_django_persistence import (
    _ready_exact_search_graph,
    _search_request,
)
from tests.test_live_research_official_team_wiring import _official_query_plan
from tests.test_live_research_team_django_port import (
    _AdmissionPolicy,
    _graph,
    _lineage_for,
    _role_key,
    _seed_completed_role,
    _SubjectResolver,
)
from tests.test_pilot_official_evidence import _pdf
from tests.test_pilot_official_evidence import _provider as _pdf_provider

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 8, 10, 10, 0, tzinfo=UTC)
ROOT_RECEIPT_KEY = b"formal-official-batch-adapter-key-32bytes"


def _announcement(rank: int, *, issuer_number: int) -> dict[str, object]:
    announcement_id = str(1226000000 + rank)
    return {
        "secCode": f"60{issuer_number:04d}",
        "secName": f"园艺制造{issuer_number}",
        "orgId": f"990000{issuer_number:04d}",
        "announcementId": announcement_id,
        "shortTitle": "2025年年度报告" if rank % 2 else "2025年半年度报告",
        "announcementTime": int(NOW.timestamp() * 1000),
        "adjunctUrl": f"finalpage/2026-08-10/{announcement_id}.PDF",
        "adjunctType": "PDF",
    }


def _lookup_provider(seen: list[httpx.Request]) -> OfficialDisclosureLookup:
    announcements = tuple(
        _announcement(rank, issuer_number=issuer)
        for rank, issuer in enumerate((1, 1, 2, 3, 4, 5), start=1)
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=json.dumps(
                {
                    "totalRecordNum": len(announcements),
                    "announcements": announcements,
                },
                ensure_ascii=False,
            ).encode(),
        )

    return OfficialDisclosureLookup(
        receipt_hmac_key=_derived_receipt_key(ROOT_RECEIPT_KEY, b"cninfo-discovery"),
        receipt_key_id="live-official-disclosure-search-receipt-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: datetime.now(UTC),
    )


class _UnusedFetchProvider:
    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def _patch_official_providers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    lookup: OfficialDisclosureLookup,
) -> None:
    monkeypatch.setattr(adapter_module, "OfficialDisclosureLookup", lambda **_kwargs: lookup)
    monkeypatch.setattr(
        adapter_module,
        "OfficialPublicDocumentProvider",
        lambda **_kwargs: _UnusedFetchProvider(),
    )


def _execution_request(run_input) -> LiveResearchOfficialSearchExecutionRequestV1:
    plan = _official_query_plan(run_input)
    mandate_authority = build_official_public_document_fetch_authority_v1()
    source_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=mandate_authority,
        mandate_authority_hash=mandate_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{hashlib.sha256(ROOT_RECEIPT_KEY).hexdigest()}",
    )
    return LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan=plan,
        query_plan_artifact_ref="agent-artifact:formal-batch-adapter",
        query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
        date_from=date(2024, 8, 10),
        date_to=NOW.date(),
        allowed_regions=plan.allowed_regions,
        official_public_document_fetch_authority=mandate_authority,
        official_public_document_fetch_authority_hash=mandate_authority.content_hash,
        source_fetch_authority=source_authority,
    )


def test_adapter_projects_first_complete_candidate_and_keeps_five_unverified_issuers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, subject, run_input = _graph(slug="official-batch-adapter-projection")
    projection_port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(first_role_runs=True),
    )
    async_to_sync(projection_port.admit_run)(run_input)
    seen_discovery_requests: list[httpx.Request] = []
    lookup = _lookup_provider(seen_discovery_requests)
    _patch_official_providers(monkeypatch, lookup=lookup)

    original_query_builder = adapter_module.build_real_buyer_evidence_queries_v1
    original_fetch = adapter_module.fetch_pilot_official_evidence_v1

    def query_builder(**kwargs):
        queries = original_query_builder(**kwargs)
        return tuple(
            item.model_copy(update={"term_groups": (("purchases",), ("inner and outer rotors",))})
            if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
            else item
            for item in queries
        )

    fetched_candidates: list[str] = []

    def fetch(target, *, provider, queries, organization_id):
        del provider
        fetched_candidates.append(target.candidate_ref)
        with _pdf_provider(
            _pdf(
                "Company mass produces oil pump products.",
                "The company purchases major raw materials including inner and outer rotors.",
            )
        ) as mock_provider:
            return original_fetch(
                target,
                provider=mock_provider,
                queries=queries,
                organization_id=organization_id,
                verified_at=NOW,
            )

    monkeypatch.setattr(adapter_module, "build_real_buyer_evidence_queries_v1", query_builder)
    monkeypatch.setattr(adapter_module, "fetch_pilot_official_evidence_v1", fetch)
    output = CninfoOfficialBatchSearchAdapterV2(
        root_receipt_key=ROOT_RECEIPT_KEY,
        receipt_key_version="v1",
    ).execute(_execution_request(run_input))

    assert len(seen_discovery_requests) == 1
    assert len(fetched_candidates) == 5
    assert output.batch_result.raw_document_count == 6
    assert output.batch_result.issuer_group_count == 5
    assert output.batch_result.selected_issuer_count == 5
    assert output.batch_result.successful_issuer_count == 5
    assert output.batch_result.research_provider_call_count == 6
    assert output.legacy_result.official_evidence is not None
    assert output.legacy_result.selected_target_rank == 1
    assert len(output.legacy_result.verified_evidence_bundles) == 5
    assert output.legacy_result.qualification_grant_count == 0
    assert output.legacy_result.journey_write_count == 0
    assert output.legacy_result.provider_send_count == 0
    assert all(item.identity_status == "UNVERIFIED" for item in output.batch_result.issuer_groups)
    assert all(item.region_scope_status == "UNKNOWN" for item in output.batch_result.issuer_groups)


def test_adapter_settles_provider_safety_rejection_per_issuer_and_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, subject, run_input = _graph(slug="official-batch-adapter-safety-rejection")
    projection_port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(first_role_runs=True),
    )
    async_to_sync(projection_port.admit_run)(run_input)
    seen_discovery_requests: list[httpx.Request] = []
    lookup = _lookup_provider(seen_discovery_requests)
    _patch_official_providers(monkeypatch, lookup=lookup)
    fetch_attempts = 0

    def reject_unsafe_projection(*_args, **_kwargs):
        nonlocal fetch_attempts
        fetch_attempts += 1
        raise safety_error(
            "SOURCE_FETCH_TEXT_REDACTION_FAILED",
            "safe text projection failed",
        )

    monkeypatch.setattr(
        adapter_module,
        "fetch_pilot_official_evidence_v1",
        reject_unsafe_projection,
    )

    output = CninfoOfficialBatchSearchAdapterV2(
        root_receipt_key=ROOT_RECEIPT_KEY,
        receipt_key_version="v1",
    ).execute(_execution_request(run_input))

    assert len(seen_discovery_requests) == 1
    assert fetch_attempts == 5
    assert output.batch_result.failed_issuer_count == 5
    assert output.batch_result.successful_issuer_count == 0
    assert output.batch_result.unknown_issuer_count == 0
    assert output.legacy_result.official_evidence is None
    assert {item.failure_code for item in output.batch_result.issuer_terminal_results} == {
        "SOURCE_FETCH_TEXT_REDACTION_FAILED"
    }


def test_formal_port_persists_batch_v2_once_and_replay_makes_no_second_network_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization, port, run_input, query_plan, risk_review, artifacts = _ready_exact_search_graph(
        "official-batch-formal-ledger",
        official_executor_enabled=True,
    )
    seen_discovery_requests: list[httpx.Request] = []
    lookup = _lookup_provider(seen_discovery_requests)
    _patch_official_providers(monkeypatch, lookup=lookup)

    def fail_fetch(*_args, **_kwargs):
        raise PilotOfficialEvidenceError(
            "MOCK_OFFICIAL_DOCUMENT_UNUSABLE",
            "focused formal-ledger test",
        )

    monkeypatch.setattr(adapter_module, "fetch_pilot_official_evidence_v1", fail_fetch)
    legacy_executor = CninfoOfficialSearchExecutorV1(
        root_receipt_key=ROOT_RECEIPT_KEY,
        receipt_key_version="v1",
    )
    port._official_search_executor = legacy_executor
    port._official_batch_executor = CninfoOfficialBatchSearchAdapterV2(
        root_receipt_key=ROOT_RECEIPT_KEY,
        receipt_key_version="v1",
    )
    request = _search_request(run_input, query_plan, risk_review, artifacts)

    first = async_to_sync(port.execute_search_stage)(request)
    second = async_to_sync(port.execute_search_stage)(request)

    assert first == second
    assert first.admitted is True
    assert first.candidate_observation_refs == ()
    assert len(seen_discovery_requests) == 1
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    attempts = run.usage[LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1]
    assert len(attempts) == 1
    assert attempts[0]["receipt"]["source_fetch_attempt_limit"] == 5
    assert attempts[0]["receipt"]["network_operation_limit"] == 6
    batch_rows = run.usage[LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2]
    assert len(batch_rows) == 1
    batch = batch_rows[0]["receipt"]
    assert batch["raw_document_count"] == 6
    assert batch["issuer_group_count"] == 5
    assert batch["selected_issuer_count"] == 5
    assert batch["failed_issuer_count"] == 5
    assert batch["candidate_identity_status"] == "UNVERIFIED"
    assert batch["candidate_region_scope_status"] == "UNKNOWN"
    assert batch["research_provider_call_count"] == 6
    assert SearchRun.objects.filter(organization=organization).count() == 0
    assert ShadowQualificationDecision.objects.filter(organization=organization).count() == 0
    assert ProspectJourney.objects.filter(organization=organization).count() == 0
    assert DeliveryAttempt.objects.filter(organization=organization).count() == 0


def test_risk_block_records_no_batch_claim_and_calls_no_executor() -> None:
    _, _, _, subject, run_input = _graph(slug="official-batch-risk-block")

    class NeverLegacyExecutor:
        receipt_key_version = "v1"
        receipt_key_sha256 = f"sha256:{'a' * 64}"
        call_count = 0

        def execute(self, _request):
            self.call_count += 1
            raise AssertionError("Risk BLOCK must stop before legacy network execution")

    class NeverBatchExecutor(NeverLegacyExecutor):
        def execute(self, _request):
            self.call_count += 1
            raise AssertionError("Risk BLOCK must stop before batch network execution")

    legacy = NeverLegacyExecutor()
    batch = NeverBatchExecutor()
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(
            run_roles=set(LiveResearchTeamRoleV1).difference(
                {
                    LiveResearchTeamRoleV1.CONTENT_SPECIALIST,
                    LiveResearchTeamRoleV1.ENGAGEMENT_AGENT,
                }
            )
        ),
        official_search_executor=legacy,
        official_batch_executor=batch,
    )
    async_to_sync(port.admit_run)(run_input)
    for ordinal in range(1, 4):
        _seed_completed_role(
            run_input,
            subject,
            ordinal=ordinal,
            payload={"schema_version": f"risk-block.role-{ordinal}.v1", "safe": True},
        )
    plan = _official_query_plan(run_input)
    query_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=4,
        payload=plan,
        artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
    )
    ArtifactApplication.objects.filter(
        artifact_id=query_ref.removeprefix("agent-artifact:")
    ).update(application_type="APPLY_ACCOUNT_RESEARCHER_PROPOSAL_V2")
    risk = QueryPlanRiskReviewV2(
        lineage=_lineage_for(run_input, ordinal=5),
        query_plan_ref=plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        decision=QueryPlanRiskDecisionV2.BLOCK,
        reviewed_variant_ids=(plan.variants[0].variant_id,),
        blocked_variant_ids=(plan.variants[0].variant_id,),
        reason_codes=("QUERY_PLAN_RISK_REVIEW_BLOCK",),
    )
    risk_ref, _ = _seed_completed_role(
        run_input,
        subject,
        ordinal=5,
        payload=risk,
        artifact_type="QUERY_PLAN_RISK_REVIEW",
    )
    ArtifactApplication.objects.filter(artifact_id=risk_ref.removeprefix("agent-artifact:")).update(
        application_type="APPLY_RISK_REVIEWER_PROPOSAL_V2"
    )
    request = LiveResearchSearchStageRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan_artifact_ref=query_ref,
        query_plan_hash=canonical_live_research_agent_hash(plan),
        risk_review_artifact_ref=risk_ref,
        risk_review_hash=canonical_live_research_agent_hash(risk),
        risk_decision=QueryPlanRiskDecisionV2.BLOCK,
        idempotency_key=f"{_role_key(run_input, ordinal=5, action='run')}:search-stage",
    )

    receipt = async_to_sync(port.execute_search_stage)(request)

    assert receipt.admitted is False
    assert receipt.research_provider_call_count == 0
    assert legacy.call_count == 0
    assert batch.call_count == 0
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert LIVE_RESEARCH_OFFICIAL_EXECUTION_ATTEMPTS_USAGE_KEY_V1 not in run.usage
    assert LIVE_RESEARCH_OFFICIAL_BATCH_RESULTS_USAGE_KEY_V2 not in run.usage
