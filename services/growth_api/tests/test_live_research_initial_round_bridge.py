from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime
from uuid import uuid4

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.test.utils import CaptureQueriesContext

from growth_runtime import live_research_cycle_acceptance as cycle_audit
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2,
)
from growth_runtime.live_research_discovery_round_names import (
    live_research_initial_source_verifier_child_workflow_id_v2,
)
from growth_runtime.live_research_initial_round_contracts import (
    LiveResearchInitialRoundBatchLoadRequestV2,
    LiveResearchInitialRoundSourceVerifierSummaryRequestV2,
)
from growth_runtime.live_research_official_batch import (
    LiveResearchOfficialBatchExecutionRequestV2,
    execute_live_research_official_batch_v2,
)
from growth_runtime.live_research_official_batch_adapter import (
    _legacy_discovery_projection,
    project_live_research_official_batch_to_legacy_v1,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_cycle_scope_v1,
    validate_live_research_official_cycle_scope_v1,
)
from growth_runtime.live_research_official_search import (
    LiveResearchOfficialSearchExecutionRequestV1,
    build_live_research_official_source_fetch_authority_v1,
)
from growth_runtime.live_research_round_planning import (
    LiveResearchCycleAuthorityFenceV2,
    LiveResearchCycleLineageV2,
    LiveResearchCyclePlanningRequestV2,
    build_live_research_cycle_plan_v2,
    build_live_research_round_plan_v2,
    build_live_research_source_verifier_terminal_v2,
)
from growth_runtime.live_research_team_activities import LiveResearchTeamRuntimeActivitiesV1
from growth_runtime.live_research_team_agents import LiveResearchSearchStageReceiptV2
from growth_runtime.live_research_team_contracts import (
    LiveResearchBusinessDecisionV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleTimelineEntryV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunResultV1,
    LiveResearchTeamTimelineV1,
)
from growth_runtime.live_research_team_django_port import (
    LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2,
    LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2,
    LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2,
    LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1,
    LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2,
    LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2,
    DjangoPostgresLiveResearchTeamRuntimePortV1,
    _timeline_entries,
)
from growth_runtime.live_research_team_names import (
    CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV2
from growth_runtime.management.commands.replay_growth_runtime_history import (
    _source_verifier_child_replay_targets,
)
from growth_runtime.pilot_account_discovery import PilotOfficialEvidenceTarget
from growth_runtime.pilot_official_evidence import (
    build_real_buyer_evidence_queries_v1,
    fetch_pilot_official_evidence_v1,
)
from growth_runtime.portfolio_django_port import mandate_content_hash
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerificationArtifactRefV3,
    SourceVerificationArtifactV3,
    SourceVerificationArtifactWriteV3,
    SourceVerifierAgentUsageV3,
    SourceVerifierApplicationReceiptV3,
    SourceVerifierApplicationRequestV3,
    SourceVerifierApplicationStatusV3,
    SourceVerifierPredicateProposalV3,
    SourceVerifierProposalStatusV3,
    SourceVerifierQualificationPredicateV3,
    SourceVerifierRunAdmissionV3,
    SourceVerifierRunResultV3,
)
from growth_runtime.source_verifier_django_port import SourceVerifierDjangoPortError
from growth_runtime.source_verifier_team_run_port import (
    RoutedDjangoSourceVerifierRuntimePortV3,
)
from providers.contracts import canonical_sha256
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureLookup,
)
from team_runtime.models import (
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from tests.test_live_research_official_team_wiring import (
    _official_query_plan,
    _product_truth_receipt,
)
from tests.test_live_research_team_django_port import (
    _AdmissionPolicy,
    _disposition_request,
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
RECEIPT_KEY = b"initial-round-bridge-receipt-key"


def _discovery_provider(announcements: list[dict[str, object]]) -> OfficialDisclosureLookup:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=json.dumps(
                {"totalRecordNum": len(announcements), "announcements": announcements},
                ensure_ascii=False,
            ).encode(),
        )

    return OfficialDisclosureLookup(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="initial-round-bridge-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _announcement(issuer_number: int, *, published_on: date) -> dict[str, object]:
    announcement_id = str(1240000000 + issuer_number)
    return {
        "secCode": f"60{issuer_number:04d}",
        "secName": f"园艺制造{issuer_number}",
        "orgId": f"970000{issuer_number:04d}",
        "announcementId": announcement_id,
        "shortTitle": "2025年年度报告",
        "announcementTime": int(
            datetime(
                published_on.year,
                published_on.month,
                published_on.day,
                8,
                tzinfo=UTC,
            ).timestamp()
            * 1000
        ),
        "adjunctUrl": f"finalpage/{published_on.isoformat()}/{announcement_id}.PDF",
        "adjunctType": "PDF",
    }


def _complete_evidence(fetch_request):
    target = fetch_request.selected_target
    pilot_target = PilotOfficialEvidenceTarget(
        candidate_ref=target.candidate_ref,
        issuer_name_hint=target.issuer_name_hint,
        source_uri=target.official_pdf_url,
        source_host="static.cninfo.com.cn",
        source_document_hash=canonical_sha256(
            {"schema_version": "focused-initial-document.v1", "uri": target.official_pdf_url}
        ),
        source_locator_hash=canonical_sha256(
            {
                "schema_version": "showra.growth.pilot-source-locator.v1",
                "source_uri": target.official_pdf_url,
            }
        ),
        discovery_provider_id=target.provider_id,
        discovery_provider_kind="OFFICIAL_DISCLOSURE_SEARCH",
        discovery_provider_version=target.provider_version,
        discovery_query_hash=target.lookup_query_hash,
        discovery_receipt_ref=target.lookup_receipt_ref,
        discovery_receipt_hash=target.lookup_receipt_payload_hash,
        discovery_result_set_hash=target.lookup_receipt_payload_hash,
        discovery_prompt_hash=target.lookup_prompt_hash,
        discovery_query_plan_ref=fetch_request.query_plan_ref,
        discovery_query_plan_hash=fetch_request.query_plan_hash,
        discovery_query_plan_artifact_ref=fetch_request.query_plan_ref,
        discovery_query_plan_artifact_hash=fetch_request.query_plan_hash,
        discovery_variant_id=fetch_request.variant_id,
        discovery_source_ref=f"official-discovery-source:{target.announcement_id}",
    )
    queries = build_real_buyer_evidence_queries_v1(
        product_terms=("inner and outer rotors",),
        application_terms=("oil pump",),
    )
    queries = tuple(
        item.model_copy(update={"term_groups": (("purchases",), ("inner and outer rotors",))})
        if item.predicate is SourceVerifierQualificationPredicateV3.MAKE_OR_BUY
        else item
        for item in queries
    )
    with _pdf_provider(
        _pdf(
            "Company mass produces oil pump products.",
            "The company purchases major raw materials including inner and outer rotors.",
        )
    ) as provider:
        return fetch_pilot_official_evidence_v1(
            pilot_target,
            provider=provider,
            queries=queries,
            organization_id=fetch_request.organization_id,
            verified_at=NOW,
        )


def _successful_verifier_result(plan) -> SourceVerifierRunResultV3:
    run_input = plan.run_input
    artifact_id = uuid4()
    artifact_hash = canonical_payload_hash(
        {"schema_version": "focused-source-verifier-artifact.v3", "id": str(artifact_id)}
    )
    artifact = SourceVerificationArtifactRefV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
        candidate_observation_ref=run_input.candidate_observation_ref,
        artifact_ref=f"agent-artifact:{artifact_id}",
        content_hash=artifact_hash,
    )
    application = SourceVerifierApplicationReceiptV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        candidate_observation_ref=run_input.candidate_observation_ref,
        artifact_ref=artifact.artifact_ref,
        artifact_content_hash=artifact.content_hash,
        application_ref=f"artifact-application:{uuid4()}",
        status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
        proposal_application_recorded=True,
        reason_codes=("SOURCE_VERIFICATION_PROPOSAL_RECORDED",),
    )
    admission = SourceVerifierRunAdmissionV3(
        **run_input.model_dump(
            mode="python",
            exclude={
                "schema_version",
                "execution_mode",
                "execution_profile",
                "limits",
                "customer_side_effects_enabled",
            },
        ),
        admitted=True,
        reason_codes=("SOURCE_VERIFIER_RUN_ADMITTED",),
    )
    return SourceVerifierRunResultV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        candidate_observation_ref=run_input.candidate_observation_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        evidence_index_hash=run_input.evidence_index_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        admission=admission,
        artifact_ref=artifact,
        application_receipt=application,
        usage=SourceVerifierAgentUsageV3(input_tokens=10, output_tokens=5, total_tokens=15),
    )


def _persisted_successful_verifier_result(
    routed: RoutedDjangoSourceVerifierRuntimePortV3,
    plan,
) -> SourceVerifierRunResultV3:
    run_input = plan.run_input
    admission = async_to_sync(routed.admit_run)(run_input)
    evidence_index = async_to_sync(routed.load_verified_evidence_index)(run_input)
    artifact = SourceVerificationArtifactV3(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
        candidate_observation_ref=run_input.candidate_observation_ref,
        search_run_ref=run_input.search_run_ref,
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        source_fetch_attempt_refs=(),
        evidence_snapshot_refs=(),
        evidence_content_hashes=(),
        predicate_proposals=tuple(
            SourceVerifierPredicateProposalV3(
                predicate=predicate,
                status=SourceVerifierProposalStatusV3.UNKNOWN,
                reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
            )
            for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
        ),
        reason_codes=(
            "SOURCE_VERIFIER_PROPOSAL_ONLY",
            "DETERMINISTIC_APPLICATION_REQUIRED",
        ),
    )
    content_hash = canonical_payload_hash(artifact)
    artifact_key_hash = hashlib.sha256(
        f"{run_input.team_run_id}:{content_hash}".encode()
    ).hexdigest()[:32]
    artifact_write = SourceVerificationArtifactWriteV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        team_run_id=run_input.team_run_id,
        source_verifier_work_item_ref=run_input.source_verifier_work_item_ref,
        candidate_observation_ref=run_input.candidate_observation_ref,
        structured_output=artifact,
        content_hash=content_hash,
        idempotency_key=f"source-verifier-artifact:{artifact_key_hash}",
    )
    artifact_receipt = async_to_sync(routed.persist_artifact)(artifact_write)
    application_key_hash = hashlib.sha256(
        (f"{run_input.team_run_id}:{artifact_receipt.artifact_ref}:{content_hash}").encode()
    ).hexdigest()[:32]
    application_receipt = async_to_sync(routed.apply_stage)(
        SourceVerifierApplicationRequestV3(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            candidate_observation_ref=run_input.candidate_observation_ref,
            artifact_ref=artifact_receipt.artifact_ref,
            artifact_content_hash=artifact_receipt.content_hash,
            idempotency_key=f"source-verifier-application:{application_key_hash}",
        )
    )
    return SourceVerifierRunResultV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        candidate_observation_ref=run_input.candidate_observation_ref,
        evidence_index_ref=run_input.evidence_index_ref,
        evidence_index_hash=run_input.evidence_index_hash,
        prompt_bundle_version=run_input.prompt_bundle_version,
        model_bundle_version=run_input.model_bundle_version,
        admission=admission,
        artifact_ref=artifact_receipt,
        application_receipt=application_receipt,
        usage=SourceVerifierAgentUsageV3(
            input_tokens=10,
            output_tokens=5,
            total_tokens=15,
        ),
    )


def _prepared_cycle(monkeypatch: pytest.MonkeyPatch):
    organization, mandate, binding, subject, run_input = _graph(slug="initial-round-cycle-bridge")
    mandate.portfolio_scope = build_live_research_official_cycle_scope_v1(
        max_fetches_per_search=5,
        max_rounds=3,
        max_documents_total=30,
        max_official_pdf_fetches_total=15,
        max_issuer_verifications_total=15,
        max_source_verifier_model_requests_total=15,
    )
    mandate.total_budget = "0.00"
    mandate.save(update_fields=["portfolio_scope", "total_budget", "updated_at"])
    document_authority, cycle_authority = validate_live_research_official_cycle_scope_v1(
        mandate.portfolio_scope
    )
    current_mandate_hash = mandate_content_hash(mandate)
    product_truth = _product_truth_receipt(
        run_input,
        authority=document_authority,
        mandate_hash=current_mandate_hash,
    ).model_copy(
        update={
            "official_research_cycle_authority": cycle_authority,
            "official_research_cycle_authority_hash": cycle_authority.content_hash,
        }
    )
    run_input = run_input.model_copy(
        update={
            "mandate_content_hash": current_mandate_hash,
            "official_public_document_fetch_authority": document_authority,
            "official_public_document_fetch_authority_hash": document_authority.content_hash,
            "official_research_cycle_authority": cycle_authority,
            "official_research_cycle_authority_hash": cycle_authority.content_hash,
            "product_truth_receipt": product_truth,
        }
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_django_port._assert_persisted_product_truth_receipt",
        lambda **_kwargs: None,
    )
    port = DjangoPostgresLiveResearchTeamRuntimePortV1(
        subject_resolver=_SubjectResolver(subject),
        admission_policy=_AdmissionPolicy(
            run_roles=set(
                (
                    LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                    LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                    LiveResearchTeamRoleV1.GROWTH_LEAD,
                    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                    LiveResearchTeamRoleV1.RISK_REVIEWER,
                    LiveResearchTeamRoleV1.SOURCE_VERIFIER,
                )
            )
        ),
    )
    admission = async_to_sync(port.admit_run)(run_input)
    for ordinal in range(1, 4):
        _seed_completed_role(
            run_input,
            subject,
            ordinal=ordinal,
            payload={"schema_version": f"focused.cycle-role-{ordinal}.v1", "value": "safe"},
        )
    query_plan = _official_query_plan(run_input)
    query_artifact_ref, query_application_ref = _seed_completed_role(
        run_input,
        subject,
        ordinal=4,
        payload=query_plan,
        artifact_type="ACCOUNT_DISCOVERY_QUERY_PLAN",
    )
    risk = QueryPlanRiskReviewV2(
        lineage=_lineage_for(run_input, ordinal=5),
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        decision=QueryPlanRiskDecisionV2.ALLOW,
        reviewed_variant_ids=(query_plan.variants[0].variant_id,),
        reason_codes=("QUERY_PLAN_DETERMINISTIC_GATE_ALLOW",),
    )
    risk_artifact_ref, risk_application_ref = _seed_completed_role(
        run_input,
        subject,
        ordinal=5,
        payload=risk,
        artifact_type="QUERY_PLAN_RISK_REVIEW",
    )
    source_fetch_authority = build_live_research_official_source_fetch_authority_v1(
        mandate_authority=document_authority,
        mandate_authority_hash=document_authority.content_hash,
        receipt_key_version="v1",
        receipt_key_sha256=f"sha256:{'a' * 64}",
    )
    lineage = LiveResearchCycleLineageV2(
        source_team_run_ref=run_input.team_run_id,
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=canonical_live_research_agent_hash(query_plan),
        query_plan_artifact_ref=query_artifact_ref,
        query_plan_artifact_hash=canonical_live_research_agent_hash(query_plan),
        query_plan_application_ref=query_application_ref,
        query_plan_application_hash="2" * 64,
        risk_review_artifact_ref=risk_artifact_ref,
        risk_review_artifact_hash=canonical_live_research_agent_hash(risk),
        risk_review_application_ref=risk_application_ref,
        risk_review_application_hash="3" * 64,
    )
    authority = LiveResearchCycleAuthorityFenceV2(
        official_document_fetch_authority=document_authority,
        official_document_fetch_authority_ref=(
            f"official-document-fetch-authority:{document_authority.content_hash[:32]}"
        ),
        official_document_fetch_authority_hash=document_authority.content_hash,
        source_fetch_authority_ref=source_fetch_authority.authority_ref,
        source_fetch_authority_hash=source_fetch_authority.authority_hash,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_ref=cycle_authority.authority_ref,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        max_rounds_total=cycle_authority.max_rounds,
        max_search_calls_total=cycle_authority.max_search_calls_total,
        max_documents_total=cycle_authority.max_documents_total,
        max_issuer_verifications_total=cycle_authority.max_issuer_verifications_total,
        max_official_pdf_fetches_total=cycle_authority.max_official_pdf_fetches_total,
        max_source_verifier_model_requests_total=(
            cycle_authority.max_source_verifier_model_requests_total
        ),
    )
    cycle_plan = build_live_research_cycle_plan_v2(
        LiveResearchCyclePlanningRequestV2(
            organization_id=run_input.organization_id,
            lineage=lineage,
            authority=authority,
            provider_binding_ref="provider-binding:initial-round",
            provider_binding_hash=f"sha256:{'4' * 64}",
            variant_id=query_plan.variants[0].variant_id,
            allowed_regions=query_plan.variants[0].regions,
            original_discovery_request=OfficialDisclosureDiscoveryRequestV1(
                query_terms=("inner and outer rotors", "oil pump"),
                date_from=date(2024, 1, 1),
                date_to=NOW.date(),
                max_results=10,
            ),
            max_rounds=3,
        )
    )
    round_plan = build_live_research_round_plan_v2(cycle_plan, round_number=1)
    batch_request = LiveResearchOfficialBatchExecutionRequestV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan_ref=lineage.query_plan_ref,
        query_plan_hash=lineage.query_plan_hash,
        query_plan_artifact_ref=lineage.query_plan_artifact_ref,
        query_plan_artifact_hash=lineage.query_plan_artifact_hash,
        variant_id=round_plan.variant_id,
        allowed_regions=round_plan.allowed_regions,
        discovery_request=round_plan.window_template.discovery_request,
        discovery_document_limit=10,
        max_issuer_verifications=5,
        max_source_fetches=5,
        source_fetch_authority_ref=source_fetch_authority.authority_ref,
        source_fetch_authority_hash=source_fetch_authority.authority_hash,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_ref=cycle_authority.authority_ref,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
    )
    execution_request = LiveResearchOfficialSearchExecutionRequestV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        query_plan=query_plan,
        query_plan_artifact_ref=query_artifact_ref,
        query_plan_artifact_hash=canonical_live_research_agent_hash(query_plan),
        date_from=round_plan.window_template.discovery_request.date_from,
        date_to=round_plan.window_template.discovery_request.date_to,
        allowed_regions=round_plan.allowed_regions,
        official_public_document_fetch_authority=document_authority,
        official_public_document_fetch_authority_hash=document_authority.content_hash,
        source_fetch_authority=source_fetch_authority,
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_hash=cycle_authority.content_hash,
        max_target_fetches=5,
    )
    discovery_results = []
    with _discovery_provider(
        [
            _announcement(1, published_on=round_plan.window_template.publication_window.date_to),
            _announcement(2, published_on=round_plan.window_template.publication_window.date_to),
        ]
    ) as discovery_provider:

        def lookup(discovery_request):
            value = discovery_provider.discover(discovery_request)
            discovery_results.append(value)
            return value

        batch_result = execute_live_research_official_batch_v2(
            batch_request,
            lookup=lookup,
            verify_discovery_receipt=discovery_provider.verify_discovery_receipt,
            fetch=_complete_evidence,
        )
        legacy_discovery, legacy_targets = _legacy_discovery_projection(
            request=execution_request,
            discovery=discovery_results[0],
            lookup=discovery_provider,
        )
    legacy_result = project_live_research_official_batch_to_legacy_v1(
        request=execution_request,
        batch_result=batch_result,
        discovery=legacy_discovery,
        legacy_targets=legacy_targets,
    )
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    usage = dict(run.usage)
    usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2] = cycle_plan.model_dump(mode="json")
    usage[LIVE_RESEARCH_INITIAL_ROUND_PLAN_USAGE_KEY_V2] = round_plan.model_dump(mode="json")
    usage[LIVE_RESEARCH_OFFICIAL_SEARCH_RESULTS_USAGE_KEY_V1] = [
        {
            "request": execution_request.model_dump(mode="json"),
            "receipt": legacy_result.model_dump(mode="json"),
        }
    ]
    run.usage = usage
    run.status = TeamRunStatus.RUNNING
    run.save(update_fields=["usage", "status", "updated_at"])
    graph = port._load_graph_for_request(run_input.organization_id, run_input.team_run_id)
    batch_receipt = port._commit_initial_round_batch(graph, batch_result=batch_result)
    return port, binding, run_input, admission, batch_receipt


def test_initial_cycle_two_issuers_close_independently_and_finalize_after_stopped_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, binding, run_input, admission, batch = _prepared_cycle(monkeypatch)

    assert len(batch.source_verifier_plans) == 2
    assert len({plan.issuer_key_ref for plan in batch.source_verifier_plans}) == 2
    child_refs = {
        plan.run_input.source_verifier_work_item_ref for plan in batch.source_verifier_plans
    }
    assert len(child_refs) == 2

    first_plan, second_plan = batch.source_verifier_plans
    first_claim = async_to_sync(port.claim_initial_round_source_verifier)(first_plan)
    routed_verifier = RoutedDjangoSourceVerifierRuntimePortV3(legacy_port=object())
    verifier_admission = async_to_sync(routed_verifier.admit_run)(first_plan.run_input)
    assert verifier_admission.admitted is True
    assert (
        async_to_sync(routed_verifier.load_verified_evidence_index)(
            first_plan.run_input
        ).evidence_index_ref
        == first_plan.evidence_index_ref
    )
    with pytest.raises(
        SourceVerifierDjangoPortError,
        match="INITIAL_SOURCE_VERIFIER_CLAIM_INVALID",
    ):
        async_to_sync(routed_verifier.admit_run)(second_plan.run_input)
    first_terminal = async_to_sync(port.record_initial_round_source_verifier_terminal)(
        LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(
            plan=first_plan,
            claim=first_claim,
            state="UNKNOWN",
            failure_code="SOURCE_VERIFIER_MODEL_RESULT_UNKNOWN",
        )
    )
    second_claim = async_to_sync(port.claim_initial_round_source_verifier)(second_plan)
    second_result = _persisted_successful_verifier_result(
        routed_verifier,
        second_plan,
    )
    second_terminal_request = LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2(
        plan=second_plan,
        claim=second_claim,
        state="SUCCEEDED",
        source_verifier_result=second_result,
    )
    with CaptureQueriesContext(connection) as closure_queries:
        second_terminal = async_to_sync(port.record_initial_round_source_verifier_terminal)(
            second_terminal_request
        )
    immutable_receipt_reads = tuple(
        query["sql"]
        for query in closure_queries.captured_queries
        if '"team_runtime_agentartifact"' in query["sql"]
        or '"team_runtime_artifactapplication"' in query["sql"]
    )
    assert immutable_receipt_reads
    assert all("FOR UPDATE" not in query.upper() for query in immutable_receipt_reads)

    class TerminalPort:
        async def record_initial_round_source_verifier_terminal(self, _request):
            return second_terminal

    activities = LiveResearchTeamRuntimeActivitiesV1(TerminalPort())
    assert (
        async_to_sync(activities.record_initial_round_source_verifier_terminal)(
            second_terminal_request
        )
        == second_terminal
    )
    assert (first_terminal.state, second_terminal.state) == ("UNKNOWN", "SUCCEEDED")

    async_to_sync(port.record_initial_round_source_verifier_summary)(
        LiveResearchInitialRoundSourceVerifierSummaryRequestV2(
            run_input=run_input,
            source_verifier_role_work_item_ref=run_input.role_work_items[5].work_item_ref,
            batch_receipt=batch,
            source_verifier_terminals=(first_terminal, second_terminal),
            idempotency_key=(
                f"{_role_key(run_input, ordinal=6, action='run')}:initial-batch-summary"
            ),
        )
    )
    for ordinal in range(7, 10):
        async_to_sync(port.record_role_disposition)(
            _disposition_request(run_input, ordinal=ordinal)
        )

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    entries = _timeline_entries(run)
    timeline = LiveResearchTeamTimelineV1(
        entries=entries,
        model_request_count=sum(item.model_request_count for item in entries),
        research_provider_call_count=sum(item.research_provider_call_count for item in entries),
    )
    result = LiveResearchTeamRunResultV1(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        admission=admission,
        timeline=timeline,
        outcome=LiveResearchTeamOutcomeV1.NOOP,
        reason_codes=("BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED",),
    )
    binding.last_domain_revision = 1
    binding.save(update_fields=["last_domain_revision", "updated_at"])
    assert async_to_sync(port.finalize_run)(result) == result

    run.refresh_from_db()
    assert run.status == TeamRunStatus.COMPLETED
    assert LIVE_RESEARCH_ROUND_SNAPSHOT_USAGE_KEY_V2 in run.usage
    assert LIVE_RESEARCH_CYCLE_DECISION_USAGE_KEY_V2 in run.usage
    assert LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2 in run.usage
    assert len(run.usage[LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINALS_USAGE_KEY_V2]) == 2
    assert all(
        ref in run.result_refs
        for ref in (
            first_terminal.terminal_ref,
            first_terminal.source_verifier_result_ref,
            second_terminal.terminal_ref,
            second_terminal.source_verifier_result_ref,
            second_terminal.artifact_ref,
            second_terminal.application_ref,
            run.usage[LIVE_RESEARCH_ROUND_SCHEDULING_INTENT_USAGE_KEY_V2]["intent_ref"],
        )
    )
    assert TeamWorkItem.objects.filter(team_run=run).count() == 11

    raw_run = {
        "id": run.id,
        "organization_id": run.organization_id,
        "status": run.status,
        "outcome": run.outcome,
        "usage": run.usage,
        "result_refs": run.result_refs,
    }
    research_cycle_ref = run.usage[LIVE_RESEARCH_CYCLE_PLAN_USAGE_KEY_V2]["research_cycle_ref"]
    _cycle, parsed_rounds, _decisions, _usage, audit_failures = (
        cycle_audit._parse_cycle_run_ledgers(
            raw_runs=[raw_run],
            research_cycle_ref=research_cycle_ref,
            proposal_counts={str(run.id): Counter()},
        )
    )
    assert audit_failures == []
    assert len(parsed_rounds) == 1
    tampered_run = {**raw_run, "result_refs": list(reversed(run.result_refs))}
    *_unused, tamper_failures = cycle_audit._parse_cycle_run_ledgers(
        raw_runs=[tampered_run],
        research_cycle_ref=research_cycle_ref,
        proposal_counts={str(run.id): Counter()},
    )
    assert "ROUND_LEDGER_SCHEMA_INVALID" in tamper_failures

    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.observed_state = RuntimeObservedState.STOPPED
    binding.save(update_fields=["desired_state", "observed_state", "updated_at"])
    assert async_to_sync(port.finalize_run)(result) == result


def test_cycle_terminalizer_closes_exact_dynamic_source_verifier_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, _binding, run_input, _admission, batch = _prepared_cycle(monkeypatch)
    assert len(batch.source_verifier_plans) == 2
    for plan in batch.source_verifier_plans:
        async_to_sync(port.claim_initial_round_source_verifier)(plan)

    from growth_runtime.live_research_team_contracts import (
        LiveResearchTeamTerminalRequestV2,
        LiveResearchTeamTerminalStatusV2,
    )

    receipt = async_to_sync(port.terminalize_run)(
        LiveResearchTeamTerminalRequestV2(
            run_input=run_input,
            requested_status=LiveResearchTeamTerminalStatusV2.TIMED_OUT,
            error_code="LIVE_RESEARCH_INITIAL_ROUND_TIMED_OUT",
            idempotency_key=f"terminalize-initial-round:{uuid4()}",
        )
    )
    assert receipt.terminal_work_item_count == 11
    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert TeamWorkItem.objects.filter(team_run=run, status=TeamWorkItemStatus.FAILED).count() >= 2


def test_initial_cycle_replay_keeps_claim_only_child_history_optional(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, _binding, run_input, _admission, batch = _prepared_cycle(monkeypatch)
    claimed = batch.source_verifier_plans[0]
    async_to_sync(port.claim_initial_round_source_verifier)(claimed)

    run = TeamRun.objects.get(id=run_input.team_run_id.removeprefix("team-run:"))
    assert (
        claimed.issuer_key_ref in run.usage["live_research_initial_round_source_verifier_claims_v2"]
    )
    targets = _source_verifier_child_replay_targets(
        team_run_id=str(run.id),
        usage=run.usage,
    )

    assert len(targets) == 2
    assert targets[0].workflow_id == (
        live_research_initial_source_verifier_child_workflow_id_v2(
            plan_ref=claimed.plan_ref,
            plan_hash=claimed.plan_hash,
        )
    )
    assert tuple(item.required for item in targets) == (False, False)


def test_initial_cycle_workflow_runs_all_children_after_unknown_and_rethrows_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port, _binding, run_input, admission, batch = _prepared_cycle(monkeypatch)
    plans = batch.source_verifier_plans
    claims = tuple(async_to_sync(port.claim_initial_round_source_verifier)(plan) for plan in plans)
    successful_result = _successful_verifier_result(plans[1])
    source_directive = next(
        item
        for item in admission.role_directives
        if item.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    )
    search_receipt = LiveResearchSearchStageReceiptV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        search_stage_receipt_ref=f"search-stage-receipt:{uuid4()}",
        admitted=True,
        exact_operation_stage_recorded=True,
        research_provider_call_count=3,
        search_run_refs=tuple(f"search-run:{uuid4()}" for _plan in plans),
        candidate_observation_refs=tuple(
            f"search-candidate-observation:{uuid4()}" for _plan in plans
        ),
        source_locator_refs=(f"source-locator:{uuid4()}",),
        evidence_index_preparation_refs=tuple(plan.evidence_index_ref for plan in plans),
        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_PREPARED",),
    )
    activity_calls: list[tuple[str, object]] = []
    terminal_requests = []
    child_calls: list[tuple[object, dict[str, object]]] = []

    def guarded_batch_load_request(**values):
        assert isinstance(values["run_input"], Mapping)
        return LiveResearchInitialRoundBatchLoadRequestV2(**values)

    def guarded_summary_request(**values):
        assert isinstance(values["run_input"], Mapping)
        return LiveResearchInitialRoundSourceVerifierSummaryRequestV2(**values)

    monkeypatch.setattr(
        "growth_runtime.live_research_team_workflows.LiveResearchInitialRoundBatchLoadRequestV2",
        guarded_batch_load_request,
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_workflows."
        "LiveResearchInitialRoundSourceVerifierSummaryRequestV2",
        guarded_summary_request,
    )

    async def execute_activity(name, argument, **_kwargs):
        activity_calls.append((name, argument))
        if name == LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2:
            return batch
        if name == CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2:
            return claims[plans.index(argument)]
        if name == RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2:
            terminal_requests.append(argument)
            if argument.state == "UNKNOWN":
                failure_hash = canonical_payload_hash(
                    {
                        "schema_version": "focused-workflow-child-failure.v2",
                        "issuer": argument.plan.issuer_key_ref,
                    }
                )
                return build_live_research_source_verifier_terminal_v2(
                    issuer_key_ref=argument.plan.issuer_key_ref,
                    run_input_ref=argument.plan.run_input_ref,
                    run_input_hash=argument.plan.run_input_hash,
                    evidence_index_ref=argument.plan.evidence_index_ref,
                    evidence_index_hash=argument.plan.evidence_index_hash,
                    source_verifier_result_ref=(f"source-verifier-failure:{failure_hash[:32]}"),
                    source_verifier_result_hash=failure_hash,
                    state="UNKNOWN",
                    model_request_count=1,
                    failure_code=argument.failure_code,
                )
            result = argument.source_verifier_result
            artifact = result.artifact_ref
            application = result.application_receipt
            result_hash = canonical_payload_hash(result)
            return build_live_research_source_verifier_terminal_v2(
                issuer_key_ref=argument.plan.issuer_key_ref,
                run_input_ref=argument.plan.run_input_ref,
                run_input_hash=argument.plan.run_input_hash,
                evidence_index_ref=argument.plan.evidence_index_ref,
                evidence_index_hash=argument.plan.evidence_index_hash,
                source_verifier_result_ref=f"source-verifier-result:{result_hash[:32]}",
                source_verifier_result_hash=result_hash,
                state="SUCCEEDED",
                model_request_count=1,
                artifact_ref=artifact.artifact_ref,
                artifact_hash=artifact.content_hash,
                application_ref=application.application_ref,
                application_hash=canonical_payload_hash(application),
                application_status="PROPOSAL_RECORDED",
            )
        assert name == RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2
        assert len(argument.source_verifier_terminals) == 2
        assert tuple(item.state for item in argument.source_verifier_terminals) == (
            "UNKNOWN",
            "SUCCEEDED",
        )
        return LiveResearchRoleTimelineEntryV1(
            role=LiveResearchTeamRoleV1.SOURCE_VERIFIER,
            work_item_ref=source_directive.work_item_ref,
            disposition=LiveResearchRoleDispositionV1.RUN,
            started_ordinal=11,
            completed_ordinal=12,
            business_decision=LiveResearchBusinessDecisionV1.PROCEED,
            reason_codes=("INITIAL_BATCH_SOURCE_VERIFIER_TERMINALS_RECORDED",),
            model_request_count=2,
            artifact_ref=successful_result.artifact_ref.artifact_ref,
            application_ref=successful_result.application_receipt.application_ref,
        )

    async def execute_child(_workflow_run, child_input, **kwargs):
        child_calls.append((child_input, kwargs))
        if len(child_calls) == 1:
            raise RuntimeError("first child ambiguous")
        return successful_result

    monkeypatch.setattr(
        "growth_runtime.live_research_team_workflows.workflow.execute_activity",
        execute_activity,
    )
    monkeypatch.setattr(
        "growth_runtime.live_research_team_workflows.workflow.execute_child_workflow",
        execute_child,
    )
    entry = async_to_sync(LiveResearchTeamRunWorkflowV2._run_initial_round_source_verifiers)(
        run_input=run_input,
        directive=source_directive,
        role_ordinal=6,
        search_stage_receipt=search_receipt,
        persistence_retry=object(),
        idempotency_key="initial-workflow-focused",
    )

    assert entry.model_request_count == 2
    assert tuple(item.state for item in terminal_requests) == ("UNKNOWN", "SUCCEEDED")
    assert len(child_calls) == 2
    assert all(call[1]["id_reuse_policy"].name == "REJECT_DUPLICATE" for call in child_calls)
    assert [name for name, _argument in activity_calls] == [
        LOAD_LIVE_RESEARCH_INITIAL_ROUND_BATCH_ACTIVITY_V2,
        CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
        RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
        CLAIM_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
        RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
        RECORD_LIVE_RESEARCH_INITIAL_ROUND_SOURCE_VERIFIER_SUMMARY_ACTIVITY_V2,
    ]

    async def cancelled_child(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(
        "growth_runtime.live_research_team_workflows.workflow.execute_child_workflow",
        cancelled_child,
    )
    with pytest.raises(asyncio.CancelledError):
        async_to_sync(LiveResearchTeamRunWorkflowV2._run_initial_round_source_verifiers)(
            run_input=run_input,
            directive=source_directive,
            role_ordinal=6,
            search_stage_receipt=search_receipt,
            persistence_retry=object(),
            idempotency_key="initial-workflow-cancelled",
        )
