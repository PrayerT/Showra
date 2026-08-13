from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from audit.models import AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.pagination import MAX_PAGE_LIMIT
from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
from teams.models import ExecutionMode, MandateStatus

from .models import (
    AiRecommendation,
    AutomationStopLatch,
    BudgetReservation,
    ChannelEndpoint,
    DeliveryAttempt,
    EngagementEvent,
    EvidenceObject,
    FollowupSchedule,
    FrequencyReservation,
    GateResult,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    ScoreComponent,
)
from .state_machines import HandoffResolutionAction

_CONTROLLED_PREVIEW_PATH = re.compile(r"^/s/[A-Za-z0-9_-]{20,200}$")


def _controlled_live_preview_url(
    page: PersonalizedPageVersion,
    *,
    journey: ProspectJourney | None = None,
) -> str | None:
    """Return only a current, deployment-bound private Showroom URL."""

    now = timezone.now()
    journey = journey or page.journey
    campaign = journey.campaign
    mandate = journey.mandate
    binding = journey.runtime_binding
    if (
        page.execution_mode != ExecutionMode.LIVE
        or page.simulation
        or page.public_access
        or page.status != "READY"
        or page.ready_at is None
        or page.ready_at > now
        or page.disabled_at is not None
        or page.expires_at <= now
        or page.journey_id != journey.id
        or journey.personalized_page_version_id != page.id
        or journey.status != JourneyStatus.ELIGIBLE
        or campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.id != page.campaign_id
        or campaign.mandate_id != mandate.id
        or campaign.mandate_version != mandate.version
        or campaign.runtime_binding_id != binding.id
        or campaign.activation_epoch != binding.activation_epoch
        or campaign.binding_generation != binding.generation
        or journey.mandate_version != mandate.version
        or journey.runtime_binding_id != binding.id
        or journey.activation_epoch != binding.activation_epoch
        or journey.binding_generation != binding.generation
        or mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or not isinstance(mandate.portfolio_scope, Mapping)
        or mandate.portfolio_scope.get("page_publish") is not True
        or mandate.portfolio_scope.get("research_only") is True
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
    ):
        return None
    configured_origin = getattr(settings, "GROWTH_SHOWROOM_PUBLIC_ORIGIN", "")
    if not isinstance(configured_origin, str) or configured_origin != configured_origin.strip():
        return None
    try:
        origin = urlsplit(configured_origin)
        preview = urlsplit(page.content_ref)
        origin_port = origin.port
        preview_port = preview.port
    except (TypeError, ValueError):
        return None
    if (
        origin.scheme != "https"
        or preview.scheme != "https"
        or not origin.hostname
        or not preview.hostname
        or origin.username is not None
        or origin.password is not None
        or preview.username is not None
        or preview.password is not None
        or origin.query
        or origin.fragment
        or origin.path not in {"", "/"}
        or preview.query
        or preview.fragment
        or origin.hostname.rstrip(".").lower() != preview.hostname.rstrip(".").lower()
        or (origin_port or 443) != (preview_port or 443)
        or _CONTROLLED_PREVIEW_PATH.fullmatch(preview.path) is None
    ):
        return None
    canonical_origin = f"https://{origin.hostname.rstrip('.').lower()}"
    if (origin_port or 443) != 443:
        canonical_origin = f"{canonical_origin}:{origin_port}"
    return f"{canonical_origin}{preview.path}"


class RejectUnknownFieldsMixin:
    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["This query parameter is not allowed."] for field in unknown_fields}
                )
        return super().to_internal_value(data)


class ModeScenarioQuerySerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    execution_mode = serializers.ChoiceField(choices=ExecutionMode.choices)
    scenario_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        execution_mode = attrs["execution_mode"]
        scenario_id = attrs.get("scenario_id")
        if execution_mode == ExecutionMode.LIVE:
            if scenario_id is not None:
                raise serializers.ValidationError(
                    {"scenario_id": ["LIVE reads cannot use a simulation scenario."]}
                )
        elif scenario_id is None:
            raise serializers.ValidationError(
                {"scenario_id": ["DRY_RUN and SANDBOX reads require an explicit scenario."]}
            )
        return attrs


class CursorPaginationQueryMixin(serializers.Serializer):
    cursor = serializers.CharField(required=False, allow_blank=False, max_length=2048)
    limit = serializers.IntegerField(required=False, min_value=1, max_value=MAX_PAGE_LIMIT)


class MarketExperimentListQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=MarketExperimentStatus.choices, required=False)


class GrowthProgramListQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=GrowthProgramStatus.choices, required=False)


class GrowthProgramCampaignsQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=AutopilotCampaignStatus.choices, required=False)


class AutopilotCampaignListQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=AutopilotCampaignStatus.choices, required=False)
    experiment_id = serializers.UUIDField(required=False)
    growth_program_id = serializers.UUIDField(required=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs.get("experiment_id") and attrs.get("growth_program_id"):
            raise serializers.ValidationError(
                {
                    "growth_program_id": [
                        "experiment_id and growth_program_id are mutually exclusive."
                    ]
                }
            )
        return attrs


class MarketExperimentCampaignsQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=AutopilotCampaignStatus.choices, required=False)


class ProspectJourneyListQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    campaign_id = serializers.UUIDField(required=False)
    status = serializers.ChoiceField(choices=JourneyStatus.choices, required=False)


class AutopilotCampaignJourneysQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    status = serializers.ChoiceField(choices=JourneyStatus.choices, required=False)


class HandoffListQuerySerializer(CursorPaginationQueryMixin, ModeScenarioQuerySerializer):
    status = serializers.ChoiceField(choices=HandoffStatus.choices, required=False)
    handoff_type = serializers.ChoiceField(choices=HandoffType.choices, required=False)
    journey_id = serializers.UUIDField(required=False)


class EmptyHandoffCommandSerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    pass


class SandboxSmtpCanaryMaterializeSerializer(
    RejectUnknownFieldsMixin,
    serializers.Serializer,
):
    channel_endpoint_id = serializers.UUIDField()
    message_version_id = serializers.UUIDField()
    policy_decision_id = serializers.UUIDField(required=False)
    message_document = serializers.JSONField()
    unsubscribe_url = serializers.URLField(max_length=2048)

    def validate_message_document(self, value):
        if not isinstance(value, Mapping):
            raise serializers.ValidationError("message_document must be a JSON object.")
        return dict(value)


class EmptySandboxSmtpCanarySubmitSerializer(
    RejectUnknownFieldsMixin,
    serializers.Serializer,
):
    pass


class HandoffResolveCommandSerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    action = serializers.ChoiceField(
        choices=[(action.value, action.value) for action in HandoffResolutionAction]
    )


class MarketExperimentSerializer(serializers.ModelSerializer):
    class Meta:
        model = MarketExperiment
        fields = [
            "id",
            "organization_id",
            "team_id",
            "mandate_id",
            "mandate_version",
            "hypothesis_id",
            "product_snapshot_id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "operation_key",
            "request_fingerprint",
            "version",
            "experiment_budget",
            "target_sample_size",
            "daily_delivery_limit",
            "success_criteria",
            "stop_conditions",
            "status",
            "paused_from_status",
            "statistics",
            "started_at",
            "evaluation_due_at",
            "completed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class GraduationDecisionSerializer(serializers.ModelSerializer):
    evidence_ref_count = serializers.SerializerMethodField()
    result_ref_count = serializers.SerializerMethodField()

    class Meta:
        model = GraduationDecision
        fields = [
            "id",
            "experiment_id",
            "mandate_id",
            "mandate_version",
            "hypothesis_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "decision",
            "reason_codes",
            "evidence_summary",
            "risk_metrics",
            "unit_economics",
            "recommendation_artifact_id",
            "decided_by",
            "policy_version",
            "policy_input_hash",
            "policy_output_hash",
            "decision_version",
            "supersedes_id",
            "decision_at",
            "evidence_ref_count",
            "result_ref_count",
            "created_at",
        ]
        read_only_fields = fields

    def get_evidence_ref_count(self, instance: GraduationDecision) -> int:
        return len(instance.evidence_refs) if isinstance(instance.evidence_refs, list) else 0

    def get_result_ref_count(self, instance: GraduationDecision) -> int:
        return len(instance.result_refs) if isinstance(instance.result_refs, list) else 0


class GrowthProgramSerializer(serializers.ModelSerializer):
    validated_playbook_lineage = serializers.SerializerMethodField()
    revalidation_lineage = serializers.SerializerMethodField()

    class Meta:
        model = GrowthProgram
        fields = [
            "id",
            "organization_id",
            "team_id",
            "mandate_id",
            "mandate_version",
            "source_experiment_id",
            "hypothesis_id",
            "product_snapshot_id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "version",
            "program_budget_cap",
            "daily_delivery_limit",
            "max_active_campaigns",
            "status",
            "paused_from_status",
            "review_from_status",
            "started_at",
            "last_validated_at",
            "retired_at",
            "validated_playbook_lineage",
            "revalidation_lineage",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_validated_playbook_lineage(self, instance: GrowthProgram) -> dict[str, object]:
        playbook = instance.validated_playbook
        source_campaign_refs = playbook.get("source_campaign_refs")
        if not isinstance(source_campaign_refs, list):
            source_campaign_refs = []
        return {
            "schema_version": playbook.get("schema_version"),
            "content_hash": playbook.get("content_hash"),
            "graduation_decision_ref": playbook.get("graduation_decision_ref"),
            "graduation_decision_version": playbook.get("graduation_decision_version"),
            "graduation_policy_input_hash": playbook.get("graduation_policy_input_hash"),
            "graduation_policy_output_hash": playbook.get("graduation_policy_output_hash"),
            "source_campaign_refs": source_campaign_refs,
        }

    def get_revalidation_lineage(self, instance: GrowthProgram) -> dict[str, object]:
        rules = instance.revalidation_rules
        return {
            "schema_version": rules.get("schema_version"),
            "content_hash": rules.get("content_hash"),
            "graduation_policy_version": rules.get("graduation_policy_version"),
            "program_activation_policy_version": rules.get("program_activation_policy_version"),
        }


class AutopilotCampaignSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutopilotCampaign
        fields = [
            "id",
            "organization_id",
            "team_id",
            "mandate_id",
            "mandate_version",
            "hypothesis_id",
            "experiment_id",
            "growth_program_id",
            "product_snapshot_id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "operation_key",
            "request_fingerprint",
            "version",
            "batch_ordinal",
            "execution_plan",
            "target_count",
            "budget_cap",
            "status",
            "statistics",
            "started_at",
            "completed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class EvidenceObjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = EvidenceObject
        fields = [
            "id",
            "evidence_ref",
            "scope",
            "source_type",
            "source_tier",
            "provider_name",
            "provider_version",
            "source_url",
            "canonical_url",
            "external_source_id",
            "fetched_at",
            "published_at",
            "observed_at",
            "content_hash",
            "locator",
            "excerpt",
            "legal_basis",
            "license_ref",
            "retention_policy",
            "language",
            "country",
            "subject_entity_ref",
            "predicate",
            "object_value",
            "epistemic_type",
            "confidence",
            "valid_until",
            "contradiction_refs",
            "created_at",
        ]
        read_only_fields = fields


class GateResultSerializer(serializers.ModelSerializer):
    class Meta:
        model = GateResult
        fields = [
            "id",
            "gate_code",
            "critical",
            "outcome",
            "required_predicates",
            "evidence_refs",
            "contrary_evidence_refs",
            "reason_codes",
            "rule_version",
            "input_hash",
            "evaluated_at",
        ]
        read_only_fields = fields


class SearchRoundStrategyDecisionSerializer(serializers.Serializer):
    search_run_id = serializers.UUIDField()
    round_number = serializers.IntegerField()
    run_status = serializers.CharField()
    action = serializers.CharField()
    reason_codes = serializers.ListField(child=serializers.CharField())
    decision_input_hash = serializers.CharField()
    decision_hash = serializers.CharField()
    next_query_strategy_hash = serializers.CharField(allow_null=True)
    next_scheduled_for = serializers.DateTimeField(allow_null=True)
    evaluated_at = serializers.DateTimeField()


class ScoreComponentSerializer(serializers.ModelSerializer):
    class Meta:
        model = ScoreComponent
        fields = [
            "id",
            "dimension",
            "score",
            "max_score",
            "reason_codes",
            "evidence_refs",
            "score_version",
            "input_hash",
            "created_at",
        ]
        read_only_fields = fields


class ChannelEndpointSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChannelEndpoint
        fields = [
            "id",
            "provider_binding_version",
            "provider_scenario_ref",
            "provider_endpoint_ref",
            "endpoint_type",
            "normalized_endpoint",
            "source_ref",
            "authorization_basis",
            "validation_version",
            "status",
            "reason_codes",
            "validated_at",
            "valid_until",
            "content_hash",
            "created_at",
        ]
        read_only_fields = fields


class PersonalizedPageVersionSerializer(serializers.ModelSerializer):
    preview_url = serializers.SerializerMethodField()
    preview_allowed = serializers.SerializerMethodField()

    def get_preview_url(self, obj):
        return _controlled_live_preview_url(obj, journey=self.context.get("journey"))

    def get_preview_allowed(self, obj):
        return _controlled_live_preview_url(obj, journey=self.context.get("journey")) is not None

    class Meta:
        model = PersonalizedPageVersion
        fields = [
            "id",
            "campaign_id",
            "product_snapshot_id",
            "version",
            "provider_binding_version",
            "provider_page_version_ref",
            "template_version",
            "approved_claim_refs",
            "content_ref",
            "content_hash",
            "public_access",
            "status",
            "ready_at",
            "disabled_at",
            "expires_at",
            "preview_url",
            "preview_allowed",
            "created_at",
        ]
        read_only_fields = fields


class MessageVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = MessageVersion
        fields = [
            "id",
            "page_version_id",
            "version",
            "message_type",
            "content_ref",
            "content_hash",
            "approved_claim_refs",
            "claim_audit_version",
            "audit_reason_codes",
            "status",
            "audited_at",
            "created_at",
        ]
        read_only_fields = fields


class PolicyDecisionRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = PolicyDecisionRecord
        fields = [
            "id",
            "decision",
            "input_refs",
            "input_hash",
            "rule_bundle_version",
            "reason_codes",
            "status",
            "valid_until",
            "invalidated_at",
            "created_at",
        ]
        read_only_fields = fields


class DeliveryAttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryAttempt
        fields = [
            "id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "channel_endpoint_id",
            "message_version_id",
            "policy_decision_id",
            "provider_binding_version",
            "logical_operation_id",
            "action_version",
            "idempotency_key",
            "prepared_delivery_ref",
            "provider_delivery_ref",
            "provider_receipt_ref",
            "status",
            "attempt_count",
            "error_code",
            "prepared_at",
            "submitted_at",
            "completed_at",
            "created_at",
        ]
        read_only_fields = fields


class SandboxSmtpCanaryResponseSerializer(serializers.Serializer):
    attempt = DeliveryAttemptSerializer(read_only=True)
    created = serializers.BooleanField(read_only=True)
    replayed = serializers.BooleanField(read_only=True)


class EngagementEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = EngagementEvent
        fields = [
            "id",
            "provider_binding_version",
            "provider_event_id",
            "event_type",
            "occurred_at",
            "received_at",
            "payload_schema_version",
            "payload_ref",
            "content_hash",
            "created_at",
        ]
        read_only_fields = fields


class AutomationStopLatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutomationStopLatch
        fields = [
            "id",
            "normalized_account_key",
            "source_event_id",
            "reason",
            "latched_at",
            "created_at",
        ]
        read_only_fields = fields


class FollowupScheduleSerializer(serializers.ModelSerializer):
    class Meta:
        model = FollowupSchedule
        fields = [
            "id",
            "policy_version",
            "due_at",
            "max_followups",
            "completed_followups",
            "trigger_event_id",
            "stop_reason",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class HandoffSerializer(serializers.ModelSerializer):
    class Meta:
        model = Handoff
        fields = [
            "id",
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "subject_type",
            "subject_id",
            "journey_id",
            "handoff_type",
            "reason_codes",
            "source_event_id",
            "priority",
            "status",
            "assigned_to_id",
            "resolution_code",
            "evidence",
            "recommended_action",
            "recommended_action_reason",
            "opened_at",
            "accepted_at",
            "resolved_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class AiRecommendationSerializer(serializers.ModelSerializer):
    class Meta:
        model = AiRecommendation
        fields = [
            "id",
            "organization_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "journey_id",
            "action",
            "reason_codes",
            "evidence_refs",
            "input_hash",
            "model_route",
            "proposal_ref",
            "status",
            "accepted_by_id",
            "accepted_at",
            "rejected_by_id",
            "rejected_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class BudgetReservationSerializer(serializers.ModelSerializer):
    class Meta:
        model = BudgetReservation
        fields = [
            "id",
            "mandate_id",
            "campaign_id",
            "logical_operation_id",
            "amount",
            "currency",
            "status",
            "reserved_at",
            "committed_at",
            "released_at",
        ]
        read_only_fields = fields


class FrequencyReservationSerializer(serializers.ModelSerializer):
    class Meta:
        model = FrequencyReservation
        fields = [
            "id",
            "campaign_id",
            "logical_operation_id",
            "normalized_account_key",
            "channel_scope",
            "contact_kind",
            "bucket_date",
            "status",
            "reserved_at",
            "committed_at",
            "released_at",
        ]
        read_only_fields = fields


class JourneyAuditEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "actor_type",
            "actor_id",
            "action",
            "entity_type",
            "entity_id",
            "before",
            "after",
            "request_id",
            "created_at",
        ]
        read_only_fields = fields


class ProspectJourneySummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = ProspectJourney
        fields = [
            "id",
            "organization_id",
            "campaign_id",
            "mandate_id",
            "mandate_version",
            "hypothesis_id",
            "product_snapshot_id",
            "runtime_binding_id",
            "activation_epoch",
            "binding_generation",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "normalized_account_key",
            "legal_entity_key",
            "account_profile",
            "account_type",
            "account_gate_status",
            "account_match_score",
            "priority_band",
            "risks",
            "unknowns",
            "delivery_readiness",
            "personalized_page_version_id",
            "latest_policy_decision_id",
            "latest_delivery_attempt_id",
            "latest_engagement_event_id",
            "followup_schedule_id",
            "handoff_id",
            "outcome",
            "status",
            "version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ProspectJourneyDetailSerializer(ProspectJourneySummarySerializer):
    evidence_objects = serializers.SerializerMethodField()
    gate_results = serializers.SerializerMethodField()
    score_components = serializers.SerializerMethodField()
    channel_endpoints = serializers.SerializerMethodField()
    page_versions = serializers.SerializerMethodField()
    message_versions = serializers.SerializerMethodField()
    policy_decisions = serializers.SerializerMethodField()
    delivery_attempts = serializers.SerializerMethodField()
    engagement_events = serializers.SerializerMethodField()
    followup_schedules = serializers.SerializerMethodField()
    handoffs = serializers.SerializerMethodField()

    class Meta(ProspectJourneySummarySerializer.Meta):
        fields = [
            *ProspectJourneySummarySerializer.Meta.fields,
            "evidence_refs",
            "evidence_objects",
            "gate_results",
            "score_components",
            "channel_endpoints",
            "page_versions",
            "message_versions",
            "policy_decisions",
            "delivery_attempts",
            "engagement_events",
            "followup_schedules",
            "handoffs",
        ]
        read_only_fields = fields

    def get_evidence_objects(self, obj):
        return EvidenceObjectSerializer(getattr(obj, "api_evidence_objects", ()), many=True).data

    def get_gate_results(self, obj):
        return GateResultSerializer(getattr(obj, "api_gate_results", ()), many=True).data

    def get_score_components(self, obj):
        return ScoreComponentSerializer(getattr(obj, "api_score_components", ()), many=True).data

    def get_channel_endpoints(self, obj):
        return ChannelEndpointSerializer(getattr(obj, "api_channel_endpoints", ()), many=True).data

    def get_page_versions(self, obj):
        return PersonalizedPageVersionSerializer(
            getattr(obj, "api_page_versions", ()),
            many=True,
            context={**self.context, "journey": obj},
        ).data

    def get_message_versions(self, obj):
        return MessageVersionSerializer(getattr(obj, "api_message_versions", ()), many=True).data

    def get_policy_decisions(self, obj):
        return PolicyDecisionRecordSerializer(
            getattr(obj, "api_policy_decisions", ()), many=True
        ).data

    def get_delivery_attempts(self, obj):
        return DeliveryAttemptSerializer(getattr(obj, "api_delivery_attempts", ()), many=True).data

    def get_engagement_events(self, obj):
        return EngagementEventSerializer(getattr(obj, "api_engagement_events", ()), many=True).data

    def get_followup_schedules(self, obj):
        return FollowupScheduleSerializer(
            getattr(obj, "api_followup_schedules", ()), many=True
        ).data

    def get_handoffs(self, obj):
        return HandoffSerializer(getattr(obj, "api_handoffs", ()), many=True).data


class HandoffCommandResponseSerializer(serializers.Serializer):
    handoff = HandoffSerializer(read_only=True)
    journey = ProspectJourneySummarySerializer(read_only=True, allow_null=True)
    replayed = serializers.BooleanField(read_only=True)
