from __future__ import annotations

from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import Membership, Organization, OrganizationRole, OrganizationType
from portfolio.models import (
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandType,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
)
from teams.live_shadow_services import LIVE_SHADOW_RESEARCH_SCOPE
from teams.models import ExecutionMode, GrowthMandate, MandateStatus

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
        portfolio_scope=dict(LIVE_SHADOW_RESEARCH_SCOPE),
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


def test_authorize_live_research_provisions_only_zero_effect_binding_and_replays(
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
    assert authorized.status_code == 201, authorized.json()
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
    assert RuntimeCommand.objects.filter(organization=organization).count() == 0
    assert TeamRun.objects.filter(organization=organization).count() == 0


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
