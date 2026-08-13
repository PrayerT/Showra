"""Production Django/Page adapter for the qualified-Journey content lane.

The proposal ledger and the Catalog page application deliberately stay two
separate boundaries.  This adapter composes them without letting the model
author copy, choose identifiers, or call a provider.  Before page I/O it
re-reads the accepted ``AgentArtifact`` and ``ArtifactApplication`` exactly;
the existing Journey application service then revalidates the mutable
Mandate/Campaign/runtime/ProductTruth fence around every Catalog operation.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Value
from django.utils import timezone
from pydantic import ValidationError as PydanticValidationError

from experiments.models import AutopilotCampaignStatus
from journeys.live_page_services import (
    LIVE_PAGE_OPERATION,
    LivePageContentPlanBinding,
    disable_live_page_only,
    live_page_provider_attempt_count_v1,
    materialize_live_page_from_content_specialist,
    reconcile_live_page_only_orphans,
)
from journeys.models import (
    AutomationStopLatch,
    PageStatus,
    PersonalizedPageVersion,
    ProspectJourney,
)
from portfolio.models import CatalogLinkStatus, ProductSnapshot
from providers.catalog_showra_page import catalog_showra_page_provider_from_settings
from providers.contracts import (
    ExecutionMode as ProviderExecutionMode,
)
from providers.contracts import (
    PageCreateRequest,
    PageEvent,
    PageValidationResult,
    PageVersionResult,
    PageWebhookEnvelope,
    PublishedPage,
    ShowraPageProvider,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus

from .live_page_content_contracts import (
    LandingSemanticProposalV1,
    canonical_live_page_content_hash,
)
from .live_page_content_django_port import (
    LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1,
    LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
    LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
    LIVE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
    LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
    LIVE_PAGE_CONTENT_POLICY_V1,
    LivePageContentDjangoPortError,
    load_content_research_input,
    persist_and_apply_landing_proposal,
)
from .live_page_content_runtime_contracts import (
    LandingProposalApplicationReceiptV1,
    LandingProposalWriteV1,
    LivePageContentFailureReceiptV1,
    LivePageContentFailureRequestV1,
    LivePageContentFailureStageV1,
    LivePageContentFinalizeReceiptV1,
    LivePageContentFinalizeRequestV1,
    LivePageContentMaterializationReceiptV1,
    LivePageContentMaterializationRequestV1,
    LivePageContentRunInputV1,
    canonical_live_page_content_runtime_hash,
)

LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1 = "live_page_content_finalization_v1"
LIVE_PAGE_CONTENT_RESULT_USAGE_KEY_V1 = "live_page_content_result_v1"
LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1 = "live_page_content_failure_v1"
LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1 = "live_page_content_terminal_failure_v1"

_UUID_REF = re.compile(
    r"^(?P<prefix>[a-z][a-z0-9-]*):"
    r"(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12})$"
)
_OPERATION_REF = re.compile(r"^live-page-content-operation:(?P<hex>[0-9a-f]{32})$")
_SAFE_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,119}$")
_SETTLED_PAGE_PROVIDER_ATTEMPT_CODE = re.compile(r"^PAGE_IO_[1-4]:")


def _fail(reason_code: str, message: str) -> None:
    raise LivePageContentDjangoPortError(reason_code, message)


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    if not isinstance(value, str):
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} is not text")
    match = _UUID_REF.fullmatch(value)
    if match is None or match.group("prefix") != prefix:
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} is not canonical")
    parsed = uuid.UUID(match.group("uuid"))
    if str(parsed) != match.group("uuid"):
        _fail("LIVE_PAGE_CONTENT_REFERENCE_INVALID", f"{field} is not canonical")
    return parsed


def _logical_operation_id(value: str) -> uuid.UUID:
    match = _OPERATION_REF.fullmatch(value)
    if match is None:
        _fail(
            "LIVE_PAGE_CONTENT_OPERATION_INVALID",
            "logical operation ref is not the Workflow-derived value",
        )
    return uuid.UUID(hex=match.group("hex"))


def _application_hash(application: ArtifactApplication, artifact_ref: str) -> str:
    return canonical_live_page_content_runtime_hash(
        {
            "artifact_ref": artifact_ref,
            "artifact_content_hash": application.artifact.content_hash,
            "application_ref": f"artifact-application:{application.id}",
            "application_type": application.application_type,
            "target_entity_type": application.target_entity_type,
            "target_entity_id": str(application.target_entity_id),
            "target_version": application.target_version,
            "application_service_version": application.application_service_version,
            "policy_version": application.policy_version,
        }
    )


@dataclass(frozen=True, slots=True)
class _AcceptedContentPlan:
    organization_id: uuid.UUID
    journey_id: uuid.UUID
    catalog_organization_id: str
    content_plan: LivePageContentPlanBinding


@dataclass(slots=True)
class _ProviderAttemptCounter:
    create_calls: int = 0
    publish_calls: int = 0
    validate_calls: int = 0
    disable_calls: int = 0

    @property
    def provider_call_count(self) -> int:
        return self.create_calls + self.publish_calls + self.validate_calls + self.disable_calls


class _CountingShowraPageProvider:
    """Count attempted Catalog operations, including compensation disable."""

    def __init__(self, provider: ShowraPageProvider) -> None:
        if not isinstance(provider, ShowraPageProvider):
            _fail("LIVE_PAGE_CONTENT_PROVIDER_INVALID", "page Provider is unavailable")
        self._provider = provider
        self.create_calls = 0
        self.publish_calls = 0
        self.validate_calls = 0
        self.disable_calls = 0

    @property
    def provider_call_count(self) -> int:
        return self.create_calls + self.publish_calls + self.validate_calls + self.disable_calls

    def capabilities(self):
        return self._provider.capabilities()

    def create(self, request: PageCreateRequest) -> PageVersionResult:
        self.create_calls += 1
        return self._provider.create(request)

    def publish(self, page_version_id: str) -> PublishedPage:
        self.publish_calls += 1
        return self._provider.publish(page_version_id)

    def validate(self, page_version_id: str) -> PageValidationResult:
        self.validate_calls += 1
        return self._provider.validate(page_version_id)

    def disable(self, page_version_id: str, reason: str) -> None:
        self.disable_calls += 1
        self._provider.disable(page_version_id, reason)

    def handle_webhook(self, payload: PageWebhookEnvelope) -> PageEvent:
        return self._provider.handle_webhook(payload)


PageProviderFactory = Callable[..., ShowraPageProvider]


def _default_page_provider_factory(
    *,
    catalog_organization_id: str,
    execution_mode: ProviderExecutionMode,
) -> ShowraPageProvider:
    return catalog_showra_page_provider_from_settings(
        catalog_organization_id=catalog_organization_id,
        execution_mode=execution_mode,
    )


def _load_accepted_content_plan(
    request: LivePageContentMaterializationRequestV1,
) -> _AcceptedContentPlan:
    run = request.run_input
    organization_id = _uuid_ref(
        run.organization_id,
        prefix="organization",
        field="organization_id",
    )
    journey_id = _uuid_ref(run.journey_ref, prefix="prospect-journey", field="journey_ref")
    run_id = _uuid_ref(run.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_ref(
        run.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    artifact_id = _uuid_ref(
        request.artifact_ref,
        prefix="agent-artifact",
        field="artifact_ref",
    )
    application_id = _uuid_ref(
        request.application_ref,
        prefix="artifact-application",
        field="application_ref",
    )
    product_id = _uuid_ref(
        run.product_snapshot_ref,
        prefix="product-snapshot",
        field="product_snapshot_ref",
    )
    try:
        team_run = TeamRun.objects.get(id=run_id, organization_id=organization_id)
        work_item = TeamWorkItem.objects.get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
        application = ArtifactApplication.objects.select_related("artifact").get(
            id=application_id,
            organization_id=organization_id,
        )
        artifact = application.artifact
        journey = ProspectJourney.objects.get(id=journey_id, organization_id=organization_id)
        product = ProductSnapshot.objects.select_related(
            "portfolio_snapshot__catalog_organization_link"
        ).get(id=product_id, organization_id=organization_id)
    except (
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        ArtifactApplication.DoesNotExist,
        ProspectJourney.DoesNotExist,
        ProductSnapshot.DoesNotExist,
    ) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_APPLICATION_NOT_FOUND",
            "accepted proposal lineage is unavailable",
        ) from exc

    try:
        persisted_run = LivePageContentRunInputV1.model_validate(team_run.usage["run_input"])
        proposal = LandingSemanticProposalV1.model_validate(artifact.structured_payload)
    except (KeyError, PydanticValidationError, TypeError, ValueError) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_APPLICATION_INVALID",
            "accepted proposal or run ledger is invalid",
        ) from exc

    artifact_ref = f"agent-artifact:{artifact.id}"
    expected_source_refs = [
        run.journey_ref,
        run.qualification_snapshot_ref,
        run.product_snapshot_ref,
        run.promotion_assessment_ref,
    ]
    expected_evidence_refs = list(
        dict.fromkeys((*proposal.account_evidence_refs, *proposal.selected_claim_evidence_refs))
    )
    expected_reason_codes = list(dict.fromkeys((*proposal.unknown_codes, *proposal.risk_codes)))
    application_hash = _application_hash(application, artifact_ref)
    journey_version_matches = journey.version == run.journey_version or (
        journey.version == run.journey_version + 1
        and journey.personalized_page_version_id is not None
    )
    link = product.portfolio_snapshot.catalog_organization_link
    if any(
        (
            persisted_run != run,
            team_run.execution_mode != ExecutionMode.LIVE,
            team_run.simulation,
            team_run.scenario_id is not None,
            team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED},
            team_run.child_workflow_id != run.workflow_id,
            work_item.status != TeamWorkItemStatus.SUCCEEDED,
            work_item.assigned_role != AgentRole.CONTENT_SPECIALIST,
            work_item.team_run_id != team_run.id,
            artifact.id != artifact_id,
            artifact.organization_id != organization_id,
            artifact.team_run_id != team_run.id,
            artifact.work_item_id != work_item.id,
            artifact.execution_mode != ExecutionMode.LIVE,
            artifact.simulation,
            artifact.scenario_id is not None,
            artifact.correlation_id != team_run.correlation_id,
            artifact.producer_role != AgentRole.CONTENT_SPECIALIST,
            artifact.artifact_type != LIVE_PAGE_CONTENT_ARTIFACT_TYPE_V1,
            artifact.schema_version != LIVE_PAGE_CONTENT_ARTIFACT_SCHEMA_V1,
            artifact.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE,
            artifact.model_snapshot != run.model_bundle_version,
            artifact.prompt_version != run.prompt_bundle_version,
            artifact.toolset_version != run.toolset_version,
            artifact.policy_version != run.policy_bundle_version,
            artifact.status != AgentArtifactStatus.ACCEPTED,
            artifact.source_refs != expected_source_refs,
            artifact.evidence_refs != expected_evidence_refs,
            artifact.reason_codes != expected_reason_codes,
            artifact.content_hash != canonical_live_page_content_hash(proposal),
            request.proposal_ref != proposal.proposal_ref,
            request.proposal_hash != artifact.content_hash,
            request.artifact_ref != artifact_ref,
            request.artifact_content_hash != artifact.content_hash,
            application.artifact_id != artifact.id,
            application.execution_mode != ExecutionMode.LIVE,
            application.simulation,
            application.scenario_id is not None,
            application.correlation_id != team_run.correlation_id,
            application.application_type != LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
            application.target_entity_type != "ProspectJourney",
            application.target_entity_id != journey.id,
            application.target_version != run.journey_version,
            application.application_service_version != LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1,
            application.policy_version != LIVE_PAGE_CONTENT_POLICY_V1,
            request.application_content_hash != application_hash,
            not journey_version_matches,
            journey.product_snapshot_id != product.id,
            product.execution_mode != ExecutionMode.LIVE,
            product.simulation,
            product.scenario_id is not None,
            product.content_hash.removeprefix("sha256:") != run.product_snapshot_hash,
            link.organization_id != organization_id,
            link.status != CatalogLinkStatus.ACTIVE,
            link.contract_version != "1.0",
            request.template_version != run.template_version,
            request.action_version != run.page_action_version,
        )
    ):
        _fail(
            "LIVE_PAGE_CONTENT_APPLICATION_DRIFT",
            "accepted Artifact/Application crossed its frozen Journey or ProductTruth scope",
        )
    return _AcceptedContentPlan(
        organization_id=organization_id,
        journey_id=journey_id,
        catalog_organization_id=str(link.catalog_organization_id),
        content_plan=LivePageContentPlanBinding(
            artifact_ref=artifact_ref,
            artifact_content_hash=artifact.content_hash,
            application_ref=f"artifact-application:{application.id}",
            application_content_hash=application_hash,
            proposal=proposal,
        ),
    )


def _page_receipt(
    request: LivePageContentMaterializationRequestV1,
    *,
    result,
    provider_call_count: int,
) -> LivePageContentMaterializationReceiptV1:
    try:
        page = PersonalizedPageVersion.objects.get(
            id=result.page_version_id,
            organization_id=_uuid_ref(
                request.run_input.organization_id,
                prefix="organization",
                field="organization_id",
            ),
            journey_id=_uuid_ref(
                request.run_input.journey_ref,
                prefix="prospect-journey",
                field="journey_ref",
            ),
        )
    except PersonalizedPageVersion.DoesNotExist as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_PAGE_RECEIPT_MISSING",
            "materialized private page is not in the Growth ledger",
        ) from exc
    if any(
        (
            provider_call_count != (3 if result.created else 0),
            page.version < 1,
            page.status != PageStatus.READY,
            page.public_access,
            page.provider_page_version_ref != result.provider_page_version_ref,
            page.content_ref != result.content_ref,
            page.content_hash != result.content_hash,
            page.expires_at != result.expires_at,
            page.template_version != request.template_version,
            page.product_snapshot_id
            != _uuid_ref(
                request.run_input.product_snapshot_ref,
                prefix="product-snapshot",
                field="product_snapshot_ref",
            ),
        )
    ):
        _fail(
            "LIVE_PAGE_CONTENT_PAGE_RECEIPT_DRIFT",
            "Catalog page result does not match the committed Growth page ledger",
        )
    return LivePageContentMaterializationReceiptV1(
        organization_id=request.run_input.organization_id,
        team_run_id=request.run_input.team_run_id,
        journey_ref=request.run_input.journey_ref,
        journey_version=request.run_input.journey_version,
        proposal_hash=request.proposal_hash,
        application_ref=request.application_ref,
        application_content_hash=request.application_content_hash,
        page_ref=f"personalized-page-version:{page.id}",
        page_version=page.version,
        page_content_hash=page.content_hash.removeprefix("sha256:"),
        expires_at=page.expires_at,
        created=result.created,
        # The receipt is the durable logical-operation truth.  ``created``
        # still distinguishes this Activity invocation from an idempotent
        # replay, while totals remain stable across response-loss recovery.
        provider_call_count=3,
        external_write_count=1,
    )


def _safe_error_code(exc: BaseException) -> str:
    for attribute in ("reason_code", "code"):
        value = getattr(exc, attribute, "")
        if isinstance(value, str):
            candidate = value.strip().upper()
            if _SAFE_ERROR_CODE.fullmatch(candidate) is not None:
                return candidate
    candidate = re.sub(r"[^A-Z0-9]+", "_", type(exc).__name__.upper()).strip("_")
    return candidate[:120] if _SAFE_ERROR_CODE.fullmatch(candidate[:120]) else "UNKNOWN_ERROR"


@transaction.atomic
def _record_materialization_failure(
    run_input: LivePageContentRunInputV1,
    *,
    request_hash: str,
    error_code: str,
    counter: _CountingShowraPageProvider | _ProviderAttemptCounter,
) -> None:
    organization_id = _uuid_ref(
        run_input.organization_id,
        prefix="organization",
        field="organization_id",
    )
    run_id = _uuid_ref(run_input.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_ref(
        run_input.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
    except (TeamRun.DoesNotExist, TeamWorkItem.DoesNotExist) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_FAILURE_LEDGER_MISSING",
            "failed run ledger is unavailable",
        ) from exc
    if team_run.usage.get("run_input") != run_input.model_dump(mode="json"):
        _fail("LIVE_PAGE_CONTENT_RUN_STALE", "failed run input drifted")
    if counter.provider_call_count > run_input.page_provider_call_limit:
        _fail(
            "LIVE_PAGE_CONTENT_PROVIDER_BUDGET_EXCEEDED",
            "page Provider attempts exceeded the frozen compensation budget",
        )
    journey_id = _uuid_ref(
        run_input.journey_ref,
        prefix="prospect-journey",
        field="journey_ref",
    )
    (
        durable_provider_call_count,
        durable_provider_call_count_exact,
        durable_external_write_count,
        durable_external_write_outcome_unknown,
    ) = _terminal_page_attempt_truth(
        run=run_input,
        organization_id=organization_id,
        journey_id=journey_id,
    )
    provider_call_count = max(
        counter.provider_call_count,
        durable_provider_call_count,
    )
    if provider_call_count > run_input.page_provider_call_limit:
        _fail(
            "LIVE_PAGE_CONTENT_PROVIDER_BUDGET_EXCEEDED",
            "durable page Provider attempts exceeded the frozen compensation budget",
        )
    provider_call_count_exact = bool(
        durable_provider_call_count_exact
        and durable_provider_call_count >= counter.provider_call_count
    )
    # Calling ``create`` is not proof that an external write is durable: a
    # timeout/connection loss can occur after request transmission but before
    # any signed target receipt.  Only the durable target/result_ref may turn
    # this into a known write; otherwise the outcome remains explicitly
    # unknown.
    external_write_count = durable_external_write_count
    external_write_outcome_unknown = bool(
        durable_external_write_outcome_unknown and external_write_count == 0
    )
    failure = {
        "schema_version": "showra.growth.live-page-content-failure.v1",
        "stage": "PRIVATE_PAGE_MATERIALIZATION",
        "request_hash": request_hash,
        "error_code": error_code,
        # These are logical-operation totals (or conservative admitted-call
        # upper bounds), not merely the counters from this Activity attempt.
        # Temporal can retry after a response loss while the durable page
        # operation already contains PAGE_IO_n and an upstream target.
        "provider_call_count": provider_call_count,
        "provider_call_count_exact": provider_call_count_exact,
        "provider_create_call_count": counter.create_calls,
        "provider_publish_call_count": counter.publish_calls,
        "provider_validate_call_count": counter.validate_calls,
        "provider_disable_call_count": counter.disable_calls,
        "external_write_count": external_write_count,
        "external_write_outcome_unknown": external_write_outcome_unknown,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    existing = team_run.usage.get(LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1)
    if existing is not None:
        if (
            not isinstance(existing, Mapping)
            or existing.get("request_hash") != request_hash
            or team_run.status != TeamRunStatus.FAILED
        ):
            _fail(
                "LIVE_PAGE_CONTENT_FAILURE_LEDGER_CONFLICT",
                "failed page materialization replay drifted",
            )
        return
    if (
        team_run.status == TeamRunStatus.FAILED
        and LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1 in team_run.usage
    ):
        # A server-side Activity timeout can close the Workflow while a sync
        # HTTP call is still returning in its worker thread.  The terminal
        # finalizer must not steal the IN_PROGRESS page claim; likewise the
        # finishing Activity must not overwrite that already-durable terminal
        # receipt.  Its page operation can still record/compensate the target.
        return
    if team_run.status != TeamRunStatus.RUNNING or work_item.status not in {
        TeamWorkItemStatus.RUNNING,
        TeamWorkItemStatus.SUCCEEDED,
    }:
        _fail(
            "LIVE_PAGE_CONTENT_FAILURE_STATE_CONFLICT",
            "page failure cannot overwrite a terminal run",
        )
    usage = dict(team_run.usage)
    usage[LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1] = failure
    team_run.usage = usage
    team_run.status = TeamRunStatus.FAILED
    team_run.outcome = TeamRunOutcome.DEGRADED
    team_run.error_code = error_code
    team_run.completed_at = timezone.now()
    team_run.full_clean()
    team_run.save(
        update_fields=[
            "usage",
            "status",
            "outcome",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )
    work_item.status = TeamWorkItemStatus.FAILED
    work_item.error_code = error_code
    work_item.save(update_fields=["status", "error_code", "updated_at"])


def _terminal_page_attempt_truth(
    *,
    run: LivePageContentRunInputV1,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
) -> tuple[int, bool, int, bool]:
    """Recover conservative Provider/write truth after an Activity response loss."""

    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            operation_type=LIVE_PAGE_OPERATION,
            logical_operation_id=f"live-page:{journey_id}",
            action_version=run.page_action_version,
        )
        .order_by("-started_at", "id")
        .first()
    )
    if record is None:
        return 0, True, 0, False
    target_known = record.target_entity_id is not None or record.result_ref.startswith(
        ("catalog-page-version:", "catalog-page-version-disabled:")
    )
    if record.status == IdempotencyStatus.SUCCEEDED:
        return 3, True, 1, False
    attempted = live_page_provider_attempt_count_v1(record.error_code)
    if attempted is None:
        # Legacy or corrupted operation rows cannot be reported as exact.  The
        # durable target is still a safe lower bound for one external write.
        return int(target_known), False, int(target_known), not target_known
    external_write_count = int(target_known)
    return (
        attempted,
        bool(
            record.status != IdempotencyStatus.IN_PROGRESS
            and _SETTLED_PAGE_PROVIDER_ATTEMPT_CODE.match(record.error_code)
        ),
        external_write_count,
        attempted > 0 and not target_known,
    )


@transaction.atomic
def _fail_live_page_content_run(
    request: LivePageContentFailureRequestV1,
) -> LivePageContentFailureReceiptV1:
    """Close any non-cancellation Workflow failure in the durable run ledger."""

    run = request.run_input
    organization_id = _uuid_ref(
        run.organization_id,
        prefix="organization",
        field="organization_id",
    )
    run_id = _uuid_ref(run.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_ref(
        run.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
    except (TeamRun.DoesNotExist, TeamWorkItem.DoesNotExist) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_FAILURE_LEDGER_MISSING",
            "failed run ledger is unavailable",
        ) from exc
    if (
        team_run.usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1
        or team_run.usage.get("run_input") != run.model_dump(mode="json")
        or team_run.child_workflow_id != run.workflow_id
        or work_item.assigned_role != AgentRole.CONTENT_SPECIALIST
    ):
        _fail("LIVE_PAGE_CONTENT_RUN_STALE", "terminal failure crossed its frozen run")

    request_hash = canonical_live_page_content_runtime_hash(request)
    stored = team_run.usage.get(LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1)
    if stored is not None:
        if not isinstance(stored, Mapping) or stored.get("request_hash") != request_hash:
            _fail(
                "LIVE_PAGE_CONTENT_FAILURE_LEDGER_CONFLICT",
                "terminal failure replay drifted",
            )
        try:
            receipt = LivePageContentFailureReceiptV1.model_validate(stored["receipt"])
        except (KeyError, PydanticValidationError, TypeError, ValueError) as exc:
            raise LivePageContentDjangoPortError(
                "LIVE_PAGE_CONTENT_FAILURE_LEDGER_INVALID",
                "terminal failure receipt is invalid",
            ) from exc
        return receipt.model_copy(update={"created": False})

    materialization_failure = team_run.usage.get(LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1)
    provider_call_count = 0
    provider_call_count_exact = True
    external_write_count = 0
    external_write_outcome_unknown = False
    if isinstance(materialization_failure, Mapping):
        raw_provider_calls = materialization_failure.get("provider_call_count")
        raw_provider_calls_exact = materialization_failure.get(
            "provider_call_count_exact",
            True,
        )
        raw_external_writes = materialization_failure.get(
            "external_write_count",
            materialization_failure.get("provider_create_call_count"),
        )
        raw_external_write_unknown = materialization_failure.get(
            "external_write_outcome_unknown",
            False,
        )
        if (
            not isinstance(raw_provider_calls, int)
            or isinstance(raw_provider_calls, bool)
            or not 0 <= raw_provider_calls <= run.page_provider_call_limit
            or not isinstance(raw_provider_calls_exact, bool)
            or not isinstance(raw_external_writes, int)
            or isinstance(raw_external_writes, bool)
            or raw_external_writes not in {0, 1}
            or not isinstance(raw_external_write_unknown, bool)
            or (raw_external_write_unknown and raw_external_writes != 0)
        ):
            _fail(
                "LIVE_PAGE_CONTENT_FAILURE_LEDGER_INVALID",
                "materialization failure counters are invalid",
            )
        journey_id = _uuid_ref(
            run.journey_ref,
            prefix="prospect-journey",
            field="journey_ref",
        )
        (
            durable_provider_calls,
            durable_provider_calls_exact,
            durable_external_writes,
            durable_external_write_unknown,
        ) = _terminal_page_attempt_truth(
            run=run,
            organization_id=organization_id,
            journey_id=journey_id,
        )
        provider_call_count = max(raw_provider_calls, durable_provider_calls)
        provider_call_count_exact = bool(
            raw_provider_calls_exact
            and durable_provider_calls_exact
            and raw_provider_calls == durable_provider_calls
        )
        external_write_count = max(raw_external_writes, durable_external_writes)
        external_write_outcome_unknown = bool(
            external_write_count == 0
            and (raw_external_write_unknown or durable_external_write_unknown)
        )
    elif request.stage is LivePageContentFailureStageV1.FINALIZE_RUN:
        journey_id = _uuid_ref(run.journey_ref, prefix="prospect-journey", field="journey_ref")
        page_exists = PersonalizedPageVersion.objects.filter(
            organization_id=organization_id,
            journey_id=journey_id,
            status=PageStatus.READY,
            public_access=False,
        ).exists()
        if page_exists:
            provider_call_count = 3
            external_write_count = 1
        else:
            (
                provider_call_count,
                provider_call_count_exact,
                external_write_count,
                external_write_outcome_unknown,
            ) = _terminal_page_attempt_truth(
                run=run,
                organization_id=organization_id,
                journey_id=journey_id,
            )
    elif request.stage in {
        LivePageContentFailureStageV1.MATERIALIZE_PRIVATE_PAGE,
        LivePageContentFailureStageV1.WORKFLOW_DEADLINE,
    }:
        journey_id = _uuid_ref(run.journey_ref, prefix="prospect-journey", field="journey_ref")
        (
            provider_call_count,
            provider_call_count_exact,
            external_write_count,
            external_write_outcome_unknown,
        ) = _terminal_page_attempt_truth(
            run=run,
            organization_id=organization_id,
            journey_id=journey_id,
        )

    completion_can_be_failed = request.stage in {
        LivePageContentFailureStageV1.FINALIZE_RUN,
        LivePageContentFailureStageV1.WORKFLOW_DEADLINE,
    }
    if team_run.status == TeamRunStatus.COMPLETED and not completion_can_be_failed:
        _fail(
            "LIVE_PAGE_CONTENT_FAILURE_STATE_CONFLICT",
            "a completed page-content run cannot be failed",
        )
    if team_run.status not in {
        TeamRunStatus.QUEUED,
        TeamRunStatus.RUNNING,
        TeamRunStatus.COMPLETED,
        TeamRunStatus.FAILED,
    }:
        _fail(
            "LIVE_PAGE_CONTENT_FAILURE_STATE_CONFLICT",
            "terminal failure cannot overwrite this run state",
        )
    if team_run.status == TeamRunStatus.FAILED and not isinstance(
        materialization_failure,
        Mapping,
    ):
        _fail(
            "LIVE_PAGE_CONTENT_FAILURE_STATE_CONFLICT",
            "failed run has no matching materialization failure ledger",
        )

    receipt = LivePageContentFailureReceiptV1(
        organization_id=run.organization_id,
        team_run_id=run.team_run_id,
        stage=request.stage,
        error_code=request.error_code,
        failure_hash=request.failure_hash,
        created=True,
        provider_call_count=provider_call_count,
        provider_call_count_exact=provider_call_count_exact,
        external_write_count=external_write_count,
        external_write_outcome_unknown=external_write_outcome_unknown,
    )
    usage = dict(team_run.usage)
    usage[LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1] = {
        "idempotency_key": request.idempotency_key,
        "request_hash": request_hash,
        "receipt": receipt.model_dump(mode="json"),
    }
    team_run.usage = usage
    if team_run.status in {
        TeamRunStatus.QUEUED,
        TeamRunStatus.RUNNING,
        TeamRunStatus.COMPLETED,
    }:
        team_run.status = TeamRunStatus.FAILED
        team_run.outcome = TeamRunOutcome.DEGRADED
        team_run.error_code = request.error_code
        team_run.completed_at = timezone.now()
    team_run.full_clean()
    team_run.save(
        update_fields=[
            "usage",
            "status",
            "outcome",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )
    if work_item.status != TeamWorkItemStatus.FAILED:
        if work_item.status not in {
            TeamWorkItemStatus.QUEUED,
            TeamWorkItemStatus.RUNNING,
            TeamWorkItemStatus.RETRY_WAIT,
            TeamWorkItemStatus.SUCCEEDED,
        }:
            _fail(
                "LIVE_PAGE_CONTENT_FAILURE_STATE_CONFLICT",
                "terminal failure cannot overwrite this WorkItem state",
            )
        work_item.status = TeamWorkItemStatus.FAILED
        work_item.error_code = request.error_code
        work_item.save(update_fields=["status", "error_code", "updated_at"])
    return receipt


def _validate_final_result(
    request: LivePageContentFinalizeRequestV1,
) -> tuple[TeamRun, TeamWorkItem]:
    result = request.result
    run = result.run_input
    organization_id = _uuid_ref(
        run.organization_id,
        prefix="organization",
        field="organization_id",
    )
    run_id = _uuid_ref(run.team_run_id, prefix="team-run", field="team_run_id")
    work_item_id = _uuid_ref(
        run.work_item_ref,
        prefix="team-work-item",
        field="work_item_ref",
    )
    artifact_id = _uuid_ref(
        result.application_receipt.artifact_ref,
        prefix="agent-artifact",
        field="artifact_ref",
    )
    application_id = _uuid_ref(
        result.application_receipt.application_ref,
        prefix="artifact-application",
        field="application_ref",
    )
    page_id = _uuid_ref(
        result.materialization_receipt.page_ref,
        prefix="personalized-page-version",
        field="page_ref",
    )
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=run_id,
            organization_id=organization_id,
        )
        work_item = TeamWorkItem.objects.select_for_update().get(
            id=work_item_id,
            organization_id=organization_id,
            team_run=team_run,
        )
        artifact = AgentArtifact.objects.get(
            id=artifact_id,
            organization_id=organization_id,
            team_run=team_run,
            work_item=work_item,
        )
        application = ArtifactApplication.objects.select_related("artifact").get(
            id=application_id,
            organization_id=organization_id,
            artifact=artifact,
        )
        page = PersonalizedPageVersion.objects.get(
            id=page_id,
            organization_id=organization_id,
            journey_id=_uuid_ref(
                run.journey_ref,
                prefix="prospect-journey",
                field="journey_ref",
            ),
        )
    except (
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        ArtifactApplication.DoesNotExist,
        PersonalizedPageVersion.DoesNotExist,
    ) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_FINALIZATION_SCOPE_MISSING",
            "run result lineage is unavailable",
        ) from exc
    try:
        proposal = LandingSemanticProposalV1.model_validate(artifact.structured_payload)
    except (PydanticValidationError, TypeError, ValueError) as exc:
        raise LivePageContentDjangoPortError(
            "LIVE_PAGE_CONTENT_FINALIZATION_PROPOSAL_INVALID",
            "final proposal is invalid",
        ) from exc
    artifact_ref = f"agent-artifact:{artifact.id}"
    if any(
        (
            team_run.usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1,
            team_run.usage.get("run_input") != run.model_dump(mode="json"),
            team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED},
            work_item.status != TeamWorkItemStatus.SUCCEEDED,
            artifact.status != AgentArtifactStatus.ACCEPTED,
            artifact.content_hash != canonical_live_page_content_hash(proposal),
            artifact.content_hash != result.application_receipt.proposal_hash,
            result.application_receipt.artifact_content_hash != artifact.content_hash,
            application.application_type != LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
            application.target_entity_type != "ProspectJourney",
            application.target_entity_id != page.journey_id,
            application.target_version != run.journey_version,
            application.application_service_version != LIVE_PAGE_CONTENT_APPLICATION_SERVICE_V1,
            application.policy_version != LIVE_PAGE_CONTENT_POLICY_V1,
            _application_hash(application, artifact_ref)
            != result.application_receipt.application_content_hash,
            page.version != result.materialization_receipt.page_version,
            page.content_hash.removeprefix("sha256:")
            != result.materialization_receipt.page_content_hash,
            page.expires_at != result.materialization_receipt.expires_at,
            page.status != PageStatus.READY,
            page.public_access,
        )
    ):
        _fail(
            "LIVE_PAGE_CONTENT_FINALIZATION_DRIFT",
            "final result no longer matches its Artifact/Application/page ledger",
        )
    return team_run, work_item


@transaction.atomic
def _finalize_live_page_content_run(
    request: LivePageContentFinalizeRequestV1,
) -> LivePageContentFinalizeReceiptV1:
    team_run, _work_item = _validate_final_result(request)
    request_hash = canonical_live_page_content_runtime_hash(request)
    stored = team_run.usage.get(LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1)
    if stored is not None:
        if not isinstance(stored, Mapping) or stored.get("request_hash") != request_hash:
            _fail(
                "LIVE_PAGE_CONTENT_FINALIZATION_CONFLICT",
                "finalization idempotency key was reused with different content",
            )
        try:
            receipt = LivePageContentFinalizeReceiptV1.model_validate(stored["receipt"])
        except (KeyError, PydanticValidationError, TypeError, ValueError) as exc:
            raise LivePageContentDjangoPortError(
                "LIVE_PAGE_CONTENT_FINALIZATION_LEDGER_INVALID",
                "persisted finalization receipt is invalid",
            ) from exc
        return receipt.model_copy(update={"created": False})
    if team_run.status != TeamRunStatus.RUNNING:
        _fail(
            "LIVE_PAGE_CONTENT_FINALIZATION_STATE_CONFLICT",
            "only a running page-content run can complete",
        )
    result = request.result
    receipt = LivePageContentFinalizeReceiptV1(
        organization_id=result.run_input.organization_id,
        team_run_id=result.run_input.team_run_id,
        result_hash=request.result_hash,
        created=True,
        provider_call_count=result.provider_call_count,
        external_write_count=result.external_write_count,
    )
    result_ref = f"live-page-content-result:{request.result_hash}"
    result_refs = list(
        dict.fromkeys(
            (
                *team_run.result_refs,
                result.application_receipt.artifact_ref,
                result.application_receipt.application_ref,
                result.materialization_receipt.page_ref,
                result_ref,
            )
        )
    )
    usage = dict(team_run.usage)
    usage[LIVE_PAGE_CONTENT_RESULT_USAGE_KEY_V1] = {
        "result": result.model_dump(mode="json"),
        "result_hash": request.result_hash,
        "model_usage": result.model_usage.model_dump(mode="json"),
        "provider_call_count": result.provider_call_count,
        "external_write_count": result.external_write_count,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    usage[LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1] = {
        "idempotency_key": request.idempotency_key,
        "request_hash": request_hash,
        "receipt": receipt.model_dump(mode="json"),
    }
    team_run.usage = usage
    team_run.result_refs = result_refs
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.error_code = ""
    team_run.completed_at = timezone.now()
    team_run.full_clean()
    team_run.save(
        update_fields=[
            "usage",
            "result_refs",
            "status",
            "outcome",
            "error_code",
            "completed_at",
            "updated_at",
        ]
    )
    return receipt


class DjangoLivePageContentRuntimePortV1:
    """Async Activity port backed by Growth PostgreSQL and Catalog HTTP."""

    def __init__(self, *, page_provider_factory: PageProviderFactory | None = None) -> None:
        self._page_provider_factory = page_provider_factory or _default_page_provider_factory

    async def load_content_research_input(self, run_input: LivePageContentRunInputV1):
        return await sync_to_async(load_content_research_input, thread_sensitive=True)(run_input)

    async def persist_and_apply_landing_proposal(
        self,
        write: LandingProposalWriteV1,
    ) -> LandingProposalApplicationReceiptV1:
        return await sync_to_async(
            persist_and_apply_landing_proposal,
            thread_sensitive=True,
        )(write)

    async def materialize_live_page_content(
        self,
        request: LivePageContentMaterializationRequestV1,
    ) -> LivePageContentMaterializationReceiptV1:
        return await sync_to_async(self._materialize_sync, thread_sensitive=True)(request)

    def _materialize_sync(
        self,
        request: LivePageContentMaterializationRequestV1,
    ) -> LivePageContentMaterializationReceiptV1:
        request_hash = canonical_live_page_content_runtime_hash(request)
        provider = None
        counter: _CountingShowraPageProvider | _ProviderAttemptCounter = _ProviderAttemptCounter()
        try:
            accepted = _load_accepted_content_plan(request)
            provider = self._page_provider_factory(
                catalog_organization_id=accepted.catalog_organization_id,
                execution_mode=ProviderExecutionMode.LIVE,
            )
            counter = _CountingShowraPageProvider(provider)
            result = materialize_live_page_from_content_specialist(
                organization_id=accepted.organization_id,
                journey_id=accepted.journey_id,
                page_provider=counter,
                controlled_preview_origin=_showroom_origin(),
                template_version=request.template_version,
                content_plan=accepted.content_plan,
                expires_at=request.expires_at,
                logical_operation_id=_logical_operation_id(request.logical_operation_ref),
                action_version=request.action_version,
                idempotency_key=request.idempotency_key,
                request_id=f"page-content-{accepted.journey_id.hex[:32]}",
            )
            return _page_receipt(
                request,
                result=result,
                provider_call_count=counter.provider_call_count,
            )
        except Exception as exc:
            error_code = _safe_error_code(exc)
            try:
                _record_materialization_failure(
                    request.run_input,
                    request_hash=request_hash,
                    error_code=error_code,
                    counter=counter,
                )
            except Exception as ledger_exc:
                raise LivePageContentDjangoPortError(
                    "LIVE_PAGE_CONTENT_FAILURE_LEDGER_FAILED",
                    "page failure could not be closed in the run ledger",
                ) from ledger_exc
            raise
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                close()

    async def finalize_live_page_content_run(
        self,
        request: LivePageContentFinalizeRequestV1,
    ) -> LivePageContentFinalizeReceiptV1:
        return await sync_to_async(
            _finalize_live_page_content_run,
            thread_sensitive=True,
        )(request)

    async def fail_live_page_content_run(
        self,
        request: LivePageContentFailureRequestV1,
    ) -> LivePageContentFailureReceiptV1:
        return await sync_to_async(
            _fail_live_page_content_run,
            thread_sensitive=True,
        )(request)


def reconcile_failed_live_page_content_runs_v1(
    *,
    page_provider_factory: PageProviderFactory | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Disable known orphan pages from failed content runs, without create I/O.

    The underlying page-operation ledger owns CAS/idempotency.  Once an
    upstream ref is marked ``catalog-page-version-disabled:*``, a later scan
    performs no Provider call.
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("LIVE page-content reconciliation limit must be 1..100")
    factory = page_provider_factory or _default_page_provider_factory
    examined_runs = 0
    reconciled_journeys = 0
    disabled_orphans = 0
    unresolved_operations = 0
    provider_disable_call_count = 0
    seen: set[tuple[uuid.UUID, uuid.UUID]] = set()
    candidate_operations = list(
        IdempotencyRecord.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            operation_type=LIVE_PAGE_OPERATION,
        )
        .filter(
            Q(
                status__in=[IdempotencyStatus.UNKNOWN, IdempotencyStatus.FAILED],
                target_entity_id__isnull=False,
                result_ref__startswith="catalog-page-version:",
            )
            | Q(
                status=IdempotencyStatus.IN_PROGRESS,
                expires_at__lte=timezone.now(),
                error_code__startswith="PAGE_IO_",
            )
        )
        .order_by("updated_at", "id")[:limit]
    )
    for operation in candidate_operations:
        if operation.status == IdempotencyStatus.IN_PROGRESS:
            settled_at = timezone.now()
            settled = IdempotencyRecord.objects.filter(
                id=operation.id,
                status=IdempotencyStatus.IN_PROGRESS,
                expires_at__lte=settled_at,
                error_code__startswith="PAGE_IO_",
            ).update(
                status=IdempotencyStatus.UNKNOWN,
                completed_at=settled_at,
                updated_at=settled_at,
            )
            if settled != 1:
                continue
            operation.status = IdempotencyStatus.UNKNOWN
            operation.completed_at = settled_at
        prefix = "live-page:"
        if not operation.logical_operation_id.startswith(prefix):
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        try:
            organization_id = operation.organization_id
            journey_id = uuid.UUID(operation.logical_operation_id.removeprefix(prefix))
        except (TypeError, ValueError):
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        key = (organization_id, journey_id)
        if key in seen:
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        seen.add(key)
        examined_runs += 1
        if operation.target_entity_id is None or not operation.result_ref.startswith(
            "catalog-page-version:"
        ):
            # A begun create with no signed target is now durably UNKNOWN.  It
            # must never be retried automatically, and there is no safe target
            # the disable-only reconciler can call.
            unresolved_operations += 1
            continue
        try:
            journey = ProspectJourney.objects.select_related(
                "product_snapshot__portfolio_snapshot__catalog_organization_link"
            ).get(
                id=journey_id,
                organization_id=organization_id,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                scenario_id=None,
            )
            link = journey.product_snapshot.portfolio_snapshot.catalog_organization_link
        except ProspectJourney.DoesNotExist:
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        if link.organization_id != organization_id or link.status != CatalogLinkStatus.ACTIVE:
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        try:
            provider = factory(
                catalog_organization_id=str(link.catalog_organization_id),
                execution_mode=ProviderExecutionMode.LIVE,
            )
        except Exception:
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        counter = _CountingShowraPageProvider(provider)
        result = None
        reconciliation_failed = False
        try:
            result = reconcile_live_page_only_orphans(
                organization_id=organization_id,
                journey_id=journey_id,
                page_provider=counter,
            )
        except Exception:
            reconciliation_failed = True
        finally:
            # The counter increments before delegating, so even a Provider 500
            # is a real attempted call and must be included in the task receipt.
            provider_disable_call_count += counter.disable_calls
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    reconciliation_failed = True
        if counter.create_calls or counter.publish_calls or counter.validate_calls:
            _fail(
                "LIVE_PAGE_CONTENT_RECONCILIATION_CAPABILITY_VIOLATION",
                "orphan reconciliation attempted a non-disable page operation",
            )
        if reconciliation_failed or result is None:
            unresolved_operations += 1
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
            continue
        reconciled_journeys += 1
        disabled_orphans += result.disabled_orphans
        unresolved_operations += result.unresolved_operations
        if result.unresolved_operations:
            # Failed/unavailable targets rotate behind older actionable rows so
            # one tenant cannot starve every later orphan forever.
            IdempotencyRecord.objects.filter(id=operation.id).update(updated_at=timezone.now())
    return {
        "examined_run_count": examined_runs,
        "reconciled_journey_count": reconciled_journeys,
        "disabled_orphan_count": disabled_orphans,
        "unresolved_operation_count": unresolved_operations,
        "provider_call_count": provider_disable_call_count,
        "provider_disable_call_count": provider_disable_call_count,
        "provider_create_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


def _page_lifecycle_disable_reason(
    page: PersonalizedPageVersion,
    *,
    now,
) -> str | None:
    journey = page.journey
    if AutomationStopLatch.objects.filter(
        journey_id=journey.id,
        organization_id=journey.organization_id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
    ).exists():
        return "JOURNEY_STOPPED"
    binding = journey.runtime_binding
    if (
        binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
    ):
        return "RUNTIME_STOPPED"
    mandate = journey.mandate
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        return "MANDATE_REVOKED"
    if journey.campaign.status != AutopilotCampaignStatus.RUNNING:
        return "CAMPAIGN_PAUSED"
    if page.expires_at <= now:
        return "PAGE_EXPIRED"
    if ArtifactApplication.objects.filter(
        organization_id=journey.organization_id,
        application_type=LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
        target_entity_type="ProspectJourney",
        target_entity_id=journey.id,
        target_version=journey.version - 1,
        artifact__team_run__status=TeamRunStatus.FAILED,
    ).exists():
        return "PAGE_RECONCILIATION"
    return None


def reconcile_live_page_content_lifecycle_v1(
    *,
    page_provider_factory: PageProviderFactory | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Disable READY private pages whose durable authority is no longer valid."""

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("LIVE page-content lifecycle limit must be 1..100")
    factory = page_provider_factory or _default_page_provider_factory
    now = timezone.now()
    examined_pages = 0
    disabled_pages = 0
    unresolved_pages = 0
    provider_disable_call_count = 0
    candidates = (
        PersonalizedPageVersion.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            status=PageStatus.READY,
            public_access=False,
        )
        .filter(
            Q(expires_at__lte=now)
            | ~Q(journey__runtime_binding__desired_state=RuntimeDesiredState.RUNNING)
            | ~Q(journey__runtime_binding__observed_state=RuntimeObservedState.RUNNING)
            | ~Q(journey__mandate__status=MandateStatus.ACTIVE)
            | Q(journey__mandate__effective_from__gt=now)
            | Q(journey__mandate__expires_at__lte=now)
            | ~Q(journey__campaign__status=AutopilotCampaignStatus.RUNNING)
            | Q(journey__stop_latch__isnull=False)
            | Exists(
                ArtifactApplication.objects.filter(
                    organization_id=OuterRef("organization_id"),
                    application_type=LIVE_PAGE_CONTENT_APPLICATION_TYPE_V1,
                    target_entity_type="ProspectJourney",
                    target_entity_id=OuterRef("journey_id"),
                    target_version=OuterRef("journey__version") - Value(1),
                    artifact__team_run__status=TeamRunStatus.FAILED,
                )
            )
        )
        .select_related(
            "journey__runtime_binding",
            "journey__mandate",
            "journey__campaign",
            "journey__product_snapshot__portfolio_snapshot__catalog_organization_link",
        )
        .order_by("updated_at", "id")[:limit]
    )
    for page in candidates:
        reason_code = _page_lifecycle_disable_reason(page, now=now)
        if reason_code is None:
            continue
        examined_pages += 1
        journey = page.journey
        link = journey.product_snapshot.portfolio_snapshot.catalog_organization_link
        if (
            link.organization_id != journey.organization_id
            or link.status != CatalogLinkStatus.ACTIVE
        ):
            unresolved_pages += 1
            PersonalizedPageVersion.objects.filter(
                id=page.id,
                status=PageStatus.READY,
            ).update(updated_at=timezone.now())
            continue
        try:
            provider = factory(
                catalog_organization_id=str(link.catalog_organization_id),
                execution_mode=ProviderExecutionMode.LIVE,
            )
        except Exception:
            unresolved_pages += 1
            PersonalizedPageVersion.objects.filter(
                id=page.id,
                status=PageStatus.READY,
            ).update(updated_at=timezone.now())
            continue
        counter = _CountingShowraPageProvider(provider)
        result = None
        lifecycle_failed = False
        try:
            result = disable_live_page_only(
                organization_id=journey.organization_id,
                journey_id=journey.id,
                page_provider=counter,
                reason_code=reason_code,
                request_id=f"page-lifecycle-{page.id.hex[:32]}",
                expected_page_version_id=page.id,
                expected_provider_page_version_ref=page.provider_page_version_ref,
            )
        except Exception:
            lifecycle_failed = True
        finally:
            provider_disable_call_count += counter.disable_calls
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    lifecycle_failed = True
        if counter.create_calls or counter.publish_calls or counter.validate_calls:
            _fail(
                "LIVE_PAGE_CONTENT_LIFECYCLE_CAPABILITY_VIOLATION",
                "page lifecycle attempted a non-disable operation",
            )
        if lifecycle_failed or result is None:
            unresolved_pages += 1
            PersonalizedPageVersion.objects.filter(
                id=page.id,
                status=PageStatus.READY,
            ).update(updated_at=timezone.now())
            continue
        disabled_pages += int(result.disabled)
    return {
        "examined_page_count": examined_pages,
        "disabled_page_count": disabled_pages,
        "unresolved_page_count": unresolved_pages,
        "provider_call_count": provider_disable_call_count,
        "provider_disable_call_count": provider_disable_call_count,
        "provider_create_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


def _showroom_origin() -> str:
    # Importing settings here keeps the pure Workflow/runtime contract free of
    # Django's LazySettings proxy and reads the deployment binding only inside
    # the Activity process.
    from django.conf import settings

    value = settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN
    if not isinstance(value, str) or not value.strip():
        _fail(
            "LIVE_PAGE_CONTENT_SHOWROOM_ORIGIN_REQUIRED",
            "controlled Showroom origin is not configured",
        )
    return value.strip()


__all__ = [
    "DjangoLivePageContentRuntimePortV1",
    "LIVE_PAGE_CONTENT_FAILURE_USAGE_KEY_V1",
    "LIVE_PAGE_CONTENT_FINALIZE_USAGE_KEY_V1",
    "LIVE_PAGE_CONTENT_RESULT_USAGE_KEY_V1",
    "LIVE_PAGE_CONTENT_TERMINAL_FAILURE_USAGE_KEY_V1",
    "reconcile_failed_live_page_content_runs_v1",
    "reconcile_live_page_content_lifecycle_v1",
]
