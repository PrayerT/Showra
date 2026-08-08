from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ScenarioExecutionProfile,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRuntimeBinding,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)

from .models import (
    EXPERIMENT_OPEN_STATUSES,
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperiment,
    MarketExperimentStatus,
)


class ExperimentCreationError(ValueError):
    """Fail-closed deterministic creation error with a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class ExperimentCampaignCreationResult:
    experiment_id: UUID
    campaign_id: UUID
    hypothesis_id: UUID
    operation_key: str
    request_fingerprint: str
    created: bool


def _fail(reason_code: str, message: str) -> None:
    raise ExperimentCreationError(reason_code, message)


def _decimal(value: Decimal, *, field: str) -> Decimal:
    try:
        normalized = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} must be a finite decimal")
    if not normalized.is_finite():
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} must be a finite decimal")
    try:
        quantized = normalized.quantize(Decimal("0.01"))
    except InvalidOperation:
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} exceeds supported precision")
    if normalized != quantized:
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} supports at most two decimals")
    return quantized


def _strict_mapping(value: Mapping[str, Any], *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} must be a JSON object")
    normalized = dict(value)
    if not normalized:
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} must not be empty")
    try:
        json.dumps(
            normalized,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        _fail("EXPERIMENT_INPUT_INVALID", f"{field} is not canonical JSON: {exc}")
    return normalized


def _request_fingerprint(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _get_locked_scope(
    *,
    organization_id: UUID,
    team_id: UUID,
    runtime_binding_id: UUID,
    mandate_id: UUID,
    hypothesis_id: UUID,
) -> tuple[CompanyGrowthTeam, TeamRuntimeBinding, GrowthMandate, ProductMarketHypothesis]:
    try:
        # The mode-scoped binding is the pause/stop/experiment linearization
        # fence.  Worker roles deliberately have SELECT-only access to the
        # shared Team and active Mandate tables, so attempting FOR UPDATE on
        # either would both exceed least privilege and fail in PostgreSQL.
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            id=runtime_binding_id,
            organization_id=organization_id,
            team_id=team_id,
        )
    except TeamRuntimeBinding.DoesNotExist:
        _fail("EXPERIMENT_SCOPE_NOT_FOUND", "runtime binding was not found for the team")
    try:
        team = CompanyGrowthTeam.objects.get(
            id=team_id,
            organization_id=organization_id,
        )
    except CompanyGrowthTeam.DoesNotExist:
        _fail("EXPERIMENT_SCOPE_NOT_FOUND", "growth team was not found in the organization")
    try:
        mandate = GrowthMandate.objects.get(
            id=mandate_id,
            organization_id=organization_id,
            company_growth_team_id=team.id,
        )
    except GrowthMandate.DoesNotExist:
        _fail("EXPERIMENT_SCOPE_NOT_FOUND", "mandate was not found for the team")
    try:
        hypothesis = (
            ProductMarketHypothesis.objects.select_for_update(of=("self",))
            .select_related("product_snapshot", "scenario")
            .get(
                id=hypothesis_id,
                organization_id=organization_id,
                team_id=team.id,
            )
        )
    except ProductMarketHypothesis.DoesNotExist:
        _fail("EXPERIMENT_SCOPE_NOT_FOUND", "hypothesis was not found for the team")
    return team, binding, mandate, hypothesis


def _assert_fresh_dry_run_scope(
    *,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    hypothesis: ProductMarketHypothesis,
    now: datetime,
) -> None:
    if team.status != TeamStatus.ACTIVE or team.active_runtime_binding_id != binding.id:
        _fail("TEAM_RUNTIME_INACTIVE", "team does not own an active runtime binding")
    if (
        binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id is None
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
    ):
        _fail(
            "RUNTIME_BINDING_NOT_OFFLINE_REPLAY",
            "experiment creation requires an active DRY_RUN OFFLINE_REPLAY binding",
        )
    if (
        binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.execution_mode != ExecutionMode.DRY_RUN
        or mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "pinned mandate is not effective and ACTIVE")
    if not mandate.allow_auto_create_experiment:
        _fail(
            "EXPERIMENT_CREATION_NOT_AUTHORIZED",
            "mandate does not authorize automatic experiment creation",
        )
    scenario = hypothesis.scenario
    if (
        hypothesis.execution_mode != ExecutionMode.DRY_RUN
        or not hypothesis.simulation
        or hypothesis.scenario_id != binding.scenario_id
        or hypothesis.correlation_id != binding.correlation_id
        or scenario is None
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
    ):
        _fail("HYPOTHESIS_CONTEXT_MISMATCH", "hypothesis is outside the active replay context")
    if (
        hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate.version
        or hypothesis.product_snapshot.organization_id != team.organization_id
        or hypothesis.product_snapshot.execution_mode != ExecutionMode.DRY_RUN
        or not hypothesis.product_snapshot.simulation
        or hypothesis.product_snapshot.scenario_id != binding.scenario_id
    ):
        _fail("HYPOTHESIS_LINEAGE_MISMATCH", "hypothesis lineage drifted from its pinned inputs")
    if hypothesis.status != ProductMarketHypothesisStatus.SELECTED:
        _fail("HYPOTHESIS_NOT_SELECTED", "a fresh experiment requires a SELECTED hypothesis")


def _existing_result(
    *,
    experiment: MarketExperiment,
    request_fingerprint: str,
) -> ExperimentCampaignCreationResult:
    if experiment.request_fingerprint != request_fingerprint:
        _fail(
            "EXPERIMENT_OPERATION_KEY_REUSED",
            "operation key was already committed with different inputs",
        )
    try:
        campaign = AutopilotCampaign.objects.get(
            experiment=experiment,
            batch_ordinal=1,
        )
    except AutopilotCampaign.DoesNotExist:
        _fail(
            "EXPERIMENT_IDEMPOTENCY_INCOMPLETE",
            "committed experiment is missing its first campaign",
        )
    if campaign.request_fingerprint != request_fingerprint:
        _fail(
            "EXPERIMENT_IDEMPOTENCY_INCOMPLETE",
            "experiment and campaign fingerprints disagree",
        )
    return ExperimentCampaignCreationResult(
        experiment_id=experiment.id,
        campaign_id=campaign.id,
        hypothesis_id=experiment.hypothesis_id,
        operation_key=experiment.operation_key,
        request_fingerprint=request_fingerprint,
        created=False,
    )


@transaction.atomic
def create_dry_run_experiment_campaign(
    *,
    organization_id: UUID,
    team_id: UUID,
    runtime_binding_id: UUID,
    mandate_id: UUID,
    hypothesis_id: UUID,
    operation_key: str,
    experiment_budget: Decimal,
    target_sample_size: int,
    daily_delivery_limit: int,
    success_criteria: Mapping[str, Any],
    stop_conditions: Mapping[str, Any],
    evaluation_due_at: datetime,
    execution_plan: Mapping[str, Any],
    target_count: int,
    campaign_budget_cap: Decimal | None = None,
    experiment_version: int = 1,
    campaign_version: int = 1,
    decision_at: datetime | None = None,
) -> ExperimentCampaignCreationResult:
    """Atomically turn one selected replay hypothesis into its first campaign.

    This is deliberately only the Slice 3 schema hand-off.  It creates no Journey,
    Provider request, page, message, delivery intent, or external side effect.
    """

    if (
        not isinstance(operation_key, str)
        or not operation_key
        or operation_key != operation_key.strip()
        or len(operation_key) > 128
    ):
        _fail("EXPERIMENT_INPUT_INVALID", "operation_key must be 1-128 canonical characters")
    if target_sample_size < 1 or daily_delivery_limit < 1 or target_count < 1:
        _fail("EXPERIMENT_INPUT_INVALID", "sample, daily, and campaign targets must be positive")
    if target_count > target_sample_size:
        _fail("EXPERIMENT_INPUT_INVALID", "campaign target cannot exceed experiment sample size")
    if experiment_version < 1 or campaign_version < 1:
        _fail("EXPERIMENT_INPUT_INVALID", "experiment and campaign versions must be positive")
    if timezone.is_naive(evaluation_due_at):
        _fail("EXPERIMENT_INPUT_INVALID", "evaluation_due_at must be timezone-aware")
    if decision_at is not None and timezone.is_naive(decision_at):
        _fail("EXPERIMENT_INPUT_INVALID", "decision_at must be timezone-aware")

    normalized_experiment_budget = _decimal(experiment_budget, field="experiment_budget")
    normalized_campaign_budget = _decimal(
        campaign_budget_cap if campaign_budget_cap is not None else experiment_budget,
        field="campaign_budget_cap",
    )
    normalized_success = _strict_mapping(success_criteria, field="success_criteria")
    normalized_stop = _strict_mapping(stop_conditions, field="stop_conditions")
    normalized_plan = _strict_mapping(execution_plan, field="execution_plan")

    team, binding, mandate, hypothesis = _get_locked_scope(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=runtime_binding_id,
        mandate_id=mandate_id,
        hypothesis_id=hypothesis_id,
    )
    existing = MarketExperiment.objects.filter(
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=binding.scenario_id,
        operation_key=operation_key,
    ).first()
    if decision_at is not None:
        scenario = hypothesis.scenario
        if (
            binding.execution_mode != ExecutionMode.DRY_RUN
            or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
            or not binding.simulation
            or scenario is None
            or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
            or not hypothesis.simulation
        ):
            _fail(
                "EXPERIMENT_DECISION_CLOCK_NOT_ALLOWED",
                "explicit decision_at is limited to DRY_RUN simulation OFFLINE_REPLAY",
            )
        if decision_at != scenario.clock_origin:
            _fail(
                "EXPERIMENT_DECISION_CLOCK_MISMATCH",
                "decision_at must equal the frozen Scenario clock origin",
            )
        resolved_decision_at = decision_at
    elif existing is not None:
        if existing.started_at is None:
            _fail(
                "EXPERIMENT_IDEMPOTENCY_INCOMPLETE",
                "existing experiment has no persisted decision time",
            )
        resolved_decision_at = existing.started_at
    else:
        scenario = hypothesis.scenario
        if (
            binding.execution_mode != ExecutionMode.DRY_RUN
            or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
            or not binding.simulation
            or scenario is None
            or scenario.execution_profile != ScenarioExecutionProfile.OFFLINE_REPLAY
            or not hypothesis.simulation
        ):
            _fail(
                "EXPERIMENT_DECISION_CLOCK_NOT_ALLOWED",
                "fresh DRY_RUN experiment requires a frozen OFFLINE_REPLAY Scenario clock",
            )
        # A production-equivalent DRY_RUN must not inherit the host wall clock.
        # Callers may omit decision_at, but the service still deterministically
        # pins the experiment to the immutable Scenario origin.
        resolved_decision_at = scenario.clock_origin
    fingerprint_payload = {
        "organization_id": str(organization_id),
        "team_id": str(team_id),
        "runtime_binding_id": str(runtime_binding_id),
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
        "scenario_id": str(binding.scenario_id),
        "mandate_id": str(mandate_id),
        "mandate_version": mandate.version,
        "hypothesis_id": str(hypothesis_id),
        "product_snapshot_id": str(hypothesis.product_snapshot_id),
        "operation_key": operation_key,
        "experiment_version": experiment_version,
        "campaign_version": campaign_version,
        "experiment_budget": str(normalized_experiment_budget),
        "campaign_budget_cap": str(normalized_campaign_budget),
        "target_sample_size": target_sample_size,
        "daily_delivery_limit": daily_delivery_limit,
        "target_count": target_count,
        "success_criteria": normalized_success,
        "stop_conditions": normalized_stop,
        "evaluation_due_at": evaluation_due_at.astimezone(UTC).isoformat(),
        "execution_plan": normalized_plan,
    }
    legacy_fingerprint = _request_fingerprint(
        {"schema_version": "dry-run-experiment-campaign.v1", **fingerprint_payload}
    )
    fingerprint = _request_fingerprint(
        {
            "schema_version": "dry-run-experiment-campaign.v2",
            **fingerprint_payload,
            "decision_at": resolved_decision_at.astimezone(UTC).isoformat(),
        }
    )
    if existing is not None:
        if existing.request_fingerprint == legacy_fingerprint:
            return _existing_result(
                experiment=existing,
                request_fingerprint=legacy_fingerprint,
            )
        return _existing_result(experiment=existing, request_fingerprint=fingerprint)

    _assert_fresh_dry_run_scope(
        team=team,
        binding=binding,
        mandate=mandate,
        hypothesis=hypothesis,
        now=resolved_decision_at,
    )
    if evaluation_due_at <= resolved_decision_at:
        _fail("EXPERIMENT_INPUT_INVALID", "evaluation must be due in the future")
    if normalized_experiment_budget <= 0 or normalized_campaign_budget <= 0:
        _fail("EXPERIMENT_INPUT_INVALID", "experiment and campaign budgets must be positive")
    if normalized_campaign_budget > normalized_experiment_budget:
        _fail("EXPERIMENT_INPUT_INVALID", "campaign budget cannot exceed experiment budget")
    if (
        normalized_experiment_budget > mandate.experiment_budget_cap
        or normalized_experiment_budget > mandate.total_budget
        or daily_delivery_limit > mandate.daily_delivery_limit
    ):
        _fail("EXPERIMENT_MANDATE_LIMIT_EXCEEDED", "experiment exceeds mandate limits")
    if MarketExperiment.objects.filter(
        team=team,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=binding.scenario_id,
        status__in=EXPERIMENT_OPEN_STATUSES,
    ).exists():
        _fail(
            "ACTIVE_EXPERIMENT_EXISTS",
            "only one active experiment is allowed in a mode/scenario",
        )

    hypothesis.status = ProductMarketHypothesisStatus.TESTING
    hypothesis.save(update_fields=["status", "updated_at"])

    experiment = MarketExperiment.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario_id=binding.scenario_id,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        product_snapshot=hypothesis.product_snapshot,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        operation_key=operation_key,
        request_fingerprint=fingerprint,
        version=experiment_version,
        experiment_budget=normalized_experiment_budget,
        target_sample_size=target_sample_size,
        daily_delivery_limit=daily_delivery_limit,
        success_criteria=normalized_success,
        stop_conditions=normalized_stop,
        evaluation_due_at=evaluation_due_at,
        statistics={},
        status=MarketExperimentStatus.READY,
    )
    experiment.status = MarketExperimentStatus.RUNNING
    experiment.started_at = resolved_decision_at
    experiment.save(update_fields=["status", "started_at", "updated_at"])

    campaign = AutopilotCampaign.objects.create(
        organization_id=organization_id,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario_id=binding.scenario_id,
        team=team,
        mandate=mandate,
        mandate_version=mandate.version,
        hypothesis=hypothesis,
        experiment=experiment,
        growth_program=None,
        product_snapshot=hypothesis.product_snapshot,
        runtime_binding=binding,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        operation_key=operation_key,
        request_fingerprint=fingerprint,
        version=campaign_version,
        batch_ordinal=1,
        execution_plan=normalized_plan,
        target_count=target_count,
        budget_cap=normalized_campaign_budget,
        status=AutopilotCampaignStatus.RUNNING,
        started_at=resolved_decision_at,
        statistics={},
    )
    return ExperimentCampaignCreationResult(
        experiment_id=experiment.id,
        campaign_id=campaign.id,
        hypothesis_id=hypothesis.id,
        operation_key=operation_key,
        request_fingerprint=fingerprint,
        created=True,
    )


@dataclass(frozen=True, slots=True)
class LiveShadowCampaignCreationResult:
    experiment_id: UUID
    campaign_id: UUID
    study_id: UUID
    operation_key: str
    request_fingerprint: str
    experiment_created: bool
    campaign_created: bool


@transaction.atomic
def create_live_shadow_campaign(
    *,
    organization_id: UUID | str,
    study_id: UUID | str,
    target_count: int,
    daily_delivery_limit: int | None = None,
) -> LiveShadowCampaignCreationResult:
    """Turn one Live Shadow study lineage into its first LIVE campaign.

    The study already pins the LIVE lineage (mandate, runtime binding,
    product snapshot, hypothesis); this service materialises that lineage as
    one LIVE ``MarketExperiment`` + ``AutopilotCampaign`` so qualified
    entities can be admitted as ``ProspectJourney`` records.  It creates no
    Journey, Provider request, page, message, delivery intent, or external
    side effect, and it never touches a simulation or DRY_RUN lineage.

    Idempotent per ``(organization, study)``: a second call with the same
    inputs returns the existing experiment/campaign with ``created=False``.
    """
    from market_research.models import LiveShadowStudy

    if not isinstance(target_count, int) or isinstance(target_count, bool) or target_count < 1:
        _fail("EXPERIMENT_INPUT_INVALID", "target_count must be a positive integer")
    try:
        study = LiveShadowStudy.objects.select_related(
            "mandate__company_growth_team",
            "runtime_binding",
            "product_snapshot",
            "product_market_hypothesis",
        ).get(organization_id=organization_id, id=study_id)
    except LiveShadowStudy.DoesNotExist:
        _fail("LIVE_SHADOW_STUDY_NOT_FOUND", "study was not found in the organization")
    if study.execution_mode != ExecutionMode.LIVE or study.simulation:
        _fail("LIVE_SHADOW_MODE_FENCE", "study lineage must be LIVE and not simulated")
    hypothesis = study.product_market_hypothesis
    if hypothesis is None:
        _fail("LIVE_SHADOW_HYPOTHESIS_REQUIRED", "study has no selected hypothesis")
    mandate = study.mandate
    team = mandate.company_growth_team
    binding = study.runtime_binding
    now = timezone.now()
    if now < study.admitted_at or now >= study.expires_at:
        _fail("LIVE_SHADOW_RUNTIME_FENCE_CHANGED", "study is outside its admission window")
    if (
        mandate.status != MandateStatus.ACTIVE
        or team.status != TeamStatus.ACTIVE
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != study.runtime_activation_epoch
        or binding.generation != study.runtime_generation
    ):
        _fail("LIVE_SHADOW_RUNTIME_FENCE_CHANGED", "study runtime or mandate fence is stale")
    if hypothesis.status not in {
        ProductMarketHypothesisStatus.TESTING,
        ProductMarketHypothesisStatus.SELECTED,
    }:
        _fail(
            "LIVE_SHADOW_HYPOTHESIS_NOT_TESTABLE",
            "study hypothesis is not TESTING or SELECTED",
        )
    study_budget = (Decimal(study.budget_limit_micros) / Decimal(1_000_000)).quantize(
        Decimal("0.01")
    )
    if (
        study_budget <= 0
        or study_budget > mandate.experiment_budget_cap
        or study_budget > mandate.total_budget
    ):
        _fail(
            "LIVE_SHADOW_BUDGET_EXCEEDS_MANDATE",
            "study budget must be positive and inside the mandate caps",
        )
    resolved_daily_limit = (
        daily_delivery_limit if daily_delivery_limit is not None else mandate.daily_delivery_limit
    )
    if (
        not isinstance(resolved_daily_limit, int)
        or isinstance(resolved_daily_limit, bool)
        or resolved_daily_limit < 1
        or resolved_daily_limit > mandate.daily_delivery_limit
    ):
        _fail("LIVE_SHADOW_DAILY_LIMIT_INVALID", "daily limit must be positive and inside mandate")

    experiment_key = f"live-shadow:{study.id}:experiment:v1"
    campaign_key = f"live-shadow:{study.id}:campaign:v1"
    fingerprint = _request_fingerprint(
        {
            "campaign_key": campaign_key,
            "experiment_key": experiment_key,
            "study_id": str(study.id),
            "target_count": target_count,
        }
    )
    experiment = (
        MarketExperiment.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            team=team,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_key=experiment_key,
        )
        .first()
    )
    experiment_created = False
    if experiment is None:
        experiment = MarketExperiment.objects.create(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            correlation_id=binding.correlation_id,
            team=team,
            mandate=mandate,
            mandate_version=mandate.version,
            hypothesis=hypothesis,
            product_snapshot=study.product_snapshot,
            runtime_binding=binding,
            activation_epoch=binding.activation_epoch,
            binding_generation=binding.generation,
            operation_key=experiment_key,
            request_fingerprint=fingerprint,
            version=1,
            experiment_budget=study_budget,
            target_sample_size=target_count,
            daily_delivery_limit=resolved_daily_limit,
            success_criteria={"qualified_outcomes": 1},
            stop_conditions={"claim_violations": 1},
            started_at=now,
            evaluation_due_at=study.expires_at,
            statistics={},
            status=MarketExperimentStatus.RUNNING,
        )
        experiment_created = True
    campaign = (
        AutopilotCampaign.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            team=team,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            operation_key=campaign_key,
        )
        .first()
    )
    campaign_created = False
    if campaign is None:
        campaign = AutopilotCampaign.objects.create(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=binding.correlation_id,
            simulation=False,
            scenario_id=None,
            team=team,
            mandate=mandate,
            mandate_version=mandate.version,
            hypothesis=hypothesis,
            experiment=experiment,
            growth_program=None,
            product_snapshot=study.product_snapshot,
            runtime_binding=binding,
            activation_epoch=binding.activation_epoch,
            binding_generation=binding.generation,
            operation_key=campaign_key,
            request_fingerprint=fingerprint,
            version=1,
            batch_ordinal=1,
            execution_plan={
                "lineage": "live-shadow-study",
                "study_id": str(study.id),
                "provider_binding_id": (
                    str(study.search_provider_binding_id)
                    if study.search_provider_binding_id is not None
                    else None
                ),
            },
            target_count=target_count,
            budget_cap=study_budget,
            status=AutopilotCampaignStatus.RUNNING,
            started_at=now,
            statistics={},
        )
        campaign_created = True
    # Activating the campaign starts the experiment: the hypothesis moves
    # from SELECTED (research outcome) into TESTING, mirroring the DRY_RUN
    # experiment creation path.  Idempotent on replay.
    if hypothesis.status != ProductMarketHypothesisStatus.TESTING:
        hypothesis.status = ProductMarketHypothesisStatus.TESTING
        hypothesis.save(update_fields=["status", "updated_at"])
    return LiveShadowCampaignCreationResult(
        experiment_id=experiment.id,
        campaign_id=campaign.id,
        study_id=study.id,
        operation_key=campaign_key,
        request_fingerprint=fingerprint,
        experiment_created=experiment_created,
        campaign_created=campaign_created,
    )
