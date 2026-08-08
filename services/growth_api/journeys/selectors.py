from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from django.db.models import Count, Max, Prefetch, Q, QuerySet, Sum

from audit.models import AuditEvent
from experiments.models import (
    AutopilotCampaign,
    GraduationDecision,
    GrowthProgram,
    MarketExperiment,
)
from market_research.models import LiveShadowStrategyDecision
from team_runtime.models import TeamRuntimeBinding
from teams.models import ExecutionMode, GrowthMandate, MandateStatus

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
    ReservationStatus,
    ScoreComponent,
)

OrganizationId = UUID | str
ScenarioId = UUID | str | None
TimelineResource = (
    ProspectJourney
    | EvidenceObject
    | GateResult
    | ScoreComponent
    | ChannelEndpoint
    | PersonalizedPageVersion
    | MessageVersion
    | PolicyDecisionRecord
    | DeliveryAttempt
    | EngagementEvent
    | AutomationStopLatch
    | FollowupSchedule
    | Handoff
    | BudgetReservation
    | FrequencyReservation
    | AuditEvent
)
JourneyTimelineResourceType = Literal[
    "JOURNEY",
    "EVIDENCE",
    "GATE_RESULT",
    "SCORE_COMPONENT",
    "CHANNEL_ENDPOINT",
    "PAGE_VERSION",
    "MESSAGE_VERSION",
    "POLICY_DECISION",
    "DELIVERY_ATTEMPT",
    "ENGAGEMENT_EVENT",
    "STOP_LATCH",
    "FOLLOWUP_SCHEDULE",
    "HANDOFF",
    "BUDGET_RESERVATION",
    "FREQUENCY_RESERVATION",
    "AUDIT_EVENT",
]


@dataclass(frozen=True, slots=True)
class JourneyReadScope:
    execution_mode: str
    scenario_id: ScenarioId

    @property
    def simulation(self) -> bool:
        return self.execution_mode != ExecutionMode.LIVE


@dataclass(frozen=True, slots=True)
class JourneyTimelineEntry:
    resource_type: JourneyTimelineResourceType
    occurred_at: datetime
    resource: TimelineResource


def _direct_scope_q(scope: JourneyReadScope, *, prefix: str = "") -> Q:
    if prefix:
        prefix = f"{prefix}__"
    if scope.execution_mode == ExecutionMode.LIVE:
        return Q(
            **{
                f"{prefix}execution_mode": ExecutionMode.LIVE,
                f"{prefix}simulation": False,
                f"{prefix}scenario__isnull": True,
            }
        )
    return Q(
        **{
            f"{prefix}execution_mode": scope.execution_mode,
            f"{prefix}simulation": True,
            f"{prefix}scenario_id": scope.scenario_id,
        }
    )


def _runtime_scope_q(scope: JourneyReadScope, *, prefix: str) -> Q:
    if scope.execution_mode == ExecutionMode.LIVE:
        return Q(
            **{
                f"{prefix}__execution_mode": ExecutionMode.LIVE,
                f"{prefix}__simulation": False,
                f"{prefix}__scenario_id__isnull": True,
            }
        )
    return Q(
        **{
            f"{prefix}__execution_mode": scope.execution_mode,
            f"{prefix}__simulation": True,
            f"{prefix}__scenario_id": scope.scenario_id,
        }
    )


def _nullable_related_scope_q(
    scope: JourneyReadScope,
    *,
    relation: str,
    organization_id: OrganizationId,
) -> Q:
    return Q(**{f"{relation}__isnull": True}) | (
        Q(**{f"{relation}__organization_id": organization_id})
        & _direct_scope_q(scope, prefix=relation)
    )


def _market_experiment_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[MarketExperiment]:
    return (
        MarketExperiment.objects.filter(
            _direct_scope_q(scope),
            _direct_scope_q(scope, prefix="hypothesis"),
            _direct_scope_q(scope, prefix="product_snapshot"),
            _runtime_scope_q(scope, prefix="runtime_binding"),
            organization_id=organization_id,
            team__organization_id=organization_id,
            mandate__organization_id=organization_id,
            mandate__execution_mode=scope.execution_mode,
            hypothesis__organization_id=organization_id,
            product_snapshot__organization_id=organization_id,
            runtime_binding__organization_id=organization_id,
        )
        .select_related(
            "team",
            "mandate",
            "hypothesis",
            "product_snapshot",
            "runtime_binding",
            "scenario",
        )
        .distinct()
    )


def list_market_experiments(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    status: str | None = None,
) -> QuerySet[MarketExperiment]:
    queryset = _market_experiment_queryset(organization_id=organization_id, scope=scope)
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-created_at", "-id")


def get_market_experiment(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    experiment_id: UUID | str,
) -> MarketExperiment:
    return _market_experiment_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=experiment_id)


def _graduation_decision_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[GraduationDecision]:
    return (
        GraduationDecision.objects.filter(
            _direct_scope_q(scope),
            _direct_scope_q(scope, prefix="experiment"),
            _direct_scope_q(scope, prefix="hypothesis"),
            organization_id=organization_id,
            experiment__organization_id=organization_id,
            mandate__organization_id=organization_id,
            mandate__execution_mode=scope.execution_mode,
            hypothesis__organization_id=organization_id,
        )
        .filter(
            Q(recommendation_artifact__isnull=True)
            | (
                Q(recommendation_artifact__organization_id=organization_id)
                & _runtime_scope_q(scope, prefix="recommendation_artifact")
            ),
            _nullable_related_scope_q(
                scope,
                relation="supersedes",
                organization_id=organization_id,
            ),
        )
        .select_related(
            "experiment",
            "mandate",
            "hypothesis",
            "recommendation_artifact",
            "supersedes",
            "scenario",
        )
        .distinct()
    )


def get_latest_graduation_decision(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    experiment_id: UUID | str,
) -> GraduationDecision:
    return (
        _graduation_decision_queryset(
            organization_id=organization_id,
            scope=scope,
        )
        .filter(experiment_id=experiment_id)
        .latest("decision_version", "created_at", "id")
    )


def _growth_program_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[GrowthProgram]:
    return (
        GrowthProgram.objects.filter(
            _direct_scope_q(scope),
            _direct_scope_q(scope, prefix="source_experiment"),
            _direct_scope_q(scope, prefix="hypothesis"),
            _direct_scope_q(scope, prefix="product_snapshot"),
            _runtime_scope_q(scope, prefix="runtime_binding"),
            organization_id=organization_id,
            team__organization_id=organization_id,
            mandate__organization_id=organization_id,
            mandate__execution_mode=scope.execution_mode,
            source_experiment__organization_id=organization_id,
            hypothesis__organization_id=organization_id,
            product_snapshot__organization_id=organization_id,
            runtime_binding__organization_id=organization_id,
        )
        .select_related(
            "team",
            "mandate",
            "source_experiment",
            "hypothesis",
            "product_snapshot",
            "runtime_binding",
            "scenario",
        )
        .distinct()
    )


def list_growth_programs(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    status: str | None = None,
) -> QuerySet[GrowthProgram]:
    queryset = _growth_program_queryset(organization_id=organization_id, scope=scope)
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-created_at", "-id")


def get_growth_program(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    growth_program_id: UUID | str,
) -> GrowthProgram:
    return _growth_program_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=growth_program_id)


def _campaign_parent_scope_q(scope: JourneyReadScope) -> Q:
    experiment_scope = Q(experiment__isnull=True) | (
        Q(experiment__isnull=False) & _direct_scope_q(scope, prefix="experiment")
    )
    program_scope = Q(growth_program__isnull=True) | (
        Q(growth_program__isnull=False) & _direct_scope_q(scope, prefix="growth_program")
    )
    return experiment_scope & program_scope


def _campaign_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[AutopilotCampaign]:
    return (
        AutopilotCampaign.objects.filter(
            _direct_scope_q(scope),
            _direct_scope_q(scope, prefix="hypothesis"),
            _direct_scope_q(scope, prefix="product_snapshot"),
            _runtime_scope_q(scope, prefix="runtime_binding"),
            _campaign_parent_scope_q(scope),
            organization_id=organization_id,
            team__organization_id=organization_id,
            mandate__organization_id=organization_id,
            mandate__execution_mode=scope.execution_mode,
            hypothesis__organization_id=organization_id,
            product_snapshot__organization_id=organization_id,
            runtime_binding__organization_id=organization_id,
        )
        .filter(
            Q(experiment__isnull=True) | Q(experiment__organization_id=organization_id),
            Q(growth_program__isnull=True) | Q(growth_program__organization_id=organization_id),
        )
        .select_related(
            "team",
            "mandate",
            "hypothesis",
            "experiment",
            "growth_program",
            "product_snapshot",
            "runtime_binding",
            "scenario",
        )
        .distinct()
    )


def list_autopilot_campaigns(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    status: str | None = None,
    experiment_id: UUID | str | None = None,
    growth_program_id: UUID | str | None = None,
) -> QuerySet[AutopilotCampaign]:
    queryset = _campaign_queryset(organization_id=organization_id, scope=scope)
    if status is not None:
        queryset = queryset.filter(status=status)
    if experiment_id is not None:
        queryset = queryset.filter(experiment_id=experiment_id)
    if growth_program_id is not None:
        queryset = queryset.filter(growth_program_id=growth_program_id)
    return queryset.order_by("-created_at", "-id")


def get_autopilot_campaign(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    campaign_id: UUID | str,
) -> AutopilotCampaign:
    return _campaign_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=campaign_id)


def _scoped_journey_children(
    model,
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    ordering: tuple[str, ...],
):
    return model.objects.filter(
        _direct_scope_q(scope),
        _direct_scope_q(scope, prefix="journey"),
        organization_id=organization_id,
        journey__organization_id=organization_id,
    ).order_by(*ordering)


def _journey_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[ProspectJourney]:
    return (
        ProspectJourney.objects.filter(
            _direct_scope_q(scope),
            _direct_scope_q(scope, prefix="campaign"),
            _direct_scope_q(scope, prefix="hypothesis"),
            _direct_scope_q(scope, prefix="product_snapshot"),
            _runtime_scope_q(scope, prefix="runtime_binding"),
            _nullable_related_scope_q(
                scope,
                relation="personalized_page_version",
                organization_id=organization_id,
            ),
            _nullable_related_scope_q(
                scope,
                relation="latest_policy_decision",
                organization_id=organization_id,
            ),
            _nullable_related_scope_q(
                scope,
                relation="latest_delivery_attempt",
                organization_id=organization_id,
            ),
            _nullable_related_scope_q(
                scope,
                relation="latest_engagement_event",
                organization_id=organization_id,
            ),
            _nullable_related_scope_q(
                scope,
                relation="followup_schedule",
                organization_id=organization_id,
            ),
            _nullable_related_scope_q(
                scope,
                relation="handoff",
                organization_id=organization_id,
            ),
            organization_id=organization_id,
            campaign__organization_id=organization_id,
            mandate__organization_id=organization_id,
            mandate__execution_mode=scope.execution_mode,
            hypothesis__organization_id=organization_id,
            product_snapshot__organization_id=organization_id,
            runtime_binding__organization_id=organization_id,
        )
        .select_related(
            "campaign",
            "mandate",
            "hypothesis",
            "product_snapshot",
            "runtime_binding",
            "scenario",
            "personalized_page_version",
            "latest_policy_decision",
            "latest_delivery_attempt",
            "latest_engagement_event",
            "followup_schedule",
            "handoff",
        )
        .prefetch_related(
            Prefetch(
                "evidence_objects",
                queryset=_scoped_journey_children(
                    EvidenceObject,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("created_at", "id"),
                ),
                to_attr="api_evidence_objects",
            ),
            Prefetch(
                "gate_results",
                queryset=_scoped_journey_children(
                    GateResult,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("evaluated_at", "gate_code", "id"),
                ),
                to_attr="api_gate_results",
            ),
            Prefetch(
                "score_components",
                queryset=_scoped_journey_children(
                    ScoreComponent,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("dimension", "id"),
                ),
                to_attr="api_score_components",
            ),
            Prefetch(
                "channel_endpoints",
                queryset=_scoped_journey_children(
                    ChannelEndpoint,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("created_at", "id"),
                ),
                to_attr="api_channel_endpoints",
            ),
            Prefetch(
                "page_versions",
                queryset=_scoped_journey_children(
                    PersonalizedPageVersion,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("version", "id"),
                ),
                to_attr="api_page_versions",
            ),
            Prefetch(
                "message_versions",
                queryset=_scoped_journey_children(
                    MessageVersion,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("version", "id"),
                ),
                to_attr="api_message_versions",
            ),
            Prefetch(
                "policy_decisions",
                queryset=_scoped_journey_children(
                    PolicyDecisionRecord,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("created_at", "id"),
                ),
                to_attr="api_policy_decisions",
            ),
            Prefetch(
                "delivery_attempts",
                queryset=_scoped_journey_children(
                    DeliveryAttempt,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("prepared_at", "id"),
                ),
                to_attr="api_delivery_attempts",
            ),
            Prefetch(
                "engagement_events",
                queryset=_scoped_journey_children(
                    EngagementEvent,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("occurred_at", "id"),
                ),
                to_attr="api_engagement_events",
            ),
            Prefetch(
                "followup_schedules",
                queryset=_scoped_journey_children(
                    FollowupSchedule,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("created_at", "id"),
                ),
                to_attr="api_followup_schedules",
            ),
            Prefetch(
                "handoffs",
                queryset=_scoped_journey_children(
                    Handoff,
                    organization_id=organization_id,
                    scope=scope,
                    ordering=("opened_at", "id"),
                ),
                to_attr="api_handoffs",
            ),
        )
        .distinct()
    )


def list_prospect_journeys(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    campaign_id: UUID | str | None = None,
    status: str | None = None,
) -> QuerySet[ProspectJourney]:
    queryset = _journey_queryset(organization_id=organization_id, scope=scope)
    if campaign_id is not None:
        queryset = queryset.filter(campaign_id=campaign_id)
    if status is not None:
        queryset = queryset.filter(status=status)
    return queryset.order_by("-created_at", "-id")


def get_prospect_journey(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    journey_id: UUID | str,
) -> ProspectJourney:
    return _journey_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=journey_id)


def _handoff_queryset(
    *, organization_id: OrganizationId, scope: JourneyReadScope
) -> QuerySet[Handoff]:
    journey_scope = Q(journey__isnull=True) | (
        Q(journey__organization_id=organization_id) & _direct_scope_q(scope, prefix="journey")
    )
    return (
        Handoff.objects.filter(
            _direct_scope_q(scope),
            journey_scope,
            organization_id=organization_id,
        )
        .select_related("journey", "assigned_to", "scenario")
        .distinct()
    )


def list_handoffs(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    status: str | None = None,
    handoff_type: str | None = None,
    journey_id: UUID | str | None = None,
) -> QuerySet[Handoff]:
    queryset = _handoff_queryset(organization_id=organization_id, scope=scope)
    if status is not None:
        queryset = queryset.filter(status=status)
    if handoff_type is not None:
        queryset = queryset.filter(handoff_type=handoff_type)
    if journey_id is not None:
        queryset = queryset.filter(journey_id=journey_id)
    return queryset.order_by("-priority", "-opened_at", "-id")


def get_handoff(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    handoff_id: UUID | str,
) -> Handoff:
    return _handoff_queryset(
        organization_id=organization_id,
        scope=scope,
    ).get(id=handoff_id)


def _timeline_rows(
    model,
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    journey_id: UUID,
):
    return model.objects.filter(
        _direct_scope_q(scope),
        _direct_scope_q(scope, prefix="journey"),
        organization_id=organization_id,
        journey_id=journey_id,
        journey__organization_id=organization_id,
    )


def get_prospect_journey_timeline(
    *,
    organization_id: OrganizationId,
    scope: JourneyReadScope,
    journey_id: UUID | str,
) -> tuple[JourneyTimelineEntry, ...]:
    journey = get_prospect_journey(
        organization_id=organization_id,
        scope=scope,
        journey_id=journey_id,
    )
    entries: list[JourneyTimelineEntry] = [
        JourneyTimelineEntry("JOURNEY", journey.created_at, journey)
    ]

    timeline_sources = (
        (EvidenceObject, "EVIDENCE", "created_at"),
        (GateResult, "GATE_RESULT", "evaluated_at"),
        (ScoreComponent, "SCORE_COMPONENT", "created_at"),
        (ChannelEndpoint, "CHANNEL_ENDPOINT", "validated_at"),
        (PersonalizedPageVersion, "PAGE_VERSION", "ready_at"),
        (MessageVersion, "MESSAGE_VERSION", "audited_at"),
        (PolicyDecisionRecord, "POLICY_DECISION", "created_at"),
        (DeliveryAttempt, "DELIVERY_ATTEMPT", "completed_at"),
        (EngagementEvent, "ENGAGEMENT_EVENT", "occurred_at"),
        (AutomationStopLatch, "STOP_LATCH", "latched_at"),
        (FollowupSchedule, "FOLLOWUP_SCHEDULE", "created_at"),
        (Handoff, "HANDOFF", "opened_at"),
        (BudgetReservation, "BUDGET_RESERVATION", "reserved_at"),
        (FrequencyReservation, "FREQUENCY_RESERVATION", "reserved_at"),
    )
    for model, resource_type, timestamp_field in timeline_sources:
        for resource in _timeline_rows(
            model,
            organization_id=organization_id,
            scope=scope,
            journey_id=journey.id,
        ):
            occurred_at = getattr(resource, timestamp_field) or resource.created_at
            entries.append(JourneyTimelineEntry(resource_type, occurred_at, resource))

    audit_events = AuditEvent.objects.filter(
        organization_id=organization_id,
        entity_type="ProspectJourney",
        entity_id=journey.id,
    )
    entries.extend(
        JourneyTimelineEntry("AUDIT_EVENT", event.created_at, event) for event in audit_events
    )

    return tuple(
        sorted(
            entries,
            key=lambda entry: (
                entry.occurred_at,
                entry.resource_type,
                str(entry.resource.pk),
            ),
        )
    )


def get_latest_strategy_decision(
    *,
    organization_id,
    scope: JourneyReadScope,
) -> LiveShadowStrategyDecision | None:
    """Latest deterministic search-round strategy decision (read-only).

    Strategy decisions are LIVE-only ledger rows keyed to a study; a
    non-LIVE scope can never see them.  The newest round wins, tie-broken
    by evaluated_at then id for deterministic ordering.
    """
    if scope.execution_mode != ExecutionMode.LIVE or scope.scenario_id is not None:
        return None
    return (
        LiveShadowStrategyDecision.objects.select_related("search_run__study")
        .filter(organization_id=organization_id)
        .order_by("-round_number", "-evaluated_at", "-id")
        .first()
    )


def _provider_id_from_binding(provider_binding_version: str) -> str:
    """``{provider_id}@{version}`` binding keys aggregate per real provider."""
    return str(provider_binding_version).split("@", 1)[0]


def _newer(left: datetime | None, right: datetime | None) -> datetime | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if left >= right else right


def get_provider_health_view(
    *,
    organization_id,
    scope: JourneyReadScope,
) -> dict:
    """Provider activity and runtime health aggregated from durable rows.

    The dashboard shows real Provider health only: every counter comes from
    DeliveryAttempt / EngagementEvent rows in the requested mode scope, never
    from fixtures or the simulation ledger.  The runtime section reflects the
    active TeamRuntimeBinding heartbeat, so a stopped or silent binding is
    visible as unhealthy without any external probe.
    """
    scope_filter = Q(organization_id=organization_id) & _direct_scope_q(scope)

    # TeamRuntimeBinding carries the mode fields directly (scenario_id is a
    # plain UUID, not a FK), so it needs its own scope predicate.
    runtime_scope = Q(organization_id=organization_id)
    if scope.execution_mode == ExecutionMode.LIVE:
        runtime_scope &= Q(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
        )
    else:
        runtime_scope &= Q(
            execution_mode=scope.execution_mode,
            simulation=True,
            scenario_id=scope.scenario_id,
        )

    delivery_rows = (
        DeliveryAttempt.objects.filter(scope_filter)
        .values("provider_binding_version", "status")
        .annotate(
            count=Count("id"),
            last_activity_at=Max("updated_at"),
        )
    )
    event_rows = (
        EngagementEvent.objects.filter(scope_filter)
        .values("provider_binding_version")
        .annotate(
            count=Count("id"),
            last_activity_at=Max("occurred_at"),
        )
    )
    providers: dict[str, dict] = {}
    for row in delivery_rows:
        provider_id = _provider_id_from_binding(row["provider_binding_version"])
        slot = providers.setdefault(
            provider_id,
            {
                "provider_id": provider_id,
                "delivered": 0,
                "sent": 0,
                "failed": 0,
                "submitted": 0,
                "unknown": 0,
                "event_count": 0,
                "last_activity_at": None,
            },
        )
        status = str(row["status"]).lower()
        if status in slot:
            slot[status] += row["count"]
        slot["last_activity_at"] = _newer(slot["last_activity_at"], row["last_activity_at"])
    for row in event_rows:
        provider_id = _provider_id_from_binding(row["provider_binding_version"])
        slot = providers.setdefault(
            provider_id,
            {
                "provider_id": provider_id,
                "delivered": 0,
                "sent": 0,
                "failed": 0,
                "submitted": 0,
                "unknown": 0,
                "event_count": 0,
                "last_activity_at": None,
            },
        )
        slot["event_count"] += row["count"]
        slot["last_activity_at"] = _newer(slot["last_activity_at"], row["last_activity_at"])

    recent_receipts = [
        {
            "journey_id": attempt.journey_id,
            "provider_id": _provider_id_from_binding(attempt.provider_binding_version),
            "status": attempt.status,
            "provider_delivery_ref": attempt.provider_delivery_ref,
            "provider_receipt_ref": attempt.provider_receipt_ref,
            "attempted_at": attempt.updated_at,
        }
        for attempt in (
            DeliveryAttempt.objects.filter(scope_filter)
            .select_related("journey")
            .order_by("-updated_at", "-id")[:10]
        )
    ]

    runtime_binding = (
        TeamRuntimeBinding.objects.filter(runtime_scope).order_by("-created_at", "-id").first()
    )
    runtime = {
        "binding_id": str(runtime_binding.id) if runtime_binding else None,
        "desired_state": runtime_binding.desired_state if runtime_binding else None,
        "observed_state": runtime_binding.observed_state if runtime_binding else None,
        "last_heartbeat_at": runtime_binding.last_heartbeat_at if runtime_binding else None,
        "started_at": runtime_binding.started_at if runtime_binding else None,
        "stopped_at": runtime_binding.stopped_at if runtime_binding else None,
    }
    healthy = bool(
        runtime_binding
        and runtime_binding.observed_state == runtime_binding.desired_state
        and runtime_binding.last_heartbeat_at is not None
    )
    return {
        "providers": sorted(providers.values(), key=lambda slot: slot["provider_id"]),
        "runtime": {**runtime, "healthy": healthy},
        "recent_receipts": recent_receipts,
    }


def get_budget_status_view(
    *,
    organization_id,
    scope: JourneyReadScope,
) -> dict:
    """Mandate-level budget usage and state for the operations dashboard.

    The reserved total covers RESERVED + COMMITTED reservations in the mode
    scope; EXHAUSTED means the reserved total reached the mandate budget, the
    same deterministic signal the outcome decision uses for PAUSE.
    """
    # GrowthMandate itself carries no mode fields: the mode scope is resolved
    # through its runtime bindings (each binding is mode-bound and immutable).
    mandate = (
        GrowthMandate.objects.filter(
            organization_id=organization_id,
            status=MandateStatus.ACTIVE,
        )
        .filter(_runtime_scope_q(scope, prefix="runtime_bindings"))
        .distinct()
        .order_by("-activated_at", "-id")
        .first()
    )
    if mandate is None:
        return {
            "mandate_id": None,
            "total_budget": None,
            "currency": None,
            "budget_period": None,
            "reserved_total": None,
            "budget_state": "NO_MANDATE",
            "reservation_count": 0,
            "updated_at": None,
        }
    reservations = BudgetReservation.objects.filter(
        mandate=mandate,
        status__in=[ReservationStatus.RESERVED, ReservationStatus.COMMITTED],
    )
    totals = reservations.aggregate(
        reserved=Sum("amount"),
        count=Count("id"),
        latest=Max("reserved_at"),
    )
    reserved = totals["reserved"] or Decimal("0")
    budget_cap = Decimal(str(mandate.total_budget))
    budget_state = "EXHAUSTED" if budget_cap > 0 and reserved >= budget_cap else "OK"
    currency_row = reservations.order_by("-reserved_at", "-id").values("currency").first()
    return {
        "mandate_id": str(mandate.id),
        "mandate_version": mandate.version,
        "total_budget": str(mandate.total_budget),
        "currency": (currency_row or {}).get("currency"),
        "budget_period": mandate.budget_period,
        "reserved_total": str(reserved),
        "budget_state": budget_state,
        "reservation_count": totals["count"] or 0,
        "updated_at": (totals["latest"] or mandate.updated_at),
    }
