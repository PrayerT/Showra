from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Event
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import Membership, Organization, OrganizationRole, OrganizationType
from portfolio.models import (
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime import tasks
from team_runtime.explicit_live_research_dispatch import (
    ExplicitLiveResearchDispatchConflict,
    _claim_live_research_start_dispatch_v1,
    preflight_live_research_start_dispatch_v1,
)
from team_runtime.models import (
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from team_runtime.services import apply_supervisor_snapshot
from teams.live_shadow_services import LIVE_RESEARCH_TEAM_SCOPE_V2
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def control_context():
    user = get_user_model().objects.create_user(
        username="team-control-admin@example.com",
        email="team-control-admin@example.com",
        password="test-password",
    )
    organization = Organization.objects.create(
        name="Control supplier",
        slug="control-supplier",
    )
    other_organization = Organization.objects.create(
        name="Other control supplier",
        slug="other-control-supplier",
    )
    membership = Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.ORG_ADMIN,
    )
    Membership.objects.create(
        organization=other_organization,
        user=user,
        role=OrganizationRole.ORG_ADMIN,
    )
    client = APIClient()
    client.force_authenticate(user)
    return {
        "client": client,
        "user": user,
        "organization": organization,
        "other_organization": other_organization,
        "membership": membership,
    }


def _headers(organization: Organization, **extra):
    return {"HTTP_X_ORGANIZATION_ID": str(organization.id), **extra}


def _mandate_payload(**overrides):
    payload = {
        "execution_mode": ExecutionMode.DRY_RUN,
        "portfolio_scope": {"published_only": True},
        "allowed_regions": ["CN-JS"],
        "allowed_channels": ["CORPORATE_EMAIL"],
        "daily_delivery_limit": 10,
        "total_budget": "1000.00",
        "budget_period": "MANDATE",
        "max_followups": 1,
    }
    payload.update(overrides)
    return payload


def _create_mandate(client: APIClient, organization: Organization, **overrides):
    response = client.post(
        reverse("growth-mandates"),
        _mandate_payload(**overrides),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY=f"create-mandate-{uuid4()}",
        ),
    )
    assert response.status_code == 201, response.json()
    return response


def _live_research_mandate_payload():
    return _mandate_payload(
        execution_mode=ExecutionMode.LIVE,
        portfolio_scope=LIVE_RESEARCH_TEAM_SCOPE_V2,
        allowed_product_ids=[str(uuid4())],
        allowed_regions=["CN-JS"],
        blocked_regions=[],
        blocked_industries=[],
        allowed_account_types=["液压设备 OEM"],
        allowed_channels=[],
        daily_delivery_limit=0,
        total_budget="0.00",
        budget_period="RESEARCH_ONLY",
        max_followups=0,
        allowed_claim_policy={"outbound_claims": False},
        handoff_rules={"customer_contact": "BLOCK"},
        allow_auto_create_experiment=False,
        allow_auto_promote=False,
        max_active_experiments=0,
        max_active_programs=0,
        experiment_budget_cap="0.00",
        program_budget_cap="0.00",
    )


def _create_active_offline_scenario(organization: Organization) -> SimulationScenario:
    scenario = SimulationScenario(
        organization=organization,
        name="API offline replay scenario",
        version=1,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ScenarioExecutionProfile.OFFLINE_REPLAY,
        seed=11,
        portfolio_manifest_ref="fixture://api-offline/manifest.v1.json",
        portfolio_manifest_hash=f"sha256:{'3' * 64}",
        expected_product_count=1,
        provider_fixture_versions={"catalog": "offline-api-v1"},
        clock_origin=timezone.now(),
        content_hash=f"sha256:{'4' * 64}",
        status=SimulationScenarioStatus.ACTIVE,
        validated_at=timezone.now(),
    )
    SimulationScenario.objects.bulk_create([scenario])
    return scenario


def test_growth_api_rejects_non_supplier_organization(control_context):
    client = control_context["client"]
    user = control_context["user"]
    organization = Organization.objects.create(
        name="Platform organization",
        slug="platform-organization",
        type=OrganizationType.PLATFORM,
    )
    Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.ORG_ADMIN,
    )

    response = client.get(reverse("growth-mandates"), **_headers(organization))

    assert response.status_code == 403


def test_organization_context_scopes_lists_and_cross_tenant_resources_to_404(
    control_context,
):
    client = control_context["client"]
    organization = control_context["organization"]
    other_organization = control_context["other_organization"]

    missing_context = client.get(reverse("growth-mandates"))
    assert missing_context.status_code == 403
    assert missing_context.json()["code"] == "permission_denied"

    foreign_create = _create_mandate(client, other_organization)
    foreign_id = foreign_create.json()["id"]
    list_response = client.get(
        reverse("growth-mandates"),
        **_headers(organization),
    )
    assert list_response.status_code == 200
    assert list_response.json() == []

    requests = [
        ("get", "growth-mandate-detail", {}, {}),
        ("patch", "growth-mandate-detail", {"daily_delivery_limit": 5}, {"HTTP_IF_MATCH": '"1"'}),
        ("post", "growth-mandate-versions", {}, {}),
        ("post", "growth-mandate-activate", {}, {}),
        (
            "post",
            "growth-mandate-authorize-start",
            {},
            {"HTTP_IDEMPOTENCY_KEY": "foreign-authorize"},
        ),
        (
            "post",
            "growth-mandate-authorize-live-research",
            {},
            {"HTTP_IDEMPOTENCY_KEY": "foreign-authorize-live-research"},
        ),
        (
            "post",
            "growth-mandate-pause",
            {},
            {"HTTP_IDEMPOTENCY_KEY": "foreign-pause"},
        ),
        (
            "post",
            "growth-mandate-resume",
            {},
            {"HTTP_IDEMPOTENCY_KEY": "foreign-resume"},
        ),
        (
            "post",
            "growth-mandate-revoke",
            {},
            {"HTTP_IDEMPOTENCY_KEY": "foreign-revoke"},
        ),
    ]
    for method, route_name, data, extra_headers in requests:
        response = getattr(client, method)(
            reverse(route_name, kwargs={"mandate_id": foreign_id}),
            data,
            format="json",
            **_headers(organization, **extra_headers),
        )
        assert response.status_code == 404, (route_name, response.content)


def test_viewer_cannot_read_or_write_team_control_plane(
    control_context,
):
    client = control_context["client"]
    organization = control_context["organization"]
    membership = control_context["membership"]
    mandate_id = _create_mandate(client, organization).json()["id"]
    membership.role = OrganizationRole.VIEWER
    membership.save(update_fields=["role", "updated_at"])

    read_response = client.get(
        reverse("growth-mandate-detail", kwargs={"mandate_id": mandate_id}),
        **_headers(organization),
    )
    assert read_response.status_code == 403
    assert read_response.json()["code"] == "permission_denied"

    requests = [
        ("post", reverse("growth-mandates"), _mandate_payload(), {}),
        (
            "patch",
            reverse("growth-mandate-detail", kwargs={"mandate_id": mandate_id}),
            {"daily_delivery_limit": 5},
            {"HTTP_IF_MATCH": '"1"'},
        ),
        (
            "post",
            reverse("growth-mandate-versions", kwargs={"mandate_id": mandate_id}),
            {},
            {},
        ),
        (
            "post",
            reverse("growth-mandate-activate", kwargs={"mandate_id": mandate_id}),
            {},
            {},
        ),
        (
            "post",
            reverse("growth-mandate-authorize-start", kwargs={"mandate_id": mandate_id}),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-authorize"},
        ),
        (
            "post",
            reverse(
                "growth-mandate-authorize-live-research",
                kwargs={"mandate_id": mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-authorize-live-research"},
        ),
        (
            "post",
            reverse("growth-mandate-pause", kwargs={"mandate_id": mandate_id}),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-mandate-pause"},
        ),
        (
            "post",
            reverse("growth-mandate-resume", kwargs={"mandate_id": mandate_id}),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-mandate-resume"},
        ),
        (
            "post",
            reverse("growth-mandate-revoke", kwargs={"mandate_id": mandate_id}),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-mandate-revoke"},
        ),
        (
            "post",
            reverse("growth-current-team-start"),
            {"mandate_id": mandate_id},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-start"},
        ),
        (
            "post",
            reverse("growth-current-team-pause"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-pause"},
        ),
        (
            "post",
            reverse("growth-current-team-resume"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-resume"},
        ),
        (
            "post",
            reverse("growth-current-team-wake"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-wake"},
        ),
        (
            "post",
            reverse("growth-current-team-stop"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "viewer-stop"},
        ),
    ]
    for method, url, data, extra_headers in requests:
        response = getattr(client, method)(
            url,
            data,
            format="json",
            **_headers(organization, **extra_headers),
        )
        assert response.status_code == 403, (url, response.content)
        assert response.json()["code"] == "permission_denied"


def test_operator_can_pause_and_resume_but_cannot_run_admin_commands(control_context):
    client = control_context["client"]
    organization = control_context["organization"]
    membership = control_context["membership"]

    active_mandate_id = _create_mandate(client, organization).json()["id"]
    assert (
        client.post(
            reverse(
                "growth-mandate-activate",
                kwargs={"mandate_id": active_mandate_id},
            ),
            {},
            format="json",
            **_headers(
                organization,
                HTTP_IDEMPOTENCY_KEY="operator-setup-activate",
            ),
        ).status_code
        == 200
    )
    draft_mandate_id = _create_mandate(client, organization).json()["id"]
    start = client.post(
        reverse("growth-current-team-start"),
        {"mandate_id": active_mandate_id},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="admin-start-before-downgrade"),
    )
    assert start.status_code == 202, start.json()
    binding = RuntimeCommand.objects.get(id=start.json()["id"]).runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])

    membership.role = OrganizationRole.OPERATOR
    membership.save(update_fields=["role", "updated_at"])

    pause = client.post(
        reverse("growth-current-team-pause"),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="operator-team-pause"),
    )
    resume = client.post(
        reverse("growth-current-team-resume"),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="operator-team-resume"),
    )
    assert pause.status_code == 202, pause.json()
    assert pause.json()["command_type"] == RuntimeCommandType.PAUSE
    assert resume.status_code == 202, resume.json()
    assert resume.json()["command_type"] == RuntimeCommandType.RESUME

    admin_only_requests = [
        ("post", reverse("growth-mandates"), _mandate_payload(), {}),
        (
            "patch",
            reverse(
                "growth-mandate-detail",
                kwargs={"mandate_id": draft_mandate_id},
            ),
            {"daily_delivery_limit": 5},
            {"HTTP_IF_MATCH": '"2"'},
        ),
        (
            "post",
            reverse(
                "growth-mandate-versions",
                kwargs={"mandate_id": draft_mandate_id},
            ),
            {},
            {},
        ),
        (
            "post",
            reverse(
                "growth-mandate-activate",
                kwargs={"mandate_id": draft_mandate_id},
            ),
            {},
            {},
        ),
        (
            "post",
            reverse(
                "growth-mandate-authorize-start",
                kwargs={"mandate_id": draft_mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-authorize-start"},
        ),
        (
            "post",
            reverse(
                "growth-mandate-authorize-live-research",
                kwargs={"mandate_id": draft_mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-authorize-live-research"},
        ),
        (
            "post",
            reverse(
                "growth-mandate-pause",
                kwargs={"mandate_id": active_mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-mandate-pause"},
        ),
        (
            "post",
            reverse(
                "growth-mandate-resume",
                kwargs={"mandate_id": active_mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-mandate-resume"},
        ),
        (
            "post",
            reverse(
                "growth-mandate-revoke",
                kwargs={"mandate_id": active_mandate_id},
            ),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-mandate-revoke"},
        ),
        (
            "post",
            reverse("growth-current-team-start"),
            {"mandate_id": active_mandate_id},
            {"HTTP_IDEMPOTENCY_KEY": "operator-team-start"},
        ),
        (
            "post",
            reverse("growth-current-team-wake"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-team-wake"},
        ),
        (
            "post",
            reverse("growth-current-team-stop"),
            {},
            {"HTTP_IDEMPOTENCY_KEY": "operator-team-stop"},
        ),
    ]
    for method, url, data, extra_headers in admin_only_requests:
        response = getattr(client, method)(
            url,
            data,
            format="json",
            **_headers(organization, **extra_headers),
        )
        assert response.status_code == 403, (url, response.content)
        assert response.json()["code"] == "permission_denied"


def test_mandate_crud_etag_if_match_versions_and_activation(control_context):
    client = control_context["client"]
    organization = control_context["organization"]

    created = _create_mandate(client, organization)
    mandate_id = created.json()["id"]
    assert created["ETag"] == '"1"'
    assert created.json()["status"] == MandateStatus.DRAFT

    listed = client.get(reverse("growth-mandates"), **_headers(organization))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [mandate_id]

    detail_url = reverse("growth-mandate-detail", kwargs={"mandate_id": mandate_id})
    detail = client.get(detail_url, **_headers(organization))
    assert detail.status_code == 200
    assert detail["ETag"] == '"1"'

    missing_if_match = client.patch(
        detail_url,
        {"daily_delivery_limit": 5},
        format="json",
        **_headers(organization),
    )
    assert missing_if_match.status_code == 412
    assert missing_if_match.json()["code"] == "if_match_required"

    updated = client.patch(
        detail_url,
        {"daily_delivery_limit": 5},
        format="json",
        **_headers(organization, HTTP_IF_MATCH='W/"1"'),
    )
    assert updated.status_code == 200
    assert updated["ETag"] == '"2"'
    assert updated.json()["version"] == 2
    assert updated.json()["daily_delivery_limit"] == 5

    stale = client.patch(
        detail_url,
        {"daily_delivery_limit": 6},
        format="json",
        **_headers(organization, HTTP_IF_MATCH='"1"'),
    )
    assert stale.status_code == 412
    assert stale.json()["code"] == "mandate_version_mismatch"

    versioned = client.post(
        reverse("growth-mandate-versions", kwargs={"mandate_id": mandate_id}),
        {"daily_delivery_limit": 7},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="create-version-1"),
    )
    assert versioned.status_code == 201
    assert versioned["ETag"] == '"3"'
    assert versioned.json()["id"] != mandate_id
    assert versioned.json()["version"] == 3
    assert versioned.json()["supersedes_id"] == mandate_id
    assert versioned.json()["daily_delivery_limit"] == 7

    activated = client.post(
        reverse(
            "growth-mandate-activate",
            kwargs={"mandate_id": versioned.json()["id"]},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="activate-version-1"),
    )
    assert activated.status_code == 200
    assert activated.json()["status"] == MandateStatus.ACTIVE
    assert activated.json()["activated_by_id"] == control_context["user"].id


def test_mandate_post_mutations_require_and_replay_idempotency_keys(control_context):
    client = control_context["client"]
    organization = control_context["organization"]
    headers = _headers(organization)

    missing_create = client.post(
        reverse("growth-mandates"),
        _mandate_payload(),
        format="json",
        **headers,
    )
    assert missing_create.status_code == 400
    assert missing_create.json()["code"] == "idempotency_key_required"

    create_headers = _headers(
        organization,
        HTTP_IDEMPOTENCY_KEY="mandate-create-replay",
    )
    original = client.post(
        reverse("growth-mandates"),
        _mandate_payload(),
        format="json",
        **create_headers,
    )
    replay = client.post(
        reverse("growth-mandates"),
        _mandate_payload(),
        format="json",
        **create_headers,
    )
    assert original.status_code == replay.status_code == 201
    assert replay.json()["id"] == original.json()["id"]
    assert GrowthMandate.objects.filter(organization=organization).count() == 1

    reused = client.post(
        reverse("growth-mandates"),
        _mandate_payload(daily_delivery_limit=3),
        format="json",
        **create_headers,
    )
    assert reused.status_code == 409
    assert reused.json()["code"] == "idempotency_key_reused"

    mandate_id = original.json()["id"]
    version_url = reverse("growth-mandate-versions", kwargs={"mandate_id": mandate_id})
    missing_version = client.post(version_url, {}, format="json", **headers)
    assert missing_version.status_code == 400
    version_headers = _headers(
        organization,
        HTTP_IDEMPOTENCY_KEY="mandate-version-replay",
    )
    version = client.post(version_url, {}, format="json", **version_headers)
    version_replay = client.post(version_url, {}, format="json", **version_headers)
    assert version.status_code == version_replay.status_code == 201
    assert version_replay.json()["id"] == version.json()["id"]

    activate_url = reverse(
        "growth-mandate-activate",
        kwargs={"mandate_id": version.json()["id"]},
    )
    missing_activate = client.post(activate_url, {}, format="json", **headers)
    assert missing_activate.status_code == 400
    activate_headers = _headers(
        organization,
        HTTP_IDEMPOTENCY_KEY="mandate-activate-replay",
    )
    activated = client.post(activate_url, {}, format="json", **activate_headers)
    activated_replay = client.post(activate_url, {}, format="json", **activate_headers)
    assert activated.status_code == activated_replay.status_code == 200
    assert activated_replay.json()["id"] == activated.json()["id"]


def test_authorize_and_start_activates_draft_and_replays_duplicate_key(control_context):
    client = control_context["client"]
    organization = control_context["organization"]
    mandate_id = _create_mandate(client, organization).json()["id"]
    url = reverse(
        "growth-mandate-authorize-start",
        kwargs={"mandate_id": mandate_id},
    )

    missing_key = client.post(url, {}, format="json", **_headers(organization))
    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"

    original = client.post(
        url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-and-start-1"),
    )
    replay = client.post(
        url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-and-start-1"),
    )

    assert original.status_code == 202
    assert replay.status_code == 202
    assert original.json()["mandate"]["status"] == MandateStatus.ACTIVE
    assert original.json()["command"]["command_type"] == RuntimeCommandType.START
    assert replay.json()["command"]["id"] == original.json()["command"]["id"]
    assert RuntimeCommand.objects.filter(organization=organization).count() == 1
    assert TeamRun.objects.filter(organization=organization).count() == 1


def test_authorize_and_start_accepts_explicit_offline_replay_profile(control_context):
    client = control_context["client"]
    organization = control_context["organization"]
    mandate_id = _create_mandate(client, organization).json()["id"]
    scenario = _create_active_offline_scenario(organization)
    url = reverse(
        "growth-mandate-authorize-start",
        kwargs={"mandate_id": mandate_id},
    )

    missing_scenario = client.post(
        url,
        {"execution_profile": ExecutionProfile.OFFLINE_REPLAY},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="offline-missing-scenario"),
    )
    assert missing_scenario.status_code == 400

    started = client.post(
        url,
        {
            "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
            "scenario_id": str(scenario.id),
        },
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="offline-authorize-start"),
    )

    assert started.status_code == 202, started.json()
    assert started.json()["mandate"]["status"] == MandateStatus.ACTIVE
    command = RuntimeCommand.objects.get(id=started.json()["command"]["id"])
    assert command.runtime_binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY
    assert command.runtime_binding.scenario_id == scenario.id
    assert command.team_run_id is None
    assert TeamRun.objects.filter(organization=organization).count() == 0


def test_authorize_live_research_starts_agent_led_supervisor_and_replays(
    control_context,
):
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-live-research-mandate",
        ),
    )
    assert created.status_code == 201, created.json()
    url = reverse(
        "growth-mandate-authorize-live-research",
        kwargs={"mandate_id": created.json()["id"]},
    )
    headers = _headers(
        organization,
        HTTP_IDEMPOTENCY_KEY="authorize-live-research",
    )

    missing_key = client.post(url, {}, format="json", **_headers(organization))
    unexpected_field = client.post(
        url,
        {"runtime_binding_id": str(uuid4())},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="authorize-live-research-extra",
        ),
    )
    authorized = client.post(url, {}, format="json", **headers)
    replay = client.post(url, {}, format="json", **headers)

    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"
    assert unexpected_field.status_code == 400
    assert authorized.status_code == 202, authorized.json()
    assert replay.status_code == 200, replay.json()
    assert authorized.json()["mandate"]["status"] == MandateStatus.ACTIVE
    assert authorized.json()["mandate"]["daily_delivery_limit"] == 0
    assert authorized.json()["mandate"]["allowed_channels"] == []
    binding = authorized.json()["runtime_binding"]
    assert binding["id"] == replay.json()["runtime_binding"]["id"]
    assert binding["execution_mode"] == ExecutionMode.LIVE
    assert binding["execution_profile"] == ExecutionProfile.LIVE_SHADOW
    assert binding["simulation"] is False
    assert binding["observed_state"] == RuntimeObservedState.PROVISIONED
    assert binding["task_queue"] == "showra-growth-live-research-supervisor-v1"
    assert binding["workflow_id"].startswith("showra-growth-live-research-supervisor:")
    assert authorized.json()["runtime_lane"] == "AGENT_LED_LIVE_RESEARCH_V2"
    assert authorized.json()["team_run_ref"].startswith("team-run:")
    assert authorized.json()["command"]["id"] == replay.json()["command"]["id"]
    command = RuntimeCommand.objects.get(organization=organization)
    assert command.command_type == RuntimeCommandType.START
    assert command.payload["runtime_lane"] == "AGENT_LED_LIVE_RESEARCH_V2"
    supervisor_input = command.payload["live_research_supervisor_input"]
    assert supervisor_input["initial_run_input"]["team_run_id"] == authorized.json()["team_run_ref"]
    official_authority = supervisor_input["initial_run_input"][
        "official_public_document_fetch_authority"
    ]
    assert official_authority == LIVE_RESEARCH_TEAM_SCOPE_V2["official_public_document_fetch"]
    assert (
        len(supervisor_input["initial_run_input"]["official_public_document_fetch_authority_hash"])
        == 64
    )
    cycle_authority = supervisor_input["official_research_cycle_authority"]
    assert cycle_authority == LIVE_RESEARCH_TEAM_SCOPE_V2["official_research_cycle"]
    assert supervisor_input["initial_run_input"]["official_research_cycle_authority"] == (
        cycle_authority
    )
    assert len(supervisor_input["official_research_cycle_authority_hash"]) == 64
    assert len(supervisor_input["initial_run_input"]["role_work_items"]) == 9
    assert TeamRun.objects.filter(organization=organization).count() == 0

    outbox = RuntimeOutboxMessage.objects.get(command=command)
    prepared = tasks._claim_and_prepare(outbox.id)
    assert prepared is not None
    assert prepared.execution_profile == ExecutionProfile.LIVE_SHADOW
    assert prepared.workflow_id == binding["workflow_id"]
    assert prepared.live_research_supervisor_input is not None
    assert (
        prepared.live_research_supervisor_input.initial_run_input.team_run_id
        == (authorized.json()["team_run_ref"])
    )
    command.runtime_binding.refresh_from_db()
    assert command.runtime_binding.observed_state == RuntimeObservedState.STARTING


def test_explicit_live_research_start_dispatch_is_ref_only_and_check_only(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-explicit-start-mandate",
        ),
    )
    assert created.status_code == 201, created.json()
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="authorize-explicit-live-start",
        ),
    )
    assert authorized.status_code == 202, authorized.json()
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    outbox = command.outbox_messages.get()
    before = (
        command.status,
        outbox.status,
        outbox.attempt_count,
        outbox.leased_until,
    )

    preview = preflight_live_research_start_dispatch_v1(
        organization_id=organization.id,
        command_id=command.id,
    )
    output = StringIO()
    with CaptureQueriesContext(connection) as queries:
        call_command(
            "dispatch_live_research_start",
            organization_id=str(organization.id),
            command_id=str(command.id),
            check_only=True,
            stdout=output,
        )

    assert preview.state == "READY"
    assert preview.outbox_id == str(outbox.id)
    assert set(json.loads(output.getvalue())) == {"preflight"}
    assert not [
        query["sql"]
        for query in queries.captured_queries
        if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    command.refresh_from_db()
    outbox.refresh_from_db()
    assert before == (
        command.status,
        outbox.status,
        outbox.attempt_count,
        outbox.leased_until,
    )
    with pytest.raises(ExplicitLiveResearchDispatchConflict):
        preflight_live_research_start_dispatch_v1(
            organization_id=control_context["other_organization"].id,
            command_id=command.id,
        )
    with pytest.raises(CommandError):
        call_command(
            "dispatch_live_research_start",
            organization_id=str(organization.id),
            command_id=str(command.id),
        )


def test_explicit_live_research_start_execute_uses_only_resolved_outbox(
    control_context,
    monkeypatch,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-explicit-execute-mandate",
        ),
    )
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="authorize-explicit-execute-start",
        ),
    )
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    outbox = command.outbox_messages.get()
    captured: list[str] = []

    async def fake_dispatch(prepared):
        captured.append(str(prepared.outbox_id))
        return {"workflow_run_id": "explicit-start-run"}

    monkeypatch.setattr(
        "team_runtime.explicit_live_research_dispatch._dispatch_to_temporal",
        fake_dispatch,
    )
    output = StringIO()
    call_command(
        "dispatch_live_research_start",
        organization_id=str(organization.id),
        command_id=str(command.id),
        execute_approved_start=True,
        stdout=output,
    )

    assert captured == [str(outbox.id)]
    assert json.loads(output.getvalue())["dispatch"] == {
        "customer_side_effect_count": 0,
        "message_id": str(outbox.id),
        "provider_send_count": 0,
        "status": "DELIVERED",
        "temporal_start_count": 1,
        "third_party_write_count": 0,
        "workflow_run_id": "explicit-start-run",
    }
    command.refresh_from_db()
    outbox.refresh_from_db()
    assert command.status == RuntimeCommandStatus.DELIVERED
    assert outbox.status == OutboxStatus.DELIVERED

    async def unexpected_dispatch(_prepared):  # pragma: no cover - fail-fast guard
        raise AssertionError("delivered replay contacted Temporal")

    monkeypatch.setattr(
        "team_runtime.explicit_live_research_dispatch._dispatch_to_temporal",
        unexpected_dispatch,
    )
    replay_output = StringIO()
    call_command(
        "dispatch_live_research_start",
        organization_id=str(organization.id),
        command_id=str(command.id),
        execute_approved_start=True,
        stdout=replay_output,
    )
    assert json.loads(replay_output.getvalue())["dispatch"] == {
        "customer_side_effect_count": 0,
        "message_id": str(outbox.id),
        "provider_send_count": 0,
        "status": "ALREADY_DELIVERED",
        "temporal_start_count": 0,
        "third_party_write_count": 0,
        "workflow_run_id": "explicit-start-run",
    }


def test_explicit_live_research_start_rejects_committed_stop_after_preflight(
    control_context,
    monkeypatch,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="create-start-stop-race-mandate"),
    )
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-start-stop-race"),
    )
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    assert (
        preflight_live_research_start_dispatch_v1(
            organization_id=organization.id,
            command_id=command.id,
        ).state
        == "READY"
    )
    type(command.runtime_binding).objects.filter(pk=command.runtime_binding_id).update(
        desired_state=RuntimeDesiredState.STOPPED,
        last_domain_revision=command.domain_revision + 1,
    )

    async def unexpected_dispatch(_prepared):  # pragma: no cover - fail-fast guard
        raise AssertionError("STOP-first race contacted Temporal")

    monkeypatch.setattr(
        "team_runtime.explicit_live_research_dispatch._dispatch_to_temporal",
        unexpected_dispatch,
    )
    with pytest.raises(CommandError):
        call_command(
            "dispatch_live_research_start",
            organization_id=str(organization.id),
            command_id=str(command.id),
            execute_approved_start=True,
        )


def test_explicit_live_research_start_rejects_live_lease_and_payload_drift(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="create-start-drift-mandate"),
    )
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-start-drift"),
    )
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    outbox = command.outbox_messages.get()
    RuntimeOutboxMessage.objects.filter(pk=outbox.id).update(
        status=OutboxStatus.DISPATCHING,
        leased_until=timezone.now() + timedelta(minutes=1),
    )
    with pytest.raises(ExplicitLiveResearchDispatchConflict):
        preflight_live_research_start_dispatch_v1(
            organization_id=organization.id,
            command_id=command.id,
        )

    RuntimeOutboxMessage.objects.filter(pk=outbox.id).update(
        status=OutboxStatus.PENDING,
        leased_until=None,
    )
    payload = dict(command.payload)
    payload.pop("runtime_lane")
    RuntimeCommand.objects.filter(pk=command.id).update(payload=payload)
    with pytest.raises(ExplicitLiveResearchDispatchConflict):
        preflight_live_research_start_dispatch_v1(
            organization_id=organization.id,
            command_id=command.id,
        )


def test_explicit_live_research_start_temporal_failure_is_not_reported_as_success(
    control_context,
    monkeypatch,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="create-start-failure-mandate"),
    )
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-start-failure"),
    )
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    outbox = command.outbox_messages.get()

    async def failed_dispatch(_prepared):
        raise RuntimeError("synthetic Temporal failure")

    monkeypatch.setattr(
        "team_runtime.explicit_live_research_dispatch._dispatch_to_temporal",
        failed_dispatch,
    )
    with pytest.raises(CommandError):
        call_command(
            "dispatch_live_research_start",
            organization_id=str(organization.id),
            command_id=str(command.id),
            execute_approved_start=True,
        )

    command.refresh_from_db()
    outbox.refresh_from_db()
    assert command.status == RuntimeCommandStatus.OUTBOXED
    assert outbox.status == OutboxStatus.FAILED
    assert outbox.attempt_count == 1
    assert outbox.leased_until is None


@pytest.mark.django_db(transaction=True)
def test_explicit_live_research_start_lock_order_does_not_deadlock_control_plane(
    control_context,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row-lock regression")
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="create-start-lock-order-mandate"),
    )
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="authorize-start-lock-order"),
    )
    command = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    binding_id = command.runtime_binding_id
    team_id = command.team_id
    exact_has_binding = Event()
    control_has_team = Event()

    def exact_claim():
        close_old_connections()
        thread_connection = connection
        signalled = False

        def coordinate_binding_lock(execute, sql, params, many, context):
            nonlocal signalled
            result = execute(sql, params, many, context)
            normalized = " ".join(sql.upper().split())
            if (
                not signalled
                and "TEAM_RUNTIME_TEAMRUNTIMEBINDING" in normalized
                and "FOR UPDATE" in normalized
            ):
                signalled = True
                exact_has_binding.set()
                assert control_has_team.wait(5), "control path did not acquire the team lock"
            return result

        try:
            with thread_connection.execute_wrapper(coordinate_binding_lock):
                return _claim_live_research_start_dispatch_v1(
                    organization_id=organization.id,
                    command_id=command.id,
                )
        finally:
            close_old_connections()

    def control_lock_order() -> None:
        close_old_connections()
        try:
            assert exact_has_binding.wait(5), "exact path did not acquire the binding lock"
            with transaction.atomic():
                CompanyGrowthTeam.objects.select_for_update().get(pk=team_id)
                control_has_team.set()
                TeamRuntimeBinding.objects.select_for_update().get(pk=binding_id)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        exact_future = executor.submit(exact_claim)
        control_future = executor.submit(control_lock_order)
        preview, prepared = exact_future.result(timeout=10)
        control_future.result(timeout=10)

    assert preview.state == "READY"
    assert prepared is not None
    assert str(prepared.outbox_id) == preview.outbox_id


def test_live_research_start_replays_legacy_one_shot_payload_without_cycle_authority(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = _create_mandate(client, organization, **_live_research_mandate_payload())
    url = reverse(
        "growth-mandate-authorize-live-research",
        kwargs={"mandate_id": created.json()["id"]},
    )
    headers = _headers(
        organization,
        HTTP_IDEMPOTENCY_KEY="legacy-one-shot-start-replay",
    )
    first = client.post(url, {}, format="json", **headers)
    assert first.status_code == 202, first.json()

    command = RuntimeCommand.objects.get(id=first.json()["command"]["id"])
    payload = dict(command.payload)
    supervisor = dict(payload["live_research_supervisor_input"])
    initial = dict(supervisor["initial_run_input"])
    supervisor.pop("official_research_cycle_authority")
    supervisor.pop("official_research_cycle_authority_hash")
    initial.pop("official_research_cycle_authority")
    initial.pop("official_research_cycle_authority_hash")
    supervisor["initial_run_input"] = initial
    payload["live_research_supervisor_input"] = supervisor
    command.payload = payload
    command.save(update_fields=["payload", "updated_at"])

    replay = client.post(url, {}, format="json", **headers)

    assert replay.status_code == 200, replay.json()
    assert replay.json()["command"]["id"] == str(command.id)
    assert replay.json()["runtime_binding"]["id"] == first.json()["runtime_binding"]["id"]


def test_cycle_mandate_cutover_requires_applied_stop_then_starts_new_epoch_atomically(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = _create_mandate(client, organization, **_live_research_mandate_payload())
    initial_url = reverse(
        "growth-mandate-authorize-live-research",
        kwargs={"mandate_id": created.json()["id"]},
    )
    initial = client.post(
        initial_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-initial-start"),
    )
    assert initial.status_code == 202, initial.json()
    old_command = RuntimeCommand.objects.get(id=initial.json()["command"]["id"])
    old_binding = old_command.runtime_binding

    start_outbox = RuntimeOutboxMessage.objects.get(command=old_command)
    prepared_start = tasks._claim_and_prepare(start_outbox.id)
    assert prepared_start is not None
    tasks._record_dispatch_success(
        prepared_start,
        {"workflow_run_id": "cycle-cutover-old-run"},
    )
    old_binding.refresh_from_db()
    apply_supervisor_snapshot(
        binding_id=old_binding.id,
        snapshot={
            "organization_id": str(old_binding.organization_id),
            "team_id": str(old_binding.team_id),
            "runtime_binding_id": str(old_binding.id),
            "activation_epoch": old_binding.activation_epoch,
            "binding_generation": old_binding.generation,
            "last_applied_revision": old_binding.last_domain_revision,
            "causal_ordering_enabled": True,
            "status": RuntimeObservedState.RUNNING,
            "workflow_run_id": "cycle-cutover-old-run",
        },
    )

    version = client.post(
        reverse(
            "growth-mandate-versions",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {"portfolio_scope": LIVE_RESEARCH_TEAM_SCOPE_V2},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-version"),
    )
    assert version.status_code == 201, version.json()
    next_url = reverse(
        "growth-mandate-authorize-live-research",
        kwargs={"mandate_id": version.json()["id"]},
    )
    premature = client.post(
        next_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-final-start"),
    )
    assert premature.status_code == 409
    assert premature.json()["code"] == "live_research_cycle_cutover_runtime_stop_required"

    stopped = client.post(
        reverse("growth-current-team-stop"),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-stop"),
    )
    assert stopped.status_code == 202, stopped.json()
    stop_command = RuntimeCommand.objects.get(id=stopped.json()["id"])
    stop_outbox = RuntimeOutboxMessage.objects.get(command=stop_command)
    prepared_stop = tasks._claim_and_prepare(stop_outbox.id)
    assert prepared_stop is not None
    tasks._record_dispatch_success(
        prepared_stop,
        {"workflow_run_id": "cycle-cutover-old-run"},
    )
    old_binding.refresh_from_db()
    apply_supervisor_snapshot(
        binding_id=old_binding.id,
        snapshot={
            "organization_id": str(old_binding.organization_id),
            "team_id": str(old_binding.team_id),
            "runtime_binding_id": str(old_binding.id),
            "activation_epoch": old_binding.activation_epoch,
            "binding_generation": old_binding.generation,
            "last_applied_revision": old_binding.last_domain_revision,
            "causal_ordering_enabled": True,
            "status": RuntimeObservedState.STOPPED,
            "workflow_run_id": "cycle-cutover-old-run",
        },
    )
    stop_command.refresh_from_db()
    assert stop_command.status == "APPLIED"

    finalized = client.post(
        next_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-final-start"),
    )
    replay = client.post(
        next_url,
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="cycle-cutover-final-start"),
    )

    assert finalized.status_code == 202, finalized.json()
    assert replay.status_code == 200, replay.json()
    old_mandate = GrowthMandate.objects.get(id=created.json()["id"])
    new_mandate = GrowthMandate.objects.get(id=version.json()["id"])
    old_binding.refresh_from_db()
    new_binding = RuntimeCommand.objects.get(id=finalized.json()["command"]["id"]).runtime_binding
    assert old_mandate.status == MandateStatus.SUPERSEDED
    assert new_mandate.status == MandateStatus.ACTIVE
    assert old_binding.observed_state == RuntimeObservedState.STOPPED
    assert new_binding.activation_epoch == old_binding.activation_epoch + 1
    assert new_binding.mandate_id == new_mandate.id
    assert (
        GrowthMandate.objects.filter(
            organization=organization,
            execution_mode=ExecutionMode.LIVE,
            status=MandateStatus.ACTIVE,
        ).count()
        == 1
    )


def test_agent_led_degraded_runtime_can_issue_distinct_recovery_wakes(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-live-research-recovery-mandate",
        ),
    )
    assert created.status_code == 201, created.json()
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="authorize-live-research-recovery",
        ),
    )
    assert authorized.status_code == 202, authorized.json()

    start = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    binding = start.runtime_binding
    binding.observed_state = RuntimeObservedState.DEGRADED
    binding.save(update_fields=["observed_state", "updated_at"])
    team = binding.team
    mismatched_projection = client.post(
        reverse("growth-current-team-wake"),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="recover-live-research-before-degraded-projection",
        ),
    )
    assert mismatched_projection.status_code == 409
    assert mismatched_projection.json()["code"] == "live_research_recovery_projection_mismatch"
    team.status = TeamStatus.DEGRADED
    team.degraded_reason = "TEMPORAL_SUPERVISOR_DEGRADED"
    team.save(update_fields=["status", "degraded_reason", "updated_at"])
    assert TeamRun.objects.filter(runtime_binding=binding).count() == 0

    recoveries = []
    for key in ("recover-live-research-1", "recover-live-research-2"):
        response = client.post(
            reverse("growth-current-team-wake"),
            {},
            format="json",
            **_headers(organization, HTTP_IDEMPOTENCY_KEY=key),
        )
        assert response.status_code == 202, response.json()
        command = RuntimeCommand.objects.get(id=response.json()["id"])
        run_input = command.payload["live_research_run_input"]
        run_id = run_input["team_run_id"]
        assert command.runtime_binding_id == binding.id
        assert command.command_type == RuntimeCommandType.WAKE
        assert command.expected_state == "WAKE_ACCEPTED"
        assert command.team_run_id is None
        assert command.payload["runtime_lane"] == "AGENT_LED_LIVE_RESEARCH_V2"
        assert command.payload["wake_ref"] == (f"manual-wake:{run_id.removeprefix('team-run:')}")
        assert command.payload["recovery_fence"] == {
            "schema_version": "showra.growth.live-research-recovery-wake-fence.v1",
            "organization_id": f"organization:{organization.id}",
            "team_id": f"company-growth-team:{binding.team_id}",
            "runtime_binding_id": f"runtime-binding:{binding.id}",
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "domain_revision": command.domain_revision,
            "team_run_id": run_id,
            "wake_ref": command.payload["wake_ref"],
            "source_observed_state": RuntimeObservedState.DEGRADED,
        }
        assert len(run_input["role_work_items"]) == 9
        team.refresh_from_db()
        assert team.status == TeamStatus.DEGRADED
        assert team.degraded_reason == "TEMPORAL_SUPERVISOR_DEGRADED"
        recoveries.append(command)

        if len(recoveries) == 1:
            pending = client.post(
                reverse("growth-current-team-wake"),
                {},
                format="json",
                **_headers(
                    organization,
                    HTTP_IDEMPOTENCY_KEY="recover-live-research-still-pending",
                ),
            )
            assert pending.status_code == 409
            assert pending.json()["code"] == "live_research_auto_round_pending"
            # Model the durable root having accepted this WAKE before its
            # ProductTruth child failed.  That failure can occur before the
            # integrated TeamRun row is created, so DEGRADED + APPLIED must
            # release recovery backpressure for a distinct subsequent WAKE.
            command.status = "DELIVERED"
            command.delivered_at = timezone.now()
            command.save(
                update_fields=["status", "delivered_at", "updated_at"],
            )
            binding.refresh_from_db()
            apply_supervisor_snapshot(
                binding_id=binding.id,
                snapshot={
                    "organization_id": str(binding.organization_id),
                    "team_id": str(binding.team_id),
                    "runtime_binding_id": str(binding.id),
                    "activation_epoch": binding.activation_epoch,
                    "binding_generation": binding.generation,
                    "last_applied_revision": binding.last_domain_revision,
                    "causal_ordering_enabled": True,
                    "status": RuntimeObservedState.DEGRADED,
                    "workflow_run_id": "failed-recovery-run-1",
                },
            )
            command.refresh_from_db()
            assert command.status == "APPLIED"
            team.refresh_from_db()
            assert team.status == TeamStatus.DEGRADED

    assert recoveries[0].domain_revision == 2
    assert recoveries[1].domain_revision == 3
    assert recoveries[0].payload["wake_ref"] != recoveries[1].payload["wake_ref"]
    assert (
        recoveries[0].payload["live_research_run_input"]["team_run_id"]
        != recoveries[1].payload["live_research_run_input"]["team_run_id"]
    )
    binding.refresh_from_db()
    assert binding.last_domain_revision == 3
    assert binding.observed_state == RuntimeObservedState.DEGRADED
    team.refresh_from_db()
    assert team.status == TeamStatus.DEGRADED
    assert team.degraded_reason == "TEMPORAL_SUPERVISOR_DEGRADED"
    assert TeamRun.objects.filter(runtime_binding=binding).count() == 0

    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot={
            "organization_id": str(binding.organization_id),
            "team_id": str(binding.team_id),
            "runtime_binding_id": str(binding.id),
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "last_applied_revision": binding.last_domain_revision,
            "causal_ordering_enabled": True,
            "status": RuntimeObservedState.RUNNING,
            "workflow_run_id": "successful-recovery-run-2",
        },
    )
    binding.refresh_from_db()
    team.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.RUNNING
    assert team.status == TeamStatus.ACTIVE
    assert team.degraded_reason == ""


def test_degraded_legacy_live_shadow_runtime_cannot_use_agent_led_recovery_wake(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    created = client.post(
        reverse("growth-mandates"),
        _live_research_mandate_payload(),
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-legacy-recovery-mandate",
        ),
    )
    assert created.status_code == 201, created.json()
    authorized = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="authorize-legacy-recovery-mandate",
        ),
    )
    assert authorized.status_code == 202, authorized.json()

    start = RuntimeCommand.objects.get(id=authorized.json()["command"]["id"])
    binding = start.runtime_binding
    binding.observed_state = RuntimeObservedState.DEGRADED
    binding.task_queue = "showra-growth-live-shadow-workflow-v1"
    binding.save(update_fields=["observed_state", "task_queue", "updated_at"])
    team = binding.team
    team.status = TeamStatus.DEGRADED
    team.save(update_fields=["status", "updated_at"])

    rejected = client.post(
        reverse("growth-current-team-wake"),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="reject-legacy-degraded-recovery",
        ),
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == "growth_team_not_running"
    assert not RuntimeCommand.objects.filter(
        runtime_binding=binding,
        command_type=RuntimeCommandType.WAKE,
    ).exists()
    team.refresh_from_db()
    assert team.status == TeamStatus.DEGRADED


def test_agent_led_authorization_rejects_legacy_source_fetch_false_scope(
    control_context,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    legacy_payload = _live_research_mandate_payload()
    legacy_payload["portfolio_scope"] = {
        "research_only": True,
        "customer_side_effects": False,
        "source_fetch": False,
        "page_publish": False,
    }
    created = client.post(
        reverse("growth-mandates"),
        legacy_payload,
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="create-legacy-live-research-mandate",
        ),
    )
    assert created.status_code == 201, created.json()

    rejected = client.post(
        reverse(
            "growth-mandate-authorize-live-research",
            kwargs={"mandate_id": created.json()["id"]},
        ),
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="reject-legacy-live-research-mandate",
        ),
    )

    assert rejected.status_code == 409
    assert rejected.json()["code"] == "live_shadow_research_mandate_shape_invalid"


def test_start_pause_resume_wake_stop_and_runtime_read_endpoints(control_context):
    client = control_context["client"]
    organization = control_context["organization"]
    mandate_id = _create_mandate(client, organization).json()["id"]
    activate_url = reverse(
        "growth-mandate-activate",
        kwargs={"mandate_id": mandate_id},
    )
    assert (
        client.post(
            activate_url,
            {},
            format="json",
            **_headers(organization, HTTP_IDEMPOTENCY_KEY="activate-runtime-1"),
        ).status_code
        == 200
    )

    start_url = reverse("growth-current-team-start")
    start_payload = {"mandate_id": mandate_id}
    missing_key = client.post(
        start_url,
        start_payload,
        format="json",
        **_headers(organization),
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"

    start = client.post(
        start_url,
        start_payload,
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="team-start-1"),
    )
    replay = client.post(
        start_url,
        start_payload,
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="team-start-1"),
    )
    assert start.status_code == 202
    assert replay.status_code == 202
    assert replay.json()["id"] == start.json()["id"]
    assert start.json()["command_type"] == RuntimeCommandType.START

    runtime = client.get(
        reverse("growth-current-team-runtime"),
        **_headers(organization),
    )
    current = client.get(
        reverse("growth-current-team"),
        **_headers(organization),
    )
    assert current.status_code == 200
    assert runtime.status_code == 200
    assert runtime.json()["team"]["id"] == current.json()["id"]
    assert runtime.json()["runtime_binding"]["id"] == start.json()["runtime_binding_id"]

    missing_control_key = client.post(
        reverse("growth-current-team-pause"),
        {},
        format="json",
        **_headers(organization),
    )
    assert missing_control_key.status_code == 400
    assert missing_control_key.json()["code"] == "idempotency_key_required"

    binding = RuntimeCommand.objects.get(id=start.json()["id"]).runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    initial_run = TeamRun.objects.get(id=start.json()["team_run_id"])
    initial_run.status = TeamRunStatus.COMPLETED
    initial_run.completed_at = timezone.now()
    initial_run.save(update_fields=["status", "completed_at", "updated_at"])

    commands = {RuntimeCommandType.START: start.json()}
    for command_type, route_name, key in [
        (RuntimeCommandType.PAUSE, "growth-current-team-pause", "team-pause-1"),
        (RuntimeCommandType.RESUME, "growth-current-team-resume", "team-resume-1"),
        (RuntimeCommandType.WAKE, "growth-current-team-wake", "team-wake-1"),
        (RuntimeCommandType.STOP, "growth-current-team-stop", "team-stop-1"),
    ]:
        response = client.post(
            reverse(route_name),
            {},
            format="json",
            **_headers(organization, HTTP_IDEMPOTENCY_KEY=key),
        )
        assert response.status_code == 202, response.json()
        assert response.json()["command_type"] == command_type
        commands[command_type] = response.json()

    pause_replay = client.post(
        reverse("growth-current-team-pause"),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="team-pause-1"),
    )
    assert pause_replay.status_code == 202
    assert pause_replay.json()["id"] == commands[RuntimeCommandType.PAUSE]["id"]

    reused_key = client.post(
        reverse("growth-current-team-resume"),
        {},
        format="json",
        **_headers(organization, HTTP_IDEMPOTENCY_KEY="team-pause-1"),
    )
    assert reused_key.status_code == 409
    assert reused_key.json()["code"] == "idempotency_key_reused"

    timeline = client.get(
        reverse("growth-current-team-timeline"),
        **_headers(organization),
    )
    assert timeline.status_code == 200
    assert timeline.json()["team"]["id"] == current.json()["id"]
    assert len(timeline.json()["commands"]) == 5
    assert {item["command_type"] for item in timeline.json()["commands"]} == set(commands)
    assert timeline.json()["team_runs"]
    assert timeline.json()["events"]

    assert RuntimeCommand.objects.filter(organization=organization).count() == 5
    assert (
        RuntimeOutboxMessage.objects.filter(
            organization=organization,
            status=OutboxStatus.PENDING,
        ).count()
        == 5
    )
    assert GrowthMandate.objects.get(id=mandate_id).status == MandateStatus.ACTIVE


@pytest.mark.django_db(transaction=True)
def test_wake_returns_accepted_when_post_commit_broker_enqueue_fails(
    control_context,
    settings,
    monkeypatch,
    caplog,
) -> None:
    client = control_context["client"]
    organization = control_context["organization"]
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    mandate_id = _create_mandate(client, organization).json()["id"]
    activate_url = reverse(
        "growth-mandate-activate",
        kwargs={"mandate_id": mandate_id},
    )
    activated = client.post(
        activate_url,
        {},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="activate-runtime-broker-failure",
        ),
    )
    assert activated.status_code == 200, activated.json()

    started = client.post(
        reverse("growth-current-team-start"),
        {"mandate_id": mandate_id},
        format="json",
        **_headers(
            organization,
            HTTP_IDEMPOTENCY_KEY="start-runtime-broker-failure",
        ),
    )
    assert started.status_code == 202, started.json()
    start_command = RuntimeCommand.objects.get(id=started.json()["id"])
    binding = start_command.runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    initial_run = start_command.team_run
    assert initial_run is not None
    initial_run.status = TeamRunStatus.COMPLETED
    initial_run.completed_at = timezone.now()
    initial_run.save(update_fields=["status", "completed_at", "updated_at"])

    settings.GROWTH_RUNTIME_AUTODISPATCH = True

    def fail_enqueue(_outbox_id: str) -> None:
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        tasks.dispatch_runtime_outbox_message,
        "delay",
        fail_enqueue,
    )
    with caplog.at_level(logging.ERROR, logger="teams.services"):
        response = client.post(
            reverse("growth-current-team-wake"),
            {},
            format="json",
            **_headers(
                organization,
                HTTP_IDEMPOTENCY_KEY="wake-runtime-broker-failure",
            ),
        )

    assert response.status_code == 202, response.json()
    command = RuntimeCommand.objects.get(id=response.json()["id"])
    outbox = RuntimeOutboxMessage.objects.get(command=command)
    assert command.status == RuntimeCommandStatus.OUTBOXED
    assert outbox.status == OutboxStatus.PENDING
    assert outbox.attempt_count == 0
    assert outbox.last_error == ""
    assert any(
        record.exc_info is not None and str(outbox.id) in record.getMessage()
        for record in caplog.records
    )
