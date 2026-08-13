from __future__ import annotations

from typing import Any

import pytest
from pydantic_ai import models
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio import workflow
from temporalio.client import WorkflowFailureError
from temporalio.common import VersioningBehavior
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

import growth_runtime.live_page_content_runtime as runtime
from growth_runtime.controlled_private_page_content_agents import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
)
from growth_runtime.controlled_private_page_content_names import (
    FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
)
from growth_runtime.controlled_private_page_content_workflows import (
    ControlledPrivatePageContentWorkflowV1,
)
from growth_runtime.live_page_content_activities import (
    InMemoryLivePageContentRuntimePortV1,
    LivePageContentRuntimeActivitiesV1,
)
from growth_runtime.live_page_content_agents import (
    LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    LIVE_PAGE_CONTENT_SPECIALIST_MODEL_ACTIVITY_V1,
)
from growth_runtime.live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    ContentResearchInputV1,
    LandingCTACapabilityCodeV1,
    LandingCTAIntentV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
    UnknownDisclosureV1,
)
from growth_runtime.live_page_content_names import (
    FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LIVE_PAGE_CONTENT_DEPLOYMENT_NAME_V1,
    LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
    LIVE_PAGE_CONTENT_WORKFLOW_V1,
    LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
    PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
)
from growth_runtime.live_page_content_runtime_contracts import (
    LivePageContentFailureStageV1,
    LivePageContentMaterializationRequestV1,
    LivePageContentRunInputV1,
)
from growth_runtime.live_page_content_workflows import LivePageContentWorkflowV1
from growth_runtime.live_research_agent_contracts import LiveResearchAgentLineageV2

_WORKFLOW_ID = "live-page-content-workflow:ready-test"


def _run_input(*, workflow_id: str = _WORKFLOW_ID) -> LivePageContentRunInputV1:
    return LivePageContentRunInputV1(
        organization_id="organization:page-content-tests",
        team_id="company-growth-team:page-content-tests",
        runtime_binding_id="runtime-binding:page-content-tests",
        team_run_id="team-run:page-content-tests",
        work_item_ref="team-work-item:page-content-tests",
        workflow_id=workflow_id,
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:page-content-tests",
        mandate_version=4,
        mandate_content_hash="a" * 64,
        journey_ref="journey:page-content-tests",
        journey_version=5,
        journey_content_hash="b" * 64,
        qualification_snapshot_ref="qualification-snapshot:page-content-tests",
        qualification_snapshot_hash="c" * 64,
        catalog_product_ref="catalog-product:precision-rotor",
        product_snapshot_ref="product-snapshot:precision-rotor-v8",
        product_snapshot_hash="d" * 64,
        promotion_assessment_ref="promotion-assessment:precision-rotor-v4",
        promotion_assessment_hash="e" * 64,
        model_bundle_version="live-page-content-regression-model-v1",
        page_validity_days=14,
    )


def _research_input(run_input: LivePageContentRunInputV1) -> ContentResearchInputV1:
    return ContentResearchInputV1(
        lineage=LiveResearchAgentLineageV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            work_item_ref=run_input.work_item_ref,
            mandate_ref=run_input.mandate_ref,
            mandate_content_hash=run_input.mandate_content_hash,
            subject_ref=run_input.journey_ref,
            subject_content_hash=run_input.journey_content_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            toolset_version=run_input.toolset_version,
            policy_bundle_version=run_input.policy_bundle_version,
        ),
        journey_ref=run_input.journey_ref,
        journey_version=run_input.journey_version,
        journey_content_hash=run_input.journey_content_hash,
        qualification_snapshot_ref=run_input.qualification_snapshot_ref,
        qualification_snapshot_hash=run_input.qualification_snapshot_hash,
        recipient_legal_name="Verified Pump Manufacturer Ltd",
        recipient_account_type="industrial pump manufacturer",
        recipient_region="CN-ZJ",
        verified_account_facts=("Registration status is active",),
        supported_account_inferences=("May source precision pump components",),
        account_evidence_refs=("account-evidence:identity",),
        catalog_product_ref=run_input.catalog_product_ref,
        product_snapshot_ref=run_input.product_snapshot_ref,
        product_snapshot_hash=run_input.product_snapshot_hash,
        promotion_assessment_ref=run_input.promotion_assessment_ref,
        promotion_assessment_hash=run_input.promotion_assessment_hash,
        product_name="precision powder-metal rotor",
        product_category="industrial pump component",
        verified_product_facts=("Powder-metal rotor family is listed",),
        supported_product_inferences=("May fit compact oil pump assemblies",),
        technical_constraint_facts=("Final geometry requires drawing review",),
        commercial_constraint_codes=("MOQ_REQUIRES_CONFIRMATION",),
        capacity_status=ProductCapacityStatusV1.VERIFIED_CONSTRAINED,
        certification_facts=("Quality certification scope is recorded",),
        verified_application_facts=("Buyer manufactures industrial oil pumps",),
        supported_application_inferences=("Compact pump application may fit",),
        approved_claims=(
            ApprovedLandingClaimProjectionV1(
                ordinal=1,
                claim_ref="claim:precision-rotor-process",
                claim_content_hash="1" * 64,
                text="Supports powder-metal rotor manufacturing review",
                evidence_refs=("product-evidence:process",),
            ),
            ApprovedLandingClaimProjectionV1(
                ordinal=2,
                claim_ref="claim:precision-rotor-dfm",
                claim_content_hash="2" * 64,
                text="Drawing-based DFM review is available",
                evidence_refs=("product-evidence:dfm",),
            ),
        ),
        unknown_codes=("FINAL_TOLERANCE_UNKNOWN",),
        risk_codes=("CAPACITY_CONFIRMATION_REQUIRED",),
        allowed_page_emphases=(PageEmphasisV1.DFM_REVIEW,),
        allowed_cta_intents=(LandingCTAIntentV1.DRAWING_REVIEW,),
        allowed_cta_capability_codes=(LandingCTACapabilityCodeV1.DRAWING_REVIEW_SUPPORTED,),
        allowed_unknown_disclosures=(UnknownDisclosureV1.EXPLICIT_BOTH,),
    )


def _scheduled_activity_events(history: Any) -> list[Any]:
    return [
        event.activity_task_scheduled_event_attributes
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def _run_once(
    *,
    workflow_id: str,
    run_input: LivePageContentRunInputV1,
    port: InMemoryLivePageContentRuntimePortV1,
) -> tuple[Any, Any]:
    plugin = runtime.live_page_content_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_page_content_worker_v1(
            environment.client,
            port=port,
            build_id="live-page-content-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LivePageContentWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
        )
        result = await handle.result()
        history = await handle.fetch_history()
    return result, history


@pytest.mark.asyncio
async def test_private_page_pipeline_is_one_model_request_zero_send_and_replayable() -> None:
    run_input = _run_input()
    port = InMemoryLivePageContentRuntimePortV1(research_inputs=(_research_input(run_input),))

    result, history = await _run_once(
        workflow_id=_WORKFLOW_ID,
        run_input=run_input,
        port=port,
    )

    assert result.status == "PRIVATE_PAGE_READY"
    assert result.materialization_receipt.private_access is True
    assert result.materialization_receipt.public_access is False
    assert result.provider_call_count == 3
    assert result.external_write_count == 1
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert result.model_usage.requests == 1
    assert result.model_usage.tool_calls == 0
    assert len(port.load_calls) == 1
    assert len(port.proposal_writes) == 1
    assert len(port.materialization_requests) == 1
    assert len(port.finalization_calls) == 1
    assert port.materialization_requests[0].template_version == run_input.template_version
    assert port.materialization_requests[0].action_version == run_input.page_action_version
    assert port.search_provider_call_count == 0
    assert port.channel_provider_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0

    durable_proposal = port.proposal_writes[0].proposal.model_dump(mode="json")
    assert "verified_product_facts" not in durable_proposal
    assert "product_name" not in durable_proposal
    scheduled = _scheduled_activity_events(history)
    assert [event.activity_type.name for event in scheduled] == [
        LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
        LIVE_PAGE_CONTENT_SPECIALIST_MODEL_ACTIVITY_V1,
        PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
        MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
        FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    ]
    page_activity = next(
        event
        for event in scheduled
        if event.activity_type.name == MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1
    )
    assert page_activity.retry_policy.maximum_attempts == 3

    replay = await Replayer(
        workflows=[LivePageContentWorkflowV1],
        plugins=[PydanticAIPlugin()],
    ).replay_workflow(history)
    assert replay.replay_failure is None


@pytest.mark.asyncio
async def test_load_activity_rejects_research_input_scope_drift() -> None:
    run_input = _run_input()

    class DriftedInputPort(InMemoryLivePageContentRuntimePortV1):
        async def load_content_research_input(
            self,
            loaded_run: LivePageContentRunInputV1,
        ) -> ContentResearchInputV1:
            loaded = await super().load_content_research_input(loaded_run)
            return loaded.model_copy(update={"journey_content_hash": "f" * 64})

    activities = LivePageContentRuntimeActivitiesV1(
        DriftedInputPort(research_inputs=(_research_input(run_input),))
    )

    with pytest.raises(ApplicationError) as exc_info:
        await activities.load_content_research_input(run_input)

    assert exc_info.value.type == "LivePageContentInputBoundaryViolated"


@pytest.mark.asyncio
async def test_materialization_activity_has_bounded_temporal_retries() -> None:
    run_input = _run_input(workflow_id="live-page-content-workflow:page-failure")

    class FailingPagePort(InMemoryLivePageContentRuntimePortV1):
        async def materialize_live_page_content(
            self,
            request: LivePageContentMaterializationRequestV1,
        ):
            self.materialization_requests.append(request)
            raise RuntimeError("synthetic private-page failure")

    port = FailingPagePort(research_inputs=(_research_input(run_input),))
    plugin = runtime.live_page_content_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_page_content_worker_v1(
            environment.client,
            port=port,
            build_id="live-page-content-page-failure-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LivePageContentWorkflowV1.run,
            run_input,
            id=run_input.workflow_id,
            task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert len(port.materialization_requests) == 3
    scheduled = _scheduled_activity_events(history)
    page_events = [
        event
        for event in scheduled
        if event.activity_type.name == MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1
    ]
    assert len(page_events) == 1
    assert page_events[0].retry_policy.maximum_attempts == 3
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE
    failure_events = [
        event
        for event in scheduled
        if event.activity_type.name == FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1
    ]
    assert len(failure_events) == 1
    assert failure_events[0].retry_policy.maximum_attempts == 3


@pytest.mark.asyncio
async def test_runtime_boundary_failure_is_durably_terminalized() -> None:
    run_input = _run_input(workflow_id="live-page-content-workflow:frozen-input")
    actual_workflow_id = "live-page-content-workflow:different-runtime-id"
    port = InMemoryLivePageContentRuntimePortV1(research_inputs=(_research_input(run_input),))
    plugin = runtime.live_page_content_pydantic_ai_plugin_v1()
    async with (
        await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
        runtime.build_live_page_content_worker_v1(
            environment.client,
            port=port,
            build_id="live-page-content-boundary-failure-tests-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LivePageContentWorkflowV1.run,
            run_input,
            id=actual_workflow_id,
            task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
        )
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()

    assert port.load_calls == []
    assert len(port.failure_calls) == 1
    assert port.failure_calls[0].stage is LivePageContentFailureStageV1.LOAD_RESEARCH_INPUT
    assert [event.activity_type.name for event in _scheduled_activity_events(history)] == [
        FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1
    ]


def test_workflow_and_worker_registry_are_pinned_and_capability_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    definition = workflow._Definition.must_from_class(LivePageContentWorkflowV1)
    assert definition.name == LIVE_PAGE_CONTENT_WORKFLOW_V1
    assert definition.versioning_behavior == VersioningBehavior.PINNED
    assert LivePageContentWorkflowV1.__pydantic_ai_agents__ == (
        runtime.live_page_content_specialist_agent_v1,
    )

    profile = runtime.LIVE_PAGE_CONTENT_RUNTIME_PROFILE_V1
    assert profile.agent_names == (
        LIVE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
        CONTROLLED_PRIVATE_PAGE_CONTENT_SPECIALIST_AGENT_V1,
    )
    assert profile.search_provider_names == ()
    assert profile.source_fetch_provider_names == ()
    assert profile.channel_provider_names == ()
    assert profile.send_provider_names == ()
    assert profile.tool_names == ()
    assert profile.private_page_materialization_enabled is True
    assert profile.public_page_publish_enabled is False
    assert profile.provider_send_enabled is False
    assert profile.customer_side_effects_enabled is False

    captured: dict[str, Any] = {}

    class CapturingWorker:
        def __init__(self, _client: object, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    monkeypatch.setattr(runtime, "Worker", CapturingWorker)
    worker = runtime.build_live_page_content_worker_v1(
        object(),  # type: ignore[arg-type]
        port=InMemoryLivePageContentRuntimePortV1(research_inputs=()),
        controlled_page_port=object(),  # type: ignore[arg-type]
        build_id="live-page-content-runtime-tests-v1",
    )

    assert isinstance(worker, CapturingWorker)
    assert models.ALLOW_MODEL_REQUESTS is False
    assert captured["task_queue"] == LIVE_PAGE_CONTENT_TASK_QUEUE_V1
    assert captured["workflows"] == [
        LivePageContentWorkflowV1,
        ControlledPrivatePageContentWorkflowV1,
    ]
    assert [item.__name__ for item in captured["activities"]] == [
        "load_content_research_input",
        "persist_and_apply_landing_proposal",
        "materialize_live_page_content",
        "finalize_live_page_content_run",
        "fail_live_page_content_run",
        "load_input",
        "persist_plan",
        "materialize_page",
        "fail_run",
    ]
    assert profile.activity_names[-4:] == (
        LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
        PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
        MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
        FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    )
    deployment = captured["deployment_config"]
    assert deployment.version.deployment_name == LIVE_PAGE_CONTENT_DEPLOYMENT_NAME_V1
    assert deployment.version.build_id == "live-page-content-runtime-tests-v1"
    assert deployment.use_worker_versioning is True
    assert deployment.default_versioning_behavior == VersioningBehavior.PINNED

    with pytest.raises(ValueError, match="dedicated task queue"):
        runtime.build_live_page_content_worker_v1(
            object(),  # type: ignore[arg-type]
            port=InMemoryLivePageContentRuntimePortV1(research_inputs=()),
            task_queue="shared-or-send-queue",
        )
