"""Safe, idempotent bootstrap from a legacy Slice 2 context to Slice 3.

The legacy Mandate, binding, TeamRun, snapshots, Artifacts, and hypotheses are
never rewritten into the new context.  This service first proves that the old
OFFLINE_REPLAY context is drained, then closes its binding, versions the
Mandate, and creates a fresh binding plus frozen 50-product Portfolio TeamRun.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from audit.models import ActorType, AuditEvent
from experiments.models import EXPERIMENT_OPEN_STATUSES, MarketExperiment
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.portfolio_contracts import PortfolioAgentRole, PortfolioRunLimitsV1
from growth_runtime.portfolio_names import (
    GROWTH_LEAD_AGENT_V1,
    GROWTH_LEAD_OUTPUT_SCHEMA_V1,
    MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
    MARKET_RESEARCHER_AGENT_V1,
    PORTFOLIO_STRATEGIST_AGENT_V1,
    PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
    RISK_REVIEW_OUTPUT_SCHEMA_V1,
    RISK_REVIEWER_AGENT_V1,
)
from organizations.models import Organization, OrganizationStatus, OrganizationType
from portfolio.models import (
    CatalogLinkStatus,
    CatalogOrganizationLink,
    OpportunityBacklogItem,
    PortfolioSnapshot,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    SimulationScenario,
    SimulationScenarioStatus,
)
from portfolio.scan_services import (
    assess_frozen_portfolio,
    create_portfolio_snapshot_from_frozen_bundle,
    import_simulation_scenario,
)
from team_runtime.models import (
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1
from teams.services import activate_growth_mandate, create_mandate_version

SLICE3_CONTEXT_SCHEMA_VERSION = "showra.growth.sintera-slice3-context-upgrade.v1"
MANDATE_SUPERSEDED_REASON = "MANDATE_SUPERSEDED"
LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR = "LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR"
_EXPECTED_ASSESSMENTS = {
    ProductPromotionStatus.READY: 6,
    ProductPromotionStatus.REVIEW_REQUIRED: 6,
    ProductPromotionStatus.NOT_READY: 38,
}
_ROLE_CONTRACTS = {
    PortfolioAgentRole.PORTFOLIO_STRATEGIST: (
        "PROPOSE_PRODUCT_MARKET_HYPOTHESIS",
        PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
        PORTFOLIO_STRATEGIST_AGENT_V1,
    ),
    PortfolioAgentRole.MARKET_RESEARCHER: (
        "VALIDATE_DIRECT_CUSTOMER_MARKET",
        MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
        MARKET_RESEARCHER_AGENT_V1,
    ),
    PortfolioAgentRole.RISK_REVIEWER: (
        "REVIEW_PRODUCT_MARKET_RISK",
        RISK_REVIEW_OUTPUT_SCHEMA_V1,
        RISK_REVIEWER_AGENT_V1,
    ),
    PortfolioAgentRole.GROWTH_LEAD: (
        "SELECT_PORTFOLIO_OPPORTUNITY",
        GROWTH_LEAD_OUTPUT_SCHEMA_V1,
        GROWTH_LEAD_AGENT_V1,
    ),
}


class Slice3ContextUpgradeError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class Slice3ContextUpgradeResult:
    organization_id: uuid.UUID
    team_id: uuid.UUID
    old_mandate_id: uuid.UUID
    old_binding_id: uuid.UUID
    old_selected_hypothesis_id: uuid.UUID
    mandate_id: uuid.UUID
    mandate_version: int
    binding_id: uuid.UUID
    activation_epoch: int
    team_run_id: uuid.UUID
    portfolio_snapshot_id: uuid.UUID
    created: bool
    external_side_effect_count: int = 0


def _fail(reason_code: str, message: str) -> None:
    raise Slice3ContextUpgradeError(reason_code, message)


def _audit(
    *,
    organization: Organization,
    actor: Any | None,
    action: str,
    entity: Any,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
    request_id: str,
) -> None:
    AuditEvent.objects.create(
        organization=organization,
        actor_type=ActorType.USER if actor is not None else ActorType.SYSTEM,
        actor_id=str(actor.pk) if actor is not None else "slice3-context-upgrade",
        action=action,
        entity_type=type(entity).__name__,
        entity_id=entity.id,
        before=dict(before) if before is not None else None,
        after={
            key: str(value) if isinstance(value, uuid.UUID) else value
            for key, value in after.items()
        },
        request_id=request_id,
    )


def _assert_organization(organization: Organization) -> None:
    if (
        organization.status != OrganizationStatus.ACTIVE
        or organization.type != OrganizationType.SUPPLIER
    ):
        _fail("ORGANIZATION_NOT_ACTIVE_SUPPLIER", "organization is not an active supplier")


def _mandate_is_slice3_ready(mandate: GrowthMandate) -> bool:
    return (
        mandate.execution_mode == ExecutionMode.DRY_RUN
        and mandate.status == MandateStatus.ACTIVE
        and mandate.daily_delivery_limit == 10
        and mandate.total_budget == Decimal("500.00")
        and mandate.max_followups == 1
        and mandate.allow_auto_create_experiment
        and mandate.allow_auto_promote
        and mandate.experiment_budget_cap >= Decimal("100.00")
        and mandate.allowed_claim_policy.get("approved_claims_only", False)
    )


def _assert_old_context_drained(
    *,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
) -> None:
    if (
        TeamRun.objects.select_for_update()
        .filter(
            runtime_binding=binding,
            status__in=[TeamRunStatus.QUEUED, TeamRunStatus.RUNNING],
        )
        .exists()
    ):
        _fail(
            "SLICE3_CONTEXT_TEAM_RUN_OPEN",
            "old binding still owns a QUEUED or RUNNING TeamRun",
        )
    if (
        MarketExperiment.objects.select_for_update()
        .filter(
            team=team,
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=binding.scenario_id,
            status__in=EXPERIMENT_OPEN_STATUSES,
        )
        .exists()
    ):
        _fail(
            "SLICE3_CONTEXT_EXPERIMENT_OPEN",
            "an open MarketExperiment prevents Mandate replacement",
        )


def _settle_legacy_stop_control_intents(
    *,
    organization: Organization,
    binding: TeamRuntimeBinding,
    actor: Any | None,
    request_id: str,
) -> bool:
    """Settle only abandoned STOP intents for a supervisor-less legacy binding."""

    now = timezone.now()
    commands = list(
        RuntimeCommand.objects.select_for_update()
        .filter(runtime_binding=binding)
        .exclude(status__in=[RuntimeCommandStatus.APPLIED, RuntimeCommandStatus.FAILED])
        .order_by("created_at")
    )
    if any(command.command_type != RuntimeCommandType.STOP for command in commands):
        _fail(
            "SLICE3_CONTEXT_RUNTIME_COMMAND_PENDING",
            "legacy binding has a pending command other than STOP",
        )
    outboxes = list(
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .filter(runtime_binding=binding)
        .exclude(status__in=[OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER])
        .select_related("command")
        .order_by("created_at")
    )
    for outbox in outboxes:
        if outbox.command is None or outbox.command.command_type != RuntimeCommandType.STOP:
            _fail(
                "SLICE3_CONTEXT_RUNTIME_OUTBOX_PENDING",
                "legacy binding has a pending outbox that is not a STOP intent",
            )
        if (
            outbox.status == OutboxStatus.DISPATCHING
            and outbox.leased_until is not None
            and outbox.leased_until > now
        ):
            _fail(
                "SLICE3_CONTEXT_RUNTIME_OUTBOX_IN_FLIGHT",
                "legacy STOP outbox still owns an active dispatch lease",
            )
    outbox_command_ids = {outbox.command_id for outbox in outboxes}
    if any(
        command.status in {RuntimeCommandStatus.PENDING, RuntimeCommandStatus.OUTBOXED}
        and command.id not in outbox_command_ids
        for command in commands
    ):
        _fail(
            "SLICE3_CONTEXT_RUNTIME_COMMAND_ORPHANED",
            "legacy STOP command has no pending outbox to settle",
        )
    if not commands and not outboxes:
        return False

    before = {
        "commands": [{"id": str(command.id), "status": command.status} for command in commands],
        "outboxes": [{"id": str(outbox.id), "status": outbox.status} for outbox in outboxes],
    }
    for outbox in outboxes:
        outbox.status = OutboxStatus.DEAD_LETTER
        outbox.leased_until = None
        outbox.last_error = LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR
        outbox.save(update_fields=["status", "leased_until", "last_error", "updated_at"])
    for command in commands:
        command.status = RuntimeCommandStatus.APPLIED
        command.applied_at = now
        command.error_code = ""
        command.error_details = {
            "settled_by": SLICE3_CONTEXT_SCHEMA_VERSION,
            "reason_code": LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR,
        }
        command.save(
            update_fields=[
                "status",
                "applied_at",
                "error_code",
                "error_details",
                "updated_at",
            ]
        )
    _audit(
        organization=organization,
        actor=actor,
        action="runtime_binding.legacy_stop_intents_settled",
        entity=binding,
        before=before,
        after={
            "command_ids": [str(command.id) for command in commands],
            "outbox_ids": [str(outbox.id) for outbox in outboxes],
            "command_status": RuntimeCommandStatus.APPLIED,
            "outbox_status": OutboxStatus.DEAD_LETTER,
            "reason_code": LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR,
        },
        request_id=request_id,
    )
    if (
        RuntimeCommand.objects.filter(runtime_binding=binding)
        .exclude(status__in=[RuntimeCommandStatus.APPLIED, RuntimeCommandStatus.FAILED])
        .exists()
        or RuntimeOutboxMessage.objects.filter(runtime_binding=binding)
        .exclude(status__in=[OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER])
        .exists()
    ):
        _fail(
            "SLICE3_CONTEXT_RUNTIME_CONTROL_UNSETTLED",
            "legacy runtime control records did not reach terminal states",
        )
    return True


def _selected_hypothesis_for_old_context(
    *,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    scenario: SimulationScenario,
) -> ProductMarketHypothesis:
    selected = list(
        ProductMarketHypothesis.objects.select_for_update().filter(
            team=team,
            mandate=mandate,
            scenario=scenario,
            status=ProductMarketHypothesisStatus.SELECTED,
        )
    )
    if len(selected) != 1:
        _fail(
            "SLICE3_CONTEXT_SELECTED_HYPOTHESIS_INVALID",
            "legacy Slice 2 context must contain exactly one SELECTED hypothesis",
        )
    return selected[0]


def _stale_old_selection(
    *,
    organization: Organization,
    hypothesis: ProductMarketHypothesis,
    actor: Any | None,
    request_id: str,
) -> None:
    before = {
        "status": hypothesis.status,
        "stale_reason_codes": list(hypothesis.stale_reason_codes),
    }
    hypothesis.status = ProductMarketHypothesisStatus.STALE
    hypothesis.stale_reason_codes = list(
        dict.fromkeys((*hypothesis.stale_reason_codes, MANDATE_SUPERSEDED_REASON))
    )
    hypothesis.save(update_fields=["status", "stale_reason_codes", "updated_at"])
    backlog = (
        OpportunityBacklogItem.objects.select_for_update().filter(hypothesis=hypothesis).first()
    )
    if backlog is not None and MANDATE_SUPERSEDED_REASON not in backlog.blocked_reason_codes:
        backlog.blocked_reason_codes = [
            *backlog.blocked_reason_codes,
            MANDATE_SUPERSEDED_REASON,
        ]
        backlog.save(update_fields=["blocked_reason_codes", "updated_at"])
    _audit(
        organization=organization,
        actor=actor,
        action="product_market_hypothesis.staled",
        entity=hypothesis,
        before=before,
        after={
            "status": hypothesis.status,
            "stale_reason_codes": hypothesis.stale_reason_codes,
        },
        request_id=request_id,
    )


def _retire_drained_offline_replay_binding(
    *,
    organization: Organization,
    binding: TeamRuntimeBinding,
    actor: Any | None,
    request_id: str,
    stop_intent_settled: bool,
) -> None:
    if (
        binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or binding.execution_mode != ExecutionMode.DRY_RUN
        or not binding.simulation
    ):
        _fail(
            "SLICE3_CONTEXT_BINDING_NOT_RETIRABLE",
            "only a DRY_RUN simulation OFFLINE_REPLAY binding can be retired locally",
        )
    if binding.observed_state == RuntimeObservedState.STOPPED:
        _fail(
            "SLICE3_CONTEXT_BINDING_ALREADY_STOPPED",
            "legacy active binding was already stopped",
        )
    if binding.desired_state == RuntimeDesiredState.STOPPED and not stop_intent_settled:
        _fail(
            "SLICE3_CONTEXT_BINDING_STATE_INVALID",
            "STOPPED intent has no safely settled legacy STOP command",
        )
    if binding.desired_state not in {
        RuntimeDesiredState.RUNNING,
        RuntimeDesiredState.PAUSED,
        RuntimeDesiredState.STOPPED,
    }:
        _fail(
            "SLICE3_CONTEXT_BINDING_STATE_INVALID",
            "legacy binding is already stopping or has an invalid desired state",
        )
    now = timezone.now()
    before = {
        "desired_state": binding.desired_state,
        "observed_state": binding.observed_state,
        "last_domain_revision": binding.last_domain_revision,
    }
    already_requested = binding.desired_state == RuntimeDesiredState.STOPPED
    binding.desired_state = RuntimeDesiredState.STOPPED
    binding.observed_state = RuntimeObservedState.STOPPING
    if not already_requested:
        binding.last_domain_revision += 1
    binding.last_heartbeat_at = now
    binding.full_clean()
    binding.save(
        update_fields=[
            "desired_state",
            "observed_state",
            "last_domain_revision",
            "last_heartbeat_at",
            "updated_at",
        ]
    )
    _audit(
        organization=organization,
        actor=actor,
        action="runtime_binding.drained_offline_replay_stop_started",
        entity=binding,
        before=before,
        after={
            "desired_state": binding.desired_state,
            "observed_state": binding.observed_state,
            "last_domain_revision": binding.last_domain_revision,
            "reason_code": LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR,
        },
        request_id=request_id,
    )
    binding.observed_state = RuntimeObservedState.STOPPED
    binding.stopped_at = now
    binding.full_clean()
    binding.save(update_fields=["observed_state", "stopped_at", "updated_at"])
    _audit(
        organization=organization,
        actor=actor,
        action="runtime_binding.drained_offline_replay_retired",
        entity=binding,
        before={
            "desired_state": RuntimeDesiredState.STOPPED,
            "observed_state": RuntimeObservedState.STOPPING,
            "last_domain_revision": binding.last_domain_revision,
        },
        after={
            "desired_state": binding.desired_state,
            "observed_state": binding.observed_state,
            "last_domain_revision": binding.last_domain_revision,
            "reason_code": LEGACY_OFFLINE_REPLAY_NO_SUPERVISOR,
        },
        request_id=request_id,
    )


def _create_new_binding(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    scenario: SimulationScenario,
    previous_binding: TeamRuntimeBinding,
    actor: Any | None,
    request_id: str,
) -> TeamRuntimeBinding:
    epoch = (
        TeamRuntimeBinding.objects.filter(team=team).aggregate(value=Max("activation_epoch"))[
            "value"
        ]
        or 0
    ) + 1
    now = timezone.now()
    binding = TeamRuntimeBinding(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=uuid.uuid4(),
        simulation=True,
        scenario_id=scenario.id,
        team=team,
        activation_epoch=epoch,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace=previous_binding.temporal_namespace,
        task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        workflow_id=(
            f"growth-supervisor:sintera-slice3-context:{team.id}:"
            f"mandate-v{mandate.version}:epoch-{epoch}"
        ),
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.STARTING,
        last_domain_revision=1,
        started_at=now,
        last_heartbeat_at=now,
    )
    binding.full_clean()
    binding.save()
    old_roster = team.agent_roster_version
    team.active_runtime_binding = binding
    team.agent_roster_version = COMPANY_GROWTH_ROSTER_VERSION_V1
    team.status = TeamStatus.ACTIVE
    team.pause_reason = ""
    team.degraded_reason = ""
    team.version += 1
    team.full_clean()
    team.save(
        update_fields=[
            "active_runtime_binding",
            "agent_roster_version",
            "status",
            "pause_reason",
            "degraded_reason",
            "version",
            "updated_at",
        ]
    )
    if old_roster != team.agent_roster_version:
        _audit(
            organization=organization,
            actor=actor,
            action="company_growth_team.roster_upgraded",
            entity=team,
            before={"agent_roster_version": old_roster},
            after={"agent_roster_version": team.agent_roster_version},
            request_id=request_id,
        )
    _audit(
        organization=organization,
        actor=actor,
        action="runtime_binding.slice3_context_created",
        entity=binding,
        before=None,
        after={
            "mandate_id": mandate.id,
            "mandate_version": mandate.version,
            "activation_epoch": epoch,
            "scenario_id": scenario.id,
            "previous_binding_id": previous_binding.id,
        },
        request_id=request_id,
    )
    return binding


def _create_scan_team_run(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    scenario: SimulationScenario,
) -> TeamRun:
    now = timezone.now()
    limits = PortfolioRunLimitsV1()
    team_run = TeamRun(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=binding.correlation_id,
        simulation=True,
        scenario_id=scenario.id,
        team=team,
        runtime_binding=binding,
        trigger_type=TeamRunTriggerType.ACTIVATION,
        mandate=mandate,
        mandate_version=mandate.version,
        limits=limits.model_dump(mode="json"),
        status=TeamRunStatus.RUNNING,
        child_workflow_id=f"growth-team-run:portfolio-scan:{binding.id}:v1",
        started_at=now,
        deadline_at=now + timedelta(seconds=limits.deadline_seconds),
    )
    team_run.full_clean()
    team_run.save()
    return team_run


def _ensure_work_items(*, team_run: TeamRun, snapshot: PortfolioSnapshot) -> None:
    now = timezone.now()
    for role, (work_type, schema_version, agent_definition) in _ROLE_CONTRACTS.items():
        expected = {
            "organization_id": team_run.organization_id,
            "execution_mode": team_run.execution_mode,
            "correlation_id": team_run.correlation_id,
            "simulation": True,
            "scenario_id": team_run.scenario_id,
            "team_run_id": team_run.id,
            "assigned_role": role.value,
            "work_type": work_type,
            "subject_type": "PORTFOLIO_SNAPSHOT",
            "subject_id": snapshot.id,
            "input_refs": [
                f"portfolio-snapshot:{snapshot.id}",
                f"mandate:{team_run.mandate_id}:v{team_run.mandate_version}",
                f"scenario:{team_run.scenario_id}",
            ],
            "required_artifact_schema": {"schema_version": schema_version},
            "agent_definition_version": agent_definition,
            "prompt_version": "portfolio-prompts-v1",
            "model_snapshot": "offline-local-models-v1",
            "toolset_version": "no-tools-v1",
        }
        key = f"slice3-context:{team_run.id}:work-item:{role.value.lower()}:v1"
        item = (
            TeamWorkItem.objects.select_for_update()
            .filter(
                organization_id=team_run.organization_id,
                idempotency_key=key,
            )
            .first()
        )
        if item is None:
            item = TeamWorkItem(
                **expected,
                idempotency_key=key,
                priority=100,
                status=TeamWorkItemStatus.QUEUED,
                attempt_count=0,
                max_attempts=2,
                not_before=now,
                deadline_at=team_run.deadline_at,
            )
            item.full_clean()
            item.save()
        if any(getattr(item, field) != value for field, value in expected.items()):
            _fail("SLICE3_CONTEXT_WORK_ITEM_DRIFTED", f"{role.value} WorkItem drifted")
    if TeamWorkItem.objects.filter(team_run=team_run).count() != 4:
        _fail("SLICE3_CONTEXT_WORK_ITEM_SET_INVALID", "Portfolio TeamRun must have four items")


def _ensure_frozen_scan(
    *,
    organization: Organization,
    team_run: TeamRun,
    catalog_link: CatalogOrganizationLink,
    manifest_payload: Mapping[str, Any],
    override_bundle_payload: Mapping[str, Any],
    catalog_bundle_payload: Mapping[str, Any],
) -> PortfolioSnapshot:
    had_snapshot = PortfolioSnapshot.objects.filter(team_run=team_run).exists()
    if team_run.status == TeamRunStatus.COMPLETED:
        snapshot = PortfolioSnapshot.objects.filter(team_run=team_run).first()
        if snapshot is None:
            _fail("SLICE3_CONTEXT_SNAPSHOT_MISSING", "completed TeamRun has no snapshot")
    elif team_run.status == TeamRunStatus.RUNNING:
        snapshot = create_portfolio_snapshot_from_frozen_bundle(
            team_run=team_run,
            catalog_link=catalog_link,
            manifest_payload=manifest_payload,
            catalog_bundle_payload=catalog_bundle_payload,
        )
        result = assess_frozen_portfolio(
            team_run=team_run,
            portfolio_snapshot=snapshot,
            manifest_payload=manifest_payload,
            override_bundle_payload=override_bundle_payload,
            catalog_bundle_payload=catalog_bundle_payload,
        )
        if dict(result.status_counts) != _EXPECTED_ASSESSMENTS:
            _fail("SLICE3_CONTEXT_READINESS_DRIFTED", "readiness is not 6/6/38")
    else:
        _fail("SLICE3_CONTEXT_TEAM_RUN_TERMINAL", "scan TeamRun cannot be reused")
    counts = Counter(
        ProductPromotionAssessment.objects.filter(
            team_run=team_run,
            portfolio_snapshot=snapshot,
        ).values_list("status", flat=True)
    )
    if dict(counts) != _EXPECTED_ASSESSMENTS:
        _fail("SLICE3_CONTEXT_READINESS_DRIFTED", "persisted readiness is not 6/6/38")
    _ensure_work_items(team_run=team_run, snapshot=snapshot)
    if (
        not had_snapshot
        and not AuditEvent.objects.filter(
            organization=organization,
            action="portfolio.slice3_context_rebuilt",
            entity_type="PortfolioSnapshot",
            entity_id=snapshot.id,
        ).exists()
    ):
        _audit(
            organization=organization,
            actor=None,
            action="portfolio.slice3_context_rebuilt",
            entity=snapshot,
            before=None,
            after={
                "team_run_id": team_run.id,
                "product_count": 50,
                "ready_count": 6,
                "review_count": 6,
                "not_ready_count": 38,
                "external_side_effect_count": 0,
            },
            request_id="slice3-context-upgrade",
        )
    return snapshot


def _existing_upgrade(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    scenario: SimulationScenario,
) -> tuple[GrowthMandate, TeamRuntimeBinding, TeamRun] | None:
    mandate = (
        GrowthMandate.objects.select_for_update()
        .filter(
            organization=organization,
            company_growth_team=team,
            execution_mode=ExecutionMode.DRY_RUN,
            status=MandateStatus.ACTIVE,
            supersedes__isnull=False,
        )
        .first()
    )
    if mandate is None:
        return None
    binding = (
        TeamRuntimeBinding.objects.select_for_update()
        .filter(
            team=team,
            mandate=mandate,
            scenario_id=scenario.id,
            execution_profile=ExecutionProfile.OFFLINE_REPLAY,
            workflow_id__startswith="growth-supervisor:sintera-slice3-context:",
        )
        .first()
    )
    if binding is None:
        _fail("SLICE3_CONTEXT_PARTIAL_UPGRADE", "new Mandate has no context binding")
    team_run = (
        TeamRun.objects.select_for_update()
        .filter(
            runtime_binding=binding,
            child_workflow_id=f"growth-team-run:portfolio-scan:{binding.id}:v1",
        )
        .first()
    )
    if team_run is None:
        _fail("SLICE3_CONTEXT_PARTIAL_UPGRADE", "new binding has no Portfolio TeamRun")
    if (
        not _mandate_is_slice3_ready(mandate)
        or team.active_runtime_binding_id != binding.id
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state
        not in {
            RuntimeObservedState.STARTING,
            RuntimeObservedState.RUNNING,
        }
    ):
        _fail("SLICE3_CONTEXT_EXISTING_DRIFTED", "existing upgraded context drifted")
    return mandate, binding, team_run


@transaction.atomic
def upgrade_sintera_slice3_context(
    *,
    organization_slug: str,
    manifest_payload: Mapping[str, Any],
    override_bundle_payload: Mapping[str, Any],
    catalog_bundle_payload: Mapping[str, Any],
    actor: Any | None = None,
    request_id: str = "slice3-context-upgrade",
) -> Slice3ContextUpgradeResult:
    """Create or replay the safe immutable context replacement for Slice 3."""

    try:
        organization = Organization.objects.select_for_update().get(slug=organization_slug)
        team = CompanyGrowthTeam.objects.select_for_update().get(organization=organization)
        catalog_link = CatalogOrganizationLink.objects.select_for_update().get(
            organization=organization,
            status=CatalogLinkStatus.ACTIVE,
        )
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        CatalogOrganizationLink.DoesNotExist,
    ) as exc:
        raise Slice3ContextUpgradeError(
            "SLICE3_CONTEXT_NOT_FOUND",
            "organization, team, or active Catalog link was not found",
        ) from exc
    _assert_organization(organization)
    scenario = import_simulation_scenario(
        organization=organization,
        manifest_payload=manifest_payload,
        override_bundle_payload=override_bundle_payload,
    )
    if scenario.status != SimulationScenarioStatus.ACTIVE:
        _fail("SLICE3_CONTEXT_SCENARIO_INACTIVE", "frozen SINTERA scenario is not ACTIVE")

    replay = _existing_upgrade(organization=organization, team=team, scenario=scenario)
    if replay is not None:
        mandate, binding, team_run = replay
        snapshot = _ensure_frozen_scan(
            organization=organization,
            team_run=team_run,
            catalog_link=catalog_link,
            manifest_payload=manifest_payload,
            override_bundle_payload=override_bundle_payload,
            catalog_bundle_payload=catalog_bundle_payload,
        )
        old_mandate = mandate.supersedes
        old_candidates = list(
            ProductMarketHypothesis.objects.filter(
                team=team,
                mandate=old_mandate,
                scenario=scenario,
                status=ProductMarketHypothesisStatus.STALE,
            )
        )
        stale_candidates = [
            item for item in old_candidates if MANDATE_SUPERSEDED_REASON in item.stale_reason_codes
        ]
        if len(stale_candidates) != 1:
            _fail("SLICE3_CONTEXT_OLD_LINEAGE_DRIFTED", "old selected lineage is missing")
        old_selected = stale_candidates[0]
        old_binding_id = (
            TeamRuntimeBinding.objects.filter(
                team=team,
                mandate=old_mandate,
                observed_state=RuntimeObservedState.STOPPED,
            )
            .order_by("-activation_epoch")
            .values_list("id", flat=True)
            .first()
        )
        if old_binding_id is None:
            _fail("SLICE3_CONTEXT_OLD_LINEAGE_DRIFTED", "old binding is missing")
        return Slice3ContextUpgradeResult(
            organization_id=organization.id,
            team_id=team.id,
            old_mandate_id=old_mandate.id,
            old_binding_id=old_binding_id,
            old_selected_hypothesis_id=old_selected.id,
            mandate_id=mandate.id,
            mandate_version=mandate.version,
            binding_id=binding.id,
            activation_epoch=binding.activation_epoch,
            team_run_id=team_run.id,
            portfolio_snapshot_id=snapshot.id,
            created=False,
        )

    if team.active_runtime_binding_id is None:
        _fail("SLICE3_CONTEXT_BINDING_MISSING", "legacy team has no active binding")
    old_binding = TeamRuntimeBinding.objects.select_for_update().get(
        id=team.active_runtime_binding_id,
        team=team,
    )
    old_mandate = GrowthMandate.objects.select_for_update().get(
        id=old_binding.mandate_id,
        organization=organization,
        company_growth_team=team,
        status=MandateStatus.ACTIVE,
    )
    if (
        old_binding.execution_mode != ExecutionMode.DRY_RUN
        or old_binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not old_binding.simulation
        or old_binding.scenario_id != scenario.id
        or old_binding.mandate_version != old_mandate.version
    ):
        _fail("SLICE3_CONTEXT_LEGACY_SCOPE_INVALID", "legacy binding lineage is unsafe")
    _assert_old_context_drained(team=team, binding=old_binding)
    stop_intent_settled = _settle_legacy_stop_control_intents(
        organization=organization,
        binding=old_binding,
        actor=actor,
        request_id=request_id,
    )
    old_selected = _selected_hypothesis_for_old_context(
        team=team,
        mandate=old_mandate,
        scenario=scenario,
    )
    _stale_old_selection(
        organization=organization,
        hypothesis=old_selected,
        actor=actor,
        request_id=request_id,
    )
    _retire_drained_offline_replay_binding(
        organization=organization,
        binding=old_binding,
        actor=actor,
        request_id=request_id,
        stop_intent_settled=stop_intent_settled,
    )
    new_mandate = create_mandate_version(
        organization=organization,
        mandate_id=old_mandate.id,
        actor=actor,
        overrides={
            "daily_delivery_limit": 10,
            "total_budget": Decimal("500.00"),
            "max_followups": 1,
            "allow_auto_create_experiment": True,
            "allow_auto_promote": True,
            "experiment_budget_cap": Decimal("100.00"),
            "program_budget_cap": Decimal("300.00"),
            "allowed_claim_policy": {"approved_claims_only": True},
            # DRY_RUN business events use the frozen simulation clock.  Pin the
            # replacement authorization to that clock instead of wall time so
            # replayed delivery facts do not appear to predate the Mandate.
            "effective_from": scenario.clock_origin,
            "expires_at": None,
        },
        idempotency_key=f"slice3-context:{scenario.id}:{old_mandate.id}:version",
        request_id=request_id,
    )
    new_mandate = activate_growth_mandate(
        organization=organization,
        mandate_id=new_mandate.id,
        actor=actor,
        idempotency_key=f"slice3-context:{scenario.id}:{new_mandate.id}:activate",
        request_id=request_id,
    )
    old_mandate.refresh_from_db()
    if old_mandate.status != MandateStatus.SUPERSEDED or not _mandate_is_slice3_ready(new_mandate):
        _fail("SLICE3_CONTEXT_MANDATE_INVALID", "Mandate replacement failed its fence")
    binding = _create_new_binding(
        organization=organization,
        team=team,
        mandate=new_mandate,
        scenario=scenario,
        previous_binding=old_binding,
        actor=actor,
        request_id=request_id,
    )
    team_run = _create_scan_team_run(
        organization=organization,
        team=team,
        mandate=new_mandate,
        binding=binding,
        scenario=scenario,
    )
    snapshot = _ensure_frozen_scan(
        organization=organization,
        team_run=team_run,
        catalog_link=catalog_link,
        manifest_payload=manifest_payload,
        override_bundle_payload=override_bundle_payload,
        catalog_bundle_payload=catalog_bundle_payload,
    )
    return Slice3ContextUpgradeResult(
        organization_id=organization.id,
        team_id=team.id,
        old_mandate_id=old_mandate.id,
        old_binding_id=old_binding.id,
        old_selected_hypothesis_id=old_selected.id,
        mandate_id=new_mandate.id,
        mandate_version=new_mandate.version,
        binding_id=binding.id,
        activation_epoch=binding.activation_epoch,
        team_run_id=team_run.id,
        portfolio_snapshot_id=snapshot.id,
        created=True,
    )
