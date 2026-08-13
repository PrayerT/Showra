from datetime import timedelta

import pytest
from django.utils import timezone

from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_document_scope_v1,
)
from organizations.models import Organization
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.selectors import (
    get_current_mandate,
    get_current_team,
    get_mandate,
    get_team,
    list_mandates,
)
from teams.serializers import (
    CompanyGrowthTeamCreateSerializer,
    CompanyGrowthTeamReadSerializer,
    CompanyGrowthTeamUpdateSerializer,
    GrowthMandateCreateSerializer,
    GrowthMandateReadSerializer,
    GrowthMandateUpdateSerializer,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def organizations():
    first = Organization.objects.create(name="First supplier", slug="first-team-selectors")
    second = Organization.objects.create(name="Second supplier", slug="second-team-selectors")
    return first, second


@pytest.fixture
def teams(organizations):
    first_org, second_org = organizations
    first = CompanyGrowthTeam.objects.create(
        organization=first_org,
        status=TeamStatus.READY,
        agent_roster_version="roster-v1",
    )
    second = CompanyGrowthTeam.objects.create(
        organization=second_org,
        status=TeamStatus.READY,
        agent_roster_version="roster-v1",
    )
    return first, second


def create_mandate(*, team, status=MandateStatus.DRAFT, version=1):
    return GrowthMandate.objects.create(
        organization=team.organization,
        company_growth_team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        budget_period="MANDATE",
        status=status,
        version=version,
        activated_at=timezone.now() if status != MandateStatus.DRAFT else None,
    )


@pytest.mark.parametrize(
    "forbidden_field",
    [
        "organization",
        "organization_id",
        "status",
        "version",
        "active_runtime_binding_id",
        "last_team_run_id",
    ],
)
def test_team_write_serializers_reject_server_owned_fields(forbidden_field):
    create_serializer = CompanyGrowthTeamCreateSerializer(
        data={"agent_roster_version": "roster-v1", forbidden_field: "injected"}
    )
    update_serializer = CompanyGrowthTeamUpdateSerializer(
        data={"agent_roster_version": "roster-v2", forbidden_field: "injected"}
    )

    assert not create_serializer.is_valid()
    assert forbidden_field in create_serializer.errors
    assert not update_serializer.is_valid()
    assert forbidden_field in update_serializer.errors


@pytest.mark.parametrize(
    "forbidden_field",
    [
        "organization",
        "organization_id",
        "company_growth_team",
        "company_growth_team_id",
        "correlation_id",
        "status",
        "version",
        "supersedes_id",
        "activated_by",
        "activated_by_id",
        "activated_at",
    ],
)
def test_mandate_write_serializers_reject_server_owned_fields(forbidden_field):
    serializer = GrowthMandateCreateSerializer(
        data={
            "execution_mode": ExecutionMode.DRY_RUN,
            "budget_period": "MANDATE",
            forbidden_field: "injected",
        }
    )

    assert not serializer.is_valid()
    assert forbidden_field in serializer.errors


def test_mandate_create_serializer_accepts_only_business_configuration():
    serializer = GrowthMandateCreateSerializer(
        data={
            "execution_mode": ExecutionMode.DRY_RUN,
            "portfolio_scope": {"published_only": True},
            "allowed_regions": ["CN-JS"],
            "allowed_channels": ["CORPORATE_EMAIL"],
            "daily_delivery_limit": 10,
            "total_budget": "1000.00",
            "budget_period": "MANDATE",
            "max_followups": 1,
            "allow_auto_create_experiment": True,
            "allow_auto_promote": False,
        }
    )

    assert serializer.is_valid(), serializer.errors
    assert set(serializer.validated_data) == {
        "execution_mode",
        "portfolio_scope",
        "allowed_regions",
        "allowed_channels",
        "daily_delivery_limit",
        "total_budget",
        "budget_period",
        "max_followups",
        "allow_auto_create_experiment",
        "allow_auto_promote",
    }


def test_mandate_serializer_accepts_only_closed_official_document_scope() -> None:
    scope = build_live_research_official_document_scope_v1()
    serializer = GrowthMandateCreateSerializer(
        data={
            "execution_mode": ExecutionMode.LIVE,
            "portfolio_scope": scope,
            "budget_period": "RESEARCH_ONLY",
        }
    )
    assert serializer.is_valid(), serializer.errors

    widened = build_live_research_official_document_scope_v1()
    widened["official_public_document_fetch"]["extra"] = False
    invalid = GrowthMandateCreateSerializer(
        data={
            "execution_mode": ExecutionMode.LIVE,
            "portfolio_scope": widened,
            "budget_period": "RESEARCH_ONLY",
        }
    )
    assert not invalid.is_valid()
    assert "portfolio_scope" in invalid.errors


def test_mandate_update_serializer_is_partial_and_validates_expiry(teams):
    mandate = create_mandate(team=teams[0])
    serializer = GrowthMandateUpdateSerializer(
        mandate,
        data={"expires_at": mandate.effective_from - timedelta(seconds=1)},
    )

    assert not serializer.is_valid()
    assert "expires_at" in serializer.errors

    valid_serializer = GrowthMandateUpdateSerializer(data={"daily_delivery_limit": 5})
    assert valid_serializer.is_valid(), valid_serializer.errors


def test_read_serializers_expose_server_owned_fields_without_making_them_writable(teams):
    team = teams[0]
    mandate = create_mandate(team=team)

    team_data = CompanyGrowthTeamReadSerializer(team).data
    mandate_data = GrowthMandateReadSerializer(mandate).data

    assert team_data["organization_id"] == str(team.organization_id)
    assert team_data["status"] == TeamStatus.READY
    assert team_data["version"] == 1
    assert mandate_data["organization_id"] == str(team.organization_id)
    assert mandate_data["company_growth_team_id"] == str(team.id)
    assert mandate_data["correlation_id"] == str(mandate.correlation_id)
    assert mandate_data["status"] == MandateStatus.DRAFT


def test_team_selectors_never_cross_organization_scope(organizations, teams):
    first_org, second_org = organizations
    first_team, second_team = teams

    assert get_current_team(organization_id=first_org.id) == first_team
    assert get_current_team(organization_id=second_org.id) == second_team
    assert get_team(organization_id=first_org.id, team_id=first_team.id) == first_team
    with pytest.raises(CompanyGrowthTeam.DoesNotExist):
        get_team(organization_id=first_org.id, team_id=second_team.id)


def test_mandate_selectors_never_cross_organization_scope(organizations, teams):
    first_org, second_org = organizations
    first_team, second_team = teams
    first_mandate = create_mandate(team=first_team, status=MandateStatus.ACTIVE)
    second_mandate = create_mandate(team=second_team, status=MandateStatus.ACTIVE)

    assert list(list_mandates(organization_id=first_org.id)) == [first_mandate]
    assert (
        get_mandate(
            organization_id=first_org.id,
            mandate_id=first_mandate.id,
        )
        == first_mandate
    )
    assert (
        get_current_mandate(
            organization_id=first_org.id,
            execution_mode=ExecutionMode.DRY_RUN,
        )
        == first_mandate
    )
    with pytest.raises(GrowthMandate.DoesNotExist):
        get_mandate(organization_id=first_org.id, mandate_id=second_mandate.id)


def test_selectors_require_organization_as_keyword(organizations):
    with pytest.raises(TypeError):
        get_current_team(organizations[0].id)  # type: ignore[misc]
