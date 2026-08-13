"""Short deterministic coordinator for canonical qualification admission.

The canonical market-research decision and the standard six Journey gates are
different decision layers.  This module selects one exact LIVE Campaign,
asks the canonical bridge for a read-only standard-gate preview, and invokes
the writer only when that preview is ``ELIGIBLE``.  ``REVIEW``/``EXCLUDED``
previews remain research records: they do not create a Journey or Handoff.

There is no Provider, model, Temporal, page, channel, or send call here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from market_research.models import (
    LiveShadowLineageState,
    PredicateOutcome,
    QualificationLevel,
    SearchRunStatus,
    ShadowQualificationDecision,
    ShadowRecommendation,
)
from teams.models import ExecutionMode

from .account_decisions import AccountDecisionStatus
from .models import JourneyStatus


class CanonicalQualificationCoordinationStatus(StrEnum):
    APPLIED = "APPLIED"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    NOT_READY = "NOT_READY"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class CanonicalQualificationCoordinationResult:
    organization_id: UUID
    decision_id: UUID
    campaign_id: UUID | None
    journey_id: UUID | None
    status: CanonicalQualificationCoordinationStatus
    reason_code: str
    journey_created: bool
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


@dataclass(frozen=True, slots=True)
class CanonicalQualificationReconciliationResult:
    examined_decision_count: int
    applied_count: int
    already_applied_count: int
    not_ready_count: int
    blocked_count: int
    journey_created_count: int
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


_COORDINATION_ACTION_PREFIX = "prospect_journey.canonical_qualification"
_COORDINATION_APPLIED_ACTIONS = (
    f"{_COORDINATION_ACTION_PREFIX}.applied",
    f"{_COORDINATION_ACTION_PREFIX}.already_applied",
)
_COORDINATION_BACKOFF = timedelta(minutes=5)


def _result(
    *,
    organization_id: UUID,
    decision_id: UUID,
    status: CanonicalQualificationCoordinationStatus,
    reason_code: str,
    campaign_id: UUID | None = None,
    journey_id: UUID | None = None,
    journey_created: bool = False,
) -> CanonicalQualificationCoordinationResult:
    return CanonicalQualificationCoordinationResult(
        organization_id=organization_id,
        decision_id=decision_id,
        campaign_id=campaign_id,
        journey_id=journey_id,
        status=status,
        reason_code=reason_code,
        journey_created=journey_created,
    )


def _record_result(
    *,
    decision: ShadowQualificationDecision,
    result: CanonicalQualificationCoordinationResult,
    request_id: str,
) -> CanonicalQualificationCoordinationResult:
    action_suffix = {
        CanonicalQualificationCoordinationStatus.APPLIED: "applied",
        CanonicalQualificationCoordinationStatus.ALREADY_APPLIED: "already_applied",
        CanonicalQualificationCoordinationStatus.NOT_READY: "not_ready",
        CanonicalQualificationCoordinationStatus.BLOCKED: "blocked",
    }[result.status]
    AuditEvent.objects.create(
        organization_id=decision.organization_id,
        execution_mode=ExecutionMode.LIVE,
        actor_type=ActorType.SYSTEM,
        actor_id="canonical-qualification-coordinator-v1",
        action=f"{_COORDINATION_ACTION_PREFIX}.{action_suffix}",
        entity_type="ShadowQualificationDecision",
        entity_id=decision.id,
        before=None,
        after={
            "campaign_id": str(result.campaign_id) if result.campaign_id else None,
            "customer_side_effect_count": 0,
            "journey_created": result.journey_created,
            "journey_id": str(result.journey_id) if result.journey_id else None,
            "provider_call_count": 0,
            "provider_send_count": 0,
            "reason_code": result.reason_code,
            "status": result.status.value,
        },
        request_id=request_id[:64],
    )
    return result


def _recorded_result(
    *,
    decision: ShadowQualificationDecision,
    status: CanonicalQualificationCoordinationStatus,
    reason_code: str,
    request_id: str,
    campaign_id: UUID | None = None,
    journey_id: UUID | None = None,
    journey_created: bool = False,
) -> CanonicalQualificationCoordinationResult:
    return _record_result(
        decision=decision,
        result=_result(
            organization_id=decision.organization_id,
            decision_id=decision.id,
            campaign_id=campaign_id,
            journey_id=journey_id,
            status=status,
            reason_code=reason_code,
            journey_created=journey_created,
        ),
        request_id=request_id,
    )


def _exact_runnable_campaigns(*, decision: ShadowQualificationDecision):
    study = decision.search_run.study
    if (
        study.lineage_state != LiveShadowLineageState.BOUND
        or study.product_market_hypothesis_id is None
    ):
        return []
    parent_is_running = Q(experiment__status=MarketExperimentStatus.RUNNING) | Q(
        growth_program__status__in=(
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        )
    )
    return list(
        AutopilotCampaign.objects.select_for_update(of=("self",))
        .select_related(
            "team",
            "mandate",
            "hypothesis",
            "product_snapshot",
            "runtime_binding",
            "experiment",
            "growth_program",
        )
        .filter(
            parent_is_running,
            organization_id=decision.organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id__isnull=True,
            team_id=study.runtime_binding.team_id,
            mandate_id=study.mandate_id,
            mandate_version=study.mandate_version,
            hypothesis_id=study.product_market_hypothesis_id,
            product_snapshot_id=study.product_snapshot_id,
            runtime_binding_id=study.runtime_binding_id,
            activation_epoch=study.runtime_activation_epoch,
            binding_generation=study.runtime_generation,
            status=AutopilotCampaignStatus.RUNNING,
        )
        .order_by("created_at", "id")[:2]
    )


@transaction.atomic
def coordinate_canonical_qualification_journey(
    *,
    organization_id: UUID | str,
    decision_id: UUID | str,
    request_id: str = "",
) -> CanonicalQualificationCoordinationResult:
    """Apply one committed canonical decision only when exact six gates pass."""

    organization_uuid = UUID(str(organization_id))
    decision_uuid = UUID(str(decision_id))
    try:
        decision = (
            ShadowQualificationDecision.objects.select_for_update(of=("self",))
            .select_related(
                "legal_entity",
                "search_run__study__runtime_binding__team",
            )
            .get(
                id=decision_uuid,
                organization_id=organization_uuid,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
        )
    except ShadowQualificationDecision.DoesNotExist:
        return _result(
            organization_id=organization_uuid,
            decision_id=decision_uuid,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code="CANONICAL_QUALIFICATION_DECISION_NOT_FOUND",
        )

    latest_id = (
        ShadowQualificationDecision.objects.filter(
            organization_id=organization_uuid,
            search_run_id=decision.search_run_id,
            legal_entity_id=decision.legal_entity_id,
        )
        .order_by("-decision_version", "-created_at", "-id")
        .values_list("id", flat=True)
        .first()
    )
    if latest_id != decision.id:
        return _recorded_result(
            decision=decision,
            status=CanonicalQualificationCoordinationStatus.NOT_READY,
            reason_code="CANONICAL_QUALIFICATION_DECISION_SUPERSEDED",
            request_id=request_id,
        )
    if (
        decision.search_run.status != SearchRunStatus.COMPLETED
        or decision.recommendation != ShadowRecommendation.CANARY_CANDIDATE
        or decision.qualification_level != QualificationLevel.ACTIVE_BUYER_SIGNAL
        or not decision.shadow_only
        or decision.customer_side_effects
        or any(value != PredicateOutcome.PASS for value in decision.predicate_outcomes.values())
    ):
        return _recorded_result(
            decision=decision,
            status=CanonicalQualificationCoordinationStatus.NOT_READY,
            reason_code="CANONICAL_QUALIFICATION_NOT_CANARY_READY",
            request_id=request_id,
        )

    campaigns = _exact_runnable_campaigns(decision=decision)
    if not campaigns:
        return _recorded_result(
            decision=decision,
            status=CanonicalQualificationCoordinationStatus.NOT_READY,
            reason_code="CANONICAL_QUALIFICATION_CAMPAIGN_NOT_READY",
            request_id=request_id,
        )
    if len(campaigns) != 1:
        return _recorded_result(
            decision=decision,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code="CANONICAL_QUALIFICATION_CAMPAIGN_AMBIGUOUS",
            request_id=request_id,
        )
    campaign = campaigns[0]

    # Import lazily so ordinary Journey/Celery startup does not load the
    # canonical bridge unless a fully qualified committed decision exists.
    from .canonical_qualification_bridge import (
        CanonicalQualificationBridgeError,
        apply_canonical_qualification_to_standard_journey,
        preview_canonical_qualification_standard_decision,
    )
    from .services import JourneyApplicationError

    try:
        preview = preview_canonical_qualification_standard_decision(
            organization_id=organization_uuid,
            campaign_id=campaign.id,
            search_run_id=decision.search_run_id,
            legal_entity_id=decision.legal_entity_id,
            expected_decision_id=decision.id,
            expected_decision_hash=decision.decision_hash,
        )
    except (CanonicalQualificationBridgeError, JourneyApplicationError) as error:
        return _recorded_result(
            decision=decision,
            campaign_id=campaign.id,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code=error.reason_code,
            request_id=request_id,
        )
    if (
        preview.projection.qualification_decision_ref
        != f"shadow-qualification-decision:{decision.id}"
        or preview.projection.qualification_decision_hash != decision.decision_hash
    ):
        return _recorded_result(
            decision=decision,
            campaign_id=campaign.id,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code="CANONICAL_QUALIFICATION_PREVIEW_DECISION_DRIFT",
            request_id=request_id,
        )
    if preview.status != AccountDecisionStatus.ELIGIBLE:
        return _recorded_result(
            decision=decision,
            campaign_id=campaign.id,
            status=CanonicalQualificationCoordinationStatus.NOT_READY,
            reason_code=f"STANDARD_SIX_GATE_{preview.status.value}",
            request_id=request_id,
        )
    if preview.supplement_id is None or preview.supplement_hash is None:
        return _recorded_result(
            decision=decision,
            campaign_id=campaign.id,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code="CANONICAL_QUALIFICATION_ELIGIBLE_SUPPLEMENT_REQUIRED",
            request_id=request_id,
        )

    try:
        # The savepoint guarantees a known apply/fence failure cannot leave a
        # partial Journey before the stable BLOCKED audit is committed.
        with transaction.atomic():
            applied = apply_canonical_qualification_to_standard_journey(
                organization_id=organization_uuid,
                campaign_id=campaign.id,
                search_run_id=decision.search_run_id,
                legal_entity_id=decision.legal_entity_id,
                expected_decision_id=decision.id,
                expected_decision_hash=decision.decision_hash,
                expected_supplement_id=preview.supplement_id,
                expected_supplement_hash=preview.supplement_hash,
                request_id=request_id,
            )
    except (CanonicalQualificationBridgeError, JourneyApplicationError) as error:
        return _recorded_result(
            decision=decision,
            campaign_id=campaign.id,
            status=CanonicalQualificationCoordinationStatus.BLOCKED,
            reason_code=error.reason_code,
            request_id=request_id,
        )
    if applied.status != JourneyStatus.ELIGIBLE:
        # Raising (rather than returning) rolls back any unexpected write.
        raise RuntimeError(
            "CANONICAL_QUALIFICATION_APPLY_NOT_ELIGIBLE: bridge preview/apply drifted"
        )
    return _recorded_result(
        decision=decision,
        campaign_id=campaign.id,
        journey_id=applied.journey_id,
        status=(
            CanonicalQualificationCoordinationStatus.APPLIED
            if applied.created
            else CanonicalQualificationCoordinationStatus.ALREADY_APPLIED
        ),
        reason_code=(
            "STANDARD_SIX_GATE_ELIGIBLE_APPLIED"
            if applied.created
            else "STANDARD_SIX_GATE_ELIGIBLE_ALREADY_APPLIED"
        ),
        journey_created=applied.created,
        request_id=request_id,
    )


def reconcile_canonical_qualification_journeys(
    *,
    limit: int = 50,
) -> CanonicalQualificationReconciliationResult:
    """Boundedly replay committed CANARY decisions through the coordinator."""

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
        raise ValueError("limit must be an integer between 1 and 500")
    coordination_audits = AuditEvent.objects.filter(
        organization_id=OuterRef("organization_id"),
        entity_type="ShadowQualificationDecision",
        entity_id=OuterRef("id"),
        action__startswith=f"{_COORDINATION_ACTION_PREFIX}.",
    )
    applied_audits = coordination_audits.filter(action__in=_COORDINATION_APPLIED_ACTIONS)
    recent_audits = coordination_audits.filter(
        created_at__gte=timezone.now() - _COORDINATION_BACKOFF,
    )
    latest_coordination_at = coordination_audits.order_by("-created_at", "-id").values(
        "created_at"
    )[:1]
    decision_rows = list(
        ShadowQualificationDecision.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            shadow_only=True,
            customer_side_effects=False,
            recommendation=ShadowRecommendation.CANARY_CANDIDATE,
            qualification_level=QualificationLevel.ACTIVE_BUYER_SIGNAL,
            search_run__status=SearchRunStatus.COMPLETED,
        )
        .annotate(
            coordination_applied=Exists(applied_audits),
            coordination_last_at=Subquery(latest_coordination_at),
            coordination_recent=Exists(recent_audits),
        )
        .filter(coordination_applied=False, coordination_recent=False)
        .order_by(
            F("coordination_last_at").asc(nulls_first=True),
            "created_at",
            "id",
        )
        .values_list("organization_id", "id")[:limit]
    )
    counts = {
        CanonicalQualificationCoordinationStatus.APPLIED: 0,
        CanonicalQualificationCoordinationStatus.ALREADY_APPLIED: 0,
        CanonicalQualificationCoordinationStatus.NOT_READY: 0,
        CanonicalQualificationCoordinationStatus.BLOCKED: 0,
    }
    created = 0
    for organization_id, decision_id in decision_rows:
        result = coordinate_canonical_qualification_journey(
            organization_id=organization_id,
            decision_id=decision_id,
            request_id=f"canonical-qualification-reconcile:{decision_id}",
        )
        counts[result.status] += 1
        created += int(result.journey_created)
    return CanonicalQualificationReconciliationResult(
        examined_decision_count=len(decision_rows),
        applied_count=counts[CanonicalQualificationCoordinationStatus.APPLIED],
        already_applied_count=counts[CanonicalQualificationCoordinationStatus.ALREADY_APPLIED],
        not_ready_count=counts[CanonicalQualificationCoordinationStatus.NOT_READY],
        blocked_count=counts[CanonicalQualificationCoordinationStatus.BLOCKED],
        journey_created_count=created,
    )


__all__ = [
    "CanonicalQualificationCoordinationResult",
    "CanonicalQualificationCoordinationStatus",
    "CanonicalQualificationReconciliationResult",
    "coordinate_canonical_qualification_journey",
    "reconcile_canonical_qualification_journeys",
]
