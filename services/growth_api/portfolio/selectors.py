from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from django.db.models import Prefetch, QuerySet

from team_runtime.models import AgentArtifact, TeamWorkItem
from teams.models import ExecutionMode

from .models import (
    CatalogPortfolioSyncState,
    OpportunityBacklogItem,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
    SimulationScenario,
)

OrganizationId = UUID | str
ScenarioId = UUID | str | None


class PortfolioLineageIntegrityError(ValueError):
    def __init__(self, *reason_codes: str) -> None:
        self.reason_codes = tuple(dict.fromkeys(reason_codes))
        super().__init__(", ".join(self.reason_codes))


def _valid_uuid_values(values) -> set[UUID]:
    result: set[UUID] = set()
    if not isinstance(values, list):
        return result
    for value in values:
        try:
            result.add(UUID(str(value)))
        except (AttributeError, TypeError, ValueError):
            continue
    return result


def _lineage_artifact_ids(*reference_lists) -> set[UUID]:
    artifact_ids: set[UUID] = set()
    for values in reference_lists:
        if not isinstance(values, list):
            raise PortfolioLineageIntegrityError("MALFORMED_SOURCE_ARTIFACT_REFERENCES")
        for value in values:
            try:
                artifact_ids.add(UUID(str(value)))
            except (AttributeError, TypeError, ValueError) as exc:
                raise PortfolioLineageIntegrityError("INVALID_SOURCE_ARTIFACT_REFERENCE") from exc
    if not artifact_ids:
        raise PortfolioLineageIntegrityError("MISSING_SOURCE_ARTIFACT_REFERENCES")
    return artifact_ids


@dataclass(frozen=True, slots=True)
class PortfolioReadScope:
    execution_mode: str
    scenario_id: ScenarioId

    @property
    def simulation(self) -> bool:
        return self.execution_mode != ExecutionMode.LIVE


@dataclass(frozen=True, slots=True)
class PortfolioClassificationSummary:
    product_count: int
    evaluated_product_count: int
    unevaluated_product_count: int
    detail_loaded_product_count: int
    category_counts: tuple[dict[str, object], ...]
    readiness_counts: tuple[dict[str, object], ...]


@dataclass(frozen=True, slots=True)
class SelectedHypothesisLineage:
    hypothesis: ProductMarketHypothesis
    backlog_item: OpportunityBacklogItem | None
    assessment: ProductPromotionAssessment
    gate_results: tuple[ProductPromotionGateResult, ...]
    portfolio_snapshot: PortfolioSnapshot
    product_snapshot: ProductSnapshot
    source_artifacts: tuple[AgentArtifact, ...]
    source_work_items: tuple[TeamWorkItem, ...]


def _apply_mode_scope(queryset: QuerySet, *, scope: PortfolioReadScope) -> QuerySet:
    if scope.execution_mode == ExecutionMode.LIVE:
        return queryset.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario__isnull=True,
        )
    return queryset.filter(
        execution_mode=scope.execution_mode,
        simulation=True,
        scenario_id=scope.scenario_id,
    )


def get_catalog_sync_state(*, organization_id: OrganizationId) -> CatalogPortfolioSyncState | None:
    return (
        CatalogPortfolioSyncState.objects.filter(organization_id=organization_id)
        .select_related("catalog_organization_link")
        .first()
    )


def list_simulation_scenarios(
    *,
    organization_id: OrganizationId,
    execution_mode: str,
    status: str | None = None,
) -> QuerySet[SimulationScenario]:
    queryset = SimulationScenario.objects.filter(
        organization_id=organization_id,
        execution_mode=execution_mode,
    )
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-created_at", "-version", "-id")


def get_simulation_scenario(
    *,
    organization_id: OrganizationId,
    scenario_id: UUID | str,
    execution_mode: str,
) -> SimulationScenario:
    return list_simulation_scenarios(
        organization_id=organization_id,
        execution_mode=execution_mode,
    ).get(id=scenario_id)


def _portfolio_snapshot_queryset(
    *, organization_id: OrganizationId, scope: PortfolioReadScope
) -> QuerySet[PortfolioSnapshot]:
    scoped_items = _apply_mode_scope(
        PortfolioSnapshotItem.objects.filter(organization_id=organization_id),
        scope=scope,
    ).order_by("ordinal", "id")
    scoped_assessments = (
        _apply_mode_scope(
            ProductPromotionAssessment.objects.filter(organization_id=organization_id),
            scope=scope,
        )
        .select_related("product_snapshot")
        .order_by("catalog_product_id", "assessment_version")
    )
    scoped_product_snapshots = _apply_mode_scope(
        ProductSnapshot.objects.filter(organization_id=organization_id),
        scope=scope,
    ).order_by("portfolio_snapshot_item__ordinal", "id")
    return (
        _apply_mode_scope(
            PortfolioSnapshot.objects.filter(organization_id=organization_id),
            scope=scope,
        )
        .select_related("scenario", "team_run", "catalog_organization_link")
        .prefetch_related(
            Prefetch("items", queryset=scoped_items, to_attr="api_items"),
            Prefetch(
                "product_promotion_assessments",
                queryset=scoped_assessments,
                to_attr="api_assessments",
            ),
            Prefetch(
                "product_snapshots",
                queryset=scoped_product_snapshots,
                to_attr="api_product_snapshots",
            ),
        )
    )


def list_portfolio_snapshots(
    *, organization_id: OrganizationId, scope: PortfolioReadScope
) -> QuerySet[PortfolioSnapshot]:
    return _portfolio_snapshot_queryset(
        organization_id=organization_id,
        scope=scope,
    ).order_by("-created_at", "-id")


def get_latest_portfolio_snapshot(
    *, organization_id: OrganizationId, scope: PortfolioReadScope
) -> PortfolioSnapshot | None:
    return list_portfolio_snapshots(
        organization_id=organization_id,
        scope=scope,
    ).first()


def get_portfolio_snapshot(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    portfolio_snapshot_id: UUID | str,
) -> PortfolioSnapshot:
    return _portfolio_snapshot_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=portfolio_snapshot_id)


def list_product_snapshots(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    portfolio_snapshot_id: UUID | str | None = None,
) -> QuerySet[ProductSnapshot]:
    queryset = _apply_mode_scope(
        ProductSnapshot.objects.filter(organization_id=organization_id),
        scope=scope,
    ).select_related("portfolio_snapshot", "portfolio_snapshot_item", "scenario")
    if portfolio_snapshot_id is not None:
        queryset = queryset.filter(portfolio_snapshot_id=portfolio_snapshot_id)
    return queryset.order_by("portfolio_snapshot_item__ordinal", "id")


def get_product_snapshot(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    product_snapshot_id: UUID | str,
) -> ProductSnapshot:
    return list_product_snapshots(
        organization_id=organization_id,
        scope=scope,
    ).get(id=product_snapshot_id)


def list_product_promotion_assessments(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    status: str | None = None,
    portfolio_snapshot_id: UUID | str | None = None,
) -> QuerySet[ProductPromotionAssessment]:
    queryset = _apply_mode_scope(
        ProductPromotionAssessment.objects.filter(organization_id=organization_id),
        scope=scope,
    ).select_related("portfolio_snapshot", "product_snapshot", "team_run", "mandate")
    if status is not None:
        queryset = queryset.filter(status=status)
    if portfolio_snapshot_id is not None:
        queryset = queryset.filter(portfolio_snapshot_id=portfolio_snapshot_id)
    return queryset.order_by("portfolio_snapshot_id", "catalog_product_id", "assessment_version")


def get_product_promotion_assessment(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    assessment_id: UUID | str,
) -> ProductPromotionAssessment:
    return list_product_promotion_assessments(
        organization_id=organization_id,
        scope=scope,
    ).get(id=assessment_id)


def list_assessment_gate_results(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    assessment: ProductPromotionAssessment,
) -> QuerySet[ProductPromotionGateResult]:
    gate_result_ids = _valid_uuid_values(assessment.gate_result_ids)
    return _apply_mode_scope(
        ProductPromotionGateResult.objects.filter(
            organization_id=organization_id,
            id__in=gate_result_ids,
            team_run_id=assessment.team_run_id,
            mandate_id=assessment.mandate_id,
            portfolio_snapshot_id=assessment.portfolio_snapshot_id,
            catalog_product_id=assessment.catalog_product_id,
            catalog_snapshot_id=assessment.catalog_snapshot_id,
            assessment_version=assessment.assessment_version,
        ),
        scope=scope,
    ).order_by("ordinal", "id")


def list_product_market_hypotheses(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    status: str | None = None,
) -> QuerySet[ProductMarketHypothesis]:
    queryset = _apply_mode_scope(
        ProductMarketHypothesis.objects.filter(organization_id=organization_id),
        scope=scope,
    ).select_related(
        "team",
        "mandate",
        "portfolio_snapshot",
        "product_snapshot",
        "product_promotion_assessment",
        "supersedes",
    )
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-product_market_score", "created_at", "id")


def get_product_market_hypothesis(
    *,
    organization_id: OrganizationId,
    scope: PortfolioReadScope,
    hypothesis_id: UUID | str,
) -> ProductMarketHypothesis:
    return list_product_market_hypotheses(
        organization_id=organization_id,
        scope=scope,
    ).get(id=hypothesis_id)


def list_opportunity_backlog(
    *, organization_id: OrganizationId, scope: PortfolioReadScope
) -> QuerySet[OpportunityBacklogItem]:
    return (
        _apply_mode_scope(
            OpportunityBacklogItem.objects.filter(organization_id=organization_id),
            scope=scope,
        )
        .select_related(
            "team",
            "hypothesis",
            "hypothesis__product_snapshot",
            "hypothesis__product_promotion_assessment",
            "last_team_run",
        )
        .order_by("-priority", "next_review_at", "id")
    )


def get_selected_hypothesis_lineage(
    *, organization_id: OrganizationId, scope: PortfolioReadScope
) -> SelectedHypothesisLineage | None:
    hypothesis = (
        list_product_market_hypotheses(
            organization_id=organization_id,
            scope=scope,
        )
        .filter(
            status__in=[
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
            ]
        )
        .first()
    )
    if hypothesis is None:
        return None

    assessment = hypothesis.product_promotion_assessment
    gate_results = tuple(
        list_assessment_gate_results(
            organization_id=organization_id,
            scope=scope,
            assessment=assessment,
        )
    )
    raw_artifact_refs = (
        hypothesis.source_artifact_ids,
        assessment.source_artifact_ids,
        *(gate.source_artifact_ids for gate in gate_results),
    )
    if not any(raw_artifact_refs):
        # LIVE 链（live_operational_services/live_hypothesis_services）的来源
        # 是真实 Catalog 快照（assessment.evidence_refs 引用 catalog snapshot），
        # 不产生 AgentArtifact/TeamWorkItem。全空引用不是 lineage 缺失，而是
        # 非 agent 产物来源形态：返回空 agent 产物集合，来源由 assessment
        # 序列化中的 evidence_refs 表达。引用非空但非法/不可解析仍 fail closed。
        return SelectedHypothesisLineage(
            hypothesis=hypothesis,
            backlog_item=(
                list_opportunity_backlog(
                    organization_id=organization_id,
                    scope=scope,
                )
                .filter(hypothesis_id=hypothesis.id)
                .first()
            ),
            assessment=assessment,
            gate_results=gate_results,
            portfolio_snapshot=hypothesis.portfolio_snapshot,
            product_snapshot=hypothesis.product_snapshot,
            source_artifacts=(),
            source_work_items=(),
        )
    artifact_ids = _lineage_artifact_ids(*raw_artifact_refs)
    artifacts = tuple(
        _apply_mode_scope(
            AgentArtifact.objects.filter(
                organization_id=organization_id,
                id__in=artifact_ids,
                team_run_id=assessment.team_run_id,
            ),
            scope=scope,
        )
        .select_related("work_item")
        .order_by("created_at", "id")
    )
    if {artifact.id for artifact in artifacts} != artifact_ids:
        raise PortfolioLineageIntegrityError("SOURCE_ARTIFACT_REFERENCE_UNRESOLVED")
    work_item_ids = {artifact.work_item_id for artifact in artifacts}
    work_items = tuple(
        _apply_mode_scope(
            TeamWorkItem.objects.filter(
                organization_id=organization_id,
                id__in=work_item_ids,
            ),
            scope=scope,
        ).order_by("created_at", "id")
    )
    if {work_item.id for work_item in work_items} != work_item_ids:
        raise PortfolioLineageIntegrityError("SOURCE_WORK_ITEM_REFERENCE_UNRESOLVED")
    backlog_item = (
        list_opportunity_backlog(
            organization_id=organization_id,
            scope=scope,
        )
        .filter(hypothesis_id=hypothesis.id)
        .first()
    )
    return SelectedHypothesisLineage(
        hypothesis=hypothesis,
        backlog_item=backlog_item,
        assessment=assessment,
        gate_results=gate_results,
        portfolio_snapshot=hypothesis.portfolio_snapshot,
        product_snapshot=hypothesis.product_snapshot,
        source_artifacts=artifacts,
        source_work_items=work_items,
    )


def summarize_portfolio_snapshot(
    *,
    snapshot: PortfolioSnapshot | None,
) -> PortfolioClassificationSummary:
    if snapshot is None:
        return PortfolioClassificationSummary(
            product_count=0,
            evaluated_product_count=0,
            unevaluated_product_count=0,
            detail_loaded_product_count=0,
            category_counts=(),
            readiness_counts=(),
        )

    prefetched_items = getattr(snapshot, "api_items", None)
    items = tuple(prefetched_items if prefetched_items is not None else snapshot.items.all())
    prefetched_assessments = getattr(snapshot, "api_assessments", None)
    assessments = tuple(
        prefetched_assessments
        if prefetched_assessments is not None
        else snapshot.product_promotion_assessments.all()
    )
    category_counter = Counter((item.category or "UNCATEGORIZED") for item in items)
    readiness_counter = Counter(assessment.status for assessment in assessments)
    evaluated_product_ids = {assessment.catalog_product_id for assessment in assessments}
    prefetched_product_snapshots = getattr(snapshot, "api_product_snapshots", None)
    detail_loaded_product_count = (
        len(prefetched_product_snapshots)
        if prefetched_product_snapshots is not None
        else snapshot.product_snapshots.count()
    )
    return PortfolioClassificationSummary(
        product_count=len(items),
        evaluated_product_count=len(evaluated_product_ids),
        unevaluated_product_count=max(0, len(items) - len(evaluated_product_ids)),
        detail_loaded_product_count=detail_loaded_product_count,
        category_counts=tuple(
            {"category": category, "count": count}
            for category, count in sorted(category_counter.items())
        ),
        readiness_counts=tuple(
            {"status": readiness, "count": count}
            for readiness, count in sorted(readiness_counter.items())
        ),
    )
