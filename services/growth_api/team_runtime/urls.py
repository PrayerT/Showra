from django.urls import path

from .views import (
    AgentArtifactDetailView,
    AgentArtifactLineageView,
    RuntimeCommandDetailView,
    TeamEventDetailView,
    TeamEventListView,
    TeamMemoryDetailView,
    TeamMemoryInvalidateView,
    TeamMemoryListView,
    TeamRunCancelView,
    TeamRunDetailView,
    TeamRunListView,
    TeamRunTimelineView,
    TeamRunWorkItemsView,
    TeamWorkItemArtifactsView,
    TeamWorkItemDetailView,
)

urlpatterns = [
    path("team-runs", TeamRunListView.as_view(), name="growth-team-runs"),
    path(
        "team-runs/<uuid:team_run_id>",
        TeamRunDetailView.as_view(),
        name="growth-team-run-detail",
    ),
    path(
        "team-runs/<uuid:team_run_id>/timeline",
        TeamRunTimelineView.as_view(),
        name="growth-team-run-timeline",
    ),
    path(
        "team-runs/<uuid:team_run_id>/cancel",
        TeamRunCancelView.as_view(),
        name="growth-team-run-cancel",
    ),
    path(
        "team-runs/<uuid:team_run_id>/work-items",
        TeamRunWorkItemsView.as_view(),
        name="growth-team-run-work-items",
    ),
    path(
        "team-work-items/<uuid:work_item_id>",
        TeamWorkItemDetailView.as_view(),
        name="growth-team-work-item-detail",
    ),
    path(
        "team-work-items/<uuid:work_item_id>/artifacts",
        TeamWorkItemArtifactsView.as_view(),
        name="growth-team-work-item-artifacts",
    ),
    path(
        "agent-artifacts/<uuid:artifact_id>",
        AgentArtifactDetailView.as_view(),
        name="growth-agent-artifact-detail",
    ),
    path(
        "agent-artifacts/<uuid:artifact_id>/lineage",
        AgentArtifactLineageView.as_view(),
        name="growth-agent-artifact-lineage",
    ),
    path("team-events", TeamEventListView.as_view(), name="growth-team-events"),
    path(
        "team-events/<uuid:event_id>",
        TeamEventDetailView.as_view(),
        name="growth-team-event-detail",
    ),
    path("team-memory-records", TeamMemoryListView.as_view(), name="growth-team-memory"),
    path(
        "team-memory-records/<uuid:memory_record_id>",
        TeamMemoryDetailView.as_view(),
        name="growth-team-memory-detail",
    ),
    path(
        "team-memory-records/<uuid:memory_record_id>/invalidate",
        TeamMemoryInvalidateView.as_view(),
        name="growth-team-memory-invalidate",
    ),
    path(
        "commands/<uuid:command_id>",
        RuntimeCommandDetailView.as_view(),
        name="growth-runtime-command-detail",
    ),
]
