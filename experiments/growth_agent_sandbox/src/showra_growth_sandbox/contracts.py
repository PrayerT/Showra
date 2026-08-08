"""Versioned, provider-neutral contracts used by the sandbox."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    """Base contract with strict validation to expose integration drift early."""

    model_config = ConfigDict(extra="forbid")


class ExecutionMode(StrEnum):
    DRY_RUN = "DRY_RUN"
    SANDBOX = "SANDBOX"
    LIVE = "LIVE"


class AgentRole(StrEnum):
    PORTFOLIO_STRATEGIST = "PORTFOLIO_STRATEGIST"
    MARKET_RESEARCHER = "MARKET_RESEARCHER"
    RISK_REVIEWER = "RISK_REVIEWER"
    GROWTH_LEAD = "GROWTH_LEAD"


class TeamStatus(StrEnum):
    CREATED = "CREATED"
    SCANNING_PORTFOLIO = "SCANNING_PORTFOLIO"
    RESEARCHING_MARKET = "RESEARCHING_MARKET"
    REVIEWING_RISK = "REVIEWING_RISK"
    DECIDING = "DECIDING"
    DELIVERING = "DELIVERING"
    WAITING_FOR_ENGAGEMENT = "WAITING_FOR_ENGAGEMENT"
    FOLLOWED_UP = "FOLLOWED_UP"
    HANDOFF = "HANDOFF"
    BLOCKED = "BLOCKED"


class SupervisorStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING_CYCLE = "RUNNING_CYCLE"
    WAITING_NEXT_SCAN = "WAITING_NEXT_SCAN"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    MAX_CYCLES_REACHED = "MAX_CYCLES_REACHED"


class EventType(StrEnum):
    PAGE_OPENED = "PAGE_OPENED"
    INQUIRY_SUBMITTED = "INQUIRY_SUBMITTED"
    UNSUBSCRIBED = "UNSUBSCRIBED"


class DeliveryKind(StrEnum):
    INITIAL = "INITIAL"
    FOLLOWUP = "FOLLOWUP"


class PortfolioProduct(Contract):
    product_id: str
    snapshot_version: int = Field(ge=1)
    product_name: str
    approved_claims: list[str]
    applications: list[str]


class TeamRunInput(Contract):
    contract_version: str = "team-run-input.v1"
    organization_id: str
    scenario_id: str
    execution_mode: ExecutionMode = ExecutionMode.DRY_RUN
    target_region: str
    products: list[PortfolioProduct] = Field(min_length=1, max_length=10)
    suppressed_account_ids: list[str] = Field(default_factory=list)
    followup_delay_seconds: float = Field(default=72 * 60 * 60, gt=0)
    duplicate_initial_delivery_attempt: bool = False
    fail_initial_delivery_after_commit_once: bool = False


class ProductMarketHypothesis(Contract):
    contract_version: str = "product-market-hypothesis.v1"
    product_id: str
    application: str
    downstream_industry: str
    account_type: str
    region: str
    value_proposition: str
    fact_refs: list[str]
    assumptions: list[str]


class TargetAccount(Contract):
    account_id: str
    company_name: str
    account_type: str
    region: str
    public_channel: str
    evidence_refs: list[str]


class MarketResearchReport(Contract):
    contract_version: str = "market-research-report.v1"
    hypothesis_product_id: str
    direct_customer_reason: str
    accounts: list[TargetAccount]
    unknowns: list[str]


class RiskReview(Contract):
    contract_version: str = "risk-review.v1"
    decision: str
    reason_codes: list[str]
    allowed_claim_refs: list[str]
    blocked_claims: list[str]


class GrowthDecision(Contract):
    contract_version: str = "growth-decision.v1"
    action: str
    selected_product_id: str
    selected_account_id: str
    rationale: str
    requires_human: bool


class UsageRecord(Contract):
    requests: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class AgentArtifact(Contract):
    contract_version: str = "agent-artifact.v1"
    artifact_id: str
    organization_id: str
    scenario_id: str
    role: AgentRole
    source_artifact_ids: list[str]
    payload: dict[str, Any]
    usage: UsageRecord


class TeamEvent(Contract):
    contract_version: str = "team-event.v1"
    event_id: str
    organization_id: str
    scenario_id: str
    event_type: EventType
    account_id: str


class DeliveryCommand(Contract):
    contract_version: str = "delivery-command.v1"
    organization_id: str
    scenario_id: str
    execution_mode: ExecutionMode
    idempotency_key: str
    account_id: str
    delivery_kind: DeliveryKind
    public_channel: str
    fail_after_commit_once: bool = False


class DeliveryReceipt(Contract):
    contract_version: str = "delivery-receipt.v1"
    delivery_id: str
    organization_id: str
    scenario_id: str
    idempotency_key: str
    account_id: str
    delivery_kind: DeliveryKind
    provider: str
    status: str
    simulation: bool
    deduplicated: bool
    external_side_effect_count: int = 0


class Handoff(Contract):
    contract_version: str = "handoff.v1"
    account_id: str
    reason: str
    source_event_id: str


class TeamSnapshot(Contract):
    contract_version: str = "team-snapshot.v1"
    organization_id: str | None = None
    scenario_id: str | None = None
    status: TeamStatus = TeamStatus.CREATED
    artifact_count: int = 0
    accepted_event_count: int = 0
    duplicate_event_count: int = 0
    rejected_event_count: int = 0
    delivery_count: int = 0


class TeamRunResult(Contract):
    contract_version: str = "team-run-result.v1"
    organization_id: str
    scenario_id: str
    execution_mode: ExecutionMode
    final_status: TeamStatus
    artifacts: list[AgentArtifact]
    accepted_event_ids: list[str]
    deliveries: list[DeliveryReceipt]
    decision: GrowthDecision
    handoff: Handoff | None = None


class ContactedAccountsQuery(Contract):
    contract_version: str = "contacted-accounts-query.v1"
    organization_id: str


class ContactedAccountsSnapshot(Contract):
    contract_version: str = "contacted-accounts-snapshot.v1"
    organization_id: str
    account_ids: list[str]


class SupervisorCheckpoint(Contract):
    contract_version: str = "supervisor-checkpoint.v1"
    generation: int = Field(default=1, ge=1)
    completed_cycles: int = Field(default=0, ge=0)
    cycle_status_counts: dict[str, int] = Field(default_factory=dict)
    last_cycle_status: TeamStatus | None = None
    wait_before_first_cycle: bool = False


class SupervisorRunInput(Contract):
    contract_version: str = "supervisor-run-input.v1"
    organization_id: str
    supervisor_id: str
    execution_mode: ExecutionMode = ExecutionMode.DRY_RUN
    target_region: str
    products: list[PortfolioProduct] = Field(min_length=1, max_length=10)
    child_followup_delay_seconds: float = Field(default=72 * 60 * 60, gt=0)
    scan_interval_seconds: float = Field(default=24 * 60 * 60, gt=0)
    continue_as_new_every: int = Field(default=25, ge=1, le=1000)
    maximum_cycles: int | None = Field(default=None, ge=1)
    checkpoint: SupervisorCheckpoint = Field(default_factory=SupervisorCheckpoint)


class SupervisorSnapshot(Contract):
    contract_version: str = "supervisor-snapshot.v1"
    organization_id: str | None = None
    supervisor_id: str | None = None
    workflow_run_id: str | None = None
    status: SupervisorStatus = SupervisorStatus.CREATED
    generation: int = 1
    completed_cycles: int = 0
    cycles_in_current_run: int = 0
    cycle_status_counts: dict[str, int] = Field(default_factory=dict)
    last_cycle_status: TeamStatus | None = None
    current_child_workflow_id: str | None = None
    pause_requested: bool = False
    stop_requested: bool = False


class SupervisorRunResult(Contract):
    contract_version: str = "supervisor-run-result.v1"
    organization_id: str
    supervisor_id: str
    execution_mode: ExecutionMode
    final_status: SupervisorStatus
    generation: int
    completed_cycles: int
    continuation_count: int
    cycle_status_counts: dict[str, int]
    last_cycle_status: TeamStatus | None = None
