"""Governed cross-run memory for a graduated GrowthProgram.

Memory is context, never authority.  These records may explain which frozen
playbook a later TeamRun should start from, but delivery services must still
enforce claims, suppression, frequency, budget, and policy from their ledgers.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
)
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyStage,
    canonical_payload_hash,
)
from growth_runtime.journey_contracts_v2 import (
    ProgramJourneyStageReceiptV2,
    ProgramJourneyStageRequestV2,
)
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EngagementEventType,
    FollowupSchedule,
    GateOutcome,
    GateResult,
    Handoff,
    JourneyStatus,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from portfolio.contracts import canonical_sha256
from teams.models import ExecutionMode

from .models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    MemoryRecord,
    MemoryRecordStatus,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamWorkItemStatus,
)

PROGRAM_MEMORY_SCOPE_TYPE = "GROWTH_PROGRAM"
PROGRAM_PLAYBOOK_MEMORY_TYPE = "VALIDATED_PROGRAM_PLAYBOOK"
PROGRAM_PLAYBOOK_MEMORY_SCHEMA_VERSION = "validated-program-playbook-memory.v1"
PROGRAM_PLAYBOOK_MEMORY_TTL = timedelta(days=30)
PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION = "program-campaign-learning-memory.v1"
PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION = "program-campaign-evaluation.v1"
PROGRAM_JOURNEY_RUN_SCHEMA_VERSION = "showra.growth.program-journey-team-run.v2"
PROGRAM_JOURNEY_LEDGER_KEY = "program_journey_stage_receipts_v2"
PROGRAM_JOURNEY_LEDGER_SCHEMA_VERSION = "showra.growth.program-journey-stage-ledger.v2"
PROGRAM_JOURNEY_STAGE_RESULT_SCHEMA_VERSION = "showra.growth.program-journey-stage-result.v2"
PROGRAM_JOURNEY_APPLICATION_SERVICE_VERSION = "program-journey-stage-application.v2"
PROGRAM_JOURNEY_POLICY_VERSION = "program-journey-runtime-admission.v2"

_PROGRAM_JOURNEY_STAGE_ORDER = tuple(JourneyStage)
_PROGRAM_JOURNEY_STAGE_ROLES = dict(
    zip(_PROGRAM_JOURNEY_STAGE_ORDER, JOURNEY_AGENT_ORDER, strict=True)
)
_PROGRAM_JOURNEY_COUNTER_FIELDS = (
    "journey_count",
    "eligible_count",
    "excluded_count",
    "review_count",
    "delivery_count",
    "followup_count",
    "handoff_count",
    "suppression_count",
)
_DELIVERY_TERMINAL_STATUSES = {
    DeliveryAttemptStatus.DELIVERED,
    DeliveryAttemptStatus.FAILED,
}
_DEEP_BEHAVIOR_EVENT_TYPES = {
    EngagementEventType.SPEC_VIEWED,
    EngagementEventType.EVIDENCE_VIEWED,
    EngagementEventType.CTA_CLICKED,
}
_HIGH_VALUE_EVENT_TYPES = {
    EngagementEventType.REPLY_RECEIVED,
    EngagementEventType.INQUIRY_SUBMITTED,
    EngagementEventType.SAMPLE_REQUESTED,
}
_SALES_HANDOFF_TYPES = {
    "REPLY",
    "INQUIRY",
    "SAMPLE_REQUEST",
    "SALES_OPPORTUNITY",
}
_CUMULATIVE_SCALAR_FIELDS = (
    "completed_campaign_count",
    "processed_account_count",
    "gate_result_count",
    "initial_delivered_count",
    "followup_delivered_count",
    "provider_receipt_count",
    "deep_behavior_event_count",
    "deep_behavior_account_count",
    "simulated_high_value_event_count",
    "active_suppression_count",
    "completed_followups",
)
_CUMULATIVE_MAPPING_FIELDS = (
    "gate_outcomes",
    "delivery_statuses",
    "engagement_event_types",
    "handoff_types",
    "handoff_statuses",
    "suppression_reasons",
    "followup_schedule_statuses",
)


class ProgramMemoryError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ProgramMemoryProjection:
    memory_id: UUID
    memory_ref: str
    content_hash: str
    version: int
    valid_from: datetime
    expires_at: datetime
    created: bool


@dataclass(frozen=True, slots=True)
class _CompletedProgramCampaignScope:
    program: GrowthProgram
    campaign: AutopilotCampaign
    team_run: TeamRun
    source_memory: MemoryRecord
    decision: GraduationDecision


@dataclass(frozen=True, slots=True)
class _CompletedCampaignEvidence:
    current_results: dict[str, Any]
    result_document: dict[str, Any]
    result_content_hash: str
    campaign_content_hash: str
    team_run_content_hash: str
    delivery_receipt_set_hash: str
    provider_receipts: tuple[tuple[str, str], ...]
    artifacts: tuple[AgentArtifact, ...]
    stage_receipts: tuple[ProgramJourneyStageReceiptV2, ...]
    source_artifact: AgentArtifact


@dataclass(frozen=True, slots=True)
class _LockedCampaignRows:
    journeys: tuple[ProspectJourney, ...]
    gates: tuple[GateResult, ...]
    attempts: tuple[DeliveryAttempt, ...]
    events: tuple[EngagementEvent, ...]
    schedules: tuple[FollowupSchedule, ...]
    handoffs: tuple[Handoff, ...]
    suppressions: tuple[SuppressionEntry, ...]


def _fail(reason_code: str, message: str) -> None:
    raise ProgramMemoryError(reason_code, message)


def _memory_ref(memory_id: UUID, version: int) -> str:
    return f"memory-record:{memory_id}:v{version}"


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _program_ref(program: GrowthProgram) -> str:
    return f"growth-program:{program.id}:v{program.version}"


def _team_run_ref(team_run: TeamRun) -> str:
    return f"team-run:{team_run.id}"


def _verified_completion_evaluation(
    *,
    program: GrowthProgram,
    campaign: AutopilotCampaign,
    team_run: TeamRun,
) -> Mapping[str, Any]:
    document = campaign.statistics.get("completion_evaluation")
    if not isinstance(document, dict):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INCOMPLETE",
            "Campaign has no durable completion evaluation receipt",
        )
    claimed = document.get("content_hash")
    unsigned = dict(document)
    unsigned.pop("content_hash", None)
    completed_at = document.get("completed_at")
    try:
        parsed_completed_at = datetime.fromisoformat(str(completed_at).replace("Z", "+00:00"))
    except ValueError:
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
            "Campaign completion timestamp is malformed",
        )
    if (
        not isinstance(claimed, str)
        or claimed != canonical_sha256(unsigned)
        or document.get("schema_version") != PROGRAM_CAMPAIGN_EVALUATION_SCHEMA_VERSION
        or document.get("organization_id") != str(program.organization_id)
        or document.get("execution_mode") != program.execution_mode
        or document.get("simulation") != program.simulation
        or document.get("scenario_id") != str(program.scenario_id)
        or document.get("correlation_id") != str(program.correlation_id)
        or document.get("growth_program_ref") != _program_ref(program)
        or document.get("campaign_ref") != _campaign_ref(campaign)
        or document.get("team_run_ref") != _team_run_ref(team_run)
        or document.get("campaign_fingerprint") != campaign.request_fingerprint
        or document.get("external_side_effect_count") != 0
        or parsed_completed_at != campaign.completed_at
    ):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
            "Campaign completion evaluation receipt drifted",
        )
    return document


def _memory_ref_parts(value: Any) -> tuple[UUID, int]:
    prefix = "memory-record:"
    if not isinstance(value, str) or not value.startswith(prefix) or ":v" not in value:
        _fail("PROGRAM_MEMORY_PIN_INVALID", "Campaign has no canonical memory reference")
    raw_id, raw_version = value.removeprefix(prefix).rsplit(":v", 1)
    try:
        memory_id = UUID(raw_id)
        version = int(raw_version)
    except (TypeError, ValueError):
        _fail("PROGRAM_MEMORY_PIN_INVALID", "Campaign memory reference is malformed")
    if version < 1:
        _fail("PROGRAM_MEMORY_PIN_INVALID", "Campaign memory version must be positive")
    return memory_id, version


def _load_completed_campaign_scope(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    campaign_id: UUID,
    team_run_id: UUID,
) -> _CompletedProgramCampaignScope:
    try:
        program = (
            GrowthProgram.objects.select_for_update(of=("self",))
            .select_related(
                "mandate",
                "hypothesis",
                "product_snapshot",
                "source_experiment",
                "scenario",
            )
            .get(id=growth_program_id, organization_id=organization_id)
        )
    except GrowthProgram.DoesNotExist:
        _fail("PROGRAM_MEMORY_PROGRAM_NOT_FOUND", "GrowthProgram was not found")
    try:
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related("scenario", "runtime_binding")
            .get(
                id=campaign_id,
                organization_id=organization_id,
                growth_program_id=program.id,
            )
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("PROGRAM_MEMORY_CAMPAIGN_NOT_FOUND", "Program Campaign was not found")
    try:
        team_run = TeamRun.objects.select_for_update().get(
            id=team_run_id,
            organization_id=organization_id,
        )
    except TeamRun.DoesNotExist:
        _fail("PROGRAM_MEMORY_TEAM_RUN_NOT_FOUND", "Program Campaign TeamRun was not found")

    campaign_ref = _campaign_ref(campaign)
    if (
        TeamRun.objects.filter(
            organization_id=organization_id,
            execution_mode=campaign.execution_mode,
            input_cursor=campaign_ref,
        ).count()
        != 1
    ):
        _fail(
            "PROGRAM_MEMORY_TEAM_RUN_SET_INVALID",
            "Program Campaign must resolve to exactly one TeamRun",
        )
    if program.status not in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }:
        _fail("PROGRAM_MEMORY_PROGRAM_NOT_RUNNABLE", "GrowthProgram is not runnable")
    if (
        program.execution_mode != ExecutionMode.DRY_RUN
        or not program.simulation
        or program.scenario_id is None
        or campaign.execution_mode != ExecutionMode.DRY_RUN
        or not campaign.simulation
        or campaign.scenario_id is None
        or team_run.execution_mode != ExecutionMode.DRY_RUN
        or not team_run.simulation
        or team_run.scenario_id is None
    ):
        _fail(
            "PROGRAM_MEMORY_EXECUTION_SCOPE_MISMATCH",
            "Slice 4 learning requires one simulated DRY_RUN scope",
        )
    if (
        campaign.experiment_id is not None
        or campaign.growth_program_id != program.id
        or campaign.team_id != program.team_id
        or campaign.mandate_id != program.mandate_id
        or campaign.mandate_version != program.mandate_version
        or campaign.hypothesis_id != program.hypothesis_id
        or campaign.product_snapshot_id != program.product_snapshot_id
        or campaign.runtime_binding_id != program.runtime_binding_id
        or campaign.activation_epoch != program.activation_epoch
        or campaign.binding_generation != program.binding_generation
        or campaign.execution_mode != program.execution_mode
        or campaign.simulation != program.simulation
        or campaign.scenario_id != program.scenario_id
        or campaign.correlation_id != program.correlation_id
    ):
        _fail("PROGRAM_MEMORY_CAMPAIGN_SCOPE_MISMATCH", "Campaign crossed Program lineage")
    if (
        campaign.status != AutopilotCampaignStatus.COMPLETED
        or campaign.started_at is None
        or campaign.completed_at is None
        or campaign.completed_at < campaign.started_at
    ):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_NOT_COMPLETED",
            "Campaign must be durably COMPLETED before learning",
        )
    usage = team_run.usage
    if (
        team_run.status != TeamRunStatus.COMPLETED
        or team_run.outcome != TeamRunOutcome.PROGRESSED
        or team_run.completed_at is None
        or team_run.team_id != program.team_id
        or team_run.runtime_binding_id != program.runtime_binding_id
        or team_run.mandate_id != program.mandate_id
        or team_run.mandate_version != program.mandate_version
        or team_run.execution_mode != program.execution_mode
        or team_run.simulation != program.simulation
        or team_run.scenario_id != program.scenario_id
        or team_run.correlation_id != program.correlation_id
        or team_run.input_cursor != campaign_ref
        or usage.get("schema_version") != PROGRAM_JOURNEY_RUN_SCHEMA_VERSION
        or usage.get("growth_program_id") != str(program.id)
        or usage.get("campaign_id") != str(campaign.id)
        or usage.get("external_side_effect_count") != 0
    ):
        _fail(
            "PROGRAM_MEMORY_TEAM_RUN_NOT_COMPLETED",
            "TeamRun must contain the completed zero-side-effect Program result",
        )
    if any(
        timezone.is_naive(value)
        for value in (campaign.started_at, campaign.completed_at, team_run.completed_at)
    ):
        _fail("PROGRAM_MEMORY_CLOCK_INVALID", "completion checkpoints must be timezone-aware")

    _verified_completion_evaluation(
        program=program,
        campaign=campaign,
        team_run=team_run,
    )

    memory_id, memory_version = _memory_ref_parts(campaign.statistics.get("program_memory_ref"))
    try:
        source_memory = MemoryRecord.objects.select_for_update().get(
            id=memory_id,
            version=memory_version,
            organization_id=organization_id,
            team_id=program.team_id,
            execution_mode=program.execution_mode,
            scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
            scope_id=program.id,
            memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        )
    except MemoryRecord.DoesNotExist:
        _fail("PROGRAM_MEMORY_PIN_NOT_FOUND", "Campaign-pinned Program memory was not found")
    source_hash = verified_program_memory_hash(source_memory)
    if (
        campaign.statistics.get("program_memory_content_hash") != source_hash
        or campaign.statistics.get("program_memory_version") != source_memory.version
        or campaign.statistics.get("program_memory_expires_at")
        != (source_memory.expires_at.isoformat() if source_memory.expires_at else None)
        or campaign.statistics.get("program_memory_authority") != "CONTEXT_ONLY"
        or source_memory.simulation != program.simulation
        or source_memory.scenario_id != program.scenario_id
        or source_memory.correlation_id != program.correlation_id
    ):
        _fail("PROGRAM_MEMORY_PIN_MISMATCH", "Campaign memory pin drifted")
    decision = _source_decision(program)
    return _CompletedProgramCampaignScope(
        program=program,
        campaign=campaign,
        team_run=team_run,
        source_memory=source_memory,
        decision=decision,
    )


def _canonical_hash(document: Mapping[str, Any], *, field: str) -> str:
    claimed = document.get("content_hash")
    if not isinstance(claimed, str) or not claimed.startswith("sha256:"):
        _fail("PROGRAM_MEMORY_SOURCE_HASH_INVALID", f"{field} has no canonical content hash")
    unsigned = dict(document)
    unsigned.pop("content_hash", None)
    if canonical_sha256(unsigned) != claimed:
        _fail("PROGRAM_MEMORY_SOURCE_HASH_INVALID", f"{field} content hash does not verify")
    return claimed


def _decision_id(program: GrowthProgram) -> UUID:
    value = program.validated_playbook.get("graduation_decision_ref")
    prefix = "graduation-decision:"
    if not isinstance(value, str) or not value.startswith(prefix):
        _fail("PROGRAM_MEMORY_DECISION_REF_INVALID", "playbook decision reference is missing")
    try:
        return UUID(value.removeprefix(prefix))
    except ValueError:
        _fail("PROGRAM_MEMORY_DECISION_REF_INVALID", "playbook decision reference is malformed")


def _source_decision(program: GrowthProgram) -> GraduationDecision:
    try:
        decision = GraduationDecision.objects.get(
            id=_decision_id(program),
            experiment_id=program.source_experiment_id,
        )
    except GraduationDecision.DoesNotExist:
        _fail("PROGRAM_MEMORY_DECISION_NOT_FOUND", "the pinned GraduationDecision was not found")
    if (
        decision.decision != GraduationDecisionType.PROMOTE
        or decision.decision_at != program.started_at
        or program.validated_playbook.get("graduation_decision_version")
        != decision.decision_version
        or program.validated_playbook.get("graduation_policy_input_hash")
        != decision.policy_input_hash
        or program.validated_playbook.get("graduation_policy_output_hash")
        != decision.policy_output_hash
    ):
        _fail("PROGRAM_MEMORY_DECISION_LINEAGE_INVALID", "graduation lineage no longer matches")
    return decision


def _expiry(program: GrowthProgram) -> datetime:
    expires_at = program.started_at + PROGRAM_PLAYBOOK_MEMORY_TTL
    mandate_expiry = program.mandate.expires_at
    if mandate_expiry is not None:
        expires_at = min(expires_at, mandate_expiry)
    if expires_at <= program.started_at:
        _fail("PROGRAM_MEMORY_EXPIRY_INVALID", "memory would already be expired at Program start")
    return expires_at


def _memory_payload(
    *,
    program: GrowthProgram,
    decision: GraduationDecision,
) -> dict[str, Any]:
    playbook = program.validated_playbook
    _canonical_hash(playbook, field="validated_playbook")
    rules = program.revalidation_rules
    _canonical_hash(rules, field="revalidation_rules")
    clock_refs = playbook.get("logical_clock_checkpoint_refs")
    clock_hashes = playbook.get("logical_clock_checkpoint_hashes")
    if (
        not isinstance(clock_refs, list)
        or not clock_refs
        or not isinstance(clock_hashes, list)
        or len(clock_refs) != len(clock_hashes)
    ):
        _fail("PROGRAM_MEMORY_CLOCK_LINEAGE_INVALID", "playbook clock receipts are incomplete")
    return {
        "schema_version": PROGRAM_PLAYBOOK_MEMORY_SCHEMA_VERSION,
        "program_ref": f"growth-program:{program.id}:v{program.version}",
        "graduation_decision_ref": f"graduation-decision:{decision.id}",
        "graduation_decision_version": decision.decision_version,
        "validated_playbook_content_hash": playbook["content_hash"],
        "revalidation_rules_content_hash": rules["content_hash"],
        "mandate_ref": f"growth-mandate:{program.mandate_id}:v{program.mandate_version}",
        "hypothesis_ref": (
            f"product-market-hypothesis:{program.hypothesis_id}:v{program.hypothesis.version}"
        ),
        "product_snapshot_ref": f"product-snapshot:{program.product_snapshot_id}",
        "product_snapshot_content_hash": program.product_snapshot.content_hash,
        "strategy": {
            "application_scenario": playbook.get("application_scenario"),
            "downstream_industry": playbook.get("downstream_industry"),
            "target_account_type": playbook.get("target_account_type"),
            "geographic_region": playbook.get("geographic_region"),
            "preferred_channel": playbook.get("preferred_channel"),
            "value_proposition": playbook.get("value_proposition"),
            "conversion_action": playbook.get("conversion_action"),
            "page_template_versions": playbook.get("page_template_versions"),
            "approved_claim_refs": playbook.get("approved_claim_refs"),
            "followup_policy_versions": playbook.get("followup_policy_versions"),
        },
        "logical_clock": {
            "timeline_ref": playbook.get("logical_clock_timeline_ref"),
            "timeline_content_hash": playbook.get("logical_clock_timeline_hash"),
            "checkpoint_refs": clock_refs,
            "checkpoint_hashes": clock_hashes,
            "graduated_at": decision.decision_at.isoformat(),
        },
        "evidence_boundary": {
            "execution_mode": program.execution_mode,
            "simulation": program.simulation,
            "proves": [
                "DETERMINISTIC_POLICY_PATH",
                "PROVIDER_CONTRACT_PATH",
                "PROGRAM_LINEAGE_PATH",
            ],
            "does_not_prove": [
                "REAL_MARKET_DEMAND",
                "REAL_MESSAGE_DELIVERY",
                "REAL_BUYER_INTENT",
            ]
            if program.simulation
            else [],
        },
        "authority_boundary": {
            "can_inform_strategy": True,
            "can_authorize_delivery": False,
            "can_override_suppression": False,
            "can_expand_budget_or_region": False,
        },
    }


def _assert_program_memory_context(
    *,
    memory: MemoryRecord,
    program: GrowthProgram,
    decision: GraduationDecision,
) -> None:
    expected = _memory_payload(program=program, decision=decision)
    actual = memory.structured_value
    if not isinstance(actual, dict):
        _fail("PROGRAM_MEMORY_PAYLOAD_INVALID", "Program memory payload is not an object")
    for field, value in expected.items():
        if field == "schema_version":
            continue
        if actual.get(field) != value:
            _fail(
                "PROGRAM_MEMORY_CONTEXT_DRIFT",
                f"Program memory {field} no longer matches its governed source",
            )
    if actual.get("schema_version") not in {
        PROGRAM_PLAYBOOK_MEMORY_SCHEMA_VERSION,
        PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION,
    }:
        _fail("PROGRAM_MEMORY_SCHEMA_INVALID", "Program memory schema is not supported")
    if memory.epistemic_classification != EpistemicClassification.SUPPORTED_INFERENCE:
        _fail("PROGRAM_MEMORY_EPISTEMIC_INVALID", "Program memory changed truth class")
    if memory.created_by_role != AgentRole.EXPERIMENT_MANAGER:
        _fail("PROGRAM_MEMORY_CREATOR_INVALID", "Program memory creator role drifted")


def _zero_cumulative_results() -> dict[str, Any]:
    return {
        **{field: 0 for field in _CUMULATIVE_SCALAR_FIELDS},
        **{field: {} for field in _CUMULATIVE_MAPPING_FIELDS},
    }


def _validated_cumulative_results(memory: MemoryRecord) -> dict[str, Any]:
    value = memory.structured_value.get("cumulative_results")
    if value is None and memory.version == 1:
        return _zero_cumulative_results()
    if not isinstance(value, dict) or set(value) != {
        *_CUMULATIVE_SCALAR_FIELDS,
        *_CUMULATIVE_MAPPING_FIELDS,
    }:
        _fail("PROGRAM_MEMORY_CUMULATIVE_INVALID", "prior cumulative result shape drifted")
    result: dict[str, Any] = {}
    for field in _CUMULATIVE_SCALAR_FIELDS:
        item = value.get(field)
        if not isinstance(item, int) or isinstance(item, bool) or item < 0:
            _fail("PROGRAM_MEMORY_CUMULATIVE_INVALID", f"{field} must be non-negative")
        result[field] = item
    for field in _CUMULATIVE_MAPPING_FIELDS:
        item = value.get(field)
        if not isinstance(item, dict):
            _fail("PROGRAM_MEMORY_CUMULATIVE_INVALID", f"{field} must be an object")
        normalized: dict[str, int] = {}
        for key, count in item.items():
            if (
                not isinstance(key, str)
                or not key
                or not isinstance(count, int)
                or isinstance(count, bool)
                or count < 0
            ):
                _fail("PROGRAM_MEMORY_CUMULATIVE_INVALID", f"{field} contains invalid counts")
            normalized[key] = count
        result[field] = dict(sorted(normalized.items()))
    return result


def _merge_cumulative_results(
    *,
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for field in _CUMULATIVE_SCALAR_FIELDS:
        merged[field] = int(previous[field]) + int(current[field])
    for field in _CUMULATIVE_MAPPING_FIELDS:
        counter = Counter(previous[field])
        counter.update(current[field])
        merged[field] = dict(sorted(counter.items()))
    return merged


def _assert_row_context(
    row: Any,
    *,
    scope: _CompletedProgramCampaignScope,
    require_correlation: bool = True,
) -> None:
    program = scope.program
    if (
        row.organization_id != program.organization_id
        or row.execution_mode != program.execution_mode
        or row.simulation != program.simulation
        or row.scenario_id != program.scenario_id
        or (require_correlation and row.correlation_id != program.correlation_id)
    ):
        _fail("PROGRAM_MEMORY_FACT_SCOPE_MISMATCH", "Campaign fact crossed execution scope")


def _lock_campaign_rows(scope: _CompletedProgramCampaignScope) -> _LockedCampaignRows:
    campaign = scope.campaign
    journeys = tuple(
        ProspectJourney.objects.select_for_update().filter(campaign_id=campaign.id).order_by("id")
    )
    if not journeys:
        _fail("PROGRAM_MEMORY_JOURNEY_SET_INCOMPLETE", "completed Campaign has no Journeys")
    if len({item.normalized_account_key for item in journeys}) != len(journeys):
        _fail("PROGRAM_MEMORY_JOURNEY_SET_INCOMPLETE", "Campaign account set is duplicated")
    unfinished_journey_statuses = {
        JourneyStatus.DISCOVERED,
        JourneyStatus.ENRICHING,
        JourneyStatus.SCREENING,
        JourneyStatus.ELIGIBLE,
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
    }
    for journey in journeys:
        _assert_row_context(journey, scope=scope)
        if (
            journey.mandate_id != scope.program.mandate_id
            or journey.mandate_version != scope.program.mandate_version
            or journey.hypothesis_id != scope.program.hypothesis_id
            or journey.product_snapshot_id != scope.program.product_snapshot_id
            or journey.runtime_binding_id != scope.program.runtime_binding_id
            or journey.activation_epoch != scope.program.activation_epoch
            or journey.binding_generation != scope.program.binding_generation
            or journey.status in unfinished_journey_statuses
        ):
            _fail("PROGRAM_MEMORY_JOURNEY_SET_INCOMPLETE", "Journey facts are not finalized")

    gates = tuple(
        GateResult.objects.filter(journey__campaign_id=campaign.id).order_by(
            "journey_id", "gate_code", "id"
        )
    )
    gate_map: dict[UUID, list[GateResult]] = {journey.id: [] for journey in journeys}
    for gate in gates:
        _assert_row_context(gate, scope=scope)
        gate_map.setdefault(gate.journey_id, []).append(gate)
    for journey in journeys:
        critical = [item for item in gate_map[journey.id] if item.critical]
        if not critical:
            _fail("PROGRAM_MEMORY_GATE_SET_INCOMPLETE", "Journey has no critical GateResult")
        if any(item.outcome == GateOutcome.FAIL for item in critical):
            derived = GateOutcome.FAIL
        elif any(item.outcome == GateOutcome.UNKNOWN for item in critical):
            derived = GateOutcome.UNKNOWN
        elif all(item.outcome == GateOutcome.PASS for item in critical):
            derived = GateOutcome.PASS
        else:
            _fail("PROGRAM_MEMORY_GATE_SET_INCOMPLETE", "critical GateResult is malformed")
        if journey.account_gate_status != derived:
            _fail("PROGRAM_MEMORY_GATE_SET_INCOMPLETE", "Journey Gate summary drifted")

    attempts = tuple(
        DeliveryAttempt.objects.select_for_update()
        .select_related("journey", "message_version")
        .filter(journey__campaign_id=campaign.id)
        .order_by("id")
    )
    for attempt in attempts:
        _assert_row_context(attempt, scope=scope)
        if (
            attempt.status not in _DELIVERY_TERMINAL_STATUSES
            or not attempt.provider_delivery_ref
            or not attempt.provider_receipt_ref
            or not attempt.provider_receipt_hash.startswith("sha256:")
            or len(attempt.provider_receipt_hash) != 71
            or attempt.submitted_at is None
            or attempt.completed_at is None
        ):
            _fail(
                "PROGRAM_MEMORY_DELIVERY_RECEIPT_INCOMPLETE",
                "every completed Campaign delivery needs a terminal provider receipt",
            )
    if len({item.provider_receipt_ref for item in attempts}) != len(attempts):
        _fail("PROGRAM_MEMORY_DELIVERY_RECEIPT_INCOMPLETE", "provider receipts are duplicated")

    events = tuple(
        EngagementEvent.objects.filter(journey__campaign_id=campaign.id).order_by(
            "occurred_at", "provider_event_id", "id"
        )
    )
    for event in events:
        _assert_row_context(event, scope=scope)
        if not event.content_hash.startswith("sha256:") or len(event.content_hash) != 71:
            _fail("PROGRAM_MEMORY_EVENT_RECEIPT_INCOMPLETE", "event receipt hash is missing")

    schedules = tuple(
        FollowupSchedule.objects.select_for_update()
        .filter(journey__campaign_id=campaign.id)
        .order_by("id")
    )
    for schedule in schedules:
        _assert_row_context(schedule, scope=scope)
        if schedule.completed_followups > schedule.max_followups:
            _fail("PROGRAM_MEMORY_FOLLOWUP_SET_INCOMPLETE", "follow-up count exceeds policy")

    handoffs = tuple(
        Handoff.objects.select_for_update().filter(journey__campaign_id=campaign.id).order_by("id")
    )
    for handoff in handoffs:
        _assert_row_context(handoff, scope=scope)
        if handoff.handoff_type in _SALES_HANDOFF_TYPES and handoff.source_event_id is None:
            _fail(
                "PROGRAM_MEMORY_HANDOFF_SET_INCOMPLETE",
                "customer-response Handoff has no source event",
            )

    account_keys = [item.normalized_account_key for item in journeys]
    suppressions = tuple(
        SuppressionEntry.objects.select_for_update()
        .filter(
            organization_id=scope.program.organization_id,
            execution_mode=scope.program.execution_mode,
            scenario_id=scope.program.scenario_id,
            normalized_account_key__in=account_keys,
            status=SuppressionStatus.ACTIVE,
        )
        .order_by("id")
    )
    for suppression in suppressions:
        _assert_row_context(suppression, scope=scope, require_correlation=False)

    return _LockedCampaignRows(
        journeys=journeys,
        gates=gates,
        attempts=attempts,
        events=events,
        schedules=schedules,
        handoffs=handoffs,
        suppressions=suppressions,
    )


def _sorted_counter(values: Sequence[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _campaign_result_documents(
    *,
    scope: _CompletedProgramCampaignScope,
    rows: _LockedCampaignRows,
) -> tuple[dict[str, Any], dict[str, Any], str, str, str]:
    initial_delivered = [
        item
        for item in rows.attempts
        if item.message_version.message_type == "INITIAL_OUTREACH"
        and item.status == DeliveryAttemptStatus.DELIVERED
    ]
    followup_delivered = [
        item
        for item in rows.attempts
        if item.message_version.message_type == "FOLLOWUP_VALUE_POINT"
        and item.status == DeliveryAttemptStatus.DELIVERED
    ]
    deep_events = [item for item in rows.events if item.event_type in _DEEP_BEHAVIOR_EVENT_TYPES]
    high_value_events = [item for item in rows.events if item.event_type in _HIGH_VALUE_EVENT_TYPES]
    current_results = {
        "completed_campaign_count": 1,
        "processed_account_count": len(rows.journeys),
        "gate_result_count": len(rows.gates),
        "initial_delivered_count": len(initial_delivered),
        "followup_delivered_count": len(followup_delivered),
        "provider_receipt_count": len(rows.attempts),
        "deep_behavior_event_count": len(deep_events),
        "deep_behavior_account_count": len({item.journey_id for item in deep_events}),
        "simulated_high_value_event_count": len(high_value_events),
        "active_suppression_count": len(rows.suppressions),
        "completed_followups": sum(item.completed_followups for item in rows.schedules),
        "gate_outcomes": _sorted_counter([item.account_gate_status for item in rows.journeys]),
        "delivery_statuses": _sorted_counter([item.status for item in rows.attempts]),
        "engagement_event_types": _sorted_counter([item.event_type for item in rows.events]),
        "handoff_types": _sorted_counter([item.handoff_type for item in rows.handoffs]),
        "handoff_statuses": _sorted_counter([item.status for item in rows.handoffs]),
        "suppression_reasons": _sorted_counter([item.reason_code for item in rows.suppressions]),
        "followup_schedule_statuses": _sorted_counter([item.status for item in rows.schedules]),
    }

    delivery_receipt_document = {
        "schema_version": "program-campaign-delivery-receipt-set.v1",
        "campaign_ref": _campaign_ref(scope.campaign),
        "receipts": [
            {
                "provider_receipt_ref": item.provider_receipt_ref,
                "provider_receipt_hash": item.provider_receipt_hash,
                "message_type": item.message_version.message_type,
                "status": item.status,
                "completed_at": item.completed_at.isoformat(),
            }
            for item in sorted(rows.attempts, key=lambda value: value.provider_receipt_ref)
        ],
    }
    delivery_receipt_set_hash = canonical_sha256(delivery_receipt_document)
    fact_set_hashes = {
        "account_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-account-set.v1",
                "account_keys": sorted(item.normalized_account_key for item in rows.journeys),
            }
        ),
        "gate_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-gate-set.v1",
                "rows": [
                    {
                        "journey_id": str(item.journey_id),
                        "gate_code": item.gate_code,
                        "outcome": item.outcome,
                        "critical": item.critical,
                        "input_hash": item.input_hash,
                    }
                    for item in rows.gates
                ],
            }
        ),
        "delivery_receipt_set_hash": delivery_receipt_set_hash,
        "event_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-event-set.v1",
                "rows": [
                    {
                        "event_id": str(item.id),
                        "provider_event_id": item.provider_event_id,
                        "event_type": item.event_type,
                        "content_hash": item.content_hash,
                    }
                    for item in rows.events
                ],
            }
        ),
        "followup_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-followup-set.v1",
                "rows": [
                    {
                        "schedule_id": str(item.id),
                        "status": item.status,
                        "completed_followups": item.completed_followups,
                        "trigger_event_id": (
                            str(item.trigger_event_id) if item.trigger_event_id else None
                        ),
                    }
                    for item in rows.schedules
                ],
            }
        ),
        "handoff_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-handoff-set.v1",
                "rows": [
                    {
                        "handoff_id": str(item.id),
                        "handoff_type": item.handoff_type,
                        "status": item.status,
                        "source_event_id": (
                            str(item.source_event_id) if item.source_event_id else None
                        ),
                    }
                    for item in rows.handoffs
                ],
            }
        ),
        "suppression_set_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-suppression-set.v1",
                "rows": [
                    {
                        "suppression_id": str(item.id),
                        "reason_code": item.reason_code,
                        "status": item.status,
                        "source_event_id": str(item.source_event_id),
                    }
                    for item in rows.suppressions
                ],
            }
        ),
    }
    result_document = {
        "schema_version": "program-campaign-structured-result.v1",
        "program_ref": _program_ref(scope.program),
        "campaign_ref": _campaign_ref(scope.campaign),
        "team_run_ref": _team_run_ref(scope.team_run),
        "campaign_completed_at": scope.campaign.completed_at.isoformat(),
        "simulation": True,
        "execution_mode": ExecutionMode.DRY_RUN,
        "current_results": current_results,
        "journey_statuses": _sorted_counter([item.status for item in rows.journeys]),
        "fact_set_hashes": fact_set_hashes,
        "evidence_boundary": {
            "represents_simulation_results_only": True,
            "can_prove_real_market_demand": False,
            "can_prove_real_delivery": False,
            "can_prove_real_buyer_intent": False,
        },
    }
    result_content_hash = canonical_sha256(result_document)
    campaign_content_hash = canonical_sha256(
        {
            "schema_version": "completed-program-campaign-receipt.v1",
            "campaign_id": str(scope.campaign.id),
            "program_id": str(scope.program.id),
            "request_fingerprint": scope.campaign.request_fingerprint,
            "version": scope.campaign.version,
            "batch_ordinal": scope.campaign.batch_ordinal,
            "status": scope.campaign.status,
            "started_at": scope.campaign.started_at.isoformat(),
            "completed_at": scope.campaign.completed_at.isoformat(),
            "statistics": scope.campaign.statistics,
        }
    )
    team_run_content_hash = canonical_sha256(
        {
            "schema_version": "completed-program-team-run-receipt.v1",
            "team_run_id": str(scope.team_run.id),
            "child_workflow_id": scope.team_run.child_workflow_id,
            "child_workflow_run_id": scope.team_run.child_workflow_run_id,
            "status": scope.team_run.status,
            "outcome": scope.team_run.outcome,
            "input_cursor": scope.team_run.input_cursor,
            "result_refs": scope.team_run.result_refs,
            "usage": scope.team_run.usage,
            "completed_at": scope.team_run.completed_at.isoformat(),
        }
    )
    return (
        current_results,
        result_document,
        result_content_hash,
        campaign_content_hash,
        team_run_content_hash,
    )


def _sha256_ref(value: str) -> str:
    if value.startswith("sha256:") and len(value) == 71:
        return value
    if len(value) == 64 and all(character in "0123456789abcdef" for character in value):
        return f"sha256:{value}"
    _fail("PROGRAM_MEMORY_SOURCE_HASH_INVALID", "source receipt hash is malformed")


def _expected_stage_counters(
    *,
    current_results: Mapping[str, Any],
) -> dict[JourneyStage, dict[str, int]]:
    gate_outcomes = current_results["gate_outcomes"]
    base = {
        "journey_count": current_results["processed_account_count"],
        "eligible_count": gate_outcomes.get(GateOutcome.PASS, 0),
        "excluded_count": gate_outcomes.get(GateOutcome.FAIL, 0),
        "review_count": gate_outcomes.get(GateOutcome.UNKNOWN, 0),
    }
    delivery = {
        **base,
        "delivery_count": current_results["initial_delivered_count"],
        "followup_count": 0,
        "handoff_count": 0,
        "suppression_count": 0,
    }
    final = {
        **base,
        "delivery_count": current_results["initial_delivered_count"],
        "followup_count": current_results["followup_delivered_count"],
        "handoff_count": sum(
            count
            for handoff_type, count in current_results["handoff_types"].items()
            if handoff_type in _SALES_HANDOFF_TYPES
        ),
        "suppression_count": current_results["active_suppression_count"],
    }
    return {
        JourneyStage.DISCOVER_AND_SCREEN: {
            **base,
            "delivery_count": 0,
            "followup_count": 0,
            "handoff_count": 0,
            "suppression_count": 0,
        },
        JourneyStage.PREPARE_AND_DELIVER: delivery,
        JourneyStage.SCHEDULE_FOLLOWUP: delivery,
        JourneyStage.APPLY_EVENTS_AND_FOLLOWUP: final,
    }


def _validate_stage_values(
    *,
    stage: JourneyStage,
    values: Any,
    rows: _LockedCampaignRows,
) -> None:
    if not isinstance(values, dict):
        _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "stage result values are malformed")
    if stage == JourneyStage.DISCOVER_AND_SCREEN:
        actual = values.get("journey_ids")
        expected = {str(item.id) for item in rows.journeys}
    elif stage == JourneyStage.PREPARE_AND_DELIVER:
        actual = values.get("initial_delivery_attempt_ids")
        expected = {
            str(item.id)
            for item in rows.attempts
            if item.message_version.message_type == "INITIAL_OUTREACH"
            and item.status == DeliveryAttemptStatus.DELIVERED
        }
    elif stage == JourneyStage.SCHEDULE_FOLLOWUP:
        actual = values.get("followup_schedule_ids")
        expected = {str(item.id) for item in rows.schedules}
        if values.get("scheduled_count") != len(expected):
            _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "follow-up schedule count drifted")
    else:
        actual = values.get("engagement_event_ids")
        expected = {str(item.id) for item in rows.events}
        followup_ids = {
            str(item.id)
            for item in rows.attempts
            if item.message_version.message_type == "FOLLOWUP_VALUE_POINT"
            and item.status == DeliveryAttemptStatus.DELIVERED
        }
        decisions = values.get("followup_decisions")
        if (
            len(followup_ids) != 1
            or values.get("followup_delivery_attempt_id") not in followup_ids
            or not isinstance(decisions, list)
            or len(decisions)
            != sum(1 for item in rows.journeys if item.account_gate_status == GateOutcome.PASS)
        ):
            _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "engagement refs drifted")
    if (
        not isinstance(actual, list)
        or len(actual) != len(expected)
        or len(set(actual)) != len(actual)
        or set(actual) != expected
    ):
        _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "stage rows drifted from its receipt")


def _validate_completion_evaluation_evidence(
    *,
    scope: _CompletedProgramCampaignScope,
    rows: _LockedCampaignRows,
    artifacts: Sequence[AgentArtifact],
    applications: Sequence[ArtifactApplication],
    receipts: Sequence[ProgramJourneyStageReceiptV2],
) -> None:
    document = _verified_completion_evaluation(
        program=scope.program,
        campaign=scope.campaign,
        team_run=scope.team_run,
    )
    expected_artifacts = [
        {
            "artifact_ref": f"agent-artifact:{artifact.id}",
            "content_hash": artifact.content_hash,
        }
        for artifact in artifacts
    ]
    expected_applications = [
        f"artifact-application:{application.id}" for application in applications
    ]
    expected_stage_receipts = [
        {
            "receipt_ref": receipt.receipt_ref,
            "result_set_hash": receipt.result_set_hash,
        }
        for receipt in receipts
    ]
    delivery_receipts = document.get("delivery_receipts")
    if not isinstance(delivery_receipts, list) or any(
        not isinstance(item, dict) for item in delivery_receipts
    ):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
            "Campaign delivery receipts are malformed",
        )
    delivery_by_attempt_ref = {item.get("delivery_attempt_ref"): item for item in delivery_receipts}
    if len(delivery_by_attempt_ref) != len(delivery_receipts):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
            "Campaign completion has duplicate delivery receipts",
        )
    expected_delivery_receipts = {
        f"delivery-attempt:{attempt.id}": {
            "delivery_attempt_ref": f"delivery-attempt:{attempt.id}",
            "provider_receipt_ref": attempt.provider_receipt_ref,
            "provider_receipt_hash": attempt.provider_receipt_hash,
            "contact_kind": attempt.message_version.message_type,
            "account_key": attempt.journey.normalized_account_key,
        }
        for attempt in rows.attempts
        if attempt.status == DeliveryAttemptStatus.DELIVERED
    }
    evidence_refs = document.get("evidence_refs")
    expected_evidence_refs = {
        _program_ref(scope.program),
        _campaign_ref(scope.campaign),
        _team_run_ref(scope.team_run),
        *(f"agent-artifact:{artifact.id}" for artifact in artifacts),
        *(receipt.receipt_ref for receipt in receipts),
        *(f"delivery-attempt:{attempt.id}" for attempt in rows.attempts),
        *(f"engagement-event:{event.id}" for event in rows.events),
    }
    if (
        document.get("artifact_receipts") != expected_artifacts
        or document.get("application_refs") != expected_applications
        or document.get("stage_receipts") != expected_stage_receipts
        or any(
            delivery_by_attempt_ref.get(reference) != expected
            for reference, expected in expected_delivery_receipts.items()
        )
        or not isinstance(evidence_refs, list)
        or not expected_evidence_refs.issubset(set(evidence_refs))
    ):
        _fail(
            "PROGRAM_MEMORY_CAMPAIGN_RECEIPT_INVALID",
            "Campaign completion evidence no longer matches PostgreSQL facts",
        )


def _validate_runtime_evidence(
    scope: _CompletedProgramCampaignScope,
    rows: _LockedCampaignRows,
) -> _CompletedCampaignEvidence:
    team_run = scope.team_run
    work_items = tuple(team_run.work_items.select_for_update().order_by("priority", "id"))
    artifacts = tuple(
        AgentArtifact.objects.select_related("work_item")
        .filter(team_run=team_run)
        .order_by("work_item__priority", "id")
    )
    if len(work_items) != 4 or len(artifacts) != 4:
        _fail("PROGRAM_MEMORY_ARTIFACT_SET_INCOMPLETE", "four completed artifacts are required")
    artifact_by_role: dict[JourneyAgentRole, AgentArtifact] = {}
    for role, work_item, artifact in zip(JOURNEY_AGENT_ORDER, work_items, artifacts, strict=True):
        try:
            proposal = JourneyAgentProposalV1.model_validate(artifact.structured_payload)
        except ValueError:
            _fail("PROGRAM_MEMORY_ARTIFACT_INVALID", "AgentArtifact payload is invalid")
        expected_prefix = [
            f"runtime-binding:{scope.program.runtime_binding_id}",
            _team_run_ref(team_run),
            _program_ref(scope.program),
            _campaign_ref(scope.campaign),
            f"team-work-item:{work_item.id}",
            _memory_ref(scope.source_memory.id, scope.source_memory.version),
        ]
        if (
            work_item.status != TeamWorkItemStatus.SUCCEEDED
            or work_item.subject_type != "AUTOPILOT_CAMPAIGN"
            or work_item.subject_id != scope.campaign.id
            or work_item.output_artifact_ids != [str(artifact.id)]
            or artifact.work_item_id != work_item.id
            or artifact.status != AgentArtifactStatus.ACCEPTED
            or artifact.producer_role != role.value
            or proposal.role != role
            or proposal.external_side_effect_count != 0
            or proposal.provider_send_count != 0
            or proposal.domain_write_count != 0
            or artifact.content_hash != canonical_payload_hash(proposal)
            or artifact.source_refs[:6] != expected_prefix
        ):
            _fail("PROGRAM_MEMORY_ARTIFACT_INVALID", "AgentArtifact lineage drifted")
        _assert_row_context(artifact, scope=scope)
        artifact_by_role[role] = artifact

    applications = tuple(
        ArtifactApplication.objects.filter(
            artifact__team_run=team_run,
            application_type__startswith="PROGRAM_JOURNEY_STAGE_",
        ).order_by("created_at", "id")
    )
    if len(applications) != 4:
        _fail("PROGRAM_MEMORY_APPLICATION_SET_INCOMPLETE", "four applications are required")
    for stage in _PROGRAM_JOURNEY_STAGE_ORDER:
        expected_type = f"PROGRAM_JOURNEY_STAGE_{stage.value}"
        matching = [item for item in applications if item.application_type == expected_type]
        artifact = artifact_by_role[_PROGRAM_JOURNEY_STAGE_ROLES[stage]]
        if len(matching) != 1:
            _fail("PROGRAM_MEMORY_APPLICATION_SET_INCOMPLETE", "stage application is missing")
        application = matching[0]
        _assert_row_context(application, scope=scope)
        if (
            application.artifact_id != artifact.id
            or application.target_entity_type != "AUTOPILOT_CAMPAIGN"
            or application.target_entity_id != scope.campaign.id
            or application.target_version != scope.campaign.version
            or application.application_service_version
            != PROGRAM_JOURNEY_APPLICATION_SERVICE_VERSION
            or application.policy_version != PROGRAM_JOURNEY_POLICY_VERSION
        ):
            _fail("PROGRAM_MEMORY_APPLICATION_SET_INCOMPLETE", "application lineage drifted")
    (
        current_results,
        result_document,
        result_content_hash,
        campaign_content_hash,
        team_run_content_hash,
    ) = _campaign_result_documents(scope=scope, rows=rows)
    expected_counters = _expected_stage_counters(current_results=current_results)
    ledger = team_run.usage.get(PROGRAM_JOURNEY_LEDGER_KEY)
    entries = ledger.get("entries") if isinstance(ledger, dict) else None
    if (
        not isinstance(ledger, dict)
        or ledger.get("schema_version") != PROGRAM_JOURNEY_LEDGER_SCHEMA_VERSION
        or not isinstance(entries, list)
        or len(entries) != 4
    ):
        _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INCOMPLETE", "four stage receipts are required")

    receipts: list[ProgramJourneyStageReceiptV2] = []
    previous_receipt_ref: str | None = None
    for index, stage in enumerate(_PROGRAM_JOURNEY_STAGE_ORDER):
        entry = entries[index]
        if not isinstance(entry, dict) or entry.get("stage") != stage.value:
            _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "stage receipt order drifted")
        try:
            request = ProgramJourneyStageRequestV2.model_validate(entry.get("request"))
            receipt = ProgramJourneyStageReceiptV2.model_validate(entry.get("receipt"))
        except ValueError:
            _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "stage request or receipt is malformed")
        artifact = artifact_by_role[_PROGRAM_JOURNEY_STAGE_ROLES[stage]]
        stage_document = entry.get("result_document")
        counters = stage_document.get("counters") if isinstance(stage_document, dict) else None
        if (
            entry.get("idempotency_key") != request.idempotency_key
            or entry.get("request_hash") != canonical_payload_hash(request)
            or request.organization_id != str(scope.program.organization_id)
            or request.team_id != str(scope.program.team_id)
            or request.runtime_binding_id != str(scope.program.runtime_binding_id)
            or request.team_run_id != str(team_run.id)
            or request.scenario_id != str(scope.program.scenario_id)
            or request.campaign_ref != _campaign_ref(scope.campaign)
            or request.parent_ref != _program_ref(scope.program)
            or request.parent_fingerprint != team_run.usage.get("parent_fingerprint")
            or request.campaign_fingerprint != scope.campaign.request_fingerprint
            or request.stage != stage
            or request.artifact_ref != f"agent-artifact:{artifact.id}"
            or request.artifact_content_hash != artifact.content_hash
            or request.previous_receipt_ref != previous_receipt_ref
            or not isinstance(stage_document, dict)
            or stage_document.get("schema_version") != PROGRAM_JOURNEY_STAGE_RESULT_SCHEMA_VERSION
            or stage_document.get("parent_ref") != request.parent_ref
            or stage_document.get("parent_fingerprint") != request.parent_fingerprint
            or stage_document.get("campaign_ref") != request.campaign_ref
            or stage_document.get("campaign_fingerprint") != request.campaign_fingerprint
            or stage_document.get("stage") != stage.value
            or counters != expected_counters[stage]
            or receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or receipt.scenario_id != request.scenario_id
            or receipt.campaign_ref != request.campaign_ref
            or receipt.parent_ref != request.parent_ref
            or receipt.parent_fingerprint != request.parent_fingerprint
            or receipt.campaign_fingerprint != request.campaign_fingerprint
            or receipt.stage != stage
            or receipt.result_set_hash != canonical_payload_hash(stage_document)
            or receipt.reason_codes != (f"PROGRAM_{stage.value}_APPLIED",)
            or receipt.external_side_effect_count != 0
            or any(
                getattr(receipt, field) != expected_counters[stage][field]
                for field in _PROGRAM_JOURNEY_COUNTER_FIELDS
            )
        ):
            _fail("PROGRAM_MEMORY_STAGE_RECEIPT_INVALID", "stage receipt drifted")
        _validate_stage_values(stage=stage, values=stage_document.get("values"), rows=rows)
        previous_receipt_ref = receipt.receipt_ref
        receipts.append(receipt)

    expected_result_refs = [
        _program_ref(scope.program),
        _campaign_ref(scope.campaign),
        _memory_ref(scope.source_memory.id, scope.source_memory.version),
        *(item.receipt_ref for item in receipts),
        *(f"agent-artifact:{artifact_by_role[role].id}" for role in JOURNEY_AGENT_ORDER),
    ]
    if team_run.result_refs != expected_result_refs:
        _fail("PROGRAM_MEMORY_TEAM_RUN_RECEIPT_INVALID", "TeamRun result refs drifted")
    if (
        any(
            team_run.usage.get(field) != receipts[-1].model_dump(mode="python")[field]
            for field in (
                "journey_count",
                "followup_count",
                "handoff_count",
                "suppression_count",
            )
        )
        or team_run.usage.get("initial_delivery_count") != receipts[-1].delivery_count
    ):
        _fail("PROGRAM_MEMORY_TEAM_RUN_RECEIPT_INVALID", "TeamRun counters drifted")

    ordered_artifacts = tuple(artifact_by_role[role] for role in JOURNEY_AGENT_ORDER)
    _validate_completion_evaluation_evidence(
        scope=scope,
        rows=rows,
        artifacts=ordered_artifacts,
        applications=applications,
        receipts=receipts,
    )

    delivery_receipt_set_hash = result_document["fact_set_hashes"]["delivery_receipt_set_hash"]
    return _CompletedCampaignEvidence(
        current_results=current_results,
        result_document=result_document,
        result_content_hash=result_content_hash,
        campaign_content_hash=campaign_content_hash,
        team_run_content_hash=team_run_content_hash,
        delivery_receipt_set_hash=delivery_receipt_set_hash,
        provider_receipts=tuple(
            sorted(
                (
                    f"delivery-attempt:{attempt.id}:provider-receipt",
                    attempt.provider_receipt_hash,
                )
                for attempt in rows.attempts
            )
        ),
        artifacts=ordered_artifacts,
        stage_receipts=tuple(receipts),
        source_artifact=artifact_by_role[JourneyAgentRole.ENGAGEMENT_AGENT],
    )


def _learning_source_refs(
    *,
    scope: _CompletedProgramCampaignScope,
    evidence: _CompletedCampaignEvidence,
) -> list[dict[str, Any]]:
    source_hash = verified_program_memory_hash(scope.source_memory)
    refs: list[dict[str, Any]] = [
        {
            "type": "PREVIOUS_PROGRAM_MEMORY",
            "ref": _memory_ref(scope.source_memory.id, scope.source_memory.version),
            "content_hash": source_hash,
        },
        {
            "type": "GROWTH_PROGRAM",
            "ref": _program_ref(scope.program),
            "content_hash": scope.program.validated_playbook["content_hash"],
        },
        {
            "type": "COMPLETED_PROGRAM_CAMPAIGN",
            "ref": _campaign_ref(scope.campaign),
            "content_hash": evidence.campaign_content_hash,
        },
        {
            "type": "COMPLETED_TEAM_RUN",
            "ref": _team_run_ref(scope.team_run),
            "content_hash": evidence.team_run_content_hash,
        },
    ]
    refs.extend(
        {
            "type": "AGENT_ARTIFACT",
            "ref": f"agent-artifact:{artifact.id}",
            "content_hash": _sha256_ref(artifact.content_hash),
            "producer_role": artifact.producer_role,
        }
        for artifact in evidence.artifacts
    )
    refs.extend(
        {
            "type": "PROGRAM_JOURNEY_STAGE_RECEIPT",
            "ref": receipt.receipt_ref,
            "content_hash": _sha256_ref(receipt.result_set_hash),
            "stage": receipt.stage.value,
        }
        for receipt in evidence.stage_receipts
    )
    refs.extend(
        {
            "type": "PROVIDER_DELIVERY_RECEIPT",
            "ref": receipt_ref,
            "content_hash": _sha256_ref(receipt_hash),
        }
        for receipt_ref, receipt_hash in evidence.provider_receipts
    )
    refs.extend(
        [
            {
                "type": "PROVIDER_DELIVERY_RECEIPT_SET",
                "ref": f"program-campaign:{scope.campaign.id}:delivery-receipts:v1",
                "content_hash": evidence.delivery_receipt_set_hash,
            },
            {
                "type": "PROGRAM_CAMPAIGN_STRUCTURED_RESULT",
                "ref": f"program-campaign:{scope.campaign.id}:structured-result:v1",
                "content_hash": evidence.result_content_hash,
            },
        ]
    )
    return refs


def _learning_payload(
    *,
    scope: _CompletedProgramCampaignScope,
    evidence: _CompletedCampaignEvidence,
) -> dict[str, Any]:
    base = _memory_payload(program=scope.program, decision=scope.decision)
    previous_results = _validated_cumulative_results(scope.source_memory)
    cumulative_results = _merge_cumulative_results(
        previous=previous_results,
        current=evidence.current_results,
    )
    return {
        **base,
        "schema_version": PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION,
        "learning_lineage": {
            "previous_memory_ref": _memory_ref(
                scope.source_memory.id,
                scope.source_memory.version,
            ),
            "previous_memory_content_hash": verified_program_memory_hash(scope.source_memory),
            "latest_campaign_ref": _campaign_ref(scope.campaign),
            "latest_campaign_content_hash": evidence.campaign_content_hash,
            "latest_team_run_ref": _team_run_ref(scope.team_run),
            "latest_team_run_content_hash": evidence.team_run_content_hash,
            "latest_result_content_hash": evidence.result_content_hash,
        },
        "latest_campaign_results": evidence.result_document,
        "cumulative_results": cumulative_results,
        "cumulative_results_content_hash": canonical_sha256(
            {
                "schema_version": "program-campaign-cumulative-results.v1",
                "program_ref": _program_ref(scope.program),
                "through_campaign_ref": _campaign_ref(scope.campaign),
                "results": cumulative_results,
            }
        ),
        "learning_evidence_boundary": {
            "structured_results_only": True,
            "contains_customer_contact_data": False,
            "execution_mode": scope.program.execution_mode,
            "simulation": scope.program.simulation,
            "real_market_evidence": False if scope.program.simulation else None,
        },
    }


def _learning_expiry(*, program: GrowthProgram, valid_from: datetime) -> datetime:
    expires_at = valid_from + PROGRAM_PLAYBOOK_MEMORY_TTL
    if program.mandate.expires_at is not None:
        expires_at = min(expires_at, program.mandate.expires_at)
    if expires_at <= valid_from:
        _fail("PROGRAM_MEMORY_EXPIRY_INVALID", "learned memory would already be expired")
    return expires_at


@transaction.atomic
def record_completed_program_campaign_memory(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    campaign_id: UUID,
    team_run_id: UUID,
    request_id: str = "",
) -> ProgramMemoryProjection:
    """Supersede Program context from one fully receipted, completed Campaign.

    The projection is deliberately downstream of Campaign/TeamRun completion.  It
    neither completes those aggregates nor grants delivery authority; later runs
    must still pass every live mandate, policy, budget, frequency, suppression,
    claim, provider, and stop-latch check.
    """

    scope = _load_completed_campaign_scope(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
        campaign_id=campaign_id,
        team_run_id=team_run_id,
    )
    _assert_program_memory_context(
        memory=scope.source_memory,
        program=scope.program,
        decision=scope.decision,
    )
    if (
        scope.source_memory.expires_at is None
        or scope.source_memory.valid_from > scope.campaign.started_at
        or scope.source_memory.expires_at <= scope.campaign.started_at
    ):
        _fail("PROGRAM_MEMORY_PIN_NOT_EFFECTIVE", "Campaign used an ineffective memory")

    rows = _lock_campaign_rows(scope)
    evidence = _validate_runtime_evidence(scope, rows)
    source_refs = _learning_source_refs(scope=scope, evidence=evidence)
    payload = _learning_payload(scope=scope, evidence=evidence)
    valid_from = scope.campaign.completed_at
    expires_at = _learning_expiry(program=scope.program, valid_from=valid_from)
    target_version = scope.source_memory.version + 1
    memory_id = uuid5(
        NAMESPACE_URL,
        (
            f"showra-growth-program-campaign-learning:{scope.program.id}:"
            f"{scope.campaign.id}:{PROGRAM_CAMPAIGN_LEARNING_SCHEMA_VERSION}"
        ),
    )
    record_document = _record_document(
        memory_id=memory_id,
        program=scope.program,
        payload=payload,
        source_refs=source_refs,
        valid_from=valid_from,
        expires_at=expires_at,
        version=target_version,
    )
    structured_value = {**payload, "content_hash": canonical_sha256(record_document)}

    stream = list(
        MemoryRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            team_id=scope.program.team_id,
            execution_mode=scope.program.execution_mode,
            scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
            scope_id=scope.program.id,
            memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        )
        .order_by("version", "id")
    )
    existing = next((item for item in stream if item.id == memory_id), None)
    if existing is not None:
        if (
            existing.organization_id != scope.program.organization_id
            or existing.team_id != scope.program.team_id
            or existing.execution_mode != scope.program.execution_mode
            or existing.simulation != scope.program.simulation
            or existing.scenario_id != scope.program.scenario_id
            or existing.correlation_id != scope.program.correlation_id
            or existing.scope_type != PROGRAM_MEMORY_SCOPE_TYPE
            or existing.scope_id != scope.program.id
            or existing.memory_type != PROGRAM_PLAYBOOK_MEMORY_TYPE
            or existing.version != target_version
            or existing.supersedes_id != scope.source_memory.id
            or existing.source_artifact_id != evidence.source_artifact.id
            or existing.structured_value != structured_value
            or existing.source_refs != source_refs
            or existing.valid_from != valid_from
            or existing.expires_at != expires_at
            or existing.status != MemoryRecordStatus.ACTIVE
            or scope.source_memory.status != MemoryRecordStatus.SUPERSEDED
            or [item.id for item in stream if item.status == MemoryRecordStatus.ACTIVE]
            != [existing.id]
        ):
            _fail("PROGRAM_MEMORY_IDEMPOTENCY_CONFLICT", "learned Program memory drifted")
        return _projection(existing, created=False)

    if (
        not stream
        or stream[-1].id != scope.source_memory.id
        or scope.source_memory.status != MemoryRecordStatus.ACTIVE
        or [item.id for item in stream if item.status == MemoryRecordStatus.ACTIVE]
        != [scope.source_memory.id]
        or scope.source_memory.version != len(stream)
    ):
        _fail("PROGRAM_MEMORY_STREAM_STALE", "Campaign did not pin the current memory head")

    memory = MemoryRecord(
        id=memory_id,
        organization_id=scope.program.organization_id,
        team_id=scope.program.team_id,
        execution_mode=scope.program.execution_mode,
        correlation_id=scope.program.correlation_id,
        simulation=scope.program.simulation,
        scenario_id=scope.program.scenario_id,
        scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
        scope_id=scope.program.id,
        memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        structured_value=structured_value,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_refs=source_refs,
        source_artifact=evidence.source_artifact,
        business_outcome_ref="",
        status=MemoryRecordStatus.ACTIVE,
        confidence="1.0000",
        valid_from=valid_from,
        expires_at=expires_at,
        supersedes=scope.source_memory,
        created_by_role=AgentRole.EXPERIMENT_MANAGER,
        version=target_version,
    )
    memory.full_clean()
    memory.save(force_insert=True)
    scope.source_memory.status = MemoryRecordStatus.SUPERSEDED
    scope.source_memory.save(update_fields=["status", "updated_at"])
    AuditEvent.objects.create(
        organization_id=scope.program.organization_id,
        execution_mode=scope.program.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="program-learning-memory-service-v1",
        action="growth_program.memory.learned",
        entity_type="MemoryRecord",
        entity_id=memory.id,
        before={
            "memory_ref": _memory_ref(
                scope.source_memory.id,
                scope.source_memory.version,
            ),
            "status": MemoryRecordStatus.ACTIVE,
            "content_hash": verified_program_memory_hash(scope.source_memory),
        },
        after={
            "memory_ref": _memory_ref(memory.id, memory.version),
            "growth_program_id": str(scope.program.id),
            "campaign_id": str(scope.campaign.id),
            "team_run_id": str(scope.team_run.id),
            "status": memory.status,
            "content_hash": structured_value["content_hash"],
            "expires_at": expires_at.isoformat(),
            "authority": "CONTEXT_ONLY",
            "real_market_evidence": False,
        },
        request_id=request_id,
    )
    return _projection(memory, created=True)


def _source_refs(
    *,
    program: GrowthProgram,
    decision: GraduationDecision,
) -> list[dict[str, Any]]:
    playbook = program.validated_playbook
    return [
        {
            "type": "GRADUATION_DECISION",
            "ref": f"graduation-decision:{decision.id}",
            "content_hash": decision.policy_output_hash,
        },
        {
            "type": "MARKET_EXPERIMENT",
            "ref": (
                f"market-experiment:{program.source_experiment_id}:"
                f"v{program.source_experiment.version}"
            ),
            "content_hash": decision.policy_input_hash,
        },
        {
            "type": "VALIDATED_PLAYBOOK",
            "ref": f"growth-program:{program.id}:validated-playbook:v{program.version}",
            "content_hash": playbook["content_hash"],
        },
        {
            "type": "PRODUCT_SNAPSHOT",
            "ref": f"product-snapshot:{program.product_snapshot_id}",
            "content_hash": program.product_snapshot.content_hash,
        },
        {
            "type": "REVALIDATION_RULES",
            "ref": f"growth-program:{program.id}:revalidation-rules:v{program.version}",
            "content_hash": program.revalidation_rules["content_hash"],
        },
    ]


def _record_document(
    *,
    memory_id: UUID,
    program: GrowthProgram,
    payload: Mapping[str, Any],
    source_refs: list[dict[str, Any]],
    valid_from: datetime,
    expires_at: datetime,
    version: int,
) -> dict[str, Any]:
    return {
        "schema_version": "governed-memory-record.v1",
        "memory_id": str(memory_id),
        "organization_id": str(program.organization_id),
        "team_id": str(program.team_id),
        "execution_mode": program.execution_mode,
        "simulation": program.simulation,
        "scenario_id": str(program.scenario_id) if program.scenario_id else None,
        "correlation_id": str(program.correlation_id),
        "scope_type": PROGRAM_MEMORY_SCOPE_TYPE,
        "scope_id": str(program.id),
        "memory_type": PROGRAM_PLAYBOOK_MEMORY_TYPE,
        "version": version,
        "epistemic_classification": EpistemicClassification.SUPPORTED_INFERENCE,
        "created_by_role": AgentRole.EXPERIMENT_MANAGER,
        "valid_from": valid_from.isoformat(),
        "expires_at": expires_at.isoformat(),
        "source_refs": source_refs,
        "payload": dict(payload),
    }


def verified_program_memory_hash(memory: MemoryRecord) -> str:
    value = memory.structured_value
    if not isinstance(value, dict):
        _fail("PROGRAM_MEMORY_PAYLOAD_INVALID", "memory payload is not an object")
    claimed = value.get("content_hash")
    if not isinstance(claimed, str) or not claimed.startswith("sha256:"):
        _fail("PROGRAM_MEMORY_HASH_INVALID", "memory has no canonical content hash")
    payload = dict(value)
    payload.pop("content_hash", None)
    document = {
        "schema_version": "governed-memory-record.v1",
        "memory_id": str(memory.id),
        "organization_id": str(memory.organization_id),
        "team_id": str(memory.team_id),
        "execution_mode": memory.execution_mode,
        "simulation": memory.simulation,
        "scenario_id": str(memory.scenario_id) if memory.scenario_id else None,
        "correlation_id": str(memory.correlation_id),
        "scope_type": memory.scope_type,
        "scope_id": str(memory.scope_id),
        "memory_type": memory.memory_type,
        "version": memory.version,
        "epistemic_classification": memory.epistemic_classification,
        "created_by_role": memory.created_by_role,
        "valid_from": memory.valid_from.isoformat(),
        "expires_at": memory.expires_at.isoformat() if memory.expires_at else None,
        "source_refs": memory.source_refs,
        "payload": payload,
    }
    if canonical_sha256(document) != claimed:
        _fail("PROGRAM_MEMORY_HASH_INVALID", "memory content hash does not verify")
    return claimed


def _projection(memory: MemoryRecord, *, created: bool) -> ProgramMemoryProjection:
    if memory.expires_at is None:
        _fail("PROGRAM_MEMORY_EXPIRY_INVALID", "Program memory must have an expiry")
    return ProgramMemoryProjection(
        memory_id=memory.id,
        memory_ref=_memory_ref(memory.id, memory.version),
        content_hash=verified_program_memory_hash(memory),
        version=memory.version,
        valid_from=memory.valid_from,
        expires_at=memory.expires_at,
        created=created,
    )


@transaction.atomic
def ensure_graduated_program_memory(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    request_id: str = "",
) -> ProgramMemoryProjection:
    try:
        program = (
            GrowthProgram.objects.select_for_update(of=("self",))
            .select_related("mandate", "hypothesis", "product_snapshot", "source_experiment")
            .get(id=growth_program_id, organization_id=organization_id)
        )
    except GrowthProgram.DoesNotExist:
        _fail("PROGRAM_MEMORY_PROGRAM_NOT_FOUND", "GrowthProgram was not found")
    if program.status not in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }:
        _fail("PROGRAM_MEMORY_PROGRAM_NOT_RUNNABLE", "GrowthProgram is not a runnable Program")
    decision = _source_decision(program)
    memory_id = uuid5(
        NAMESPACE_URL,
        f"showra-growth-program-memory:{program.id}:{decision.id}:{PROGRAM_PLAYBOOK_MEMORY_SCHEMA_VERSION}",
    )
    payload = _memory_payload(program=program, decision=decision)
    source_refs = _source_refs(program=program, decision=decision)
    valid_from = program.started_at
    expires_at = _expiry(program)
    record_document = _record_document(
        memory_id=memory_id,
        program=program,
        payload=payload,
        source_refs=source_refs,
        valid_from=valid_from,
        expires_at=expires_at,
        version=1,
    )
    structured_value = {**payload, "content_hash": canonical_sha256(record_document)}

    existing = MemoryRecord.objects.select_for_update().filter(id=memory_id).first()
    if existing is not None:
        if (
            existing.organization_id != program.organization_id
            or existing.team_id != program.team_id
            or existing.execution_mode != program.execution_mode
            or existing.simulation != program.simulation
            or existing.scenario_id != program.scenario_id
            or existing.correlation_id != program.correlation_id
            or existing.scope_type != PROGRAM_MEMORY_SCOPE_TYPE
            or existing.scope_id != program.id
            or existing.memory_type != PROGRAM_PLAYBOOK_MEMORY_TYPE
            or existing.version != 1
            or existing.structured_value != structured_value
            or existing.source_refs != source_refs
            or existing.valid_from != valid_from
            or existing.expires_at != expires_at
        ):
            _fail("PROGRAM_MEMORY_IDEMPOTENCY_CONFLICT", "existing Program memory drifted")
        return _projection(existing, created=False)

    stream = list(
        MemoryRecord.objects.select_for_update().filter(
            team_id=program.team_id,
            execution_mode=program.execution_mode,
            scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
            scope_id=program.id,
            memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        )
    )
    if stream:
        _fail("PROGRAM_MEMORY_STREAM_CORRUPT", "Program memory stream has no canonical seed")
    memory = MemoryRecord(
        id=memory_id,
        organization_id=program.organization_id,
        team_id=program.team_id,
        execution_mode=program.execution_mode,
        correlation_id=program.correlation_id,
        simulation=program.simulation,
        scenario_id=program.scenario_id,
        scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
        scope_id=program.id,
        memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        structured_value=structured_value,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_refs=source_refs,
        business_outcome_ref="",
        status=MemoryRecordStatus.ACTIVE,
        confidence="1.0000",
        valid_from=valid_from,
        expires_at=expires_at,
        created_by_role=AgentRole.EXPERIMENT_MANAGER,
        version=1,
    )
    memory.full_clean()
    memory.save(force_insert=True)
    AuditEvent.objects.create(
        organization_id=program.organization_id,
        execution_mode=program.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="program-memory-service-v1",
        action="growth_program.memory.seeded",
        entity_type="MemoryRecord",
        entity_id=memory.id,
        before=None,
        after={
            "memory_ref": _memory_ref(memory.id, memory.version),
            "growth_program_id": str(program.id),
            "status": memory.status,
            "content_hash": structured_value["content_hash"],
            "expires_at": expires_at.isoformat(),
            "authority": "CONTEXT_ONLY",
        },
        request_id=request_id,
    )
    return _projection(memory, created=True)


@transaction.atomic
def resolve_active_program_memory(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    as_of: datetime,
) -> ProgramMemoryProjection:
    try:
        program = GrowthProgram.objects.select_for_update(of=("self",)).get(
            id=growth_program_id,
            organization_id=organization_id,
        )
    except GrowthProgram.DoesNotExist:
        _fail("PROGRAM_MEMORY_PROGRAM_NOT_FOUND", "GrowthProgram was not found")
    records = list(
        MemoryRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            team_id=program.team_id,
            execution_mode=program.execution_mode,
            scope_type=PROGRAM_MEMORY_SCOPE_TYPE,
            scope_id=program.id,
            memory_type=PROGRAM_PLAYBOOK_MEMORY_TYPE,
        )
        .order_by("version", "id")
    )
    active_records = [record for record in records if record.status == MemoryRecordStatus.ACTIVE]
    if len(active_records) != 1:
        _fail("PROGRAM_MEMORY_ACTIVE_SET_INVALID", "Program requires exactly one ACTIVE memory")
    for index, record in enumerate(records):
        if record.version != index + 1:
            _fail("PROGRAM_MEMORY_STREAM_CORRUPT", "Program memory versions are not contiguous")
        if index == 0:
            if record.supersedes_id is not None:
                _fail("PROGRAM_MEMORY_STREAM_CORRUPT", "Program seed cannot supersede another row")
        elif record.supersedes_id != records[index - 1].id:
            _fail("PROGRAM_MEMORY_STREAM_CORRUPT", "Program memory supersession chain is broken")
        verified_program_memory_hash(record)

    eligible: list[MemoryRecord] = []
    for index, record in enumerate(records):
        if record.status not in {
            MemoryRecordStatus.ACTIVE,
            MemoryRecordStatus.SUPERSEDED,
        }:
            continue
        effective_until = record.expires_at
        if index + 1 < len(records):
            successor_start = records[index + 1].valid_from
            effective_until = (
                successor_start
                if effective_until is None
                else min(effective_until, successor_start)
            )
        if effective_until is not None and record.valid_from <= as_of < effective_until:
            eligible.append(record)
    if len(eligible) != 1:
        _fail(
            "PROGRAM_MEMORY_NOT_EFFECTIVE",
            "exactly one governed memory must be effective at the requested instant",
        )
    memory = eligible[0]
    if (
        memory.simulation != program.simulation
        or memory.scenario_id != program.scenario_id
        or memory.correlation_id != program.correlation_id
    ):
        _fail("PROGRAM_MEMORY_EXECUTION_SCOPE_MISMATCH", "memory crossed execution context")
    return _projection(memory, created=False)
