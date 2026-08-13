"""Explicit-ID control plane for one controlled PageCase content dispatch.

The preflight is deliberately read-only.  It rebuilds the deterministic
ContentSpecialist run graph from the exact PageCase id and refuses ambiguous or
drifted durable state.  The execution path only delegates to the existing
Celery/Temporal dispatcher when that preflight says a dispatch (or a lost
dispatch receipt reconciliation) is required.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from django.conf import settings

from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
    CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1,
    CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
)
from journeys.controlled_private_page_content_services import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1,
    AcceptedControlledPrivatePageContentPlanV1,
    _ids,
    _run_input,
    load_accepted_controlled_private_page_content_plan,
)
from journeys.controlled_private_page_services import _assert_case_current, _case_queryset
from journeys.models import ControlledPrivatePageCase, ControlledPrivatePagePreviewVersion
from team_runtime.models import (
    AgentArtifact,
    AgentRole,
    ArtifactApplication,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1 = (
    "showra.growth.controlled-private-page-content-dispatch-operation.v1"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_READY = "READY"
CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY = "ALREADY"

_EXPECTED_LIMITS = {
    "model_request_limit": 1,
    "tool_call_limit": 0,
    "page_provider_call_limit": 4,
    "provider_send_limit": 0,
    "customer_side_effect_limit": 0,
}


class ControlledPrivatePageContentDispatchOperationError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise ControlledPrivatePageContentDispatchOperationError(reason_code, message)


def _uuid(value: UUID | str, *, field: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_REFERENCE_INVALID",
            f"{field} must be a UUID",
        ) from exc


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageContentDispatchPreflightV1:
    schema_version: str
    organization_id: str
    case_id: str
    page_case_ref: str
    page_case_content_hash: str
    authority_ref: str
    authority_hash: str
    qualification_projection_hash: str
    team_run_ref: str
    work_item_ref: str
    workflow_id: str
    model_manifest_hash: str
    state: Literal["READY", "ALREADY"]
    reason_code: str
    team_run_status: str
    work_item_status: str
    first_execution_run_id: str
    artifact_ref: str
    artifact_hash: str
    application_ref: str
    application_hash: str
    preview_ref: str
    preview_status: str
    preview_content_hash: str
    execution_enabled: bool
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageContentDispatchExecutionV1:
    schema_version: str
    organization_id: str
    case_id: str
    state: Literal["DISPATCHED", "ALREADY"]
    reason_code: str
    preflight: ControlledPrivatePageContentDispatchPreflightV1
    final_preflight: ControlledPrivatePageContentDispatchPreflightV1
    dispatch_task_call_count: int
    temporal_dispatch_call_count: int
    first_execution_run_id: str
    prepared_run_created: bool
    agent_executed_in_dispatcher: bool = False
    model_request_count_in_dispatcher: int = 0
    page_provider_call_count_in_dispatcher: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


def _load_case(*, organization_id: UUID, case_id: UUID) -> ControlledPrivatePageCase:
    try:
        case = _case_queryset().get(id=case_id, organization_id=organization_id)
    except ControlledPrivatePageCase.DoesNotExist as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_CASE_NOT_FOUND",
            "PageCase is unavailable in this organization",
        ) from exc
    try:
        _assert_case_current(case)
    except Exception as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_CASE_NOT_CURRENT",
            "PageCase authority, lineage, projection, or validity is not current",
        ) from exc
    return case


def _expected_input_refs(run_input) -> list[str]:
    return [
        run_input.mandate_ref,
        run_input.page_case_ref,
        run_input.qualification_projection_ref,
        run_input.product_snapshot_ref,
        run_input.model_bundle_version,
    ]


def _assert_run_graph(
    *,
    case: ControlledPrivatePageCase,
    team_run: TeamRun,
    work_item: TeamWorkItem,
    run_input,
) -> None:
    try:
        team_run.full_clean()
        work_item.full_clean()
    except Exception as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_DRIFT",
            "deterministic ContentSpecialist run graph no longer validates",
        ) from exc
    if any(
        (
            team_run.organization_id != case.organization_id,
            team_run.execution_mode != ExecutionMode.LIVE,
            team_run.simulation,
            team_run.scenario_id is not None,
            team_run.correlation_id != case.correlation_id,
            team_run.team_id != case.runtime_binding.team_id,
            team_run.runtime_binding_id != case.runtime_binding_id,
            team_run.trigger_type != TeamRunTriggerType.SCHEDULED,
            team_run.trigger_event_id is not None,
            team_run.mandate_id != case.mandate_id,
            team_run.mandate_version != case.mandate_version,
            team_run.portfolio_snapshot_id != case.portfolio_snapshot_id,
            team_run.input_cursor != run_input.page_case_ref,
            team_run.limits != _EXPECTED_LIMITS,
            team_run.child_workflow_id != run_input.workflow_id,
            team_run.usage.get("schema_version")
            != CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
            team_run.usage.get("run_input") != run_input.model_dump(mode="json"),
            team_run.deadline_at > case.expires_at,
            team_run.work_items.count() != 1,
        )
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_DRIFT",
            "deterministic ContentSpecialist TeamRun drifted from the PageCase",
        )
    first_run_id = team_run.child_workflow_run_id
    if first_run_id and (first_run_id != first_run_id.strip() or len(first_run_id) > 255):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_DRIFT",
            "Temporal first execution Run ID is not canonical",
        )
    if any(
        (
            work_item.organization_id != case.organization_id,
            work_item.execution_mode != ExecutionMode.LIVE,
            work_item.simulation,
            work_item.scenario_id is not None,
            work_item.correlation_id != case.correlation_id,
            work_item.team_run_id != team_run.id,
            work_item.parent_work_item_id is not None,
            work_item.assigned_role != AgentRole.CONTENT_SPECIALIST,
            work_item.work_type != CONTROLLED_PRIVATE_PAGE_CONTENT_WORK_TYPE_V1,
            work_item.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE",
            work_item.subject_id != case.id,
            work_item.input_refs != _expected_input_refs(run_input),
            work_item.required_artifact_schema
            != {"schema_version": CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1},
            work_item.idempotency_key != f"controlled-page-content:{case.id}:v{case.case_version}",
            work_item.priority != 1,
            work_item.max_attempts != 1,
            work_item.deadline_at != team_run.deadline_at,
            work_item.agent_definition_version != "controlled-page-content-specialist-v1",
            work_item.prompt_version != run_input.prompt_bundle_version,
            work_item.model_snapshot != run_input.model_bundle_version,
            work_item.toolset_version != run_input.toolset_version,
        )
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_WORK_ITEM_DRIFT",
            "deterministic ContentSpecialist WorkItem drifted from the PageCase",
        )


def _load_durable_content_state(
    *,
    case: ControlledPrivatePageCase,
    team_run: TeamRun,
    work_item: TeamWorkItem,
) -> tuple[
    AcceptedControlledPrivatePageContentPlanV1 | None,
    ControlledPrivatePagePreviewVersion | None,
]:
    artifacts = list(
        AgentArtifact.objects.filter(
            team_run_id=team_run.id,
        ).select_related("work_item")
    )
    target_applications = list(
        ArtifactApplication.objects.filter(
            target_entity_type="ControlledPrivatePageCase",
            target_entity_id=case.id,
            target_version=case.case_version,
        ).select_related("artifact")
    )
    previews = list(
        ControlledPrivatePagePreviewVersion.objects.filter(
            page_case_id=case.id,
        ).select_related("page_case", "product_snapshot")
    )
    if len(artifacts) > 1 or len(target_applications) > 1 or len(previews) > 1:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_AMBIGUOUS",
            "PageCase owns an ambiguous Artifact, Application, or Preview set",
        )
    if not artifacts:
        if target_applications or previews or work_item.output_artifact_ids:
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
                "downstream durable state exists without its exact Content artifact",
            )
        return None, None
    artifact = artifacts[0]
    artifact_applications = list(
        ArtifactApplication.objects.filter(artifact_id=artifact.id).select_related("artifact")
    )
    if not target_applications:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
            "Content artifact has no exact PageCase Application",
        )
    try:
        artifact.full_clean()
        target_applications[0].full_clean()
    except Exception as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
            "Content Artifact/Application no longer validates",
        ) from exc
    if (
        artifact.organization_id != case.organization_id
        or artifact.work_item_id != work_item.id
        or artifact.artifact_type != CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1
        or target_applications[0].artifact_id != artifact.id
        or target_applications[0].organization_id != case.organization_id
        or target_applications[0].application_type
        != CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1
        or len(artifact_applications) != 1
        or artifact_applications[0].id != target_applications[0].id
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
            "Content Artifact/Application is not the exact accepted PageCase plan",
        )
    try:
        accepted = load_accepted_controlled_private_page_content_plan(case=case)
    except Exception as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_ACCEPTED_PLAN_INVALID",
            "the durable Content plan failed exact revalidation",
        ) from exc
    if (
        accepted.artifact.id != artifact.id
        or accepted.application.id != target_applications[0].id
        or work_item.output_artifact_ids != [str(artifact.id)]
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
            "accepted plan refs drifted from the deterministic WorkItem",
        )
    preview = previews[0] if previews else None
    if preview is not None:
        try:
            preview.full_clean()
        except Exception as exc:
            raise ControlledPrivatePageContentDispatchOperationError(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_PREVIEW_INVALID",
                "the durable private Preview no longer validates",
            ) from exc
        expected_provider = (
            f"{CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1}"
            f"@{CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1}"
        )
        if any(
            (
                preview.product_snapshot_id != case.product_snapshot_id,
                preview.organization_id != case.organization_id,
                preview.version != 1,
                preview.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE",
                preview.subject_version != case.case_version,
                preview.subject_content_hash != case.case_content_hash,
                preview.authority_hash != case.authority_hash,
                preview.content_plan_artifact_ref != f"agent-artifact:{artifact.id}",
                preview.content_plan_artifact_hash != f"sha256:{accepted.artifact.content_hash}",
                preview.content_plan_application_ref
                != f"artifact-application:{accepted.application.id}",
                preview.content_plan_application_hash
                != f"sha256:{accepted.application_content_hash}",
                preview.provider_binding_version != expected_provider,
                preview.template_version != CONTROLLED_PRIVATE_PAGE_TEMPLATE_V1,
                preview.approved_claim_refs != list(accepted.proposal.selected_claim_refs),
                preview.public_access,
                preview.delivery_authorization != "NONE",
                preview.buyer_label_authorization != "NONE",
                preview.customer_side_effects,
                preview.expires_at != case.expires_at,
            )
        ):
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_PREVIEW_DRIFT",
                "private Preview drifted from its Case and accepted plan",
            )
    return accepted, preview


def _assert_durable_status_coherence(
    *,
    team_run: TeamRun,
    work_item: TeamWorkItem,
    accepted: AcceptedControlledPrivatePageContentPlanV1 | None,
    preview: ControlledPrivatePagePreviewVersion | None,
) -> None:
    expected_result_refs: set[str] = set()
    if accepted is None:
        expected_work_item_status = (
            TeamWorkItemStatus.QUEUED
            if team_run.status == TeamRunStatus.QUEUED
            else TeamWorkItemStatus.RUNNING
        )
        expected_attempt_count = 0 if team_run.status == TeamRunStatus.QUEUED else 1
        if team_run.status in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING} and (
            work_item.status != expected_work_item_status
            or work_item.attempt_count != expected_attempt_count
            or work_item.output_artifact_ids
        ):
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_STATUS_DRIFT",
                "active run and empty Content ledger have incoherent WorkItem status",
            )
    else:
        expected_result_refs.update(
            {
                f"agent-artifact:{accepted.artifact.id}",
                f"artifact-application:{accepted.application.id}",
            }
        )
        if work_item.status != TeamWorkItemStatus.SUCCEEDED or work_item.attempt_count != 1:
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_STATUS_DRIFT",
                "accepted Content plan has incoherent WorkItem status",
            )
    if team_run.status == TeamRunStatus.COMPLETED and preview is not None:
        expected_result_refs.add(f"controlled-private-page-preview:{preview.id}")
    if team_run.status in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        if team_run.outcome or team_run.completed_at is not None:
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_STATUS_DRIFT",
                "active Content run carries terminal fields",
            )
        if set(team_run.result_refs) != expected_result_refs:
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
                "active Content run result refs drifted from its durable ledger",
            )


def preflight_controlled_private_page_content_dispatch_v1(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
) -> ControlledPrivatePageContentDispatchPreflightV1:
    """Read and exactly revalidate one PageCase; never scan or mutate."""

    organization_uuid = _uuid(organization_id, field="organization_id")
    case_uuid = _uuid(case_id, field="case_id")
    case = _load_case(organization_id=organization_uuid, case_id=case_uuid)
    run_input = _run_input(case)
    run_id, work_item_id = _ids(run_input)
    team_run = TeamRun.objects.filter(id=run_id).first()
    work_item = TeamWorkItem.objects.filter(id=work_item_id).first()
    target_applications_exist = ArtifactApplication.objects.filter(
        target_entity_type="ControlledPrivatePageCase",
        target_entity_id=case.id,
        target_version=case.case_version,
    ).exists()
    previews_exist = ControlledPrivatePagePreviewVersion.objects.filter(
        page_case_id=case.id,
    ).exists()
    if team_run is None:
        if work_item is not None or target_applications_exist or previews_exist:
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_DURABLE_STATE_DRIFT",
                "PageCase has downstream durable state without its deterministic TeamRun",
            )
        return ControlledPrivatePageContentDispatchPreflightV1(
            schema_version=CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1,
            organization_id=str(organization_uuid),
            case_id=str(case.id),
            page_case_ref=run_input.page_case_ref,
            page_case_content_hash=case.case_content_hash,
            authority_ref=case.authority_ref,
            authority_hash=case.authority_hash,
            qualification_projection_hash=case.qualification_projection_hash,
            team_run_ref=run_input.team_run_id,
            work_item_ref=run_input.work_item_ref,
            workflow_id=run_input.workflow_id,
            model_manifest_hash=run_input.model_manifest_hash,
            state=CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_READY,
            reason_code="CONTENT_RUN_NOT_PREPARED",
            team_run_status="",
            work_item_status="",
            first_execution_run_id="",
            artifact_ref="",
            artifact_hash="",
            application_ref="",
            application_hash="",
            preview_ref="",
            preview_status="",
            preview_content_hash="",
            execution_enabled=bool(settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED),
        )
    if work_item is None:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_WORK_ITEM_REQUIRED",
            "prepared TeamRun has no deterministic ContentSpecialist WorkItem",
        )
    _assert_run_graph(
        case=case,
        team_run=team_run,
        work_item=work_item,
        run_input=run_input,
    )
    accepted, preview = _load_durable_content_state(
        case=case,
        team_run=team_run,
        work_item=work_item,
    )
    _assert_durable_status_coherence(
        team_run=team_run,
        work_item=work_item,
        accepted=accepted,
        preview=preview,
    )
    terminal_failure = team_run.status in {
        TeamRunStatus.CANCELLED,
        TeamRunStatus.FAILED,
        TeamRunStatus.TIMED_OUT,
    }
    if terminal_failure:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_TERMINAL",
            "a terminal Content run cannot be restarted by the dispatch reconciler",
        )
    if team_run.status == TeamRunStatus.COMPLETED:
        if (
            accepted is None
            or preview is None
            or work_item.status != TeamWorkItemStatus.SUCCEEDED
            or team_run.outcome != TeamRunOutcome.PROGRESSED
            or team_run.completed_at is None
            or set(team_run.result_refs)
            != {
                f"agent-artifact:{accepted.artifact.id}",
                f"artifact-application:{accepted.application.id}",
                f"controlled-private-page-preview:{preview.id}",
            }
        ):
            _fail(
                "CONTROLLED_PAGE_CONTENT_DISPATCH_COMPLETION_DRIFT",
                "completed Content run lacks its exact accepted plan and Preview",
            )
        if team_run.child_workflow_run_id:
            state = CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY
            reason_code = "CONTENT_PAGE_ALREADY_MATERIALIZED"
        else:
            state = CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_READY
            reason_code = "CONTENT_DISPATCH_RECEIPT_RETRY_REQUIRED"
    elif team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RUN_STATUS_INVALID",
            "Content run status is not dispatchable",
        )
    elif team_run.child_workflow_run_id:
        state = CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY
        reason_code = "CONTENT_WORKFLOW_ALREADY_DISPATCHED"
    else:
        state = CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_READY
        reason_code = (
            "CONTENT_DISPATCH_RECEIPT_RETRY_REQUIRED"
            if team_run.status == TeamRunStatus.RUNNING
            or accepted is not None
            or preview is not None
            else "CONTENT_RUN_PREPARED_NOT_DISPATCHED"
        )
    return ControlledPrivatePageContentDispatchPreflightV1(
        schema_version=CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1,
        organization_id=str(organization_uuid),
        case_id=str(case.id),
        page_case_ref=run_input.page_case_ref,
        page_case_content_hash=case.case_content_hash,
        authority_ref=case.authority_ref,
        authority_hash=case.authority_hash,
        qualification_projection_hash=case.qualification_projection_hash,
        team_run_ref=run_input.team_run_id,
        work_item_ref=run_input.work_item_ref,
        workflow_id=run_input.workflow_id,
        model_manifest_hash=run_input.model_manifest_hash,
        state=state,
        reason_code=reason_code,
        team_run_status=team_run.status,
        work_item_status=work_item.status,
        first_execution_run_id=team_run.child_workflow_run_id,
        artifact_ref=(f"agent-artifact:{accepted.artifact.id}" if accepted else ""),
        artifact_hash=(accepted.artifact.content_hash if accepted else ""),
        application_ref=(f"artifact-application:{accepted.application.id}" if accepted else ""),
        application_hash=(accepted.application_content_hash if accepted else ""),
        preview_ref=(f"controlled-private-page-preview:{preview.id}" if preview else ""),
        preview_status=(preview.status if preview else ""),
        preview_content_hash=(preview.content_hash if preview else ""),
        execution_enabled=bool(settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED),
    )


def _assert_dispatch_receipt(
    receipt: object,
    *,
    preflight: ControlledPrivatePageContentDispatchPreflightV1,
) -> Mapping[str, object]:
    if not isinstance(receipt, Mapping):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RECEIPT_INVALID",
            "dispatch task did not return a mapping receipt",
        )
    first_run_id = receipt.get("first_execution_run_id")
    temporal_dispatch_call_count = receipt.get("temporal_dispatch_call_count")
    if any(
        (
            receipt.get("organization_id") != f"organization:{preflight.organization_id}",
            receipt.get("page_case_ref") != preflight.page_case_ref,
            receipt.get("team_run_id") != preflight.team_run_ref,
            receipt.get("workflow_id") != preflight.workflow_id,
            not isinstance(first_run_id, str),
            not str(first_run_id).strip(),
            str(first_run_id) != str(first_run_id).strip(),
            len(str(first_run_id)) > 255,
            not isinstance(receipt.get("prepared_run_created"), bool),
            receipt.get("agent_executed_in_dispatcher") is not False,
            not isinstance(temporal_dispatch_call_count, int),
            isinstance(temporal_dispatch_call_count, bool),
            temporal_dispatch_call_count not in {0, 1},
            receipt.get("provider_call_count") != 0,
            receipt.get("provider_send_count") != 0,
            receipt.get("customer_side_effect_count") != 0,
        )
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_RECEIPT_INVALID",
            "dispatch receipt crossed its exact PageCase or zero-effect boundary",
        )
    return receipt


def execute_controlled_private_page_content_dispatch_v1(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
) -> ControlledPrivatePageContentDispatchExecutionV1:
    """Dispatch one exact PageCase, or return ALREADY without calling Celery."""

    preflight = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=organization_id,
        case_id=case_id,
    )
    if preflight.state == CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY:
        return ControlledPrivatePageContentDispatchExecutionV1(
            schema_version=CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1,
            organization_id=preflight.organization_id,
            case_id=preflight.case_id,
            state="ALREADY",
            reason_code=preflight.reason_code,
            preflight=preflight,
            final_preflight=preflight,
            dispatch_task_call_count=0,
            temporal_dispatch_call_count=0,
            first_execution_run_id=preflight.first_execution_run_id,
            prepared_run_created=False,
        )
    if not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED:
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_DISABLED",
            "deployment has not enabled the controlled private-page content lane",
        )
    from growth_runtime.tasks import dispatch_controlled_private_page_content_task

    try:
        task_result = dispatch_controlled_private_page_content_task.apply(
            args=[preflight.organization_id, preflight.case_id],
            throw=True,
        ).get()
    except Exception as exc:
        raise ControlledPrivatePageContentDispatchOperationError(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_FAILED",
            "the exact Content dispatch task failed",
        ) from exc
    receipt = _assert_dispatch_receipt(task_result, preflight=preflight)
    final_preflight = preflight_controlled_private_page_content_dispatch_v1(
        organization_id=preflight.organization_id,
        case_id=preflight.case_id,
    )
    if (
        final_preflight.state != CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY
        or final_preflight.first_execution_run_id != receipt["first_execution_run_id"]
    ):
        _fail(
            "CONTROLLED_PAGE_CONTENT_DISPATCH_NOT_DURABLE",
            "Temporal first-run receipt was not durably bound to the exact TeamRun",
        )
    temporal_dispatch_call_count = int(receipt["temporal_dispatch_call_count"])
    return ControlledPrivatePageContentDispatchExecutionV1(
        schema_version=CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1,
        organization_id=preflight.organization_id,
        case_id=preflight.case_id,
        state="DISPATCHED" if temporal_dispatch_call_count == 1 else "ALREADY",
        reason_code=(
            "CONTENT_WORKFLOW_DISPATCHED"
            if temporal_dispatch_call_count == 1
            else "CONTENT_WORKFLOW_ALREADY_DISPATCHED"
        ),
        preflight=preflight,
        final_preflight=final_preflight,
        dispatch_task_call_count=1,
        temporal_dispatch_call_count=temporal_dispatch_call_count,
        first_execution_run_id=str(receipt["first_execution_run_id"]),
        prepared_run_created=bool(receipt["prepared_run_created"]),
    )


__all__ = [
    "CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_OPERATION_SCHEMA_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_READY",
    "ControlledPrivatePageContentDispatchExecutionV1",
    "ControlledPrivatePageContentDispatchOperationError",
    "ControlledPrivatePageContentDispatchPreflightV1",
    "execute_controlled_private_page_content_dispatch_v1",
    "preflight_controlled_private_page_content_dispatch_v1",
]
