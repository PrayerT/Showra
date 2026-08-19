from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import Membership, Organization, OrganizationRole
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    IdempotencyRecord,
    MemoryRecord,
    MemoryRecordStatus,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandType,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamWorkItem,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.services import start_team

pytestmark = pytest.mark.django_db


@pytest.fixture
def runtime_context():
    user = get_user_model().objects.create_user(
        username="runtime-api-operator@example.com",
        email="runtime-api-operator@example.com",
        password="test-password",
    )
    organization = Organization.objects.create(
        name="Runtime supplier",
        slug="runtime-api-supplier",
    )
    other_organization = Organization.objects.create(
        name="Other runtime supplier",
        slug="other-runtime-api-supplier",
    )
    membership = Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    Membership.objects.create(
        organization=other_organization,
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return {
        "client": client,
        "user": user,
        "organization": organization,
        "other_organization": other_organization,
        "membership": membership,
        "graph": _create_runtime_graph(
            organization=organization,
            actor=user,
            key_suffix="primary",
        ),
        "other_graph": _create_runtime_graph(
            organization=other_organization,
            actor=user,
            key_suffix="foreign",
        ),
    }


def _headers(organization: Organization, **extra):
    return {"HTTP_X_ORGANIZATION_ID": str(organization.id), **extra}


def _create_runtime_graph(*, organization: Organization, actor, key_suffix: str):
    team = CompanyGrowthTeam.objects.create(
        organization=organization,
        status=TeamStatus.READY,
        agent_roster_version="runtime-api-roster-v1",
    )
    mandate = GrowthMandate.objects.create(
        organization=organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MANDATE",
        status=MandateStatus.ACTIVE,
        activated_by=actor,
        activated_at=timezone.now(),
        version=1,
    )
    command = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=f"runtime-api-start-{key_suffix}",
    )
    binding = command.runtime_binding
    team_run = command.team_run
    work_item = TeamWorkItem.objects.get(team_run=team_run)
    source_artifact = AgentArtifact.objects.create(
        organization=organization,
        team_run=team_run,
        work_item=work_item,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=team_run.correlation_id,
        producer_role=AgentRole.GROWTH_LEAD,
        artifact_type="RuntimeProbeSourceArtifact",
        schema_version="v1",
        structured_payload={"source": key_suffix},
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        model_snapshot="test-model-v1",
        prompt_version="runtime-probe-v1",
        toolset_version="empty-v1",
        policy_version="runtime-probe-v1",
        status=AgentArtifactStatus.ACCEPTED,
        content_hash=f"runtime-api-source-{key_suffix}",
    )
    artifact = AgentArtifact.objects.create(
        organization=organization,
        team_run=team_run,
        work_item=work_item,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=team_run.correlation_id,
        producer_role=AgentRole.GROWTH_LEAD,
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
        content_hash=f"runtime-api-artifact-{key_suffix}",
    )
    application = ArtifactApplication.objects.create(
        organization=organization,
        artifact=artifact,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=team_run.correlation_id,
        application_type="RUNTIME_PROBE_ACCEPTED",
        target_entity_type="TEAM_RUN",
        target_entity_id=team_run.id,
        target_version=1,
        application_service_version="runtime-probe-v1",
        policy_version="runtime-probe-v1",
    )
    memory = MemoryRecord.objects.create(
        organization=organization,
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=team_run.correlation_id,
        scope_type="COMPANY_GROWTH_TEAM",
        scope_id=team.id,
        memory_type="RUNTIME_PROBE_RESULT",
        structured_value={"status": "ok"},
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_artifact=artifact,
        status=MemoryRecordStatus.ACTIVE,
        confidence="1.0000",
        created_by_role=AgentRole.GROWTH_LEAD,
        version=1,
    )
    event = TeamEvent.objects.get(
        organization=organization,
        causation_id=command.id,
    )
    return {
        "team": team,
        "mandate": mandate,
        "binding": binding,
        "team_run": team_run,
        "work_item": work_item,
        "source_artifact": source_artifact,
        "artifact": artifact,
        "application": application,
        "memory": memory,
        "event": event,
        "command": command,
    }


def test_runtime_read_apis_return_complete_scoped_graph(runtime_context):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    graph = runtime_context["graph"]
    headers = _headers(organization)

    runs = client.get(reverse("growth-team-runs"), **headers)
    assert runs.status_code == 200
    assert [item["id"] for item in runs.json()] == [str(graph["team_run"].id)]

    run_detail = client.get(
        reverse(
            "growth-team-run-detail",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        **headers,
    )
    assert run_detail.status_code == 200
    assert run_detail.json()["runtime_binding_id"] == str(graph["binding"].id)

    checkpoint = client.get(
        reverse(
            "growth-team-run-pilot-checkpoint",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        **headers,
    )
    assert checkpoint.status_code == 200
    assert checkpoint.json() == {
        "checkpoint": "NOT_APPLICABLE",
        "pilot_completed": False,
        "execution_mode": "DRY_RUN",
        "simulation": False,
        "team_run_id": str(graph["team_run"].id),
        "products": [],
        "candidates": [],
        "catalogs": [],
        "next_gate": "该运行不是 LIVE 甲方可见交付检查点。",
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }
    rejected_materialization = client.post(
        reverse(
            "growth-team-run-pilot-checkpoint",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="pilot-checkpoint-dry-run"),
    )
    assert rejected_materialization.status_code == 400

    timeline = client.get(
        reverse(
            "growth-team-run-timeline",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        **headers,
    )
    assert timeline.status_code == 200
    assert {item["resource_type"] for item in timeline.json()} == {
        "TEAM_RUN",
        "WORK_ITEM",
        "ARTIFACT",
        "EVENT",
        "MEMORY",
        "COMMAND",
    }

    work_items = client.get(
        reverse(
            "growth-team-run-work-items",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        **headers,
    )
    assert work_items.status_code == 200
    assert [item["id"] for item in work_items.json()] == [str(graph["work_item"].id)]

    work_item = client.get(
        reverse(
            "growth-team-work-item-detail",
            kwargs={"work_item_id": graph["work_item"].id},
        ),
        **headers,
    )
    assert work_item.status_code == 200
    assert work_item.json()["team_run_id"] == str(graph["team_run"].id)

    artifacts = client.get(
        reverse(
            "growth-team-work-item-artifacts",
            kwargs={"work_item_id": graph["work_item"].id},
        ),
        **headers,
    )
    assert artifacts.status_code == 200
    assert {item["id"] for item in artifacts.json()} == {
        str(graph["source_artifact"].id),
        str(graph["artifact"].id),
    }

    artifact = client.get(
        reverse(
            "growth-agent-artifact-detail",
            kwargs={"artifact_id": graph["artifact"].id},
        ),
        **headers,
    )
    assert artifact.status_code == 200
    assert artifact.json()["structured_payload"] == {"status": "ok"}

    lineage = client.get(
        reverse(
            "growth-agent-artifact-lineage",
            kwargs={"artifact_id": graph["artifact"].id},
        ),
        **headers,
    )
    assert lineage.status_code == 200
    assert lineage.json()["artifact"]["id"] == str(graph["artifact"].id)
    assert [item["id"] for item in lineage.json()["source_artifacts"]] == [
        str(graph["source_artifact"].id)
    ]
    assert [item["id"] for item in lineage.json()["applications"]] == [str(graph["application"].id)]
    assert [item["id"] for item in lineage.json()["memory_records"]] == [str(graph["memory"].id)]

    events = client.get(reverse("growth-team-events"), **headers)
    assert events.status_code == 200
    assert [item["id"] for item in events.json()] == [str(graph["event"].id)]
    event = client.get(
        reverse(
            "growth-team-event-detail",
            kwargs={"event_id": graph["event"].id},
        ),
        **headers,
    )
    assert event.status_code == 200
    assert event.json()["causation_id"] == str(graph["command"].id)

    memories = client.get(
        reverse("growth-team-memory"),
        {"execution_mode": ExecutionMode.DRY_RUN, "runtime_probe": "true"},
        **headers,
    )
    assert memories.status_code == 200
    assert [item["id"] for item in memories.json()] == [str(graph["memory"].id)]
    memory = client.get(
        reverse(
            "growth-team-memory-detail",
            kwargs={"memory_record_id": graph["memory"].id},
        ),
        **headers,
    )
    assert memory.status_code == 200
    assert memory.json()["source_artifact_id"] == str(graph["artifact"].id)

    command = client.get(
        reverse(
            "growth-runtime-command-detail",
            kwargs={"command_id": graph["command"].id},
        ),
        **headers,
    )
    assert command.status_code == 200
    assert command.json()["team_run_id"] == str(graph["team_run"].id)


def test_every_runtime_detail_and_nested_read_is_cross_tenant_404(runtime_context):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    foreign = runtime_context["other_graph"]
    requests = [
        (
            "growth-team-run-detail",
            {"team_run_id": foreign["team_run"].id},
        ),
        (
            "growth-team-run-timeline",
            {"team_run_id": foreign["team_run"].id},
        ),
        (
            "growth-team-run-work-items",
            {"team_run_id": foreign["team_run"].id},
        ),
        (
            "growth-team-work-item-detail",
            {"work_item_id": foreign["work_item"].id},
        ),
        (
            "growth-team-work-item-artifacts",
            {"work_item_id": foreign["work_item"].id},
        ),
        (
            "growth-agent-artifact-detail",
            {"artifact_id": foreign["artifact"].id},
        ),
        (
            "growth-agent-artifact-lineage",
            {"artifact_id": foreign["artifact"].id},
        ),
        (
            "growth-team-event-detail",
            {"event_id": foreign["event"].id},
        ),
        (
            "growth-team-memory-detail",
            {"memory_record_id": foreign["memory"].id},
        ),
        (
            "growth-runtime-command-detail",
            {"command_id": foreign["command"].id},
        ),
    ]

    for route_name, kwargs in requests:
        response = client.get(
            reverse(route_name, kwargs=kwargs),
            **_headers(organization),
        )
        assert response.status_code == 404, (route_name, response.content)


def test_viewer_cannot_read_or_mutate_runtime(runtime_context):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    membership = runtime_context["membership"]
    graph = runtime_context["graph"]
    membership.role = OrganizationRole.VIEWER
    membership.save(update_fields=["role", "updated_at"])

    read_response = client.get(
        reverse(
            "growth-team-run-detail",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        **_headers(organization),
    )
    assert read_response.status_code == 403

    cancel = client.post(
        reverse(
            "growth-team-run-cancel",
            kwargs={"team_run_id": graph["team_run"].id},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="viewer-cancel"),
    )
    invalidate = client.post(
        reverse(
            "growth-team-memory-invalidate",
            kwargs={"memory_record_id": graph["memory"].id},
        ),
        {"reason": "viewer must not mutate"},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="viewer-invalidate"),
    )
    assert cancel.status_code == 403
    assert invalidate.status_code == 403
    assert cancel.json()["code"] == "permission_denied"
    assert invalidate.json()["code"] == "permission_denied"


def test_operator_cancel_is_202_idempotent_and_cross_tenant_safe(runtime_context):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    graph = runtime_context["graph"]
    foreign = runtime_context["other_graph"]
    cancel_url = reverse(
        "growth-team-run-cancel",
        kwargs={"team_run_id": graph["team_run"].id},
    )

    missing_key = client.post(
        cancel_url,
        {},
        format="json",
        **_headers(organization),
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"

    original = client.post(
        cancel_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cancel-team-run-1"),
    )
    replay = client.post(
        cancel_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cancel-team-run-1"),
    )
    assert original.status_code == 202
    assert replay.status_code == 202
    assert original.json()["command_type"] == RuntimeCommandType.CANCEL_TEAM_RUN
    assert replay.json()["id"] == original.json()["id"]
    assert (
        RuntimeCommand.objects.filter(
            organization=organization,
            command_type=RuntimeCommandType.CANCEL_TEAM_RUN,
        ).count()
        == 1
    )
    assert RuntimeOutboxMessage.objects.filter(
        command_id=original.json()["id"],
        status=OutboxStatus.PENDING,
    ).exists()

    foreign_cancel = client.post(
        reverse(
            "growth-team-run-cancel",
            kwargs={"team_run_id": foreign["team_run"].id},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="foreign-run-cancel"),
    )
    assert foreign_cancel.status_code == 404


def test_admin_memory_invalidation_is_idempotent_and_cross_tenant_safe(
    runtime_context,
):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    graph = runtime_context["graph"]
    foreign = runtime_context["other_graph"]
    membership = runtime_context["membership"]
    membership.role = OrganizationRole.ORG_ADMIN
    membership.save(update_fields=["role", "updated_at"])
    invalidate_url = reverse(
        "growth-team-memory-invalidate",
        kwargs={"memory_record_id": graph["memory"].id},
    )
    payload = {"reason": "source evidence was withdrawn"}

    missing_key = client.post(
        invalidate_url,
        payload,
        format="json",
        **_headers(organization),
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"

    original = client.post(
        invalidate_url,
        payload,
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="invalidate-memory-1"),
    )
    replay = client.post(
        invalidate_url,
        payload,
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="invalidate-memory-1"),
    )
    assert original.status_code == 200
    assert replay.status_code == 200
    assert original.json()["status"] == MemoryRecordStatus.INVALIDATED
    assert replay.json()["id"] == original.json()["id"]
    assert (
        IdempotencyRecord.objects.filter(
            organization=organization,
            idempotency_key="invalidate-memory-1",
        ).count()
        == 1
    )
    second_key = client.post(
        invalidate_url,
        payload,
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="invalidate-memory-2"),
    )
    assert second_key.status_code == 200
    assert IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key="invalidate-memory-2",
        target_entity_id=graph["memory"].id,
    ).exists()
    replay_record = IdempotencyRecord.objects.get(
        organization=organization,
        idempotency_key="invalidate-memory-1",
    )
    for field, value in (
        ("operation_type", "DIFFERENT_OPERATION"),
        ("target_entity_type", "DifferentEntity"),
        ("target_entity_id", foreign["memory"].id),
    ):
        original_value = getattr(replay_record, field)
        setattr(replay_record, field, value)
        replay_record.save(update_fields=[field, "updated_at"])
        mismatched_replay = client.post(
            invalidate_url,
            payload,
            format="json",
            **_headers(organization, HTTP_IDEMPOTENCY_KEY="invalidate-memory-1"),
        )
        assert mismatched_replay.status_code == 409
        assert mismatched_replay.json()["code"] == "idempotency_key_reused"
        setattr(replay_record, field, original_value)
        replay_record.save(update_fields=[field, "updated_at"])

    foreign_invalidation = client.post(
        reverse(
            "growth-team-memory-invalidate",
            kwargs={"memory_record_id": foreign["memory"].id},
        ),
        {"reason": "must not disclose foreign memory"},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="foreign-memory-invalidate"),
    )
    assert foreign_invalidation.status_code == 404

    graph["memory"].refresh_from_db()
    foreign["memory"].refresh_from_db()
    assert graph["memory"].status == MemoryRecordStatus.INVALIDATED
    assert foreign["memory"].status == MemoryRecordStatus.ACTIVE


def test_operator_cannot_invalidate_memory(runtime_context):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    memory = runtime_context["graph"]["memory"]

    response = client.post(
        reverse(
            "growth-team-memory-invalidate",
            kwargs={"memory_record_id": memory.id},
        ),
        {"reason": "requires an administrator"},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="operator-memory-invalidate"),
    )

    assert response.status_code == 403
    memory.refresh_from_db()
    assert memory.status == MemoryRecordStatus.ACTIVE


@pytest.mark.parametrize(
    "memory_status",
    [MemoryRecordStatus.CANDIDATE, MemoryRecordStatus.REJECTED],
)
def test_memory_invalidation_rejects_non_active_states(runtime_context, memory_status):
    client = runtime_context["client"]
    organization = runtime_context["organization"]
    membership = runtime_context["membership"]
    memory = runtime_context["graph"]["memory"]
    membership.role = OrganizationRole.ORG_ADMIN
    membership.save(update_fields=["role", "updated_at"])
    memory.status = memory_status
    memory.save(update_fields=["status", "updated_at"])

    response = client.post(
        reverse(
            "growth-team-memory-invalidate",
            kwargs={"memory_record_id": memory.id},
        ),
        {"reason": "invalid transition"},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY=f"invalidate-{memory_status.lower()}",
        ),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "memory_transition_invalid"
