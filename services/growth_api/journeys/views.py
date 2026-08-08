from __future__ import annotations

from typing import NoReturn

from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from audit.models import AuditEvent
from common.exceptions import GrowthConflict, GrowthServiceUnavailable
from common.idempotency import require_idempotency_key
from experiments.models import (
    AutopilotCampaign,
    GraduationDecision,
    GrowthProgram,
    MarketExperiment,
)
from organizations.models import OrganizationRole
from organizations.permissions import OrganizationContextPermission
from portfolio.pagination import paginate_queryset, paginated_payload

from .handoff_services import (
    HandoffApplicationError,
    accept_handoff,
    resolve_handoff,
)
from .models import (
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
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    ScoreComponent,
)
from .selectors import (
    JourneyReadScope,
    get_autopilot_campaign,
    get_budget_status_view,
    get_growth_program,
    get_handoff,
    get_latest_graduation_decision,
    get_latest_strategy_decision,
    get_market_experiment,
    get_prospect_journey,
    get_prospect_journey_timeline,
    get_provider_health_view,
    list_autopilot_campaigns,
    list_growth_programs,
    list_handoffs,
    list_market_experiments,
    list_prospect_journeys,
)
from .serializers import (
    AutomationStopLatchSerializer,
    AutopilotCampaignJourneysQuerySerializer,
    AutopilotCampaignListQuerySerializer,
    AutopilotCampaignSerializer,
    BudgetReservationSerializer,
    ChannelEndpointSerializer,
    DeliveryAttemptSerializer,
    EmptyHandoffCommandSerializer,
    EmptySandboxSmtpCanarySubmitSerializer,
    EngagementEventSerializer,
    EvidenceObjectSerializer,
    FollowupScheduleSerializer,
    FrequencyReservationSerializer,
    GateResultSerializer,
    GraduationDecisionSerializer,
    GrowthProgramCampaignsQuerySerializer,
    GrowthProgramListQuerySerializer,
    GrowthProgramSerializer,
    HandoffCommandResponseSerializer,
    HandoffListQuerySerializer,
    HandoffResolveCommandSerializer,
    HandoffSerializer,
    JourneyAuditEventSerializer,
    MarketExperimentCampaignsQuerySerializer,
    MarketExperimentListQuerySerializer,
    MarketExperimentSerializer,
    MessageVersionSerializer,
    ModeScenarioQuerySerializer,
    PersonalizedPageVersionSerializer,
    PolicyDecisionRecordSerializer,
    ProspectJourneyDetailSerializer,
    ProspectJourneyListQuerySerializer,
    ProspectJourneySummarySerializer,
    SandboxSmtpCanaryMaterializeSerializer,
    SandboxSmtpCanaryResponseSerializer,
    ScoreComponentSerializer,
    SearchRoundStrategyDecisionSerializer,
)
from .smtp_canary_services import (
    SmtpCanaryApplicationError,
    materialize_sandbox_smtp_canary,
    submit_sandbox_smtp_canary,
)

OPERATOR_ROLES = {OrganizationRole.ORG_ADMIN, OrganizationRole.OPERATOR}


class OrganizationJourneyAPIView(APIView):
    permission_classes = [IsAuthenticated, OrganizationContextPermission]
    required_roles = tuple(OPERATOR_ROLES)


def _raise_smtp_canary_error(exc: SmtpCanaryApplicationError) -> NoReturn:
    exception_type = GrowthServiceUnavailable if exc.unavailable else GrowthConflict
    raise exception_type(detail=exc.message, code=exc.reason_code.lower()) from exc


def _smtp_canary_response(*, result) -> Response:
    attempt = DeliveryAttempt.objects.get(id=result.attempt_id)
    payload = SandboxSmtpCanaryResponseSerializer(
        {
            "attempt": attempt,
            "created": result.created,
            "replayed": result.replayed,
        }
    ).data
    return Response(payload, status=201 if result.created else 200)


def _validated_query(request, serializer_class):
    serializer = serializer_class(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _read_scope(validated_query) -> JourneyReadScope:
    return JourneyReadScope(
        execution_mode=validated_query["execution_mode"],
        scenario_id=validated_query.get("scenario_id"),
    )


def _get_or_not_found(selector, **kwargs):
    try:
        return selector(**kwargs)
    except (
        MarketExperiment.DoesNotExist,
        GraduationDecision.DoesNotExist,
        GrowthProgram.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        ProspectJourney.DoesNotExist,
        Handoff.DoesNotExist,
    ) as exc:
        raise NotFound("资源不存在。") from exc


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


class MarketExperimentListView(OrganizationJourneyAPIView):
    def get(self, request):
        query = _validated_query(request, MarketExperimentListQuerySerializer)
        experiments = list_market_experiments(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=experiments,
            serializer_class=MarketExperimentSerializer,
            resource="market-experiments.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id", "status"),
        )


class MarketExperimentDetailView(OrganizationJourneyAPIView):
    def get(self, request, experiment_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        experiment = _get_or_not_found(
            get_market_experiment,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            experiment_id=experiment_id,
        )
        return Response(MarketExperimentSerializer(experiment).data)


class MarketExperimentGraduationDecisionView(OrganizationJourneyAPIView):
    def get(self, request, experiment_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        scope = _read_scope(query)
        _get_or_not_found(
            get_market_experiment,
            organization_id=request.organization.id,
            scope=scope,
            experiment_id=experiment_id,
        )
        decision = _get_or_not_found(
            get_latest_graduation_decision,
            organization_id=request.organization.id,
            scope=scope,
            experiment_id=experiment_id,
        )
        return Response(GraduationDecisionSerializer(decision).data)


class MarketExperimentCampaignsView(OrganizationJourneyAPIView):
    def get(self, request, experiment_id):
        query = _validated_query(request, MarketExperimentCampaignsQuerySerializer)
        scope = _read_scope(query)
        _get_or_not_found(
            get_market_experiment,
            organization_id=request.organization.id,
            scope=scope,
            experiment_id=experiment_id,
        )
        campaigns = list_autopilot_campaigns(
            organization_id=request.organization.id,
            scope=scope,
            status=query.get("status"),
            experiment_id=experiment_id,
        )
        return _paginated_response(
            request,
            queryset=campaigns,
            serializer_class=AutopilotCampaignSerializer,
            resource="market-experiment-campaigns.v1",
            query={**query, "experiment_id": experiment_id},
            scope_fields=("execution_mode", "scenario_id", "status", "experiment_id"),
        )


class GrowthProgramListView(OrganizationJourneyAPIView):
    def get(self, request):
        query = _validated_query(request, GrowthProgramListQuerySerializer)
        programs = list_growth_programs(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=programs,
            serializer_class=GrowthProgramSerializer,
            resource="growth-programs.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id", "status"),
        )


class GrowthProgramDetailView(OrganizationJourneyAPIView):
    def get(self, request, growth_program_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        program = _get_or_not_found(
            get_growth_program,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            growth_program_id=growth_program_id,
        )
        return Response(GrowthProgramSerializer(program).data)


class GrowthProgramCampaignsView(OrganizationJourneyAPIView):
    def get(self, request, growth_program_id):
        query = _validated_query(request, GrowthProgramCampaignsQuerySerializer)
        scope = _read_scope(query)
        _get_or_not_found(
            get_growth_program,
            organization_id=request.organization.id,
            scope=scope,
            growth_program_id=growth_program_id,
        )
        campaigns = list_autopilot_campaigns(
            organization_id=request.organization.id,
            scope=scope,
            status=query.get("status"),
            growth_program_id=growth_program_id,
        )
        return _paginated_response(
            request,
            queryset=campaigns,
            serializer_class=AutopilotCampaignSerializer,
            resource="growth-program-campaigns.v1",
            query={**query, "growth_program_id": growth_program_id},
            scope_fields=("execution_mode", "scenario_id", "status", "growth_program_id"),
        )


class AutopilotCampaignListView(OrganizationJourneyAPIView):
    def get(self, request):
        query = _validated_query(request, AutopilotCampaignListQuerySerializer)
        campaigns = list_autopilot_campaigns(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
            experiment_id=query.get("experiment_id"),
            growth_program_id=query.get("growth_program_id"),
        )
        return _paginated_response(
            request,
            queryset=campaigns,
            serializer_class=AutopilotCampaignSerializer,
            resource="autopilot-campaigns.v1",
            query=query,
            scope_fields=(
                "execution_mode",
                "scenario_id",
                "status",
                "experiment_id",
                "growth_program_id",
            ),
        )


class AutopilotCampaignDetailView(OrganizationJourneyAPIView):
    def get(self, request, campaign_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        campaign = _get_or_not_found(
            get_autopilot_campaign,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            campaign_id=campaign_id,
        )
        return Response(AutopilotCampaignSerializer(campaign).data)


class AutopilotCampaignJourneysView(OrganizationJourneyAPIView):
    def get(self, request, campaign_id):
        query = _validated_query(request, AutopilotCampaignJourneysQuerySerializer)
        scope = _read_scope(query)
        _get_or_not_found(
            get_autopilot_campaign,
            organization_id=request.organization.id,
            scope=scope,
            campaign_id=campaign_id,
        )
        journeys = list_prospect_journeys(
            organization_id=request.organization.id,
            scope=scope,
            campaign_id=campaign_id,
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=journeys,
            serializer_class=ProspectJourneySummarySerializer,
            resource="autopilot-campaign-journeys.v1",
            query={**query, "campaign_id": campaign_id},
            scope_fields=("execution_mode", "scenario_id", "campaign_id", "status"),
        )


class ProspectJourneyListView(OrganizationJourneyAPIView):
    def get(self, request):
        query = _validated_query(request, ProspectJourneyListQuerySerializer)
        journeys = list_prospect_journeys(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            campaign_id=query.get("campaign_id"),
            status=query.get("status"),
        )
        return _paginated_response(
            request,
            queryset=journeys,
            serializer_class=ProspectJourneySummarySerializer,
            resource="prospect-journeys.v1",
            query=query,
            scope_fields=("execution_mode", "scenario_id", "campaign_id", "status"),
        )


class LatestSearchRoundStrategyView(OrganizationJourneyAPIView):
    """Read-only latest deterministic search-round strategy decision.

    Surfaces the settlement of the last bounded research round for the
    current LIVE scope: ITERATE (source switch scheduled), INCONCLUSIVE
    (source exhausted without net-new candidates) or STOP (terminal or
    ambiguous network attempt).  Non-LIVE scopes always receive null.
    """

    def get(self, request):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        decision = get_latest_strategy_decision(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        if decision is None:
            return Response({"latest": None})
        return Response(
            {
                "latest": SearchRoundStrategyDecisionSerializer(
                    {
                        "search_run_id": decision.search_run_id,
                        "round_number": decision.round_number,
                        "run_status": decision.search_run.status,
                        "action": decision.action,
                        "reason_codes": decision.reason_codes,
                        "decision_input_hash": decision.decision_input_hash,
                        "decision_hash": decision.decision_hash,
                        "next_query_strategy_hash": decision.next_query_strategy_hash,
                        "next_scheduled_for": decision.next_scheduled_for,
                        "evaluated_at": decision.evaluated_at,
                    }
                ).data
            }
        )


class ProspectJourneyDetailView(OrganizationJourneyAPIView):
    def get(self, request, journey_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        journey = _get_or_not_found(
            get_prospect_journey,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            journey_id=journey_id,
        )
        return Response(ProspectJourneyDetailSerializer(journey).data)


class ProspectJourneyTimelineView(OrganizationJourneyAPIView):
    def get(self, request, journey_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        try:
            entries = get_prospect_journey_timeline(
                organization_id=request.organization.id,
                scope=_read_scope(query),
                journey_id=journey_id,
            )
        except ProspectJourney.DoesNotExist as exc:
            raise NotFound("资源不存在。") from exc
        return Response(
            [
                {
                    "resource_type": entry.resource_type,
                    "resource_id": entry.resource.pk,
                    "occurred_at": entry.occurred_at,
                    "resource": _serialize_timeline_resource(entry.resource),
                }
                for entry in entries
            ]
        )


class SandboxSmtpCanaryMaterializeView(OrganizationJourneyAPIView):
    def post(self, request, journey_id):
        body = SandboxSmtpCanaryMaterializeSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            result = materialize_sandbox_smtp_canary(
                organization_id=request.organization.id,
                journey_id=journey_id,
                channel_endpoint_id=body.validated_data["channel_endpoint_id"],
                message_version_id=body.validated_data["message_version_id"],
                policy_decision_id=body.validated_data.get("policy_decision_id"),
                message_document=body.validated_data["message_document"],
                unsubscribe_url=body.validated_data["unsubscribe_url"],
                idempotency_key=require_idempotency_key(request),
                actor=request.user,
                request_id=request.request_id,
            )
        except SmtpCanaryApplicationError as exc:
            _raise_smtp_canary_error(exc)
        return _smtp_canary_response(result=result)


class SandboxSmtpCanarySubmitView(OrganizationJourneyAPIView):
    def post(self, request, attempt_id):
        body = EmptySandboxSmtpCanarySubmitSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            result = submit_sandbox_smtp_canary(
                organization_id=request.organization.id,
                attempt_id=attempt_id,
                idempotency_key=require_idempotency_key(request),
                actor=request.user,
                request_id=request.request_id,
            )
        except SmtpCanaryApplicationError as exc:
            _raise_smtp_canary_error(exc)
        return _smtp_canary_response(result=result)


class HandoffListView(OrganizationJourneyAPIView):
    def get(self, request):
        query = _validated_query(request, HandoffListQuerySerializer)
        handoffs = list_handoffs(
            organization_id=request.organization.id,
            scope=_read_scope(query),
            status=query.get("status"),
            handoff_type=query.get("handoff_type"),
            journey_id=query.get("journey_id"),
        )
        return _paginated_response(
            request,
            queryset=handoffs,
            serializer_class=HandoffSerializer,
            resource="handoffs.v1",
            query=query,
            scope_fields=(
                "execution_mode",
                "scenario_id",
                "status",
                "handoff_type",
                "journey_id",
            ),
        )


class HandoffDetailView(OrganizationJourneyAPIView):
    def get(self, request, handoff_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        handoff = _get_or_not_found(
            get_handoff,
            organization_id=request.organization.id,
            scope=_read_scope(query),
            handoff_id=handoff_id,
        )
        return Response(HandoffSerializer(handoff).data)


def _raise_handoff_application_error(exc: HandoffApplicationError) -> NoReturn:
    code = exc.reason_code.lower()
    if exc.reason_code in {"HANDOFF_NOT_FOUND", "HANDOFF_ORGANIZATION_NOT_FOUND"}:
        raise NotFound("资源不存在。") from exc
    if exc.reason_code == "HANDOFF_MEMBERSHIP_REQUIRED":
        raise PermissionDenied(exc.message, code=code) from exc
    raise GrowthConflict(exc.message, code=code) from exc


def _handoff_command_response(
    request,
    *,
    scope: JourneyReadScope,
    result,
) -> Response:
    handoff = _get_or_not_found(
        get_handoff,
        organization_id=request.organization.id,
        scope=scope,
        handoff_id=result.handoff_id,
    )
    return Response(
        HandoffCommandResponseSerializer(
            {
                "handoff": handoff,
                "journey": handoff.journey if handoff.journey_id is not None else None,
                "replayed": result.replayed,
            }
        ).data
    )


class HandoffAcceptView(OrganizationJourneyAPIView):
    def post(self, request, handoff_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        body = EmptyHandoffCommandSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        scope = _read_scope(query)
        try:
            result = accept_handoff(
                organization_id=request.organization.id,
                handoff_id=handoff_id,
                execution_mode=scope.execution_mode,
                scenario_id=scope.scenario_id,
                actor=request.user,
                idempotency_key=require_idempotency_key(request),
                request_id=request.request_id,
            )
        except HandoffApplicationError as exc:
            _raise_handoff_application_error(exc)
        return _handoff_command_response(request, scope=scope, result=result)


class HandoffResolveView(OrganizationJourneyAPIView):
    def post(self, request, handoff_id):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        body = HandoffResolveCommandSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        scope = _read_scope(query)
        try:
            result = resolve_handoff(
                organization_id=request.organization.id,
                handoff_id=handoff_id,
                execution_mode=scope.execution_mode,
                scenario_id=scope.scenario_id,
                actor=request.user,
                idempotency_key=require_idempotency_key(request),
                resolution_action=body.validated_data["action"],
                request_id=request.request_id,
            )
        except HandoffApplicationError as exc:
            _raise_handoff_application_error(exc)
        return _handoff_command_response(request, scope=scope, result=result)


def _serialize_timeline_resource(resource):
    if isinstance(resource, ProspectJourney):
        return ProspectJourneySummarySerializer(resource).data
    if isinstance(resource, EvidenceObject):
        return EvidenceObjectSerializer(resource).data
    if isinstance(resource, GateResult):
        return GateResultSerializer(resource).data
    if isinstance(resource, ScoreComponent):
        return ScoreComponentSerializer(resource).data
    if isinstance(resource, ChannelEndpoint):
        return ChannelEndpointSerializer(resource).data
    if isinstance(resource, PersonalizedPageVersion):
        return PersonalizedPageVersionSerializer(resource).data
    if isinstance(resource, MessageVersion):
        return MessageVersionSerializer(resource).data
    if isinstance(resource, PolicyDecisionRecord):
        return PolicyDecisionRecordSerializer(resource).data
    if isinstance(resource, DeliveryAttempt):
        return DeliveryAttemptSerializer(resource).data
    if isinstance(resource, EngagementEvent):
        return EngagementEventSerializer(resource).data
    if isinstance(resource, AutomationStopLatch):
        return AutomationStopLatchSerializer(resource).data
    if isinstance(resource, FollowupSchedule):
        return FollowupScheduleSerializer(resource).data
    if isinstance(resource, Handoff):
        return HandoffSerializer(resource).data
    if isinstance(resource, BudgetReservation):
        return BudgetReservationSerializer(resource).data
    if isinstance(resource, FrequencyReservation):
        return FrequencyReservationSerializer(resource).data
    if isinstance(resource, AuditEvent):
        return JourneyAuditEventSerializer(resource).data
    raise TypeError(f"unsupported journey timeline resource: {type(resource)!r}")


class ProviderHealthView(OrganizationJourneyAPIView):
    """Real Provider health: durable delivery/event activity per provider.

    Every counter is aggregated from persisted DeliveryAttempt and
    EngagementEvent rows in the requested mode scope - never from fixtures or
    the simulation ledger.  The runtime section mirrors the active binding
    heartbeat so a stopped binding reads as unhealthy without external probes.
    """

    def get(self, request):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        payload = get_provider_health_view(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        return Response(payload)


class BudgetStatusView(OrganizationJourneyAPIView):
    """Mandate budget usage for the operations dashboard.

    EXHAUSTED mirrors the deterministic signal the outcome decision maps to a
    PAUSE recommendation; the dashboard never mints or reserves budget, it
    only reads reservations.
    """

    def get(self, request):
        query = _validated_query(request, ModeScenarioQuerySerializer)
        payload = get_budget_status_view(
            organization_id=request.organization.id,
            scope=_read_scope(query),
        )
        return Response(payload)
