from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from organizations.models import Membership, Organization, OrganizationRole
from team_runtime.models import MemoryRecord
from teams.models import ExecutionMode
from tests.test_program_campaign_services import _command, _promoted_program

pytestmark = pytest.mark.django_db


def _headers(organization):
    return {"HTTP_X_ORGANIZATION_ID": str(organization.id)}


def _query(graph):
    return {
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": str(graph["scenario"].id),
    }


@pytest.fixture
def program_read_context():
    user = get_user_model().objects.create_user(
        username="program-read@example.com",
        email="program-read@example.com",
        password="test-password",
    )
    graph, _providers, program = _promoted_program("program-read-primary")
    campaign_result = create_dry_run_growth_program_campaign(**_command(graph, program))
    foreign_organization = Organization.objects.create(
        name="Program Read Foreign",
        slug="program-read-foreign",
    )
    Membership.objects.create(
        organization=graph["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    Membership.objects.create(
        organization=foreign_organization,
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return {
        "client": client,
        "graph": graph,
        "program": program,
        "campaign_id": campaign_result.campaign_id,
        "foreign_organization": foreign_organization,
    }


def test_program_and_graduation_reads_expose_safe_traceable_lineage(program_read_context):
    client = program_read_context["client"]
    graph = program_read_context["graph"]
    program = program_read_context["program"]
    query = _query(graph)
    headers = _headers(graph["organization"])

    programs = client.get(reverse("growth-programs"), query, **headers)
    assert programs.status_code == 200, programs.json()
    assert programs.json()["count"] == 1
    payload = programs.json()["results"][0]
    assert payload["id"] == str(program.id)
    assert payload["status"] == "RAMPING"
    assert payload["simulation"] is True
    assert payload["scenario_id"] == str(graph["scenario"].id)
    assert payload["validated_playbook_lineage"]["content_hash"].startswith("sha256:")
    assert payload["validated_playbook_lineage"]["graduation_decision_ref"].startswith(
        "graduation-decision:"
    )
    assert payload["revalidation_lineage"]["program_activation_policy_version"] == (
        "program-activation-policy-v1"
    )
    assert "validated_playbook" not in payload
    assert "statistics" not in payload

    detail = client.get(
        reverse("growth-program-detail", kwargs={"growth_program_id": program.id}),
        query,
        **headers,
    )
    assert detail.status_code == 200, detail.json()
    assert detail.json() == payload

    campaigns = client.get(
        reverse("growth-program-campaigns", kwargs={"growth_program_id": program.id}),
        query,
        **headers,
    )
    assert campaigns.status_code == 200, campaigns.json()
    assert campaigns.json()["count"] == 1
    assert campaigns.json()["results"][0]["id"] == str(program_read_context["campaign_id"])
    assert campaigns.json()["results"][0]["growth_program_id"] == str(program.id)

    graduation = client.get(
        reverse(
            "growth-market-experiment-graduation-decision",
            kwargs={"experiment_id": program.source_experiment_id},
        ),
        query,
        **headers,
    )
    assert graduation.status_code == 200, graduation.json()
    decision = graduation.json()
    assert decision["decision"] == "PROMOTE"
    assert decision["reason_codes"] == ["GRADUATION_GATES_PASSED"]
    assert decision["evidence_summary"]["distinct_delivered_account_count"] == 6
    assert decision["evidence_summary"]["qualified_business_outcome_count"] == 2
    assert decision["evidence_ref_count"] > 0
    assert decision["policy_input_hash"].startswith("sha256:")
    assert decision["policy_output_hash"].startswith("sha256:")
    assert "business_outcomes" not in decision
    assert "evidence_refs" not in decision
    assert "result_refs" not in decision


def test_program_memory_and_program_reads_fail_closed_by_tenant_mode_and_scenario(
    program_read_context,
):
    client = program_read_context["client"]
    graph = program_read_context["graph"]
    program = program_read_context["program"]
    foreign_organization = program_read_context["foreign_organization"]
    headers = _headers(graph["organization"])
    query = _query(graph)

    foreign_detail = client.get(
        reverse(
            "growth-program-detail",
            kwargs={"growth_program_id": program.id},
        ),
        query,
        **_headers(foreign_organization),
    )
    assert foreign_detail.status_code == 404

    foreign_campaigns = client.get(
        reverse(
            "growth-program-campaigns",
            kwargs={"growth_program_id": program.id},
        ),
        query,
        **_headers(foreign_organization),
    )
    assert foreign_campaigns.status_code == 404

    wrong_scenario = {
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": str(uuid4()),
    }
    wrong_programs = client.get(reverse("growth-programs"), wrong_scenario, **headers)
    assert wrong_programs.status_code == 200
    assert wrong_programs.json()["count"] == 0

    wrong_detail = client.get(
        reverse("growth-program-detail", kwargs={"growth_program_id": program.id}),
        wrong_scenario,
        **headers,
    )
    assert wrong_detail.status_code == 404

    missing_scope = client.get(reverse("growth-programs"), {}, **headers)
    assert missing_scope.status_code == 400
    assert missing_scope.json()["code"] == "validation_error"

    memories = client.get(
        reverse("growth-team-memory"),
        {**query, "scope_type": "GROWTH_PROGRAM", "scope_id": str(program.id)},
        **headers,
    )
    assert memories.status_code == 200, memories.json()
    assert len(memories.json()) == 1
    memory = memories.json()[0]
    assert memory["id"] == str(MemoryRecord.objects.get(scope_id=program.id).id)
    assert memory["simulation"] is True
    assert memory["scenario_id"] == str(graph["scenario"].id)
    assert memory["content_hash"].startswith("sha256:")
    assert "structured_value" not in memory
    assert "business_outcome_ref" not in memory

    wrong_memories = client.get(reverse("growth-team-memory"), wrong_scenario, **headers)
    assert wrong_memories.status_code == 200
    assert wrong_memories.json() == []

    missing_memory_scope = client.get(reverse("growth-team-memory"), {}, **headers)
    assert missing_memory_scope.status_code == 400
    assert missing_memory_scope.json()["code"] == "validation_error"
