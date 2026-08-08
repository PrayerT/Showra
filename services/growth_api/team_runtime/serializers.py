from collections.abc import Mapping

from rest_framework import serializers

from teams.models import ExecutionMode

from .models import (
    AgentArtifact,
    MemoryRecord,
    MemoryRecordStatus,
    RuntimeCommand,
    TeamEvent,
    TeamRun,
    TeamRuntimeBinding,
    TeamWorkItem,
)


class RejectUnknownQueryFieldsMixin:
    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["This query parameter is not allowed."] for field in unknown_fields}
                )
        return super().to_internal_value(data)


class MemoryRecordListQuerySerializer(
    RejectUnknownQueryFieldsMixin,
    serializers.Serializer,
):
    execution_mode = serializers.ChoiceField(choices=ExecutionMode.choices)
    scenario_id = serializers.UUIDField(required=False)
    runtime_probe = serializers.BooleanField(required=False, default=False)
    status = serializers.ChoiceField(choices=MemoryRecordStatus.choices, required=False)
    scope_type = serializers.CharField(required=False, max_length=80)
    scope_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        execution_mode = attrs["execution_mode"]
        scenario_id = attrs.get("scenario_id")
        runtime_probe = attrs["runtime_probe"]
        if runtime_probe:
            if execution_mode != ExecutionMode.DRY_RUN or scenario_id is not None:
                raise serializers.ValidationError(
                    {
                        "runtime_probe": [
                            "Runtime probe reads require DRY_RUN and no simulation scenario."
                        ]
                    }
                )
            return attrs
        if execution_mode == ExecutionMode.LIVE:
            if scenario_id is not None:
                raise serializers.ValidationError(
                    {"scenario_id": ["LIVE reads cannot use a simulation scenario."]}
                )
        elif scenario_id is None:
            raise serializers.ValidationError(
                {"scenario_id": ["DRY_RUN and SANDBOX reads require an explicit scenario."]}
            )
        if bool(attrs.get("scope_type")) != bool(attrs.get("scope_id")):
            raise serializers.ValidationError(
                {"scope_id": ["scope_type and scope_id must be supplied together."]}
            )
        return attrs


class TeamRuntimeBindingSerializer(serializers.ModelSerializer):
    class Meta:
        model = TeamRuntimeBinding
        fields = [
            "id",
            "organization_id",
            "team_id",
            "execution_mode",
            "execution_profile",
            "simulation",
            "scenario_id",
            "scenario_version",
            "scenario_content_hash",
            "correlation_id",
            "activation_epoch",
            "mandate_id",
            "mandate_version",
            "temporal_namespace",
            "task_queue",
            "workflow_id",
            "latest_workflow_run_id",
            "generation",
            "desired_state",
            "observed_state",
            "last_domain_revision",
            "last_event_id",
            "last_heartbeat_at",
            "started_at",
            "stopped_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class TeamRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = TeamRun
        fields = [
            "id",
            "organization_id",
            "team_id",
            "runtime_binding_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "trigger_type",
            "trigger_event_id",
            "mandate_id",
            "mandate_version",
            "portfolio_snapshot_id",
            "input_cursor",
            "limits",
            "status",
            "outcome",
            "child_workflow_id",
            "child_workflow_run_id",
            "usage",
            "recovery_count",
            "result_refs",
            "error_code",
            "deadline_at",
            "started_at",
            "completed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class TeamWorkItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = TeamWorkItem
        fields = [
            "id",
            "organization_id",
            "team_run_id",
            "parent_work_item_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "assigned_role",
            "work_type",
            "subject_type",
            "subject_id",
            "input_refs",
            "required_artifact_schema",
            "idempotency_key",
            "priority",
            "status",
            "attempt_count",
            "max_attempts",
            "not_before",
            "deadline_at",
            "agent_definition_version",
            "prompt_version",
            "model_snapshot",
            "toolset_version",
            "output_artifact_ids",
            "error_code",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class AgentArtifactSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentArtifact
        fields = [
            "id",
            "organization_id",
            "team_run_id",
            "work_item_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "producer_role",
            "artifact_type",
            "schema_version",
            "structured_payload",
            "source_refs",
            "evidence_refs",
            "epistemic_classification",
            "model_snapshot",
            "prompt_version",
            "toolset_version",
            "policy_version",
            "status",
            "reason_codes",
            "content_hash",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class TeamEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = TeamEvent
        fields = [
            "id",
            "organization_id",
            "team_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "source_system",
            "source_event_id",
            "event_type",
            "subject_type",
            "subject_id",
            "payload_ref",
            "target_runtime_binding_id",
            "target_generation",
            "causation_id",
            "occurred_at",
            "received_at",
            "status",
            "processed_by_team_run_id",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class MemoryRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = MemoryRecord
        fields = [
            "id",
            "organization_id",
            "team_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "scope_type",
            "scope_id",
            "memory_type",
            "structured_value",
            "epistemic_classification",
            "source_refs",
            "source_artifact_id",
            "business_outcome_ref",
            "status",
            "confidence",
            "valid_from",
            "expires_at",
            "supersedes_id",
            "created_by_role",
            "version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class MemoryRecordSummarySerializer(serializers.ModelSerializer):
    content_hash = serializers.SerializerMethodField()

    class Meta:
        model = MemoryRecord
        fields = [
            "id",
            "team_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "scope_type",
            "scope_id",
            "memory_type",
            "epistemic_classification",
            "source_refs",
            "source_artifact_id",
            "status",
            "confidence",
            "valid_from",
            "expires_at",
            "supersedes_id",
            "created_by_role",
            "version",
            "content_hash",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_content_hash(self, instance: MemoryRecord) -> str | None:
        value = instance.structured_value.get("content_hash")
        return value if isinstance(value, str) else None


class RuntimeCommandSerializer(serializers.ModelSerializer):
    class Meta:
        model = RuntimeCommand
        fields = [
            "id",
            "organization_id",
            "team_id",
            "runtime_binding_id",
            "team_run_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "command_type",
            "idempotency_key",
            "request_hash",
            "payload",
            "target_generation",
            "expected_state",
            "status",
            "domain_revision",
            "actor_type",
            "actor_id",
            "delivered_at",
            "applied_at",
            "failed_at",
            "error_code",
            "error_details",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields
