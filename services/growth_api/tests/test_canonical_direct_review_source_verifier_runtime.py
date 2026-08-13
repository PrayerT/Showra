from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin, TemporalDurability
from pydantic_ai.models.function import FunctionModel
from temporalio.client import WorkflowFailureError
from temporalio.common import VersioningBehavior
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

from growth_runtime.canonical_direct_review_source_verifier_activities import (
    InMemoryCanonicalDirectReviewRuntimePortV1,
)
from growth_runtime.canonical_direct_review_source_verifier_agents import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1,
    _canonical_direct_review_regression_model,
    _regression_status,
    canonical_direct_review_source_verifier_agent_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_model_binding import (
    assert_canonical_direct_review_model_manifest_v1,
    canonical_direct_review_model_manifest_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1,
    FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
    PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_production import (
    CanonicalDirectReviewSourceVerifierProductionError,
    _assert_exact_proposal_write,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime import (
    CANONICAL_DIRECT_REVIEW_RUNTIME_PROFILE_V1,
    build_canonical_direct_review_worker_v1,
    canonical_direct_review_pydantic_ai_plugin_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewAgentInputV1,
    CanonicalDirectReviewAgentPredicateEvidenceV1,
    CanonicalDirectReviewFailureStageV1,
    CanonicalDirectReviewModelUsageV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    canonical_direct_review_predicate_evidence_v1,
    canonical_direct_review_runtime_hash_v1,
)
from growth_runtime.canonical_direct_review_source_verifier_workflows import (
    CanonicalDirectReviewSourceVerifierWorkflowV1,
)
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3,
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierProposalStatusV3,
    SourceVerifierSemanticDecisionSetV3,
    SourceVerifierSemanticPredicateDecisionV3,
)


@pytest.fixture(autouse=True)
def _force_offline_regression_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.delenv("GROWTH_LLM_MODEL", raising=False)
    monkeypatch.delenv("GROWTH_LLM_BASE_URL", raising=False)
    monkeypatch.setattr(
        canonical_direct_review_source_verifier_agent_v1,
        "model",
        FunctionModel(
            _canonical_direct_review_regression_model,
            model_name="showra-growth-canonical-direct-review-regression-v1",
        ),
    )


def _uuid(value: int) -> str:
    return f"00000000-0000-4000-8000-{value:012d}"


def _hash(character: str) -> str:
    return f"sha256:{character * 64}"


def _predicate_evidence(
    *,
    relation_context: str = ("目标企业为本公司主要客户，本公司向目标企业供应粉末冶金内外转子。"),
    related_result_hash: str = "sha256:" + "b" * 64,
) -> tuple[CanonicalDirectReviewAgentPredicateEvidenceV1, ...]:
    return canonical_direct_review_predicate_evidence_v1(
        registry_evidence_snapshot_ref=f"source-evidence-snapshot:{_uuid(24)}",
        registry_evidence_snapshot_hash=_hash("9"),
        identity_bundle_ref=f"legal-entity-identity-evidence-bundle:{_uuid(23)}",
        identity_bundle_hash=_hash("a"),
        registry_status_label="在业",
        registry_legal_name="江苏目标液压股份有限公司",
        issuer_profile_legal_name="江苏目标液压股份有限公司",
        issuer_profile_domain="target-hydraulic.cn",
        identity_domain="target-hydraulic.cn",
        related_entity_observation_ref=(f"related-entity-observation-attempt:{_uuid(21)}"),
        related_entity_result_hash=related_result_hash,
        source_span_ref="text-span:issuer-report-page-3",
        relation_context=relation_context,
    )


def _agent_input(
    *,
    workflow_suffix: str = "success",
    relation_context: str = ("目标企业为本公司主要客户，本公司向目标企业供应粉末冶金内外转子。"),
    related_result_hash: str = "sha256:" + "b" * 64,
) -> CanonicalDirectReviewAgentInputV1:
    model_manifest = canonical_direct_review_model_manifest_v1(require_approved_live_model=False)
    predicates = _predicate_evidence(
        relation_context=relation_context,
        related_result_hash=related_result_hash,
    )
    organization_id = f"organization:{_uuid(1)}"
    candidate_ref = f"search-candidate-observation:{_uuid(11)}"
    search_run_ref = f"search-run:{_uuid(10)}"
    evidence_ref = f"canonical-direct-review-evidence-index:{workflow_suffix}"
    document = {
        "schema_version": "showra.growth.canonical-direct-review-evidence-index.v1",
        "organization_id": organization_id,
        "candidate_observation_ref": candidate_ref,
        "search_run_ref": search_run_ref,
        "predicate_evidence": [item.model_dump(mode="json") for item in predicates],
    }
    return CanonicalDirectReviewAgentInputV1(
        organization_id=organization_id,
        team_run_id=f"team-run:{_uuid(2)}",
        source_verifier_work_item_ref=f"team-work-item:{_uuid(4)}",
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_ref,
        evidence_index_hash=canonical_direct_review_runtime_hash_v1(document),
        prompt_bundle_version=model_manifest.prompt_bundle_version,
        model_bundle_version=model_manifest.bundle_ref,
        predicate_evidence=predicates,
        allowed_reason_codes=tuple(SOURCE_VERIFIER_PROPOSAL_REASON_BY_STATUS_V3.values()),
    )


def _run_input(
    agent_input: CanonicalDirectReviewAgentInputV1,
    *,
    workflow_id: str,
) -> CanonicalDirectReviewSourceVerifierRunInputV1:
    model_manifest = canonical_direct_review_model_manifest_v1(require_approved_live_model=False)
    assert agent_input.model_bundle_version == model_manifest.bundle_ref
    return CanonicalDirectReviewSourceVerifierRunInputV1(
        organization_id=agent_input.organization_id,
        team_id=f"company-growth-team:{_uuid(5)}",
        runtime_binding_id=f"runtime-binding:{_uuid(6)}",
        team_run_id=agent_input.team_run_id,
        account_researcher_work_item_ref=f"team-work-item:{_uuid(3)}",
        source_verifier_work_item_ref=agent_input.source_verifier_work_item_ref,
        workflow_id=workflow_id,
        activation_epoch=7,
        binding_generation=8,
        mandate_ref=f"growth-mandate:{_uuid(7)}:v9",
        mandate_version=9,
        mandate_content_hash="c" * 64,
        study_ref=f"live-shadow-study:{_uuid(8)}",
        search_run_ref=agent_input.search_run_ref,
        search_run_query_hash=_hash("d"),
        candidate_observation_ref=agent_input.candidate_observation_ref,
        candidate_observation_hash=_hash("e"),
        registry_attempt_ref=f"jiangsu-official-registry-attempt:{_uuid(20)}",
        issuer_profile_attempt_ref=f"cninfo-issuer-profile-attempt:{_uuid(22)}",
        identity_bundle_ref=f"legal-entity-identity-evidence-bundle:{_uuid(23)}",
        identity_bundle_hash=_hash("f"),
        registry_evidence_snapshot_ref=f"source-evidence-snapshot:{_uuid(24)}",
        legal_entity_ref=f"legal-entity-identity:{_uuid(25)}",
        source_search_run_ref=f"search-run:{_uuid(12)}",
        source_candidate_observation_ref=(f"search-candidate-observation:{_uuid(13)}"),
        source_fetch_attempt_ref=f"source-fetch-attempt:{_uuid(26)}",
        source_fetch_authority_pin_ref=(f"canonical-source-fetch-v2-authority-pin:{_uuid(27)}"),
        source_evidence_snapshot_ref=f"source-evidence-snapshot:{_uuid(28)}",
        related_entity_observation_ref=(f"related-entity-observation-attempt:{_uuid(21)}"),
        related_target_discovery_attempt_ref=(f"related-target-discovery-attempt:{_uuid(29)}"),
        related_target_discovery_result_hash=_hash("1"),
        related_target_discovery_authority_hash=_hash("2"),
        related_target_discovery_lineage_hash=_hash("3"),
        evidence_index_ref=agent_input.evidence_index_ref,
        evidence_index_hash=agent_input.evidence_index_hash,
        prompt_bundle_version=model_manifest.prompt_bundle_version,
        model_bundle_version=agent_input.model_bundle_version,
        model_manifest=model_manifest,
    )


def _semantic_decisions() -> SourceVerifierSemanticDecisionSetV3:
    return SourceVerifierSemanticDecisionSetV3(
        decisions=tuple(
            SourceVerifierSemanticPredicateDecisionV3(
                predicate=predicate,
                status=(
                    SourceVerifierProposalStatusV3.SUPPORTED
                    if index < 6
                    else SourceVerifierProposalStatusV3.UNKNOWN
                ),
                evidence_ordinals=(0,) if index < 6 else (),
            )
            for index, predicate in enumerate(SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3)
        )
    )


def _proposal_write(
    *,
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    agent_input: CanonicalDirectReviewAgentInputV1,
) -> CanonicalDirectReviewProposalWriteV1:
    body = {
        "run_input": run_input.model_dump(mode="json"),
        "agent_input": agent_input.model_dump(mode="json"),
        "semantic_decisions": _semantic_decisions().model_dump(mode="json"),
        "model_usage": CanonicalDirectReviewModelUsageV1(
            input_tokens=120,
            output_tokens=80,
            total_tokens=200,
        ).model_dump(mode="json"),
        "idempotency_key": "canonical-direct-review:test-proposal",
    }
    return CanonicalDirectReviewProposalWriteV1(
        **body,
        write_hash=canonical_direct_review_runtime_hash_v1(
            {
                "schema_version": (
                    "showra.growth.canonical-direct-review-source-verifier-proposal-write.v1"
                ),
                **body,
            }
        ),
    )


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


class _PersistFailurePort(InMemoryCanonicalDirectReviewRuntimePortV1):
    async def persist_proposal(self, write):
        self.proposal_writes.append(write)
        raise RuntimeError("persist proposal failed")


class _FinalizeFailurePort(InMemoryCanonicalDirectReviewRuntimePortV1):
    async def finalize_run(self, request):
        self.finalize_calls.append(request)
        raise RuntimeError("finalize run failed")


class _FailOnceTerminalPort(InMemoryCanonicalDirectReviewRuntimePortV1):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.failure_attempt_count = 0

    async def fail_run(self, request):
        self.failure_attempt_count += 1
        if self.failure_attempt_count == 1:
            raise RuntimeError("first terminalization attempt failed")
        return await super().fail_run(request)


class _BlockingLoadPort(InMemoryCanonicalDirectReviewRuntimePortV1):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.load_entered = asyncio.Event()

    async def load_agent_input(self, run_input):
        self.load_calls.append(run_input)
        self.load_entered.set()
        await asyncio.Event().wait()
        raise AssertionError("blocking load should be cancelled")


async def _run_expected_failure(
    *,
    workflow_id: str,
    run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    port: InMemoryCanonicalDirectReviewRuntimePortV1,
) -> Any:
    plugin = canonical_direct_review_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        build_canonical_direct_review_worker_v1(
            environment.client,
            port=port,
            build_id=f"{workflow_id}-build",
        ),
    ):
        handle = await environment.client.start_workflow(
            CanonicalDirectReviewSourceVerifierWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        return await handle.fetch_history()


@pytest.mark.asyncio
async def test_one_model_request_zero_tools_replay_and_zero_side_effects() -> None:
    workflow_id = "canonical-direct-review-runtime-success-v1"
    agent_input = _agent_input()
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = InMemoryCanonicalDirectReviewRuntimePortV1(agent_inputs=(agent_input,))
    plugin = canonical_direct_review_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        build_canonical_direct_review_worker_v1(
            environment.client,
            port=port,
            build_id="canonical-direct-review-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            CanonicalDirectReviewSourceVerifierWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.status == "PROPOSAL_RECORDED"
    assert result.model_usage.requests == 1
    assert result.model_usage.tool_calls == 0
    assert result.provider_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert len(port.proposal_writes) == 1
    decisions = port.proposal_writes[0].semantic_decisions.decisions
    assert all(
        decision.status is SourceVerifierProposalStatusV3.SUPPORTED for decision in decisions[:6]
    )
    assert all(
        decision.status is SourceVerifierProposalStatusV3.UNKNOWN
        and decision.evidence_ordinals == ()
        for decision in decisions[6:]
    )
    assert _scheduled_activity_names(history) == [
        LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1,
        PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
        FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    ]
    replay = await Replayer(
        workflows=[CanonicalDirectReviewSourceVerifierWorkflowV1],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None
    assert port.provider_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0


@pytest.mark.asyncio
async def test_missing_committed_input_terminalizes_failure_before_model() -> None:
    workflow_id = "canonical-direct-review-runtime-load-failure-v1"
    agent_input = _agent_input(workflow_suffix="missing")
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = InMemoryCanonicalDirectReviewRuntimePortV1(agent_inputs=())
    history = await _run_expected_failure(
        workflow_id=workflow_id,
        run_input=run_input,
        port=port,
    )

    names = _scheduled_activity_names(history)
    assert names == [
        LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
        FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    ]
    assert port.proposal_writes == []
    assert port.finalize_calls == []
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is CanonicalDirectReviewFailureStageV1.LOAD_AGENT_INPUT
    assert port.provider_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    replay = await Replayer(
        workflows=[CanonicalDirectReviewSourceVerifierWorkflowV1],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("port_type", "expected_stage", "expected_last_activity"),
    [
        (
            _PersistFailurePort,
            CanonicalDirectReviewFailureStageV1.PERSIST_PROPOSAL,
            FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
        ),
        (
            _FinalizeFailurePort,
            CanonicalDirectReviewFailureStageV1.FINALIZE_RUN,
            FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
        ),
    ],
)
async def test_persist_and_finalize_failures_are_terminal(
    port_type: type[InMemoryCanonicalDirectReviewRuntimePortV1],
    expected_stage: CanonicalDirectReviewFailureStageV1,
    expected_last_activity: str,
) -> None:
    workflow_id = f"canonical-direct-review-{expected_stage.value.casefold()}-v1"
    agent_input = _agent_input(workflow_suffix=expected_stage.value.casefold())
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = port_type(agent_inputs=(agent_input,))
    history = await _run_expected_failure(
        workflow_id=workflow_id,
        run_input=run_input,
        port=port,
    )

    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is expected_stage
    assert port.failure_calls[0].terminal_status == "FAILED"
    assert _scheduled_activity_names(history)[-1] == expected_last_activity
    assert port.provider_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0


@pytest.mark.asyncio
async def test_model_failure_is_terminal_before_any_proposal_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_id = "canonical-direct-review-model-failure-v1"
    agent_input = _agent_input(workflow_suffix="model-failure")
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = InMemoryCanonicalDirectReviewRuntimePortV1(agent_inputs=(agent_input,))

    def fail_model(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise RuntimeError("model request failed")

    durability = next(
        capability
        for capability in (
            canonical_direct_review_source_verifier_agent_v1._root_capability.capabilities
        )
        if isinstance(capability, TemporalDurability)
    )
    monkeypatch.setattr(durability._models_by_id["default"], "function", fail_model)
    history = await _run_expected_failure(
        workflow_id=workflow_id,
        run_input=run_input,
        port=port,
    )

    assert port.proposal_writes == []
    assert port.finalize_calls == []
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is CanonicalDirectReviewFailureStageV1.SOURCE_VERIFIER_MODEL
    assert _scheduled_activity_names(history) == [
        LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
        CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1,
        FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    ]


@pytest.mark.asyncio
async def test_failure_activity_retries_once_then_terminalizes() -> None:
    workflow_id = "canonical-direct-review-terminalization-retry-v1"
    agent_input = _agent_input(workflow_suffix="terminalization-retry")
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = _FailOnceTerminalPort(agent_inputs=())
    history = await _run_expected_failure(
        workflow_id=workflow_id,
        run_input=run_input,
        port=port,
    )

    assert port.failure_attempt_count == 2
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is CanonicalDirectReviewFailureStageV1.LOAD_AGENT_INPUT
    assert _scheduled_activity_names(history) == [
        LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
        FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    ]


@pytest.mark.asyncio
async def test_temporal_cancellation_is_shielded_and_terminalized() -> None:
    workflow_id = "canonical-direct-review-cancelled-v1"
    agent_input = _agent_input(workflow_suffix="cancelled")
    run_input = _run_input(agent_input, workflow_id=workflow_id)
    port = _BlockingLoadPort(agent_inputs=(agent_input,))
    plugin = canonical_direct_review_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        build_canonical_direct_review_worker_v1(
            environment.client,
            port=port,
            build_id="canonical-direct-review-cancel-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            CanonicalDirectReviewSourceVerifierWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_TASK_QUEUE_V1,
        )
        await asyncio.wait_for(port.load_entered.wait(), timeout=5)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert port.proposal_writes == []
    assert port.finalize_calls == []
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is CanonicalDirectReviewFailureStageV1.WORKFLOW_CANCELLED
    assert port.failure_calls[0].terminal_status == "CANCELLED"
    assert FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1 in _scheduled_activity_names(history)


def test_agent_input_is_status_free_and_runtime_registry_has_no_business_capabilities() -> None:
    agent_input = _agent_input()
    document = agent_input.model_dump(mode="json")
    assert all("status" not in item for item in document["predicate_evidence"])
    assert all(len(item.evidence) == 1 for item in agent_input.predicate_evidence[:6])
    assert all(item.evidence == () for item in agent_input.predicate_evidence[6:])

    profile = CANONICAL_DIRECT_REVIEW_RUNTIME_PROFILE_V1
    assert profile.workflow_name == CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1
    assert profile.search_provider_names == ()
    assert profile.source_fetch_provider_names == ()
    assert profile.target_discovery_provider_names == ()
    assert profile.page_provider_names == ()
    assert profile.channel_provider_names == ()
    assert profile.send_provider_names == ()
    assert profile.tool_names == ()
    assert profile.model_request_limit == 1
    assert profile.qualification_grants_enabled is False
    assert profile.page_grants_enabled is False
    assert profile.delivery_grants_enabled is False
    assert profile.customer_side_effects_enabled is False


def test_exact_model_manifest_freezes_provider_model_prompt_policy_and_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offline = canonical_direct_review_model_manifest_v1(require_approved_live_model=False)
    assert offline.provider == "offline"
    assert offline.model_name == "showra-growth-canonical-direct-review-regression-v1"
    assert offline.model_request_limit == 1
    assert offline.tool_call_limit == 0
    assert offline.bundle_ref.endswith(offline.manifest_hash.removeprefix("sha256:"))
    assert_canonical_direct_review_model_manifest_v1(
        offline,
        require_approved_live_model=False,
    )

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-max")
    monkeypatch.setenv(
        "GROWTH_LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1/",
    )
    live = canonical_direct_review_model_manifest_v1(require_approved_live_model=True)
    assert live.provider == "dashscope"
    assert live.model_name == "qwen-max"
    assert live.bundle_ref != offline.bundle_ref
    with pytest.raises(RuntimeError, match="MODEL_MANIFEST_DRIFT"):
        assert_canonical_direct_review_model_manifest_v1(
            offline,
            require_approved_live_model=False,
        )


def test_worker_builder_cannot_bypass_imported_model_manifest_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-plus")
    monkeypatch.setenv(
        "GROWTH_LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    with pytest.raises(RuntimeError, match="MODEL_INSTANCE_DRIFT"):
        build_canonical_direct_review_worker_v1(
            object(),  # type: ignore[arg-type]
            port=InMemoryCanonicalDirectReviewRuntimePortV1(agent_inputs=()),
        )


@pytest.mark.parametrize(
    ("context", "expected"),
    [
        (
            "目标企业为本公司客户。",
            ("SUPPORTED", "SUPPORTED", "UNKNOWN"),
        ),
        (
            "目标企业与本公司均参加行业展会。",
            ("UNKNOWN", "UNKNOWN", "UNKNOWN"),
        ),
    ],
)
def test_raw_context_cannot_promote_unsupported_direct_predicates(
    context: str,
    expected: tuple[str, str, str],
) -> None:
    evidence = _predicate_evidence(relation_context=context)
    direct_rows = evidence[3:6]
    assert all(row.evidence[0].excerpt_text == context for row in direct_rows)
    assert all(
        marker not in row.evidence[0].excerpt_text.casefold()
        for marker in (
            "direct customer",
            "one-hop downstream",
            "purchases from disclosed supplier",
            "直接客户；",
            "一级下游；",
            "向披露供应商采购；",
        )
        for row in direct_rows
    )
    actual = tuple(
        _regression_status(
            row.predicate.value,
            [item.excerpt_text for item in row.evidence],
        )
        for row in direct_rows
    )
    assert actual == expected


def test_identity_evidence_ref_and_hash_object_kinds_cannot_be_mixed() -> None:
    original = _agent_input()
    rows = list(original.predicate_evidence)
    registry_evidence = (
        rows[0]
        .evidence[0]
        .model_copy(
            update={
                "receipt_ref": f"legal-entity-identity-evidence-bundle:{_uuid(23)}",
            }
        )
    )
    rows[0] = rows[0].model_copy(update={"evidence": (registry_evidence,)})
    document = {
        "schema_version": "showra.growth.canonical-direct-review-evidence-index.v1",
        "organization_id": original.organization_id,
        "candidate_observation_ref": original.candidate_observation_ref,
        "search_run_ref": original.search_run_ref,
        "predicate_evidence": [item.model_dump(mode="json") for item in rows],
    }
    with pytest.raises(ValueError, match="ref/hash object kind"):
        CanonicalDirectReviewAgentInputV1(
            **original.model_dump(
                mode="json",
                exclude={"predicate_evidence", "evidence_index_hash"},
            ),
            predicate_evidence=tuple(rows),
            evidence_index_hash=canonical_direct_review_runtime_hash_v1(document),
        )


def test_sink_rejects_excerpt_receipt_and_index_drift_before_domain_write() -> None:
    expected_agent = _agent_input()
    expected_run = _run_input(
        expected_agent,
        workflow_id="canonical-direct-review-write-fence-v1",
    )
    valid = _proposal_write(run_input=expected_run, agent_input=expected_agent)
    _assert_exact_proposal_write(
        proposal_write=valid,
        expected_run_input=expected_run,
        expected_agent_input=expected_agent,
    )

    excerpt_drift = _agent_input(relation_context="目标企业与来源发行人同时参加行业展会。")
    receipt_drift = _agent_input(related_result_hash=_hash("7"))
    for drifted_agent in (excerpt_drift, receipt_drift):
        drifted_run = expected_run.model_copy(
            update={"evidence_index_hash": drifted_agent.evidence_index_hash}
        )
        drifted_write = _proposal_write(
            run_input=drifted_run,
            agent_input=drifted_agent,
        )
        with pytest.raises(
            CanonicalDirectReviewSourceVerifierProductionError,
            match="DIRECT_REVIEW_PRODUCTION_AGENT_INPUT_MISMATCH",
        ):
            _assert_exact_proposal_write(
                proposal_write=drifted_write,
                expected_run_input=expected_run,
                expected_agent_input=expected_agent,
            )

    forged_hash = _hash("8")
    forged_agent = expected_agent.model_copy(update={"evidence_index_hash": forged_hash})
    forged_run = expected_run.model_copy(update={"evidence_index_hash": forged_hash})
    with pytest.raises(ValueError, match="evidence-index hash"):
        _proposal_write(run_input=forged_run, agent_input=forged_agent)


def test_workflow_definition_is_additive_and_pinned() -> None:
    from temporalio import workflow

    definition = workflow._Definition.must_from_class(CanonicalDirectReviewSourceVerifierWorkflowV1)
    assert definition.name == CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_WORKFLOW_V1
    assert definition.versioning_behavior == VersioningBehavior.PINNED
