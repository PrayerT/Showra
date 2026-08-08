from types import SimpleNamespace

from django.contrib import admin

from audit.models import AuditEvent
from team_runtime.models import (
    AgentArtifact,
    ArtifactApplication,
    IdempotencyRecord,
    MemoryRecord,
    RuntimeCommand,
    RuntimeInboxMessage,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamRun,
    TeamRuntimeBinding,
    TeamWorkItem,
)
from teams.models import CompanyGrowthTeam, GrowthMandate

CONTROL_PLANE_MODELS = (
    CompanyGrowthTeam,
    GrowthMandate,
    TeamRuntimeBinding,
    TeamRun,
    TeamWorkItem,
    AgentArtifact,
    ArtifactApplication,
    TeamEvent,
    MemoryRecord,
    RuntimeCommand,
    RuntimeInboxMessage,
    RuntimeOutboxMessage,
    IdempotencyRecord,
    AuditEvent,
)


def test_control_plane_and_audit_admin_are_inspection_only():
    request = SimpleNamespace(user=SimpleNamespace())

    for model in CONTROL_PLANE_MODELS:
        model_admin = admin.site._registry[model]
        assert model_admin.has_add_permission(request) is False
        assert model_admin.has_change_permission(request) is False
        assert model_admin.has_delete_permission(request) is False
        assert set(model_admin.get_readonly_fields(request)) == {
            field.name for field in model._meta.concrete_fields
        }
