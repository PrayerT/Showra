"""PostgreSQL port and input builder for Program Supervisor v2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
)
from portfolio.contracts import canonical_sha256
from team_runtime.models import (
    CommandActorType,
    ExecutionProfile,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .journey_django_port_v2 import build_program_journey_run_input
from .program_supervisor_activities import (
    ProgramSupervisorRuntimePortV2,
    program_supervisor_completion_fingerprint,
)
from .program_supervisor_contracts import (
    ProgramSupervisorCheckpointV2,
    ProgramSupervisorCompletionReceiptV2,
    ProgramSupervisorCompletionRequestV2,
    ProgramSupervisorControlCommandV2,
    ProgramSupervisorCyclePlanV2,
    ProgramSupervisorCycleRequestV2,
    ProgramSupervisorDisposition,
    ProgramSupervisorInputV2,
    ProgramSupervisorResultV2,
    ProgramSupervisorTriggerKind,
    ProgramSupervisorWakeCommandV2,
    ProgramSupervisorWakeKind,
)
from .program_supervisor_dispatcher import program_supervisor_workflow_id_v2

PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2 = "program_supervisor_start_receipt_v2"
PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2 = "program_supervisor_completion_receipts_v2"
PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2 = "program_supervisor_stop_receipt_v2"


class ProgramSupervisorPersistenceConflict(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class PreparedProgramSupervisorV2:
    organization_id: UUID
    team_id: UUID
    runtime_binding_id: UUID
    growth_program_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    run_input: ProgramSupervisorInputV2


@dataclass(frozen=True, slots=True)
class PreparedProgramSupervisorCatalogWakeV2:
    organization_id: UUID
    runtime_binding_id: UUID
    growth_program_id: UUID
    team_event_id: UUID
    runtime_command_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    wake_command: ProgramSupervisorWakeCommandV2
    created: bool


@dataclass(frozen=True, slots=True)
class PreparedProgramSupervisorStopV2:
    organization_id: UUID
    runtime_binding_id: UUID
    growth_program_id: UUID
    runtime_command_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    control_command: ProgramSupervisorControlCommandV2
    created: bool


@dataclass(frozen=True, slots=True)
class ProgramSupervisorStartPersistenceV2:
    workflow_id: str
    first_execution_run_id: str
    content_hash: str
    created: bool


@dataclass(frozen=True, slots=True)
class ProgramSupervisorCompletionPersistenceV2:
    workflow_id: str
    team_run_id: UUID
    campaign_ref: str
    child_workflow_id: str
    child_workflow_run_id: str
    completion_fingerprint: str
    content_hash: str
    created: bool


def _fail(reason_code: str, message: str) -> None:
    raise ProgramSupervisorPersistenceConflict(reason_code, message)


def _raw_hash(value: str, *, field: str) -> str:
    normalized = value.removeprefix("sha256:")
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        _fail("PROGRAM_SUPERVISOR_HASH_INVALID", f"{field} is not a SHA-256 hash")
    return normalized


def _program_ref(program: GrowthProgram) -> str:
    return f"growth-program:{program.id}:v{program.version}"


def _mandate_ref(program: GrowthProgram) -> str:
    return f"growth-mandate:{program.mandate_id}:v{program.mandate_version}"


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _program_campaigns(program: GrowthProgram) -> tuple[AutopilotCampaign, ...]:
    return tuple(
        AutopilotCampaign.objects.filter(
            organization_id=program.organization_id,
            growth_program_id=program.id,
        ).order_by("batch_ordinal", "id")
    )


def _program_fingerprint(
    program: GrowthProgram,
    campaigns: tuple[AutopilotCampaign, ...],
) -> str:
    values = {campaign.statistics.get("parent_fingerprint") for campaign in campaigns}
    if len(values) != 1:
        _fail(
            "PROGRAM_SUPERVISOR_PARENT_FINGERPRINT_INVALID",
            "Program Campaigns do not share one immutable parent fingerprint",
        )
    value = values.pop()
    if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
        _fail(
            "PROGRAM_SUPERVISOR_PARENT_FINGERPRINT_INVALID",
            "Program parent fingerprint is malformed",
        )
    return value


def _seal_statistics_receipt(document: dict[str, Any]) -> dict[str, Any]:
    sealed = dict(document)
    sealed["content_hash"] = canonical_sha256(sealed)
    return sealed


def _verified_statistics_receipt(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail("PROGRAM_SUPERVISOR_RECEIPT_INVALID", f"{field} is not an object")
    document = dict(value)
    declared_hash = document.pop("content_hash", None)
    if not isinstance(declared_hash, str) or declared_hash != canonical_sha256(document):
        _fail("PROGRAM_SUPERVISOR_RECEIPT_INVALID", f"{field} content hash drifted")
    return dict(value)


def _without_receipt_metadata(value: dict[str, Any]) -> dict[str, Any]:
    return {
        key: item
        for key, item in value.items()
        if key not in {"content_hash", "recorded_at", "started_at", "stopped_at"}
    }


def _load_program(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
) -> GrowthProgram:
    try:
        return GrowthProgram.objects.select_related(
            "organization",
            "team",
            "mandate",
            "runtime_binding",
            "scenario",
        ).get(id=growth_program_id, organization_id=organization_id)
    except GrowthProgram.DoesNotExist:
        _fail("PROGRAM_SUPERVISOR_SCOPE_NOT_FOUND", "GrowthProgram was not found")


def _assert_static_scope(program: GrowthProgram) -> tuple[AutopilotCampaign, ...]:
    binding = program.runtime_binding
    scenario = program.scenario
    campaigns = _program_campaigns(program)
    if not campaigns:
        _fail(
            "PROGRAM_SUPERVISOR_CAMPAIGN_NOT_FOUND",
            "Slice 4 Program Supervisor requires the admitted Program Campaign",
        )
    if (
        program.execution_mode != ExecutionMode.DRY_RUN
        or not program.simulation
        or scenario is None
        or program.scenario_id != binding.scenario_id
        or binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or program.organization_id != binding.organization_id
        or program.team_id != binding.team_id
        or program.mandate_id != binding.mandate_id
        or program.mandate_version != binding.mandate_version
        or program.activation_epoch != binding.activation_epoch
        or program.binding_generation != binding.generation
        or program.correlation_id != binding.correlation_id
        or program.team.status != TeamStatus.ACTIVE
        or program.team.active_runtime_binding_id != binding.id
        or program.mandate.status != MandateStatus.ACTIVE
    ):
        _fail(
            "PROGRAM_SUPERVISOR_RUNTIME_FENCE_MISMATCH",
            "Program is outside the frozen DRY_RUN/OFFLINE_REPLAY runtime",
        )
    if any(
        campaign.organization_id != program.organization_id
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
        or campaign.experiment_id is not None
        for campaign in campaigns
    ):
        _fail(
            "PROGRAM_SUPERVISOR_CAMPAIGN_SCOPE_MISMATCH",
            "Program Campaign crossed its immutable lineage",
        )
    _program_fingerprint(program, campaigns)
    return campaigns


def _lock_program_receipt_scope(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
) -> tuple[GrowthProgram, tuple[AutopilotCampaign, ...]]:
    try:
        seed = GrowthProgram.objects.only("id", "runtime_binding_id").get(
            id=growth_program_id,
            organization_id=organization_id,
        )
        TeamRuntimeBinding.objects.select_for_update().get(
            id=seed.runtime_binding_id,
            organization_id=organization_id,
        )
        program = (
            GrowthProgram.objects.select_for_update(of=("self",))
            .select_related(
                "organization",
                "team",
                "mandate",
                "runtime_binding",
                "scenario",
            )
            .get(id=growth_program_id, organization_id=organization_id)
        )
    except (GrowthProgram.DoesNotExist, TeamRuntimeBinding.DoesNotExist):
        _fail("PROGRAM_SUPERVISOR_SCOPE_NOT_FOUND", "GrowthProgram scope was not found")
    return program, _assert_static_scope(program)


@transaction.atomic
def record_program_supervisor_started_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    workflow_id: str,
    first_execution_run_id: str,
) -> ProgramSupervisorStartPersistenceV2:
    """Persist the proof that the independent v2 Temporal chain exists."""

    if not first_execution_run_id.strip():
        _fail(
            "PROGRAM_SUPERVISOR_RUN_ID_MISSING",
            "Temporal did not return the first execution Run ID",
        )
    program, campaigns = _lock_program_receipt_scope(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    expected_workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    if workflow_id != expected_workflow_id or workflow_id == program.runtime_binding.workflow_id:
        _fail(
            "PROGRAM_SUPERVISOR_V1_HISTORY_COLLISION",
            "start receipt does not identify the independent v2 chain",
        )
    immutable = {
        "schema_version": "showra.growth.program-supervisor-start-receipt.v2",
        "organization_id": str(program.organization_id),
        "team_id": str(program.team_id),
        "runtime_binding_id": str(program.runtime_binding_id),
        "growth_program_id": str(program.id),
        "program_ref": _program_ref(program),
        "program_fingerprint": _program_fingerprint(program, campaigns),
        "workflow_id": workflow_id,
        "first_execution_run_id": first_execution_run_id,
        "temporal_namespace": program.runtime_binding.temporal_namespace,
        "task_queue": program.runtime_binding.task_queue,
        "activation_epoch": program.activation_epoch,
        "binding_generation": program.binding_generation,
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
        "external_side_effect_count": 0,
    }
    statistics = dict(program.statistics)
    existing_value = statistics.get(PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2)
    if existing_value is not None:
        existing = _verified_statistics_receipt(
            existing_value,
            field=PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2,
        )
        if _without_receipt_metadata(existing) != immutable:
            _fail(
                "PROGRAM_SUPERVISOR_START_RECEIPT_CONFLICT",
                "persisted Temporal start receipt crossed its immutable lineage",
            )
        return ProgramSupervisorStartPersistenceV2(
            workflow_id=workflow_id,
            first_execution_run_id=first_execution_run_id,
            content_hash=existing["content_hash"],
            created=False,
        )

    receipt = _seal_statistics_receipt(
        {
            **immutable,
            "started_at": timezone.now().isoformat(),
        }
    )
    statistics[PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2] = receipt
    program.statistics = statistics
    program.save(update_fields=["statistics", "updated_at"])
    return ProgramSupervisorStartPersistenceV2(
        workflow_id=workflow_id,
        first_execution_run_id=first_execution_run_id,
        content_hash=receipt["content_hash"],
        created=True,
    )


def load_program_supervisor_start_receipt_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
) -> ProgramSupervisorStartPersistenceV2 | None:
    program = _load_program(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    value = program.statistics.get(PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2)
    if value is None:
        return None
    receipt = _verified_statistics_receipt(
        value,
        field=PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2,
    )
    expected_workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    if (
        receipt.get("workflow_id") != expected_workflow_id
        or receipt.get("runtime_binding_id") != str(program.runtime_binding_id)
        or receipt.get("program_ref") != _program_ref(program)
        or not isinstance(receipt.get("first_execution_run_id"), str)
        or not receipt["first_execution_run_id"]
        or receipt.get("external_side_effect_count") != 0
    ):
        _fail(
            "PROGRAM_SUPERVISOR_START_RECEIPT_CONFLICT",
            "persisted Temporal start receipt no longer matches the Program",
        )
    return ProgramSupervisorStartPersistenceV2(
        workflow_id=expected_workflow_id,
        first_execution_run_id=receipt["first_execution_run_id"],
        content_hash=receipt["content_hash"],
        created=False,
    )


def build_program_supervisor_input_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    initial_timer_delay_seconds: int = 1,
    continue_as_new_every: int = 20,
) -> PreparedProgramSupervisorV2:
    """Build a stable v2 execution lineage separate from the binding's v1 ID."""

    program = _load_program(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    campaigns = _assert_static_scope(program)
    first_campaign = campaigns[0]
    fingerprint = _program_fingerprint(program, campaigns)
    statistics = first_campaign.statistics
    memory_ref = statistics.get("program_memory_ref")
    memory_hash = statistics.get("program_memory_content_hash")
    memory_version = statistics.get("program_memory_version")
    if (
        not isinstance(memory_ref, str)
        or not isinstance(memory_hash, str)
        or not isinstance(memory_version, int)
    ):
        _fail(
            "PROGRAM_SUPERVISOR_MEMORY_FENCE_MISSING",
            "Program Campaign has no governed memory pin",
        )
    binding = program.runtime_binding
    workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    if workflow_id == binding.workflow_id:
        _fail(
            "PROGRAM_SUPERVISOR_V1_HISTORY_COLLISION",
            "Program Supervisor v2 must not reuse the binding's v1 workflow ID",
        )
    checkpoint = ProgramSupervisorCheckpointV2(
        last_applied_revision=binding.last_domain_revision,
        last_program_memory_ref=memory_ref,
        last_program_memory_content_hash=memory_hash,
        last_program_memory_version=memory_version,
    )
    run_input = ProgramSupervisorInputV2(
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        runtime_binding_id=str(binding.id),
        supervisor_workflow_id=workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=binding.last_domain_revision,
        scenario_id=str(program.scenario_id),
        scenario_version=program.scenario.version,
        scenario_content_hash=_raw_hash(
            program.scenario.content_hash,
            field="scenario.content_hash",
        ),
        mandate_ref=_mandate_ref(program),
        mandate_version=program.mandate_version,
        program_ref=_program_ref(program),
        program_fingerprint=fingerprint,
        initial_timer_delay_seconds=initial_timer_delay_seconds,
        continue_as_new_every=continue_as_new_every,
        checkpoint=checkpoint,
    )
    return PreparedProgramSupervisorV2(
        organization_id=program.organization_id,
        team_id=program.team_id,
        runtime_binding_id=binding.id,
        growth_program_id=program.id,
        temporal_namespace=binding.temporal_namespace,
        task_queue=binding.task_queue,
        workflow_id=workflow_id,
        run_input=run_input,
    )


@transaction.atomic
def record_program_supervisor_completion_receipt_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    receipt: ProgramSupervisorCompletionReceiptV2,
) -> ProgramSupervisorCompletionPersistenceV2:
    """Persist one idempotent PG-backed child completion proof."""

    program, campaigns = _lock_program_receipt_scope(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    try:
        campaign_id = UUID(receipt.campaign_ref.split(":", 2)[1])
        team_run_id = UUID(receipt.team_run_id)
    except (IndexError, ValueError):
        _fail("PROGRAM_SUPERVISOR_REF_INVALID", "completion receipt refs are invalid")
    try:
        campaign = AutopilotCampaign.objects.select_for_update().get(
            id=campaign_id,
            organization_id=organization_id,
            growth_program_id=program.id,
        )
        team_run = TeamRun.objects.select_for_update().get(
            id=team_run_id,
            organization_id=organization_id,
            runtime_binding_id=program.runtime_binding_id,
        )
    except (AutopilotCampaign.DoesNotExist, TeamRun.DoesNotExist):
        _fail(
            "PROGRAM_SUPERVISOR_COMPLETION_SCOPE_MISMATCH",
            "completion receipt has no matching Campaign or TeamRun",
        )
    expected_workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    if (
        receipt.organization_id != str(program.organization_id)
        or receipt.team_id != str(program.team_id)
        or receipt.runtime_binding_id != str(program.runtime_binding_id)
        or receipt.supervisor_workflow_id != expected_workflow_id
        or receipt.program_ref != _program_ref(program)
        or receipt.program_fingerprint != _program_fingerprint(program, campaigns)
        or receipt.campaign_ref != _campaign_ref(campaign)
        or receipt.completion_fingerprint != program_supervisor_completion_fingerprint(receipt)
        or campaign.status != AutopilotCampaignStatus.COMPLETED
        or team_run.status != TeamRunStatus.COMPLETED
        or team_run.input_cursor != receipt.campaign_ref
        or not team_run.child_workflow_id
        or not team_run.child_workflow_run_id
        or receipt.external_side_effect_count != 0
    ):
        _fail(
            "PROGRAM_SUPERVISOR_COMPLETION_SCOPE_MISMATCH",
            "completion persistence crossed the Program child lineage",
        )
    immutable_entry = {
        "schema_version": "showra.growth.program-supervisor-completion-entry.v2",
        "team_run_id": str(team_run.id),
        "team_run_ref": f"team-run:{team_run.id}",
        "campaign_ref": receipt.campaign_ref,
        "child_workflow_id": team_run.child_workflow_id,
        "child_workflow_run_id": team_run.child_workflow_run_id,
        "completion_fingerprint": receipt.completion_fingerprint,
        "evaluation_fingerprint": receipt.evaluation_fingerprint,
        "program_status": receipt.program_status,
        "activation_decision": receipt.activation_decision,
        "program_memory_ref": receipt.program_memory_ref,
        "program_memory_content_hash": receipt.program_memory_content_hash,
        "program_memory_version": receipt.program_memory_version,
        "reason_codes": list(receipt.reason_codes),
        "external_side_effect_count": 0,
    }
    statistics = dict(program.statistics)
    envelope_value = statistics.get(PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2)
    if envelope_value is None:
        envelope = {
            "schema_version": "showra.growth.program-supervisor-completions.v2",
            "organization_id": str(program.organization_id),
            "growth_program_id": str(program.id),
            "program_ref": _program_ref(program),
            "program_fingerprint": receipt.program_fingerprint,
            "workflow_id": expected_workflow_id,
            "entries": [],
            "external_side_effect_count": 0,
        }
    else:
        envelope = _verified_statistics_receipt(
            envelope_value,
            field=PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2,
        )
        if (
            envelope.get("schema_version") != "showra.growth.program-supervisor-completions.v2"
            or envelope.get("organization_id") != str(program.organization_id)
            or envelope.get("growth_program_id") != str(program.id)
            or envelope.get("program_ref") != _program_ref(program)
            or envelope.get("program_fingerprint") != receipt.program_fingerprint
            or envelope.get("workflow_id") != expected_workflow_id
            or envelope.get("external_side_effect_count") != 0
            or not isinstance(envelope.get("entries"), list)
        ):
            _fail(
                "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_CONFLICT",
                "completion receipt envelope crossed its immutable lineage",
            )
    entries = list(envelope["entries"])
    for existing_value in entries:
        existing = _verified_statistics_receipt(
            existing_value,
            field=f"{PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2}.entry",
        )
        if existing.get("team_run_id") != str(team_run.id):
            continue
        if _without_receipt_metadata(existing) != immutable_entry:
            _fail(
                "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_CONFLICT",
                "one TeamRun was completed with different receipt content",
            )
        return ProgramSupervisorCompletionPersistenceV2(
            workflow_id=expected_workflow_id,
            team_run_id=team_run.id,
            campaign_ref=receipt.campaign_ref,
            child_workflow_id=team_run.child_workflow_id,
            child_workflow_run_id=team_run.child_workflow_run_id,
            completion_fingerprint=receipt.completion_fingerprint,
            content_hash=existing["content_hash"],
            created=False,
        )

    entry = _seal_statistics_receipt(
        {
            **immutable_entry,
            "recorded_at": timezone.now().isoformat(),
        }
    )
    entries.append(entry)
    envelope = {key: value for key, value in envelope.items() if key != "content_hash"}
    envelope["entries"] = entries
    statistics[PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2] = _seal_statistics_receipt(envelope)
    program.statistics = statistics
    program.save(update_fields=["statistics", "updated_at"])
    return ProgramSupervisorCompletionPersistenceV2(
        workflow_id=expected_workflow_id,
        team_run_id=team_run.id,
        campaign_ref=receipt.campaign_ref,
        child_workflow_id=team_run.child_workflow_id,
        child_workflow_run_id=team_run.child_workflow_run_id,
        completion_fingerprint=receipt.completion_fingerprint,
        content_hash=entry["content_hash"],
        created=True,
    )


def load_program_supervisor_completion_persistence_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    team_run_id: UUID,
) -> ProgramSupervisorCompletionPersistenceV2:
    program = _load_program(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    envelope = _verified_statistics_receipt(
        program.statistics.get(PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2),
        field=PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2,
    )
    expected_workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    if (
        envelope.get("workflow_id") != expected_workflow_id
        or envelope.get("growth_program_id") != str(program.id)
        or envelope.get("external_side_effect_count") != 0
        or not isinstance(envelope.get("entries"), list)
    ):
        _fail(
            "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_CONFLICT",
            "completion receipt envelope no longer matches the Program",
        )
    matches = []
    for value in envelope["entries"]:
        entry = _verified_statistics_receipt(
            value,
            field=f"{PROGRAM_SUPERVISOR_COMPLETION_RECEIPTS_KEY_V2}.entry",
        )
        if entry.get("team_run_id") == str(team_run_id):
            matches.append(entry)
    if len(matches) != 1:
        _fail(
            "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_MISSING",
            "TeamRun has no unique Supervisor completion receipt",
        )
    entry = matches[0]
    required_strings = (
        "campaign_ref",
        "child_workflow_id",
        "child_workflow_run_id",
        "completion_fingerprint",
        "content_hash",
    )
    if any(not isinstance(entry.get(field), str) or not entry[field] for field in required_strings):
        _fail(
            "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_CONFLICT",
            "completion receipt entry is incomplete",
        )
    return ProgramSupervisorCompletionPersistenceV2(
        workflow_id=expected_workflow_id,
        team_run_id=team_run_id,
        campaign_ref=entry["campaign_ref"],
        child_workflow_id=entry["child_workflow_id"],
        child_workflow_run_id=entry["child_workflow_run_id"],
        completion_fingerprint=entry["completion_fingerprint"],
        content_hash=entry["content_hash"],
        created=False,
    )


@transaction.atomic
def prepare_catalog_team_event_wake_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
    team_event_id: UUID,
) -> PreparedProgramSupervisorCatalogWakeV2:
    """Fence one accepted Catalog TeamEvent to the current v2 execution chain.

    This commits only a causal WAKE command.  It does not apply the Catalog
    fact, create a Campaign/Journey, or make an external call.  The Supervisor
    Activity subsequently resolves the event as a revalidation stimulus.
    """

    from team_runtime.catalog_event_services import (
        CATALOG_TEAM_EVENT_SOURCE,
        CATALOG_TEAM_EVENT_SUBJECT,
    )

    program = _load_program(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    _assert_static_scope(program)
    try:
        event = TeamEvent.objects.select_for_update().get(
            id=team_event_id,
            organization_id=organization_id,
            team_id=program.team_id,
        )
    except TeamEvent.DoesNotExist:
        _fail("PROGRAM_SUPERVISOR_CATALOG_EVENT_NOT_FOUND", "TeamEvent was not found")
    if (
        event.source_system != CATALOG_TEAM_EVENT_SOURCE
        or event.subject_type != CATALOG_TEAM_EVENT_SUBJECT
        or event.status != TeamEventStatus.ACCEPTED
        or event.execution_mode != program.execution_mode
        or event.simulation != program.simulation
        or event.scenario_id != program.scenario_id
        or event.correlation_id != program.correlation_id
        or event.target_runtime_binding_id is not None
        or event.target_generation is not None
    ):
        _fail(
            "PROGRAM_SUPERVISOR_CATALOG_EVENT_SCOPE_MISMATCH",
            "Catalog TeamEvent crossed the Program execution context",
        )
    binding = TeamRuntimeBinding.objects.select_for_update().get(id=program.runtime_binding_id)
    workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    idempotency_key = f"program-supervisor-catalog-wake:{event.id}:v2"
    payload = {
        "schema_version": "showra.growth.program-supervisor-catalog-wake.v2",
        "program_ref": _program_ref(program),
        "supervisor_workflow_id": workflow_id,
        "team_event_ref": f"team-event:{event.id}",
        "source_event_id": event.source_event_id,
        "event_type": event.event_type,
        "payload_ref": event.payload_ref,
        "authority": "WAKE_AND_RECONCILE_ONLY",
        "external_side_effect_count": 0,
    }
    request_hash = canonical_sha256(payload)
    existing = (
        RuntimeCommand.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            idempotency_key=idempotency_key,
        )
        .first()
    )
    created = existing is None
    if existing is None:
        if (
            binding.id != program.runtime_binding_id
            or binding.team_id != program.team_id
            or binding.generation != program.binding_generation
            or binding.desired_state == RuntimeDesiredState.STOPPED
            or binding.observed_state == RuntimeObservedState.STOPPED
        ):
            _fail(
                "PROGRAM_SUPERVISOR_CATALOG_EVENT_RUNTIME_STALE",
                "Catalog TeamEvent cannot target a stopped or replaced binding",
            )
        binding.last_domain_revision += 1
        binding.save(update_fields=["last_domain_revision", "updated_at"])
        command = RuntimeCommand(
            organization_id=organization_id,
            execution_mode=program.execution_mode,
            correlation_id=program.correlation_id,
            simulation=program.simulation,
            scenario_id=program.scenario_id,
            team_id=program.team_id,
            runtime_binding_id=binding.id,
            team_run=None,
            command_type=RuntimeCommandType.WAKE,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            payload=payload,
            target_generation=binding.generation,
            expected_state=RuntimeDesiredState.RUNNING,
            status=RuntimeCommandStatus.PENDING,
            domain_revision=binding.last_domain_revision,
            actor_type=CommandActorType.SYSTEM,
            actor_id="program-supervisor-catalog-event-v2",
        )
        command.full_clean()
        command.save(force_insert=True)
    else:
        command = existing
        if (
            command.team_id != program.team_id
            or command.runtime_binding_id != binding.id
            or command.team_run_id is not None
            or command.command_type != RuntimeCommandType.WAKE
            or command.request_hash != request_hash
            or command.payload != payload
            or command.target_generation != binding.generation
            or command.actor_type != CommandActorType.SYSTEM
            or event.target_runtime_binding_id is not None
            or event.target_generation is not None
        ):
            _fail(
                "PROGRAM_SUPERVISOR_CATALOG_WAKE_IDEMPOTENCY_CONFLICT",
                "Catalog TeamEvent wake command drifted",
            )

    wake_command = ProgramSupervisorWakeCommandV2(
        command_id=str(command.id),
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        runtime_binding_id=str(binding.id),
        supervisor_workflow_id=workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
        wake_kind=ProgramSupervisorWakeKind.CATALOG_EVENT,
        event_ref=f"team-event:{event.id}",
        event_type=event.event_type,
    )
    return PreparedProgramSupervisorCatalogWakeV2(
        organization_id=organization_id,
        runtime_binding_id=binding.id,
        growth_program_id=program.id,
        team_event_id=event.id,
        runtime_command_id=command.id,
        temporal_namespace=binding.temporal_namespace,
        task_queue=binding.task_queue,
        workflow_id=workflow_id,
        wake_command=wake_command,
        created=created,
    )


@transaction.atomic
def prepare_program_supervisor_stop_v2(
    *,
    organization_id: UUID,
    growth_program_id: UUID,
) -> PreparedProgramSupervisorStopV2:
    """Commit the causal stop revision before signaling the stable v2 handle."""

    program, _campaigns = _lock_program_receipt_scope(
        organization_id=organization_id,
        growth_program_id=growth_program_id,
    )
    binding = program.runtime_binding
    workflow_id = program_supervisor_workflow_id_v2(
        team_id=str(program.team_id),
        activation_epoch=program.activation_epoch,
        growth_program_id=str(program.id),
    )
    idempotency_key = f"program-supervisor-stop:{program.id}:v2"
    payload = {
        "schema_version": "showra.growth.program-supervisor-stop.v2",
        "program_ref": _program_ref(program),
        "supervisor_workflow_id": workflow_id,
        "authority": "STOP_PROGRAM_SUPERVISOR_ONLY",
        "external_side_effect_count": 0,
    }
    request_hash = canonical_sha256(payload)
    existing = (
        RuntimeCommand.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            idempotency_key=idempotency_key,
        )
        .first()
    )
    created = existing is None
    if existing is None:
        binding.last_domain_revision += 1
        binding.save(update_fields=["last_domain_revision", "updated_at"])
        command = RuntimeCommand(
            organization_id=organization_id,
            execution_mode=program.execution_mode,
            correlation_id=program.correlation_id,
            simulation=program.simulation,
            scenario_id=program.scenario_id,
            team_id=program.team_id,
            runtime_binding_id=binding.id,
            team_run=None,
            command_type=RuntimeCommandType.STOP,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            payload=payload,
            target_generation=binding.generation,
            expected_state="PROGRAM_SUPERVISOR_STOPPED",
            status=RuntimeCommandStatus.PENDING,
            domain_revision=binding.last_domain_revision,
            actor_type=CommandActorType.SYSTEM,
            actor_id="program-supervisor-execution-v2",
        )
        command.full_clean()
        command.save(force_insert=True)
    else:
        command = existing
        if (
            command.team_id != program.team_id
            or command.runtime_binding_id != binding.id
            or command.team_run_id is not None
            or command.command_type != RuntimeCommandType.STOP
            or command.request_hash != request_hash
            or command.payload != payload
            or command.target_generation != binding.generation
            or command.actor_type != CommandActorType.SYSTEM
        ):
            _fail(
                "PROGRAM_SUPERVISOR_STOP_IDEMPOTENCY_CONFLICT",
                "Program Supervisor stop command drifted",
            )
    control = ProgramSupervisorControlCommandV2(
        command_id=str(command.id),
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        runtime_binding_id=str(binding.id),
        supervisor_workflow_id=workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
    )
    return PreparedProgramSupervisorStopV2(
        organization_id=organization_id,
        runtime_binding_id=binding.id,
        growth_program_id=program.id,
        runtime_command_id=command.id,
        temporal_namespace=binding.temporal_namespace,
        task_queue=binding.task_queue,
        workflow_id=workflow_id,
        control_command=control,
        created=created,
    )


@transaction.atomic
def record_program_supervisor_stopped_v2(
    *,
    prepared: PreparedProgramSupervisorStopV2,
    result_run_id: str,
    result: ProgramSupervisorResultV2,
) -> None:
    """Acknowledge the stop command and persist a closed-chain receipt."""

    program, _campaigns = _lock_program_receipt_scope(
        organization_id=prepared.organization_id,
        growth_program_id=prepared.growth_program_id,
    )
    try:
        command = RuntimeCommand.objects.select_for_update().get(
            id=prepared.runtime_command_id,
            organization_id=prepared.organization_id,
            runtime_binding_id=prepared.runtime_binding_id,
        )
    except RuntimeCommand.DoesNotExist:
        _fail(
            "PROGRAM_SUPERVISOR_STOP_RECEIPT_MISSING",
            "Program Supervisor stop command disappeared",
        )
    if (
        result.final_status != "STOPPED"
        or result.organization_id != str(program.organization_id)
        or result.team_id != str(program.team_id)
        or result.runtime_binding_id != str(program.runtime_binding_id)
        or result.supervisor_workflow_id != prepared.workflow_id
        or result.program_ref != _program_ref(program)
        or command.domain_revision != prepared.control_command.domain_revision
        or command.payload.get("supervisor_workflow_id") != prepared.workflow_id
        or not result_run_id
        or result.external_side_effect_count != 0
    ):
        _fail(
            "PROGRAM_SUPERVISOR_STOP_RECEIPT_CONFLICT",
            "Temporal stop result crossed the persisted Program scope",
        )
    immutable = {
        "schema_version": "showra.growth.program-supervisor-stop-receipt.v2",
        "workflow_id": prepared.workflow_id,
        "result_run_id": result_run_id,
        "runtime_command_id": str(command.id),
        "domain_revision": command.domain_revision,
        "program_ref": result.program_ref,
        "completed_campaign_runs": result.completed_campaign_runs,
        "last_team_run_id": result.last_team_run_id,
        "last_campaign_ref": result.last_campaign_ref,
        "last_completion_fingerprint": result.last_completion_fingerprint,
        "external_side_effect_count": 0,
    }
    statistics = dict(program.statistics)
    existing_value = statistics.get(PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2)
    if existing_value is not None:
        existing = _verified_statistics_receipt(
            existing_value,
            field=PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2,
        )
        if _without_receipt_metadata(existing) != immutable:
            _fail(
                "PROGRAM_SUPERVISOR_STOP_RECEIPT_CONFLICT",
                "persisted stop receipt changed",
            )
    else:
        statistics[PROGRAM_SUPERVISOR_STOP_RECEIPT_KEY_V2] = _seal_statistics_receipt(
            {
                **immutable,
                "stopped_at": timezone.now().isoformat(),
            }
        )
        program.statistics = statistics
        program.save(update_fields=["statistics", "updated_at"])
    command.status = RuntimeCommandStatus.APPLIED
    command.delivered_at = command.delivered_at or timezone.now()
    command.applied_at = command.applied_at or timezone.now()
    command.save(update_fields=["status", "delivered_at", "applied_at", "updated_at"])


def _assert_cycle_request(
    request: ProgramSupervisorCycleRequestV2,
    program: GrowthProgram,
    campaigns: tuple[AutopilotCampaign, ...],
) -> None:
    binding = program.runtime_binding
    scenario = program.scenario
    assert scenario is not None
    if (
        request.organization_id != str(program.organization_id)
        or request.team_id != str(program.team_id)
        or request.runtime_binding_id != str(binding.id)
        or request.supervisor_workflow_id
        != program_supervisor_workflow_id_v2(
            team_id=str(program.team_id),
            activation_epoch=program.activation_epoch,
            growth_program_id=str(program.id),
        )
        or request.activation_epoch != binding.activation_epoch
        or request.binding_generation != binding.generation
        or request.execution_mode != ExecutionMode.DRY_RUN
        or request.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or request.scenario_id != str(scenario.id)
        or request.scenario_version != scenario.version
        or request.scenario_content_hash
        != _raw_hash(scenario.content_hash, field="scenario.content_hash")
        or request.mandate_ref != _mandate_ref(program)
        or request.mandate_version != program.mandate_version
        or request.program_ref != _program_ref(program)
        or request.program_fingerprint != _program_fingerprint(program, campaigns)
    ):
        _fail(
            "PROGRAM_SUPERVISOR_CYCLE_SCOPE_MISMATCH",
            "Supervisor cycle crossed its immutable Program fence",
        )


def _base_plan(
    request: ProgramSupervisorCycleRequestV2,
    *,
    disposition: ProgramSupervisorDisposition,
    reason_codes: tuple[str, ...],
    **updates: Any,
) -> ProgramSupervisorCyclePlanV2:
    return ProgramSupervisorCyclePlanV2(
        organization_id=request.organization_id,
        team_id=request.team_id,
        runtime_binding_id=request.runtime_binding_id,
        program_ref=request.program_ref,
        program_fingerprint=request.program_fingerprint,
        trigger_ref=request.trigger.trigger_ref,
        disposition=disposition,
        reason_codes=reason_codes,
        **updates,
    )


def _team_run_for_campaign(campaign: AutopilotCampaign) -> TeamRun | None:
    values = list(
        TeamRun.objects.filter(
            organization_id=campaign.organization_id,
            execution_mode=campaign.execution_mode,
            input_cursor=_campaign_ref(campaign),
        )
    )
    if len(values) > 1:
        _fail(
            "PROGRAM_SUPERVISOR_TEAM_RUN_SET_INVALID",
            "Program Campaign resolved to multiple TeamRuns",
        )
    return values[0] if values else None


def _completion_receipt_from_ids(
    *,
    organization_id: UUID,
    program: GrowthProgram,
    campaign_id: UUID,
    team_run_id: UUID,
    program_fingerprint: str,
) -> ProgramSupervisorCompletionReceiptV2:
    # Delayed imports keep the Supervisor contracts independent from the
    # evaluation/memory application modules and make partial retries explicit.
    from experiments.program_evaluation_services import (
        complete_and_evaluate_program_campaign,
    )
    from team_runtime.program_memory_services import (
        record_completed_program_campaign_memory,
    )

    evaluation = complete_and_evaluate_program_campaign(
        organization_id=organization_id,
        campaign_id=campaign_id,
        team_run_id=team_run_id,
    )
    runnable = evaluation.program_status in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }
    memory = (
        record_completed_program_campaign_memory(
            organization_id=organization_id,
            growth_program_id=program.id,
            campaign_id=campaign_id,
            team_run_id=team_run_id,
            # AuditEvent.request_id is intentionally bounded to 64 chars.
            # Keep the UUID while using a stable, replay-safe prefix (55
            # characters total) so PostgreSQL and SQLite enforce the same
            # completion contract.
            request_id=f"program-supervisor:{team_run_id}",
        )
        if runnable
        else None
    )
    campaign = AutopilotCampaign.objects.get(id=campaign_id, organization_id=organization_id)
    values: dict[str, Any] = {
        "organization_id": str(organization_id),
        "team_id": str(program.team_id),
        "runtime_binding_id": str(program.runtime_binding_id),
        "supervisor_workflow_id": program_supervisor_workflow_id_v2(
            team_id=str(program.team_id),
            activation_epoch=program.activation_epoch,
            growth_program_id=str(program.id),
        ),
        "program_ref": _program_ref(program),
        "program_fingerprint": program_fingerprint,
        "team_run_id": str(team_run_id),
        "campaign_ref": _campaign_ref(campaign),
        "campaign_status": "COMPLETED",
        "program_status": evaluation.program_status,
        "activation_decision": evaluation.policy_decision.value,
        "evaluation_fingerprint": evaluation.evaluation_hash,
        "program_memory_ref": memory.memory_ref if memory else None,
        "program_memory_content_hash": memory.content_hash if memory else None,
        "program_memory_version": memory.version if memory else None,
        "reason_codes": evaluation.reason_codes,
        # Slice 4 has exactly one admitted Program Campaign.  After its first
        # Timer-driven run, the Supervisor waits for a durable Catalog/manual
        # wake instead of hot-looping over the same completed Campaign.  A
        # later campaign-admission service may return its own next due Timer.
        "next_wake_delay_seconds": None,
        "external_side_effect_count": 0,
    }
    provisional = ProgramSupervisorCompletionReceiptV2(
        **values,
        completion_fingerprint=f"sha256:{'0' * 64}",
    )
    receipt = provisional.model_copy(
        update={"completion_fingerprint": program_supervisor_completion_fingerprint(provisional)}
    )
    record_program_supervisor_completion_receipt_v2(
        organization_id=organization_id,
        growth_program_id=program.id,
        receipt=receipt,
    )
    return receipt


class DjangoProgramSupervisorRuntimePortV2(ProgramSupervisorRuntimePortV2):
    """Revalidate PostgreSQL on every Supervisor Activity and fail closed."""

    async def plan_cycle(
        self,
        request: ProgramSupervisorCycleRequestV2,
    ) -> ProgramSupervisorCyclePlanV2:
        return await sync_to_async(self._plan_cycle, thread_sensitive=True)(request)

    def _plan_cycle(
        self,
        request: ProgramSupervisorCycleRequestV2,
    ) -> ProgramSupervisorCyclePlanV2:
        try:
            program_id = UUID(request.program_ref.split(":", 2)[1])
            organization_id = UUID(request.organization_id)
        except (IndexError, ValueError):
            _fail("PROGRAM_SUPERVISOR_REF_INVALID", "Program or organization ref is invalid")
        program = _load_program(
            organization_id=organization_id,
            growth_program_id=program_id,
        )
        campaigns = _assert_static_scope(program)
        _assert_cycle_request(request, program, campaigns)
        binding = program.runtime_binding

        if request.domain_revision != binding.last_domain_revision:
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.DEGRADE,
                reason_codes=("PROGRAM_SUPERVISOR_DOMAIN_REVISION_DRIFT",),
            )
        if binding.desired_state == RuntimeDesiredState.STOPPED:
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.STOP,
                reason_codes=("PROGRAM_RUNTIME_STOP_REQUESTED",),
            )
        if (
            binding.desired_state == RuntimeDesiredState.PAUSED
            or binding.observed_state
            in {
                RuntimeObservedState.DRAINING,
                RuntimeObservedState.PAUSED,
                RuntimeObservedState.DEGRADED,
            }
            or program.status in {GrowthProgramStatus.PAUSED, GrowthProgramStatus.REVIEW}
        ):
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.PAUSE,
                reason_codes=("PROGRAM_RUNTIME_PAUSED",),
            )
        if binding.observed_state != RuntimeObservedState.RUNNING or program.status in {
            GrowthProgramStatus.INVALIDATED,
            GrowthProgramStatus.RETIRED,
        }:
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.STOP,
                reason_codes=("PROGRAM_NOT_RUNNABLE",),
            )
        if request.trigger.kind is ProgramSupervisorTriggerKind.CATALOG_EVENT:
            prefix = "team-event:"
            if not request.trigger.trigger_ref.startswith(prefix):
                _fail(
                    "PROGRAM_SUPERVISOR_CATALOG_EVENT_REF_INVALID",
                    "Catalog wake must reference one durable TeamEvent",
                )
            try:
                event_id = UUID(request.trigger.trigger_ref.removeprefix(prefix))
                event = TeamEvent.objects.get(
                    id=event_id,
                    organization_id=program.organization_id,
                    team_id=program.team_id,
                )
            except (ValueError, TeamEvent.DoesNotExist):
                _fail(
                    "PROGRAM_SUPERVISOR_CATALOG_EVENT_NOT_FOUND",
                    "Catalog wake TeamEvent was not found",
                )
            if (
                event.status != TeamEventStatus.ACCEPTED
                or event.event_type != request.trigger.event_type
                or event.target_runtime_binding_id is not None
                or event.target_generation is not None
                or event.execution_mode != program.execution_mode
                or event.scenario_id != program.scenario_id
            ):
                _fail(
                    "PROGRAM_SUPERVISOR_CATALOG_EVENT_SCOPE_MISMATCH",
                    "Catalog wake TeamEvent crossed the current binding fence",
                )
            matching_commands = [
                command
                for command in RuntimeCommand.objects.filter(
                    organization_id=program.organization_id,
                    runtime_binding_id=binding.id,
                    command_type=RuntimeCommandType.WAKE,
                )
                if command.payload.get("team_event_ref") == request.trigger.trigger_ref
                and command.payload.get("supervisor_workflow_id") == request.supervisor_workflow_id
            ]
            if (
                len(matching_commands) != 1
                or matching_commands[0].target_generation != binding.generation
                or matching_commands[0].domain_revision > request.domain_revision
                or matching_commands[0].status
                not in {
                    RuntimeCommandStatus.PENDING,
                    RuntimeCommandStatus.OUTBOXED,
                    RuntimeCommandStatus.DELIVERED,
                    RuntimeCommandStatus.APPLIED,
                }
            ):
                _fail(
                    "PROGRAM_SUPERVISOR_CATALOG_WAKE_RECEIPT_MISSING",
                    "Catalog wake has no unique durable command receipt",
                )
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.PAUSE,
                reason_codes=("CATALOG_REVALIDATION_REQUIRED",),
            )

        open_campaigns = [
            campaign
            for campaign in campaigns
            if campaign.status
            in {
                AutopilotCampaignStatus.QUEUED,
                AutopilotCampaignStatus.RUNNING,
                AutopilotCampaignStatus.PAUSED,
            }
        ]
        if len(open_campaigns) > 1:
            _fail(
                "PROGRAM_SUPERVISOR_ACTIVE_CAMPAIGN_SET_INVALID",
                "Program has more than one open Campaign",
            )
        if open_campaigns and open_campaigns[0].status == AutopilotCampaignStatus.PAUSED:
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.PAUSE,
                reason_codes=("PROGRAM_CAMPAIGN_PAUSED",),
            )
        campaign = open_campaigns[0] if open_campaigns else campaigns[-1]
        team_run = _team_run_for_campaign(campaign)

        if campaign.status == AutopilotCampaignStatus.COMPLETED or (
            team_run is not None and team_run.status == TeamRunStatus.COMPLETED
        ):
            if team_run is None:
                _fail(
                    "PROGRAM_SUPERVISOR_COMPLETION_RECEIPT_MISSING",
                    "completed Campaign has no TeamRun",
                )
            receipt = _completion_receipt_from_ids(
                organization_id=organization_id,
                program=program,
                campaign_id=campaign.id,
                team_run_id=team_run.id,
                program_fingerprint=request.program_fingerprint,
            )
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.NOOP,
                reason_codes=("PROGRAM_COMPLETION_RECONCILED",),
                reconciliation_receipt=receipt,
            )
        if campaign.status != AutopilotCampaignStatus.RUNNING:
            return _base_plan(
                request,
                disposition=ProgramSupervisorDisposition.DEGRADE,
                reason_codes=("PROGRAM_CAMPAIGN_NOT_RUNNABLE",),
            )

        from team_runtime.program_journey_services import prepare_program_journey_team_run

        prepared = prepare_program_journey_team_run(
            organization_id=organization_id,
            campaign_id=campaign.id,
        )
        run_input = build_program_journey_run_input(team_run_id=prepared.team_run_id)
        return _base_plan(
            request,
            disposition=ProgramSupervisorDisposition.RUN_CHILD,
            reason_codes=("PROGRAM_CAMPAIGN_READY",),
            child_workflow_id=prepared.workflow_id,
            run_input=run_input,
        )

    async def complete_cycle(
        self,
        request: ProgramSupervisorCompletionRequestV2,
    ) -> ProgramSupervisorCompletionReceiptV2:
        return await sync_to_async(self._complete_cycle, thread_sensitive=True)(request)

    def _complete_cycle(
        self,
        request: ProgramSupervisorCompletionRequestV2,
    ) -> ProgramSupervisorCompletionReceiptV2:
        from team_runtime.program_journey_services import (
            apply_and_finalize_program_journey_team_run,
            record_program_journey_temporal_run_id,
        )

        try:
            organization_id = UUID(request.organization_id)
            program_id = UUID(request.program_ref.split(":", 2)[1])
            campaign_id = UUID(request.result.campaign_ref.split(":", 2)[1])
            team_run_id = UUID(request.result.team_run_id)
        except (IndexError, ValueError):
            _fail("PROGRAM_SUPERVISOR_REF_INVALID", "completion refs are invalid")
        program = _load_program(
            organization_id=organization_id,
            growth_program_id=program_id,
        )
        campaigns = _assert_static_scope(program)
        if (
            request.organization_id != str(program.organization_id)
            or request.team_id != str(program.team_id)
            or request.runtime_binding_id != str(program.runtime_binding_id)
            or request.supervisor_workflow_id
            != program_supervisor_workflow_id_v2(
                team_id=str(program.team_id),
                activation_epoch=program.activation_epoch,
                growth_program_id=str(program.id),
            )
            or request.activation_epoch != program.activation_epoch
            or request.binding_generation != program.binding_generation
            or request.program_ref != _program_ref(program)
            or request.program_fingerprint != _program_fingerprint(program, campaigns)
            or campaign_id not in {campaign.id for campaign in campaigns}
        ):
            _fail(
                "PROGRAM_SUPERVISOR_COMPLETION_SCOPE_MISMATCH",
                "completion crossed the Program runtime fence",
            )
        if request.child_workflow_run_id:
            record_program_journey_temporal_run_id(
                team_run_id=team_run_id,
                temporal_run_id=request.child_workflow_run_id,
            )
        apply_and_finalize_program_journey_team_run(temporal_result=request.result)
        return _completion_receipt_from_ids(
            organization_id=organization_id,
            program=program,
            campaign_id=campaign_id,
            team_run_id=team_run_id,
            program_fingerprint=request.program_fingerprint,
        )
