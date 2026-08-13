from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from portfolio.models import ProductMarketHypothesisStatus
from providers.contracts import canonical_sha256
from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .account_decisions import (
    AccountDecisionStatus,
    AccountResearchDecisionV1,
)
from .contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from .models import (
    AiRecommendation,
    AiRecommendationStatus,
    BudgetReservation,
    DeliveryReadiness,
    EpistemicType,
    EvidenceObject,
    EvidenceScope,
    GateOutcome,
    GateResult,
    Handoff,
    HandoffStatus,
    HandoffType,
    JourneyStatus,
    PolicyDecision,
    ProspectJourney,
    ReservationStatus,
    ScoreComponent,
)
from .outcome_decision import OUTCOME_INPUT_SCHEMA_VERSION, propose_outcome_draft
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
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail(
            "HYPOTHESIS_NOT_TESTABLE",
            "campaign hypothesis is not TESTING, SELECTED or VALIDATED",
        )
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


def _schedule_live_page_content_for_new_eligible_journey(
    journey: ProspectJourney,
) -> None:
    """Dispatch the dedicated ContentSpecialist lane only after commit.

    The callback deliberately imports the Celery task lazily: ordinary Journey
    creation must not load the LIVE model/Temporal runtime while the deployment
    gate is disabled.  PostgreSQL creation remains the source of truth; Celery
    only submits the stable, idempotent Workflow prepared by that task.
    """

    if (
        not settings.GROWTH_LIVE_PAGE_CONTENT_ENABLED
        or journey.execution_mode != ExecutionMode.LIVE
        or journey.simulation
        or journey.scenario_id is not None
        or journey.status != JourneyStatus.ELIGIBLE
    ):
        return
    organization_id = str(journey.organization_id)
    journey_id = str(journey.id)

    def dispatch() -> None:
        from growth_runtime.tasks import dispatch_live_page_content_task

        dispatch_live_page_content_task.delay(organization_id, journey_id)

    transaction.on_commit(dispatch)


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
            recommended_action="HUMAN_REVIEW",
            recommended_action_reason=(
                "ACCOUNT_GATE_REVIEW: deterministic gate requires human review"
            ),
            status=HandoffStatus.OPEN,
            opened_at=now,
        )
        journey.handoff = handoff
        journey.version += 1
        journey.save(update_fields=["handoff", "version", "updated_at"])

    _schedule_live_page_content_for_new_eligible_journey(journey)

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


@dataclass(frozen=True, slots=True)
class JourneyAdmissionResult:
    journey_id: UUID
    status: str
    created: bool
    evidence_count: int
    gate_count: int
    score_component_count: int
    handoff_id: UUID | None


_SHADOW_PREDICATE_SCOPE = {
    "LEGAL_ENTITY_STATUS": EvidenceScope.ENTITY_IDENTITY,
    "REGISTRATION_IDENTITY": EvidenceScope.ENTITY_IDENTITY,
    "OFFICIAL_DOMAIN_OWNERSHIP": EvidenceScope.ENTITY_IDENTITY,
    "DIRECT_ACCOUNT_ROLE": EvidenceScope.DIRECT_CHAIN,
    "ONE_HOP_DOWNSTREAM": EvidenceScope.DIRECT_CHAIN,
    "MAKE_OR_BUY": EvidenceScope.MAKE_BUY,
    "ACTIVE_BUYER_SIGNAL": EvidenceScope.DEMAND,
    "SIGNAL_FRESHNESS": EvidenceScope.DEMAND,
}


@transaction.atomic
def admit_qualified_prospect_journey(
    *,
    organization_id: UUID | str,
    campaign_id: UUID | str,
    search_run_id: UUID | str,
    legal_entity_id: UUID | str,
    request_id: str = "",
) -> JourneyAdmissionResult:
    """Idempotently materialise one qualified entity as a ProspectJourney.

    Admission consumes the *latest* ``ShadowQualificationDecision`` of the
    given LIVE search run for the given legal entity.  The hard gate is
    deterministic: the recommendation must be ``CANARY_CANDIDATE`` (all eight
    qualification predicates PASS with fetch-verified evidence), its decision
    must have one independently revalidated SourceVerifier
    ``ArtifactApplication``, and the campaign must share the study's LIVE
    lineage (mandate / hypothesis / product snapshot / runtime binding).  One
    qualified entity yields exactly one Journey per campaign: the ``(campaign,
    normalized_account_key)`` unique constraint backs the idempotent replay,
    so a duplicate enterprise (or a re-run) returns the existing Journey
    instead of creating a second one.

    The admission freezes the decision's evidence links as Journey evidence
    and predicate gate rows.  It creates no channel endpoint, page, delivery
    intent, message, send authorization, or external side effect.
    """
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
            )
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("CAMPAIGN_NOT_FOUND", "campaign was not found in the organization")
    now = timezone.now()
    team = campaign.team
    mandate = campaign.mandate
    binding = campaign.runtime_binding
    if (
        campaign.execution_mode != ExecutionMode.LIVE
        or campaign.simulation
        or campaign.status != AutopilotCampaignStatus.RUNNING
    ):
        _fail("CAMPAIGN_NOT_RUNNABLE", "live shadow admission requires a RUNNING LIVE campaign")
    if campaign.hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.VALIDATED,
    }:
        _fail(
            "HYPOTHESIS_NOT_TESTABLE",
            "campaign hypothesis is not TESTING, SELECTED or VALIDATED",
        )
    if not _campaign_parent_is_running(campaign):
        _fail("CAMPAIGN_NOT_RUNNABLE", "campaign and its parent must be running")
    if team.status != TeamStatus.ACTIVE:
        _fail("TEAM_RUNTIME_INACTIVE", "campaign team is not ACTIVE")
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

    from market_research.models import (
        LegalEntityIdentity,
        QualificationPredicate,
        SearchRun,
        SearchRunStatus,
        ShadowQualificationDecision,
    )

    try:
        run = SearchRun.objects.select_related(
            "study__mandate",
            "study__product_snapshot",
            "study__runtime_binding",
        ).get(
            id=search_run_id,
            organization_id=organization_id,
        )
    except SearchRun.DoesNotExist:
        _fail("SEARCH_RUN_NOT_FOUND", "search run was not found in the organization")
    if run.execution_mode != ExecutionMode.LIVE or run.simulation:
        _fail("ADMISSION_REQUIRES_LIVE_RUN", "admission requires a LIVE shadow search run")
    if run.status != SearchRunStatus.COMPLETED:
        _fail("ADMISSION_RUN_NOT_COMPLETED", "admission requires a completed search run")
    try:
        entity = LegalEntityIdentity.objects.get(
            id=legal_entity_id,
            organization_id=organization_id,
        )
    except LegalEntityIdentity.DoesNotExist:
        _fail("LEGAL_ENTITY_NOT_FOUND", "legal entity was not found in the organization")
    study = run.study
    if (
        campaign.mandate_id != study.mandate_id
        or campaign.mandate_version != study.mandate_version
        or campaign.hypothesis_id != study.product_market_hypothesis_id
        or campaign.product_snapshot_id != study.product_snapshot_id
        or campaign.runtime_binding_id != study.runtime_binding_id
    ):
        _fail("ADMISSION_CAMPAIGN_LINEAGE_MISMATCH", "campaign lineage does not match the study")
    if now < study.admitted_at or now >= study.expires_at:
        _fail("LIVE_SHADOW_RUNTIME_FENCE_CHANGED", "study is outside its admission window")

    decision = (
        ShadowQualificationDecision.objects.select_related("buyer_signal")
        .prefetch_related("evidence_links__evidence_snapshot")
        .filter(
            organization_id=organization_id,
            search_run=run,
            legal_entity=entity,
        )
        .order_by("-decision_version", "-created_at", "-id")
        .first()
    )
    if decision is None:
        _fail("QUALIFICATION_DECISION_REQUIRED", "no qualification decision exists for the entity")
    if (
        decision.recommendation != "CANARY_CANDIDATE"
        or decision.qualification_level != "ACTIVE_BUYER_SIGNAL"
        or not decision.shadow_only
        or decision.customer_side_effects
    ):
        _fail(
            "ADMISSION_CANARY_GATE_NOT_MET",
            "only a CANARY_CANDIDATE decision can be admitted",
        )

    from market_research.services import (
        MarketResearchQualificationError,
        MarketResearchScopeError,
        validate_source_verification_application_for_decision,
    )

    try:
        validate_source_verification_application_for_decision(decision=decision)
    except (MarketResearchQualificationError, MarketResearchScopeError) as error:
        if str(error) == "SOURCE_VERIFICATION_APPLICATION_REQUIRED":
            _fail(
                "ADMISSION_SOURCE_VERIFICATION_APPLICATION_REQUIRED",
                "qualification decision has no SourceVerifier Artifact application",
            )
        _fail(
            "ADMISSION_SOURCE_VERIFICATION_APPLICATION_INVALID",
            "SourceVerifier Artifact application or evidence lineage drifted",
        )

    stable_key = entity.registration_identifier or entity.official_domain
    if not stable_key:
        _fail("ADMISSION_ENTITY_UNSTABLE", "entity has no stable registration or domain key")
    normalized_account_key = f"legal-entity:{entity.jurisdiction}:{stable_key}"
    legal_entity_key = f"legal-entity:{entity.id}"
    account_profile = {
        "identity_hash": entity.identity_hash,
        "jurisdiction": entity.jurisdiction,
        "legal_name": entity.legal_name,
        "normalized_legal_name": entity.normalized_legal_name,
        "official_domain": entity.official_domain,
        "operating_status": entity.operating_status,
        "registration_identifier": entity.registration_identifier,
        "verified_at": entity.verified_at.isoformat(),
    }

    existing = (
        ProspectJourney.objects.select_for_update()
        .filter(campaign=campaign, normalized_account_key=normalized_account_key)
        .first()
    )
    if existing is not None:
        existing_hashes = set(existing.gate_results.values_list("input_hash", flat=True))
        if existing.account_profile != account_profile or existing_hashes != {
            decision.decision_input_hash
        }:
            _fail(
                "JOURNEY_ADMISSION_KEY_REUSED",
                "campaign/account key already exists with different inputs",
            )
        return JourneyAdmissionResult(
            journey_id=existing.id,
            status=existing.status,
            created=False,
            evidence_count=existing.evidence_objects.count(),
            gate_count=existing.gate_results.count(),
            score_component_count=existing.score_components.count(),
            handoff_id=existing.handoff_id,
        )
    if campaign.journeys.count() >= campaign.target_count:
        _fail("CAMPAIGN_TARGET_REACHED", "campaign target count is already satisfied")

    journey = ProspectJourney.objects.create(
        organization_id=campaign.organization_id,
        execution_mode=ExecutionMode.LIVE,
        correlation_id=campaign.correlation_id,
        simulation=False,
        scenario_id=None,
        campaign=campaign,
        mandate=campaign.mandate,
        mandate_version=campaign.mandate_version,
        hypothesis=campaign.hypothesis,
        product_snapshot=campaign.product_snapshot,
        runtime_binding=campaign.runtime_binding,
        activation_epoch=campaign.activation_epoch,
        binding_generation=campaign.binding_generation,
        normalized_account_key=normalized_account_key,
        legal_entity_key=legal_entity_key,
        account_profile=account_profile,
        account_type="LEGAL_ENTITY",
        evidence_refs=[],
        account_gate_status=GateOutcome.PASS,
        account_match_score=Decimal("100.000"),
        priority_band="A",
        risks=[],
        unknowns=[],
        delivery_readiness=DeliveryReadiness.NOT_READY,
        status=JourneyStatus.DISCOVERED,
        version=1,
    )
    links = list(decision.evidence_links.all())
    evidence_rows: list[EvidenceObject] = []
    evidence_refs_by_predicate: dict[str, set[str]] = {}
    for link in links:
        evidence = link.evidence_snapshot
        # 同一证据可支撑多个谓词（registry 记录同时支撑身份与状态谓词）；
        # 每条 (evidence, predicate) 物化一行，evidence_ref 以谓词限定以
        # 满足 journey_evidence_ref_uniq(journey, evidence_ref) 约束。
        evidence_ref = f"shadow-evidence:{evidence.id}:{link.predicate_code}"
        evidence_refs_by_predicate.setdefault(link.predicate_code, set()).add(evidence_ref)
        row = EvidenceObject(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            journey=journey,
            evidence_ref=evidence_ref,
            scope=_SHADOW_PREDICATE_SCOPE[link.predicate_code],
            source_type=evidence.source_id,
            source_tier=evidence.evidence_level,
            provider_name=evidence.source_id,
            provider_version=evidence.source_policy_version,
            source_url=evidence.source_uri,
            canonical_url=evidence.source_uri,
            external_source_id=evidence.document_id,
            fetched_at=evidence.captured_at,
            published_at=evidence.published_at,
            observed_at=evidence.captured_at,
            content_hash=evidence.source_content_hash,
            locator=evidence.source_ref,
            excerpt=evidence.sanitized_content[:2000],
            legal_basis=evidence.authorization_basis,
            license_ref="",
            retention_policy=evidence.source_policy_version,
            language="",
            country=entity.jurisdiction,
            subject_entity_ref=legal_entity_key,
            predicate=link.predicate_code,
            object_value={},
            epistemic_type=EpistemicType.VERIFIED_FACT,
            confidence=Decimal("1.0000"),
            valid_until=evidence.expires_at,
            contradiction_refs=[],
            extraction_model_version="",
            extraction_prompt_version="",
        )
        evidence_rows.append(row)
    for row in evidence_rows:
        row.save()
    journey.evidence_refs = [str(row.id) for row in evidence_rows]
    journey.save(update_fields=["evidence_refs", "updated_at"])

    for code in QualificationPredicate.values:
        outcome = decision.predicate_outcomes[code]
        GateResult.objects.create(
            organization_id=journey.organization_id,
            execution_mode=journey.execution_mode,
            correlation_id=journey.correlation_id,
            simulation=journey.simulation,
            scenario_id=journey.scenario_id,
            journey=journey,
            gate_code=code,
            critical=True,
            outcome=GateOutcome(outcome),
            required_predicates=[code],
            evidence_refs=sorted(evidence_refs_by_predicate.get(code, set())),
            contrary_evidence_refs=[],
            reason_codes=[f"{code}_{outcome}"],
            rule_version=decision.rule_version,
            input_hash=decision.decision_input_hash,
            evaluated_at=decision.evaluated_at,
        )
    AuditEvent.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-journey-service",
        action="prospect_journey.admitted",
        entity_type="ProspectJourney",
        entity_id=journey.id,
        before={},
        after={
            "campaign_id": str(campaign.id),
            "decision_input_hash": decision.decision_input_hash,
            "decision_version": decision.decision_version,
            "normalized_account_key": normalized_account_key,
        },
        request_id=request_id,
    )
    return JourneyAdmissionResult(
        journey_id=journey.id,
        status=journey.status,
        created=True,
        evidence_count=len(evidence_rows),
        gate_count=len(links),
        score_component_count=0,
        handoff_id=None,
    )


@dataclass(frozen=True, slots=True)
class OutcomeRecommendationResult:
    recommendation_id: UUID
    journey_id: UUID
    action: str
    reason_codes: list[str]
    status: str
    created: bool
    handoff_id: UUID | None


@transaction.atomic
def propose_outcome_recommendation(
    *,
    organization_id: UUID,
    journey_id: UUID,
    model_route: str = "program-outcome-offline-v2",
    now: datetime | None = None,
    request_id: str = "",
) -> OutcomeRecommendationResult:
    """Draft an AI recommendation from one Journey's sanitized real outcome.

    The input is sanitized to enums, statuses and hashes only - never
    enterprise names, URLs or raw payload bodies.  Deterministic fences
    (BLOCK/REVIEW/DEFER) always win: the draft is forced to STOP and the fence
    reason is kept.  The draft is never applied automatically and never expands
    country, channel or budget; a human accepts it in-product.
    """

    _ = now or timezone.now()
    try:
        journey = (
            ProspectJourney.objects.select_for_update(of=("self",))
            .select_related("campaign__mandate")
            .get(id=journey_id, organization_id=organization_id)
        )
    except ProspectJourney.DoesNotExist:
        _fail("JOURNEY_NOT_FOUND", "Journey was not found in the organization")

    recent_event_rows = list(
        journey.engagement_events.order_by("-occurred_at", "-id")[:5].values("id", "event_type")
    )
    recent_events = [row["event_type"] for row in recent_event_rows]
    latest_schedule = journey.followup_schedules.order_by("-created_at", "-id").first()
    latest_policy = journey.policy_decisions.order_by("-created_at", "-id").first()
    open_handoff = (
        Handoff.objects.filter(
            journey=journey,
            status__in=[HandoffStatus.OPEN, HandoffStatus.ACCEPTED],
        )
        .order_by("-opened_at", "-id")
        .first()
    )
    reserved = BudgetReservation.objects.filter(
        journey=journey,
        status__in=[ReservationStatus.RESERVED, ReservationStatus.COMMITTED],
    ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0")
    budget_cap = journey.campaign.budget_cap if journey.campaign_id else Decimal("0")
    budget_state = "EXHAUSTED" if budget_cap > 0 and reserved >= budget_cap else "OK"

    policy_decision = latest_policy.decision if latest_policy else ""
    deterministic_fence = (
        policy_decision
        if policy_decision in {PolicyDecision.BLOCK, PolicyDecision.REVIEW, PolicyDecision.DEFER}
        else "OK"
    )
    evidence_refs = [
        *[f"engagement-event:{row['id']}" for row in recent_event_rows],
        *([f"followup-schedule:{latest_schedule.id}"] if latest_schedule else []),
        *([f"policy-decision:{latest_policy.id}"] if latest_policy else []),
        *([f"handoff:{open_handoff.id}"] if open_handoff else []),
    ][:8]
    input_doc = {
        "schema_version": OUTCOME_INPUT_SCHEMA_VERSION,
        "journey_status": journey.status,
        "recent_event_types": list(recent_events),
        "followup_status": latest_schedule.status if latest_schedule else None,
        "handoff_status": open_handoff.status if open_handoff else None,
        "deterministic_fence": deterministic_fence,
        "budget_state": budget_state,
        "input_set_ref": f"sha256:{canonical_sha256({'journey_id': str(journey.id)})}",
        "evidence_refs": evidence_refs,
    }
    input_hash = canonical_sha256(input_doc)

    existing = (
        AiRecommendation.objects.filter(journey=journey, input_hash=input_hash)
        .order_by("-created_at", "-id")
        .first()
    )
    if existing is not None:
        return OutcomeRecommendationResult(
            recommendation_id=existing.id,
            journey_id=journey.id,
            action=existing.action,
            reason_codes=list(existing.reason_codes),
            status=existing.status,
            created=False,
            handoff_id=None,
        )

    draft = propose_outcome_draft(input_doc)
    recommendation = AiRecommendation.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        correlation_id=journey.correlation_id,
        simulation=journey.simulation,
        scenario_id=journey.scenario_id,
        journey=journey,
        action=draft.action,
        reason_codes=list(draft.reason_codes),
        evidence_refs=list(draft.evidence_refs),
        input_hash=input_hash,
        model_route=model_route,
        status=AiRecommendationStatus.DRAFT,
    )

    linked_handoff_id: UUID | None = None
    if open_handoff is not None:
        open_handoff.recommended_action = draft.action
        open_handoff.recommended_action_reason = ";".join(draft.reason_codes)[:512]
        open_handoff.save(
            update_fields=["recommended_action", "recommended_action_reason", "updated_at"]
        )
        linked_handoff_id = open_handoff.id

    AuditEvent.objects.create(
        organization_id=journey.organization_id,
        execution_mode=journey.execution_mode,
        actor_type=ActorType.SYSTEM,
        actor_id="growth-outcome-recommendation-service",
        action="prospect_journey.ai_recommendation_drafted",
        entity_type="ProspectJourney",
        entity_id=journey.id,
        before={},
        after={
            "recommendation_id": str(recommendation.id),
            "action": draft.action,
            "input_hash": input_hash,
            "model_route": model_route,
        },
        request_id=request_id,
    )
    return OutcomeRecommendationResult(
        recommendation_id=recommendation.id,
        journey_id=journey.id,
        action=draft.action,
        reason_codes=list(draft.reason_codes),
        status=recommendation.status,
        created=True,
        handoff_id=linked_handoff_id,
    )
