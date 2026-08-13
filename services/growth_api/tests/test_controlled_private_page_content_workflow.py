from __future__ import annotations

import asyncio
from typing import Any

import pytest
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

import growth_runtime.live_page_content_runtime as runtime
from growth_runtime.controlled_private_page_content_agents import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1,
    controlled_private_page_content_regression_model_v1,
    controlled_private_page_content_specialist_agent_v1,
)
from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageContentFailureReceiptV1,
    ControlledPrivatePageContentInputV1,
    ControlledPrivatePageContentRunInputV1,
    ControlledPrivatePageMaterializationReceiptV1,
    ControlledPrivatePageProposalReceiptV1,
)
from growth_runtime.controlled_private_page_content_names import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1,
    LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
)
from growth_runtime.controlled_private_page_content_workflows import (
    ControlledPrivatePageContentWorkflowV1,
)
from growth_runtime.controlled_private_page_model_manifest import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
    controlled_private_page_model_manifest_hash_v1,
    controlled_private_page_model_manifest_ref_v1,
    current_controlled_private_page_model_manifest_v1,
)
from growth_runtime.live_page_content_activities import (
    InMemoryLivePageContentRuntimePortV1,
)
from growth_runtime.live_page_content_contracts import (
    ApprovedLandingClaimProjectionV1,
    PageEmphasisV1,
    ProductCapacityStatusV1,
)
from growth_runtime.live_page_content_names import LIVE_PAGE_CONTENT_TASK_QUEUE_V1
from growth_runtime.live_research_agent_contracts import LiveResearchAgentLineageV2

_WORKFLOW_ID = "controlled-private-page-content-workflow:evidence-review-test"


def _run_input() -> ControlledPrivatePageContentRunInputV1:
    manifest = current_controlled_private_page_model_manifest_v1()
    manifest_hash = controlled_private_page_model_manifest_hash_v1(manifest)
    return ControlledPrivatePageContentRunInputV1(
        organization_id="organization:controlled-page-tests",
        team_id="company-growth-team:controlled-page-tests",
        runtime_binding_id="runtime-binding:controlled-page-tests",
        team_run_id="team-run:controlled-page-tests",
        work_item_ref="team-work-item:controlled-page-tests",
        workflow_id=_WORKFLOW_ID,
        activation_epoch=2,
        binding_generation=3,
        mandate_ref="growth-mandate:controlled-page-tests:v8",
        mandate_version=8,
        mandate_content_hash="a" * 64,
        page_case_ref="controlled-private-page-case:evidence-review-test",
        page_case_content_hash="b" * 64,
        qualification_projection_ref="canonical-evidence-review:evidence-review-test",
        qualification_projection_hash="c" * 64,
        admission_class="EVIDENCE_REVIEW",
        product_snapshot_ref="product-snapshot:controlled-page-tests",
        product_snapshot_hash="d" * 64,
        prompt_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
        model_bundle_version=controlled_private_page_model_manifest_ref_v1(manifest_hash),
        model_manifest=manifest,
        model_manifest_hash=manifest_hash,
        toolset_version=CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
        policy_bundle_version=CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    )


def _content_input(
    run_input: ControlledPrivatePageContentRunInputV1,
) -> ControlledPrivatePageContentInputV1:
    return ControlledPrivatePageContentInputV1(
        lineage=LiveResearchAgentLineageV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            work_item_ref=run_input.work_item_ref,
            mandate_ref=run_input.mandate_ref,
            mandate_content_hash=run_input.mandate_content_hash,
            subject_ref=run_input.page_case_ref,
            subject_content_hash=run_input.page_case_content_hash,
            prompt_bundle_version=run_input.prompt_bundle_version,
            model_bundle_version=run_input.model_bundle_version,
            toolset_version=run_input.toolset_version,
            policy_bundle_version=run_input.policy_bundle_version,
        ),
        page_case_ref=run_input.page_case_ref,
        page_case_content_hash=run_input.page_case_content_hash,
        qualification_projection_ref=run_input.qualification_projection_ref,
        qualification_projection_hash=run_input.qualification_projection_hash,
        product_snapshot_ref=run_input.product_snapshot_ref,
        product_snapshot_hash=run_input.product_snapshot_hash,
        product_name="precision powder-metal rotor",
        product_category="industrial pump component",
        account_region="CN-JS",
        account_type="UNKNOWN",
        verified_product_facts=("material: powder metal",),
        supported_product_inferences=("process review may apply",),
        technical_constraint_facts=("drawing review: required",),
        capacity_status=ProductCapacityStatusV1.UNKNOWN,
        approved_claims=(
            ApprovedLandingClaimProjectionV1(
                ordinal=1,
                claim_ref="claim:controlled-review",
                claim_content_hash="1" * 64,
                text="Drawing-based manufacturing review is available",
                evidence_refs=("catalog-evidence:controlled-review",),
            ),
        ),
        account_evidence_refs=("official-registry-evidence:identity",),
        admission_class="EVIDENCE_REVIEW",
        unknown_codes=(
            "ACCOUNT_TYPE",
            "APPLICATION_TECHNICAL_FIT",
            "EXCLUSION",
        ),
        fixed_disclosure_ref=("controlled-private-page-disclosure:evidence-review:zh-CN:v1"),
        allowed_page_emphases=(PageEmphasisV1.EVIDENCE_TRACEABILITY,),
    )


class _ControlledPagePort:
    def __init__(self, content_input: ControlledPrivatePageContentInputV1) -> None:
        self.content_input = content_input
        self.load_calls: list[ControlledPrivatePageContentRunInputV1] = []
        self.plan_writes: list[Any] = []
        self.materialization_requests: list[Any] = []
        self.failure_requests: list[Any] = []

    async def load_controlled_private_page_content_input(self, run_input):
        self.load_calls.append(run_input)
        return self.content_input

    async def persist_controlled_private_page_content_plan(self, write):
        self.plan_writes.append(write)
        return ControlledPrivatePageProposalReceiptV1(
            organization_id=write.run_input.organization_id,
            team_run_id=write.run_input.team_run_id,
            work_item_ref=write.run_input.work_item_ref,
            page_case_ref=write.run_input.page_case_ref,
            page_case_version=write.run_input.page_case_version,
            proposal_ref=write.proposal.proposal_ref,
            proposal_hash=write.proposal_hash,
            artifact_ref="agent-artifact:controlled-page-tests",
            artifact_content_hash=write.proposal_hash,
            application_ref="artifact-application:controlled-page-tests",
            application_content_hash="e" * 64,
            created=True,
        )

    async def materialize_controlled_private_page(self, request):
        self.materialization_requests.append(request)
        return ControlledPrivatePageMaterializationReceiptV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            page_case_ref=request.run_input.page_case_ref,
            plan_artifact_ref=request.plan_receipt.artifact_ref,
            plan_artifact_hash=request.plan_receipt.artifact_content_hash,
            plan_application_ref=request.plan_receipt.application_ref,
            plan_application_hash=request.plan_receipt.application_content_hash,
            preview_version_ref="controlled-private-page-preview:controlled-page-tests",
            provider_page_version_ref="catalog-page-version:controlled-page-tests",
            content_hash=f"sha256:{'f' * 64}",
            provider_call_count=3,
            created=True,
        )

    async def fail_controlled_private_page_content_run(self, request):
        self.failure_requests.append(request)
        return ControlledPrivatePageContentFailureReceiptV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            page_case_ref=request.run_input.page_case_ref,
            error_code=request.error_code,
        )


class _BlockingControlledPagePort(_ControlledPagePort):
    def __init__(self, content_input: ControlledPrivatePageContentInputV1) -> None:
        super().__init__(content_input)
        self.load_entered = asyncio.Event()

    async def load_controlled_private_page_content_input(self, run_input):
        self.load_calls.append(run_input)
        self.load_entered.set()
        await asyncio.Event().wait()
        raise AssertionError("blocking controlled-page load should be cancelled")


def _scheduled_activity_names(history: Any) -> list[str]:
    return [
        event.activity_task_scheduled_event_attributes.activity_type.name
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


@pytest.mark.asyncio
async def test_case_bound_content_workflow_runs_agent_then_durable_plan_then_page() -> None:
    run_input = _run_input()
    controlled_port = _ControlledPagePort(_content_input(run_input))
    plugin = runtime.live_page_content_pydantic_ai_plugin_v1()
    with controlled_private_page_content_specialist_agent_v1.override(
        model=controlled_private_page_content_regression_model_v1
    ):
        async with (
            await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
            runtime.build_live_page_content_worker_v1(
                environment.client,
                port=InMemoryLivePageContentRuntimePortV1(research_inputs=()),
                controlled_page_port=controlled_port,
                build_id="controlled-page-content-workflow-tests-v1",
            ),
        ):
            handle = await environment.client.start_workflow(
                ControlledPrivatePageContentWorkflowV1.run,
                run_input,
                id=_WORKFLOW_ID,
                task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
            )
            result = await handle.result()
            history = await handle.fetch_history()

    assert result.model_request_count == 1
    assert result.tool_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert result.plan_receipt.status == "ACCEPTED_PLAN_RECORDED"
    assert result.page_receipt.status == "READY"
    assert result.page_receipt.public_access is False
    assert result.page_receipt.interaction_authorization == "NONE"
    assert len(controlled_port.load_calls) == 1
    assert len(controlled_port.plan_writes) == 1
    assert len(controlled_port.materialization_requests) == 1
    assert controlled_port.failure_requests == []
    assert _scheduled_activity_names(history) == [
        LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
        CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_V1,
        PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
        MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    ]

    await Replayer(
        workflows=[ControlledPrivatePageContentWorkflowV1],
        plugins=[runtime.live_page_content_pydantic_ai_plugin_v1()],
    ).replay_workflow(history)

    assert CONTROLLED_PRIVATE_PAGE_CONTENT_WORKFLOW_V1 == (
        "showra.growth.controlled-private-page-content-workflow.v1"
    )


@pytest.mark.asyncio
async def test_case_bound_content_workflow_cancellation_is_terminalized() -> None:
    workflow_id = "controlled-private-page-content-workflow:cancelled"
    run_input = _run_input().model_copy(update={"workflow_id": workflow_id})
    controlled_port = _BlockingControlledPagePort(_content_input(run_input))
    plugin = runtime.live_page_content_pydantic_ai_plugin_v1()
    with controlled_private_page_content_specialist_agent_v1.override(
        model=controlled_private_page_content_regression_model_v1
    ):
        async with (
            await WorkflowEnvironment.start_time_skipping(plugins=[plugin]) as environment,
            runtime.build_live_page_content_worker_v1(
                environment.client,
                port=InMemoryLivePageContentRuntimePortV1(research_inputs=()),
                controlled_page_port=controlled_port,
                build_id="controlled-page-content-cancel-tests-v1",
            ),
        ):
            handle = await environment.client.start_workflow(
                ControlledPrivatePageContentWorkflowV1.run,
                run_input,
                id=workflow_id,
                task_queue=LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
            )
            await asyncio.wait_for(controlled_port.load_entered.wait(), timeout=5)
            await handle.cancel()
            with pytest.raises(WorkflowFailureError):
                await handle.result()
            history = await handle.fetch_history()

    assert controlled_port.plan_writes == []
    assert controlled_port.materialization_requests == []
    assert len(controlled_port.failure_requests) == 1
    assert controlled_port.failure_requests[0].stage == "WORKFLOW_CANCELLED"
    assert (
        controlled_port.failure_requests[0].error_code
        == "CONTROLLED_PRIVATE_PAGE_WORKFLOW_CANCELLED"
    )
    assert "showra.growth.fail-controlled-private-page-content-run.v1" in (
        _scheduled_activity_names(history)
    )
