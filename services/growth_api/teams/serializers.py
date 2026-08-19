from collections.abc import Mapping

from django.utils import timezone
from rest_framework import serializers

from growth_runtime.live_research_official_document_authority import (
    CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1,
    OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1,
    OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1,
    assert_controlled_private_page_mandate_limits_v1,
    resolve_controlled_private_page_authority_v1,
    resolve_live_research_official_authorities_v1,
)

from .mandate_auto_expand import AutoExpandBlocked, normalize_auto_expand_policy
from .models import CompanyGrowthTeam, ExecutionMode, GrowthMandate


class RejectUnknownFieldsMixin:
    """Fail closed when a client submits server-owned or unknown fields."""

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["This field is not allowed."] for field in unknown_fields}
                )
        return super().to_internal_value(data)


class CompanyGrowthTeamCreateSerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    agent_roster_version = serializers.CharField(max_length=64)


class CompanyGrowthTeamUpdateSerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    agent_roster_version = serializers.CharField(max_length=64, required=False)


class CompanyGrowthTeamReadSerializer(serializers.ModelSerializer):
    organization_id = serializers.UUIDField(read_only=True)
    active_runtime_binding_id = serializers.UUIDField(read_only=True, allow_null=True)
    last_team_run_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = CompanyGrowthTeam
        fields = [
            "id",
            "organization_id",
            "status",
            "active_runtime_binding_id",
            "agent_roster_version",
            "last_event_cursor",
            "last_team_run_id",
            "last_progress_at",
            "next_wake_at",
            "pause_reason",
            "degraded_reason",
            "version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class GrowthMandateWritableSerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    execution_mode = serializers.ChoiceField(choices=ExecutionMode.choices)
    portfolio_scope = serializers.JSONField(required=False)
    allowed_product_ids = serializers.ListField(
        child=serializers.CharField(max_length=255),
        allow_empty=True,
        allow_null=True,
        required=False,
    )
    excluded_product_ids = serializers.ListField(
        child=serializers.CharField(max_length=255),
        allow_empty=True,
        required=False,
    )
    allowed_regions = serializers.ListField(
        child=serializers.CharField(max_length=120),
        allow_empty=True,
        required=False,
    )
    blocked_regions = serializers.ListField(
        child=serializers.CharField(max_length=120),
        allow_empty=True,
        required=False,
    )
    blocked_industries = serializers.ListField(
        child=serializers.CharField(max_length=255),
        allow_empty=True,
        required=False,
    )
    allowed_account_types = serializers.ListField(
        child=serializers.CharField(max_length=120),
        allow_empty=True,
        required=False,
    )
    allowed_channels = serializers.ListField(
        child=serializers.CharField(max_length=120),
        allow_empty=True,
        required=False,
    )
    daily_delivery_limit = serializers.IntegerField(min_value=0, required=False)
    total_budget = serializers.DecimalField(
        max_digits=18,
        decimal_places=2,
        min_value=0,
        required=False,
    )
    budget_period = serializers.CharField(max_length=32)
    max_followups = serializers.IntegerField(min_value=0, required=False)
    allowed_claim_policy = serializers.JSONField(required=False)
    handoff_rules = serializers.JSONField(required=False)
    allow_auto_create_experiment = serializers.BooleanField(required=False)
    allow_auto_promote = serializers.BooleanField(required=False)
    max_active_experiments = serializers.IntegerField(min_value=0, required=False)
    max_active_programs = serializers.IntegerField(min_value=0, required=False)
    experiment_budget_cap = serializers.DecimalField(
        max_digits=18,
        decimal_places=2,
        min_value=0,
        required=False,
    )
    program_budget_cap = serializers.DecimalField(
        max_digits=18,
        decimal_places=2,
        min_value=0,
        required=False,
    )
    auto_expand_policy = serializers.JSONField(required=False)
    effective_from = serializers.DateTimeField(required=False)
    expires_at = serializers.DateTimeField(allow_null=True, required=False)

    def validate(self, attrs):
        instance = getattr(self, "instance", None)
        portfolio_scope = attrs.get(
            "portfolio_scope",
            getattr(instance, "portfolio_scope", None),
        )
        if isinstance(portfolio_scope, Mapping) and (
            OFFICIAL_PUBLIC_DOCUMENT_FETCH_SCOPE_KEY_V1 in portfolio_scope
            or OFFICIAL_RESEARCH_CYCLE_SCOPE_KEY_V1 in portfolio_scope
            or CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in portfolio_scope
        ):
            try:
                resolve_live_research_official_authorities_v1(portfolio_scope)
            except ValueError as exc:
                raise serializers.ValidationError(
                    {
                        "portfolio_scope": [
                            "Official research scope must match its closed one-shot "
                            "or cycle schema."
                        ]
                    }
                ) from exc
        if isinstance(portfolio_scope, Mapping) and (
            CONTROLLED_PRIVATE_PAGE_SCOPE_KEY_V1 in portfolio_scope
        ):
            try:
                authority = resolve_controlled_private_page_authority_v1(portfolio_scope)
                if authority is None:  # pragma: no cover - defensive contract guard
                    raise ValueError("controlled private-page authority is missing")
                assert_controlled_private_page_mandate_limits_v1(
                    authority,
                    allowed_regions=attrs.get(
                        "allowed_regions", getattr(instance, "allowed_regions", None)
                    ),
                    allowed_account_types=attrs.get(
                        "allowed_account_types",
                        getattr(instance, "allowed_account_types", None),
                    ),
                    allowed_channels=attrs.get(
                        "allowed_channels", getattr(instance, "allowed_channels", None)
                    ),
                    daily_delivery_limit=attrs.get(
                        "daily_delivery_limit",
                        getattr(instance, "daily_delivery_limit", None),
                    ),
                    total_budget=attrs.get("total_budget", getattr(instance, "total_budget", None)),
                    max_followups=attrs.get(
                        "max_followups", getattr(instance, "max_followups", None)
                    ),
                    allowed_claim_policy=attrs.get(
                        "allowed_claim_policy",
                        getattr(instance, "allowed_claim_policy", None),
                    ),
                    allow_auto_create_experiment=attrs.get(
                        "allow_auto_create_experiment",
                        getattr(instance, "allow_auto_create_experiment", None),
                    ),
                    allow_auto_promote=attrs.get(
                        "allow_auto_promote", getattr(instance, "allow_auto_promote", None)
                    ),
                    max_active_experiments=attrs.get(
                        "max_active_experiments",
                        getattr(instance, "max_active_experiments", None),
                    ),
                    max_active_programs=attrs.get(
                        "max_active_programs",
                        getattr(instance, "max_active_programs", None),
                    ),
                    experiment_budget_cap=attrs.get(
                        "experiment_budget_cap",
                        getattr(instance, "experiment_budget_cap", None),
                    ),
                    program_budget_cap=attrs.get(
                        "program_budget_cap",
                        getattr(instance, "program_budget_cap", None),
                    ),
                )
            except ValueError as exc:
                raise serializers.ValidationError(
                    {
                        "portfolio_scope": [
                            "Controlled private-page scope requires its exact internal "
                            "page quota and zero-send Mandate limits."
                        ]
                    }
                ) from exc
        if "auto_expand_policy" in attrs:
            try:
                attrs["auto_expand_policy"] = normalize_auto_expand_policy(
                    attrs["auto_expand_policy"]
                )
            except AutoExpandBlocked as exc:
                raise serializers.ValidationError(
                    {"auto_expand_policy": list(exc.reason_codes)}
                ) from exc
        effective_from = attrs.get(
            "effective_from",
            getattr(instance, "effective_from", None) or timezone.now(),
        )
        expires_at = attrs.get("expires_at", getattr(instance, "expires_at", None))
        if expires_at is not None and expires_at <= effective_from:
            raise serializers.ValidationError(
                {"expires_at": ["Expiry must be later than the effective time."]}
            )
        return attrs


class GrowthMandateCreateSerializer(GrowthMandateWritableSerializer):
    pass


class GrowthMandateUpdateSerializer(GrowthMandateWritableSerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False


class GrowthMandateReadSerializer(serializers.ModelSerializer):
    organization_id = serializers.UUIDField(read_only=True)
    company_growth_team_id = serializers.UUIDField(read_only=True)
    supersedes_id = serializers.UUIDField(read_only=True, allow_null=True)
    activated_by_id = serializers.ReadOnlyField()

    class Meta:
        model = GrowthMandate
        fields = [
            "id",
            "organization_id",
            "company_growth_team_id",
            "execution_mode",
            "correlation_id",
            "portfolio_scope",
            "allowed_product_ids",
            "excluded_product_ids",
            "allowed_regions",
            "blocked_regions",
            "blocked_industries",
            "allowed_account_types",
            "allowed_channels",
            "daily_delivery_limit",
            "total_budget",
            "budget_period",
            "max_followups",
            "allowed_claim_policy",
            "handoff_rules",
            "allow_auto_create_experiment",
            "allow_auto_promote",
            "max_active_experiments",
            "max_active_programs",
            "experiment_budget_cap",
            "program_budget_cap",
            "auto_expand_policy",
            "effective_from",
            "expires_at",
            "status",
            "version",
            "supersedes_id",
            "activated_by_id",
            "activated_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields
