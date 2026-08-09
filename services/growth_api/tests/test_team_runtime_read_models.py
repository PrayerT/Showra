from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from organizations.models import Organization
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    CommandActorType,
    EpistemicClassification,
    ExecutionProfile,
    MemoryRecord,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
)
from team_runtime.selectors import (
    get_artifact,
    get_artifact_lineage,
    get_event,
    get_memory_record,
    get_runtime_binding,
    get_runtime_command,
    get_team_run,
    get_team_run_timeline,
    get_work_item,
    list_artifacts,
    list_events,
    list_memory_records,
    list_runtime_bindings,
    list_runtime_commands,
    list_team_runs,
    list_work_items,
)
from team_runtime.serializers import (
    AgentArtifactSerializer,
    MemoryRecordSerializer,
    RuntimeCommandSerializer,
    TeamEventSerializer,
    TeamRunSerializer,
    TeamRuntimeBindingSerializer,
    TeamWorkItemSerializer,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

pytestmark = pytest.mark.django_db


def _create_runtime_graph(slug: str) -> dict[str, object]:
    now = timezone.now()
    organization = Organization.objects.create(name=slug, slug=slug)
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version="runtime-probe-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MONTHLY",
        status=MandateStatus.ACTIVE,
        version=1,
    )
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ExecutionProfile.RUNTIME_PROBE,
        activation_epoch=1,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-agent-dry-run-v1",
        workflow_id=f"growth-team-{slug}",
    )
    team_run = TeamRun.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        execution_mode=ExecutionMode.DRY_RUN,
        trigger_type=TeamRunTriggerType.RUNTIME_PROBE,
        mandate=mandate,
        mandate_version=mandate.version,
        status=TeamRunStatus.QUEUED,
        child_workflow_id=f"growth-team-run-{slug}",
        deadline_at=now + timedelta(minutes=10),
    )
    work_item = TeamWorkItem.objects.create(
        organization=organization,
        team_run=team_run,
        correlation_id=team_run.correlation_id,
        execution_mode=ExecutionMode.DRY_RUN,
        assigned_role=AgentRole.GROWTH_LEAD,
        work_type="RUNTIME_PROBE",
        subject_type="COMPANY_GROWTH_TEAM",
        subject_id=team.id,
        idempotency_key=f"work-item-{slug}",
        deadline_at=now + timedelta(minutes=5),
        agent_definition_version="growth-lead-v1",
        prompt_version="runtime-probe-v1",
        model_snapshot="test-model-v1",
        toolset_version="empty-v1",
    )
    source_artifact = AgentArtifact.objects.create(
        organization=organization,
        team_run=team_run,
        work_item=work_item,
        correlation_id=team_run.correlation_id,
        execution_mode=ExecutionMode.DRY_RUN,
        producer_role=AgentRole.GROWTH_LEAD,
        artifact_type="RuntimeProbeSourceArtifact",
        schema_version="v1",
        structured_payload={"slug": slug},
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot="test-model-v1",
        prompt_version="runtime-probe-v1",
        toolset_version="empty-v1",
        policy_version="runtime-probe-v1",
        status=AgentArtifactStatus.ACCEPTED,
        content_hash=f"source-{slug}",
    )
    # 0007 触发器要求 artifact 的 producer_role 等于其 work_item 的
    # assigned_role：review artifact 由独立的 RISK_REVIEWER work_item 产出。
    review_work_item = TeamWorkItem.objects.create(
        organization=organization,
        team_run=team_run,
        correlation_id=team_run.correlation_id,
        execution_mode=ExecutionMode.DRY_RUN,
        assigned_role=AgentRole.RISK_REVIEWER,
        work_type="RUNTIME_PROBE_REVIEW",
        subject_type="COMPANY_GROWTH_TEAM",
        subject_id=team.id,
        idempotency_key=f"review-work-item-{slug}",
        deadline_at=now + timedelta(minutes=5),
        agent_definition_version="risk-reviewer-v1",
        prompt_version="runtime-probe-v1",
        model_snapshot="test-model-v1",
        toolset_version="empty-v1",
    )
    artifact = AgentArtifact.objects.create(
        organization=organization,
        team_run=team_run,
        work_item=review_work_item,
        correlation_id=team_run.correlation_id,
        execution_mode=ExecutionMode.DRY_RUN,
        producer_role=AgentRole.RISK_REVIEWER,
        artifact_type="RuntimeProbeArtifact",
        schema_version="v1",
        structured_payload={"status": "ok"},
        source_refs=[{"type": "AGENT_ARTIFACT", "id": str(source_artifact.id)}],
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot="test-model-v1",
        prompt_version="runtime-probe-v1",
        toolset_version="empty-v1",
        policy_version="runtime-probe-v1",
        status=AgentArtifactStatus.ACCEPTED,
        content_hash=f"artifact-{slug}",
    )
    event = TeamEvent.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        source_system="RUNTIME_PROBE",
        source_event_id=f"event-{slug}",
        event_type="RUNTIME_PROBE_COMPLETED",
        subject_type="TEAM_RUN",
        subject_id=team_run.id,
        payload_ref=f"runtime-probe://{slug}/event",
        occurred_at=now,
        status=TeamEventStatus.PROCESSED,
        processed_by_team_run=team_run,
    )
    memory = MemoryRecord.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        scope_type="COMPANY_GROWTH_TEAM",
        scope_id=team.id,
        memory_type="RUNTIME_PROBE_RESULT",
        structured_value={"status": "ok"},
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_artifact=artifact,
        status="ACTIVE",
        confidence="1.0000",
        created_by_role=AgentRole.GROWTH_LEAD,
        version=1,
    )
    command = RuntimeCommand.objects.create(
        organization=organization,
        team=team,
        runtime_binding=binding,
        team_run=team_run,
        execution_mode=ExecutionMode.DRY_RUN,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key=f"command-{slug}",
        request_hash=f"request-{slug}",
        target_generation=binding.generation,
        expected_state="RUNNING",
        status=RuntimeCommandStatus.APPLIED,
        domain_revision=1,
        actor_type=CommandActorType.SYSTEM,
        actor_id="runtime-probe",
    )
    application = ArtifactApplication.objects.create(
        organization=organization,
        artifact=artifact,
        correlation_id=artifact.correlation_id,
        execution_mode=ExecutionMode.DRY_RUN,
        application_type="RUNTIME_PROBE_ACCEPTED",
        target_entity_type="TEAM_RUN",
        target_entity_id=team_run.id,
        target_version=1,
        application_service_version="runtime-probe-v1",
        policy_version="runtime-probe-v1",
    )
    return {
        "organization": organization,
        "team": team,
        "binding": binding,
        "team_run": team_run,
        "work_item": work_item,
        "review_work_item": review_work_item,
        "source_artifact": source_artifact,
        "artifact": artifact,
        "event": event,
        "memory": memory,
        "command": command,
        "application": application,
    }


def test_read_serializers_use_explicit_read_only_fields():
    graph = _create_runtime_graph("serializer-org")
    serializer_cases = [
        (TeamRuntimeBindingSerializer, graph["binding"]),
        (TeamRunSerializer, graph["team_run"]),
        (TeamWorkItemSerializer, graph["work_item"]),
        (AgentArtifactSerializer, graph["artifact"]),
        (TeamEventSerializer, graph["event"]),
        (MemoryRecordSerializer, graph["memory"]),
        (RuntimeCommandSerializer, graph["command"]),
    ]

    for serializer_class, instance in serializer_cases:
        serializer = serializer_class(instance)
        assert set(serializer.fields) == set(serializer.Meta.fields)
        assert all(field.read_only for field in serializer.fields.values())
        assert str(serializer.data["organization_id"]) == str(graph["organization"].id)


def test_list_and_detail_selectors_never_cross_organization():
    allowed = _create_runtime_graph("allowed-runtime-org")
    denied = _create_runtime_graph("denied-runtime-org")
    organization_id = allowed["organization"].id
    RuntimeCommand.objects.create(
        organization=allowed["organization"],
        team=denied["team"],
        runtime_binding=denied["binding"],
        team_run=denied["team_run"],
        execution_mode=ExecutionMode.DRY_RUN,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key="corrupt-cross-organization-command",
        request_hash="corrupt-cross-organization-command",
        target_generation=denied["binding"].generation,
        expected_state="RUNNING",
        actor_type=CommandActorType.SYSTEM,
        actor_id="test-corruption",
    )

    assert list(list_runtime_bindings(organization_id=organization_id)) == [allowed["binding"]]
    assert list(list_team_runs(organization_id=organization_id)) == [allowed["team_run"]]
    assert set(list_work_items(organization_id=organization_id)) == {
        allowed["work_item"],
        allowed["review_work_item"],
    }
    assert set(list_artifacts(organization_id=organization_id)) == {
        allowed["source_artifact"],
        allowed["artifact"],
    }
    assert list(list_events(organization_id=organization_id)) == [allowed["event"]]
    assert list(list_memory_records(organization_id=organization_id)) == [allowed["memory"]]
    assert list(list_runtime_commands(organization_id=organization_id)) == [allowed["command"]]

    detail_cases = [
        (get_runtime_binding, TeamRuntimeBinding, "binding_id", denied["binding"].id),
        (get_team_run, TeamRun, "team_run_id", denied["team_run"].id),
        (get_work_item, TeamWorkItem, "work_item_id", denied["work_item"].id),
        (get_artifact, AgentArtifact, "artifact_id", denied["artifact"].id),
        (get_event, TeamEvent, "event_id", denied["event"].id),
        (get_memory_record, MemoryRecord, "memory_record_id", denied["memory"].id),
        (get_runtime_command, RuntimeCommand, "command_id", denied["command"].id),
    ]
    for selector, model, argument_name, object_id in detail_cases:
        with pytest.raises(model.DoesNotExist):
            selector(organization_id=organization_id, **{argument_name: object_id})


def test_timeline_and_artifact_lineage_are_organization_scoped():
    allowed = _create_runtime_graph("timeline-org")
    denied = _create_runtime_graph("other-timeline-org")
    organization_id = allowed["organization"].id

    allowed["artifact"].source_refs = [
        {"type": "AGENT_ARTIFACT", "id": str(allowed["source_artifact"].id)},
        {"type": "AGENT_ARTIFACT", "id": str(denied["source_artifact"].id)},
    ]
    allowed["artifact"].save(update_fields=["source_refs", "updated_at"])

    timeline = get_team_run_timeline(
        organization_id=organization_id,
        team_run_id=allowed["team_run"].id,
    )
    assert {entry.resource_type for entry in timeline} == {
        "TEAM_RUN",
        "WORK_ITEM",
        "ARTIFACT",
        "EVENT",
        "MEMORY",
        "COMMAND",
    }
    assert all(entry.resource.organization_id == organization_id for entry in timeline)

    lineage = get_artifact_lineage(
        organization_id=organization_id,
        artifact_id=allowed["artifact"].id,
    )
    assert lineage.artifact == allowed["artifact"]
    assert lineage.source_artifacts == (allowed["source_artifact"],)
    assert lineage.applications == (allowed["application"],)
    assert lineage.memory_records == (allowed["memory"],)

    with pytest.raises(TeamRun.DoesNotExist):
        get_team_run_timeline(
            organization_id=organization_id,
            team_run_id=denied["team_run"].id,
        )
    with pytest.raises(AgentArtifact.DoesNotExist):
        get_artifact_lineage(
            organization_id=organization_id,
            artifact_id=denied["artifact"].id,
        )
