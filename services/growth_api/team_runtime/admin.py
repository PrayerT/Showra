from django.contrib import admin

from common.admin import ReadOnlyLedgerAdmin

from .models import (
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


@admin.register(TeamRuntimeBinding)
class TeamRuntimeBindingAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "team",
        "execution_mode",
        "execution_profile",
        "activation_epoch",
        "desired_state",
        "observed_state",
    )
    list_filter = ("execution_mode", "execution_profile", "desired_state", "observed_state")
    search_fields = ("workflow_id", "organization__name", "organization__slug")


@admin.register(TeamRun)
class TeamRunAdmin(ReadOnlyLedgerAdmin):
    list_display = ("id", "organization", "team", "trigger_type", "status", "outcome")
    list_filter = ("execution_mode", "trigger_type", "status", "outcome")
    search_fields = ("child_workflow_id", "organization__name", "organization__slug")


@admin.register(TeamWorkItem)
class TeamWorkItemAdmin(ReadOnlyLedgerAdmin):
    list_display = ("id", "organization", "team_run", "assigned_role", "work_type", "status")
    list_filter = ("execution_mode", "assigned_role", "status")


@admin.register(AgentArtifact)
class AgentArtifactAdmin(ReadOnlyLedgerAdmin):
    list_display = ("id", "organization", "artifact_type", "producer_role", "status")
    list_filter = ("execution_mode", "producer_role", "artifact_type", "status")


admin.site.register(ArtifactApplication, ReadOnlyLedgerAdmin)
admin.site.register(TeamEvent, ReadOnlyLedgerAdmin)
admin.site.register(MemoryRecord, ReadOnlyLedgerAdmin)
admin.site.register(RuntimeCommand, ReadOnlyLedgerAdmin)
admin.site.register(RuntimeInboxMessage, ReadOnlyLedgerAdmin)
admin.site.register(RuntimeOutboxMessage, ReadOnlyLedgerAdmin)
admin.site.register(IdempotencyRecord, ReadOnlyLedgerAdmin)
