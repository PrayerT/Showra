from __future__ import annotations

import json
import time

from django.http import StreamingHttpResponse
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from common.idempotency import require_idempotency_key
from market_research.selectors import get_live_research_summary
from organizations.models import OrganizationRole
from organizations.permissions import OrganizationContextPermission
from teams.services import cancel_team_run

from .models import (
    AgentArtifact,
    MemoryRecord,
    RuntimeCommand,
    TeamEvent,
    TeamRun,
    TeamWorkItem,
)
from .pilot_checkpoint import build_pilot_checkpoint_projection
from .selectors import (
    get_artifact,
    get_artifact_lineage,
    get_event,
    get_memory_record,
    get_runtime_command,
    get_team_run,
    get_team_run_timeline,
    get_work_item,
    list_artifacts,
    list_events,
    list_memory_records,
    list_team_runs,
    list_work_items,
)
from .serializers import (
    AgentArtifactSerializer,
    MemoryRecordListQuerySerializer,
    MemoryRecordSerializer,
    MemoryRecordSummarySerializer,
    RuntimeCommandSerializer,
    TeamEventSerializer,
    TeamRunSerializer,
    TeamWorkItemSerializer,
)
from .services import invalidate_memory_record

OPERATOR_ROLES = {OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR}
ADMIN_ROLES = {OrganizationRole.ORG_ADMIN}
MAX_LIST_RESULTS = 100


class OrganizationAPIView(APIView):
    permission_classes = [IsAuthenticated, OrganizationContextPermission]
    required_roles = tuple(OPERATOR_ROLES)


def _require_operator(request) -> None:
    if request.organization_membership.role not in OPERATOR_ROLES:
        raise PermissionDenied("当前角色无权执行此操作。")


def _require_admin(request) -> None:
    if request.organization_membership.role not in ADMIN_ROLES:
        raise PermissionDenied("当前角色无权执行此操作。")


def _get_or_not_found(selector, **kwargs):
    try:
        return selector(**kwargs)
    except (
        TeamRun.DoesNotExist,
        TeamWorkItem.DoesNotExist,
        AgentArtifact.DoesNotExist,
        TeamEvent.DoesNotExist,
        MemoryRecord.DoesNotExist,
        RuntimeCommand.DoesNotExist,
    ) as exc:
        raise NotFound("资源不存在。") from exc


class MemoryInvalidateSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=255)

    def to_internal_value(self, data):
        unknown = set(data) - set(self.fields) if isinstance(data, dict) else set()
        if unknown:
            raise serializers.ValidationError(
                {field: ["This field is not allowed."] for field in sorted(unknown)}
            )
        return super().to_internal_value(data)


class TeamRunListView(OrganizationAPIView):
    def get(self, request):
        team_runs = list_team_runs(organization_id=request.organization.id)[:MAX_LIST_RESULTS]
        return Response(TeamRunSerializer(team_runs, many=True).data)


class TeamRunDetailView(OrganizationAPIView):
    def get(self, request, team_run_id):
        team_run = _get_or_not_found(
            get_team_run,
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )
        return Response(TeamRunSerializer(team_run).data)


class TeamRunPilotCheckpointView(OrganizationAPIView):
    def get(self, request, team_run_id):
        team_run = _get_or_not_found(
            get_team_run,
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )
        return Response(build_pilot_checkpoint_projection(team_run=team_run))

    def post(self, request, team_run_id):
        _require_operator(request)
        if request.data:
            raise serializers.ValidationError("此操作不接受请求字段。")
        require_idempotency_key(request)
        team_run = _get_or_not_found(
            get_team_run,
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )
        if team_run.execution_mode != "LIVE" or team_run.simulation:
            raise serializers.ValidationError("只有 LIVE 零外发运行可以生成甲方检查点。")
        from .tasks import materialize_pilot_checkpoint_task

        materialize_pilot_checkpoint_task.delay(
            str(request.organization.id),
            str(team_run.id),
            retry_partial=True,
        )
        return Response(
            {
                "status": "ACCEPTED",
                "team_run_id": str(team_run.id),
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
            },
            status=status.HTTP_202_ACCEPTED,
        )


class TeamRunTimelineView(OrganizationAPIView):
    def get(self, request, team_run_id):
        if request.GET.get("stream") == "1":
            return self._stream(request, team_run_id)
        try:
            entries = get_team_run_timeline(
                organization_id=request.organization.id,
                team_run_id=team_run_id,
            )
        except TeamRun.DoesNotExist as exc:
            raise NotFound("资源不存在。") from exc
        return Response(
            [
                {
                    "resource_type": entry.resource_type,
                    "occurred_at": entry.occurred_at,
                    "resource": _serialize_timeline_resource(entry.resource),
                }
                for entry in entries[:MAX_LIST_RESULTS]
            ]
        )

    def _stream(self, request, team_run_id):
        organization_id = request.organization.id

        def event_stream():
            try:
                get_team_run_timeline(
                    organization_id=organization_id,
                    team_run_id=team_run_id,
                )
            except TeamRun.DoesNotExist:
                yield _sse_event("error", {"message": "资源不存在。"})
                return

            seen: set[tuple[str, str]] = set()
            while True:
                try:
                    entries = get_team_run_timeline(
                        organization_id=organization_id,
                        team_run_id=team_run_id,
                    )
                except TeamRun.DoesNotExist:
                    yield _sse_event("error", {"message": "资源不存在。"})
                    return

                fresh: list[dict] = []
                for entry in entries[:MAX_LIST_RESULTS]:
                    resource = _serialize_timeline_resource(entry.resource)
                    resource_id = str(resource.get("id", entry.occurred_at))
                    key = (entry.resource_type, resource_id)
                    if key in seen:
                        continue
                    seen.add(key)
                    fresh.append(
                        {
                            "resource_type": entry.resource_type,
                            "occurred_at": entry.occurred_at,
                            "resource": resource,
                        }
                    )

                if fresh:
                    yield _sse_event("timeline", {"entries": fresh})
                else:
                    yield ": keepalive\n\n"
                time.sleep(1.0)

        response = StreamingHttpResponse(
            event_stream(),
            content_type="text/event-stream; charset=utf-8",
        )
        response["Cache-Control"] = "no-cache, no-transform"
        response["X-Accel-Buffering"] = "no"
        response["Connection"] = "keep-alive"
        return response


class TeamRunCancelView(OrganizationAPIView):
    def post(self, request, team_run_id):
        _require_operator(request)
        if request.data:
            raise serializers.ValidationError("此操作不接受请求字段。")
        _get_or_not_found(
            get_team_run,
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )
        command = cancel_team_run(
            organization=request.organization,
            team_run_id=team_run_id,
            actor=request.user,
            idempotency_key=require_idempotency_key(request),
            request_id=request.request_id,
        )
        return Response(RuntimeCommandSerializer(command).data, status=status.HTTP_202_ACCEPTED)


class TeamRunWorkItemsView(OrganizationAPIView):
    def get(self, request, team_run_id):
        _get_or_not_found(
            get_team_run,
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )
        work_items = list_work_items(
            organization_id=request.organization.id,
            team_run_id=team_run_id,
        )[:MAX_LIST_RESULTS]
        return Response(TeamWorkItemSerializer(work_items, many=True).data)


class TeamWorkItemDetailView(OrganizationAPIView):
    def get(self, request, work_item_id):
        work_item = _get_or_not_found(
            get_work_item,
            organization_id=request.organization.id,
            work_item_id=work_item_id,
        )
        return Response(TeamWorkItemSerializer(work_item).data)


class TeamWorkItemArtifactsView(OrganizationAPIView):
    def get(self, request, work_item_id):
        _get_or_not_found(
            get_work_item,
            organization_id=request.organization.id,
            work_item_id=work_item_id,
        )
        artifacts = list_artifacts(
            organization_id=request.organization.id,
            work_item_id=work_item_id,
        )[:MAX_LIST_RESULTS]
        return Response(AgentArtifactSerializer(artifacts, many=True).data)


class AgentArtifactDetailView(OrganizationAPIView):
    def get(self, request, artifact_id):
        artifact = _get_or_not_found(
            get_artifact,
            organization_id=request.organization.id,
            artifact_id=artifact_id,
        )
        return Response(AgentArtifactSerializer(artifact).data)


class AgentArtifactLineageView(OrganizationAPIView):
    def get(self, request, artifact_id):
        try:
            lineage = get_artifact_lineage(
                organization_id=request.organization.id,
                artifact_id=artifact_id,
            )
        except AgentArtifact.DoesNotExist as exc:
            raise NotFound("资源不存在。") from exc
        return Response(
            {
                "artifact": AgentArtifactSerializer(lineage.artifact).data,
                "source_artifacts": AgentArtifactSerializer(
                    lineage.source_artifacts,
                    many=True,
                ).data,
                "applications": [
                    {
                        "id": application.id,
                        "application_type": application.application_type,
                        "target_entity_type": application.target_entity_type,
                        "target_entity_id": application.target_entity_id,
                        "target_version": application.target_version,
                        "application_service_version": application.application_service_version,
                        "policy_version": application.policy_version,
                        "applied_at": application.applied_at,
                    }
                    for application in lineage.applications
                ],
                "memory_records": MemoryRecordSerializer(
                    lineage.memory_records,
                    many=True,
                ).data,
            }
        )


class TeamEventListView(OrganizationAPIView):
    def get(self, request):
        events = list_events(organization_id=request.organization.id)[:MAX_LIST_RESULTS]
        return Response(TeamEventSerializer(events, many=True).data)


class TeamEventDetailView(OrganizationAPIView):
    def get(self, request, event_id):
        event = _get_or_not_found(
            get_event,
            organization_id=request.organization.id,
            event_id=event_id,
        )
        return Response(TeamEventSerializer(event).data)


class TeamMemoryListView(OrganizationAPIView):
    def get(self, request):
        query = MemoryRecordListQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        values = query.validated_data
        memories = list_memory_records(
            organization_id=request.organization.id,
            execution_mode=values["execution_mode"],
            scenario_id=values.get("scenario_id"),
            status=values.get("status"),
            scope_type=values.get("scope_type"),
            scope_id=values.get("scope_id"),
            runtime_probe=values["runtime_probe"],
        )[:MAX_LIST_RESULTS]
        return Response(MemoryRecordSummarySerializer(memories, many=True).data)


class TeamMemoryDetailView(OrganizationAPIView):
    def get(self, request, memory_record_id):
        memory = _get_or_not_found(
            get_memory_record,
            organization_id=request.organization.id,
            memory_record_id=memory_record_id,
        )
        return Response(MemoryRecordSerializer(memory).data)


class TeamMemoryInvalidateView(OrganizationAPIView):
    def post(self, request, memory_record_id):
        _require_admin(request)
        serializer = MemoryInvalidateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            memory = invalidate_memory_record(
                organization=request.organization,
                memory_record_id=memory_record_id,
                actor=request.user,
                idempotency_key=require_idempotency_key(request),
                reason=serializer.validated_data["reason"],
                request_id=request.request_id,
            )
        except MemoryRecord.DoesNotExist as exc:
            raise NotFound("资源不存在。") from exc
        return Response(MemoryRecordSerializer(memory).data)


class LiveResearchSummaryView(OrganizationAPIView):
    def get(self, request):
        return Response(
            get_live_research_summary(organization_id=request.organization.id)
        )


class RuntimeCommandDetailView(OrganizationAPIView):
    def get(self, request, command_id):
        command = _get_or_not_found(
            get_runtime_command,
            organization_id=request.organization.id,
            command_id=command_id,
        )
        return Response(RuntimeCommandSerializer(command).data)


def _sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _serialize_timeline_resource(resource):
    if isinstance(resource, TeamRun):
        return TeamRunSerializer(resource).data
    if isinstance(resource, TeamWorkItem):
        return TeamWorkItemSerializer(resource).data
    if isinstance(resource, AgentArtifact):
        return AgentArtifactSerializer(resource).data
    if isinstance(resource, TeamEvent):
        return TeamEventSerializer(resource).data
    if isinstance(resource, MemoryRecord):
        return MemoryRecordSerializer(resource).data
    if isinstance(resource, RuntimeCommand):
        return RuntimeCommandSerializer(resource).data
    raise TypeError(f"unsupported timeline resource: {type(resource)!r}")
