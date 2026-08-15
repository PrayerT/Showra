from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import models
from temporalio.client import WorkflowFailureError
from temporalio.common import VersioningBehavior
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

import growth_runtime.live_research_team_runtime as runtime
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    GrowthLeadDecisionV2,
    LiveHypothesisProposalV2,
    MarketResearchFitV2,
    MarketResearchReviewV2,
    QueryPlanRiskDecisionV2,
    RoundStrategyProposalV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_discovery_round_workflows import (
    LiveResearchDiscoveryRoundWorkflowV2,
)
from growth_runtime.live_research_team_activities import (
    InMemoryLiveResearchTeamRuntimePortV1,
)
from growth_runtime.live_research_team_agents import (
    LIVE_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2,
    LIVE_EXPERIMENT_MANAGER_MODEL_ACTIVITY_V2,
    LIVE_GROWTH_LEAD_MODEL_ACTIVITY_V2,
    LIVE_MARKET_RESEARCHER_MODEL_ACTIVITY_V2,
    LIVE_PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V2,
    LIVE_QUERY_PLAN_RISK_REVIEWER_MODEL_ACTIVITY_V2,
    LiveResearchSearchStageReceiptV2,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchExecutionLaneV3,
    LiveResearchRoleDirectiveV1,
    LiveResearchRoleDispositionV1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamOutcomeV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamTerminalStatusV2,
)
from growth_runtime.live_research_team_names import (
    ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
    COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3,
    EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2,
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
    PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
    RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
    TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV2
from growth_runtime.source_verifier_activities import InMemorySourceVerifierRuntimePortV3
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierPredicateEvidenceIndexV3,
    SourceVerifierRunInputV3,
    source_verifier_evidence_index_hash_v3,
)
from growth_runtime.source_verifier_names import (
    ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
    APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
    PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
    SOURCE_VERIFIER_MODEL_ACTIVITY_V3,
)
from growth_runtime.source_verifier_runtime import build_source_verifier_worker_v3
from growth_runtime.source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3


def test_v2_build_identity_covers_production_activity_dependency_closure() -> None:
    service_root = Path(__file__).resolve().parents[1]
    paths = {
        source.relative_to(service_root).as_posix()
        for source in runtime._live_research_team_build_sources_v2(service_root)
    }

    assert {
        "growth_runtime/live_research_team_django_port.py",
        "growth_runtime/live_research_team_production.py",
        "growth_runtime/live_research_team_projection.py",
        "growth_runtime/live_research_product_truth_contracts.py",
        "growth_runtime/source_verifier_contracts.py",
        "growth_runtime/source_verifier_names.py",
        "growth_runtime/source_verifier_workflows.py",
    } <= paths


def _run_input(
    *,
    team_run_id: str = "team-run:live-research-team-v2-tests",
    strict_work_item_refs: bool = False,
) -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:live-research-team-v2-tests",
        team_id="company-growth-team:live-research-team-v2-tests",
        runtime_binding_id="runtime-binding:live-research-team-v2-tests",
        team_run_id=team_run_id,
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:live-research-team-v2-tests",
        mandate_version=4,
        mandate_content_hash="a" * 64,
        subject_ref="product-market-hypothesis:generic-component",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=(
                    f"team-work-item:00000000-0000-4000-8000-{ordinal:012d}"
                    if strict_work_item_refs
                    else f"team-work-item:{role.value.lower()}"
                ),
            )
            for ordinal, role in enumerate(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1, start=1)
        ),
    )


def _seven_run_two_defer_directives(
    run_input: LiveResearchTeamRunInputV1,
) -> tuple[LiveResearchRoleDirectiveV1, ...]:
    deferred_wake_events = {
        LiveResearchTeamRoleV1.CONTENT_SPECIALIST: "QUALIFICATION_AND_CONTENT_GATE_READY",
        LiveResearchTeamRoleV1.ENGAGEMENT_AGENT: "VERIFIED_ENGAGEMENT_EVENT_RECEIVED",
    }
    return tuple(
        LiveResearchRoleDirectiveV1(
            role=item.role,
            work_item_ref=item.work_item_ref,
            disposition=(
                LiveResearchRoleDispositionV1.DEFER
                if item.role in deferred_wake_events
                else LiveResearchRoleDispositionV1.RUN
            ),
            reason_codes=(
                "ROLE_WAITING_FOR_DETERMINISTIC_GATE"
                if item.role in deferred_wake_events
                else "ROLE_STAGE_ADMITTED",
            ),
            wake_event_type=deferred_wake_events.get(item.role),
        )
        for item in run_input.role_work_items
    )


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


_CANDIDATE_REF = "search-candidate-observation:00000000-0000-4000-8000-000000000101"
_SEARCH_RUN_REF = "search-run:00000000-0000-4000-8000-000000000102"
_EVIDENCE_PREPARATION_REF = "evidence-index-preparation:00000000-0000-4000-8000-000000000103"


def _prepared_search_receipt(
    run_input: LiveResearchTeamRunInputV1,
) -> LiveResearchSearchStageReceiptV2:
    return LiveResearchSearchStageReceiptV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        search_stage_receipt_ref="search-stage-receipt:fetch-verified-bridge",
        admitted=True,
        exact_operation_stage_recorded=True,
        research_provider_call_count=0,
        search_run_refs=(_SEARCH_RUN_REF,),
        candidate_observation_refs=(_CANDIDATE_REF,),
        source_locator_refs=("source-locator:opaque-official-source",),
        evidence_index_preparation_refs=(_EVIDENCE_PREPARATION_REF,),
        reason_codes=("FETCH_VERIFIED_EVIDENCE_INDEX_PREPARED",),
    )


def _exact_preparation_only_search_receipt(
    run_input: LiveResearchTeamRunInputV1,
) -> LiveResearchSearchStageReceiptV2:
    return LiveResearchSearchStageReceiptV2(
        organization_id=run_input.organization_id,
        team_run_id=run_input.team_run_id,
        search_stage_receipt_ref="search-stage-receipt:exact-preparation-only",
        admitted=False,
        exact_operation_stage_recorded=True,
        exact_search_preparation_ref="exact-search-preparation:0123456789abcdef0123456789abcdef",
        exact_search_preparation_hash="1" * 64,
        research_provider_call_count=0,
        reason_codes=(
            "EXACT_SEARCH_PREPARATION_ONLY_PREPARED",
            "OFFICIAL_SEARCH_PROVIDER_NOT_INVOKED",
            "SOURCE_FETCH_PROVIDER_NOT_INVOKED",
        ),
    )


def _empty_fetch_verified_evidence_index() -> SourceVerifierEvidenceIndexV3:
    predicate_evidence = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    reason_codes = ("EVIDENCE_INDEX_READY",)
    evidence_index_ref = "source-verifier-evidence-index:bridge-test"
    source_policy_set_ref = "source-policy-set:bridge-test"
    source_policy_set_hash = "c" * 64
    evidence_index_hash = source_verifier_evidence_index_hash_v3(
        organization_id="organization:live-research-team-v2-tests",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )
    return SourceVerifierEvidenceIndexV3(
        organization_id="organization:live-research-team-v2-tests",
        candidate_observation_ref=_CANDIDATE_REF,
        search_run_ref=_SEARCH_RUN_REF,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )


def _source_verifier_run_input(
    run_input: LiveResearchTeamRunInputV1,
    evidence_index: SourceVerifierEvidenceIndexV3,
) -> SourceVerifierRunInputV3:
    work_items = {item.role: item.work_item_ref for item in run_input.role_work_items}
    return SourceVerifierRunInputV3(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        study_ref="live-shadow-study:bridge-test",
        candidate_observation_ref=evidence_index.candidate_observation_ref,
        search_run_ref=evidence_index.search_run_ref,
        account_researcher_work_item_ref=work_items[LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER],
        source_verifier_work_item_ref=work_items[LiveResearchTeamRoleV1.SOURCE_VERIFIER],
        evidence_index_ref=evidence_index.evidence_index_ref,
        evidence_index_hash=evidence_index.evidence_index_hash,
        source_policy_set_ref=evidence_index.source_policy_set_ref,
        source_policy_set_hash=evidence_index.source_policy_set_hash,
        model_bundle_version="source-verifier-regression-model-v3",
    )


def test_v2_worker_registers_team_and_discovery_workflows_with_bounded_activities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class CapturingWorker:
        def __init__(self, client: object, **kwargs: Any) -> None:
            captured["client"] = client
            captured.update(kwargs)

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    client = object()
    worker = runtime.build_live_research_team_worker_v2(
        client,  # type: ignore[arg-type]
        port=InMemoryLiveResearchTeamRuntimePortV1(),
        build_id="live-research-team-runtime-test-v2",
    )

    assert isinstance(worker, CapturingWorker)
    assert models.ALLOW_MODEL_REQUESTS is False
    assert captured["client"] is client
    assert captured["task_queue"] == LIVE_RESEARCH_TEAM_TASK_QUEUE_V2
    assert captured["workflows"] == [
        LiveResearchTeamRunWorkflowV2,
        LiveResearchDiscoveryRoundWorkflowV2,
    ]
    assert [activity.__name__ for activity in captured["activities"]] == [
        "admit_run",
        "resolve_execution_lane",
        "execute_role",
        "load_agent_input",
        "persist_agent_proposal",
        "apply_agent_stage",
        "execute_search_stage",
        "load_initial_round_batch",
        "claim_initial_round_source_verifier",
        "record_initial_round_source_verifier_terminal",
        "record_initial_round_source_verifier_summary",
        "record_role_disposition",
        "finalize_run",
        "complete_exact_preparation",
        "terminalize_run",
    ]
    deployment = captured["deployment_config"]
    assert deployment.version.deployment_name == LIVE_RESEARCH_TEAM_DEPLOYMENT_NAME_V2
    assert deployment.version.build_id == "live-research-team-runtime-test-v2"
    assert deployment.use_worker_versioning is False
    assert deployment.default_versioning_behavior == VersioningBehavior.UNSPECIFIED


def test_v2_worker_registers_five_discovery_activities_when_port_is_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class CapturingWorker:
        def __init__(self, _client: object, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    runtime.build_live_research_team_worker_v2(
        object(),  # type: ignore[arg-type]
        port=InMemoryLiveResearchTeamRuntimePortV1(),
        discovery_round_port=object(),  # type: ignore[arg-type]
        build_id="live-research-team-runtime-discovery-test-v2",
    )

    assert [activity.__name__ for activity in captured["activities"]][-5:] == [
        "execute_round_batch",
        "claim_source_verifier",
        "record_source_verifier_terminal",
        "finalize_round",
        "terminalize_round",
    ]


@pytest.mark.asyncio
async def test_v2_runs_six_real_proposal_agents_and_defers_unwired_source_verifier() -> None:
    run_input = _run_input()
    port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input)
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-runtime-test-v2",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-real-proposals-v2",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert tuple(entry.disposition for entry in result.timeline.entries) == (
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.DEFER,
        LiveResearchRoleDispositionV1.RUN,
        LiveResearchRoleDispositionV1.DEFER,
        LiveResearchRoleDispositionV1.DEFER,
    )
    assert result.timeline.model_request_count == 6
    assert result.timeline.research_provider_call_count == 0
    assert result.outcome == LiveResearchTeamOutcomeV1.NOOP
    assert result.reason_codes == ("INTEGRATED_TEAM_TIMELINE_NO_BUYER_EVIDENCE",)
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert result.external_side_effect_count == 0

    assert port.execution_requests == []
    assert [request.role for request in port.agent_input_requests] == [
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        LiveResearchTeamRoleV1.MARKET_RESEARCHER,
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        LiveResearchTeamRoleV1.EXPERIMENT_MANAGER,
    ]
    assert len(port.agent_proposal_writes) == 6
    assert len(port.agent_stage_applications) == 6
    hypothesis_write = next(
        request
        for request in port.agent_proposal_writes
        if request.role == LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST
    )
    market_write = next(
        request
        for request in port.agent_proposal_writes
        if request.role == LiveResearchTeamRoleV1.MARKET_RESEARCHER
    )
    account_write = next(
        request
        for request in port.agent_proposal_writes
        if request.role == LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER
    )
    assert isinstance(market_write.proposal, MarketResearchReviewV2)
    market_review = market_write.proposal
    hypothesis = hypothesis_write.proposal
    assert isinstance(hypothesis, LiveHypothesisProposalV2)
    assert market_review.lineage.organization_id == run_input.organization_id
    assert market_review.lineage.team_run_id == run_input.team_run_id
    assert market_review.lineage.work_item_ref == market_write.work_item_ref
    assert market_review.hypothesis_proposal_ref == hypothesis.proposal_ref
    assert market_review.hypothesis_proposal_hash == hypothesis_write.proposal_hash
    assert market_review.reviewed_application_scenario == hypothesis.application_scenario
    assert market_review.reviewed_downstream_industry == hypothesis.downstream_industry
    assert market_review.recommended_target_account_type == hypothesis.target_account_type
    assert market_review.reviewed_value_chain_position == hypothesis.value_chain_position
    assert market_review.reviewed_exclusion_terms == hypothesis.exclusion_terms
    assert market_write.proposal_hash == canonical_live_research_agent_hash(market_review)
    assert isinstance(account_write.proposal, AccountDiscoveryQueryPlanV2)
    query_plan = account_write.proposal
    assert query_plan.lineage.organization_id == run_input.organization_id
    assert query_plan.lineage.team_run_id == run_input.team_run_id
    assert query_plan.lineage.work_item_ref == account_write.work_item_ref
    assert query_plan.selected_hypothesis_ref == hypothesis.proposal_ref
    assert query_plan.selected_hypothesis_hash == hypothesis_write.proposal_hash
    assert query_plan.product_snapshot_ref == hypothesis.product_snapshot_ref
    assert query_plan.product_snapshot_hash == hypothesis.product_snapshot_hash
    assert account_write.proposal_hash == canonical_live_research_agent_hash(query_plan)
    assert len(port.search_stage_requests) == 1
    assert len(port.search_stage_receipts) == 1
    search_receipt = port.search_stage_receipts[0]
    assert search_receipt.admitted is True
    assert len(search_receipt.search_run_refs) == 1
    assert search_receipt.candidate_observation_refs == ()
    assert search_receipt.source_locator_refs == ()
    assert search_receipt.evidence_index_preparation_refs == ()
    assert search_receipt.research_provider_call_count == 0

    source_disposition = next(
        request
        for request in port.disposition_requests
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    )
    assert source_disposition.reason_codes == ("SOURCE_VERIFIER_WAITING_FOR_CANDIDATE_REFS",)
    assert all(
        request.role != LiveResearchTeamRoleV1.SOURCE_VERIFIER
        for request in port.execution_requests
    )
    experiment_request = port.agent_input_requests[-1]
    assert experiment_request.search_stage_receipt_ref == (search_receipt.search_stage_receipt_ref)
    assert experiment_request.search_run_refs == search_receipt.search_run_refs
    assert experiment_request.candidate_observation_refs == ()
    experiment_write = port.agent_proposal_writes[-1]
    assert isinstance(experiment_write.proposal, RoundStrategyProposalV2)
    round_proposal = experiment_write.proposal
    assert round_proposal.lineage.organization_id == run_input.organization_id
    assert round_proposal.lineage.team_run_id == run_input.team_run_id
    assert round_proposal.lineage.work_item_ref == experiment_write.work_item_ref
    assert search_receipt.search_stage_receipt_ref in round_proposal.source_artifact_refs
    assert search_receipt.search_run_refs[0] in round_proposal.source_artifact_refs
    assert round_proposal.reason_codes == ("RESEARCH_EVIDENCE_REMAINS_INCONCLUSIVE",)
    assert round_proposal.next_query_plan_ref is None
    assert experiment_write.proposal_hash == canonical_live_research_agent_hash(round_proposal)
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    assert port.external_side_effect_count == 0

    assert _scheduled_activity_names(history) == [
        ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
        RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_MARKET_RESEARCHER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_GROWTH_LEAD_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_QUERY_PLAN_RISK_REVIEWER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
        RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_EXPERIMENT_MANAGER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
        RECORD_LIVE_RESEARCH_ROLE_DISPOSITION_ACTIVITY_V1,
        FINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
    ]
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_v2_exact_preparation_lane_completes_without_search_or_source_fetch_and_replays() -> (
    None
):
    run_input = _run_input(team_run_id="team-run:exact-preparation-only")
    port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=_exact_preparation_only_search_receipt(run_input),
        execution_lane=LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY,
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-exact-preparation-only-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-exact-preparation-only-v3",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.outcome == LiveResearchTeamOutcomeV1.NOOP
    assert result.reason_codes == ("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",)
    assert result.timeline.model_request_count == 5
    assert result.timeline.research_provider_call_count == 0
    assert tuple(entry.disposition for entry in result.timeline.entries) == (
        *(LiveResearchRoleDispositionV1.RUN for _ in range(5)),
        *(LiveResearchRoleDispositionV1.DEFER for _ in range(4)),
    )
    assert tuple(request.role for request in port.agent_input_requests) == (
        *LIVE_RESEARCH_TEAM_ROLE_ORDER_V1[:5],
    )
    assert len(port.execution_lane_requests) == 1
    assert len(port.exact_preparation_completion_calls) == 1
    assert port.finalization_calls == []
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    assert port.external_side_effect_count == 0
    assert _scheduled_activity_names(history) == [
        ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
        RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_PORTFOLIO_STRATEGIST_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_MARKET_RESEARCHER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_GROWTH_LEAD_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        LIVE_QUERY_PLAN_RISK_REVIEWER_MODEL_ACTIVITY_V2,
        PERSIST_LIVE_RESEARCH_ROLE_ARTIFACT_ACTIVITY_V2,
        APPLY_LIVE_RESEARCH_ROLE_STAGE_ACTIVITY_V2,
        EXECUTE_LIVE_RESEARCH_SEARCH_STAGE_ACTIVITY_V2,
        COMPLETE_LIVE_RESEARCH_EXACT_PREPARATION_ACTIVITY_V3,
    ]
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_v2_exact_preparation_completion_response_loss_retries_only_the_commit() -> None:
    run_input = _run_input(team_run_id="team-run:exact-preparation-response-loss")
    port = _ResponseLossExactCompletionPort(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=_exact_preparation_only_search_receipt(run_input),
        execution_lane=LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY,
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-exact-preparation-response-loss-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-exact-preparation-response-loss-v3",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.reason_codes == ("EXACT_SEARCH_PREPARATION_ONLY_COMPLETED",)
    assert result.timeline.model_request_count == 5
    assert port.completion_attempt_count == 2
    assert port.completion_commit_count == 1
    assert len(port.search_stage_requests) == 1
    assert len(port.agent_proposal_writes) == 5
    assert len(port.agent_stage_applications) == 5
    assert port.terminalization_calls == []
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_v2_exact_preparation_completion_failure_terminalizes_and_replays() -> None:
    run_input = _run_input(team_run_id="team-run:exact-preparation-completion-failure")
    port = _PermanentlyFailingExactCompletionPort(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=_exact_preparation_only_search_receipt(run_input),
        execution_lane=LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY,
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-exact-preparation-completion-failure-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-exact-preparation-completion-failure-v3",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert port.completion_attempt_count == 1
    assert len(port.terminalization_calls) == 1
    terminal = port.terminalization_calls[0]
    assert terminal.requested_status is LiveResearchTeamTerminalStatusV2.FAILED
    assert terminal.error_code == "LIVE_RESEARCH_TEAM_WORKFLOW_FAILED"
    assert port._terminal_receipts[run_input.team_run_id].terminal_work_item_count == 9
    assert len(port.search_stage_requests) == 1
    assert len(port.agent_proposal_writes) == 5
    assert port.network_call_count == 0
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_v2_exact_preparation_completion_cancellation_terminalizes_and_replays() -> None:
    run_input = _run_input(team_run_id="team-run:exact-preparation-completion-cancel")
    port = _BlockingExactCompletionPort(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=_exact_preparation_only_search_receipt(run_input),
        execution_lane=LiveResearchExecutionLaneV3.EXACT_PREPARATION_ONLY,
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-exact-preparation-completion-cancel-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-exact-preparation-completion-cancel-v3",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        await asyncio.wait_for(port.completion_entered.wait(), timeout=5)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert len(port.terminalization_calls) == 1
    terminal = port.terminalization_calls[0]
    assert terminal.requested_status is LiveResearchTeamTerminalStatusV2.CANCELLED
    assert terminal.error_code == "LIVE_RESEARCH_TEAM_WORKFLOW_CANCELLED"
    receipt = port._terminal_receipts[run_input.team_run_id]
    assert receipt.final_status.value == "CANCELLED"
    assert receipt.terminal_work_item_count == 9
    assert len(port.search_stage_requests) == 1
    assert len(port.agent_proposal_writes) == 5
    assert port.network_call_count == 0
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


class _PermanentlyFailingAgentInputPort(InMemoryLiveResearchTeamRuntimePortV1):
    async def load_agent_input(self, request: Any) -> Any:
        raise ApplicationError(
            "focused permanent Agent input failure",
            type="FocusedPermanentAgentInputFailure",
            non_retryable=True,
        )


class _PermanentlyFailingExactCompletionPort(InMemoryLiveResearchTeamRuntimePortV1):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.completion_attempt_count = 0

    async def complete_exact_preparation(self, request: Any) -> Any:
        self.completion_attempt_count += 1
        raise ApplicationError(
            "focused permanent exact-preparation completion failure",
            type="LiveResearchExactPreparationCompletionBoundaryViolated",
            non_retryable=True,
        )


class _ResponseLossExactCompletionPort(InMemoryLiveResearchTeamRuntimePortV1):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.completion_attempt_count = 0
        self.completion_commit_count = 0

    async def complete_exact_preparation(self, request: Any) -> Any:
        self.completion_attempt_count += 1
        already_committed = request.run_input.team_run_id in self._results
        result = await super().complete_exact_preparation(request)
        if not already_committed:
            self.completion_commit_count += 1
        if self.completion_attempt_count == 1:
            raise RuntimeError("simulated committed Activity response loss")
        return result


class _BlockingExactCompletionPort(InMemoryLiveResearchTeamRuntimePortV1):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.completion_entered = asyncio.Event()

    async def complete_exact_preparation(self, request: Any) -> Any:
        self.completion_entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.mark.asyncio
async def test_v2_permanent_activity_failure_terminalizes_admitted_run_and_replays() -> None:
    run_input = _run_input(team_run_id="team-run:permanent-role-failure")
    port = _PermanentlyFailingAgentInputPort(
        role_directives=_seven_run_two_defer_directives(run_input)
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-permanent-failure-v2",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-permanent-failure-v2",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert len(port.terminalization_calls) == 1
    terminal_request = port.terminalization_calls[0]
    assert terminal_request.run_input == run_input
    assert terminal_request.requested_status == LiveResearchTeamTerminalStatusV2.FAILED
    assert terminal_request.error_code == "LIVE_RESEARCH_TEAM_WORKFLOW_FAILED"
    assert _scheduled_activity_names(history) == [
        ADMIT_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V1,
        RESOLVE_LIVE_RESEARCH_EXECUTION_LANE_ACTIVITY_V3,
        LOAD_LIVE_RESEARCH_ROLE_INPUT_ACTIVITY_V2,
        TERMINALIZE_LIVE_RESEARCH_TEAM_RUN_ACTIVITY_V2,
    ]
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gate_case", "expected_agent_roles", "expected_model_requests", "blocked"),
    (
        (
            "market-review",
            (
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                LiveResearchTeamRoleV1.MARKET_RESEARCHER,
            ),
            2,
            False,
        ),
        (
            "growth-block",
            (
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                LiveResearchTeamRoleV1.GROWTH_LEAD,
            ),
            3,
            True,
        ),
        (
            "risk-review",
            (
                LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
                LiveResearchTeamRoleV1.MARKET_RESEARCHER,
                LiveResearchTeamRoleV1.GROWTH_LEAD,
                LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                LiveResearchTeamRoleV1.RISK_REVIEWER,
            ),
            5,
            False,
        ),
    ),
)
async def test_v2_application_review_or_block_stops_downstream_agents(
    gate_case: str,
    expected_agent_roles: tuple[LiveResearchTeamRoleV1, ...],
    expected_model_requests: int,
    blocked: bool,
) -> None:
    run_input = _run_input(team_run_id=f"team-run:dynamic-gate:{gate_case}")
    port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input),
        market_research_fit=(
            MarketResearchFitV2.REVIEW
            if gate_case == "market-review"
            else MarketResearchFitV2.PROCEED
        ),
        growth_lead_decision=(
            GrowthLeadDecisionV2.BLOCK
            if gate_case == "growth-block"
            else GrowthLeadDecisionV2.SELECT
        ),
        query_plan_risk_decision=(
            QueryPlanRiskDecisionV2.REVIEW
            if gate_case == "risk-review"
            else QueryPlanRiskDecisionV2.ALLOW
        ),
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-dynamic-gate-v2",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id=f"live-research-team-dynamic-gate-{gate_case}-v2",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert tuple(request.role for request in port.agent_input_requests) == (expected_agent_roles)
    assert result.timeline.model_request_count == expected_model_requests
    assert port.search_stage_requests == []
    first_stopped_ordinal = len(expected_agent_roles)
    stopped_entries = result.timeline.entries[
        first_stopped_ordinal : len(LIVE_RESEARCH_TEAM_ROLE_ORDER_V1) - 2
    ]
    assert stopped_entries
    assert all(
        entry.disposition
        == (LiveResearchRoleDispositionV1.BLOCK if blocked else LiveResearchRoleDispositionV1.DEFER)
        for entry in stopped_entries
    )
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_source_verifier_bridge_fails_closed_without_resolved_v3_input() -> None:
    run_input = _run_input(team_run_id="team-run:source-bridge-deferred")
    port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=_prepared_search_receipt(run_input),
    )
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=port,
            build_id="live-research-team-source-bridge-deferred-v2",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-source-bridge-deferred-v2",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    source_entry = result.timeline.entries[5]
    assert source_entry.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    assert source_entry.disposition == LiveResearchRoleDispositionV1.DEFER
    assert source_entry.reason_codes == ("FETCH_VERIFIED_EVIDENCE_INDEX_NOT_RESOLVED",)
    source_request = next(
        request
        for request in port.agent_input_requests
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    )
    assert source_request.predecessor_artifact_refs == ()
    assert source_request.predecessor_application_refs == ()
    assert source_request.candidate_observation_refs == (_CANDIDATE_REF,)
    assert result.timeline.model_request_count == 6
    assert port.network_call_count == 0
    assert port.external_side_effect_count == 0
    replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_source_verifier_bridge_runs_independent_v3_child_and_hands_off_receipts() -> None:
    run_input = _run_input(
        team_run_id="team-run:source-bridge-ready",
        strict_work_item_refs=True,
    )
    evidence_index = _empty_fetch_verified_evidence_index()
    child_input = _source_verifier_run_input(run_input, evidence_index)
    selected_evidence_receipt = _prepared_search_receipt(run_input).model_copy(
        update={
            "research_provider_call_count": 2,
            "discovery_provider_call_count": 1,
            "source_fetch_attempt_count": 1,
            "source_fetch_verified_document_count": 1,
            "selected_target_rank": 1,
            "candidate_region_scope_status": "UNKNOWN",
            "candidate_identity_status": "UNVERIFIED",
        }
    )
    team_port = InMemoryLiveResearchTeamRuntimePortV1(
        role_directives=_seven_run_two_defer_directives(run_input),
        prepared_search_receipt=selected_evidence_receipt,
        source_verifier_run_input=child_input,
    )
    source_port = InMemorySourceVerifierRuntimePortV3(evidence_indexes=(evidence_index,))
    child_digest = hashlib.sha256(
        (
            f"{run_input.team_run_id}:{child_input.source_verifier_work_item_ref}:"
            f"{child_input.candidate_observation_ref}:{child_input.evidence_index_hash}"
        ).encode()
    ).hexdigest()[:32]
    child_workflow_id = f"source-verifier-child:{child_digest}"
    plugin = runtime.live_research_team_pydantic_ai_plugin_v2()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_research_team_worker_v2(
            environment.client,
            port=team_port,
            build_id="live-research-team-source-bridge-ready-v2",
        ),
        build_source_verifier_worker_v3(
            environment.client,
            port=source_port,
            build_id="source-verifier-bridge-ready-v3",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchTeamRunWorkflowV2.run,
            run_input,
            id="live-research-team-source-bridge-ready-v2",
            task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        )
        result = await handle.result()
        history = await handle.fetch_history()
        child_history = await environment.client.get_workflow_handle(
            child_workflow_id
        ).fetch_history()

    source_entry = result.timeline.entries[5]
    assert source_entry.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    assert source_entry.disposition == LiveResearchRoleDispositionV1.RUN
    assert source_entry.model_request_count == 1
    assert source_entry.artifact_ref is not None
    assert source_entry.application_ref is not None
    assert result.timeline.model_request_count == 7
    assert result.outcome == LiveResearchTeamOutcomeV1.NOOP
    assert result.reason_codes == ("BUYER_EVIDENCE_PROPOSAL_RECORDED_SCOPE_UNCONFIRMED",)
    bridge_request = next(
        request
        for request in team_port.agent_input_requests
        if request.role == LiveResearchTeamRoleV1.SOURCE_VERIFIER
    )
    assert bridge_request.predecessor_artifact_refs == ()
    assert bridge_request.predecessor_application_refs == ()
    assert bridge_request.account_researcher_work_item_ref == (
        child_input.account_researcher_work_item_ref
    )
    assert len(source_port.admission_calls) == 1
    assert len(source_port.evidence_load_calls) == 1
    assert len(source_port.artifact_writes) == 1
    assert len(source_port.application_requests) == 1
    source_artifact = source_port.artifact_writes[0]
    source_application = source_port.application_requests[0]
    assert source_entry.artifact_ref == source_application.artifact_ref
    assert source_artifact.structured_output.source_verifier_work_item_ref == (
        child_input.source_verifier_work_item_ref
    )
    experiment_request = next(
        request
        for request in team_port.agent_input_requests
        if request.role == LiveResearchTeamRoleV1.EXPERIMENT_MANAGER
    )
    assert source_entry.artifact_ref in experiment_request.predecessor_artifact_refs
    assert source_entry.application_ref in experiment_request.predecessor_application_refs
    assert source_port.provider_call_count == 0
    assert source_port.external_side_effect_count == 0
    assert team_port.network_call_count == 0
    assert result.customer_side_effect_count == 0

    assert _scheduled_activity_names(child_history) == [
        ADMIT_SOURCE_VERIFIER_RUN_ACTIVITY_V3,
        LOAD_SOURCE_VERIFIER_EVIDENCE_INDEX_ACTIVITY_V3,
        SOURCE_VERIFIER_MODEL_ACTIVITY_V3,
        PERSIST_SOURCE_VERIFIER_ARTIFACT_ACTIVITY_V3,
        APPLY_SOURCE_VERIFIER_STAGE_ACTIVITY_V3,
    ]
    parent_replay = await Replayer(
        workflows=[LiveResearchTeamRunWorkflowV2],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(history)
    child_replay = await Replayer(
        workflows=[SourceVerifierLiveTeamRunWorkflowV3],
        plugins=[runtime.live_research_team_pydantic_ai_plugin_v2()],
    ).replay_workflow(child_history)
    assert parent_replay.replay_failure is None
    assert child_replay.replay_failure is None
