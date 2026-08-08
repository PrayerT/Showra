from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from django.db.models import Q, QuerySet

from teams.models import ExecutionMode

from .models import (
    AgentArtifact,
    ArtifactApplication,
    ExecutionProfile,
    MemoryRecord,
    RuntimeCommand,
    TeamEvent,
    TeamRun,
    TeamRuntimeBinding,
    TeamWorkItem,
)

OrganizationId = UUID | str
RuntimeResource = TeamRun | TeamWorkItem | AgentArtifact | TeamEvent | MemoryRecord | RuntimeCommand
TimelineResourceType = Literal[
    "TEAM_RUN",
    "WORK_ITEM",
    "ARTIFACT",
    "EVENT",
    "MEMORY",
    "COMMAND",
]


@dataclass(frozen=True, slots=True)
class TeamRunTimelineEntry:
    resource_type: TimelineResourceType
    occurred_at: datetime
    resource: RuntimeResource


@dataclass(frozen=True, slots=True)
class AgentArtifactLineage:
    artifact: AgentArtifact
    source_artifacts: tuple[AgentArtifact, ...]
    applications: tuple[ArtifactApplication, ...]
    memory_records: tuple[MemoryRecord, ...]


def list_runtime_bindings(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
) -> QuerySet[TeamRuntimeBinding]:
    queryset = TeamRuntimeBinding.objects.filter(
        organization_id=organization_id,
        team__organization_id=organization_id,
        mandate__organization_id=organization_id,
    ).select_related("team", "mandate")
    if team_id is not None:
        queryset = queryset.filter(team_id=team_id)
    return queryset.order_by("-created_at", "-id")


def get_runtime_binding(
    *,
    organization_id: OrganizationId,
    binding_id: UUID | str,
) -> TeamRuntimeBinding:
    return list_runtime_bindings(organization_id=organization_id).get(pk=binding_id)


def list_team_runs(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
    runtime_binding_id: UUID | str | None = None,
) -> QuerySet[TeamRun]:
    queryset = TeamRun.objects.filter(
        _same_organization_or_null("trigger_event", organization_id),
        organization_id=organization_id,
        team__organization_id=organization_id,
        runtime_binding__organization_id=organization_id,
        mandate__organization_id=organization_id,
    ).select_related("team", "runtime_binding", "trigger_event", "mandate")
    if team_id is not None:
        queryset = queryset.filter(team_id=team_id)
    if runtime_binding_id is not None:
        queryset = queryset.filter(runtime_binding_id=runtime_binding_id)
    return queryset.order_by("-created_at", "-id")


def get_team_run(
    *,
    organization_id: OrganizationId,
    team_run_id: UUID | str,
) -> TeamRun:
    return list_team_runs(organization_id=organization_id).get(pk=team_run_id)


def list_work_items(
    *,
    organization_id: OrganizationId,
    team_run_id: UUID | str | None = None,
) -> QuerySet[TeamWorkItem]:
    queryset = TeamWorkItem.objects.filter(
        _same_organization_or_null("parent_work_item", organization_id),
        organization_id=organization_id,
        team_run__organization_id=organization_id,
    ).select_related("team_run", "parent_work_item")
    if team_run_id is not None:
        queryset = queryset.filter(team_run_id=team_run_id)
    return queryset.order_by("priority", "created_at", "id")


def get_work_item(
    *,
    organization_id: OrganizationId,
    work_item_id: UUID | str,
) -> TeamWorkItem:
    return list_work_items(organization_id=organization_id).get(pk=work_item_id)


def list_artifacts(
    *,
    organization_id: OrganizationId,
    team_run_id: UUID | str | None = None,
    work_item_id: UUID | str | None = None,
) -> QuerySet[AgentArtifact]:
    queryset = AgentArtifact.objects.filter(
        organization_id=organization_id,
        team_run__organization_id=organization_id,
        work_item__organization_id=organization_id,
    ).select_related("team_run", "work_item")
    if team_run_id is not None:
        queryset = queryset.filter(team_run_id=team_run_id)
    if work_item_id is not None:
        queryset = queryset.filter(work_item_id=work_item_id)
    return queryset.order_by("created_at", "id")


def get_artifact(
    *,
    organization_id: OrganizationId,
    artifact_id: UUID | str,
) -> AgentArtifact:
    return list_artifacts(organization_id=organization_id).get(pk=artifact_id)


def list_events(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
) -> QuerySet[TeamEvent]:
    queryset = TeamEvent.objects.filter(
        _same_organization_or_null("target_runtime_binding", organization_id),
        _same_organization_or_null("processed_by_team_run", organization_id),
        organization_id=organization_id,
        team__organization_id=organization_id,
    ).select_related("team", "target_runtime_binding", "processed_by_team_run")
    if team_id is not None:
        queryset = queryset.filter(team_id=team_id)
    return queryset.order_by("-occurred_at", "-id")


def get_event(
    *,
    organization_id: OrganizationId,
    event_id: UUID | str,
) -> TeamEvent:
    return list_events(organization_id=organization_id).get(pk=event_id)


def list_memory_records(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
    execution_mode: str | None = None,
    scenario_id: UUID | str | None = None,
    status: str | None = None,
    scope_type: str | None = None,
    scope_id: UUID | str | None = None,
    runtime_probe: bool = False,
) -> QuerySet[MemoryRecord]:
    queryset = MemoryRecord.objects.filter(
        _same_organization_or_null("source_artifact", organization_id),
        _same_organization_or_null("supersedes", organization_id),
        organization_id=organization_id,
        team__organization_id=organization_id,
    ).select_related("team", "source_artifact", "supersedes")
    if team_id is not None:
        queryset = queryset.filter(team_id=team_id)
    if runtime_probe:
        queryset = queryset.filter(
            execution_mode=ExecutionMode.DRY_RUN,
            simulation=False,
            scenario_id__isnull=True,
            source_artifact__team_run__runtime_binding__execution_profile=(
                ExecutionProfile.RUNTIME_PROBE
            ),
        )
    elif execution_mode is not None:
        if execution_mode == ExecutionMode.LIVE:
            queryset = queryset.filter(
                execution_mode=execution_mode,
                simulation=False,
                scenario_id__isnull=True,
            )
        else:
            queryset = queryset.filter(
                execution_mode=execution_mode,
                simulation=True,
                scenario_id=scenario_id,
            )
    if status is not None:
        queryset = queryset.filter(status=status)
    if scope_type is not None and scope_id is not None:
        queryset = queryset.filter(scope_type=scope_type, scope_id=scope_id)
    return queryset.order_by("-created_at", "-id")


def get_memory_record(
    *,
    organization_id: OrganizationId,
    memory_record_id: UUID | str,
) -> MemoryRecord:
    return list_memory_records(organization_id=organization_id).get(pk=memory_record_id)


def list_runtime_commands(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
    runtime_binding_id: UUID | str | None = None,
    team_run_id: UUID | str | None = None,
) -> QuerySet[RuntimeCommand]:
    queryset = RuntimeCommand.objects.filter(
        _same_organization_or_null("runtime_binding", organization_id),
        _same_organization_or_null("team_run", organization_id),
        organization_id=organization_id,
        team__organization_id=organization_id,
    ).select_related("team", "runtime_binding", "team_run")
    if team_id is not None:
        queryset = queryset.filter(team_id=team_id)
    if runtime_binding_id is not None:
        queryset = queryset.filter(runtime_binding_id=runtime_binding_id)
    if team_run_id is not None:
        queryset = queryset.filter(team_run_id=team_run_id)
    return queryset.order_by("-created_at", "-id")


def get_runtime_command(
    *,
    organization_id: OrganizationId,
    command_id: UUID | str,
) -> RuntimeCommand:
    return list_runtime_commands(organization_id=organization_id).get(pk=command_id)


def get_team_run_timeline(
    *,
    organization_id: OrganizationId,
    team_run_id: UUID | str,
) -> tuple[TeamRunTimelineEntry, ...]:
    team_run = get_team_run(organization_id=organization_id, team_run_id=team_run_id)
    entries: list[TeamRunTimelineEntry] = [
        TeamRunTimelineEntry("TEAM_RUN", team_run.created_at, team_run)
    ]

    work_items = list_work_items(
        organization_id=organization_id,
        team_run_id=team_run.id,
    )
    entries.extend(
        TeamRunTimelineEntry("WORK_ITEM", work_item.created_at, work_item)
        for work_item in work_items
    )

    artifacts = list_artifacts(
        organization_id=organization_id,
        team_run_id=team_run.id,
    )
    entries.extend(
        TeamRunTimelineEntry("ARTIFACT", artifact.created_at, artifact) for artifact in artifacts
    )

    event_filter = Q(processed_by_team_run_id=team_run.id)
    if team_run.trigger_event_id:
        event_filter |= Q(pk=team_run.trigger_event_id)
    events = list_events(organization_id=organization_id, team_id=team_run.team_id).filter(
        event_filter
    )
    entries.extend(TeamRunTimelineEntry("EVENT", event.occurred_at, event) for event in events)

    memories = list_memory_records(
        organization_id=organization_id,
        team_id=team_run.team_id,
    ).filter(source_artifact__team_run_id=team_run.id)
    entries.extend(TeamRunTimelineEntry("MEMORY", memory.created_at, memory) for memory in memories)

    commands = list_runtime_commands(
        organization_id=organization_id,
        team_run_id=team_run.id,
    )
    entries.extend(
        TeamRunTimelineEntry("COMMAND", command.created_at, command) for command in commands
    )

    return tuple(
        sorted(
            entries,
            key=lambda entry: (
                entry.occurred_at,
                entry.resource_type,
                str(entry.resource.pk),
            ),
        )
    )


def get_artifact_lineage(
    *,
    organization_id: OrganizationId,
    artifact_id: UUID | str,
) -> AgentArtifactLineage:
    artifact = get_artifact(organization_id=organization_id, artifact_id=artifact_id)
    source_ids = _source_artifact_ids(artifact.source_refs)
    source_artifacts = tuple(
        list_artifacts(organization_id=organization_id)
        .filter(pk__in=source_ids)
        .order_by("created_at", "id")
    )
    applications = tuple(
        ArtifactApplication.objects.filter(
            organization_id=organization_id,
            artifact_id=artifact.id,
            artifact__organization_id=organization_id,
        ).order_by("applied_at", "id")
    )
    memory_records = tuple(
        list_memory_records(organization_id=organization_id)
        .filter(
            organization_id=organization_id,
            source_artifact_id=artifact.id,
        )
        .order_by("created_at", "id")
    )
    return AgentArtifactLineage(
        artifact=artifact,
        source_artifacts=source_artifacts,
        applications=applications,
        memory_records=memory_records,
    )


def _source_artifact_ids(source_refs: object) -> tuple[UUID, ...]:
    if not isinstance(source_refs, list):
        return ()

    artifact_ids: list[UUID] = []
    for source_ref in source_refs:
        candidate: object | None = None
        if isinstance(source_ref, dict):
            if "artifact_id" in source_ref:
                candidate = source_ref["artifact_id"]
            else:
                ref_type = source_ref.get(
                    "type",
                    source_ref.get("ref_type", source_ref.get("entity_type", "")),
                )
                if str(ref_type).upper() not in {"AGENT_ARTIFACT", "ARTIFACT"}:
                    continue
                candidate = source_ref.get("id", source_ref.get("entity_id"))
        elif isinstance(source_ref, str) and source_ref.startswith("artifact:"):
            candidate = source_ref.removeprefix("artifact:")
        if candidate is None:
            continue
        try:
            artifact_id = UUID(str(candidate))
        except (TypeError, ValueError, AttributeError):
            continue
        if artifact_id not in artifact_ids:
            artifact_ids.append(artifact_id)
    return tuple(artifact_ids)


def _same_organization_or_null(
    relation: str,
    organization_id: OrganizationId,
) -> Q:
    return Q(**{f"{relation}__isnull": True}) | Q(
        **{f"{relation}__organization_id": organization_id}
    )
