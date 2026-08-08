from __future__ import annotations

from asgiref.sync import async_to_sync
from rest_framework import status
from rest_framework.exceptions import NotFound, ParseError, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from common.exceptions import GrowthConflict, GrowthServiceUnavailable
from common.idempotency import require_idempotency_key
from organizations.models import OrganizationRole
from organizations.permissions import OrganizationContextPermission

from .gateway import CatalogPortfolioGatewayError
from .http_gateway import catalog_portfolio_gateway_from_settings
from .live_operational_services import (
    LiveOperationalCatalogStale,
    LiveOperationalIdempotencyConflict,
    LiveOperationalInProgress,
    LiveOperationalIntegrityError,
    LiveOperationalMaterializationError,
    LiveOperationalPermissionDenied,
    LiveOperationalScopeError,
    materialize_live_operational_product_truth,
)
from .live_readiness_services import (
    LiveReadinessCatalogNotReady,
    LiveReadinessIdempotencyConflict,
    LiveReadinessInProgress,
    LiveReadinessMaterializationError,
    LiveReadinessPermissionDenied,
    LiveReadinessStale,
    get_live_readiness_run_for_operator,
    materialize_live_portfolio_readiness,
)
from .models import (
    LiveReadinessRun,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductPromotionAssessment,
    ProductSnapshot,
    SimulationScenario,
)
from .pagination import paginate_queryset, paginated_payload
from .selectors import (
    PortfolioLineageIntegrityError,
    PortfolioReadScope,
    get_catalog_sync_state,
    get_latest_portfolio_snapshot,
    get_portfolio_snapshot,
    get_product_market_hypothesis,
    get_product_promotion_assessment,
    get_product_snapshot,
    get_selected_hypothesis_lineage,
    get_simulation_scenario,
    list_assessment_gate_results,
    list_opportunity_backlog,
    list_portfolio_snapshots,
    list_product_market_hypotheses,
    list_product_promotion_assessments,
    list_simulation_scenarios,
    summarize_portfolio_snapshot,
)
from .serializers import (
    AssessmentQuerySerializer,
    CatalogPortfolioSyncStateSerializer,
    HypothesisQuerySerializer,
    LiveOperationalMaterializationCreateSerializer,
    LiveReadinessMaterializationCreateSerializer,
    LiveReadinessRunSerializer,
    ModeScenarioQuerySerializer,
    OpportunityBacklogItemSerializer,
    OpportunityBacklogQuerySerializer,
    PortfolioSnapshotDetailSerializer,
    PortfolioSnapshotListQuerySerializer,
    PortfolioSnapshotQuerySerializer,
    PortfolioSnapshotSummarySerializer,
    ProductMarketHypothesisDetailSerializer,
    ProductMarketHypothesisSummarySerializer,
    ProductPromotionAssessmentDetailSerializer,
    ProductPromotionAssessmentSummarySerializer,
    ProductSnapshotCompactSerializer,
    ScenarioDetailQuerySerializer,
    ScenarioQuerySerializer,
    SimulationScenarioSerializer,
    SourceArtifactSummarySerializer,
    SourceWorkItemSummarySerializer,
    compact_reference_list,
)

OPERATOR_ROLES = {OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR}


class OrganizationPortfolioAPIView(APIView):
    permission_classes = [IsAuthenticated, OrganizationContextPermission]
    required_roles = tuple(OPERATOR_ROLES)


async def _materialize_with_configured_catalog_gateway(**kwargs):
    try:
        gateway = catalog_portfolio_gateway_from_settings()
    except (AttributeError, TypeError, ValueError) as exc:
        raise CatalogPortfolioGatewayError("Catalog HTTP gateway configuration is invalid") from exc
    try:
        return await materialize_live_portfolio_readiness(gateway=gateway, **kwargs)
    finally:
        await gateway.aclose()


async def _materialize_live_operational_with_configured_catalog_gateway(**kwargs):
    try:
        gateway = catalog_portfolio_gateway_from_settings()
    except (AttributeError, TypeError, ValueError) as exc:
        raise CatalogPortfolioGatewayError("Catalog HTTP gateway configuration is invalid") from exc
    try:
        return await materialize_live_operational_product_truth(gateway=gateway, **kwargs)
    finally:
        await gateway.aclose()


def _validated_query(request, serializer_class):
    serializer = serializer_class(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _read_scope(validated_query) -> PortfolioReadScope:
    return PortfolioReadScope(
        execution_mode=validated_query["execution_mode"],
        scenario_id=validated_query.get("scenario_id"),
    )


def _get_or_not_found(selector, **kwargs):
    try:
        return selector(**kwargs)
    except (
        PortfolioSnapshot.DoesNotExist,
        ProductSnapshot.DoesNotExist,
        ProductPromotionAssessment.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        SimulationScenario.DoesNotExist,
    ) as exc:
        raise NotFound("资源不存在。") from exc


def _scope_payload(scope: PortfolioReadScope) -> dict[str, object]:
    return {
        "execution_mode": scope.execution_mode,
        "simulation": scope.simulation,
        "scenario_id": scope.scenario_id,
    }


def _cursor_query_scope(validated_query, *field_names: str) -> dict[str, object]:
    scope: dict[str, object] = {}
    for field_name in field_names:
        value = validated_query.get(field_name)
        scope[field_name] = str(value) if value is not None else None
    return scope


def _paginated_response(
    request,
    *,
    queryset,
    serializer_class,
    resource: str,
    query,
    scope_fields: tuple[str, ...],
) -> Response:
    page = paginate_queryset(
        queryset,
        resource=resource,
        organization_id=request.organization.id,
        query_scope=_cursor_query_scope(query, *scope_fields),
        cursor=query.get("cursor"),
        requested_limit=query.get("limit"),
    )
    return Response(
        paginated_payload(
            page,
            serializer_class(page.items, many=True).data,
        )
    )


def _selected_lineage_or_conflict(*, organization_id, scope: PortfolioReadScope):
    try:
        return get_selected_hypothesis_lineage(
            organization_id=organization_id,
            scope=scope,
        )
    except PortfolioLineageIntegrityError as exc:
        reason_codes = ",".join(exc.reason_codes)
        raise GrowthConflict(
            detail=f"当前选择的产品—市场假设 lineage 不完整：{reason_codes}",
            code="portfolio_lineage_integrity_error",
        ) from exc


def _selected_lineage_payload(lineage, *, scope: PortfolioReadScope) -> dict[str, object]:
    team_run = lineage.assessment.team_run
    return {
        "scope": _scope_payload(scope),
        "hypothesis": ProductMarketHypothesisDetailSerializer(lineage.hypothesis).data,
        "backlog_item": (
            OpportunityBacklogItemSerializer(lineage.backlog_item).data
            if lineage.backlog_item is not None
            else None
        ),
        "product_snapshot": ProductSnapshotCompactSerializer(lineage.product_snapshot).data,
        "product_promotion_assessment": ProductPromotionAssessmentDetailSerializer(
            lineage.assessment,
            context={"gate_results": lineage.gate_results},
        ).data,
        "portfolio_snapshot": PortfolioSnapshotSummarySerializer(lineage.portfolio_snapshot).data,
        "team_run": {
            "id": team_run.id,
            "status": team_run.status,
            "outcome": team_run.outcome,
            "mandate_id": team_run.mandate_id,
            "mandate_version": team_run.mandate_version,
            "correlation_id": team_run.correlation_id,
            "started_at": team_run.started_at,
            "completed_at": team_run.completed_at,
        },
        "source_work_items": SourceWorkItemSummarySerializer(
            lineage.source_work_items,
            many=True,
        ).data,
        "source_artifacts": SourceArtifactSummarySerializer(
            lineage.source_artifacts,
            many=True,
        ).data,
    }


class LiveReadinessMaterializationListView(OrganizationPortfolioAPIView):
    """Materialize STRICT_V2 pre-assessments; never authorize a Study or delivery."""

    def post(self, request):
        idempotency_key = require_idempotency_key(request)
        serializer = LiveReadinessMaterializationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = async_to_sync(_materialize_with_configured_catalog_gateway)(
                organization=request.organization,
                actor=request.user,
                idempotency_key=idempotency_key,
                product_ids=serializer.validated_data["product_ids"],
                allowed_regions=serializer.validated_data["allowed_regions"],
                request_id=request.request_id,
            )
            run = get_live_readiness_run_for_operator(
                organization=request.organization,
                actor=request.user,
                run_id=result.run_id,
            )
        except LiveReadinessIdempotencyConflict as exc:
            raise GrowthConflict(str(exc), code="live_readiness_idempotency_conflict") from exc
        except LiveReadinessInProgress as exc:
            raise GrowthConflict(
                f"readiness 物化仍在执行，run_id={exc.run_id}",
                code="live_readiness_in_progress",
            ) from exc
        except LiveReadinessPermissionDenied as exc:
            raise PermissionDenied(str(exc), code="live_readiness_operator_required") from exc
        except LiveReadinessStale as exc:
            raise GrowthConflict(str(exc), code="live_readiness_reservation_stale") from exc
        except LiveReadinessCatalogNotReady as exc:
            raise GrowthServiceUnavailable(
                str(exc),
                code="live_readiness_catalog_not_ready",
            ) from exc
        except CatalogPortfolioGatewayError as exc:
            raise GrowthServiceUnavailable(
                "Catalog 只读边界暂不可用，未生成 readiness 评估。",
                code="catalog_portfolio_unavailable",
            ) from exc
        except ValueError as exc:
            raise ParseError(str(exc), code="live_readiness_request_invalid") from exc
        except LiveReadinessMaterializationError as exc:
            raise GrowthConflict(str(exc), code="live_readiness_materialization_failed") from exc
        return Response(
            LiveReadinessRunSerializer(run).data,
            status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK,
        )


class LiveReadinessMaterializationDetailView(OrganizationPortfolioAPIView):
    def get(self, request, run_id):
        try:
            run = get_live_readiness_run_for_operator(
                organization=request.organization,
                actor=request.user,
                run_id=run_id,
            )
        except LiveReadinessRun.DoesNotExist as exc:
            raise NotFound("资源不存在。") from exc
        except LiveReadinessPermissionDenied as exc:
            raise PermissionDenied(str(exc), code="live_readiness_operator_required") from exc
        return Response(LiveReadinessRunSerializer(run).data)


class LiveOperationalMaterializationListView(OrganizationPortfolioAPIView):
    """Materialize Mandate-bound LIVE ProductSnapshot truth with zero customer effects."""

    def post(self, request):
        idempotency_key = require_idempotency_key(request)
        serializer = LiveOperationalMaterializationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            result = async_to_sync(_materialize_live_operational_with_configured_catalog_gateway)(
                organization=request.organization,
                actor=request.user,
                mandate_id=serializer.validated_data["mandate_id"],
                runtime_binding_id=serializer.validated_data["runtime_binding_id"],
                idempotency_key=idempotency_key,
                request_id=request.request_id,
            )
        except LiveOperationalIdempotencyConflict as exc:
            raise GrowthConflict(
                str(exc),
                code="live_operational_idempotency_conflict",
            ) from exc
        except LiveOperationalInProgress as exc:
            raise GrowthConflict(
                str(exc),
                code="live_operational_in_progress",
            ) from exc
        except LiveOperationalPermissionDenied as exc:
            raise PermissionDenied(
                str(exc),
                code="live_operational_operator_required",
            ) from exc
        except LiveOperationalScopeError as exc:
            raise GrowthConflict(
                str(exc),
                code="live_operational_scope_invalid",
            ) from exc
        except LiveOperationalCatalogStale as exc:
            raise GrowthConflict(
                str(exc),
                code="live_operational_catalog_stale",
            ) from exc
        except LiveOperationalIntegrityError as exc:
            raise GrowthServiceUnavailable(
                "LIVE 产品事实物化结果未通过完整性校验。",
                code="live_operational_integrity_error",
            ) from exc
        except CatalogPortfolioGatewayError as exc:
            raise GrowthServiceUnavailable(
                "Catalog 只读边界暂不可用，未生成 LIVE 产品事实。",
                code="catalog_portfolio_unavailable",
            ) from exc
        except LiveOperationalMaterializationError as exc:
            raise GrowthConflict(
                str(exc),
                code="live_operational_materialization_failed",
            ) from exc
        if (
            result.customer_side_effects
            or result.source_fetch_count != 0
            or result.page_publish_count != 0
            or result.delivery_count != 0
        ):
            raise GrowthServiceUnavailable(
                "LIVE 产品事实物化返回了非零外部副作用计数。",
                code="live_operational_side_effect_invariant_failed",
            )
        return Response(
            {
                "team_run_ref": f"team-run:{result.team_run_id}",
                "portfolio_snapshot_ref": (f"portfolio-snapshot:{result.portfolio_snapshot_id}"),
                "assessment_refs": [
                    f"product-promotion-assessment:{assessment_id}"
                    for assessment_id in result.assessment_ids
                ],
                "status_counts": dict(result.status_counts),
                "product_count": result.product_count,
                "full_snapshot_count": result.full_snapshot_count,
                "gate_result_count": result.gate_result_count,
                "customer_side_effects": False,
                "source_fetch_count": result.source_fetch_count,
                "page_publish_count": result.page_publish_count,
                "delivery_count": result.delivery_count,
            },
            status=status.HTTP_201_CREATED if result.created else status.HTTP_200_OK,
        )


class SimulationScenarioListView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, ScenarioQuerySerializer)
        scenarios = list_simulation_scenarios(
            organization_id=request.organization.id,
            execution_mode=query["execution_mode"],
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=scenarios,
            serializer_class=SimulationScenarioSerializer,
            resource="simulation-scenarios.v1",
            query=query,
            scope_fields=("execution_mode", "status"),
        )


class SimulationScenarioDetailView(OrganizationPortfolioAPIView):
    def get(self, request, scenario_id):
        query = _validated_query(request, ScenarioDetailQuerySerializer)
        scenario = _get_or_not_found(
            get_simulation_scenario,
            organization_id=request.organization.id,
            scenario_id=scenario_id,
            execution_mode=query["execution_mode"],
        )
        return Response(SimulationScenarioSerializer(scenario).data)


class PortfolioDashboardView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        scope = _read_scope(query)
        scenario = None
        if scope.scenario_id is not None:
            scenario = _get_or_not_found(
                get_simulation_scenario,
                organization_id=request.organization.id,
                scenario_id=scope.scenario_id,
                execution_mode=scope.execution_mode,
            )
        sync_state = get_catalog_sync_state(organization_id=request.organization.id)
        snapshot = get_latest_portfolio_snapshot(
            organization_id=request.organization.id,
            scope=scope,
        )
        classification = summarize_portfolio_snapshot(snapshot=snapshot)
        hypotheses = list_product_market_hypotheses(
            organization_id=request.organization.id,
            scope=scope,
        )
        backlog = list_opportunity_backlog(
            organization_id=request.organization.id,
            scope=scope,
        )
        selected = _selected_lineage_or_conflict(
            organization_id=request.organization.id,
            scope=scope,
        )
        return Response(
            {
                "scope": _scope_payload(scope),
                "catalog_sync": (
                    CatalogPortfolioSyncStateSerializer(sync_state).data
                    if sync_state is not None
                    else None
                ),
                "scenario": (
                    SimulationScenarioSerializer(scenario).data if scenario is not None else None
                ),
                "latest_portfolio_snapshot": (
                    PortfolioSnapshotSummarySerializer(snapshot).data
                    if snapshot is not None
                    else None
                ),
                "product_classification": {
                    "product_count": classification.product_count,
                    "evaluated_product_count": classification.evaluated_product_count,
                    "unevaluated_product_count": classification.unevaluated_product_count,
                    "detail_loaded_product_count": classification.detail_loaded_product_count,
                    "by_category": classification.category_counts,
                    "by_readiness": classification.readiness_counts,
                },
                "hypothesis_count": hypotheses.count(),
                "opportunity_backlog_count": backlog.count(),
                "selected_hypothesis": (
                    ProductMarketHypothesisSummarySerializer(selected.hypothesis).data
                    if selected is not None
                    else None
                ),
                "selected_hypothesis_lineage": (
                    _selected_lineage_payload(selected, scope=scope)
                    if selected is not None
                    else None
                ),
            }
        )


class PortfolioSnapshotListView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, PortfolioSnapshotListQuerySerializer)
        snapshots = list_portfolio_snapshots(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        return _paginated_response(
            request,
            queryset=snapshots,
            serializer_class=PortfolioSnapshotSummarySerializer,
            resource="portfolio-snapshots.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id"),
        )


class CurrentPortfolioSnapshotView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, PortfolioSnapshotQuerySerializer)
        snapshot = get_latest_portfolio_snapshot(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        if snapshot is None:
            raise NotFound("资源不存在。")
        return Response(PortfolioSnapshotDetailSerializer(snapshot).data)


class PortfolioSnapshotDetailView(OrganizationPortfolioAPIView):
    def get(self, request, portfolio_snapshot_id):
        query = _validated_query(request, PortfolioSnapshotQuerySerializer)
        snapshot = _get_or_not_found(
            get_portfolio_snapshot,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            portfolio_snapshot_id=portfolio_snapshot_id,
        )
        return Response(PortfolioSnapshotDetailSerializer(snapshot).data)


class ProductSnapshotDetailView(OrganizationPortfolioAPIView):
    def get(self, request, product_snapshot_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        snapshot = _get_or_not_found(
            get_product_snapshot,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            product_snapshot_id=product_snapshot_id,
        )
        return Response(ProductSnapshotCompactSerializer(snapshot).data)


class ProductPromotionAssessmentListView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, AssessmentQuerySerializer)
        assessments = list_product_promotion_assessments(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
            portfolio_snapshot_id=query.get("portfolio_snapshot_id"),
        )
        return _paginated_response(
            request,
            queryset=assessments,
            serializer_class=ProductPromotionAssessmentSummarySerializer,
            resource="product-promotion-assessments.v1",
            query=query,
            scope_fields=(
                "execution_mode",
                "scenario_id",
                "status",
                "portfolio_snapshot_id",
            ),
        )


class ProductPromotionAssessmentDetailView(OrganizationPortfolioAPIView):
    def get(self, request, assessment_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        scope = _read_scope(query)
        assessment = _get_or_not_found(
            get_product_promotion_assessment,
            organization_id=request.organization.id,
            scope=scope,
            assessment_id=assessment_id,
        )
        gate_results = list_assessment_gate_results(
            organization_id=request.organization.id,
            scope=scope,
            assessment=assessment,
        )
        return Response(
            ProductPromotionAssessmentDetailSerializer(
                assessment,
                context={"gate_results": gate_results},
            ).data
        )


class ProductMarketHypothesisListView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, HypothesisQuerySerializer)
        hypotheses = list_product_market_hypotheses(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=hypotheses,
            serializer_class=ProductMarketHypothesisSummarySerializer,
            resource="product-market-hypotheses.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id", "status"),
        )


class ProductMarketHypothesisDetailView(OrganizationPortfolioAPIView):
    def get(self, request, hypothesis_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        hypothesis = _get_or_not_found(
            get_product_market_hypothesis,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            hypothesis_id=hypothesis_id,
        )
        return Response(ProductMarketHypothesisDetailSerializer(hypothesis).data)


class ProductMarketHypothesisEvidenceView(OrganizationPortfolioAPIView):
    def get(self, request, hypothesis_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        hypothesis = _get_or_not_found(
            get_product_market_hypothesis,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            hypothesis_id=hypothesis_id,
        )
        return Response(
            {
                "hypothesis_id": hypothesis.id,
                "execution_mode": hypothesis.execution_mode,
                "simulation": hypothesis.simulation,
                "scenario_id": hypothesis.scenario_id,
                "supporting_evidence": compact_reference_list(hypothesis.supporting_evidence),
                "assumptions": hypothesis.assumptions,
                "unknowns": hypothesis.unknowns,
                "risks": hypothesis.risks,
                "product_market_gates": hypothesis.product_market_gates,
                "source_artifact_ids": hypothesis.source_artifact_ids,
            }
        )


class OpportunityBacklogListView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, OpportunityBacklogQuerySerializer)
        items = list_opportunity_backlog(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        return _paginated_response(
            request,
            queryset=items,
            serializer_class=OpportunityBacklogItemSerializer,
            resource="opportunity-backlog.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id"),
        )


class SelectedHypothesisLineageView(OrganizationPortfolioAPIView):
    def get(self, request):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        scope = _read_scope(query)
        lineage = _selected_lineage_or_conflict(
            organization_id=request.organization.id,
            scope=scope,
        )
        if lineage is None:
            raise NotFound("当前执行上下文尚无已选择的产品—市场假设。")
        return Response(_selected_lineage_payload(lineage, scope=scope))
