"""Deterministic completion and activation evaluation for Program Campaigns.

The Temporal TeamRun proves that the bounded v2 execution completed.  This
service owns the business transition: it revalidates the PostgreSQL receipts,
freezes the Campaign result at persisted Scenario time, and applies
ProgramActivationPolicy v1.  No host-wall-clock value is used as business
evidence.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyStage,
    canonical_payload_hash,
)
from growth_runtime.journey_contracts_v2 import (
    ProgramJourneyRunInputV2,
    ProgramJourneyStageReceiptV2,
    ProgramJourneyStageRequestV2,
)
from growth_runtime.journey_django_port_v2 import (
    PROGRAM_JOURNEY_ADMISSION_SCHEMA_V2,
    PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2,
    PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2,
    PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2,
    PROGRAM_JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V2,
    PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2,
    PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2,
)
from journeys.models import (
    AutomationStopLatch,
    BudgetReservation,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    FollowupStatus,
    PolicyDecision,
    ReservationStatus,
    StopReason,
    SuppressionEntry,
    SuppressionStatus,
)
from journeys.policies import POLICY_RULE_VERSION
from journeys.preparation_services import CLAIM_AUDIT_PASS_REASON_CODES, CLAIM_AUDIT_VERSION
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    CatalogPublicationStatus,
    ProductMarketHypothesisStatus,
    ProductPromotionStatus,
)
from providers.contracts import DeliveryStatusCode
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode, MandateStatus

from .graduation_policy import QualifiedOutcomeV1, ValidationState
from .models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
)
from .program_activation_policy import (
    PROGRAM_ACTIVATION_POLICY_VERSION,
    ProgramActivationDecision,
    ProgramActivationPolicyInputV1,
    ProgramActivationPolicyResult,
    evaluate_program_activation_policy,
)

PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION = "program-campaign-evaluation.v1"
PROGRAM_ACTIVATION_HISTORY_SCHEMA_VERSION = "program-activation-history.v1"
PROGRAM_CAMPAIGN_COMPLETION_STOP_REASON = "PROGRAM_CAMPAIGN_COMPLETED"
PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION = "PROGRAM_CAMPAIGN_COMPLETED_AND_EVALUATED"

_EXPECTED_ARTIFACT_TYPES = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
    JourneyAgentRole.CONTENT_SPECIALIST: JourneyArtifactType.CONTENT_PLAN,
    JourneyAgentRole.EXPERIMENT_MANAGER: JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
    JourneyAgentRole.ENGAGEMENT_AGENT: JourneyArtifactType.ENGAGEMENT_PLAN,
}
_EXPECTED_APPLICATION_TYPES = {
    role: f"PROGRAM_JOURNEY_STAGE_{stage.value}"
    for role, stage in zip(JOURNEY_AGENT_ORDER, JourneyStage, strict=True)
}
_TERMINAL_DELIVERY_STATUSES = {
    DeliveryAttemptStatus.DELIVERED,
    DeliveryAttemptStatus.FAILED,
}
_ACTIVE_RESERVATION_STATUSES = {
    ReservationStatus.RESERVED,
    ReservationStatus.COMMITTED,
}


class ProgramCampaignEvaluationError(ValueError):
    """Fail-closed Program Campaign evaluation error with stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ProgramCampaignEvaluationResult:
    organization_id: UUID
    growth_program_id: UUID
    campaign_id: UUID
    team_run_id: UUID
    completed_at: datetime
    policy_decision: ProgramActivationDecision
    reason_codes: tuple[str, ...]
    program_status: str
    evaluation_hash: str
    created: bool


@dataclass(frozen=True, slots=True)
class _RuntimeEvidence:
    admission: ProgramJourneyRunInputV2
    admission_hash: str
    artifacts: tuple[AgentArtifact, ...]
    applications: tuple[ArtifactApplication, ...]
    receipts: tuple[ProgramJourneyStageReceiptV2, ...]


def _fail(reason_code: str, message: str) -> None:
    raise ProgramCampaignEvaluationError(reason_code, message)


def _raw_canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_json(value: Any) -> Any:
    try:
        return json.loads(
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
    except (TypeError, ValueError) as exc:
        _fail("PROGRAM_EVALUATION_DOCUMENT_INVALID", f"non-canonical JSON: {exc}")


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _program_ref(program: GrowthProgram) -> str:
    return f"growth-program:{program.id}:v{program.version}"


def _team_run_ref(team_run: TeamRun) -> str:
    return f"team-run:{team_run.id}"


def _verified_hash_document(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        _fail("PROGRAM_EVALUATION_LINEAGE_INVALID", f"{field} is empty")
    document = dict(value)
    declared = document.pop("content_hash", None)
    if not isinstance(declared, str) or declared != canonical_sha256(document):
        _fail("PROGRAM_EVALUATION_LINEAGE_INVALID", f"{field} content hash drifted")
    return dict(value)


def _assert_scope(
    *,
    program: GrowthProgram,
    campaign: AutopilotCampaign,
    team_run: TeamRun,
) -> None:
    if (
        campaign.growth_program_id != program.id
        or campaign.experiment_id is not None
        or campaign.execution_mode != ExecutionMode.DRY_RUN
        or not campaign.simulation
        or campaign.scenario_id is None
        or campaign.organization_id != program.organization_id
        or campaign.team_id != program.team_id
        or campaign.mandate_id != program.mandate_id
        or campaign.mandate_version != program.mandate_version
        or campaign.hypothesis_id != program.hypothesis_id
        or campaign.product_snapshot_id != program.product_snapshot_id
        or campaign.runtime_binding_id != program.runtime_binding_id
        or campaign.activation_epoch != program.activation_epoch
        or campaign.binding_generation != program.binding_generation
        or campaign.correlation_id != program.correlation_id
    ):
        _fail("PROGRAM_EVALUATION_CAMPAIGN_SCOPE_MISMATCH", "Campaign crossed Program lineage")
    if (
        team_run.organization_id != campaign.organization_id
        or team_run.team_id != campaign.team_id
        or team_run.runtime_binding_id != campaign.runtime_binding_id
        or team_run.mandate_id != campaign.mandate_id
        or team_run.mandate_version != campaign.mandate_version
        or team_run.execution_mode != campaign.execution_mode
        or not team_run.simulation
        or team_run.scenario_id != campaign.scenario_id
        or team_run.correlation_id != campaign.correlation_id
        or team_run.input_cursor != _campaign_ref(campaign)
        or team_run.status != TeamRunStatus.COMPLETED
        or team_run.outcome != TeamRunOutcome.PROGRESSED
        or team_run.usage.get("schema_version") != "showra.growth.program-journey-team-run.v2"
        or team_run.usage.get("growth_program_id") != str(program.id)
        or team_run.usage.get("campaign_id") != str(campaign.id)
        or team_run.usage.get("parent_ref") != _program_ref(program)
        or team_run.usage.get("parent_fingerprint") != campaign.statistics.get("parent_fingerprint")
        or team_run.usage.get("campaign_fingerprint") != campaign.request_fingerprint
        or team_run.usage.get("external_side_effect_count") != 0
    ):
        _fail("PROGRAM_EVALUATION_TEAM_RUN_INVALID", "v2 TeamRun is not COMPLETED/PROGRESSED")


def _validated_runtime_evidence(
    *,
    program: GrowthProgram,
    campaign: AutopilotCampaign,
    team_run: TeamRun,
) -> _RuntimeEvidence:
    admission_record = team_run.usage.get(PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2)
    if (
        not isinstance(admission_record, dict)
        or admission_record.get("schema_version") != PROGRAM_JOURNEY_ADMISSION_SCHEMA_V2
    ):
        _fail("PROGRAM_EVALUATION_ADMISSION_MISSING", "v2 admission ledger is missing")
    try:
        admission = ProgramJourneyRunInputV2.model_validate(admission_record.get("input"))
    except ValueError as exc:
        raise ProgramCampaignEvaluationError(
            "PROGRAM_EVALUATION_ADMISSION_INVALID",
            "v2 admission payload is invalid",
        ) from exc
    admission_hash = canonical_payload_hash(admission)
    if admission_record.get("input_hash") != admission_hash:
        _fail("PROGRAM_EVALUATION_ADMISSION_INVALID", "v2 admission hash drifted")
    if (
        admission.organization_id != str(campaign.organization_id)
        or admission.team_id != str(campaign.team_id)
        or admission.runtime_binding_id != str(campaign.runtime_binding_id)
        or admission.team_run_id != str(team_run.id)
        or admission.activation_epoch != campaign.activation_epoch
        or admission.binding_generation != campaign.binding_generation
        or admission.scenario_id != str(campaign.scenario_id)
        or admission.campaign_ref != _campaign_ref(campaign)
        or admission.parent_ref != _program_ref(program)
        or admission.parent_fingerprint != campaign.statistics.get("parent_fingerprint")
        or admission.campaign_fingerprint != campaign.request_fingerprint
        or admission.execution_mode != ExecutionMode.DRY_RUN
        or admission.execution_profile != "OFFLINE_REPLAY"
    ):
        _fail("PROGRAM_EVALUATION_ADMISSION_SCOPE_MISMATCH", "v2 admission crossed scope")

    artifacts = tuple(
        AgentArtifact.objects.select_related("work_item")
        .filter(team_run=team_run)
        .order_by("work_item__priority", "id")
    )
    if len(artifacts) != 4:
        _fail("PROGRAM_EVALUATION_ARTIFACT_SET_INVALID", "exactly four Artifacts are required")
    for artifact, role in zip(artifacts, JOURNEY_AGENT_ORDER, strict=True):
        if (
            artifact.organization_id != campaign.organization_id
            or artifact.execution_mode != ExecutionMode.DRY_RUN
            or not artifact.simulation
            or artifact.scenario_id != campaign.scenario_id
            or artifact.correlation_id != campaign.correlation_id
            or artifact.producer_role != role.value
            or artifact.artifact_type != _EXPECTED_ARTIFACT_TYPES[role].value
            or artifact.schema_version != PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2
            or artifact.status != AgentArtifactStatus.ACCEPTED
            or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
            or artifact.work_item.subject_type != "AUTOPILOT_CAMPAIGN"
            or artifact.work_item.subject_id != campaign.id
            or artifact.work_item.output_artifact_ids != [str(artifact.id)]
            or canonical_payload_hash(artifact.structured_payload) != artifact.content_hash
            or artifact.source_refs[:4]
            != [
                f"runtime-binding:{campaign.runtime_binding_id}",
                _team_run_ref(team_run),
                _program_ref(program),
                _campaign_ref(campaign),
            ]
        ):
            _fail("PROGRAM_EVALUATION_ARTIFACT_INVALID", f"{role.value} Artifact drifted")

    applications = tuple(
        ArtifactApplication.objects.filter(
            artifact__team_run=team_run,
            application_type__startswith="PROGRAM_JOURNEY_STAGE_",
        ).order_by("artifact__work_item__priority", "id")
    )
    if len(applications) != 4:
        _fail(
            "PROGRAM_EVALUATION_APPLICATION_SET_INVALID",
            "exactly four Artifact applications are required",
        )
    for application, artifact, role in zip(
        applications, artifacts, JOURNEY_AGENT_ORDER, strict=True
    ):
        if (
            application.artifact_id != artifact.id
            or application.organization_id != campaign.organization_id
            or application.execution_mode != ExecutionMode.DRY_RUN
            or not application.simulation
            or application.scenario_id != campaign.scenario_id
            or application.correlation_id != campaign.correlation_id
            or application.application_type != _EXPECTED_APPLICATION_TYPES[role]
            or application.target_entity_type != "AUTOPILOT_CAMPAIGN"
            or application.target_entity_id != campaign.id
            or application.target_version != campaign.version
            or application.application_service_version
            != PROGRAM_JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V2
            or application.policy_version != PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2
        ):
            _fail("PROGRAM_EVALUATION_APPLICATION_INVALID", f"{role.value} application drifted")

    ledger = team_run.usage.get(PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2)
    if (
        not isinstance(ledger, dict)
        or ledger.get("schema_version") != PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2
        or not isinstance(ledger.get("entries"), list)
        or len(ledger["entries"]) != 4
    ):
        _fail("PROGRAM_EVALUATION_RECEIPT_SET_INVALID", "exactly four v2 receipts are required")
    receipts: list[ProgramJourneyStageReceiptV2] = []
    previous_receipt_ref: str | None = None
    for entry, artifact, stage in zip(ledger["entries"], artifacts, JourneyStage, strict=True):
        if not isinstance(entry, dict) or entry.get("stage") != stage.value:
            _fail("PROGRAM_EVALUATION_RECEIPT_INVALID", "stage receipt order drifted")
        try:
            request = ProgramJourneyStageRequestV2.model_validate(entry.get("request"))
            receipt = ProgramJourneyStageReceiptV2.model_validate(entry.get("receipt"))
        except ValueError as exc:
            raise ProgramCampaignEvaluationError(
                "PROGRAM_EVALUATION_RECEIPT_INVALID",
                "stage request or receipt is malformed",
            ) from exc
        request_payload = request.model_dump(mode="json")
        result_document = entry.get("result_document")
        if (
            entry.get("request_hash") != canonical_payload_hash(request_payload)
            or not isinstance(result_document, dict)
            or receipt.result_set_hash != _raw_canonical_hash(result_document)
            or request.organization_id != admission.organization_id
            or request.team_id != admission.team_id
            or request.runtime_binding_id != admission.runtime_binding_id
            or request.team_run_id != admission.team_run_id
            or request.activation_epoch != admission.activation_epoch
            or request.binding_generation != admission.binding_generation
            or request.scenario_id != admission.scenario_id
            or request.campaign_ref != admission.campaign_ref
            or request.parent_ref != admission.parent_ref
            or request.parent_fingerprint != admission.parent_fingerprint
            or request.campaign_fingerprint != admission.campaign_fingerprint
            or request.stage is not stage
            or request.artifact_ref != f"agent-artifact:{artifact.id}"
            or request.artifact_content_hash != artifact.content_hash
            or request.previous_receipt_ref != previous_receipt_ref
            or receipt.organization_id != admission.organization_id
            or receipt.team_run_id != admission.team_run_id
            or receipt.scenario_id != admission.scenario_id
            or receipt.campaign_ref != admission.campaign_ref
            or receipt.parent_ref != admission.parent_ref
            or receipt.parent_fingerprint != admission.parent_fingerprint
            or receipt.campaign_fingerprint != admission.campaign_fingerprint
            or receipt.stage is not stage
            or receipt.external_side_effect_count != 0
        ):
            _fail("PROGRAM_EVALUATION_RECEIPT_INVALID", f"{stage.value} receipt drifted")
        receipts.append(receipt)
        previous_receipt_ref = receipt.receipt_ref

    expected_result_refs = [
        _program_ref(program),
        _campaign_ref(campaign),
        team_run.usage.get("program_memory_ref"),
        *(receipt.receipt_ref for receipt in receipts),
        *(f"agent-artifact:{artifact.id}" for artifact in artifacts),
    ]
    if team_run.result_refs != expected_result_refs:
        _fail("PROGRAM_EVALUATION_TEAM_RUN_RESULT_INVALID", "TeamRun result refs drifted")
    return _RuntimeEvidence(
        admission=admission,
        admission_hash=admission_hash,
        artifacts=artifacts,
        applications=applications,
        receipts=tuple(receipts),
    )


def _delivery_receipt_document(attempt: DeliveryAttempt) -> dict[str, Any]:
    if (
        attempt.status != DeliveryAttemptStatus.DELIVERED
        or attempt.completed_at is None
        or not attempt.prepared_delivery_ref
        or not attempt.provider_delivery_ref
        or not attempt.provider_receipt_ref
        or not attempt.provider_receipt_hash
        or not attempt.provider_receipt_hash.startswith("sha256:")
        or len(attempt.provider_receipt_hash) != 71
        or attempt.provider_binding_version
        != f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    ):
        _fail("PROGRAM_EVALUATION_DELIVERY_RECEIPT_MISSING", "delivery receipt is incomplete")
    # The Provider DTO was hash-verified before persistence. PostgreSQL
    # normalizes timestamptz values, so the Provider's original UTC-offset
    # spelling cannot be reconstructed here. Preserve that immutable signed
    # hash and freeze a second, UTC-normalized evidence document instead.
    document = {
        "delivery_id": attempt.provider_delivery_ref,
        "provider_id": SIMULATION_CHANNEL_PROVIDER_ID,
        "prepared_delivery_id": attempt.prepared_delivery_ref,
        "provider_receipt_ref": attempt.provider_receipt_ref,
        "status": DeliveryStatusCode.DELIVERED,
        "accepted_at": _utc_text(attempt.completed_at),
        "simulation": True,
        "customer_side_effect_count": 0,
        "provider_receipt_hash": attempt.provider_receipt_hash,
    }
    document["evidence_hash"] = canonical_sha256(document)
    return document


def _cancel_open_followups(campaign: AutopilotCampaign) -> tuple[str, ...]:
    schedules = tuple(
        FollowupSchedule.objects.select_for_update()
        .filter(
            journey__campaign=campaign,
            status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE],
        )
        .order_by("due_at", "id")
    )
    refs: list[str] = []
    for schedule in schedules:
        schedule.status = FollowupStatus.CANCELLED
        schedule.stop_reason = PROGRAM_CAMPAIGN_COMPLETION_STOP_REASON
        schedule.save(update_fields=["status", "stop_reason", "updated_at"])
        refs.append(f"followup-schedule:{schedule.id}:{PROGRAM_CAMPAIGN_COMPLETION_STOP_REASON}")
    return tuple(refs)


def _business_completion_at(
    *,
    campaign: AutopilotCampaign,
    attempts: tuple[DeliveryAttempt, ...],
    events: tuple[EngagementEvent, ...],
    followups: tuple[FollowupSchedule, ...],
) -> datetime:
    if campaign.started_at is None:
        _fail("PROGRAM_EVALUATION_CLOCK_INVALID", "Campaign has no business start")
    instants = [campaign.started_at]
    for attempt in attempts:
        instants.append(attempt.prepared_at)
        if attempt.submitted_at is not None:
            instants.append(attempt.submitted_at)
        if attempt.completed_at is not None:
            instants.append(attempt.completed_at)
    instants.extend(event.occurred_at for event in events)
    instants.extend(schedule.due_at for schedule in followups)
    if any(timezone.is_naive(value) for value in instants):
        _fail("PROGRAM_EVALUATION_CLOCK_INVALID", "business evidence contains a naive instant")
    return max(instants)


def _program_status_for_decision(
    current_status: str,
    decision: ProgramActivationDecision,
) -> str:
    """Map policy output without inventing a second Program state machine."""

    resumable = {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }
    if decision is ProgramActivationDecision.ACTIVATE:
        if current_status not in resumable:
            _fail("PROGRAM_ACTIVATION_STATE_CONFLICT", "Program cannot enter ACTIVE")
        return GrowthProgramStatus.ACTIVE
    if decision is ProgramActivationDecision.KEEP_RAMPING:
        if current_status == GrowthProgramStatus.RAMPING:
            return GrowthProgramStatus.RAMPING
        if current_status in {GrowthProgramStatus.ACTIVE, GrowthProgramStatus.THROTTLED}:
            return current_status
        _fail("PROGRAM_ACTIVATION_STATE_CONFLICT", "Program cannot retain a ramping result")
    if decision is ProgramActivationDecision.THROTTLE:
        if current_status not in resumable:
            _fail("PROGRAM_ACTIVATION_STATE_CONFLICT", "Program cannot enter THROTTLED")
        return GrowthProgramStatus.THROTTLED
    if decision is ProgramActivationDecision.REVIEW:
        if current_status not in resumable:
            _fail("PROGRAM_ACTIVATION_STATE_CONFLICT", "Program cannot enter REVIEW")
        return GrowthProgramStatus.REVIEW
    if decision is ProgramActivationDecision.INVALIDATE:
        if current_status == GrowthProgramStatus.RETIRED:
            _fail("PROGRAM_ACTIVATION_STATE_CONFLICT", "RETIRED Program cannot be invalidated")
        return GrowthProgramStatus.INVALIDATED
    _fail("PROGRAM_ACTIVATION_DECISION_UNKNOWN", "unknown ProgramActivationPolicy decision")


def _apply_program_decision(
    *,
    program: GrowthProgram,
    policy: ProgramActivationPolicyResult,
    evaluation_at: datetime,
) -> None:
    before = program.status
    after = _program_status_for_decision(before, policy.decision)
    program.status = after
    program.paused_from_status = None
    program.review_from_status = before if after == GrowthProgramStatus.REVIEW else None
    program.retired_at = evaluation_at if after == GrowthProgramStatus.INVALIDATED else None
    if policy.decision in {
        ProgramActivationDecision.ACTIVATE,
        ProgramActivationDecision.KEEP_RAMPING,
        ProgramActivationDecision.THROTTLE,
    }:
        program.last_validated_at = max(program.last_validated_at, evaluation_at)


def _policy_projection(
    *,
    program: GrowthProgram,
    current_campaign: AutopilotCampaign,
    attempts: tuple[DeliveryAttempt, ...],
    events: tuple[EngagementEvent, ...],
    evaluation_at: datetime,
    evidence_refs: tuple[str, ...],
) -> tuple[ProgramActivationPolicyInputV1, ProgramActivationPolicyResult, dict[str, Any]]:
    program_campaigns = tuple(
        AutopilotCampaign.objects.filter(growth_program=program).order_by("batch_ordinal", "id")
    )
    completed_campaigns = tuple(
        campaign
        for campaign in program_campaigns
        if (
            campaign.status == AutopilotCampaignStatus.COMPLETED
            or campaign.id == current_campaign.id
        )
    )
    completed_campaign_refs = tuple(_campaign_ref(campaign) for campaign in completed_campaigns)
    initial_deliveries = tuple(
        attempt
        for attempt in attempts
        if attempt.status == DeliveryAttemptStatus.DELIVERED
        and attempt.message_version.message_type == "INITIAL_OUTREACH"
    )
    delivered_accounts = tuple(
        sorted({attempt.journey.normalized_account_key for attempt in initial_deliveries})
    )
    first_delivery: dict[str, datetime] = {}
    for attempt in initial_deliveries:
        assert attempt.completed_at is not None
        account_key = attempt.journey.normalized_account_key
        first_delivery[account_key] = min(
            first_delivery.get(account_key, attempt.completed_at),
            attempt.completed_at,
        )
    outcomes = tuple(
        QualifiedOutcomeV1(
            outcome_ref=f"engagement-event:{event.id}",
            account_key=event.journey.normalized_account_key,
            outcome_type=event.event_type,
            simulation=True,
        )
        for event in events
        if event.event_type
        in {EngagementEventType.INQUIRY_SUBMITTED, EngagementEventType.SAMPLE_REQUESTED}
        and event.journey.normalized_account_key in first_delivery
        and event.occurred_at >= first_delivery[event.journey.normalized_account_key]
    )

    initial_counts = Counter(
        attempt.journey.normalized_account_key for attempt in initial_deliveries
    )
    duplicate_delivery_count = sum(count - 1 for count in initial_counts.values() if count > 1)
    approved_claims = {
        str(item["claim_id"])
        for item in program.product_snapshot.approved_claims
        if isinstance(item, dict)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
    }
    delivered_attempts = tuple(
        attempt for attempt in attempts if attempt.status == DeliveryAttemptStatus.DELIVERED
    )
    unapproved_claim_delivery_count = sum(
        attempt.submitted_at is None
        or attempt.message_version.audited_at is None
        or attempt.message_version.audited_at > attempt.submitted_at
        or attempt.message_version.claim_audit_version != CLAIM_AUDIT_VERSION
        or attempt.message_version.audit_reason_codes != list(CLAIM_AUDIT_PASS_REASON_CODES)
        or not set(attempt.message_version.approved_claim_refs).issubset(approved_claims)
        or not set(attempt.message_version.page_version.approved_claim_refs).issubset(
            approved_claims
        )
        or attempt.policy_decision.decision != PolicyDecision.ALLOW
        or attempt.policy_decision.rule_bundle_version != POLICY_RULE_VERSION
        or attempt.policy_decision.valid_until <= attempt.submitted_at
        or not attempt.authorization_fence
        for attempt in delivered_attempts
    )
    complaints = tuple(
        event for event in events if event.event_type == EngagementEventType.COMPLAINT_RECEIVED
    )
    unsubscribes = tuple(
        event for event in events if event.event_type == EngagementEventType.UNSUBSCRIBED
    )
    unhandled_unsubscribe_count = sum(
        not (
            SuppressionEntry.objects.filter(
                organization_id=program.organization_id,
                execution_mode=ExecutionMode.DRY_RUN,
                scenario_id=program.scenario_id,
                normalized_account_key=event.journey.normalized_account_key,
                status=SuppressionStatus.ACTIVE,
            ).exists()
            and AutomationStopLatch.objects.filter(
                journey=event.journey,
                reason=StopReason.UNSUBSCRIBE,
            ).exists()
            and not FollowupSchedule.objects.filter(
                journey=event.journey,
                status__in=[FollowupStatus.SCHEDULED, FollowupStatus.DUE],
            ).exists()
        )
        for event in unsubscribes
    )
    hard_bounce_count = sum(
        event.event_type == EngagementEventType.DELIVERY_BOUNCED for event in events
    )

    product_validity = ValidationState.PASS
    assessment = program.hypothesis.product_promotion_assessment
    if (
        program.product_snapshot.publication_status
        in {CatalogPublicationStatus.ARCHIVED, CatalogPublicationStatus.PAUSED}
        or assessment.status == ProductPromotionStatus.NOT_READY
        or program.hypothesis.status != ProductMarketHypothesisStatus.VALIDATED
        or program.validated_playbook.get("product_snapshot_content_hash")
        != program.product_snapshot.content_hash
    ):
        product_validity = ValidationState.FAIL
    elif (
        program.product_snapshot.publication_status != CatalogPublicationStatus.PUBLISHED
        or assessment.status != ProductPromotionStatus.READY
        or program.product_snapshot.capacity_snapshot.get("status") != "AVAILABLE"
    ):
        product_validity = ValidationState.UNKNOWN

    expected_binding = f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}"
    provider_validity = (
        ValidationState.PASS
        if delivered_attempts
        and all(
            attempt.provider_binding_version == expected_binding for attempt in delivered_attempts
        )
        else ValidationState.UNKNOWN
    )
    rules = _verified_hash_document(program.revalidation_rules, field="revalidation_rules")
    policy_validity = (
        ValidationState.PASS
        if rules.get("program_activation_policy_version") == PROGRAM_ACTIVATION_POLICY_VERSION
        and all(
            attempt.policy_decision.rule_bundle_version == POLICY_RULE_VERSION
            for attempt in delivered_attempts
        )
        else ValidationState.UNKNOWN
    )
    mandate = program.mandate
    mandate_validity = (
        ValidationState.PASS
        if mandate.status == MandateStatus.ACTIVE
        and mandate.version == program.mandate_version
        and mandate.effective_from <= evaluation_at
        and (mandate.expires_at is None or mandate.expires_at > evaluation_at)
        else ValidationState.FAIL
    )

    reservations = tuple(
        BudgetReservation.objects.filter(
            organization_id=program.organization_id,
            execution_mode=program.execution_mode,
            scenario_id=program.scenario_id,
            status__in=_ACTIVE_RESERVATION_STATUSES,
        )
    )
    program_campaign_ids = {campaign.id for campaign in program_campaigns}
    program_spend = sum(
        (
            reservation.amount
            for reservation in reservations
            if reservation.campaign_id in program_campaign_ids
        ),
        Decimal("0.00"),
    )
    mandate_spend = sum((reservation.amount for reservation in reservations), Decimal("0.00"))
    cumulative_spend_within_budget = (
        program_spend <= program.program_budget_cap and mandate_spend <= mandate.total_budget
    )
    budget_near_limit = (
        program.program_budget_cap > 0
        and program_spend >= program.program_budget_cap * Decimal("0.90")
    )

    policy_input = ProgramActivationPolicyInputV1(
        schema_version="1.0",
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        completed_campaign_refs=completed_campaign_refs,
        distinct_delivered_account_keys=delivered_accounts,
        qualified_business_outcomes=outcomes,
        complaint_count=len(complaints),
        unapproved_claim_delivery_count=unapproved_claim_delivery_count,
        duplicate_delivery_count=duplicate_delivery_count,
        unhandled_unsubscribe_count=unhandled_unsubscribe_count,
        hard_bounce_count=hard_bounce_count,
        product_snapshot_validity=product_validity,
        provider_binding_validity=provider_validity,
        policy_bundle_validity=policy_validity,
        mandate_validity=mandate_validity,
        cumulative_spend_within_budget=cumulative_spend_within_budget,
        budget_near_limit=budget_near_limit,
        capacity_near_limit=False,
        channel_risk_near_limit=False,
        input_refs=tuple(
            sorted(
                {
                    *evidence_refs,
                    f"program-activation-policy:{PROGRAM_ACTIVATION_POLICY_VERSION}",
                    f"program-evaluation-at:{_utc_text(evaluation_at)}",
                }
            )
        ),
    )
    policy_result = evaluate_program_activation_policy(policy_input)
    metrics = {
        "completed_campaign_count": len(completed_campaign_refs),
        "distinct_delivered_account_count": len(delivered_accounts),
        "qualified_business_outcome_count": len(outcomes),
        "qualified_business_outcome_account_count": len(
            {outcome.account_key for outcome in outcomes}
        ),
        "complaint_count": len(complaints),
        "unapproved_claim_delivery_count": unapproved_claim_delivery_count,
        "duplicate_delivery_count": duplicate_delivery_count,
        "unhandled_unsubscribe_count": unhandled_unsubscribe_count,
        "hard_bounce_count": hard_bounce_count,
        "program_spend": str(program_spend),
        "mandate_spend": str(mandate_spend),
    }
    return policy_input, policy_result, metrics


def _stored_replay_result(
    *,
    program: GrowthProgram,
    campaign: AutopilotCampaign,
    team_run: TeamRun,
) -> ProgramCampaignEvaluationResult:
    document = campaign.statistics.get("completion_evaluation")
    if not isinstance(document, dict):
        _fail("PROGRAM_EVALUATION_IDEMPOTENCY_INCOMPLETE", "Campaign has no evaluation receipt")
    canonical = dict(document)
    declared_hash = canonical.pop("content_hash", None)
    if (
        not isinstance(declared_hash, str)
        or declared_hash != canonical_sha256(canonical)
        or document.get("schema_version") != PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION
        or document.get("campaign_ref") != _campaign_ref(campaign)
        or document.get("growth_program_ref") != _program_ref(program)
        or document.get("team_run_ref") != _team_run_ref(team_run)
        or document.get("campaign_fingerprint") != campaign.request_fingerprint
    ):
        _fail("PROGRAM_EVALUATION_IDEMPOTENCY_CONFLICT", "stored evaluation receipt drifted")
    history = program.statistics.get("activation_history")
    expected_history = {
        "campaign_ref": _campaign_ref(campaign),
        "team_run_ref": _team_run_ref(team_run),
        "evaluation_hash": declared_hash,
        "policy_decision": document.get("policy_result", {}).get("decision"),
        "completed_at": document.get("completed_at"),
    }
    if (
        not isinstance(history, dict)
        or history.get("schema_version") != PROGRAM_ACTIVATION_HISTORY_SCHEMA_VERSION
        or history.get("entries", []).count(expected_history) != 1
    ):
        _fail("PROGRAM_EVALUATION_IDEMPOTENCY_CONFLICT", "Program history drifted")
    audit = AuditEvent.objects.filter(
        organization_id=campaign.organization_id,
        execution_mode=ExecutionMode.DRY_RUN,
        action=PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
        entity_type="AUTOPILOT_CAMPAIGN",
        entity_id=campaign.id,
        request_id=f"program-evaluation:{campaign.id}",
    ).first()
    if (
        audit is None
        or not isinstance(audit.after, dict)
        or audit.after.get("evaluation_hash") != declared_hash
    ):
        _fail("PROGRAM_EVALUATION_IDEMPOTENCY_INCOMPLETE", "evaluation AuditEvent is missing")
    try:
        completed_at = datetime.fromisoformat(str(document["completed_at"]))
        decision = ProgramActivationDecision(document["policy_result"]["decision"])
        reason_codes = tuple(document["policy_result"]["reason_codes"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProgramCampaignEvaluationError(
            "PROGRAM_EVALUATION_IDEMPOTENCY_CONFLICT",
            "stored evaluation summary is malformed",
        ) from exc
    return ProgramCampaignEvaluationResult(
        organization_id=campaign.organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.id,
        team_run_id=team_run.id,
        completed_at=completed_at,
        policy_decision=decision,
        reason_codes=reason_codes,
        program_status=str(document["program_status_after"]),
        evaluation_hash=declared_hash,
        created=False,
    )


@transaction.atomic
def complete_and_evaluate_program_campaign(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    team_run_id: UUID,
) -> ProgramCampaignEvaluationResult:
    """Complete one Program-owned Campaign and evaluate ProgramActivationPolicy v1."""

    try:
        seed = AutopilotCampaign.objects.only(
            "id", "organization_id", "growth_program_id", "runtime_binding_id"
        ).get(id=campaign_id, organization_id=organization_id)
    except AutopilotCampaign.DoesNotExist:
        _fail("PROGRAM_EVALUATION_CAMPAIGN_NOT_FOUND", "Campaign was not found")
    if seed.growth_program_id is None:
        _fail("PROGRAM_EVALUATION_PARENT_INVALID", "Campaign is not Program-owned")

    # Shared ordering with delivery and Program Campaign creation: binding,
    # parent, child Campaign, then runtime receipt.
    from team_runtime.models import TeamRuntimeBinding

    TeamRuntimeBinding.objects.select_for_update().get(id=seed.runtime_binding_id)
    try:
        program = (
            GrowthProgram.objects.select_for_update(of=("self",))
            .select_related(
                "mandate",
                "hypothesis__product_promotion_assessment",
                "product_snapshot",
                "source_experiment",
                "scenario",
            )
            .get(id=seed.growth_program_id, organization_id=organization_id)
        )
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related("runtime_binding", "scenario")
            .get(id=campaign_id, organization_id=organization_id)
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=team_run_id,
            organization_id=organization_id,
        )
    except (GrowthProgram.DoesNotExist, AutopilotCampaign.DoesNotExist, TeamRun.DoesNotExist):
        _fail("PROGRAM_EVALUATION_SCOPE_NOT_FOUND", "Program, Campaign, or TeamRun was not found")

    _assert_scope(program=program, campaign=campaign, team_run=team_run)
    if campaign.status == AutopilotCampaignStatus.COMPLETED:
        return _stored_replay_result(program=program, campaign=campaign, team_run=team_run)
    if campaign.status != AutopilotCampaignStatus.RUNNING or campaign.completed_at is not None:
        _fail("PROGRAM_EVALUATION_CAMPAIGN_NOT_RUNNING", "only RUNNING may complete")
    if program.status not in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }:
        _fail("PROGRAM_EVALUATION_PROGRAM_NOT_RUNNABLE", "Program cannot accept evaluation")

    _verified_hash_document(program.validated_playbook, field="validated_playbook")
    runtime = _validated_runtime_evidence(
        program=program,
        campaign=campaign,
        team_run=team_run,
    )
    _cancel_open_followups(campaign)
    program_campaign_ids = tuple(
        AutopilotCampaign.objects.filter(growth_program=program).values_list("id", flat=True)
    )
    attempts = tuple(
        DeliveryAttempt.objects.select_for_update()
        .select_related(
            "journey",
            "message_version__page_version",
            "policy_decision",
        )
        .filter(journey__campaign_id__in=program_campaign_ids)
        .order_by("completed_at", "id")
    )
    if any(attempt.status not in _TERMINAL_DELIVERY_STATUSES for attempt in attempts):
        _fail("PROGRAM_EVALUATION_DELIVERY_IN_FLIGHT", "a delivery remains non-terminal")
    delivered_attempts = tuple(
        attempt for attempt in attempts if attempt.status == DeliveryAttemptStatus.DELIVERED
    )
    delivery_documents = tuple(
        _delivery_receipt_document(attempt) for attempt in delivered_attempts
    )
    events = tuple(
        EngagementEvent.objects.select_related("journey")
        .filter(journey__campaign_id__in=program_campaign_ids)
        .order_by("occurred_at", "id")
    )
    followups = tuple(
        FollowupSchedule.objects.select_for_update()
        .filter(journey__campaign_id__in=program_campaign_ids)
        .order_by("due_at", "id")
    )
    evaluation_at = _business_completion_at(
        campaign=campaign,
        attempts=attempts,
        events=events,
        followups=followups,
    )
    closure_refs = tuple(
        f"followup-schedule:{schedule.id}:{schedule.stop_reason}"
        for schedule in followups
        if schedule.status == FollowupStatus.CANCELLED and schedule.stop_reason
    )
    evidence_refs = tuple(
        sorted(
            {
                _program_ref(program),
                _campaign_ref(campaign),
                _team_run_ref(team_run),
                *(f"agent-artifact:{item.id}" for item in runtime.artifacts),
                *(item.receipt_ref for item in runtime.receipts),
                *(f"delivery-attempt:{item.id}" for item in attempts),
                *(f"engagement-event:{item.id}" for item in events),
                *closure_refs,
            }
        )
    )
    policy_input, policy_result, metrics = _policy_projection(
        program=program,
        current_campaign=campaign,
        attempts=attempts,
        events=events,
        evaluation_at=evaluation_at,
        evidence_refs=evidence_refs,
    )
    status_before = program.status
    _apply_program_decision(
        program=program,
        policy=policy_result,
        evaluation_at=evaluation_at,
    )

    evaluation_document = {
        "schema_version": PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION,
        "organization_id": str(organization_id),
        "execution_mode": ExecutionMode.DRY_RUN,
        "simulation": True,
        "scenario_id": str(campaign.scenario_id),
        "correlation_id": str(campaign.correlation_id),
        "growth_program_ref": _program_ref(program),
        "campaign_ref": _campaign_ref(campaign),
        "team_run_ref": _team_run_ref(team_run),
        "parent_fingerprint": campaign.statistics["parent_fingerprint"],
        "campaign_fingerprint": campaign.request_fingerprint,
        "admission_hash": runtime.admission_hash,
        "artifact_receipts": [
            {
                "artifact_ref": f"agent-artifact:{item.id}",
                "content_hash": item.content_hash,
            }
            for item in runtime.artifacts
        ],
        "application_refs": [f"artifact-application:{item.id}" for item in runtime.applications],
        "stage_receipts": [
            {
                "receipt_ref": item.receipt_ref,
                "result_set_hash": item.result_set_hash,
            }
            for item in runtime.receipts
        ],
        "delivery_receipts": [
            {
                "delivery_attempt_ref": f"delivery-attempt:{attempt.id}",
                "provider_receipt_ref": document["provider_receipt_ref"],
                "provider_receipt_hash": attempt.provider_receipt_hash,
                "contact_kind": attempt.message_version.message_type,
                "account_key": attempt.journey.normalized_account_key,
            }
            for attempt, document in zip(delivered_attempts, delivery_documents, strict=True)
        ],
        "followup_closure_refs": list(closure_refs),
        "metrics": metrics,
        "policy_input": policy_input.model_dump(mode="json"),
        "policy_result": policy_result.model_dump(mode="json"),
        "program_status_before": status_before,
        "program_status_after": program.status,
        "completed_at": _utc_text(evaluation_at),
        "external_side_effect_count": 0,
        "evidence_refs": list(evidence_refs),
    }
    evaluation_document = _canonical_json(evaluation_document)
    evaluation_document["content_hash"] = canonical_sha256(evaluation_document)

    campaign_statistics = dict(campaign.statistics)
    if "completion_evaluation" in campaign_statistics:
        _fail("PROGRAM_EVALUATION_IDEMPOTENCY_CONFLICT", "Campaign already has another receipt")
    campaign_statistics["completion_evaluation"] = evaluation_document
    campaign.statistics = campaign_statistics
    campaign.status = AutopilotCampaignStatus.COMPLETED
    campaign.completed_at = evaluation_at
    campaign.save(update_fields=["statistics", "status", "completed_at", "updated_at"])

    program_statistics = dict(program.statistics)
    history = program_statistics.get("activation_history")
    if history is None:
        history = {
            "schema_version": PROGRAM_ACTIVATION_HISTORY_SCHEMA_VERSION,
            "entries": [],
        }
    if (
        not isinstance(history, dict)
        or history.get("schema_version") != PROGRAM_ACTIVATION_HISTORY_SCHEMA_VERSION
        or not isinstance(history.get("entries"), list)
    ):
        _fail("PROGRAM_EVALUATION_HISTORY_INVALID", "Program activation history is malformed")
    history_entry = {
        "campaign_ref": _campaign_ref(campaign),
        "team_run_ref": _team_run_ref(team_run),
        "evaluation_hash": evaluation_document["content_hash"],
        "policy_decision": policy_result.decision.value,
        "completed_at": _utc_text(evaluation_at),
    }
    if any(entry.get("campaign_ref") == _campaign_ref(campaign) for entry in history["entries"]):
        _fail("PROGRAM_EVALUATION_HISTORY_CONFLICT", "Campaign history already exists")
    history["entries"].append(history_entry)
    program_statistics["activation_history"] = history
    program.statistics = program_statistics
    program.save(
        update_fields=[
            "status",
            "paused_from_status",
            "review_from_status",
            "last_validated_at",
            "retired_at",
            "statistics",
            "updated_at",
        ]
    )

    audit_after = {
        "growth_program_ref": _program_ref(program),
        "team_run_ref": _team_run_ref(team_run),
        "evaluation_hash": evaluation_document["content_hash"],
        "policy_decision": policy_result.decision.value,
        "program_status": program.status,
        "completed_at": _utc_text(evaluation_at),
        "external_side_effect_count": 0,
    }
    AuditEvent.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.DRY_RUN,
        actor_type=ActorType.SYSTEM,
        action=PROGRAM_CAMPAIGN_EVALUATION_AUDIT_ACTION,
        entity_type="AUTOPILOT_CAMPAIGN",
        entity_id=campaign.id,
        before={
            "campaign_status": AutopilotCampaignStatus.RUNNING,
            "program_status": status_before,
        },
        after=audit_after,
        request_id=f"program-evaluation:{campaign.id}",
    )
    return ProgramCampaignEvaluationResult(
        organization_id=organization_id,
        growth_program_id=program.id,
        campaign_id=campaign.id,
        team_run_id=team_run.id,
        completed_at=evaluation_at,
        policy_decision=policy_result.decision,
        reason_codes=tuple(policy_result.reason_codes),
        program_status=program.status,
        evaluation_hash=evaluation_document["content_hash"],
        created=True,
    )
