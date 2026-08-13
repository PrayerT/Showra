"""Exact receipt inspection and explicit disable operations for private pages.

The management commands built on this module are deliberately operationally
small: they consume already-known IDs, never discover by recency, and never
create a Journey, Channel, Message, DeliveryAttempt, or send permission.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import NoReturn
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from growth_runtime.canonical_direct_review_source_verifier_contracts import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1,
    CanonicalDirectReviewSourceVerificationArtifactV1,
)
from growth_runtime.canonical_direct_review_source_verifier_django_port import (
    CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1,
    CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1,
    CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1,
    CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1,
    CanonicalDirectReviewRunResultV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    CanonicalRelatedTargetDiscoveryApplicationArtifactV1,
)
from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1,
    CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1,
)
from journeys.controlled_private_page_content_services import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
    load_accepted_controlled_private_page_content_plan,
)
from journeys.controlled_private_page_content_services import (
    _ids as _controlled_content_ids,
)
from journeys.controlled_private_page_content_services import (
    _run_input as _controlled_content_run_input,
)
from journeys.controlled_private_page_services import (
    _DISABLE_REASONS,
    _assert_case_current,
    _case_queryset,
    close_controlled_private_page_preview,
)
from journeys.models import (
    ControlledPrivatePageCase,
    ControlledPrivatePageDisableOutbox,
    ControlledPrivatePageDisableStatus,
    ControlledPrivatePagePreviewVersion,
    PageStatus,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode


class ControlledPrivatePageReceiptOperationError(RuntimeError):
    """Sanitized failure at an exact receipt operation boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _fail(code: str) -> NoReturn:
    raise ControlledPrivatePageReceiptOperationError(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        parsed = value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)
    if str(parsed) != str(value):
        _fail(code)
    return parsed


def _ref_uuid(value: object, *, prefix: str, code: str) -> UUID:
    if not isinstance(value, str) or not value.startswith(prefix):
        _fail(code)
    raw = value.removeprefix(prefix)
    parsed = _uuid(raw, code=code)
    if value != f"{prefix}{parsed}":
        _fail(code)
    return parsed


@dataclass(frozen=True, slots=True)
class DirectReviewCompletionInspectionV1:
    organization_id: str
    team_run_id: str
    account_researcher_work_item_id: str
    source_verifier_work_item_id: str
    source_verifier_artifact_id: str
    source_verifier_artifact_hash: str
    source_verifier_proposal_application_id: str
    source_verifier_proposal_application_hash: str
    result_hash: str
    receipt_hash: str
    model_request_count: int = 1
    tool_call_count: int = 0
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.canonical-direct-review-completion-inspection.v1",
            "organization_id": self.organization_id,
            "team_run_id": self.team_run_id,
            "account_researcher_work_item_id": self.account_researcher_work_item_id,
            "source_verifier_work_item_id": self.source_verifier_work_item_id,
            "source_verifier_artifact_id": self.source_verifier_artifact_id,
            "source_verifier_artifact_hash": self.source_verifier_artifact_hash,
            "source_verifier_proposal_application_id": (
                self.source_verifier_proposal_application_id
            ),
            "source_verifier_proposal_application_hash": (
                self.source_verifier_proposal_application_hash
            ),
            "result_hash": self.result_hash,
            "receipt_hash": self.receipt_hash,
            "model_request_count": self.model_request_count,
            "tool_call_count": self.tool_call_count,
            "provider_call_count": self.provider_call_count,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
        }


def inspect_direct_review_completion_v1(
    *, organization_id: UUID | str, team_run_id: UUID | str
) -> DirectReviewCompletionInspectionV1:
    """Return only the one committed SourceVerifier completion graph.

    The finalized TeamRun receipt supplies every downstream identifier.  This
    deliberately avoids a search over artifacts, applications, or time order.
    """

    organization_uuid = _uuid(organization_id, code="DIRECT_REVIEW_INSPECT_ORGANIZATION_INVALID")
    run_uuid = _uuid(team_run_id, code="DIRECT_REVIEW_INSPECT_TEAM_RUN_INVALID")
    try:
        run = TeamRun.objects.get(id=run_uuid, organization_id=organization_uuid)
    except TeamRun.DoesNotExist:
        _fail("DIRECT_REVIEW_INSPECT_TEAM_RUN_NOT_FOUND")
    if (
        run.execution_mode != ExecutionMode.LIVE
        or run.simulation
        or run.status != TeamRunStatus.COMPLETED
        or run.outcome != TeamRunOutcome.PROGRESSED
        or run.completed_at is None
        or run.usage.get("schema_version") != CANONICAL_DIRECT_REVIEW_TEAM_RUN_LEDGER_SCHEMA_V1
        or run.usage.get("purpose") != CANONICAL_DIRECT_REVIEW_TEAM_RUN_PURPOSE_V1
    ):
        _fail("DIRECT_REVIEW_INSPECT_RUN_NOT_COMMITTED")
    try:
        run_input = CanonicalDirectReviewSourceVerifierRunInputV1.model_validate(
            run.usage["run_input"]
        )
        stored = run.usage[CANONICAL_DIRECT_REVIEW_RESULT_USAGE_KEY_V1]
        result = CanonicalDirectReviewRunResultV1.model_validate(stored["result"])
        result_hash = stored["result_hash"]
    except (KeyError, TypeError, ValueError):
        _fail("DIRECT_REVIEW_INSPECT_RESULT_RECEIPT_INVALID")
    if (
        run_input.organization_id != f"organization:{organization_uuid}"
        or run_input.team_run_id != f"team-run:{run_uuid}"
        or result.run_input != run_input
        or result_hash != f"sha256:{canonical_payload_hash(result)}"
    ):
        _fail("DIRECT_REVIEW_INSPECT_RESULT_RECEIPT_DRIFT")
    account_item_id = _ref_uuid(
        run_input.account_researcher_work_item_ref,
        prefix="team-work-item:",
        code="DIRECT_REVIEW_INSPECT_ACCOUNT_WORK_ITEM_INVALID",
    )
    source_item_id = _ref_uuid(
        run_input.source_verifier_work_item_ref,
        prefix="team-work-item:",
        code="DIRECT_REVIEW_INSPECT_SOURCE_WORK_ITEM_INVALID",
    )
    artifact_id = _ref_uuid(
        result.proposal_receipt.artifact_ref,
        prefix="agent-artifact:",
        code="DIRECT_REVIEW_INSPECT_ARTIFACT_REF_INVALID",
    )
    application_id = _ref_uuid(
        result.proposal_receipt.application_ref,
        prefix="artifact-application:",
        code="DIRECT_REVIEW_INSPECT_APPLICATION_REF_INVALID",
    )
    try:
        account_item = TeamWorkItem.objects.get(
            id=account_item_id, organization_id=organization_uuid, team_run=run
        )
        if (
            not isinstance(account_item.output_artifact_ids, list)
            or len(account_item.output_artifact_ids) != 1
        ):
            _fail("DIRECT_REVIEW_INSPECT_ACCOUNT_ARTIFACT_REF_INVALID")
        account_artifact_id = _uuid(
            account_item.output_artifact_ids[0],
            code="DIRECT_REVIEW_INSPECT_ACCOUNT_ARTIFACT_REF_INVALID",
        )
        account_artifact = AgentArtifact.objects.get(
            id=account_artifact_id,
            organization_id=organization_uuid,
            team_run=run,
            work_item=account_item,
        )
        source_item = TeamWorkItem.objects.get(
            id=source_item_id, organization_id=organization_uuid, team_run=run
        )
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization_id=organization_uuid,
            team_run=run,
            work_item=source_item,
        )
        application = ArtifactApplication.objects.get(
            id=application_id,
            organization_id=organization_uuid,
            artifact=artifact,
        )
    except (
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        ArtifactApplication.DoesNotExist,
    ):
        _fail("DIRECT_REVIEW_INSPECT_COMPLETION_GRAPH_NOT_FOUND")
    from journeys.canonical_direct_review_application import (
        canonical_artifact_application_fence_hash,
    )

    if any(
        (
            run.work_items.count() != 2,
            AgentArtifact.objects.filter(team_run=run, work_item=account_item).count() != 1,
            AgentArtifact.objects.filter(team_run=run, work_item=source_item).count() != 1,
            ArtifactApplication.objects.filter(artifact=account_artifact).exists(),
            ArtifactApplication.objects.filter(artifact=artifact).count() != 1,
        )
    ):
        _fail("DIRECT_REVIEW_INSPECT_COMPLETION_GRAPH_CARDINALITY_DRIFT")
    try:
        account_payload = CanonicalRelatedTargetDiscoveryApplicationArtifactV1.model_validate(
            account_artifact.structured_payload
        )
        artifact_payload = CanonicalDirectReviewSourceVerificationArtifactV1.model_validate(
            artifact.structured_payload
        )
        candidate_id = _ref_uuid(
            run_input.candidate_observation_ref,
            prefix="search-candidate-observation:",
            code="DIRECT_REVIEW_INSPECT_CANDIDATE_REF_INVALID",
        )
    except (TypeError, ValueError):
        _fail("DIRECT_REVIEW_INSPECT_ARTIFACT_PAYLOAD_INVALID")
    application_hash = canonical_artifact_application_fence_hash(application)
    inspection_checks = (
        account_item.status != TeamWorkItemStatus.SUCCEEDED,
        account_item.assigned_role != AgentRole.ACCOUNT_RESEARCHER,
        account_item.output_artifact_ids != [str(account_artifact.id)],
        account_artifact.status != AgentArtifactStatus.ACCEPTED,
        account_artifact.producer_role != AgentRole.ACCOUNT_RESEARCHER,
        account_artifact.artifact_type
        != CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_TYPE_V1,
        account_artifact.schema_version
        != CANONICAL_RELATED_TARGET_DISCOVERY_APPLICATION_ARTIFACT_SCHEMA_V1,
        account_artifact.execution_mode != ExecutionMode.LIVE,
        account_artifact.simulation,
        account_artifact.scenario_id is not None,
        account_artifact.correlation_id != run.correlation_id,
        account_artifact.epistemic_classification != EpistemicClassification.VERIFIED_FACT,
        account_artifact.structured_payload != account_payload.model_dump(mode="json"),
        account_artifact.content_hash != canonical_payload_hash(account_payload),
        account_artifact.source_refs != list(account_payload.source_refs()),
        account_artifact.evidence_refs != [],
        account_artifact.reason_codes != list(account_payload.reason_codes),
        account_artifact.model_snapshot != "no-model-request-v1",
        account_artifact.prompt_version != "deterministic-target-discovery-application-v1",
        account_artifact.toolset_version != "no-tools-v1",
        account_artifact.policy_version != "canonical-related-target-discovery-application-v1",
        account_payload.organization_id != f"organization:{organization_uuid}",
        account_payload.team_run_id != f"team-run:{run_uuid}",
        account_payload.account_researcher_work_item_ref != f"team-work-item:{account_item.id}",
        account_payload.study_ref != artifact_payload.study_ref,
        account_payload.target_search_run_ref != artifact_payload.search_run_ref,
        account_payload.target_candidate_observation_ref
        != artifact_payload.candidate_observation_ref,
        account_payload.source_search_run_ref
        != artifact_payload.direct_relation_input.source_search_run_ref,
        account_payload.source_candidate_observation_ref
        != artifact_payload.direct_relation_input.source_candidate_observation_ref,
        account_payload.related_entity_observation_ref
        != artifact_payload.direct_relation_input.related_entity_observation_ref,
        account_payload.related_target_discovery_attempt_ref
        != artifact_payload.direct_relation_input.related_target_discovery_attempt_ref,
        account_payload.target_profile_attempt_ref
        != artifact_payload.identity_input.issuer_profile_attempt_ref,
        account_payload.target_identity_bundle_ref
        != artifact_payload.identity_input.identity_bundle_ref,
        account_payload.target_legal_entity_ref != artifact_payload.identity_input.legal_entity_ref,
        source_item.status != TeamWorkItemStatus.SUCCEEDED,
        source_item.assigned_role != AgentRole.SOURCE_VERIFIER,
        source_item.parent_work_item_id != account_item.id,
        artifact.status != AgentArtifactStatus.ACCEPTED,
        artifact.producer_role != AgentRole.SOURCE_VERIFIER,
        artifact.artifact_type != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_TYPE_V1,
        artifact.schema_version != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_ARTIFACT_SCHEMA_V1,
        artifact.execution_mode != ExecutionMode.LIVE,
        artifact.simulation,
        artifact.scenario_id is not None,
        artifact.correlation_id != run.correlation_id,
        artifact.structured_payload != artifact_payload.model_dump(mode="json"),
        artifact.content_hash != canonical_payload_hash(artifact_payload),
        artifact.source_refs != list(artifact_payload.all_source_refs()),
        artifact.evidence_refs != list(artifact_payload.evidence_snapshot_refs),
        artifact.model_snapshot != source_item.model_snapshot,
        artifact.prompt_version != source_item.prompt_version,
        artifact.toolset_version != source_item.toolset_version,
        artifact.policy_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1,
        artifact.reason_codes != list(artifact_payload.reason_codes),
        artifact_payload.organization_id != str(organization_uuid),
        artifact_payload.team_run_id != str(run_uuid),
        artifact_payload.account_researcher_work_item_ref != f"team-work-item:{account_item.id}",
        artifact_payload.source_verifier_work_item_ref != f"team-work-item:{source_item.id}",
        artifact_payload.candidate_observation_ref != run_input.candidate_observation_ref,
        artifact_payload.search_run_ref != run_input.search_run_ref,
        artifact_payload.study_ref != run_input.study_ref,
        artifact_payload.evidence_index_ref != run_input.evidence_index_ref,
        artifact_payload.evidence_index_hash != run_input.evidence_index_hash,
        artifact_payload.prompt_bundle_version != source_item.prompt_version,
        artifact_payload.model_bundle_version != source_item.model_snapshot,
        source_item.output_artifact_ids != [str(artifact.id)],
        result.proposal_receipt.artifact_content_hash != f"sha256:{artifact.content_hash}",
        application_hash != result.proposal_receipt.application_hash,
        application.application_type
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_APPLICATION_TYPE_V1,
        application.artifact_id != artifact.id,
        application.target_entity_type
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_TARGET_V1,
        application.target_entity_id != candidate_id,
        application.target_version != 1,
        application.application_service_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_SERVICE_VERSION_V1,
        application.policy_version
        != CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_PROPOSAL_POLICY_VERSION_V1,
        run.result_refs
        != [
            result.proposal_receipt.artifact_ref,
            result.proposal_receipt.application_ref,
        ],
    )
    if any(inspection_checks):
        _fail("DIRECT_REVIEW_INSPECT_COMPLETION_GRAPH_DRIFT")
    receipt = {
        "schema_version": "showra.canonical-direct-review-completion-inspection.v1",
        "organization_id": str(organization_uuid),
        "team_run_id": str(run_uuid),
        "account_researcher_work_item_id": str(account_item.id),
        "source_verifier_work_item_id": str(source_item.id),
        "source_verifier_artifact_id": str(artifact.id),
        "source_verifier_artifact_hash": artifact.content_hash,
        "source_verifier_proposal_application_id": str(application.id),
        "source_verifier_proposal_application_hash": application_hash,
        "result_hash": result_hash,
    }
    return DirectReviewCompletionInspectionV1(
        organization_id=str(organization_uuid),
        team_run_id=str(run_uuid),
        account_researcher_work_item_id=str(account_item.id),
        source_verifier_work_item_id=str(source_item.id),
        source_verifier_artifact_id=str(artifact.id),
        source_verifier_artifact_hash=artifact.content_hash,
        source_verifier_proposal_application_id=str(application.id),
        source_verifier_proposal_application_hash=application_hash,
        result_hash=result_hash,
        receipt_hash=f"sha256:{canonical_payload_hash(receipt)}",
    )


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageInspectionV1:
    organization_id: str
    case_id: str
    preview_version_id: str
    preview_status: str
    preview_url: str | None
    preview_accessible: bool
    checked_at: str
    materialization_receipt_hash: str
    disable_outbox_id: str | None
    disable_outbox_status: str | None
    disable_receipt_hash: str | None
    provider_send_count: int = 0
    customer_side_effect_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.controlled-private-page-inspection.v1",
            "organization_id": self.organization_id,
            "case_id": self.case_id,
            "preview_version_id": self.preview_version_id,
            "preview_status": self.preview_status,
            "preview_url": self.preview_url,
            "preview_accessible": self.preview_accessible,
            "checked_at": self.checked_at,
            "materialization_receipt_hash": self.materialization_receipt_hash,
            "disable_outbox_id": self.disable_outbox_id,
            "disable_outbox_status": self.disable_outbox_status,
            "disable_receipt_hash": self.disable_receipt_hash,
            "provider_send_count": self.provider_send_count,
            "customer_side_effect_count": self.customer_side_effect_count,
        }


def _exact_preview(
    *, case: ControlledPrivatePageCase, preview_id: UUID | None = None, lock: bool = False
) -> ControlledPrivatePagePreviewVersion:
    queryset = ControlledPrivatePagePreviewVersion.objects
    if lock:
        queryset = queryset.select_for_update()
    queryset = queryset.filter(organization_id=case.organization_id, page_case=case)
    if preview_id is not None:
        try:
            preview = queryset.get(id=preview_id)
        except ControlledPrivatePagePreviewVersion.DoesNotExist:
            _fail("CONTROLLED_PAGE_RECEIPT_PREVIEW_NOT_FOUND")
    else:
        previews = tuple(queryset.order_by("id")[:2])
        if len(previews) != 1:
            _fail("CONTROLLED_PAGE_RECEIPT_PREVIEW_UNIQUE_REQUIRED")
        preview = previews[0]
    expected_provider_binding = (
        f"{CONTROLLED_PRIVATE_PAGE_PROVIDER_ID_V1}@{CONTROLLED_PRIVATE_PAGE_PROVIDER_VERSION_V1}"
    )
    if (
        preview.version != 1
        or preview.subject_type != "CONTROLLED_PRIVATE_PAGE_CASE"
        or preview.subject_version != case.case_version
        or preview.subject_content_hash != case.case_content_hash
        or preview.authority_hash != case.authority_hash
        or preview.provider_binding_version != expected_provider_binding
        or preview.public_access
        or preview.delivery_authorization != "NONE"
        or preview.buyer_label_authorization != "NONE"
        or preview.customer_side_effects
    ):
        _fail("CONTROLLED_PAGE_RECEIPT_PREVIEW_DRIFT")
    try:
        preview.full_clean()
    except Exception:
        _fail("CONTROLLED_PAGE_RECEIPT_PREVIEW_DRIFT")
    return preview


def _exact_materialization_receipt(
    *, case: ControlledPrivatePageCase, preview: ControlledPrivatePagePreviewVersion
) -> dict[str, object]:
    run_input = _controlled_content_run_input(case)
    run_id, work_item_id = _controlled_content_ids(run_input)
    try:
        run = TeamRun.objects.get(id=run_id, organization_id=case.organization_id)
        work_item = TeamWorkItem.objects.get(
            id=work_item_id, organization_id=case.organization_id, team_run=run
        )
        artifact_id = _ref_uuid(
            preview.content_plan_artifact_ref,
            prefix="agent-artifact:",
            code="CONTROLLED_PAGE_RECEIPT_PLAN_ARTIFACT_INVALID",
        )
        application_id = _ref_uuid(
            preview.content_plan_application_ref,
            prefix="artifact-application:",
            code="CONTROLLED_PAGE_RECEIPT_PLAN_APPLICATION_INVALID",
        )
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization_id=case.organization_id,
            team_run=run,
            work_item=work_item,
        )
        application = ArtifactApplication.objects.get(
            id=application_id,
            organization_id=case.organization_id,
            artifact=artifact,
        )
    except (
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        ArtifactApplication.DoesNotExist,
    ):
        _fail("CONTROLLED_PAGE_RECEIPT_MATERIALIZATION_GRAPH_NOT_FOUND")
    try:
        accepted = load_accepted_controlled_private_page_content_plan(case=case)
    except Exception:
        _fail("CONTROLLED_PAGE_RECEIPT_ACCEPTED_PLAN_INVALID")
    if any(
        (
            run.execution_mode != ExecutionMode.LIVE,
            run.simulation,
            run.scenario_id is not None,
            run.status != TeamRunStatus.COMPLETED,
            run.outcome != TeamRunOutcome.PROGRESSED,
            run.completed_at is None,
            run.usage.get("schema_version") != CONTROLLED_PRIVATE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
            run.usage.get("run_input") != run_input.model_dump(mode="json"),
            work_item.status != TeamWorkItemStatus.SUCCEEDED,
            work_item.output_artifact_ids != [str(artifact.id)],
            artifact.status != AgentArtifactStatus.ACCEPTED,
            artifact.artifact_type != CONTROLLED_PRIVATE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
            application.application_type != CONTROLLED_PRIVATE_PAGE_CONTENT_APPLICATION_TYPE_V1,
            accepted.artifact.id != artifact.id,
            accepted.application.id != application.id,
            preview.content_plan_artifact_hash != f"sha256:{artifact.content_hash}",
            preview.content_plan_application_hash != f"sha256:{accepted.application_content_hash}",
            run.result_refs
            != [
                preview.content_plan_artifact_ref,
                preview.content_plan_application_ref,
                f"controlled-private-page-preview:{preview.id}",
            ],
        )
    ):
        _fail("CONTROLLED_PAGE_RECEIPT_MATERIALIZATION_GRAPH_DRIFT")
    return {
        "case_id": str(case.id),
        "preview_version_id": str(preview.id),
        "content_hash": preview.content_hash,
        "team_run_id": str(run.id),
        "content_plan_artifact_ref": preview.content_plan_artifact_ref,
        "content_plan_artifact_hash": preview.content_plan_artifact_hash,
        "content_plan_application_ref": preview.content_plan_application_ref,
        "content_plan_application_hash": preview.content_plan_application_hash,
        "status": preview.status,
    }


def _load_case(*, organization_id: UUID, case_id: UUID, lock: bool) -> ControlledPrivatePageCase:
    queryset = _case_queryset()
    if lock:
        queryset = queryset.select_for_update(of=("self",))
    try:
        return queryset.get(id=case_id, organization_id=organization_id)
    except ControlledPrivatePageCase.DoesNotExist:
        _fail("CONTROLLED_PAGE_RECEIPT_CASE_NOT_FOUND")


def _disable_receipt(
    outbox: ControlledPrivatePageDisableOutbox | None,
) -> tuple[str | None, str | None]:
    if outbox is None:
        return None, None
    document = {
        "outbox_id": str(outbox.id),
        "preview_version_id": str(outbox.preview_version_id),
        "status": outbox.status,
        "reason_code": outbox.reason_code,
        "attempt_count": outbox.attempt_count,
        "provider_page_version_ref": outbox.provider_page_version_ref,
        "completed_at": outbox.completed_at.isoformat() if outbox.completed_at else None,
    }
    return str(outbox.id), f"sha256:{canonical_payload_hash(document)}"


def _disable_outbox(
    *,
    case: ControlledPrivatePageCase,
    preview: ControlledPrivatePagePreviewVersion,
    lock: bool = False,
) -> ControlledPrivatePageDisableOutbox | None:
    queryset = ControlledPrivatePageDisableOutbox.objects
    if lock:
        queryset = queryset.select_for_update()
    try:
        return queryset.get(
            organization_id=case.organization_id,
            preview_version=preview,
            page_case=case,
        )
    except ControlledPrivatePageDisableOutbox.DoesNotExist:
        return None


def _case_authority_state(case: ControlledPrivatePageCase) -> str:
    """Revalidate immutable case structure, then classify mutable authority.

    A stale authority is a valid reason to close a private page, while a
    malformed immutable case is never safe to operate on.
    """

    try:
        case.full_clean()
    except Exception:
        _fail("CONTROLLED_PAGE_RECEIPT_CASE_DRIFT")
    try:
        _assert_case_current(case)
    except Exception:
        return "STALE"
    return "CURRENT"


def _inspection_checked_at() -> datetime:
    """Isolate the one accessibility clock from all receipt revalidation clocks."""

    return timezone.now()


@transaction.atomic
def inspect_controlled_private_page_v1(
    *, organization_id: UUID | str, case_id: UUID | str
) -> ControlledPrivatePageInspectionV1:
    """Inspect one exact PageCase and return a URL only while it remains current."""

    organization_uuid = _uuid(organization_id, code="CONTROLLED_PAGE_RECEIPT_ORGANIZATION_INVALID")
    case_uuid = _uuid(case_id, code="CONTROLLED_PAGE_RECEIPT_CASE_INVALID")
    # The case and preview locks are the visibility linearization point with
    # close_controlled_private_page_preview: once this function returns a URL,
    # a concurrent local disable could not already have committed.
    case = _load_case(organization_id=organization_uuid, case_id=case_uuid, lock=True)
    preview = _exact_preview(case=case, lock=True)
    materialization = _exact_materialization_receipt(case=case, preview=preview)
    current = _case_authority_state(case) == "CURRENT"
    # One point-in-time boundary keeps a page that expires exactly now from
    # yielding internally contradictory accessibility fields.
    checked_at = _inspection_checked_at()
    accessible = bool(
        current
        and preview.status == PageStatus.READY
        and preview.ready_at is not None
        and preview.ready_at <= checked_at
        and preview.expires_at > checked_at
    )
    outbox = _disable_outbox(case=case, preview=preview, lock=True)
    outbox_id, disable_hash = _disable_receipt(outbox)
    return ControlledPrivatePageInspectionV1(
        organization_id=str(organization_uuid),
        case_id=str(case_uuid),
        preview_version_id=str(preview.id),
        preview_status=preview.status,
        preview_url=preview.content_ref if accessible else None,
        preview_accessible=accessible,
        checked_at=checked_at.isoformat(),
        materialization_receipt_hash=f"sha256:{canonical_payload_hash(materialization)}",
        disable_outbox_id=outbox_id,
        disable_outbox_status=outbox.status if outbox else None,
        disable_receipt_hash=disable_hash,
    )


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageDisablePreflightV1:
    organization_id: str
    case_id: str
    preview_version_id: str
    reason_code: str
    state: str
    authority_state: str
    materialization_receipt_hash: str
    disable_outbox_id: str | None
    disable_outbox_status: str | None
    disable_outbox_provider_page_version_ref: str | None
    disable_outbox_attempt_count: int | None
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


def preflight_controlled_private_page_disable_v1(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
    preview_version_id: UUID | str,
    reason_code: str,
    lock: bool = False,
) -> ControlledPrivatePageDisablePreflightV1:
    organization_uuid = _uuid(organization_id, code="CONTROLLED_PAGE_DISABLE_ORGANIZATION_INVALID")
    case_uuid = _uuid(case_id, code="CONTROLLED_PAGE_DISABLE_CASE_INVALID")
    preview_uuid = _uuid(preview_version_id, code="CONTROLLED_PAGE_DISABLE_PREVIEW_INVALID")
    if reason_code not in _DISABLE_REASONS:
        _fail("CONTROLLED_PAGE_DISABLE_REASON_INVALID")
    case = _load_case(organization_id=organization_uuid, case_id=case_uuid, lock=lock)
    authority_state = _case_authority_state(case)
    preview = _exact_preview(case=case, preview_id=preview_uuid, lock=lock)
    materialization = _exact_materialization_receipt(case=case, preview=preview)
    outbox = _disable_outbox(case=case, preview=preview, lock=lock)
    if outbox is not None and outbox.reason_code != reason_code:
        _fail("CONTROLLED_PAGE_DISABLE_REASON_MISMATCH")
    if preview.status == PageStatus.DISABLED:
        if outbox is None or outbox.status != ControlledPrivatePageDisableStatus.SUCCEEDED:
            _fail("CONTROLLED_PAGE_DISABLE_COMPLETION_DRIFT")
        state = "ALREADY_DISABLED"
    elif preview.status == PageStatus.BLOCKED:
        if outbox is None:
            _fail("CONTROLLED_PAGE_DISABLE_OUTBOX_REQUIRED")
        state = "PENDING_RECONCILIATION"
    else:
        if outbox is not None:
            _fail("CONTROLLED_PAGE_DISABLE_OUTBOX_DRIFT")
        state = "READY"
    return ControlledPrivatePageDisablePreflightV1(
        organization_id=str(organization_uuid),
        case_id=str(case_uuid),
        preview_version_id=str(preview_uuid),
        reason_code=reason_code,
        state=state,
        authority_state=authority_state,
        materialization_receipt_hash=f"sha256:{canonical_payload_hash(materialization)}",
        disable_outbox_id=str(outbox.id) if outbox else None,
        disable_outbox_status=outbox.status if outbox else None,
        disable_outbox_provider_page_version_ref=(
            outbox.provider_page_version_ref if outbox else None
        ),
        disable_outbox_attempt_count=outbox.attempt_count if outbox else None,
    )


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageDisableExecutionV1:
    preflight: ControlledPrivatePageDisablePreflightV1
    final_inspection: ControlledPrivatePageInspectionV1
    local_disable_written: bool
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


@transaction.atomic
def execute_controlled_private_page_disable_v1(
    *,
    organization_id: UUID | str,
    case_id: UUID | str,
    preview_version_id: UUID | str,
    reason_code: str,
) -> ControlledPrivatePageDisableExecutionV1:
    """Close exact local eligibility and write the existing durable outbox only."""

    preflight = preflight_controlled_private_page_disable_v1(
        organization_id=organization_id,
        case_id=case_id,
        preview_version_id=preview_version_id,
        reason_code=reason_code,
        lock=True,
    )
    if preflight.state in {"ALREADY_DISABLED", "PENDING_RECONCILIATION"}:
        inspection = inspect_controlled_private_page_v1(
            organization_id=preflight.organization_id,
            case_id=preflight.case_id,
        )
        return ControlledPrivatePageDisableExecutionV1(
            preflight=preflight,
            final_inspection=inspection,
            local_disable_written=False,
        )
    try:
        close_controlled_private_page_preview(
            organization_id=preflight.organization_id,
            preview_version_id=preflight.preview_version_id,
            reason_code=reason_code,
            enqueue=False,
        )
    except TypeError as exc:  # pragma: no cover - guards accidental API regression
        raise ControlledPrivatePageReceiptOperationError(
            "CONTROLLED_PAGE_DISABLE_SERVICE_SIGNATURE_DRIFT"
        ) from exc
    inspection = inspect_controlled_private_page_v1(
        organization_id=preflight.organization_id,
        case_id=preflight.case_id,
    )
    if (
        inspection.preview_status != PageStatus.BLOCKED
        or inspection.disable_outbox_id is None
        or inspection.disable_outbox_status != ControlledPrivatePageDisableStatus.PENDING
    ):
        _fail("CONTROLLED_PAGE_DISABLE_OUTBOX_NOT_DURABLE")
    return ControlledPrivatePageDisableExecutionV1(
        preflight=preflight,
        final_inspection=inspection,
        local_disable_written=True,
    )


__all__ = [
    "ControlledPrivatePageDisableExecutionV1",
    "ControlledPrivatePageDisablePreflightV1",
    "ControlledPrivatePageInspectionV1",
    "ControlledPrivatePageReceiptOperationError",
    "DirectReviewCompletionInspectionV1",
    "execute_controlled_private_page_disable_v1",
    "inspect_controlled_private_page_v1",
    "inspect_direct_review_completion_v1",
    "preflight_controlled_private_page_disable_v1",
]
