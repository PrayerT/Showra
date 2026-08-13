from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy

from growth_runtime import live_research_discovery_round_workflows as workflow_module
from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
    LiveResearchDiscoveryRoundSourceVerifierPlanV2,
    assert_live_research_discovery_source_verifier_result_v2,
)
from growth_runtime.live_research_discovery_round_names import (
    CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2,
    EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
    TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2,
    live_research_round_source_verifier_child_workflow_id_v2,
)
from growth_runtime.live_research_discovery_round_workflows import (
    LiveResearchDiscoveryRoundWorkflowV2,
)
from growth_runtime.live_research_round_planning import (
    LiveResearchSourceVerifierTerminalV2,
)
from growth_runtime.source_verifier_contracts import (
    SourceVerifierApplicationStatusV3,
    SourceVerifierRunInputV3,
    SourceVerifierRunResultV3,
)

pytestmark = pytest.mark.asyncio


def _run_input() -> LiveResearchDiscoveryRoundRunInputV2:
    return LiveResearchDiscoveryRoundRunInputV2.model_construct(
        organization_id="organization:workflow-orchestration",
        team_run_id="team-run:00000000-0000-4000-8000-000000000001",
        execution_mode="LIVE",
        execution_profile="LIVE_SHADOW",
        round_plan=SimpleNamespace(round_number=2),
        limits=SimpleNamespace(
            persistence_activity_attempts=3,
            network_activity_attempts=1,
            max_proposal_model_requests=0,
            max_customer_side_effects=0,
            max_external_writes=0,
        ),
    )


def _plan(run_input: LiveResearchDiscoveryRoundRunInputV2, ordinal: int):
    child_input = SourceVerifierRunInputV3.model_construct(
        organization_id=run_input.organization_id,
        team_id="company-growth-team:workflow-orchestration",
        runtime_binding_id="runtime-binding:workflow-orchestration",
        team_run_id=run_input.team_run_id,
        activation_epoch=2,
        binding_generation=3,
        execution_mode="LIVE",
        execution_profile="LIVE_SOURCE_VERIFICATION",
        mandate_ref="growth-mandate:workflow-orchestration:v4",
        mandate_version=4,
        mandate_content_hash="a" * 64,
        study_ref="official-round-verification:workflow",
        candidate_observation_ref=(
            f"search-candidate-observation:00000000-0000-4000-8000-{ordinal:012d}"
        ),
        search_run_ref="search-run:00000000-0000-4000-8000-000000000099",
        account_researcher_work_item_ref=("team-work-item:00000000-0000-4000-8000-000000000098"),
        source_verifier_work_item_ref=(
            f"team-work-item:00000000-0000-4000-8000-{ordinal + 90:012d}"
        ),
        evidence_index_ref=f"source-verifier-evidence-index:workflow-{ordinal}",
        evidence_index_hash=str(ordinal) * 64,
        source_policy_set_ref="source-policy-set:workflow",
        source_policy_set_hash="b" * 64,
        prompt_bundle_version="source-verifier-prompts-v3",
        model_bundle_version="source-verifier-model:workflow",
        limits=SimpleNamespace(deadline_seconds=120),
    )
    return LiveResearchDiscoveryRoundSourceVerifierPlanV2.model_construct(
        issuer_key_ref=f"cninfo-unverified-issuer:workflow-{ordinal}",
        evidence_index_ref=child_input.evidence_index_ref,
        evidence_index_hash=child_input.evidence_index_hash,
        run_input=child_input,
        run_input_ref=f"source-verifier-run-input:workflow-{ordinal}",
        run_input_hash=str(ordinal + 2) * 64,
        plan_ref=f"round-source-verifier-plan:workflow-{ordinal}",
        plan_hash=f"sha256:{str(ordinal + 4) * 64}",
    )


def _claim(plan):
    return LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_construct(
        organization_id="organization:workflow-orchestration",
        team_run_id=plan.run_input.team_run_id,
        issuer_key_ref=plan.issuer_key_ref,
        plan_ref=plan.plan_ref,
        plan_hash=plan.plan_hash,
        state="BEGUN",
        model_request_limit=1,
        claim_ref=f"round-source-verifier-claim:{plan.issuer_key_ref}",
        claim_hash=f"sha256:{'9' * 64}",
    )


def _successful_child(plan):
    child_input = plan.run_input
    artifact = SimpleNamespace(
        organization_id=child_input.organization_id,
        team_run_id=child_input.team_run_id,
        source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
        candidate_observation_ref=child_input.candidate_observation_ref,
        artifact_ref="agent-artifact:workflow",
        content_hash="c" * 64,
        persisted=True,
        domain_write_count=0,
        external_side_effect_count=0,
    )
    return SourceVerifierRunResultV3.model_construct(
        organization_id=child_input.organization_id,
        team_id=child_input.team_id,
        runtime_binding_id=child_input.runtime_binding_id,
        team_run_id=child_input.team_run_id,
        activation_epoch=child_input.activation_epoch,
        binding_generation=child_input.binding_generation,
        execution_mode=child_input.execution_mode,
        execution_profile=child_input.execution_profile,
        candidate_observation_ref=child_input.candidate_observation_ref,
        evidence_index_ref=plan.evidence_index_ref,
        evidence_index_hash=plan.evidence_index_hash,
        prompt_bundle_version=child_input.prompt_bundle_version,
        model_bundle_version=child_input.model_bundle_version,
        admission=SimpleNamespace(
            organization_id=child_input.organization_id,
            team_id=child_input.team_id,
            runtime_binding_id=child_input.runtime_binding_id,
            team_run_id=child_input.team_run_id,
            activation_epoch=child_input.activation_epoch,
            binding_generation=child_input.binding_generation,
            mandate_ref=child_input.mandate_ref,
            mandate_version=child_input.mandate_version,
            mandate_content_hash=child_input.mandate_content_hash,
            study_ref=child_input.study_ref,
            candidate_observation_ref=child_input.candidate_observation_ref,
            search_run_ref=child_input.search_run_ref,
            account_researcher_work_item_ref=(child_input.account_researcher_work_item_ref),
            source_verifier_work_item_ref=child_input.source_verifier_work_item_ref,
            evidence_index_ref=child_input.evidence_index_ref,
            evidence_index_hash=child_input.evidence_index_hash,
            source_policy_set_ref=child_input.source_policy_set_ref,
            source_policy_set_hash=child_input.source_policy_set_hash,
            prompt_bundle_version=child_input.prompt_bundle_version,
            model_bundle_version=child_input.model_bundle_version,
            admitted=True,
            provider_call_count=0,
            external_side_effect_count=0,
        ),
        artifact_ref=artifact,
        application_receipt=SimpleNamespace(
            organization_id=child_input.organization_id,
            team_run_id=child_input.team_run_id,
            candidate_observation_ref=child_input.candidate_observation_ref,
            artifact_ref=artifact.artifact_ref,
            artifact_content_hash=artifact.content_hash,
            application_ref="artifact-application:workflow",
            status=SourceVerifierApplicationStatusV3.PROPOSAL_RECORDED,
            proposal_application_recorded=True,
            qualification_grant_count=0,
            domain_write_count=0,
            external_side_effect_count=0,
        ),
        usage=SimpleNamespace(requests=1, tool_calls=0),
        provider_call_count=0,
        external_side_effect_count=0,
    )


async def test_two_plans_settle_serially_unknown_then_success_before_finalize(
    monkeypatch,
) -> None:
    run_input = _run_input()
    plans = (_plan(run_input, 1), _plan(run_input, 2))
    batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_construct(
        team_run_id=run_input.team_run_id,
        source_verifier_plans=plans,
    )
    claims = {plan.issuer_key_ref: _claim(plan) for plan in plans}
    events: list[tuple[str, object]] = []
    child_options: list[dict[str, object]] = []

    async def execute_activity(name, argument, **_kwargs):
        events.append((name, argument))
        if name == EXECUTE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2:
            return batch
        if name == CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2:
            return claims[argument.issuer_key_ref]
        if name == RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2:
            return LiveResearchSourceVerifierTerminalV2.model_construct(
                issuer_key_ref=argument.plan.issuer_key_ref,
                state=argument.state,
            )
        if name == FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2:
            assert tuple(item.issuer_key_ref for item in argument.source_verifier_terminals) == (
                plans[0].issuer_key_ref,
                plans[1].issuer_key_ref,
            )
            return LiveResearchDiscoveryRoundResultV2.model_construct(
                result_ref="discovery-round-result:workflow",
            )
        if name == TERMINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2:
            raise AssertionError("a fully settled round must not use the failure path")
        raise AssertionError(f"unexpected activity {name}")

    async def execute_child(_workflow, child_input, **kwargs):
        child_options.append(kwargs)
        events.append(("child", child_input.candidate_observation_ref))
        if len(child_options) == 1:
            raise RuntimeError("first child outcome is unknown")
        return _successful_child(plans[1])

    monkeypatch.setattr(workflow_module.workflow, "execute_activity", execute_activity)
    monkeypatch.setattr(
        workflow_module.workflow,
        "execute_child_workflow",
        execute_child,
    )
    monkeypatch.setattr(
        workflow_module,
        "LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2",
        lambda **values: SimpleNamespace(**values),
    )
    monkeypatch.setattr(
        workflow_module,
        "LiveResearchDiscoveryRoundFinalizeRequestV2",
        lambda **values: SimpleNamespace(**values),
    )

    result = await LiveResearchDiscoveryRoundWorkflowV2().run(run_input)

    assert result.result_ref == "discovery-round-result:workflow"
    record_requests = [
        argument
        for name, argument in events
        if name == RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2
    ]
    assert [item.state for item in record_requests] == ["UNKNOWN", "SUCCEEDED"]
    assert events.index(("child", plans[1].run_input.candidate_observation_ref)) > events.index(
        (
            RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2,
            record_requests[0],
        )
    )
    assert events[-1][0] == FINALIZE_LIVE_RESEARCH_DISCOVERY_ROUND_ACTIVITY_V2
    assert [item["id"] for item in child_options] == [
        live_research_round_source_verifier_child_workflow_id_v2(
            team_run_id=plan.run_input.team_run_id,
            issuer_key_ref=plan.issuer_key_ref,
            evidence_index_hash=plan.run_input.evidence_index_hash,
        )
        for plan in plans
    ]
    assert all(
        item["id_reuse_policy"] is WorkflowIDReusePolicy.REJECT_DUPLICATE for item in child_options
    )


async def test_source_verifier_cancellation_propagates_without_terminal_record(
    monkeypatch,
) -> None:
    run_input = _run_input()
    plan = _plan(run_input, 1)
    recorded = False

    async def execute_activity(name, argument, **_kwargs):
        nonlocal recorded
        if name == CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2:
            return _claim(argument)
        if name == RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2:
            recorded = True
        raise AssertionError(f"unexpected activity {name}")

    async def cancelled_child(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(workflow_module.workflow, "execute_activity", execute_activity)
    monkeypatch.setattr(
        workflow_module.workflow,
        "execute_child_workflow",
        cancelled_child,
    )

    with pytest.raises(asyncio.CancelledError):
        await LiveResearchDiscoveryRoundWorkflowV2._run_source_verifier(
            plan,
            persistence_retry=RetryPolicy(maximum_attempts=3),
        )
    assert recorded is False


@pytest.mark.parametrize("tamper", ["root-scope", "artifact-application"])
async def test_tampered_source_verifier_child_is_settled_unknown(
    monkeypatch,
    tamper: str,
) -> None:
    plan = _plan(_run_input(), 1)
    child_result = _successful_child(plan)
    if tamper == "root-scope":
        child_result = child_result.model_copy(
            update={"team_id": "company-growth-team:crossed-scope"}
        )
    else:
        child_result.application_receipt.artifact_content_hash = "d" * 64
    recorded = None

    async def execute_activity(name, argument, **_kwargs):
        nonlocal recorded
        if name == CLAIM_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_ACTIVITY_V2:
            return _claim(argument)
        if name == RECORD_LIVE_RESEARCH_ROUND_SOURCE_VERIFIER_TERMINAL_ACTIVITY_V2:
            recorded = argument
            return LiveResearchSourceVerifierTerminalV2.model_construct(
                issuer_key_ref=plan.issuer_key_ref,
                state=argument.state,
            )
        raise AssertionError(f"unexpected activity {name}")

    async def execute_child(*_args, **_kwargs):
        return child_result

    monkeypatch.setattr(workflow_module.workflow, "execute_activity", execute_activity)
    monkeypatch.setattr(
        workflow_module.workflow,
        "execute_child_workflow",
        execute_child,
    )
    monkeypatch.setattr(
        workflow_module,
        "LiveResearchDiscoveryRoundSourceVerifierTerminalRequestV2",
        lambda **values: SimpleNamespace(**values),
    )

    terminal = await LiveResearchDiscoveryRoundWorkflowV2._run_source_verifier(
        plan,
        persistence_retry=RetryPolicy(maximum_attempts=3),
    )

    assert terminal.state == "UNKNOWN"
    assert recorded.state == "UNKNOWN"
    assert recorded.source_verifier_result is None
    assert recorded.failure_code == "SOURCE_VERIFIER_CHILD_OUTCOME_UNKNOWN"
    with pytest.raises(ValueError):
        assert_live_research_discovery_source_verifier_result_v2(
            plan=plan,
            result=child_result,
        )
