from __future__ import annotations

from collections.abc import Mapping

from rest_framework import serializers

from teams.models import ExecutionMode

from .models import (
    CatalogPortfolioSyncState,
    LivePortfolioSnapshot,
    LiveProductPromotionAssessment,
    LiveProductPromotionGateResult,
    LiveReadinessRun,
    OpportunityBacklogItem,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioManifestItem,
    SimulationOverride,
    SimulationScenario,
    SimulationScenarioStatus,
)
from .pagination import MAX_PAGE_LIMIT

_PUBLIC_REFERENCE_FIELDS = frozenset(
    {
        "type",
        "id",
        "ref",
        "source_ref",
        "evidence_id",
        "content_hash",
        "schema_version",
        "epistemic_classification",
        "reason_codes",
    }
)


def compact_reference_list(value) -> list[dict[str, object]]:
    """Expose lineage identifiers, never arbitrary referenced payloads."""

    if not isinstance(value, list):
        return []
    compact: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        public_item = {
            key: item[key]
            for key in _PUBLIC_REFERENCE_FIELDS
            if key in item and isinstance(item[key], (str, int, float, bool, list, type(None)))
        }
        if public_item:
            compact.append(public_item)
    return compact


class RejectUnknownFieldsMixin:
    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown_fields = sorted(set(data) - set(self.fields))
            if unknown_fields:
                raise serializers.ValidationError(
                    {field: ["This query parameter is not allowed."] for field in unknown_fields}
                )
        return super().to_internal_value(data)


class LiveReadinessMaterializationCreateSerializer(
    RejectUnknownFieldsMixin,
    serializers.Serializer,
):
    product_ids = serializers.ListField(
        child=serializers.UUIDField(),
        min_length=1,
        max_length=50,
        allow_empty=False,
    )
    allowed_regions = serializers.ListField(
        child=serializers.CharField(max_length=64, allow_blank=False, trim_whitespace=True),
        min_length=1,
        max_length=50,
        allow_empty=False,
    )

    def validate_product_ids(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("product_ids 不能重复。")
        return values

    def validate_allowed_regions(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("allowed_regions 不能重复。")
        return values


class LiveOperationalMaterializationCreateSerializer(
    RejectUnknownFieldsMixin,
    serializers.Serializer,
):
    mandate_id = serializers.UUIDField()
    runtime_binding_id = serializers.UUIDField()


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


class PortfolioSnapshotQuerySerializer(ModeScenarioQuerySerializer):
    pass


class CursorPaginationQueryMixin(serializers.Serializer):
    cursor = serializers.CharField(required=False, allow_blank=False, max_length=2048)
    limit = serializers.IntegerField(required=False, min_value=1, max_value=MAX_PAGE_LIMIT)


class PortfolioSnapshotListQuerySerializer(
    CursorPaginationQueryMixin,
    PortfolioSnapshotQuerySerializer,
):
    pass


class AssessmentQuerySerializer(CursorPaginationQueryMixin, ModeScenarioQuerySerializer):
    status = serializers.ChoiceField(
        choices=ProductPromotionStatus.choices,
        required=False,
    )
    portfolio_snapshot_id = serializers.UUIDField(required=False)


class HypothesisQuerySerializer(CursorPaginationQueryMixin, ModeScenarioQuerySerializer):
    status = serializers.ChoiceField(
        choices=ProductMarketHypothesisStatus.choices,
        required=False,
    )


class ScenarioQuerySerializer(
    CursorPaginationQueryMixin,
    RejectUnknownFieldsMixin,
    serializers.Serializer,
):
    execution_mode = serializers.ChoiceField(
        choices=[
            (ExecutionMode.DRY_RUN, ExecutionMode.DRY_RUN.label),
            (ExecutionMode.SANDBOX, ExecutionMode.SANDBOX.label),
        ]
    )
    status = serializers.ChoiceField(
        choices=SimulationScenarioStatus.choices,
        required=False,
    )


class OpportunityBacklogQuerySerializer(
    CursorPaginationQueryMixin,
    ModeScenarioQuerySerializer,
):
    pass


class ScenarioDetailQuerySerializer(RejectUnknownFieldsMixin, serializers.Serializer):
    execution_mode = serializers.ChoiceField(
        choices=[
            (ExecutionMode.DRY_RUN, ExecutionMode.DRY_RUN.label),
            (ExecutionMode.SANDBOX, ExecutionMode.SANDBOX.label),
        ]
    )


class CatalogPortfolioSyncStateSerializer(serializers.ModelSerializer):
    catalog_organization_id = serializers.UUIDField(
        source="catalog_organization_link.catalog_organization_id",
        read_only=True,
    )

    class Meta:
        model = CatalogPortfolioSyncState
        fields = [
            "contract_version",
            "catalog_organization_id",
            "portfolio_cursor",
            "indexed_product_count",
            "last_event_cursor",
            "observed_high_water_cursor",
            "poll_generation",
            "last_polled_at",
            "status",
            "last_synced_at",
            "last_reconciled_at",
            "last_error_code",
            "updated_at",
        ]
        read_only_fields = fields


class LiveReadinessGateSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = LiveProductPromotionGateResult
        fields = [
            "id",
            "ordinal",
            "stage",
            "gate_code",
            "outcome",
            "reason_codes",
            "content_hash",
        ]
        read_only_fields = fields


class LiveReadinessAssessmentSerializer(serializers.ModelSerializer):
    assessment_kind = serializers.SerializerMethodField()
    product_snapshot_id = serializers.UUIDField(read_only=True, allow_null=True)
    gate_count = serializers.SerializerMethodField()
    gate_results = serializers.SerializerMethodField()

    class Meta:
        model = LiveProductPromotionAssessment
        fields = [
            "id",
            "assessment_kind",
            "authorization_effect",
            "eligible_for_live_study",
            "catalog_product_id",
            "catalog_snapshot_id",
            "catalog_snapshot_version",
            "product_snapshot_id",
            "assessment_version",
            "gate_count",
            "gate_results",
            "status",
            "reason_codes",
            "rule_bundle_version",
            "evaluated_at",
            "content_hash",
            "created_at",
        ]
        read_only_fields = fields

    def get_assessment_kind(self, _obj) -> str:
        return "PRE_MANDATE"

    def get_gate_count(self, obj) -> int:
        return len(obj.gate_result_ids) if isinstance(obj.gate_result_ids, list) else 0

    def get_gate_results(self, obj):
        return LiveReadinessGateSummarySerializer(
            getattr(obj, "api_gate_results", ()),
            many=True,
        ).data


class LiveReadinessRunSerializer(serializers.ModelSerializer):
    assessment_kind = serializers.SerializerMethodField()
    portfolio_snapshot_id = serializers.SerializerMethodField()
    assessments = LiveReadinessAssessmentSerializer(many=True, read_only=True)
    side_effect_policy = serializers.SerializerMethodField()

    class Meta:
        model = LiveReadinessRun
        fields = [
            "id",
            "assessment_kind",
            "authorization_effect",
            "eligible_for_live_study",
            "execution_mode",
            "simulation",
            "status",
            "attempt_generation",
            "requested_product_ids",
            "allowed_regions",
            "rule_bundle_version",
            "scope_hash",
            "reservation_hash",
            "catalog_cursor",
            "completed_event_cursor",
            "observed_high_water_cursor",
            "evaluated_at",
            "result_counts",
            "last_error_code",
            "portfolio_snapshot_id",
            "assessments",
            "side_effect_policy",
            "started_at",
            "completed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_assessment_kind(self, _obj) -> str:
        return "PRE_MANDATE"

    def get_portfolio_snapshot_id(self, obj):
        try:
            return obj.portfolio_snapshot.id
        except LivePortfolioSnapshot.DoesNotExist:
            return None

    def get_side_effect_policy(self, obj) -> dict[str, object]:
        return {
            "provider_access_allowed": obj.provider_access_allowed,
            "source_fetch_allowed": obj.source_fetch_allowed,
            "customer_side_effects_allowed": obj.customer_side_effects_allowed,
            "delivery_limit": obj.delivery_limit,
            "budget_limit": str(obj.budget_limit),
        }


class SimulationScenarioSerializer(serializers.ModelSerializer):
    manifest_item_count = serializers.SerializerMethodField()
    simulation_override_count = serializers.SerializerMethodField()
    provider_fixture_names = serializers.SerializerMethodField()

    class Meta:
        model = SimulationScenario
        fields = [
            "id",
            "name",
            "version",
            "execution_mode",
            "execution_profile",
            "seed",
            "portfolio_manifest_hash",
            "expected_product_count",
            "manifest_item_count",
            "simulation_override_count",
            "provider_fixture_names",
            "clock_origin",
            "duration_scale",
            "expected_branch_codes",
            "expected_decisions",
            "content_hash",
            "status",
            "validated_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_manifest_item_count(self, obj) -> int:
        return ScenarioManifestItem.objects.filter(scenario_id=obj.id).count()

    def get_simulation_override_count(self, obj) -> int:
        return SimulationOverride.objects.filter(scenario_id=obj.id).count()

    def get_provider_fixture_names(self, obj) -> list[str]:
        if not isinstance(obj.provider_fixture_versions, Mapping):
            return []
        return sorted(
            key
            for key in obj.provider_fixture_versions
            if isinstance(key, str)
            and key
            and not any(
                marker in key.casefold()
                for marker in ("secret", "password", "credential", "api_key", "token")
            )
        )


def _asset_readiness(value) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {
            "public_qa_passed_image_count": 0,
            "original_image_count": 0,
            "page_payload_ready": False,
        }
    return {
        "public_qa_passed_image_count": value.get("public_qa_passed_image_count", 0),
        "original_image_count": value.get("original_image_count", 0),
        "page_payload_ready": value.get("page_payload_ready", False),
    }


class PortfolioSnapshotItemSerializer(serializers.ModelSerializer):
    asset_readiness = serializers.SerializerMethodField()

    class Meta:
        model = PortfolioSnapshotItem
        fields = [
            "id",
            "ordinal",
            "catalog_product_id",
            "catalog_snapshot_id",
            "catalog_snapshot_version",
            "sequence",
            "product_name",
            "model_number",
            "category",
            "publication_status",
            "claim_summary",
            "commercial_summary",
            "capacity_status",
            "certification_summary",
            "asset_readiness",
            "index_content_hash",
        ]
        read_only_fields = fields

    def get_asset_readiness(self, obj) -> dict[str, object]:
        return _asset_readiness(obj.asset_summary)


class PortfolioSnapshotSummarySerializer(serializers.ModelSerializer):
    team_run_id = serializers.UUIDField(read_only=True)
    scenario_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = PortfolioSnapshot
        fields = [
            "id",
            "team_run_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "catalog_cursor",
            "indexed_product_count",
            "content_hash",
            "source_versions",
            "created_at",
        ]
        read_only_fields = fields


class ProductSnapshotCompactSerializer(serializers.ModelSerializer):
    portfolio_snapshot_id = serializers.UUIDField(read_only=True)
    scenario_id = serializers.UUIDField(read_only=True, allow_null=True)
    fact_count = serializers.SerializerMethodField()
    approved_claim_count = serializers.SerializerMethodField()
    application_count = serializers.SerializerMethodField()
    technical_constraint_count = serializers.SerializerMethodField()
    evidence_count = serializers.SerializerMethodField()
    capacity_status = serializers.SerializerMethodField()
    commercial_constraints_known = serializers.SerializerMethodField()
    certification_scope_known = serializers.SerializerMethodField()
    asset_readiness = serializers.SerializerMethodField()

    class Meta:
        model = ProductSnapshot
        fields = [
            "id",
            "portfolio_snapshot_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "catalog_product_id",
            "catalog_snapshot_id",
            "catalog_snapshot_version",
            "sequence",
            "contract_version",
            "publication_status",
            "product_name",
            "model_number",
            "category",
            "fact_count",
            "approved_claim_count",
            "application_count",
            "technical_constraint_count",
            "evidence_count",
            "capacity_status",
            "commercial_constraints_known",
            "certification_scope_known",
            "asset_readiness",
            "cta_capabilities",
            "catalog_content_hash",
            "content_hash",
            "catalog_created_at",
            "created_at",
        ]
        read_only_fields = fields

    @staticmethod
    def _list_count(value) -> int:
        return len(value) if isinstance(value, list) else 0

    def get_fact_count(self, obj) -> int:
        return self._list_count(obj.facts)

    def get_approved_claim_count(self, obj) -> int:
        return self._list_count(obj.approved_claims)

    def get_application_count(self, obj) -> int:
        return self._list_count(obj.applications)

    def get_technical_constraint_count(self, obj) -> int:
        return self._list_count(obj.technical_constraints)

    def get_evidence_count(self, obj) -> int:
        return self._list_count(obj.evidence_refs)

    def get_capacity_status(self, obj):
        if isinstance(obj.capacity_snapshot, Mapping):
            return obj.capacity_snapshot.get("status", "UNKNOWN")
        return "UNKNOWN"

    def get_commercial_constraints_known(self, obj) -> bool:
        return bool(
            isinstance(obj.commercial_constraints, Mapping)
            and obj.commercial_constraints.get("constraints_known") is True
        )

    def get_certification_scope_known(self, obj) -> bool:
        return bool(
            isinstance(obj.certification_snapshot, Mapping)
            and obj.certification_snapshot.get("scope_known") is True
        )

    def get_asset_readiness(self, obj) -> dict[str, object]:
        return _asset_readiness(obj.asset_summary)


class ProductPromotionGateResultSerializer(serializers.ModelSerializer):
    product_snapshot_id = serializers.UUIDField(read_only=True, allow_null=True)
    evidence_refs = serializers.SerializerMethodField()

    class Meta:
        model = ProductPromotionGateResult
        fields = [
            "id",
            "ordinal",
            "stage",
            "gate_code",
            "outcome",
            "reason_codes",
            "evidence_refs",
            "source_artifact_ids",
            "product_snapshot_id",
            "rule_bundle_version",
            "content_hash",
            "created_at",
        ]
        read_only_fields = fields

    def get_evidence_refs(self, obj) -> list[dict[str, object]]:
        return compact_reference_list(obj.evidence_refs)


class ProductPromotionAssessmentSummarySerializer(serializers.ModelSerializer):
    portfolio_snapshot_id = serializers.UUIDField(read_only=True)
    product_snapshot_id = serializers.UUIDField(read_only=True, allow_null=True)
    scenario_id = serializers.UUIDField(read_only=True, allow_null=True)
    gate_result_count = serializers.SerializerMethodField()

    class Meta:
        model = ProductPromotionAssessment
        fields = [
            "id",
            "portfolio_snapshot_id",
            "product_snapshot_id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "catalog_product_id",
            "catalog_snapshot_id",
            "catalog_snapshot_version",
            "assessment_version",
            "gate_result_count",
            "status",
            "reason_codes",
            "rule_bundle_version",
            "content_hash",
            "created_at",
        ]
        read_only_fields = fields

    def get_gate_result_count(self, obj) -> int:
        return len(obj.gate_result_ids) if isinstance(obj.gate_result_ids, list) else 0


class ProductPromotionAssessmentDetailSerializer(ProductPromotionAssessmentSummarySerializer):
    gate_results = serializers.SerializerMethodField()
    evidence_refs = serializers.SerializerMethodField()

    class Meta(ProductPromotionAssessmentSummarySerializer.Meta):
        fields = [
            *ProductPromotionAssessmentSummarySerializer.Meta.fields,
            "gate_results",
            "evidence_refs",
            "source_artifact_ids",
            "index_content_hash",
        ]
        read_only_fields = fields

    def get_gate_results(self, obj):
        gate_results = self.context.get("gate_results", ())
        return ProductPromotionGateResultSerializer(gate_results, many=True).data

    def get_evidence_refs(self, obj) -> list[dict[str, object]]:
        return compact_reference_list(obj.evidence_refs)


class PortfolioSnapshotDetailSerializer(PortfolioSnapshotSummarySerializer):
    items = serializers.SerializerMethodField()
    assessments = serializers.SerializerMethodField()

    class Meta(PortfolioSnapshotSummarySerializer.Meta):
        fields = [
            *PortfolioSnapshotSummarySerializer.Meta.fields,
            "items",
            "assessments",
        ]
        read_only_fields = fields

    def get_items(self, obj):
        items = getattr(obj, "api_items", None)
        if items is None:
            items = obj.items.all()
        return PortfolioSnapshotItemSerializer(items, many=True).data

    def get_assessments(self, obj):
        assessments = getattr(obj, "api_assessments", None)
        if assessments is None:
            assessments = obj.product_promotion_assessments.all()
        return ProductPromotionAssessmentSummarySerializer(assessments, many=True).data


class ProductMarketHypothesisSummarySerializer(serializers.ModelSerializer):
    product_snapshot_id = serializers.UUIDField(read_only=True)
    product_promotion_assessment_id = serializers.UUIDField(read_only=True)
    portfolio_snapshot_id = serializers.UUIDField(read_only=True)
    scenario_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = ProductMarketHypothesis
        fields = [
            "id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "correlation_id",
            "portfolio_snapshot_id",
            "product_snapshot_id",
            "product_promotion_assessment_id",
            "application_scenario",
            "downstream_industry",
            "target_account_type",
            "geographic_region",
            "preferred_channel",
            "value_proposition",
            "conversion_action",
            "product_market_score",
            "score_version",
            "selection_rationale",
            "confidence",
            "status",
            "version",
            "stale_reason_codes",
            "content_hash",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ProductMarketHypothesisDetailSerializer(ProductMarketHypothesisSummarySerializer):
    mandate_id = serializers.UUIDField(read_only=True)
    team_id = serializers.UUIDField(read_only=True)
    supersedes_id = serializers.UUIDField(read_only=True, allow_null=True)
    supporting_evidence = serializers.SerializerMethodField()

    class Meta(ProductMarketHypothesisSummarySerializer.Meta):
        fields = [
            *ProductMarketHypothesisSummarySerializer.Meta.fields,
            "team_id",
            "mandate_id",
            "mandate_version",
            "supporting_evidence",
            "assumptions",
            "unknowns",
            "risks",
            "product_market_gates",
            "source_artifact_ids",
            "supersedes_id",
        ]
        read_only_fields = fields

    def get_supporting_evidence(self, obj) -> list[dict[str, object]]:
        return compact_reference_list(obj.supporting_evidence)


class OpportunityBacklogItemSerializer(serializers.ModelSerializer):
    team_id = serializers.UUIDField(read_only=True)
    hypothesis_id = serializers.UUIDField(read_only=True)
    last_team_run_id = serializers.UUIDField(read_only=True, allow_null=True)
    hypothesis = ProductMarketHypothesisSummarySerializer(read_only=True)

    class Meta:
        model = OpportunityBacklogItem
        fields = [
            "id",
            "execution_mode",
            "simulation",
            "scenario_id",
            "team_id",
            "hypothesis_id",
            "hypothesis",
            "priority",
            "priority_reason_codes",
            "blocked_reason_codes",
            "next_review_at",
            "last_team_run_id",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class SourceArtifactSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    team_run_id = serializers.UUIDField(read_only=True)
    work_item_id = serializers.UUIDField(read_only=True)
    producer_role = serializers.CharField(read_only=True)
    artifact_type = serializers.CharField(read_only=True)
    schema_version = serializers.CharField(read_only=True)
    epistemic_classification = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)
    reason_codes = serializers.JSONField(read_only=True)
    source_refs = serializers.SerializerMethodField()
    evidence_refs = serializers.SerializerMethodField()
    model_snapshot = serializers.CharField(read_only=True)
    prompt_version = serializers.CharField(read_only=True)
    toolset_version = serializers.CharField(read_only=True)
    policy_version = serializers.CharField(read_only=True)
    content_hash = serializers.CharField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)

    def get_source_refs(self, obj) -> list[dict[str, object]]:
        return compact_reference_list(obj.source_refs)

    def get_evidence_refs(self, obj) -> list[dict[str, object]]:
        return compact_reference_list(obj.evidence_refs)


class SourceWorkItemSummarySerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    team_run_id = serializers.UUIDField(read_only=True)
    assigned_role = serializers.CharField(read_only=True)
    work_type = serializers.CharField(read_only=True)
    subject_type = serializers.CharField(read_only=True)
    subject_id = serializers.UUIDField(read_only=True, allow_null=True)
    required_artifact_schema = serializers.JSONField(read_only=True)
    status = serializers.CharField(read_only=True)
    agent_definition_version = serializers.CharField(read_only=True)
    prompt_version = serializers.CharField(read_only=True)
    model_snapshot = serializers.CharField(read_only=True)
    toolset_version = serializers.CharField(read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
