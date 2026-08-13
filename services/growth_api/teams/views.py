from __future__ import annotations

from django.shortcuts import get_object_or_404
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from common.idempotency import require_idempotency_key, require_if_match_version
from organizations.models import OrganizationRole
from organizations.permissions import OrganizationContextPermission
from team_runtime.models import ExecutionProfile, RuntimeCommandType
from team_runtime.selectors import (
    list_events,
    list_runtime_bindings,
    list_runtime_commands,
    list_team_runs,
)
from team_runtime.serializers import (
    RuntimeCommandSerializer,
    TeamEventSerializer,
    TeamRunSerializer,
    TeamRuntimeBindingSerializer,
)

from .live_research_team_services import (
    authorize_and_start_live_research_cycle_cutover,
    authorize_and_start_live_research_team,
)
from .models import MandateStatus
from .selectors import get_current_team, get_mandate, list_mandates
from .serializers import (
    CompanyGrowthTeamReadSerializer,
    GrowthMandateCreateSerializer,
    GrowthMandateReadSerializer,
    GrowthMandateUpdateSerializer,
)
from .services import (
    activate_growth_mandate,
    authorize_and_start_team,
    control_team,
    create_growth_mandate,
    create_mandate_version,
    set_growth_mandate_status,
    start_team,
    update_draft_mandate,
)

ADMIN_ROLES = {OrganizationRole.ORG_ADMIN}
OPERATOR_ROLES = {OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR}
MAX_LIST_RESULTS = 100


class OrganizationAPIView(APIView):
    permission_classes = [IsAuthenticated, OrganizationContextPermission]
    required_roles = tuple(OPERATOR_ROLES)


class StrictEmptySerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if data:
            raise serializers.ValidationError({"non_field_errors": ["此操作不接受请求字段。"]})
        return {}


class RuntimeStartContextSerializer(serializers.Serializer):
    execution_profile = serializers.ChoiceField(
        choices=[
            ExecutionProfile.RUNTIME_PROBE,
            ExecutionProfile.OFFLINE_REPLAY,
        ],
        default=ExecutionProfile.RUNTIME_PROBE,
    )
    scenario_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        profile = attrs["execution_profile"]
        scenario_id = attrs.get("scenario_id")
        if profile == ExecutionProfile.RUNTIME_PROBE and scenario_id is not None:
            raise serializers.ValidationError(
                {"scenario_id": ["RUNTIME_PROBE 不接受 SimulationScenario。"]}
            )
        if profile == ExecutionProfile.OFFLINE_REPLAY and scenario_id is None:
            raise serializers.ValidationError(
                {"scenario_id": ["OFFLINE_REPLAY 必须固定一个 ACTIVE SimulationScenario。"]}
            )
        return attrs

    def to_internal_value(self, data):
        unknown = set(data) - set(self.fields) if isinstance(data, dict) else set()
        if unknown:
            raise serializers.ValidationError(
                {field: ["This field is not allowed."] for field in sorted(unknown)}
            )
        return super().to_internal_value(data)


class TeamStartSerializer(RuntimeStartContextSerializer):
    mandate_id = serializers.UUIDField()


def _require_operator(request) -> None:
    if request.organization_membership.role not in OPERATOR_ROLES:
        raise PermissionDenied("当前角色无权执行此操作。")


def _require_admin(request) -> None:
    if request.organization_membership.role not in ADMIN_ROLES:
        raise PermissionDenied("当前角色无权执行此操作。")


def _current_team_or_404(request):
    team = get_current_team(organization_id=request.organization.id)
    if team is None:
        from django.http import Http404

        raise Http404
    return team


class CurrentCompanyGrowthTeamView(OrganizationAPIView):
    def get(self, request):
        team = _current_team_or_404(request)
        return Response(CompanyGrowthTeamReadSerializer(team).data)


class CurrentCompanyGrowthTeamRuntimeView(OrganizationAPIView):
    def get(self, request):
        team = _current_team_or_404(request)
        binding = None
        if team.active_runtime_binding_id:
            binding = (
                list_runtime_bindings(
                    organization_id=request.organization.id,
                    team_id=team.id,
                )
                .filter(pk=team.active_runtime_binding_id)
                .first()
            )
        return Response(
            {
                "team": CompanyGrowthTeamReadSerializer(team).data,
                "runtime_binding": (
                    TeamRuntimeBindingSerializer(binding).data if binding is not None else None
                ),
            }
        )


class CurrentCompanyGrowthTeamStartView(OrganizationAPIView):
    def post(self, request):
        _require_admin(request)
        serializer = TeamStartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=serializer.validated_data["mandate_id"],
        )
        command = start_team(
            organization=request.organization,
            mandate_id=mandate.id,
            actor=request.user,
            idempotency_key=require_idempotency_key(request),
            execution_profile=serializer.validated_data["execution_profile"],
            scenario_id=serializer.validated_data.get("scenario_id"),
            request_id=request.request_id,
        )
        return Response(RuntimeCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class CurrentCompanyGrowthTeamControlView(OrganizationAPIView):
    command_type: str
    admin_only = False

    def post(self, request):
        if self.admin_only:
            _require_admin(request)
        else:
            _require_operator(request)
        serializer = StrictEmptySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        command = control_team(
            organization=request.organization,
            actor=request.user,
            command_type=self.command_type,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        return Response(RuntimeCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class CurrentCompanyGrowthTeamPauseView(CurrentCompanyGrowthTeamControlView):
    command_type = RuntimeCommandType.PAUSE


class CurrentCompanyGrowthTeamResumeView(CurrentCompanyGrowthTeamControlView):
    command_type = RuntimeCommandType.RESUME


class CurrentCompanyGrowthTeamStopView(CurrentCompanyGrowthTeamControlView):
    command_type = RuntimeCommandType.STOP
    admin_only = True


class CurrentCompanyGrowthTeamWakeView(CurrentCompanyGrowthTeamControlView):
    command_type = RuntimeCommandType.WAKE
    admin_only = True


class CurrentCompanyGrowthTeamTimelineView(OrganizationAPIView):
    def get(self, request):
        team = _current_team_or_404(request)
        return Response(
            {
                "team": CompanyGrowthTeamReadSerializer(team).data,
                "events": TeamEventSerializer(
                    list_events(organization_id=request.organization.id, team_id=team.id)[:100],
                    many=True,
                ).data,
                "team_runs": TeamRunSerializer(
                    list_team_runs(organization_id=request.organization.id, team_id=team.id)[:100],
                    many=True,
                ).data,
                "commands": RuntimeCommandSerializer(
                    list_runtime_commands(
                        organization_id=request.organization.id,
                        team_id=team.id,
                    )[:100],
                    many=True,
                ).data,
            }
        )


class GrowthMandateListCreateView(OrganizationAPIView):
    def get(self, request):
        mandates = list_mandates(organization_id=request.organization.id)[:MAX_LIST_RESULTS]
        return Response(GrowthMandateReadSerializer(mandates, many=True).data)

    def post(self, request):
        _require_admin(request)
        serializer = GrowthMandateCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mandate = create_growth_mandate(
            organization=request.organization,
            actor=request.user,
            values=serializer.validated_data,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        response = Response(
            GrowthMandateReadSerializer(mandate).data,
            status=status.HTTP_201_CREATED,
        )
        response["ETag"] = f'"{mandate.version}"'
        return response


class GrowthMandateDetailView(OrganizationAPIView):
    def get(self, request, mandate_id):
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        response = Response(GrowthMandateReadSerializer(mandate).data)
        response["ETag"] = f'"{mandate.version}"'
        return response

    def patch(self, request, mandate_id):
        _require_admin(request)
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        serializer = GrowthMandateUpdateSerializer(
            instance=mandate,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        updated = update_draft_mandate(
            organization=request.organization,
            mandate_id=mandate.id,
            expected_version=require_if_match_version(request),
            actor=request.user,
            values=serializer.validated_data,
            request_id=request.request_id,
        )
        response = Response(GrowthMandateReadSerializer(updated).data)
        response["ETag"] = f'"{updated.version}"'
        return response


class GrowthMandateVersionView(OrganizationAPIView):
    def post(self, request, mandate_id):
        _require_admin(request)
        source = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        serializer = GrowthMandateUpdateSerializer(
            instance=source,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        mandate = create_mandate_version(
            organization=request.organization,
            mandate_id=source.id,
            actor=request.user,
            overrides=serializer.validated_data,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        response = Response(
            GrowthMandateReadSerializer(mandate).data,
            status=status.HTTP_201_CREATED,
        )
        response["ETag"] = f'"{mandate.version}"'
        return response


class GrowthMandateActivateView(OrganizationAPIView):
    def post(self, request, mandate_id):
        _require_admin(request)
        serializer = StrictEmptySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        mandate = activate_growth_mandate(
            organization=request.organization,
            mandate_id=mandate.id,
            actor=request.user,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        return Response(GrowthMandateReadSerializer(mandate).data)


class GrowthMandateAuthorizeAndStartView(OrganizationAPIView):
    def post(self, request, mandate_id):
        _require_admin(request)
        serializer = RuntimeStartContextSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        command = authorize_and_start_team(
            organization=request.organization,
            mandate_id=mandate.id,
            actor=request.user,
            idempotency_key=require_idempotency_key(request),
            execution_profile=serializer.validated_data["execution_profile"],
            scenario_id=serializer.validated_data.get("scenario_id"),
            request_id=request.request_id,
        )
        mandate = get_mandate(
            organization_id=request.organization.id,
            mandate_id=mandate.id,
        )
        return Response(
            {
                "mandate": GrowthMandateReadSerializer(mandate).data,
                "command": RuntimeCommandSerializer(command).data,
            },
            status=status.HTTP_202_ACCEPTED,
        )


class GrowthMandateAuthorizeLiveResearchView(OrganizationAPIView):
    """Start the Agent-led, read-only nine-role LIVE research runtime."""

    def post(self, request, mandate_id):
        _require_admin(request)
        serializer = StrictEmptySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        start_service = authorize_and_start_live_research_team
        if (
            mandate.status == MandateStatus.DRAFT
            and mandate.supersedes_id is not None
            and mandate.supersedes.status == MandateStatus.ACTIVE
        ):
            start_service = authorize_and_start_live_research_cycle_cutover
        result = start_service(
            organization=request.organization,
            mandate_id=mandate.id,
            actor=request.user,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        return Response(
            {
                "mandate": GrowthMandateReadSerializer(result.mandate).data,
                "runtime_binding": TeamRuntimeBindingSerializer(result.runtime_binding).data,
                "command": RuntimeCommandSerializer(result.runtime_command).data,
                "team_run_ref": result.supervisor_input.initial_run_input.team_run_id,
                "runtime_lane": "AGENT_LED_LIVE_RESEARCH_V2",
            },
            status=status.HTTP_202_ACCEPTED if result.created else status.HTTP_200_OK,
        )


class GrowthMandateStatusView(OrganizationAPIView):
    target_status: str

    def post(self, request, mandate_id):
        _require_admin(request)
        serializer = StrictEmptySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        idempotency_key = require_idempotency_key(request)
        scoped_mandate = get_object_or_404(
            list_mandates(organization_id=request.organization.id),
            pk=mandate_id,
        )
        result = set_growth_mandate_status(
            organization=request.organization,
            mandate_id=scoped_mandate.id,
            actor=request.user,
            target_status=self.target_status,
            idempotency_key=idempotency_key,
            request_id=request.request_id,
        )
        return Response(
            {
                "mandate": GrowthMandateReadSerializer(result.mandate).data,
                "command": (
                    RuntimeCommandSerializer(result.runtime_command).data
                    if result.runtime_command
                    else None
                ),
            },
            status=(status.HTTP_202_ACCEPTED if result.runtime_command else status.HTTP_200_OK),
        )


class GrowthMandatePauseView(GrowthMandateStatusView):
    target_status = MandateStatus.PAUSED


class GrowthMandateResumeView(GrowthMandateStatusView):
    target_status = MandateStatus.ACTIVE


class GrowthMandateRevokeView(GrowthMandateStatusView):
    target_status = MandateStatus.REVOKED
