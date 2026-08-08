from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from portfolio.models import ProductMarketHypothesisStatus
from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
from teams.models import MandateStatus, TeamStatus

from .account_decisions import (
    AccountDecisionStatus,
    AccountResearchDecisionV1,
)
from .contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from .models import (
    EvidenceObject,
    GateOutcome,
    GateResult,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    ProspectJourney,
    ScoreComponent,
)
from .state_machines import assert_journey_transition


class JourneyApplicationError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class JourneyCreationResult:
    journey_id: UUID
    status: str
    created: bool
    evidence_count: int
    gate_count: int
    score_component_count: int
    handoff_id: UUID | None


def _fail(reason_code: str, message: str) -> None:
    raise JourneyApplicationError(reason_code, message)


def _campaign_parent_is_running(campaign: AutopilotCampaign) -> bool:
    if campaign.experiment_id:
        return campaign.experiment.status == MarketExperimentStatus.RUNNING
    return campaign.growth_program.status in {
        GrowthProgramStatus.RAMPING,
        GrowthProgramStatus.ACTIVE,
        GrowthProgramStatus.THROTTLED,
    }


def _assert_campaign_fence(campaign: AutopilotCampaign) -> None:
    now = timezone.now()
    team = campaign.team
    mandate = campaign.mandate
    binding = campaign.runtime_binding
    if campaign.status != AutopilotCampaignStatus.RUNNING or not _campaign_parent_is_running(
        campaign
    ):
        _fail("CAMPAIGN_NOT_RUNNABLE", "campaign and its parent must be running")
    if campaign.hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail("HYPOTHESIS_NOT_TESTABLE", "campaign hypothesis is not TESTING or VALIDATED")
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("TEAM_RUNTIME_INACTIVE", "team does not own the campaign runtime binding")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.version != campaign.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "campaign mandate is not effective and ACTIVE")
    if (
        binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != campaign.activation_epoch
        or binding.generation != campaign.binding_generation
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "campaign binding fence is stale")


def _priority_band(score: int) -> str:
    if score >= 80:
        return "A"
    if score >= 60:
        return "B"
    if score >= 40:
        return "C"
    return "D"


def _final_status(decision: AccountResearchDecisionV1) -> JourneyStatus:
    return {
        AccountDecisionStatus.ELIGIBLE: JourneyStatus.ELIGIBLE,
        AccountDecisionStatus.REVIEW: JourneyStatus.REVIEW,
        AccountDecisionStatus.EXCLUDED: JourneyStatus.EXCLUDED,
    }[decision.status]


def _gate_status(decision: AccountResearchDecisionV1) -> GateOutcome:
    if decision.status == AccountDecisionStatus.EXCLUDED:
        return GateOutcome.FAIL
    if decision.status == AccountDecisionStatus.REVIEW:
        return GateOutcome.UNKNOWN
    return GateOutcome.PASS


def _audit_transition(
    journey: ProspectJourney,
    *,
    source: JourneyStatus,
    target: JourneyStatus,
    reason_code: str,
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-journey-service",
        action="prospect_journey.transitioned",
        entity_type="ProspectJourney",
        entity_id=journey.id,
        before={"status": source, "version": journey.version - 1},
        after={"status": target, "version": journey.version, "reason_code": reason_code},
        request_id=request_id,
    )


def _apply_transition_locked(
    journey: ProspectJourney,
    target: JourneyStatus,
    *,
    reason_code: str,
    request_id: str,
) -> None:
    source = JourneyStatus(journey.status)
    transition = assert_journey_transition(source, target, reason_code=reason_code)
    journey.status = transition.target
    journey.version += 1
    journey.save(update_fields=["status", "version", "updated_at"])
    _audit_transition(
        journey,
        source=source,
        target=transition.target,
        reason_code=reason_code,
        request_id=request_id,
    )


def _existing_creation_result(
    journey: ProspectJourney,
    *,
    account: JourneyAccountInputV1,
    decision: AccountResearchDecisionV1,
) -> JourneyCreationResult:
    input_hashes = set(journey.gate_results.values_list("input_hash", flat=True))
    if journey.account_profile != account.account_profile() or input_hashes != {
        decision.input_hash
    }:
        _fail(
            "JOURNEY_ACCOUNT_KEY_REUSED",
            "campaign/account key already exists with different inputs",
        )
    return JourneyCreationResult(
        journey_id=journey.id,
        status=journey.status,
        created=False,
        evidence_count=journey.evidence_objects.count(),
        gate_count=journey.gate_results.count(),
        score_component_count=journey.score_components.count(),
        handoff_id=journey.handoff_id,
    )


@transaction.atomic
def create_prospect_journey_from_decision(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    account: JourneyAccountInputV1,
    decision: AccountResearchDecisionV1,
    evidence: Sequence[EvidenceObjectInputV1],
    request_id: str = "",
) -> JourneyCreationResult:
    try:
        campaign = (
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
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("CAMPAIGN_NOT_FOUND", "campaign was not found in the organization")
    _assert_campaign_fence(campaign)

    expected_account_ref = f"account:{account.normalized_account_key}"
    expected_hypothesis_ref = f"hypothesis:{campaign.hypothesis_id}:v{campaign.hypothesis.version}"
    if decision.account_ref != expected_account_ref:
        _fail("ACCOUNT_DECISION_SCOPE_MISMATCH", "decision account ref does not match input")
    if decision.product_market_hypothesis_ref != expected_hypothesis_ref:
        _fail(
            "ACCOUNT_DECISION_SCOPE_MISMATCH",
            "decision hypothesis ref does not match campaign lineage",
        )
    evidence_refs = [item.evidence_ref for item in evidence]
    if len(evidence_refs) != len(set(evidence_refs)):
        _fail("EVIDENCE_DUPLICATE_REF", "evidence refs must be unique per Journey")
    missing_refs = set(decision.evidence_refs) - set(evidence_refs)
    if missing_refs:
        _fail(
            "ACCOUNT_DECISION_EVIDENCE_MISSING",
            f"decision references missing evidence: {sorted(missing_refs)}",
        )

    existing = (
        ProspectJourney.objects.select_for_update()
        .filter(campaign=campaign, normalized_account_key=account.normalized_account_key)
        .first()
    )
    if existing is not None:
        return _existing_creation_result(existing, account=account, decision=decision)
    if campaign.journeys.count() >= campaign.target_count:
        _fail("CAMPAIGN_TARGET_REACHED", "campaign target count is already satisfied")

    now = timezone.now()
    journey = ProspectJourney.objects.create(
        organization_id=campaign.organization_id,
        execution_mode=campaign.execution_mode,
        correlation_id=campaign.correlation_id,
        simulation=campaign.simulation,
        scenario_id=campaign.scenario_id,
        campaign=campaign,
        mandate=campaign.mandate,
        mandate_version=campaign.mandate_version,
        hypothesis=campaign.hypothesis,
        product_snapshot=campaign.product_snapshot,
        runtime_binding=campaign.runtime_binding,
        activation_epoch=campaign.activation_epoch,
        binding_generation=campaign.binding_generation,
        normalized_account_key=account.normalized_account_key,
        legal_entity_key=account.legal_entity_key,
        account_profile=account.account_profile(),
        account_type=account.account_type,
        evidence_refs=[],
        account_gate_status=_gate_status(decision),
        account_match_score=Decimal(decision.account_match_score.total),
        priority_band=_priority_band(decision.account_match_score.total),
        risks=[],
        unknowns=(
            list(decision.reason_codes) if decision.status == AccountDecisionStatus.REVIEW else []
        ),
        status=JourneyStatus.DISCOVERED,
        version=1,
    )
    evidence_rows = [
        EvidenceObject(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            journey=journey,
            evidence_ref=item.evidence_ref,
            scope=item.scope,
            source_type=item.source_type,
            source_tier=item.source_tier,
            provider_name=item.provider_name,
            provider_version=item.provider_version,
            source_url=item.source_url,
            canonical_url=item.canonical_url,
            external_source_id=item.external_source_id,
            fetched_at=item.fetched_at,
            published_at=item.published_at,
            observed_at=item.observed_at,
            content_hash=item.content_hash,
            locator=item.locator,
            excerpt=item.excerpt,
            legal_basis=item.legal_basis,
            license_ref=item.license_ref,
            retention_policy=item.retention_policy,
            language=item.language,
            country=item.country,
            subject_entity_ref=item.subject_entity_ref,
            predicate=item.predicate,
            object_value=item.object_value,
            epistemic_type=item.epistemic_type,
            confidence=Decimal(str(item.confidence)),
            valid_until=item.valid_until,
            contradiction_refs=list(item.contradiction_refs),
            extraction_model_version=item.extraction_model_version,
            extraction_prompt_version=item.extraction_prompt_version,
        )
        for item in evidence
    ]
    for row in evidence_rows:
        row.save()
    journey.evidence_refs = [str(row.id) for row in evidence_rows]
    journey.save(update_fields=["evidence_refs", "updated_at"])

    for gate in decision.gates:
        GateResult.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            journey=journey,
            gate_code=gate.gate_code,
            critical=True,
            outcome=gate.outcome,
            required_predicates=[gate.gate_code],
            evidence_refs=list(gate.evidence_refs),
            contrary_evidence_refs=[],
            reason_codes=list(gate.reason_codes),
            rule_version=decision.rule_version,
            input_hash=decision.input_hash,
            evaluated_at=now,
        )
    score = decision.account_match_score
    score_values: tuple[tuple[str, int, int], ...] = (
        ("PRODUCT_FIT", score.product_fit, 35),
        ("DEMAND_SIGNAL", score.demand_signal, 30),
        ("SIGNAL_FRESHNESS", score.signal_freshness, 15),
        ("ACCOUNT_VALUE", score.account_value, 10),
        ("REACHABILITY", score.reachability, 10),
    )
    for dimension, value, maximum in score_values:
        ScoreComponent.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            journey=journey,
            dimension=dimension,
            score=value,
            max_score=maximum,
            reason_codes=["ACCOUNT_MATCH_RANKING_ONLY"],
            evidence_refs=list(decision.evidence_refs),
            score_version=score.score_version,
            input_hash=decision.input_hash,
        )

    _apply_transition_locked(
        journey,
        JourneyStatus.ENRICHING,
        reason_code="ACCOUNT_DISCOVERY_ACCEPTED",
        request_id=request_id,
    )
    _apply_transition_locked(
        journey,
        JourneyStatus.SCREENING,
        reason_code="ACCOUNT_ENRICHMENT_RECORDED",
        request_id=request_id,
    )
    target_status = _final_status(decision)
    _apply_transition_locked(
        journey,
        target_status,
        reason_code=f"ACCOUNT_GATE_{decision.status}",
        request_id=request_id,
    )

    handoff = None
    if target_status == JourneyStatus.REVIEW:
        handoff = Handoff.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            subject_type="PROSPECT_JOURNEY",
            subject_id=journey.id,
            journey=journey,
            handoff_type=HandoffType.ACCOUNT_REVIEW,
            reason_codes=list(decision.reason_codes),
            priority=80,
            status=HandoffStatus.OPEN,
            opened_at=now,
        )
        journey.handoff = handoff
        journey.version += 1
        journey.save(update_fields=["handoff", "version", "updated_at"])

    return JourneyCreationResult(
        journey_id=journey.id,
        status=journey.status,
        created=True,
        evidence_count=len(evidence_rows),
        gate_count=len(decision.gates),
        score_component_count=len(score_values),
        handoff_id=handoff.id if handoff else None,
    )


@transaction.atomic
def transition_prospect_journey(
    *,
    organization_id: UUID,
    journey_id: UUID,
    expected_version: int,
    target_status: JourneyStatus,
    reason_code: str,
    request_id: str = "",
) -> ProspectJourney:
    try:
        journey = ProspectJourney.objects.select_for_update().get(
            id=journey_id,
            organization_id=organization_id,
        )
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")
    if journey.version != expected_version:
        _fail("JOURNEY_VERSION_CONFLICT", "Journey version does not match If-Match")
    _apply_transition_locked(
        journey,
        target_status,
        reason_code=reason_code,
        request_id=request_id,
    )
    return journey
