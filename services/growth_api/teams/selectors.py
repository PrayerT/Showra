from uuid import UUID

from django.db.models import QuerySet

from .models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

OrganizationId = UUID | str


def get_current_team(*, organization_id: OrganizationId) -> CompanyGrowthTeam | None:
    return (
        CompanyGrowthTeam.objects.filter(organization_id=organization_id)
        .exclude(status=TeamStatus.RETIRED)
        .select_related("active_runtime_binding", "last_team_run")
        .order_by("-created_at")
        .first()
    )


def get_team(*, organization_id: OrganizationId, team_id: UUID | str) -> CompanyGrowthTeam:
    return CompanyGrowthTeam.objects.select_related(
        "active_runtime_binding",
        "last_team_run",
    ).get(organization_id=organization_id, id=team_id)


def list_mandates(
    *,
    organization_id: OrganizationId,
    team_id: UUID | str | None = None,
    execution_mode: str | None = None,
    status: str | None = None,
) -> QuerySet[GrowthMandate]:
    queryset = GrowthMandate.objects.filter(organization_id=organization_id).select_related(
        "company_growth_team",
        "supersedes",
        "activated_by",
    )
    if team_id is not None:
        queryset = queryset.filter(company_growth_team_id=team_id)
    if execution_mode is not None:
        queryset = queryset.filter(execution_mode=execution_mode)
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-created_at", "-version")


def get_mandate(*, organization_id: OrganizationId, mandate_id: UUID | str) -> GrowthMandate:
    return list_mandates(organization_id=organization_id).get(id=mandate_id)


def get_current_mandate(
    *,
    organization_id: OrganizationId,
    execution_mode: str,
    team_id: UUID | str | None = None,
) -> GrowthMandate | None:
    if execution_mode not in ExecutionMode.values:
        return None
    return (
        list_mandates(
            organization_id=organization_id,
            team_id=team_id,
            execution_mode=execution_mode,
        )
        .filter(status__in=[MandateStatus.ACTIVE, MandateStatus.PAUSED])
        .order_by("-version")
        .first()
    )
